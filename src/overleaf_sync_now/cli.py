"""overleaf-sync-now CLI.

Subcommands:
  install                       Link skill into Claude Code/Codex + add hook + run setup
  login                         Open a controlled browser to log into Overleaf and capture
                                the cookie via DevTools Protocol (the proper fix for Chrome
                                130+ app-bound encryption). One-time, persists for weeks.
  setup                         Auth setup (auto-detect from existing browsers/profiles)
  save-cookie <value>           Persist a manually-pasted overleaf_session2 cookie value
  link <project_id> [folder]    Mark a folder as belonging to an Overleaf project (override)
  sync [folder]                 Trigger sync for the linked folder (or current dir)
  status [folder]               Show data dir, cookie validity, and link/sync state
  doctor                        Verbose diagnostic dump of the auth chain
  hook                          PreToolUse hook entrypoint (reads JSON from stdin)
  review-server                 Start the local staged-review UI on localhost
  review-clean                  Remove generated staged-review artifacts under the tool data dir
  uninstall                     Remove skill links and hook (cookies preserved)

Auth chain (first hit wins): cached cookies, regular browser via browser_cookie3,
Claude Code Playwright profile, interactive paste prompt.

Project-folder mapping: auto-discovered when a file lives under
  <anywhere>/Apps/Overleaf/<project>/.
Override: drop a `.overleaf-project` JSON file with the project ID in any folder.
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time


def _data_dir():
    """Universal location for runtime data; legacy path honored for upgraders."""
    env = os.environ.get("OVERLEAF_SYNC_DATA_DIR")
    if env:
        return pathlib.Path(env)
    legacy = pathlib.Path.home() / ".claude" / "overleaf-data"
    if legacy.exists():
        return legacy
    return pathlib.Path.home() / ".overleaf-sync"


CACHE_DIR = _data_dir()
CACHE_FILE = CACHE_DIR / "cookies.json"
STATE_FILE = CACHE_DIR / "state.json"
INDEX_FILE = CACHE_DIR / "projects.json"
INDEX_TTL = 86400
PLAYWRIGHT_PROFILE = pathlib.Path.home() / ".claude" / "playwright-profile"
PROJECT_MARKER = ".overleaf-project"
REVIEW_DIR = CACHE_DIR / "review"
DEBOUNCE_SECONDS = 30
HOOK_WAIT_SECONDS = 3
MANUAL_WAIT_SECONDS = 10
BASE = "https://www.overleaf.com"
SESSION_COOKIE = "overleaf_session2"

PACKAGE_DIR = pathlib.Path(__file__).resolve().parent
SKILL_MD_SRC = PACKAGE_DIR / "SKILL.md"


# -------- auth chain --------

def _save_cache(cookies):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with open(CACHE_FILE, "w") as f:
        json.dump(cookies, f)
    # Tighten perms on POSIX so other users on a shared machine can't read
    # the session cookie. No-op on Windows (uses ACLs, default is owner-only
    # in user profile dirs anyway).
    if os.name == "posix":
        try:
            os.chmod(CACHE_FILE, 0o600)
        except OSError:
            pass


def _load_cache():
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE) as f:
                return json.load(f)
        except Exception:
            return None
    return None


def _validate_cookies(cookies):
    if not cookies or SESSION_COOKIE not in cookies:
        return False
    import requests
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0"})
    for name, value in cookies.items():
        s.cookies.set(name, value, domain=".overleaf.com")
    try:
        r = s.get(f"{BASE}/project", allow_redirects=False, timeout=10)
        return r.status_code == 200
    except Exception:
        return False


def _try_rookiepy():
    """rookiepy is a Rust-backed cookie reader that handles Chrome 127+
    app-bound encryption better than browser_cookie3 on Windows."""
    try:
        import rookiepy
    except ImportError:
        return None
    for fn_name in ("chrome", "edge", "brave", "vivaldi", "chromium", "opera", "firefox", "librewolf", "load"):
        try:
            fn = getattr(rookiepy, fn_name, None)
            if not fn:
                continue
            raw = fn(["overleaf.com", ".overleaf.com", "www.overleaf.com"])
            cookies = {c["name"]: c["value"] for c in raw}
            if SESSION_COOKIE in cookies:
                return cookies
        except Exception:
            continue
    return None


def _try_browser_cookie3():
    try:
        import browser_cookie3
    except ImportError:
        return None
    for fn_name in ("chrome", "edge", "brave", "vivaldi", "chromium", "opera", "firefox", "librewolf"):
        try:
            fn = getattr(browser_cookie3, fn_name, None)
            if not fn:
                continue
            cj = fn(domain_name="overleaf.com")
            cookies = {c.name: c.value for c in cj}
            if SESSION_COOKIE in cookies:
                return cookies
        except Exception:
            continue
    try:
        cj = browser_cookie3.load(domain_name="overleaf.com")
        cookies = {c.name: c.value for c in cj}
        if SESSION_COOKIE in cookies:
            return cookies
    except Exception:
        pass
    return None


def _try_playwright_profile():
    cookies_db = PLAYWRIGHT_PROFILE / "Default" / "Network" / "Cookies"
    key_file = PLAYWRIGHT_PROFILE / "Local State"
    if not cookies_db.exists() or not key_file.exists():
        return None
    try:
        import browser_cookie3
    except ImportError:
        return None
    for attempt in ("direct", "copy"):
        try:
            if attempt == "direct":
                cj = browser_cookie3.chromium(
                    cookie_file=str(cookies_db), key_file=str(key_file), domain_name="overleaf.com"
                )
            else:
                with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
                    tmp_path = tmp.name
                try:
                    shutil.copyfile(str(cookies_db), tmp_path)
                    cj = browser_cookie3.chromium(
                        cookie_file=tmp_path, key_file=str(key_file), domain_name="overleaf.com"
                    )
                finally:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            cookies = {c.name: c.value for c in cj}
            if SESSION_COOKIE in cookies:
                return cookies
        except Exception:
            continue
    return None


def _resolve_cookies(interactive=False):
    cached = _load_cache()
    if _validate_cookies(cached):
        return cached
    # Persistent browser profile from `login` command (the proper fix for
    # Chrome 130+ app-bound encryption). Browser API can read HttpOnly cookies
    # that no on-disk extractor can decrypt without admin.
    via_login = _try_login_profile()
    if _validate_cookies(via_login):
        _save_cache(via_login)
        return via_login
    # rookiepy: Chrome 127+ friendly via Rust
    via_rookie = _try_rookiepy()
    if _validate_cookies(via_rookie):
        _save_cache(via_rookie)
        return via_rookie
    via_browser = _try_browser_cookie3()
    if _validate_cookies(via_browser):
        _save_cache(via_browser)
        return via_browser
    via_playwright = _try_playwright_profile()
    if _validate_cookies(via_playwright):
        _save_cache(via_playwright)
        return via_playwright
    if interactive:
        manual = _prompt_manual_cookie()
        if _validate_cookies(manual):
            _save_cache(manual)
            return manual
    return None


def _prompt_manual_cookie():
    print()
    print("Could not auto-detect a logged-in Overleaf session.")
    print()
    print("Manual setup:")
    print("  1. Open https://www.overleaf.com in any browser and log in.")
    print("  2. Press F12 -> Application tab -> Storage -> Cookies -> https://www.overleaf.com")
    print(f"  3. Find the row named '{SESSION_COOKIE}' and copy the entire 'Value' field.")
    print()
    try:
        value = input(f"Paste the {SESSION_COOKIE} cookie value here: ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not value:
        return None
    return {SESSION_COOKIE: value}


# -------- network --------

def get_session(force_refresh=False):
    import requests
    cookies = None if force_refresh else _load_cache()
    if not _validate_cookies(cookies):
        cookies = _resolve_cookies(interactive=False)
    if not cookies:
        raise RuntimeError(
            f"No valid Overleaf cookies (cache: {CACHE_FILE}).\n"
            f"\n"
            f"AGENT RECOVERY (do this — do NOT just tell the user 'log in'; on Windows + Chrome 130+ the browser has the cookie but app-bound encryption blocks our extractor):\n"
            f"  1. Run: overleaf-sync-now doctor\n"
            f"  2. Ask the user: 'Paste your overleaf_session2 cookie value. Open https://www.overleaf.com (logged in), F12 -> Application -> Cookies -> https://www.overleaf.com -> overleaf_session2 -> copy the Value field (long string starting with s%3A...).'\n"
            f"  3. Run: overleaf-sync-now save-cookie \"<pasted-value>\"\n"
            f"  4. Verify: overleaf-sync-now status\n"
            f"  5. Retry the original command."
        )
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    for name, value in cookies.items():
        s.cookies.set(name, value, domain=".overleaf.com")
    return s


def fetch_csrf(s, project_id):
    r = s.get(f"{BASE}/project/{project_id}", allow_redirects=False)
    if r.status_code != 200:
        raise RuntimeError(f"Project page returned HTTP {r.status_code}")
    # Allow other attributes (data-type, etc.) between `name` and `content`.
    m = re.search(r'name="ol-csrfToken"[^>]*\scontent="([^"]+)"', r.text)
    if not m:
        raise RuntimeError("CSRF token not found in project page")
    return m.group(1)


class AuthExpired(RuntimeError):
    """Cookies invalid or expired; user needs to re-auth."""


class RateLimited(RuntimeError):
    """Overleaf returned 429. Pass `retry_after` (seconds) when known."""
    def __init__(self, retry_after=60):
        self.retry_after = retry_after
        super().__init__(f"Overleaf rate-limited; wait ~{retry_after}s and retry.")


def trigger_sync(project_id):
    s = get_session()
    try:
        csrf = fetch_csrf(s, project_id)
    except RuntimeError:
        s = get_session(force_refresh=True)
        try:
            csrf = fetch_csrf(s, project_id)
        except RuntimeError as e:
            raise AuthExpired(
                "Overleaf cookies invalid. Re-auth by opening overleaf.com in your "
                "browser and re-logging in (auto-detect will pick it up), or run "
                "`overleaf-sync-now setup` for the manual paste fallback."
            ) from e
    r = s.post(
        f"{BASE}/project/{project_id}/dropbox/sync-now",
        headers={"x-csrf-token": csrf, "Content-Type": "application/json"},
    )
    if r.status_code == 429:
        retry_after = int(r.headers.get("Retry-After", "60") or "60")
        raise RateLimited(retry_after)
    if r.status_code in (401, 403):
        raise AuthExpired(
            f"Overleaf rejected the request (HTTP {r.status_code}). "
            "Cookies likely expired; re-auth via your browser or `overleaf-sync-now setup`."
        )
    if r.status_code not in (200, 204):
        raise RuntimeError(f"sync-now returned HTTP {r.status_code}: {r.text!r}")


# -------- project lookup --------

def find_linked_folder(start):
    p = pathlib.Path(start).resolve()
    if p.is_file():
        p = p.parent
    cur = p
    while True:
        marker = cur / PROJECT_MARKER
        if marker.exists():
            try:
                with open(marker) as f:
                    return cur, json.load(f).get("project_id")
            except Exception:
                pass
        if cur.parent == cur:
            break
        cur = cur.parent
    parts = p.parts
    for i, part in enumerate(parts[:-1]):
        if part.lower() == "overleaf" and i > 0 and parts[i - 1].lower() == "apps":
            if i + 1 < len(parts):
                name = parts[i + 1]
                folder = pathlib.Path(*parts[: i + 2])
                pid = lookup_project_id(name)
                if pid:
                    return folder, pid
    return None, None


def lookup_project_id(name):
    index = _load_index()
    if name in index:
        return index[name]
    index = _refresh_index()
    return index.get(name)


def _load_index():
    if INDEX_FILE.exists():
        try:
            with open(INDEX_FILE) as f:
                cached = json.load(f)
            if time.time() - cached.get("ts", 0) < INDEX_TTL:
                return cached.get("index", {})
        except Exception:
            pass
    return _refresh_index()


def _refresh_index():
    s = get_session()
    r = s.get(f"{BASE}/project")
    if r.status_code != 200:
        s = get_session(force_refresh=True)
        r = s.get(f"{BASE}/project")
    m = re.search(r'name="ol-prefetchedProjectsBlob"[^>]*\scontent="([^"]+)"', r.text)
    index = {}
    if m:
        import html
        blob = json.loads(html.unescape(m.group(1)))
        for proj in blob.get("projects", []):
            if proj.get("id") and proj.get("name"):
                index[proj["name"]] = proj["id"]
    if not index:
        for pid, name in re.findall(r'/project/([0-9a-f]{24})[^>]*>\s*([^<\n][^<]*?)\s*<', r.text):
            index.setdefault(name.strip(), pid)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with open(INDEX_FILE, "w") as f:
        json.dump({"ts": time.time(), "index": index}, f, indent=2)
    return index


# -------- state --------

def _state():
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def mark_synced(project_id):
    state = _state()
    state[project_id] = time.time()
    _save_state(state)


def is_debounced(project_id):
    return (time.time() - _state().get(project_id, 0)) < DEBOUNCE_SECONDS


# -------- subcommands --------

def cmd_setup(args, *, force_noninteractive=False):
    interactive = (
        not force_noninteractive
        and sys.stdin.isatty()
        and not os.environ.get("OVERLEAF_SYNC_NONINTERACTIVE")
    )
    print("Setting up Overleaf sync...")
    cached = _load_cache()
    if _validate_cookies(cached):
        print(f"  - Cached cookies still valid ({SESSION_COOKIE}={cached[SESSION_COOKIE][:12]}...).")
        return
    via_browser = _try_browser_cookie3()
    if _validate_cookies(via_browser):
        _save_cache(via_browser)
        print(f"  - Found valid cookies in your regular browser.")
        print(f"  - Saved to {CACHE_FILE}")
        return
    via_pw = _try_playwright_profile()
    if _validate_cookies(via_pw):
        _save_cache(via_pw)
        print("  - Found valid cookies in Claude Code Playwright profile.")
        print(f"  - Saved to {CACHE_FILE}")
        return
    if not interactive:
        print()
        print("AUTO-DETECT FAILED. Next steps:")
        print("  1. Open https://www.overleaf.com in Chrome/Edge/Firefox/Brave/etc. and log in.")
        print("  2. Re-run `overleaf-sync-now setup`.")
        print("OR (for the manual paste fallback) run `overleaf-sync-now setup` from an interactive terminal.")
        print()
        print("Sync will not work until cookies are obtained.")
        return
    manual = _prompt_manual_cookie()
    if _validate_cookies(manual):
        _save_cache(manual)
        print(f"  - Saved to {CACHE_FILE}")
        return
    print("ERROR: Could not authenticate.", file=sys.stderr)
    sys.exit(1)


def cmd_link(args):
    if not args:
        print("Usage: link <project_id> [folder]", file=sys.stderr)
        sys.exit(2)
    project_id = args[0]
    folder = pathlib.Path(args[1] if len(args) > 1 else ".").resolve()
    if not folder.is_dir():
        print(f"ERROR: {folder} is not a directory", file=sys.stderr)
        sys.exit(1)
    with open(folder / PROJECT_MARKER, "w") as f:
        json.dump({"project_id": project_id}, f, indent=2)
    print(f"Linked {folder} -> Overleaf project {project_id}")


def cmd_sync(args):
    folder = pathlib.Path(args[0] if args else ".")
    linked, project_id = find_linked_folder(folder)
    if not project_id:
        print(
            f"ERROR: {folder.resolve()} is not under any Overleaf project.\n"
            f"  Auto-link only works under '<anywhere>/Apps/Overleaf/<project-name>/'.\n"
            f"  Override: `overleaf-sync-now link <id> {folder}` or drop a {PROJECT_MARKER} file.",
            file=sys.stderr,
        )
        sys.exit(1)
    print(f"Triggering Overleaf sync for project {project_id} (folder: {linked})")
    t0 = time.time()
    try:
        trigger_sync(project_id)
    except RateLimited as e:
        wait = min(e.retry_after, 120)  # cap so we don't sleep forever
        print(f"Rate-limited by Overleaf. Waiting {wait}s and retrying once...")
        time.sleep(wait)
        try:
            trigger_sync(project_id)
        except RateLimited as e2:
            print(f"ERROR: still rate-limited after retry. Wait ~{e2.retry_after}s and try again.", file=sys.stderr)
            sys.exit(1)
    except AuthExpired as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"Sync triggered ({time.time() - t0:.2f}s). Waiting {MANUAL_WAIT_SECONDS}s for Dropbox to settle...")
    time.sleep(MANUAL_WAIT_SECONDS)
    mark_synced(project_id)
    print("Done.")


def cmd_status(args):
    """Status reports whether sync would actually succeed right now, by walking
    the same auth chain sync itself uses (cache -> rookiepy -> browser_cookie3
    -> Playwright). NOT just the cached cookie - status used to disagree with
    `doctor` because of that."""
    folder = pathlib.Path(args[0] if args else ".")
    linked, project_id = find_linked_folder(folder)
    print(f"Data dir:    {CACHE_DIR}")
    print(f"Cookie file: {CACHE_FILE} ({'present' if CACHE_FILE.exists() else 'MISSING'})")
    cached = _load_cache()
    cache_ok = _validate_cookies(cached)
    if cache_ok:
        print("Cookie auth: OK (cache valid, sync would succeed)")
    else:
        # Cache failed; walk the full chain to predict sync behavior.
        resolved = _resolve_cookies(interactive=False)
        if resolved:
            print("Cookie auth: OK (cache stale, but chain resolved; sync would succeed and refresh cache)")
        else:
            print("Cookie auth: INVALID — sync would FAIL. Run `doctor` for details, "
                  "or log into overleaf.com / use `save-cookie <value>`.")
    print()
    if not project_id:
        print(f"Folder: {folder.resolve()}")
        print("Project: not under any Overleaf project (auto-link only works under .../Apps/Overleaf/<name>/)")
        return
    print(f"Folder:    {linked}")
    print(f"Project:   {project_id}")
    last = _state().get(project_id)
    if last:
        ago = time.time() - last
        print(f"Last sync: {ago:.0f}s ago (debounce: {DEBOUNCE_SECONDS}s)")
    else:
        print("Last sync: never")


def cmd_hook(args):
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    if data.get("tool_name", "") not in ("Edit", "Write", "MultiEdit", "Read"):
        sys.exit(0)
    fp = data.get("tool_input", {}).get("file_path", "")
    if not fp or not re.search(r"\.(tex|bib|cls|sty|bst)$", fp, re.IGNORECASE):
        sys.exit(0)
    linked, project_id = find_linked_folder(fp)
    if not project_id or is_debounced(project_id):
        sys.exit(0)
    try:
        trigger_sync(project_id)
        time.sleep(HOOK_WAIT_SECONDS)
        mark_synced(project_id)
        sys.exit(0)
    except RateLimited as e:
        # Transient. Don't block the edit, but mark state so we don't retry
        # immediately on every subsequent edit and dig the rate limit deeper.
        mark_synced(project_id)
        print(f"[overleaf-sync-now] {e} Local file may be slightly stale.", file=sys.stderr)
        sys.exit(0)
    except AuthExpired as e:
        # Recoverable user action. Tell the AI by exiting 2 (Claude Code
        # surfaces stderr to the model as a blocking hook error so the
        # AI can prompt the user to re-auth instead of editing stale).
        print(f"[overleaf-sync-now] {e}", file=sys.stderr)
        print(
            "[overleaf-sync-now] Edit blocked to prevent writing over a stale local copy. "
            "After re-auth, retry the edit.",
            file=sys.stderr,
        )
        sys.exit(2)
    except Exception as e:
        # Unknown error: don't block the edit, but warn loudly.
        print(f"[overleaf-sync-now] sync failed: {e}", file=sys.stderr)
        sys.exit(0)


# -------- install / uninstall --------

HOME = pathlib.Path.home()
SKILL_TARGETS = {
    "Claude Code": HOME / ".claude" / "skills" / "overleaf",
    "Codex CLI":   HOME / ".codex"  / "skills" / "overleaf",
}
CLAUDE_SETTINGS = HOME / ".claude" / "settings.json"


def _hook_command():
    """Build the hook command. Prefer the absolute path so Claude Code's
    hook subprocess (which may have a stripped PATH) can find the binary."""
    found = shutil.which("overleaf-sync-now")
    if found:
        # Quote the path in case it contains spaces (e.g. C:\Program Files\...).
        return f'"{found}" hook'
    return "overleaf-sync-now hook"


def _is_our_hook(cmd):
    """Match the hooks we own (CLI form + legacy path form), nothing else."""
    if not cmd:
        return False
    s = cmd.strip().lower()
    last = s.rsplit(None, 1)[-1] if s else ""
    if last != "hook":
        return False
    return ("overleaf-sync-now" in s) or ("overleaf_sync.py" in s)


def _is_junction(p):
    try:
        return os.path.isdir(p) and (p.lstat().st_file_attributes & 0x400) != 0
    except (AttributeError, OSError):
        return False


def _remove_existing_target(target):
    """Remove a junction/symlink/dir at target. Junctions removed without following."""
    if not (target.exists() or target.is_symlink()):
        return
    try:
        if target.is_symlink():
            target.unlink()
        elif _is_junction(target):
            os.rmdir(str(target))  # NTFS junction removal does not touch target
        elif target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    except OSError as e:
        print(f"  WARN: could not remove {target}: {e}", file=sys.stderr)


def cmd_install(args):
    """Set up the skill in available AI tools and add the Claude Code hook.

    Everything written here is USER-GLOBAL (~/.claude/, ~/.codex/, ~/.local/bin/).
    Nothing project-specific. The hook + skill apply to every project the user
    works in, in any directory.
    """
    interactive = sys.stdin.isatty() and "--no-interactive" not in args
    print("=== Installing overleaf-sync-now (USER-GLOBAL, applies to all projects) ===\n")

    # 1. Copy SKILL.md into available skills directories.
    if not SKILL_MD_SRC.exists():
        print(f"ERROR: SKILL.md not found at {SKILL_MD_SRC}", file=sys.stderr)
        sys.exit(1)
    for tool, target in SKILL_TARGETS.items():
        if not target.parent.parent.exists():
            print(f"  - {tool}: skipped (parent dir not found)")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        _remove_existing_target(target)
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(SKILL_MD_SRC), str(target / "SKILL.md"))
        print(f"  - {tool}: SKILL.md installed at {target / 'SKILL.md'}  [user-global]")

    # 2. Add Claude Code PreToolUse hook.
    if CLAUDE_SETTINGS.parent.exists():
        settings = {}
        if CLAUDE_SETTINGS.exists():
            with open(CLAUDE_SETTINGS) as f:
                settings = json.load(f)
        hooks = settings.setdefault("hooks", {}).setdefault("PreToolUse", [])
        # Remove any prior overleaf-sync-now hooks (path-based or CLI).
        cleaned = []
        for entry in hooks:
            entry["hooks"] = [
                h for h in entry.get("hooks", [])
                if not _is_our_hook(h.get("command", ""))
            ]
            if entry["hooks"]:
                cleaned.append(entry)
        hook_cmd = _hook_command()
        cleaned.append({
            "matcher": "Edit|Write|MultiEdit",
            "hooks": [{"type": "command", "command": hook_cmd}],
        })
        settings["hooks"]["PreToolUse"] = cleaned
        with open(CLAUDE_SETTINGS, "w") as f:
            json.dump(settings, f, indent=2)
        print(f"  - Claude Code hook updated to: {hook_cmd}  [user-global]")
    else:
        print("  - Claude Code: skipped (~/.claude/ not found)")

    # 3. Run setup wizard. Always non-interactive in install context: install
    # is the path agents run, and an unexpected paste prompt would block them
    # mid-flow. Users can always run `overleaf-sync-now setup` separately for
    # the manual paste fallback.
    print()
    cmd_setup([], force_noninteractive=True)

    print("\n=== Install complete (USER-GLOBAL) ===")
    print("Scope: applies to ALL projects, in any directory, for this user.")
    print("Nothing project-specific was written.")
    cli_path = shutil.which("overleaf-sync-now") or "(not on PATH yet — open a new shell)"
    print(f"CLI on PATH at: {cli_path}")
    print()
    print("Restart Claude Code (or Codex) for the skill and hook to load.")
    print("After restart, edit any .tex file under <Dropbox>/Apps/Overleaf/<project>/")
    print("and sync runs automatically before each AI edit, in every project.")
    print()
    print("Manual sync any time, from any directory:  overleaf-sync-now sync .")


def _ensure_playwright():
    """Install Playwright + Chromium on demand. ~150MB on first run."""
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        print("[overleaf-sync-now] Installing Playwright (one-time, ~10MB)...", file=sys.stderr)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--user", "--quiet", "playwright"],
            check=True, stdout=sys.stderr,
        )
    # Ensure Chromium browser is downloaded. Idempotent.
    try:
        print("[overleaf-sync-now] Ensuring Chromium browser is available (one-time, ~150MB)...", file=sys.stderr)
        subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            check=False, stdout=sys.stderr, stderr=sys.stderr,
        )
    except Exception as e:
        print(f"[overleaf-sync-now] Browser install warning: {e}", file=sys.stderr)


def cmd_login(args):
    """Launch a browser for the user to log into Overleaf, then capture the
    session cookie via the browser's own API. This is the PROPER fix when
    automatic on-disk cookie extraction fails (Chrome 130+ app-bound encryption,
    Edge same, Firefox profile not present, etc.)."""

    if not sys.stdin.isatty():
        print(
            "ERROR: `login` requires an interactive terminal because a browser will open\n"
            "and you need to physically log in. Run this command from a real shell\n"
            "(not via an AI agent's automated tool call). Once done, the captured cookie\n"
            "is reused for weeks - the agent can run sync after you log in once.",
            file=sys.stderr,
        )
        sys.exit(1)

    _ensure_playwright()
    from playwright.sync_api import sync_playwright

    profile_dir = CACHE_DIR / "browser-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    print(f"\nOpening a browser window. Log into https://www.overleaf.com.")
    print(f"(The login persists in {profile_dir} so you only need to do this once.)\n")

    with sync_playwright() as p:
        ctx = None
        # Prefer system Chrome (no download); fall back to bundled Chromium.
        for channel in (None, "msedge", "chrome"):
            try:
                kwargs = {"user_data_dir": str(profile_dir), "headless": False}
                if channel:
                    kwargs["channel"] = channel
                ctx = p.chromium.launch_persistent_context(**kwargs)
                break
            except Exception:
                continue
        if not ctx:
            print("ERROR: Could not launch any browser. Make sure Chrome, Edge, or Chromium is installed.", file=sys.stderr)
            sys.exit(1)

        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.overleaf.com/project")

        print("Waiting up to 5 minutes for you to log in (close the browser to abort)...")
        # Poll for a VALID authenticated session cookie. Overleaf can set
        # overleaf_session2 before login completes, so mere cookie presence is
        # not enough; it may just be an anonymous session.
        deadline = time.time() + 300
        captured = None
        while time.time() < deadline:
            try:
                cookies = ctx.cookies("https://www.overleaf.com")
                target = {c["name"]: c["value"] for c in cookies if "overleaf" in c.get("domain", "")}
                if SESSION_COOKIE in target and _validate_cookies(target):
                    captured = target
                    break
            except Exception:
                # Browser closed by user
                break
            time.sleep(1)
        try:
            ctx.close()
        except Exception:
            pass

    if not captured:
        print("ERROR: did not capture an Overleaf session cookie. Did you log in?", file=sys.stderr)
        sys.exit(1)
    if not _validate_cookies(captured):
        print("ERROR: cookie captured but Overleaf rejected it.", file=sys.stderr)
        sys.exit(1)

    _save_cache(captured)
    print(f"\nLogged in. Cookie saved to {CACHE_FILE}.")
    print("Future syncs will use the cached cookie. Re-run `login` if it ever expires.")


def _try_login_profile():
    """Read cookies from the persistent browser profile created by `login`.
    Uses Playwright if available; silently falls through if not."""
    profile_dir = CACHE_DIR / "browser-profile"
    if not profile_dir.exists():
        return None
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir), headless=True
            )
            try:
                cookies = ctx.cookies("https://www.overleaf.com")
                target = {c["name"]: c["value"] for c in cookies if "overleaf" in c.get("domain", "")}
                if SESSION_COOKIE in target:
                    return target
            finally:
                ctx.close()
    except Exception:
        pass
    return None


def cmd_save_cookie(args):
    """Save an overleaf_session2 cookie value (passed as an arg) to the cache.

    For AI-agent use: when the auth chain fails (e.g., Chrome 127+ app-bound
    encryption on Windows defeats browser_cookie3), the agent asks the user
    to paste the cookie value, then calls this command to persist it.
    """
    if not args:
        print(
            "Usage: save-cookie <session-cookie-value>\n"
            f"Get the value from your browser: open https://www.overleaf.com "
            f"(logged in), press F12 -> Application -> Cookies -> "
            f"https://www.overleaf.com -> find '{SESSION_COOKIE}' -> copy Value.",
            file=sys.stderr,
        )
        sys.exit(2)
    value = args[0].strip()
    if not value:
        print("ERROR: empty cookie value.", file=sys.stderr)
        sys.exit(1)
    if value.lower() == SESSION_COOKIE.lower() or "=" in value:
        # User pasted "name=value" or just the name. Try to recover.
        if "=" in value:
            value = value.split("=", 1)[1].strip()
        else:
            print(
                f"ERROR: looks like you pasted the cookie *name* ({SESSION_COOKIE}). "
                f"Need the *value* - the long string after the '=' sign in the cookie row.",
                file=sys.stderr,
            )
            sys.exit(1)
    cookies = {SESSION_COOKIE: value}
    if not _validate_cookies(cookies):
        print(
            f"ERROR: Overleaf rejected this cookie. Common causes:\n"
            f"  - Copied only part of the value (must be the entire long string)\n"
            f"  - Logged out before copying\n"
            f"  - Copied the wrong cookie (we need '{SESSION_COOKIE}', not csrf or others)",
            file=sys.stderr,
        )
        sys.exit(1)
    _save_cache(cookies)
    print(f"OK. Cookie saved to {CACHE_FILE} and validated against Overleaf.")


def cmd_doctor(args):
    """Diagnostic dump: show every check the auth chain runs and its result."""
    print(f"=== overleaf-sync-now doctor ===\n")
    print(f"Data dir:           {CACHE_DIR}")
    print(f"Cookie cache:       {CACHE_FILE} ({'present' if CACHE_FILE.exists() else 'MISSING'})")
    print(f"State file:         {STATE_FILE} ({'present' if STATE_FILE.exists() else 'MISSING'})")
    print(f"Project index:      {INDEX_FILE} ({'present' if INDEX_FILE.exists() else 'MISSING'})")
    print(f"Playwright profile: {PLAYWRIGHT_PROFILE} ({'present' if PLAYWRIGHT_PROFILE.exists() else 'MISSING'})")
    print()

    cached = _load_cache()
    if cached:
        names = sorted(cached.keys())
        has_session = SESSION_COOKIE in cached
        print(f"[1] Cached cookies: {len(names)} cookie(s); {SESSION_COOKIE}: {'yes' if has_session else 'no'}")
        if has_session:
            print(f"    -> Validating against Overleaf...")
            valid = _validate_cookies(cached)
            print(f"    -> Result: {'OK' if valid else 'INVALID (rejected by /project)'}")
    else:
        print("[1] Cached cookies: NONE")
    print()

    # Rookie (Chrome 127+ friendly)
    try:
        import rookiepy
        print(f"[2a] rookiepy: installed")
        for fn_name in ("chrome", "edge", "brave", "vivaldi", "chromium", "firefox"):
            fn = getattr(rookiepy, fn_name, None)
            if not fn:
                continue
            try:
                raw = fn(["overleaf.com", ".overleaf.com", "www.overleaf.com"])
                cookies = {c["name"]: c["value"] for c in raw}
                if SESSION_COOKIE in cookies:
                    print(f"     {fn_name:10s}: {SESSION_COOKIE} found ({cookies[SESSION_COOKIE][:10]}...)")
                else:
                    print(f"     {fn_name:10s}: no overleaf.com cookies (not logged in here?)")
            except Exception as e:
                print(f"     {fn_name:10s}: error - {type(e).__name__}: {e}")
    except ImportError:
        print("[2a] rookiepy: not installed (recommended on Windows for Chrome 127+; `pip install rookiepy`)")
    print()

    try:
        import browser_cookie3
        print(f"[2b] browser_cookie3: installed (v{getattr(browser_cookie3, '__version__', '?')})")
        for fn_name in ("chrome", "edge", "brave", "vivaldi", "chromium", "opera", "firefox", "librewolf"):
            fn = getattr(browser_cookie3, fn_name, None)
            if not fn:
                print(f"    {fn_name:10s}: function not exported")
                continue
            try:
                cj = fn(domain_name="overleaf.com")
                cookies = {c.name: c.value for c in cj}
                if SESSION_COOKIE in cookies:
                    print(f"    {fn_name:10s}: {SESSION_COOKIE} found ({cookies[SESSION_COOKIE][:10]}...)")
                else:
                    print(f"    {fn_name:10s}: no overleaf.com cookies (not logged in here?)")
            except Exception as e:
                print(f"    {fn_name:10s}: error - {type(e).__name__}: {e}")
    except ImportError:
        print("[2b] browser_cookie3: NOT INSTALLED — run `pip install browser-cookie3` or reinstall")
    print()

    pw = _try_playwright_profile()
    if pw and SESSION_COOKIE in pw:
        print(f"[3] Playwright profile: {SESSION_COOKIE} found")
    elif PLAYWRIGHT_PROFILE.exists():
        print("[3] Playwright profile: present but no usable overleaf.com cookies")
    else:
        print("[3] Playwright profile: not installed (this is fine; only needed if browser_cookie3 fails)")
    print()

    # Best-available cookies
    best = _resolve_cookies(interactive=False)
    if best:
        print(f"[4] Auth resolution: WOULD SUCCEED via the chain above")
    else:
        print("[4] Auth resolution: WOULD FAIL.")
        print()
        print("AGENT RECOVERY (do not just tell the user to 'log in' - on Windows + Chrome 130+")
        print("the browser already has the cookie but app-bound encryption blocks every automatic")
        print("extractor; only manual paste works):")
        print()
        print("  1. Ask the user: 'Open https://www.overleaf.com in your browser (already logged in).")
        print("     Press F12 -> Application tab -> Cookies -> https://www.overleaf.com -> find the")
        print("     row named overleaf_session2 -> copy its Value (long string starting with s%3A).")
        print("     Paste it.'")
        print("  2. Take their pasted value as <COOKIE>.")
        print("  3. Run: overleaf-sync-now save-cookie \"<COOKIE>\"")
        print("  4. Verify: overleaf-sync-now status")


def cmd_uninstall(args):
    print("=== Uninstalling overleaf-sync-now skill ===")
    for tool, target in SKILL_TARGETS.items():
        if target.exists() or target.is_symlink():
            _remove_existing_target(target)
            print(f"  - {tool}: removed {target}")
    if CLAUDE_SETTINGS.exists():
        with open(CLAUDE_SETTINGS) as f:
            settings = json.load(f)
        hooks = settings.get("hooks", {}).get("PreToolUse", [])
        cleaned = []
        for entry in hooks:
            entry["hooks"] = [
                h for h in entry.get("hooks", [])
                if not _is_our_hook(h.get("command", ""))
            ]
            if entry["hooks"]:
                cleaned.append(entry)
        if "hooks" in settings:
            settings["hooks"]["PreToolUse"] = cleaned
        with open(CLAUDE_SETTINGS, "w") as f:
            json.dump(settings, f, indent=2)
        print("  - Claude Code hook removed")
    print(f"  - Cookies and state preserved at {CACHE_DIR} (delete manually if desired)")


def cmd_review_server(args):
    host = "127.0.0.1"
    port = 8765

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--host" and i + 1 < len(args):
            host = args[i + 1]
            i += 2
            continue
        if arg == "--port" and i + 1 < len(args):
            try:
                port = int(args[i + 1])
            except ValueError as exc:
                raise SystemExit("ERROR: --port must be an integer.") from exc
            i += 2
            continue
        raise SystemExit("Usage: review-server [--host 127.0.0.1] [--port 8765]")

    print(f"Starting review server on http://{host}:{port}")
    print("Use the localhost UI to stage a .tex file, import JSON suggestions,")
    print("accept/reject them, and publish only the approved edits.")
    try:
        from .review.server import run_review_server
    except ModuleNotFoundError as exc:
        if exc.name in {"fastapi", "uvicorn"}:
            print(
                "ERROR: review-server dependencies are not installed in this Python environment.\n"
                "Reinstall or upgrade the package so FastAPI and Uvicorn are available.\n"
                "Examples:\n"
                "  pip install -e .\n"
                "  uv tool install --reinstall .",
                file=sys.stderr,
            )
            sys.exit(1)
        raise

    run_review_server(host=host, port=port)


def _tree_counts(root):
    files = 0
    dirs = 0
    for _, dirnames, filenames in os.walk(root):
        dirs += len(dirnames)
        files += len(filenames)
    return files, dirs


def cmd_review_clean(args):
    dry_run = False
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--dry-run":
            dry_run = True
            i += 1
            continue
        raise SystemExit("Usage: review-clean [--dry-run]")

    if not REVIEW_DIR.exists():
        print(f"No review artifacts found at {REVIEW_DIR}")
        return

    files, dirs = _tree_counts(REVIEW_DIR)
    print(f"Review artifact root: {REVIEW_DIR}")
    print(f"Contains: {files} file(s), {dirs} directorie(s)")
    if dry_run:
        print("Dry run only. Nothing deleted.")
        return

    shutil.rmtree(REVIEW_DIR)
    print("Removed all generated staged-review artifacts.")
    print("Preserved: cookies, auth state, project links, and Dropbox/Overleaf source files.")


# -------- entry --------

COMMANDS = {
    "install": cmd_install,
    "uninstall": cmd_uninstall,
    "setup": cmd_setup,
    "login": cmd_login,
    "save-cookie": cmd_save_cookie,
    "link": cmd_link,
    "sync": cmd_sync,
    "status": cmd_status,
    "doctor": cmd_doctor,
    "hook": cmd_hook,
    "review-server": cmd_review_server,
    "review-clean": cmd_review_clean,
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(1)
    COMMANDS[sys.argv[1]](sys.argv[2:])


if __name__ == "__main__":
    main()
