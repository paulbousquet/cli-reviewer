# Overleaf Review Workflow Plan

## Goal

Build a local-first review workflow for Overleaf documents:

1. Pull the latest Dropbox-backed copy from Overleaf before starting review.
2. Create a staged snapshot for review so the live Dropbox file is not edited directly.
3. Ask a command-line model such as Codex or Claude to emit structured suggestions.
4. Review those suggestions in a dark-mode localhost UI with explicit accept/reject controls.
5. Publish only the accepted suggestions back to the Dropbox-backed source file.
6. Let Dropbox propagate the edited source back to Overleaf.

## MVP Boundaries

- `.tex` files only.
- Single-file review runs.
- One reviewer at a time.
- Structured suggestion import only.
- No direct in-browser model calls.
- No automatic Codex/Claude orchestration in the first slice.
- No multi-file publish transaction in the first slice.

## Architecture

### 1. Sync and staging

- Reuse `overleaf-sync-now sync` behavior before starting a run.
- Copy the current source file into a staged workspace under the tool data directory.
- Record a base hash for conflict detection during publish.

### 2. Review run store

- Persist runs and suggestions in SQLite.
- Keep staged file snapshots on disk.
- Record suggestion state as `pending`, `accepted`, or `rejected`.

### 3. Suggestion contract

The preferred import shape is:

```json
[
  {
    "original_text": "existing text",
    "replacement_text": "proposed text",
    "rationale": "why the change helps",
    "category": "style"
  }
]
```

Accepted aliases for compatibility with existing prompts:

- `original`
- `corrected`
- `replacement`
- `explanation`
- `type`
- `start`, `end`
- `start_offset`, `end_offset`

If offsets are omitted, the importer resolves matches sequentially against the staged text.

### 4. Review UI

- Localhost web app.
- Dark mode by default.
- Suggestion queue with accept/reject controls.
- Read-only staged text and computed preview text.
- Publish button gated on zero pending suggestions.

### 5. Publish safety

- Re-sync the source file before publish.
- Recompute the current source hash.
- Block publish if the source changed after staging.
- Apply accepted suggestions only if the current source still matches the staged base hash.

## Team Split

### Team 1: Platform and Sync

- Own staging workspace creation.
- Own SQLite persistence.
- Own conflict detection and publish logic.
- Own integration with existing Overleaf sync helpers.

### Team 2: Model Adapters

- Own Codex and Claude CLI invocation wrappers.
- Own prompt templates.
- Own structured JSON validation and retry strategy.
- Own mapping from model output to importer schema.

### Team 3: Review UX

- Own the localhost review interface.
- Own suggestion navigation, filtering, and state changes.
- Own preview rendering and keyboard shortcuts.

### Team 4: QA and Release

- Own LaTeX fixtures and edge-case coverage.
- Own end-to-end tests for `sync -> review -> publish`.
- Own packaging and installation documentation.

## Milestones

### Milestone 1: Review scaffold

- Add review run store.
- Add staged file snapshots.
- Add localhost UI.
- Add structured suggestion import.
- Add publish with hash-based conflict detection.

### Milestone 2: Model adapter automation

- Add `codex` adapter.
- Add `claude` adapter.
- Add prompt library and response validation.
- Add one-click “generate suggestions” flow.

### Milestone 3: Better review ergonomics

- Keyboard-first review workflow.
- Section filters and bulk actions.
- Context-aware prompt presets for academic writing.

### Milestone 4: Hardening

- End-to-end tests.
- Better diff anchoring for repeated phrases.
- Multi-file review runs.
- Better publish verification and audit logs.

## Definition of Done for the First Slice

- A user can start a review run from a local `.tex` file.
- The tool stages the file and stores a base hash.
- The user can paste structured suggestions into the UI.
- The user can accept or reject every suggestion.
- The tool blocks publish if there are pending suggestions.
- The tool blocks publish if the source changed during review.
- The tool applies accepted suggestions back to the Dropbox-backed source file.
