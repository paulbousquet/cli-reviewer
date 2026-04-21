"""Local review UI server."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from .workflow import (
    build_review_prompt,
    ConflictError,
    ReviewError,
    ValidationError,
    create_review_run,
    get_review_run,
    import_suggestions,
    import_suggestions_file,
    list_rejected_suggestions_for_source,
    list_review_runs,
    normalize_review_dimensions,
    prompt_template,
    publish_review_run,
    update_suggestion as update_review_suggestion,
)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Overleaf Review Workflow",
        version="0.4.0",
        docs_url=None,
        redoc_url=None,
    )

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _ui_path().read_text(encoding="utf-8")

    @app.get("/api/health")
    def health() -> Dict[str, Any]:
        return {"ok": True}

    @app.get("/api/prompt-template")
    def prompt_text() -> Dict[str, str]:
        return {"prompt": prompt_template()}

    @app.post("/api/runs/{run_id}/prompt")
    def run_prompt(run_id: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
        try:
            run = get_review_run(run_id)
            payload = payload or {}
            extra_instructions = str(payload.get("extra_instructions", ""))
            review_dimensions = normalize_review_dimensions(
                payload.get("review_dimensions"),
                allow_empty=bool(extra_instructions.strip()),
            )
            quick_mode = bool(payload.get("quick_mode", True))
            use_rejected_history = bool(payload.get("use_rejected_history", False))
            rejected_history = (
                list_rejected_suggestions_for_source(str(run["source_path"]))
                if use_rejected_history else None
            )
            return {
                "prompt": build_review_prompt(
                    str(run["staged_path"]),
                    str(run["suggestions_path"]),
                    review_dimensions=review_dimensions,
                    extra_instructions=extra_instructions,
                    quick_mode=quick_mode,
                    rejected_history=rejected_history,
                )
            }
        except ValidationError as exc:
            raise _http_error(exc, 400)

    @app.get("/api/runs")
    def runs() -> Dict[str, Any]:
        return {"runs": list_review_runs()}

    @app.post("/api/runs")
    def create_run(payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            source_path = str(payload.get("source_path", "")).strip()
            sync_before_stage = bool(payload.get("sync_before_stage", True))
            return create_review_run(source_path, sync_before_stage=sync_before_stage)
        except (ValidationError, ReviewError) as exc:
            raise _http_error(exc, 400)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> Dict[str, Any]:
        try:
            return get_review_run(run_id)
        except ValidationError as exc:
            raise _http_error(exc, 404)

    @app.post("/api/runs/{run_id}/suggestions/import")
    def import_run_suggestions(run_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            suggestions = payload.get("suggestions")
            if not isinstance(suggestions, list):
                raise ValidationError("Body must include a suggestions array.")
            return import_suggestions(run_id, suggestions)
        except ValidationError as exc:
            raise _http_error(exc, 400)
        except ReviewError as exc:
            raise _http_error(exc, 409)

    @app.post("/api/runs/{run_id}/suggestions/import-file")
    def import_run_suggestions_file(run_id: str) -> Dict[str, Any]:
        try:
            return import_suggestions_file(run_id)
        except ValidationError as exc:
            raise _http_error(exc, 400)
        except ReviewError as exc:
            raise _http_error(exc, 409)

    @app.post("/api/runs/{run_id}/suggestions/{suggestion_id}")
    def update_suggestion(run_id: str, suggestion_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            status = payload.get("status")
            replacement_text = payload.get("replacement_text")
            category = payload.get("category")
            return update_review_suggestion(
                run_id,
                suggestion_id,
                status=str(status).strip() if status is not None else None,
                replacement_text=replacement_text if replacement_text is not None else None,
                category=str(category).strip() if category is not None else None,
            )
        except ValidationError as exc:
            raise _http_error(exc, 400)

    @app.post("/api/runs/{run_id}/publish")
    def publish(run_id: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        try:
            sync_before_publish = True
            if payload:
                sync_before_publish = bool(payload.get("sync_before_publish", True))
            return publish_review_run(run_id, sync_before_publish=sync_before_publish)
        except ValidationError as exc:
            raise _http_error(exc, 400)
        except ConflictError as exc:
            raise _http_error(exc, 409)
        except ReviewError as exc:
            raise _http_error(exc, 400)

    return app


def run_review_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    import uvicorn

    uvicorn.run(create_app(), host=host, port=port, access_log=False)


def _ui_path() -> Path:
    return Path(__file__).with_name("ui.html")


def _http_error(exc: Exception, status_code: int) -> HTTPException:
    return HTTPException(status_code=status_code, detail=str(exc))
