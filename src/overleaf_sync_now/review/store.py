"""SQLite-backed persistence for review runs and suggestions."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional


class ReviewStore:
    """Small persistence layer for staged review runs."""

    def __init__(self, root: Path):
        self.root = root
        self.runs_dir = root / "runs"
        self.db_path = root / "review.db"
        self.root.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS review_runs (
                    id TEXT PRIMARY KEY,
                    source_path TEXT NOT NULL,
                    staged_path TEXT NOT NULL,
                    linked_folder TEXT,
                    project_id TEXT,
                    base_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    published_at REAL
                );

                CREATE TABLE IF NOT EXISTS suggestions (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    ordinal INTEGER NOT NULL,
                    review_order INTEGER NOT NULL DEFAULT 0,
                    category TEXT NOT NULL,
                    rationale TEXT NOT NULL,
                    original_text TEXT NOT NULL,
                    replacement_text TEXT NOT NULL,
                    start_offset INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    FOREIGN KEY (run_id) REFERENCES review_runs(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS rejected_suggestions (
                    source_path TEXT NOT NULL,
                    original_text TEXT NOT NULL,
                    replacement_text TEXT NOT NULL,
                    rationale TEXT NOT NULL,
                    category TEXT NOT NULL,
                    first_rejected_at REAL NOT NULL,
                    last_rejected_at REAL NOT NULL,
                    rejection_count INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (source_path, original_text, replacement_text)
                );
                """
            )
            self._ensure_column(conn, "suggestions", "review_order", "INTEGER NOT NULL DEFAULT 0")

    def create_run(self, run: Dict[str, object]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO review_runs (
                    id, source_path, staged_path, linked_folder, project_id,
                    base_hash, status, created_at, updated_at, published_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run["id"],
                    run["source_path"],
                    run["staged_path"],
                    run.get("linked_folder"),
                    run.get("project_id"),
                    run["base_hash"],
                    run["status"],
                    run["created_at"],
                    run["updated_at"],
                    run.get("published_at"),
                ),
            )

    def list_runs(self) -> List[Dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    rr.*,
                    SUM(CASE WHEN s.status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                    SUM(CASE WHEN s.status = 'accepted' THEN 1 ELSE 0 END) AS accepted_count,
                    SUM(CASE WHEN s.status = 'rejected' THEN 1 ELSE 0 END) AS rejected_count,
                    COUNT(s.id) AS suggestion_count
                FROM review_runs rr
                LEFT JOIN suggestions s ON s.run_id = rr.id
                GROUP BY rr.id
                ORDER BY rr.created_at DESC
                """
            ).fetchall()
        return [self._row_to_run_summary(row) for row in rows]

    def get_run(self, run_id: str) -> Optional[Dict[str, object]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM review_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                return None
            suggestions = conn.execute(
                """
                SELECT * FROM suggestions
                WHERE run_id = ?
                ORDER BY
                    CASE status
                        WHEN 'pending' THEN 0
                        WHEN 'accepted' THEN 1
                        WHEN 'rejected' THEN 2
                        ELSE 3
                    END ASC,
                    review_order ASC,
                    ordinal ASC
                """,
                (run_id,),
            ).fetchall()
        run = dict(row)
        run["suggestions"] = [dict(item) for item in suggestions]
        run["counts"] = self._counts_from_suggestions(run["suggestions"])
        return run

    def replace_suggestions(self, run_id: str, suggestions: List[Dict[str, object]]) -> None:
        updated_at = time.time()
        with self._connect() as conn:
            conn.execute("DELETE FROM suggestions WHERE run_id = ?", (run_id,))
            conn.executemany(
                """
                INSERT INTO suggestions (
                    id, run_id, ordinal, review_order, category, rationale,
                    original_text, replacement_text, start_offset, end_offset, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        item["id"],
                        run_id,
                        item["ordinal"],
                        int(item.get("review_order", item["ordinal"])),
                        item["category"],
                        item["rationale"],
                        item["original_text"],
                        item["replacement_text"],
                        item["start_offset"],
                        item["end_offset"],
                        item["status"],
                    )
                    for item in suggestions
                ],
            )
            conn.execute(
                "UPDATE review_runs SET status = ?, updated_at = ? WHERE id = ?",
                ("in_review", updated_at, run_id),
            )

    def update_suggestion_status(self, run_id: str, suggestion_id: str, status: str) -> None:
        updated_at = time.time()
        with self._connect() as conn:
            if status in {"accepted", "rejected"}:
                next_order = conn.execute(
                    "SELECT COALESCE(MAX(review_order), -1) + 1 FROM suggestions WHERE run_id = ?",
                    (run_id,),
                ).fetchone()[0]
                conn.execute(
                    """
                    UPDATE suggestions
                    SET status = ?, review_order = ?
                    WHERE run_id = ? AND id = ?
                    """,
                    (status, int(next_order), run_id, suggestion_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE suggestions
                    SET status = ?
                    WHERE run_id = ? AND id = ?
                    """,
                    (status, run_id, suggestion_id),
                )
            conn.execute(
                "UPDATE review_runs SET updated_at = ? WHERE id = ?",
                (updated_at, run_id),
            )

    def update_suggestion(self, run_id: str, suggestion_id: str, fields: Dict[str, object]) -> None:
        if not fields:
            return
        updated_at = time.time()
        assignments = []
        values = []
        with self._connect() as conn:
            status = fields.get("status")
            replacement_text = fields.get("replacement_text")
            rationale = fields.get("rationale")
            category = fields.get("category")

            if isinstance(replacement_text, str):
                assignments.append("replacement_text = ?")
                values.append(replacement_text)
            if isinstance(rationale, str):
                assignments.append("rationale = ?")
                values.append(rationale)
            if isinstance(category, str):
                assignments.append("category = ?")
                values.append(category)
            if isinstance(status, str):
                if status in {"accepted", "rejected"}:
                    next_order = conn.execute(
                        "SELECT COALESCE(MAX(review_order), -1) + 1 FROM suggestions WHERE run_id = ?",
                        (run_id,),
                    ).fetchone()[0]
                    assignments.append("review_order = ?")
                    values.append(int(next_order))
                assignments.append("status = ?")
                values.append(status)

            if not assignments:
                return

            values.extend([run_id, suggestion_id])
            conn.execute(
                f"""
                UPDATE suggestions
                SET {", ".join(assignments)}
                WHERE run_id = ? AND id = ?
                """,
                values,
            )
            conn.execute(
                "UPDATE review_runs SET updated_at = ? WHERE id = ?",
                (updated_at, run_id),
            )

    def rewrite_run_after_publish(
        self,
        run_id: str,
        *,
        base_hash: str,
        status: str,
        published_at: float,
        suggestions: List[Dict[str, object]],
    ) -> None:
        updated_at = published_at
        with self._connect() as conn:
            conn.execute("DELETE FROM suggestions WHERE run_id = ?", (run_id,))
            if suggestions:
                conn.executemany(
                    """
                    INSERT INTO suggestions (
                        id, run_id, ordinal, review_order, category, rationale,
                        original_text, replacement_text, start_offset, end_offset, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            item["id"],
                            run_id,
                            item["ordinal"],
                            int(item.get("review_order", item["ordinal"])),
                            item["category"],
                            item["rationale"],
                            item["original_text"],
                            item["replacement_text"],
                            item["start_offset"],
                            item["end_offset"],
                            item["status"],
                        )
                        for item in suggestions
                    ],
                )
            conn.execute(
                """
                UPDATE review_runs
                SET base_hash = ?, status = ?, updated_at = ?, published_at = ?
                WHERE id = ?
                """,
                (base_hash, status, updated_at, published_at, run_id),
            )

    def list_rejected_suggestions(self, source_path: str, limit: Optional[int] = None) -> List[Dict[str, object]]:
        query = """
            SELECT *
            FROM rejected_suggestions
            WHERE source_path = ?
            ORDER BY last_rejected_at DESC, original_text ASC
        """
        params: List[object] = [source_path]
        if limit is not None:
            query += " LIMIT ?"
            params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def count_rejected_suggestions(self, source_path: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM rejected_suggestions WHERE source_path = ?",
                (source_path,),
            ).fetchone()
        return int(row["count"] or 0)

    def record_rejected_suggestion(self, source_path: str, suggestion: Dict[str, object]) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rejected_suggestions (
                    source_path, original_text, replacement_text, rationale, category,
                    first_rejected_at, last_rejected_at, rejection_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(source_path, original_text, replacement_text)
                DO UPDATE SET
                    rationale = excluded.rationale,
                    category = excluded.category,
                    last_rejected_at = excluded.last_rejected_at,
                    rejection_count = rejected_suggestions.rejection_count + 1
                """,
                (
                    source_path,
                    suggestion["original_text"],
                    suggestion["replacement_text"],
                    suggestion.get("rationale", ""),
                    suggestion.get("category", "style"),
                    now,
                    now,
                ),
            )

    def delete_rejected_suggestion(self, source_path: str, suggestion: Dict[str, object]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                DELETE FROM rejected_suggestions
                WHERE source_path = ? AND original_text = ? AND replacement_text = ?
                """,
                (
                    source_path,
                    suggestion["original_text"],
                    suggestion["replacement_text"],
                ),
            )

    def mark_published(self, run_id: str) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE review_runs
                SET status = ?, updated_at = ?, published_at = ?
                WHERE id = ?
                """,
                ("published", now, now, run_id),
            )

    @staticmethod
    def _counts_from_suggestions(suggestions: List[Dict[str, object]]) -> Dict[str, int]:
        counts = {"pending": 0, "accepted": 0, "rejected": 0, "total": len(suggestions)}
        for suggestion in suggestions:
            status = str(suggestion["status"])
            if status in counts:
                counts[status] += 1
        return counts

    @staticmethod
    def _row_to_run_summary(row: sqlite3.Row) -> Dict[str, object]:
        return {
            "id": row["id"],
            "source_path": row["source_path"],
            "staged_path": row["staged_path"],
            "linked_folder": row["linked_folder"],
            "project_id": row["project_id"],
            "base_hash": row["base_hash"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "published_at": row["published_at"],
            "counts": {
                "pending": int(row["pending_count"] or 0),
                "accepted": int(row["accepted_count"] or 0),
                "rejected": int(row["rejected_count"] or 0),
                "total": int(row["suggestion_count"] or 0),
            },
        }

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
        existing = {
            row["name"]
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
