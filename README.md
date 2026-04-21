# overleaf-sync-now

`overleaf-sync-now` helps you use Overleaf, Dropbox, and local AI tools without accidentally editing an old copy of your paper or applying model suggestions you have not reviewed.

In plain language:

1. It pulls the latest Overleaf version into your Dropbox folder.
2. It makes a safe review copy of a `.tex` file.
3. Codex CLI or Claude CLI writes suggestions for that review copy.
4. You accept, reject, or edit the suggestions in a local web page.
5. Only the accepted changes are written back to your Dropbox-backed Overleaf file.

The tool does not use an LLM API. You run Codex or Claude yourself. The local web page only helps you create the prompt, import the JSON suggestions, review them, and publish accepted edits.

This repository is self-contained. It includes the `overleaf-sync-now` Python package under `src/`, so installing from this folder includes the review UI, sync commands, prompt handling, cleanup command, and the latest code changes.

## Basic workflow

This is the whole workflow at a high level:

1. Set up Overleaf with Dropbox sync, and make sure your project appears in `Dropbox/Apps/Overleaf/<project-name>/`.
2. Open the review UI, point the tool at a `.tex` file, and press `Stage Latest File`.
3. Use the default review options or enter your own instructions, then press `Copy Prompt`.
4. Paste the copied prompt into Claude CLI or Codex CLI and let it write the suggestions file.
5. When Claude or Codex is done, return to the UI and press `Import Suggestions File`.
6. Accept, reject, or edit the suggestions, then press `Publish Accepted Changes` when you are ready.

Note that each review run creates new local files for that run. Use `overleaf-sync-now review-clean` when you want to clean up old staged copies, suggestion JSON files, and review history.

The sections below explain each step in more detail.

## Who this is for

This is useful if:

- You write LaTeX papers in Overleaf.
- You use Overleaf's Dropbox sync.
- You also use Codex CLI, Claude CLI, or another local AI coding agent.
- You want AI suggestions, but you want to approve them before they touch your Overleaf project.
- You switch between Overleaf web editing and local AI editing.

This is probably not useful if:

- You do not use Overleaf Dropbox sync.
- You want the tool to call an LLM API directly.
- You want a full replacement for Overleaf, Dropbox, or Git.
- You need multi-file review runs. The current review UI is designed around one `.tex` file at a time.

## Important terms

- `Sync`: ask Overleaf to send its latest web version to Dropbox now.
- `Stage`: copy a `.tex` file into a safe review folder.
- `Suggestion`: one proposed edit from Codex or Claude.
- `Accept`: mark a suggestion you want to apply.
- `Reject`: mark a suggestion you do not want.
- `Publish`: write accepted suggestions back to the real Dropbox-backed `.tex` file.

The real source file is not changed until you click `Publish Accepted Changes`.

## Requirements

- Python 3.8 or newer.
- An Overleaf account with Dropbox sync enabled.
- Dropbox installed on your computer.
- An Overleaf project already synced into a path like `<Dropbox>/Apps/Overleaf/<project-name>/`.
- Codex CLI or Claude CLI if you want AI-generated suggestions.

On Windows with Chrome 130 or newer, normal browser cookie extraction may fail. Use:

```powershell
overleaf-sync-now login
```

That opens a controlled browser. Log into Overleaf there once, and the tool can reuse that session later.

## Install

### If you cloned this repository

Open PowerShell in the repository folder and run:

```powershell
py -m pip install -e .
overleaf-sync-now install
```

The final `.` in `py -m pip install -e .` is required. It means "install this folder."

If you use `uv`, you can install with:

```powershell
uv tool install --reinstall .
overleaf-sync-now install
```

### If you install from GitHub

Replace the URL if the repository is published somewhere else:

```powershell
uv tool install --reinstall --from git+https://github.com/hanlulong/overleaf-sync-now.git overleaf-sync-now
overleaf-sync-now install
```

After install, restart Claude Code or Codex so they can see the installed skill file. Claude Code also needs a restart for the automatic sync hook to start working.

## First-time setup

Run:

```powershell
overleaf-sync-now login
```

A browser window opens. Log into Overleaf in that window. When the command finishes, verify setup with:

```powershell
overleaf-sync-now status
```

If something is wrong, run:

```powershell
overleaf-sync-now doctor
```

If the normal login flow cannot work on your machine, you can manually save an Overleaf session cookie:

```powershell
overleaf-sync-now save-cookie "<overleaf_session2-cookie-value>"
```

## Quick start: review a paper with AI suggestions

Start the local review UI:

```powershell
overleaf-sync-now review-server
```

Open this page in your browser:

```text
http://127.0.0.1:8765
```

The UI runs only on your computer by default. It uses FastAPI and Uvicorn as a small local web server. It is not an LLM API.

### Step 1: stage a `.tex` file

In the UI:

1. Paste the full path to your Dropbox-backed `.tex` file.
2. Click `Stage Latest File`.

Example path:

```text
C:\Users\you\Dropbox\Apps\Overleaf\My Paper\main.tex
```

The tool first tries to pull the latest version from Overleaf into Dropbox. Then it creates a review copy. Codex or Claude will review that copy, not the live source file.

### Step 2: copy the AI prompt

Choose what kind of review you want:

- `Grammar`: only clear grammar errors.
- `Style`: wording, clarity, flow, and concision.
- `Content`: argument, evidence, logic, meaning, and interpretation.
- `Instructions`: your own custom instructions.
- `Quick Mode`: the default mode. The model reviews the file itself and writes one JSON file.
- `Ignore Rejected History`: tells the model not to repeat suggestions you already rejected for this file.

Click:

```text
Copy Prompt
```

Then paste the prompt into Codex CLI or Claude CLI.

The prompt tells the model where the staged file is and where it must write `suggestions.json`.

### Step 3: run Codex or Claude

Start Codex or Claude the way you normally do, paste the copied prompt, and let it finish.

The model should write a JSON file into the review run folder. It should not edit the staged `.tex` file directly.

### Step 4: import suggestions

When the model is done, return to the review UI and click:

```text
Import Suggestions File
```

The UI reads the JSON file directly from disk.

### Step 5: accept, reject, or edit

For each suggestion, you can:

- Click `Accept`.
- Click `Reject`.
- Edit the replacement text and click `Save Edit`.
- Click `Reset` to move it back to pending.
- Filter the queue by grammar, style, or content.

When all suggestions are accepted or rejected, the UI shows an all-done state.

### Step 6: publish accepted changes

Click:

```text
Publish Accepted Changes
```

Only accepted suggestions are written back to the real Dropbox-backed `.tex` file. You can publish accepted suggestions even if some other suggestions are still pending.

Dropbox then syncs the edited file back to Overleaf.

## If you only want to sync

You can use the sync helper without using the review UI.

From inside an Overleaf Dropbox project:

```powershell
overleaf-sync-now sync .
```

Or pass a folder:

```powershell
overleaf-sync-now sync "C:\Users\you\Dropbox\Apps\Overleaf\My Paper"
```

The tool automatically maps folders under:

```text
<Dropbox>/Apps/Overleaf/<project-name>/
```

to the matching Overleaf project.

If the local folder name does not match the Overleaf project name, link it manually:

```powershell
overleaf-sync-now link <overleaf-project-id> "C:\Users\you\Dropbox\Apps\Overleaf\Local Folder Name"
```

## Prompt options explained

### Grammar

Grammar mode is intentionally strict.

The model is told to find all grammar mistakes, but every returned grammar suggestion must be unambiguous. A reader should not reasonably disagree that it is a grammar mistake.

Examples that can qualify:

- Subject-verb disagreement.
- Duplicated words.
- A missing required verb.
- Broken sentence structure.

Examples that should not be returned as grammar:

- A wording preference.
- A debatable style rewrite.
- An optional omitted `that`.
- A change that only sounds smoother.

If there are no clear grammar mistakes, the model should return no grammar suggestions.

### Style

Style mode is for wording improvements that materially improve clarity, flow, or concision. It should not return near-synonyms or changes that are only personal taste.

### Content

Content mode is for substantive issues. Use it for problems in logic, evidence, interpretation, argument, or meaning. Do not use it for ordinary wording changes.

### Instructions

Use `Instructions` for anything specific to your paper.

If Grammar, Style, and Content are all unchecked, the Instructions box becomes the full custom prompt. The UI still supplies the required file paths and JSON format.

### Quick Mode and Team Mode

Quick Mode is on by default. This is the simplest and usually best option.

If you turn Quick Mode off, the prompt tells Codex or Claude to use agent teams or parallel chunk-review subtasks if the tool supports that. Use this only for longer documents or when you explicitly want a more involved review.

### Rejected history

When you reject a suggestion, the tool remembers it for that source file.

If `Ignore Rejected History` is enabled, the prompt includes those rejected suggestions and tells the model not to repeat them or close variants.

## Suggestion JSON format

The preferred JSON format is:

```json
[
  {
    "original_text": "exact text from the staged file",
    "replacement_text": "proposed replacement text",
    "rationale": "one concise reason",
    "category": "grammar"
  }
]
```

`category` must be one of:

```text
grammar
style
content
```

The importer also accepts this shape:

```json
{
  "suggestions": [
    {
      "original_text": "exact text from the staged file",
      "replacement_text": "proposed replacement text",
      "rationale": "one concise reason",
      "category": "style"
    }
  ]
}
```

The most important rule is that `original_text` must match the staged file exactly. The tool uses that text to know where the edit should go.

The importer also accepts these common aliases:

- `original`
- `replacement`
- `corrected`
- `explanation`
- `type`
- `start`
- `end`
- `start_offset`
- `end_offset`

Suggestions must not overlap.

## What happens if Overleaf changes during review?

This can happen if you or a coauthor edits the paper in Overleaf after you staged the file.

When you publish, the tool:

1. Syncs from Overleaf again when possible.
2. Checks whether the Dropbox-backed source changed after staging.
3. Tries to safely rebase the accepted suggestions onto the current file.
4. Publishes if it can prove the suggestions still apply to the right text.
5. Blocks publish if the anchors are ambiguous or no longer match.

If publish is blocked, start a new review run from the latest synced file.

## Clean up generated review files

Each review run creates local files, including a staged `.tex` copy and a `suggestions.json` file. The temporary prompt backup `.txt` is deleted automatically after a successful `Import Suggestions File`, but old run folders and review state remain so you can reopen recent runs.

Preview what would be deleted:

```powershell
overleaf-sync-now review-clean --dry-run
```

Delete all generated review artifacts:

```powershell
overleaf-sync-now review-clean
```

This does not delete your Dropbox files. It does not delete your Overleaf projects. It also preserves cookies, auth state, project links, and project index data.

By default, review files are stored under:

```text
~/.overleaf-sync/review/
```

If `OVERLEAF_SYNC_DATA_DIR` is set, they are stored under:

```text
%OVERLEAF_SYNC_DATA_DIR%\review\
```

## Command reference

```text
overleaf-sync-now install
overleaf-sync-now login
overleaf-sync-now setup
overleaf-sync-now save-cookie <value>
overleaf-sync-now sync [folder]
overleaf-sync-now status [folder]
overleaf-sync-now doctor
overleaf-sync-now link <project_id> [folder]
overleaf-sync-now hook
overleaf-sync-now review-server [--host 127.0.0.1] [--port 8765]
overleaf-sync-now review-clean [--dry-run]
overleaf-sync-now uninstall
```

What each command does:

- `install`: installs Claude/Codex skill files and the Claude Code sync hook.
- `login`: opens a browser for Overleaf authentication.
- `setup`: tries the automatic authentication flow.
- `save-cookie`: saves a manually copied Overleaf session cookie.
- `sync`: pulls the latest Overleaf web edits into Dropbox.
- `status`: checks authentication and project lookup.
- `doctor`: prints detailed troubleshooting information.
- `link`: manually links a local folder to an Overleaf project ID.
- `hook`: internal Claude Code hook entry point.
- `review-server`: starts the local review UI.
- `review-clean`: removes generated review artifacts.
- `uninstall`: removes installed skills and hooks, but keeps cookies.

## Where files are installed

Runtime state is stored in your user profile:

```text
~/.overleaf-sync/
```

Older installs may use:

```text
~/.claude/overleaf-data/
```

You can override the data directory:

```powershell
$env:OVERLEAF_SYNC_DATA_DIR = "C:\path\to\data-dir"
```

Installed skill and hook locations:

```text
~/.claude/skills/overleaf/SKILL.md
~/.codex/skills/overleaf/SKILL.md
~/.claude/settings.json
```

## Troubleshooting

### `pip install -e` says `-e option requires 1 argument`

Use:

```powershell
py -m pip install -e .
```

The final `.` is required.

### `No valid Overleaf cookies`

Run:

```powershell
overleaf-sync-now login
overleaf-sync-now status
```

If that still fails:

```powershell
overleaf-sync-now doctor
```

### `review-server` says FastAPI or Uvicorn is missing

Reinstall the package in the Python environment you are using:

```powershell
py -m pip install -e .
```

Or, if you installed with `uv`:

```powershell
uv tool install --reinstall .
```

### Suggestions fail to import

Check for these problems:

- The model wrote markdown instead of raw JSON.
- The JSON has comments or a trailing semicolon.
- `original_text` does not exactly match the staged file.
- Two suggestions edit overlapping text.
- The model edited LaTeX commands, labels, citations, or equations instead of prose.

Fix the JSON file and click `Import Suggestions File` again.

### Publish is blocked

The source file changed after staging, and the tool could not safely apply the accepted suggestions to the new version.

Create a new review run from the latest synced file.

### The terminal prints request logs on every UI action

Current versions start the local server with access logs disabled. If you still see per-request logs, reinstall from the latest checkout:

```powershell
py -m pip install -e .
```

Then restart:

```powershell
overleaf-sync-now review-server
```

## Security

The cached Overleaf session cookie gives access to your Overleaf account. Treat it like a password.

Do not commit or share:

```text
~/.overleaf-sync/cookies.json
~/.claude/overleaf-data/cookies.json
```

The review UI binds to `127.0.0.1` by default, so it is local to your machine unless you explicitly pass another host.

## Development

Install in editable mode:

```powershell
py -m pip install -e .
```

Launch the review UI:

```powershell
overleaf-sync-now review-server
```

Clean generated review files after testing:

```powershell
overleaf-sync-now review-clean --dry-run
overleaf-sync-now review-clean
```

## License

MIT. See [LICENSE](LICENSE).
