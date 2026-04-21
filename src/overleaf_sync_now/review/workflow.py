"""Core review workflow: staging, suggestion import, and publish."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
import uuid
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from ..cli import (
    AuthExpired,
    CACHE_DIR,
    MANUAL_WAIT_SECONDS,
    RateLimited,
    find_linked_folder,
    mark_synced,
    trigger_sync,
)
from .store import ReviewStore


class ReviewError(RuntimeError):
    """Base class for review workflow errors."""


class ValidationError(ReviewError):
    """Invalid review input."""


class ConflictError(ReviewError):
    """The live source changed after review started."""


_REBASE_CONTEXT_WINDOW = 80


def _store() -> ReviewStore:
    return ReviewStore(CACHE_DIR / "review")


def prompt_template() -> str:
    return (
        "Create a review run first. Then use the run-specific prompt so Codex or Claude "
        "writes suggestions to that run's JSON file.\n\n"
        "Expected suggestion schema:\n\n"
        "[\n"
        "  {\n"
        '    "original_text": "exact text from the document",\n'
        '    "replacement_text": "the suggested replacement",\n'
        '    "rationale": "one concise reason",\n'
        '    "category": "style"\n'
        "  }\n"
        "]\n\n"
        "Rules:\n"
        "- Do not emit markdown.\n"
        "- Keep suggestions in document order.\n"
        "- Do not modify LaTeX commands, citations, labels, or math unless explicitly requested.\n"
        "- Use exact original text so the importer can locate the span.\n"
        "- Ask for a comprehensive sweep of the whole document, not just a few examples.\n"
        "- Quick mode is the default. Only add a team-of-agents chunking strategy when quick mode is turned off.\n"
        "- If Grammar, Style, and Content are all unchecked, provide a custom brief in Instructions; the tool will still generate the correct file-writing and JSON-format prompt.\n"
    )


def build_review_prompt(
    staged_path: str,
    suggestions_path: str,
    review_dimensions: Optional[Sequence[str]] = None,
    extra_instructions: str = "",
    quick_mode: bool = True,
    rejected_history: Optional[Sequence[Dict[str, object]]] = None,
) -> str:
    dimensions = normalize_review_dimensions(
        review_dimensions,
        allow_empty=bool(extra_instructions.strip()),
    )
    has_preset_dimensions = bool(dimensions)
    categories_line = ", ".join(dimensions) if dimensions else "custom instructions only"
    category_guidance = _review_category_guidance(dimensions) if dimensions else (
        "No preset review dimensions were selected. Treat the user instructions below as the full review brief. "
        "Use the JSON schema and formatting requirements exactly, and choose the most appropriate category for each suggestion "
        "unless the user instructions tell you to constrain categories further."
    )
    prompt_file_path = str(_prompt_file_path_for_suggestions(Path(suggestions_path)))
    extra_block = ""
    rejected_block = ""
    strategy_heading = "## Execution Mode\n\n### Quick Mode\n\n"
    strategy_block = (
        "- Review the document yourself in a single pass.\n"
        "- Write one consolidated JSON file.\n"
        "- Do not launch agent teams, parallel subtasks, or chunk-level workers for this run.\n\n"
    )
    if not quick_mode:
        strategy_heading = "## Execution Mode\n\n### Team Mode\n\n"
        strategy_block = (
            "- Quick mode is off.\n"
            "- You must actually launch agent teams or parallel subtasks if your environment supports delegation. Do not merely describe or simulate delegation.\n"
            "- Your first substantive action should be to launch the chunk-review workers.\n"
            "- Launch at least 2 chunk-review workers plus 1 consolidator for a normal-length document, and more workers for longer documents.\n"
            "- Break the staged file into contiguous, non-overlapping sections.\n"
            "- Assign each section to a separate agent or subtask.\n"
            "- Have each agent produce candidate suggestions only for its own section.\n"
            "- Use one final consolidator to merge all chunk-level suggestions into the single JSON array written to the file path above.\n"
            "- The consolidator must deduplicate suggestions, remove overlaps across chunk boundaries, normalize categories, and sort the final JSON array in document order.\n\n"
        )
    if extra_instructions.strip():
        extra_block = (
            "## Instructions\n\n"
            f"{extra_instructions.strip()}\n\n"
            "Follow those instructions as long as they do not conflict with the file-writing and JSON-shape requirements below.\n\n"
        )
    if rejected_history:
        rejected_lines = []
        for item in rejected_history:
            category = str(item.get("category", "style"))
            original = str(item.get("original_text", ""))
            replacement = str(item.get("replacement_text", ""))
            rejected_lines.append(
                f"- [{category}] Avoid repeating this rejected suggestion:\n"
                f"  - Original: {original!r}\n"
                f"  - Rejected replacement: {replacement!r}"
            )
        rejected_block = (
            "## Previously Rejected Suggestions To Avoid\n\n"
            "The user has previously rejected the following suggestions for this same source file. "
            "Do not repeat them or close paraphrases of them unless the user explicitly asks you to revisit them.\n\n"
            f"{chr(10).join(rejected_lines)}\n\n"
        )
    return (
        "# Overleaf Review Task\n\n"
        "## Files\n\n"
        f"- Staged LaTeX file: `{staged_path}`\n"
        f"- Suggestions JSON output: `{suggestions_path}`\n"
        f"- Prompt backup text file: `{prompt_file_path}`\n\n"
        "## First Steps\n\n"
        f"1. Before doing the review, save this entire prompt text verbatim to `{prompt_file_path}`.\n"
        "2. If your context is compacted later, reopen that text file and continue from it.\n"
        f"3. Review the staged file for these dimensions: {categories_line}.\n"
        "4. Create or overwrite the suggestions JSON file.\n\n"
        "## Review Scope\n\n"
        f"{category_guidance}\n\n"
        f"{strategy_heading}"
        f"{strategy_block}"
        "## Quality Bar\n\n"
        "- Be comprehensive, but stay selective.\n"
        "- Sweep the entire document from top to bottom.\n"
        f"- Include all worthwhile, non-overlapping suggestions in the {'requested review dimensions' if has_preset_dimensions else 'user-defined review brief'}.\n"
        "- Do not stop after a small sample.\n"
        "- Do not pad the output with low-value or debatable rewrites.\n"
        "- Prefer fewer, higher-confidence suggestions over many marginal ones.\n"
        "- Skip cosmetic rewrites, near-synonyms, and changes that do not materially improve correctness, clarity, or substance.\n\n"
        f"{extra_block}"
        f"{rejected_block}"
        "## Output Schema\n\n"
        "Write a JSON array to the suggestions output file. Use this object format for every suggestion:\n\n"
        "```json\n"
        "{\n"
        '  "original_text": "exact text from the staged file",\n'
        '  "replacement_text": "proposed replacement text",\n'
        '  "rationale": "one concise reason",\n'
        '  "category": "grammar | style | content"\n'
        "}\n"
        "```\n\n"
        "## Hard Requirements\n\n"
        "- Keep suggestions in the order they appear in the document.\n"
        "- The `original_text` must match the file exactly.\n"
        "- Do not write markdown or code fences into the JSON output file.\n"
        "- Do not edit the staged LaTeX file itself.\n"
        "- Do not edit LaTeX commands, bibliography commands, labels, cross-references, environments, or equations unless explicitly requested.\n"
        "- Focus on prose improvements around the LaTeX rather than LaTeX syntax changes.\n"
        "- Set `category` to one of: `grammar`, `style`, `content`.\n"
        f"- {'Only include categories that were requested above.' if has_preset_dimensions else 'Follow the user instructions for scope; if they do not constrain categories, use whichever of `grammar`, `style`, or `content` best fits each suggestion.'}\n"
        "- If `grammar` is requested, two non-negotiables apply: find all grammar mistakes that meet the strict correctness bar, and every grammar suggestion must be unambiguous enough that its rejection probability is essentially zero. Do not return something for the sake of returning it. Subject-verb disagreement, duplicated words, or a missing required verb can qualify; a debatable rewrite cannot. For example, omitting the word `that` is often debatable and should not be returned as grammar. If there are no clear grammar mistakes, return no grammar suggestions.\n"
        "- Do not mislabel style changes as grammar. Reserve `grammar` for genuine correctness problems, not preference or tone.\n"
        "- Category discipline matters. Use `content` only for substantive argument, logic, evidence, or meaning issues, never for local wording or line edits.\n"
        "- Use `style` only for material clarity or flow improvements, not for personal preference or nearly equivalent alternatives.\n"
        "- Do not emit overlapping suggestions.\n"
        "- If no changes are needed, write `[]`.\n\n"
        "## Final Response\n\n"
        "- After writing the files, reply with one short confirmation sentence only.\n"
    )


def list_review_runs() -> List[Dict[str, object]]:
    return _store().list_runs()


def list_rejected_suggestions_for_source(source_path: str, limit: int = 50) -> List[Dict[str, object]]:
    return _store().list_rejected_suggestions(source_path, limit=limit)


def create_review_run(source_path: str, sync_before_stage: bool = True) -> Dict[str, object]:
    source = Path(source_path).expanduser().resolve()
    if not source.exists():
        raise ValidationError(f"Source file does not exist: {source}")
    if source.suffix.lower() != ".tex":
        raise ValidationError("Only .tex files are supported in the current review workflow.")

    try:
        linked_folder, project_id = find_linked_folder(source)
    except RuntimeError as exc:
        raise ReviewError(
            "Could not resolve the linked Overleaf project because this machine "
            "does not have a valid Overleaf session yet. Run `overleaf-sync-now login`, "
            "verify with `overleaf-sync-now status`, then retry staging."
        ) from exc
    if sync_before_stage and project_id:
        _sync_project(project_id)

    text = source.read_text(encoding="utf-8", errors="strict")
    run_id = uuid.uuid4().hex
    store = _store()
    run_dir = store.runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    staged_path = run_dir / source.name
    shutil.copyfile(source, staged_path)

    now = time.time()
    run = {
        "id": run_id,
        "source_path": str(source),
        "staged_path": str(staged_path),
        "linked_folder": str(linked_folder) if linked_folder else None,
        "project_id": project_id,
        "base_hash": _hash_text(text),
        "status": "draft",
        "created_at": now,
        "updated_at": now,
        "published_at": None,
    }
    store.create_run(run)
    return get_review_run(run_id)


def get_review_run(run_id: str) -> Dict[str, object]:
    run = _store().get_run(run_id)
    if run is None:
        raise ValidationError(f"Unknown review run: {run_id}")

    staged_path = Path(str(run["staged_path"]))
    source_path = Path(str(run["source_path"]))
    suggestions_path = _suggestions_path_for_staged(staged_path)
    staged_text = staged_path.read_text(encoding="utf-8", errors="strict")
    suggestions = [dict(item) for item in run["suggestions"]]
    preview_text = _apply_suggestions(
        staged_text,
        [item for item in suggestions if item["status"] == "accepted"],
    )
    current_source_text = source_path.read_text(encoding="utf-8", errors="strict")

    for suggestion in suggestions:
        suggestion["context_before"] = staged_text[max(0, suggestion["start_offset"] - 120): suggestion["start_offset"]]
        suggestion["context_after"] = staged_text[
            suggestion["end_offset"]: min(len(staged_text), suggestion["end_offset"] + 120)
        ]

    run["suggestions"] = suggestions
    run["staged_text"] = staged_text
    run["preview_text"] = preview_text
    run["suggestions_path"] = str(suggestions_path)
    run["suggestions_file_exists"] = suggestions_path.exists()
    run["has_publishable_suggestions"] = any(item["status"] == "accepted" for item in suggestions)
    run["source_changed_locally"] = _hash_text(current_source_text) != str(run["base_hash"])
    run["rejected_history_count"] = _store().count_rejected_suggestions(str(run["source_path"]))
    return run


def import_suggestions(run_id: str, payload: Iterable[Dict[str, object]]) -> Dict[str, object]:
    run = get_review_run(run_id)
    staged_text = str(run["staged_text"])
    resolved = _resolve_suggestions(staged_text, payload)
    _store().replace_suggestions(run_id, resolved)
    return get_review_run(run_id)


def import_suggestions_file(run_id: str) -> Dict[str, object]:
    run = get_review_run(run_id)
    suggestions_path = Path(str(run["suggestions_path"]))
    if not suggestions_path.exists():
        raise ValidationError(
            f"Suggestions file not found: {suggestions_path}. Run Codex or Claude with the copied prompt first."
        )
    try:
        raw = json.loads(suggestions_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValidationError(
            f"Suggestions file is not valid JSON: {suggestions_path}. Overwrite it with a clean JSON array and retry."
        ) from exc
    payload = _extract_suggestion_payload(raw)
    updated_run = import_suggestions(run_id, payload)
    _delete_prompt_backup_for_suggestions(suggestions_path)
    return updated_run


def set_suggestion_status(run_id: str, suggestion_id: str, status: str) -> Dict[str, object]:
    return update_suggestion(run_id, suggestion_id, status=status)


def update_suggestion(
    run_id: str,
    suggestion_id: str,
    *,
    status: Optional[str] = None,
    replacement_text: Optional[str] = None,
    category: Optional[str] = None,
) -> Dict[str, object]:
    run = get_review_run(run_id)
    current = next((item for item in run["suggestions"] if item["id"] == suggestion_id), None)
    if current is None:
        raise ValidationError(f"Unknown suggestion: {suggestion_id}")

    fields: Dict[str, object] = {}
    if status is not None:
        if status not in {"pending", "accepted", "rejected"}:
            raise ValidationError(f"Unsupported suggestion status: {status}")
        fields["status"] = status
    if replacement_text is not None:
        if not isinstance(replacement_text, str):
            raise ValidationError("replacement_text must be a string.")
        fields["replacement_text"] = replacement_text
    if category is not None:
        normalized_category = str(category).strip().lower()
        if normalized_category not in {"grammar", "style", "content"}:
            raise ValidationError(f"Unsupported suggestion category: {category}")
        fields["category"] = normalized_category
    if not fields:
        raise ValidationError("No suggestion updates were provided.")
    _store().update_suggestion(run_id, suggestion_id, fields)
    updated_run = get_review_run(run_id)
    updated = next((item for item in updated_run["suggestions"] if item["id"] == suggestion_id), None)
    if updated is not None:
        _sync_rejected_history(str(run["source_path"]), current, updated)
        return get_review_run(run_id)
    return updated_run


def _sync_rejected_history(
    source_path: str,
    previous: Dict[str, object],
    current: Dict[str, object],
) -> None:
    old_rejected = _rejected_history_entry(previous) if previous.get("status") == "rejected" else None
    new_rejected = _rejected_history_entry(current) if current.get("status") == "rejected" else None

    if old_rejected and (not new_rejected or _rejected_history_key(old_rejected) != _rejected_history_key(new_rejected)):
        _store().delete_rejected_suggestion(source_path, old_rejected)
    if new_rejected:
        _store().record_rejected_suggestion(source_path, new_rejected)


def _rejected_history_entry(suggestion: Dict[str, object]) -> Dict[str, object]:
    return {
        "original_text": suggestion["original_text"],
        "replacement_text": suggestion["replacement_text"],
        "rationale": suggestion.get("rationale", ""),
        "category": suggestion.get("category", "style"),
    }


def _rejected_history_key(suggestion: Dict[str, object]) -> Tuple[str, str]:
    return (
        str(suggestion["original_text"]),
        str(suggestion["replacement_text"]),
    )


def publish_review_run(run_id: str, sync_before_publish: bool = True) -> Dict[str, object]:
    run = get_review_run(run_id)
    source_path = Path(str(run["source_path"]))
    staged_path = Path(str(run["staged_path"]))
    project_id = run.get("project_id")
    if sync_before_publish and project_id:
        _sync_project(str(project_id))

    current_text = source_path.read_text(encoding="utf-8", errors="strict")
    current_hash = _hash_text(current_text)
    suggestions = [dict(item) for item in run["suggestions"]]
    if current_hash != run["base_hash"]:
        try:
            suggestions = _rebase_suggestions_to_target(
                str(run["staged_text"]),
                current_text,
                suggestions,
            )
        except ConflictError as exc:
            raise ConflictError(
                "The Dropbox-backed source changed after this review run was staged. "
                "This usually means Overleaf or another local edit updated the file during review. "
                "A conservative automatic rebase could not verify that the accepted changes still land on the right text. "
                "Start a new review run from the latest synced file before publishing more changes."
            ) from exc

    accepted = [item for item in suggestions if item["status"] == "accepted"]
    if not accepted:
        raise ValidationError("There are no accepted suggestions to publish yet.")

    updated_text = _apply_suggestions(current_text, accepted)
    source_path.write_text(updated_text, encoding="utf-8")
    staged_path.write_text(updated_text, encoding="utf-8")

    remaining = [dict(item) for item in suggestions if item["status"] != "accepted"]
    remapped = _remap_suggestions_after_publish(remaining, accepted)
    published_at = time.time()
    status = "in_review" if any(item["status"] == "pending" for item in remapped) else "published"
    _store().rewrite_run_after_publish(
        run_id,
        base_hash=_hash_text(updated_text),
        status=status,
        published_at=published_at,
        suggestions=remapped,
    )
    return get_review_run(run_id)


def _resolve_suggestions(staged_text: str, payload: Iterable[Dict[str, object]]) -> List[Dict[str, object]]:
    items = list(payload)
    if not items:
        raise ValidationError("Suggestion payload is empty.")

    resolved: List[Dict[str, object]] = []
    cursor = 0
    for ordinal, raw in enumerate(items):
        normalized = _normalize_suggestion(raw)
        start, end = _resolve_span(staged_text, normalized, cursor)
        if staged_text[start:end] != normalized["original_text"]:
            raise ValidationError(
                "Suggestion anchor does not match the staged file at the resolved span."
            )
        resolved.append(
            {
                "id": uuid.uuid4().hex,
                "ordinal": ordinal,
                "category": normalized["category"],
                "rationale": normalized["rationale"],
                "original_text": normalized["original_text"],
                "replacement_text": normalized["replacement_text"],
                "start_offset": start,
                "end_offset": end,
                "status": "pending",
            }
        )
        cursor = end

    _validate_non_overlapping(resolved)
    return resolved


def _normalize_suggestion(raw: Dict[str, object]) -> Dict[str, object]:
    original = raw.get("original_text") or raw.get("original")
    replacement = raw.get("replacement_text") or raw.get("replacement") or raw.get("corrected")
    rationale = raw.get("rationale") or raw.get("explanation") or ""
    category = raw.get("category") or raw.get("type") or "style"
    start = raw.get("start_offset")
    if start is None:
        start = raw.get("start")
    end = raw.get("end_offset")
    if end is None:
        end = raw.get("end")

    if not isinstance(original, str) or not original:
        raise ValidationError("Each suggestion needs a non-empty original_text.")
    if not isinstance(replacement, str):
        raise ValidationError("Each suggestion needs a replacement_text string.")
    if not isinstance(rationale, str):
        raise ValidationError("Suggestion rationale must be a string.")
    if not isinstance(category, str):
        raise ValidationError("Suggestion category must be a string.")

    normalized_category = str(category).strip().lower()
    if normalized_category not in {"grammar", "style", "content"}:
        normalized_category = "style"

    return {
        "original_text": original,
        "replacement_text": replacement,
        "rationale": rationale,
        "category": normalized_category,
        "start_offset": _coerce_optional_int(start),
        "end_offset": _coerce_optional_int(end),
    }


def _extract_suggestion_payload(raw: object) -> List[Dict[str, object]]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("suggestions"), list):
        return raw["suggestions"]
    raise ValidationError("Suggestions JSON must be an array or an object with a suggestions array.")


def _resolve_span(staged_text: str, suggestion: Dict[str, object], cursor: int) -> Tuple[int, int]:
    original = str(suggestion["original_text"])
    start = suggestion["start_offset"]
    end = suggestion["end_offset"]

    if start is not None or end is not None:
        if start is None or end is None:
            raise ValidationError("Suggestion offsets must include both start and end.")
        if start < 0 or end < start or end > len(staged_text):
            raise ValidationError("Suggestion offsets are out of bounds.")
        return start, end

    match_at = staged_text.find(original, cursor)
    if match_at == -1:
        match_at = staged_text.find(original)
    if match_at == -1:
        raise ValidationError(
            f"Could not find original_text in staged file: {original!r}"
        )
    return match_at, match_at + len(original)


def _validate_non_overlapping(suggestions: List[Dict[str, object]]) -> None:
    sorted_items = sorted(suggestions, key=lambda item: item["start_offset"])
    last_end = -1
    for suggestion in sorted_items:
        if suggestion["start_offset"] < last_end:
            raise ValidationError("Suggestions overlap; import a non-overlapping suggestion set.")
        last_end = suggestion["end_offset"]


def _apply_suggestions(base_text: str, suggestions: List[Dict[str, object]]) -> str:
    text = base_text
    for suggestion in sorted(suggestions, key=lambda item: item["start_offset"], reverse=True):
        start = suggestion["start_offset"]
        end = suggestion["end_offset"]
        original = suggestion["original_text"]
        replacement = suggestion["replacement_text"]
        if text[start:end] != original:
            raise ConflictError(
                "Accepted suggestion anchors no longer match the base text. "
                "Start a new review run from the latest synced file."
            )
        text = text[:start] + replacement + text[end:]
    return text


def _rebase_suggestions_to_target(
    staged_text: str,
    target_text: str,
    suggestions: List[Dict[str, object]],
) -> List[Dict[str, object]]:
    rebased: List[Dict[str, object]] = []
    last_end = 0
    ordered = sorted(suggestions, key=lambda item: (int(item["start_offset"]), int(item["ordinal"])))
    for suggestion in ordered:
        start = int(suggestion["start_offset"])
        end = int(suggestion["end_offset"])
        original = str(suggestion["original_text"])

        if target_text[start:end] == original and start >= last_end:
            candidate_start, candidate_end = start, end
        else:
            context_before = staged_text[max(0, start - _REBASE_CONTEXT_WINDOW):start]
            context_after = staged_text[end:min(len(staged_text), end + _REBASE_CONTEXT_WINDOW)]
            candidate_start, candidate_end = _choose_rebase_candidate(
                target_text,
                original,
                context_before,
                context_after,
                original_start=start,
                min_start=last_end,
            )

        updated = dict(suggestion)
        updated["start_offset"] = candidate_start
        updated["end_offset"] = candidate_end
        rebased.append(updated)
        last_end = candidate_end

    _validate_non_overlapping(rebased)
    return rebased


def _choose_rebase_candidate(
    target_text: str,
    original: str,
    context_before: str,
    context_after: str,
    *,
    original_start: int,
    min_start: int,
) -> Tuple[int, int]:
    matches = [
        (start, end)
        for start, end in _find_occurrences(target_text, original)
        if start >= min_start
    ]
    if not matches:
        raise ConflictError("Could not re-anchor a suggestion after the source file changed.")
    if len(matches) == 1:
        return matches[0]

    scored = []
    for start, end in matches:
        score = _context_match_score(target_text, start, end, context_before, context_after)
        distance = abs(start - original_start)
        scored.append((score, -distance, start, end))

    scored.sort(reverse=True)
    best = scored[0]
    if best[0] <= 0:
        raise ConflictError("A changed source file made one or more suggestion anchors ambiguous.")
    if len(scored) > 1 and scored[1][0] == best[0] and scored[1][1] == best[1]:
        raise ConflictError("A changed source file made one or more suggestion anchors ambiguous.")
    return best[2], best[3]


def _find_occurrences(text: str, needle: str) -> List[Tuple[int, int]]:
    matches: List[Tuple[int, int]] = []
    cursor = 0
    while True:
        index = text.find(needle, cursor)
        if index == -1:
            return matches
        matches.append((index, index + len(needle)))
        cursor = index + 1


def _context_match_score(
    text: str,
    start: int,
    end: int,
    context_before: str,
    context_after: str,
) -> int:
    left_window = context_before[-40:]
    right_window = context_after[:40]
    left_actual = text[max(0, start - len(left_window)):start]
    right_actual = text[end:end + len(right_window)]
    return _shared_suffix_length(left_window, left_actual) + _shared_prefix_length(right_window, right_actual)


def _shared_prefix_length(a: str, b: str) -> int:
    count = 0
    for left, right in zip(a, b):
        if left != right:
            break
        count += 1
    return count


def _shared_suffix_length(a: str, b: str) -> int:
    count = 0
    for left, right in zip(reversed(a), reversed(b)):
        if left != right:
            break
        count += 1
    return count


def _remap_suggestions_after_publish(
    remaining: List[Dict[str, object]],
    accepted: List[Dict[str, object]],
) -> List[Dict[str, object]]:
    accepted_sorted = sorted(accepted, key=lambda item: item["start_offset"])
    remapped = []
    for suggestion in remaining:
        shift = 0
        for applied in accepted_sorted:
            if applied["end_offset"] <= suggestion["start_offset"]:
                shift += len(applied["replacement_text"]) - len(applied["original_text"])
        updated = dict(suggestion)
        updated["start_offset"] = int(updated["start_offset"]) + shift
        updated["end_offset"] = int(updated["end_offset"]) + shift
        remapped.append(updated)
    return remapped


def _sync_project(project_id: str) -> None:
    try:
        trigger_sync(project_id)
        time.sleep(MANUAL_WAIT_SECONDS)
        mark_synced(project_id)
    except RateLimited as exc:
        raise ReviewError(str(exc)) from exc
    except AuthExpired as exc:
        raise ReviewError(str(exc)) from exc


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _suggestions_path_for_staged(staged_path: Path) -> Path:
    return staged_path.parent / "suggestions.json"


def _prompt_file_path_for_suggestions(suggestions_path: Path) -> Path:
    return suggestions_path.parent / "review_prompt.txt"


def _delete_prompt_backup_for_suggestions(suggestions_path: Path) -> None:
    prompt_path = _prompt_file_path_for_suggestions(suggestions_path)
    try:
        prompt_path.unlink(missing_ok=True)
    except OSError:
        # Do not block suggestion import if another process still has the file open.
        pass


def normalize_review_dimensions(
    review_dimensions: Optional[Sequence[str]],
    *,
    allow_empty: bool = False,
) -> List[str]:
    allowed = ["grammar", "style", "content"]
    if review_dimensions is None:
        return [] if allow_empty else allowed
    normalized = []
    seen = set()
    for item in review_dimensions:
        key = str(item).strip().lower()
        if key in allowed and key not in seen:
            normalized.append(key)
            seen.add(key)
    if not normalized and not allow_empty:
        raise ValidationError("Select at least one review dimension: grammar, style, or content.")
    return normalized


def _review_category_guidance(dimensions: Sequence[str]) -> str:
    guidance = {
        "grammar": (
            "For grammar: two non-negotiables apply. "
            "First, find ALL grammar mistakes that satisfy the strict correctness bar. "
            "Second, EVERY grammar suggestion must be unambiguous enough that a careful reader would essentially never reject it as 'not really a grammar mistake.' "
            "Be exhaustive over that narrow set only. "
            "Find genuine grammatical, punctuation, spelling, usage, and sentence-structure mistakes that are clearly wrong, not merely awkward or suboptimal. "
            "Use a stricter constraint set: no reasonable careful reader should disagree that the issue is a grammar or spelling mistake. "
            "Subject-verb disagreement, duplicated words, or a sentence missing a required finite verb can count as grammar. "
            "For example, omitting the word 'that' is often debatable and should not be returned as grammar here. "
            "If a sentence is merely awkward, indirect, or stylistically weak, classify that as style instead of grammar. "
            "Do not return something for the sake of returning it. If there are no clear grammar mistakes, return none. "
            "Do not rewrite LaTeX syntax."
        ),
        "style": (
            "For style: flag only high-value clarity, concision, and flow problems. "
            "Do not suggest changes that are merely subjective, cosmetic, or nearly equivalent rewrites."
        ),
        "content": (
            "For content: flag substantive issues only: missing logic, weak argumentation, unsupported assertions, "
            "meaning-changing ambiguity, or places where the substantive claim is genuinely confusing or underspecified. "
            "Do not use content for local wording, tone, stylistic cleanup, or sentence-level edits that leave the substance unchanged."
        ),
    }
    return " ".join(guidance[item] for item in dimensions)


def _coerce_optional_int(value: object) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValidationError("Boolean offsets are invalid.")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Suggestion offsets must be integers.") from exc
