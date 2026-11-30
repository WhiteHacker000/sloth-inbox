import json
import logging
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from backend.gmail import GMAIL_READONLY_SCOPE
from backend.schemas import DocumentAnalysis, TaskStatus

logger = logging.getLogger(__name__)


class DatabaseError(RuntimeError):
    """Raised when the local SQLite repository cannot complete an operation."""


class AnalysisNotFoundError(LookupError):
    """Raised when an analysis identifier does not exist."""


class TaskNotFoundError(LookupError):
    """Raised when a task identifier does not exist."""


class DocumentRepository:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path).expanduser()
        self.initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        try:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.database_path, timeout=10)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
        except (OSError, sqlite3.Error) as exc:
            raise DatabaseError("Could not open the local SQLite database.") from exc
        try:
            yield connection
            connection.commit()
        except sqlite3.Error as exc:
            connection.rollback()
            raise DatabaseError("A local database operation failed.") from exc
        finally:
            connection.close()

    def initialize(self) -> None:
        try:
            with self._connection() as connection:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS analyses (
                        id TEXT PRIMARY KEY,
                        title TEXT,
                        source_text TEXT NOT NULL,
                        analysis_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS tasks (
                        id TEXT PRIMARY KEY,
                        source_document_id TEXT NOT NULL
                            REFERENCES analyses(id) ON DELETE CASCADE,
                        description TEXT NOT NULL,
                        owner TEXT,
                        deadline_text TEXT,
                        priority TEXT,
                        status TEXT NOT NULL
                            CHECK (status IN ('pending', 'in_progress', 'completed')),
                        evidence TEXT,
                        extracted_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_tasks_status
                        ON tasks(status);
                    CREATE INDEX IF NOT EXISTS idx_tasks_source_document
                        ON tasks(source_document_id);
                    CREATE INDEX IF NOT EXISTS idx_analyses_created_at
                        ON analyses(created_at DESC);
                    CREATE TABLE IF NOT EXISTS watched_files (
                        id TEXT PRIMARY KEY,
                        directory_id TEXT NOT NULL,
                        relative_path TEXT NOT NULL,
                        file_hash TEXT,
                        file_size INTEGER NOT NULL,
                        file_mtime_ns INTEGER NOT NULL,
                        status TEXT NOT NULL CHECK (
                            status IN (
                                'pending', 'processing', 'succeeded', 'failed', 'missing'
                            )
                        ),
                        stable_since TEXT NOT NULL,
                        last_processed_at TEXT,
                        retry_count INTEGER NOT NULL DEFAULT 0,
                        next_retry_at TEXT,
                        error_category TEXT,
                        analysis_id TEXT REFERENCES analyses(id),
                        lease_expires_at TEXT,
                        updated_at TEXT NOT NULL,
                        UNIQUE (directory_id, relative_path)
                    );
                    CREATE INDEX IF NOT EXISTS idx_watched_files_status
                        ON watched_files(status, next_retry_at);
                    CREATE TABLE IF NOT EXISTS processing_runs (
                        id TEXT PRIMARY KEY,
                        source_file_id TEXT REFERENCES watched_files(id),
                        directory_id TEXT NOT NULL,
                        relative_path TEXT NOT NULL,
                        file_hash TEXT,
                        started_at TEXT NOT NULL,
                        finished_at TEXT NOT NULL,
                        outcome TEXT NOT NULL,
                        error_category TEXT,
                        analysis_id TEXT REFERENCES analyses(id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_processing_runs_started
                        ON processing_runs(started_at DESC);
                    CREATE TABLE IF NOT EXISTS automation_workers (
                        directory_id TEXT PRIMARY KEY,
                        directory_path TEXT NOT NULL,
                        pid INTEGER NOT NULL,
                        status TEXT NOT NULL CHECK (status IN ('running', 'stopped')),
                        started_at TEXT NOT NULL,
                        heartbeat_at TEXT NOT NULL,
                        stopped_at TEXT,
                        last_error_category TEXT
                    );
                    CREATE TABLE IF NOT EXISTS app_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                for table in ("analyses", "tasks"):
                    columns = {
                        row["name"]
                        for row in connection.execute(
                            f"PRAGMA table_info({table})"
                        ).fetchall()
                    }
                    if "user_id" not in columns:
                        connection.execute(
                            f"ALTER TABLE {table} "
                            "ADD COLUMN user_id TEXT NOT NULL DEFAULT 'local'"
                        )
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS ai_preferences (
                        user_id TEXT PRIMARY KEY,
                        mode TEXT NOT NULL CHECK (mode IN ('local','hosted','byok')),
                        byok_provider TEXT,
                        byok_model TEXT,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS provider_configs (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        encrypted_credentials TEXT NOT NULL,
                        model TEXT,
                        enabled INTEGER NOT NULL DEFAULT 0,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS gmail_accounts (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        google_account_email TEXT,
                        encrypted_refresh_token TEXT NOT NULL,
                        scopes TEXT NOT NULL,
                        connected_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (status IN ('connected','revoked','error')),
                        UNIQUE(user_id)
                    );
                    CREATE TABLE IF NOT EXISTS emails (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        gmail_message_id TEXT NOT NULL,
                        gmail_thread_id TEXT,
                        subject TEXT,
                        sender TEXT,
                        received_at TEXT,
                        body TEXT NOT NULL,
                        label_ids TEXT,
                        analysis_json TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(user_id, gmail_message_id)
                    );
                    CREATE TABLE IF NOT EXISTS email_analyses (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        email_id TEXT NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
                        analysis_json TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        model TEXT,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS sync_state (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        gmail_account_id TEXT NOT NULL,
                        history_id TEXT,
                        page_token TEXT,
                        last_sync_at TEXT,
                        status TEXT NOT NULL,
                        error_category TEXT,
                        updated_at TEXT NOT NULL,
                        UNIQUE(user_id)
                    );
                    CREATE TABLE IF NOT EXISTS hosted_usage (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        model TEXT,
                        input_units INTEGER,
                        output_units INTEGER,
                        estimated_cost REAL,
                        latency_ms INTEGER,
                        success INTEGER NOT NULL,
                        error_category TEXT,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS reply_drafts (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        email_id TEXT NOT NULL REFERENCES emails(id) ON DELETE CASCADE,
                        draft_text TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (status IN ('draft','approved','rejected')),
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_analyses_user_created
                        ON analyses(user_id, created_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_tasks_user_status
                        ON tasks(user_id, status);
                    CREATE INDEX IF NOT EXISTS idx_emails_user_received
                        ON emails(user_id, received_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_usage_user_created
                        ON hosted_usage(user_id, created_at DESC);
                    """
                )
        except DatabaseError:
            raise

    def save_analysis(
        self,
        source_text: str,
        analysis: DocumentAnalysis,
        title: str | None = None,
        user_id: str = "local",
    ) -> str:
        analysis_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        document_title = title or analysis.source_title
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO analyses (
                        id, title, source_text, analysis_json, created_at, user_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        analysis_id,
                        document_title,
                        source_text,
                        analysis.model_dump_json(),
                        now,
                        user_id,
                    ),
                )
                for task in analysis.tasks:
                    connection.execute(
                        """
                        INSERT INTO tasks (
                            id, source_document_id, description, owner, deadline_text,
                            priority, status, evidence, extracted_json, created_at,
                            updated_at, user_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            analysis_id,
                            task.description,
                            task.owner,
                            task.deadline_text,
                            task.priority,
                            task.status,
                            task.evidence,
                            task.model_dump_json(),
                            now,
                            now,
                            user_id,
                        ),
                    )
        except DatabaseError:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise DatabaseError("Could not save the document analysis.") from exc
        logger.info("Saved document analysis id=%s", analysis_id)
        return analysis_id

    def list_analyses(
        self,
        limit: int = 100,
        user_id: str | None = None,
    ) -> list[dict[str, object]]:
        if limit <= 0:
            raise ValueError("Analysis limit must be a positive integer.")
        try:
            with self._connection() as connection:
                if user_id is None:
                    rows = connection.execute(
                        """
                        SELECT a.id, a.title, a.created_at,
                               json_extract(a.analysis_json, '$.summary') AS summary,
                               (SELECT COUNT(*) FROM tasks t
                                WHERE t.source_document_id = a.id) AS task_count
                        FROM analyses a
                        ORDER BY a.created_at DESC
                        LIMIT ?
                        """,
                        (limit,),
                    ).fetchall()
                else:
                    rows = connection.execute(
                        """
                        SELECT a.id, a.title, a.created_at,
                               json_extract(a.analysis_json, '$.summary') AS summary,
                               (SELECT COUNT(*) FROM tasks t
                                WHERE t.source_document_id = a.id) AS task_count
                        FROM analyses a
                        WHERE a.user_id = ?
                        ORDER BY a.created_at DESC
                        LIMIT ?
                        """,
                        (user_id, limit),
                    ).fetchall()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not list saved analyses.") from exc
        return [dict(row) for row in rows]

    def analysis_count(self, user_id: str | None = None) -> int:
        try:
            with self._connection() as connection:
                if user_id is None:
                    row = connection.execute(
                        "SELECT COUNT(*) AS total FROM analyses"
                    ).fetchone()
                else:
                    row = connection.execute(
                        "SELECT COUNT(*) AS total FROM analyses WHERE user_id = ?",
                        (user_id,),
                    ).fetchone()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not count saved analyses.") from exc
        return row["total"]

    def get_analysis(
        self,
        analysis_id: str,
        user_id: str | None = None,
    ) -> dict[str, object]:
        try:
            with self._connection() as connection:
                if user_id is None:
                    row = connection.execute(
                        "SELECT * FROM analyses WHERE id = ?",
                        (analysis_id,),
                    ).fetchone()
                else:
                    row = connection.execute(
                        "SELECT * FROM analyses WHERE id = ? AND user_id = ?",
                        (analysis_id, user_id),
                    ).fetchone()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not retrieve the saved analysis.") from exc
        if row is None:
            raise AnalysisNotFoundError("The requested analysis was not found.")
        try:
            analysis = DocumentAnalysis.model_validate_json(row["analysis_json"])
        except (ValidationError, ValueError) as exc:
            raise DatabaseError("The saved analysis data is invalid.") from exc
        return {
            "id": row["id"],
            "title": row["title"],
            "source_text": row["source_text"],
            "analysis": analysis,
            "created_at": row["created_at"],
        }

    def list_tasks(
        self,
        status: TaskStatus | None = None,
        user_id: str | None = None,
    ) -> list[dict[str, object]]:
        if status is not None and status not in {
            "pending",
            "in_progress",
            "completed",
        }:
            raise ValueError("Invalid task status.")
        query = """
            SELECT t.*, a.title AS source_title
            FROM tasks t
            JOIN analyses a ON a.id = t.source_document_id
        """
        conditions: list[str] = []
        parameters: tuple[object, ...] = ()
        if status is not None:
            conditions.append("t.status = ?")
            parameters += (status,)
        if user_id is not None:
            conditions.append("t.user_id = ?")
            parameters += (user_id,)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY t.created_at DESC, t.id"
        try:
            with self._connection() as connection:
                rows = connection.execute(query, parameters).fetchall()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not list tasks.") from exc
        return [dict(row) for row in rows]

    def list_tasks_for_analysis(
        self,
        analysis_id: str,
        user_id: str | None = None,
    ) -> list[dict[str, object]]:
        try:
            with self._connection() as connection:
                if user_id is None:
                    rows = connection.execute(
                        """
                        SELECT * FROM tasks
                        WHERE source_document_id = ?
                        ORDER BY created_at, id
                        """,
                        (analysis_id,),
                    ).fetchall()
                else:
                    rows = connection.execute(
                        """
                        SELECT * FROM tasks
                        WHERE source_document_id = ? AND user_id = ?
                        ORDER BY created_at, id
                        """,
                        (analysis_id, user_id),
                    ).fetchall()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not retrieve tasks for the analysis.") from exc
        return [dict(row) for row in rows]

    def set_task_status(
        self,
        task_id: str,
        status: TaskStatus,
        user_id: str | None = None,
    ) -> None:
        if status not in {"pending", "in_progress", "completed"}:
            raise ValueError("Invalid task status.")
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                if user_id is None:
                    result = connection.execute(
                        """
                        UPDATE tasks SET status = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (status, now, task_id),
                    )
                else:
                    result = connection.execute(
                        """
                        UPDATE tasks SET status = ?, updated_at = ?
                        WHERE id = ? AND user_id = ?
                        """,
                        (status, now, task_id, user_id),
                    )
                if result.rowcount == 0:
                    raise TaskNotFoundError("The requested task was not found.")
        except TaskNotFoundError:
            raise
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not update the task.") from exc

    def task_counts(self, user_id: str | None = None) -> dict[str, int]:
        try:
            with self._connection() as connection:
                if user_id is None:
                    rows = connection.execute(
                        "SELECT status, COUNT(*) AS total FROM tasks GROUP BY status"
                    ).fetchall()
                else:
                    rows = connection.execute(
                        """
                        SELECT status, COUNT(*) AS total FROM tasks
                        WHERE user_id = ? GROUP BY status
                        """,
                        (user_id,),
                    ).fetchall()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not count tasks.") from exc
        counts = {"pending": 0, "in_progress": 0, "completed": 0}
        counts.update({row["status"]: row["total"] for row in rows})
        return counts

    def get_setting(self, key: str) -> str | None:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT value FROM app_settings WHERE key = ?",
                    (key,),
                ).fetchone()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not read application settings.") from exc
        return row["value"] if row is not None else None

    def set_setting(self, key: str, value: str) -> None:
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (key, value, now),
                )
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not save application settings.") from exc

    def delete_setting(self, key: str) -> None:
        try:
            with self._connection() as connection:
                connection.execute("DELETE FROM app_settings WHERE key = ?", (key,))
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not reset application settings.") from exc

    def observe_file(
        self,
        directory_id: str,
        relative_path: str,
        file_size: int,
        file_mtime_ns: int,
        now: datetime,
    ) -> dict[str, object]:
        timestamp = now.isoformat()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO watched_files (
                        id, directory_id, relative_path, file_size, file_mtime_ns,
                        status, stable_since, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                    ON CONFLICT(directory_id, relative_path) DO UPDATE SET
                        file_size = excluded.file_size,
                        file_mtime_ns = excluded.file_mtime_ns,
                        file_hash = watched_files.file_hash,
                        status = CASE
                            WHEN watched_files.file_size != excluded.file_size
                              OR watched_files.file_mtime_ns != excluded.file_mtime_ns
                            THEN CASE WHEN watched_files.status = 'processing'
                                THEN 'processing' ELSE 'pending' END
                            WHEN watched_files.status = 'missing'
                            THEN 'pending'
                            ELSE watched_files.status END,
                        stable_since = CASE
                            WHEN watched_files.file_size != excluded.file_size
                              OR watched_files.file_mtime_ns != excluded.file_mtime_ns
                            THEN excluded.stable_since
                            ELSE watched_files.stable_since END,
                        retry_count = CASE
                            WHEN watched_files.file_size != excluded.file_size
                              OR watched_files.file_mtime_ns != excluded.file_mtime_ns
                            THEN 0 ELSE watched_files.retry_count END,
                        next_retry_at = CASE
                            WHEN watched_files.file_size != excluded.file_size
                              OR watched_files.file_mtime_ns != excluded.file_mtime_ns
                            THEN NULL ELSE watched_files.next_retry_at END,
                        error_category = CASE
                            WHEN watched_files.file_size != excluded.file_size
                              OR watched_files.file_mtime_ns != excluded.file_mtime_ns
                            THEN NULL ELSE watched_files.error_category END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(uuid.uuid4()),
                        directory_id,
                        relative_path,
                        file_size,
                        file_mtime_ns,
                        timestamp,
                        timestamp,
                    ),
                )
                row = connection.execute(
                    """
                    SELECT * FROM watched_files
                    WHERE directory_id = ? AND relative_path = ?
                    """,
                    (directory_id, relative_path),
                ).fetchone()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not record the observed document.") from exc
        return dict(row)

    def mark_file_missing(self, directory_id: str, relative_path: str) -> None:
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    UPDATE watched_files SET status = 'missing', updated_at = ?
                    WHERE directory_id = ? AND relative_path = ?
                      AND status != 'processing'
                    """,
                    (now, directory_id, relative_path),
                )
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not mark the document as missing.") from exc

    def mark_file_unchanged(self, source_file_id: str, now: datetime) -> None:
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    UPDATE watched_files SET status = 'succeeded', updated_at = ?
                    WHERE id = ? AND analysis_id IS NOT NULL
                    """,
                    (now.isoformat(), source_file_id),
                )
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not update unchanged document state.") from exc

    def claim_file(
        self,
        directory_id: str,
        relative_path: str,
        file_hash: str | None,
        max_attempts: int,
        lease_seconds: float,
        now: datetime,
    ) -> dict[str, object] | None:
        timestamp = now.isoformat()
        lease_until = datetime.fromtimestamp(
            now.timestamp() + lease_seconds, UTC
        ).isoformat()
        try:
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    """
                    SELECT * FROM watched_files
                    WHERE directory_id = ? AND relative_path = ?
                    """,
                    (directory_id, relative_path),
                ).fetchone()
                if row is None:
                    return None
                if row["status"] == "succeeded" and row["file_hash"] == file_hash:
                    return None
                if row["status"] == "processing" and row["lease_expires_at"]:
                    if row["lease_expires_at"] > timestamp:
                        return None
                if (
                    row["status"] != "processing"
                    and file_hash is not None
                    and row["file_hash"] != file_hash
                ):
                    connection.execute(
                        """
                        UPDATE watched_files SET status = 'pending',
                            retry_count = 0, next_retry_at = NULL,
                            error_category = NULL, file_hash = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (file_hash, timestamp, row["id"]),
                    )
                    row = connection.execute(
                        "SELECT * FROM watched_files WHERE id = ?",
                        (row["id"],),
                    ).fetchone()
                if row["status"] == "failed":
                    if row["retry_count"] >= max_attempts or row["next_retry_at"] is None:
                        return None
                if row["next_retry_at"] and row["next_retry_at"] > timestamp:
                    return None
                if row["retry_count"] >= max_attempts and row["status"] == "processing":
                    connection.execute(
                        """
                        UPDATE watched_files SET status = 'failed',
                            error_category = 'WorkerLeaseExpired',
                            next_retry_at = NULL, lease_expires_at = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (timestamp, row["id"]),
                    )
                    connection.execute(
                        """
                        INSERT INTO processing_runs (
                            id, source_file_id, directory_id, relative_path, file_hash,
                            started_at, finished_at, outcome, error_category
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'failed', 'WorkerLeaseExpired')
                        """,
                        (
                            str(uuid.uuid4()),
                            row["id"],
                            row["directory_id"],
                            row["relative_path"],
                            row["file_hash"],
                            row["updated_at"],
                            timestamp,
                        ),
                    )
                    return None
                connection.execute(
                    """
                    UPDATE watched_files SET
                        file_hash = ?, status = 'processing',
                        retry_count = retry_count + 1,
                        error_category = NULL, next_retry_at = NULL,
                        lease_expires_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (file_hash, lease_until, timestamp, row["id"]),
                )
                return {
                    **dict(row),
                    "file_hash": file_hash,
                    "status": "processing",
                    "retry_count": row["retry_count"] + 1,
                    "lease_expires_at": lease_until,
                }
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not claim the document for processing.") from exc

    def complete_file_processing(
        self,
        source_file_id: str,
        source_text: str,
        analysis: DocumentAnalysis,
        started_at: datetime,
        finished_at: datetime,
    ) -> str:
        analysis_id = str(uuid.uuid4())
        now = finished_at.isoformat()
        try:
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                file_row = connection.execute(
                    "SELECT * FROM watched_files WHERE id = ?",
                    (source_file_id,),
                ).fetchone()
                if file_row is None or file_row["status"] != "processing":
                    raise DatabaseError("The document is no longer claimed for processing.")
                connection.execute(
                    """
                    INSERT INTO analyses (id, title, source_text, analysis_json, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        analysis_id,
                        Path(file_row["relative_path"]).name,
                        source_text,
                        analysis.model_dump_json(),
                        now,
                    ),
                )
                for task in analysis.tasks:
                    connection.execute(
                        """
                        INSERT INTO tasks (
                            id, source_document_id, description, owner, deadline_text,
                            priority, status, evidence, extracted_json, created_at,
                            updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            analysis_id,
                            task.description,
                            task.owner,
                            task.deadline_text,
                            task.priority,
                            task.status,
                            task.evidence,
                            task.model_dump_json(),
                            now,
                            now,
                        ),
                    )
                connection.execute(
                    """
                    UPDATE watched_files SET
                        status = 'succeeded', analysis_id = ?,
                        last_processed_at = ?, error_category = NULL,
                        lease_expires_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (analysis_id, now, now, source_file_id),
                )
                connection.execute(
                    """
                    INSERT INTO processing_runs (
                        id, source_file_id, directory_id, relative_path, file_hash,
                        started_at, finished_at, outcome, analysis_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'succeeded', ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        source_file_id,
                        file_row["directory_id"],
                        file_row["relative_path"],
                        file_row["file_hash"],
                        started_at.isoformat(),
                        now,
                        analysis_id,
                    ),
                )
        except DatabaseError:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise DatabaseError("Could not persist document processing results.") from exc
        return analysis_id

    def fail_file_processing(
        self,
        source_file_id: str,
        started_at: datetime,
        finished_at: datetime,
        error_category: str,
        *,
        retryable: bool,
        max_attempts: int,
    ) -> None:
        now = finished_at.isoformat()
        try:
            with self._connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT * FROM watched_files WHERE id = ?",
                    (source_file_id,),
                ).fetchone()
                if row is None:
                    raise DatabaseError("The processing record no longer exists.")
                retry_count = row["retry_count"]
                can_retry = retryable and retry_count < max_attempts
                next_retry = (
                    datetime.fromtimestamp(
                        finished_at.timestamp() + min(2 ** (retry_count - 1), 300),
                        UTC,
                    ).isoformat()
                    if can_retry
                    else None
                )
                connection.execute(
                    """
                    UPDATE watched_files SET
                        status = 'failed', error_category = ?,
                        next_retry_at = ?, lease_expires_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (error_category, next_retry, now, source_file_id),
                )
                connection.execute(
                    """
                    INSERT INTO processing_runs (
                        id, source_file_id, directory_id, relative_path, file_hash,
                        started_at, finished_at, outcome, error_category
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'failed', ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        source_file_id,
                        row["directory_id"],
                        row["relative_path"],
                        row["file_hash"],
                        started_at.isoformat(),
                        now,
                        error_category,
                    ),
                )
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not persist the processing failure.") from exc

    def list_processing_files(
        self,
        directory_id: str | None = None,
        limit: int = 100,
        *,
        status: str | None = None,
    ) -> list[dict[str, object]]:
        if limit <= 0:
            raise ValueError("File limit must be a positive integer.")
        query = "SELECT * FROM watched_files"
        conditions: list[str] = []
        parameters: tuple[object, ...] = ()
        if directory_id is not None:
            conditions.append("directory_id = ?")
            parameters = (directory_id,)
        if status is not None:
            if status not in {"pending", "processing", "succeeded", "failed", "missing"}:
                raise ValueError("Invalid document processing status.")
            conditions.append("status = ?")
            parameters += (status,)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY updated_at DESC LIMIT ?"
        parameters += (limit,)
        try:
            with self._connection() as connection:
                rows = connection.execute(query, parameters).fetchall()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not list processed documents.") from exc
        return [dict(row) for row in rows]

    def processing_file_counts(self, directory_id: str) -> dict[str, int]:
        try:
            with self._connection() as connection:
                rows = connection.execute(
                    """
                    SELECT status, COUNT(*) AS total FROM watched_files
                    WHERE directory_id = ? GROUP BY status
                    """,
                    (directory_id,),
                ).fetchall()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not count document processing states.") from exc
        counts = {
            "pending": 0,
            "processing": 0,
            "succeeded": 0,
            "failed": 0,
            "missing": 0,
        }
        counts.update({row["status"]: row["total"] for row in rows})
        return counts

    def list_processing_runs(
        self,
        directory_id: str | None = None,
        limit: int = 100,
        *,
        failed_only: bool = False,
    ) -> list[dict[str, object]]:
        conditions: list[str] = []
        parameters: tuple[object, ...] = ()
        if directory_id is not None:
            conditions.append("directory_id = ?")
            parameters += (directory_id,)
        if failed_only:
            conditions.append("outcome = 'failed'")
        query = "SELECT * FROM processing_runs"
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY started_at DESC LIMIT ?"
        parameters += (limit,)
        try:
            with self._connection() as connection:
                rows = connection.execute(query, parameters).fetchall()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not list document processing runs.") from exc
        return [dict(row) for row in rows]

    def count_processing_runs(self, directory_id: str) -> int:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    """
                    SELECT COUNT(*) AS total FROM processing_runs
                    WHERE directory_id = ?
                    """,
                    (directory_id,),
                ).fetchone()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not count processing runs.") from exc
        return row["total"]

    def set_worker_status(
        self,
        directory_id: str,
        directory_path: str,
        pid: int,
        status: str,
        now: datetime,
    ) -> None:
        timestamp = now.isoformat()
        if status not in {"running", "stopped"}:
            raise ValueError("Invalid worker status.")
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO automation_workers (
                        directory_id, directory_path, pid, status, started_at,
                        heartbeat_at, stopped_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(directory_id) DO UPDATE SET
                        directory_path = excluded.directory_path,
                        pid = excluded.pid,
                        status = excluded.status,
                        started_at = CASE WHEN automation_workers.status != 'running'
                            AND excluded.status = 'running'
                            THEN excluded.started_at
                            ELSE automation_workers.started_at END,
                        heartbeat_at = excluded.heartbeat_at,
                        stopped_at = excluded.stopped_at
                    """,
                    (
                        directory_id,
                        directory_path,
                        pid,
                        status,
                        timestamp,
                        timestamp,
                        timestamp if status == "stopped" else None,
                    ),
                )
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not update the automation worker status.") from exc

    def get_worker_status(self, directory_id: str) -> dict[str, object] | None:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    """
                    SELECT * FROM automation_workers WHERE directory_id = ?
                    """,
                    (directory_id,),
                ).fetchone()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not read the automation worker status.") from exc
        return dict(row) if row is not None else None

    def get_briefing_data(
        self,
        since: datetime,
        today: datetime,
        limit: int = 20,
        user_id: str | None = None,
    ) -> dict[str, object]:
        try:
            with self._connection() as connection:
                if user_id is None:
                    counts_rows = connection.execute(
                        "SELECT status, COUNT(*) AS total FROM tasks GROUP BY status"
                    ).fetchall()
                    tasks = connection.execute(
                        """
                        SELECT t.*, a.title AS source_title
                        FROM tasks t
                        JOIN analyses a ON a.id = t.source_document_id
                        ORDER BY t.created_at DESC
                        """
                    ).fetchall()
                    analyses = connection.execute(
                        """
                        SELECT id, title, created_at, analysis_json
                        FROM analyses
                        WHERE created_at >= ?
                        ORDER BY created_at DESC
                        LIMIT ?
                        """,
                        (since.isoformat(), limit),
                    ).fetchall()
                    totals = connection.execute(
                        """
                        SELECT
                            (SELECT COUNT(*) FROM analyses) AS analyses,
                            (SELECT COUNT(*) FROM tasks) AS tasks,
                            (SELECT COUNT(*) FROM processing_runs
                             WHERE outcome = 'succeeded') AS successful_runs,
                            (SELECT COUNT(*) FROM processing_runs
                             WHERE outcome = 'failed') AS failed_runs,
                            (SELECT COUNT(*) FROM analyses
                             WHERE created_at >= ?) AS analyses_today,
                            (SELECT COUNT(*) FROM processing_runs
                             WHERE started_at >= ?) AS runs_today
                        """,
                        (today.isoformat(), today.isoformat()),
                    ).fetchone()
                else:
                    counts_rows = connection.execute(
                        """
                        SELECT status, COUNT(*) AS total FROM tasks
                        WHERE user_id = ? GROUP BY status
                        """,
                        (user_id,),
                    ).fetchall()
                    tasks = connection.execute(
                        """
                        SELECT t.*, a.title AS source_title
                        FROM tasks t
                        JOIN analyses a ON a.id = t.source_document_id
                        WHERE t.user_id = ? AND a.user_id = ?
                        ORDER BY t.created_at DESC
                        """,
                        (user_id, user_id),
                    ).fetchall()
                    analyses = connection.execute(
                        """
                        SELECT id, title, created_at, analysis_json
                        FROM analyses
                        WHERE user_id = ? AND created_at >= ?
                        ORDER BY created_at DESC
                        LIMIT ?
                        """,
                        (user_id, since.isoformat(), limit),
                    ).fetchall()
                    totals = connection.execute(
                        """
                        SELECT
                            (SELECT COUNT(*) FROM analyses WHERE user_id = ?) AS analyses,
                            (SELECT COUNT(*) FROM tasks WHERE user_id = ?) AS tasks,
                            (SELECT COUNT(*) FROM processing_runs
                             WHERE outcome = 'succeeded') AS successful_runs,
                            (SELECT COUNT(*) FROM processing_runs
                             WHERE outcome = 'failed') AS failed_runs,
                            (SELECT COUNT(*) FROM analyses
                             WHERE user_id = ? AND created_at >= ?) AS analyses_today,
                            (SELECT COUNT(*) FROM processing_runs
                             WHERE started_at >= ?) AS runs_today
                        """,
                        (
                            user_id,
                            user_id,
                            user_id,
                            today.isoformat(),
                            today.isoformat(),
                        ),
                    ).fetchone()
        except DatabaseError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not load productivity briefing data.") from exc
        counts = {"pending": 0, "in_progress": 0, "completed": 0}
        counts.update({row["status"]: row["total"] for row in counts_rows})
        return {
            "counts": counts,
            "tasks": [dict(row) for row in tasks],
            "recent_analyses": [dict(row) for row in analyses],
            "totals": dict(totals),
        }

    def set_ai_preference(
        self,
        user_id: str,
        mode: str,
        *,
        byok_provider: str | None = None,
        byok_model: str | None = None,
    ) -> None:
        if mode not in {"local", "hosted", "byok"}:
            raise ValueError("Invalid AI mode.")
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO ai_preferences (
                        user_id, mode, byok_provider, byok_model, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        mode = excluded.mode,
                        byok_provider = excluded.byok_provider,
                        byok_model = excluded.byok_model,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, mode, byok_provider, byok_model, now),
                )
        except sqlite3.Error as exc:
            raise DatabaseError("Could not save the AI preference.") from exc

    def get_ai_preference(self, user_id: str) -> dict[str, object] | None:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT * FROM ai_preferences WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError("Could not read the AI preference.") from exc
        return dict(row) if row is not None else None

    def save_gmail_account(
        self,
        user_id: str,
        encrypted_refresh_token: str,
        *,
        google_account_email: str | None = None,
        scopes: str = GMAIL_READONLY_SCOPE,
        status: str = "connected",
    ) -> str:
        account_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO gmail_accounts (
                        id, user_id, google_account_email, encrypted_refresh_token,
                        scopes, connected_at, updated_at, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        google_account_email = excluded.google_account_email,
                        encrypted_refresh_token = excluded.encrypted_refresh_token,
                        scopes = excluded.scopes,
                        updated_at = excluded.updated_at,
                        status = excluded.status
                    """,
                    (
                        account_id,
                        user_id,
                        google_account_email,
                        encrypted_refresh_token,
                        scopes,
                        now,
                        now,
                        status,
                    ),
                )
        except sqlite3.Error as exc:
            raise DatabaseError("Could not save the Gmail account.") from exc
        row = self.get_gmail_account(user_id)
        return str(row["id"]) if row is not None else account_id

    def get_gmail_account(self, user_id: str) -> dict[str, object] | None:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT * FROM gmail_accounts WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError("Could not read the Gmail account.") from exc
        return dict(row) if row is not None else None

    def disconnect_gmail(self, user_id: str) -> None:
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    UPDATE gmail_accounts
                    SET status = 'revoked', updated_at = ?
                    WHERE user_id = ?
                    """,
                    (now, user_id),
                )
        except sqlite3.Error as exc:
            raise DatabaseError("Could not disconnect Gmail.") from exc

    def save_email(
        self,
        user_id: str,
        normalized: dict[str, object],
    ) -> str:
        email_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO emails (
                        id, user_id, gmail_message_id, gmail_thread_id, subject,
                        sender, received_at, body, label_ids, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, gmail_message_id) DO UPDATE SET
                        subject = excluded.subject,
                        sender = excluded.sender,
                        received_at = excluded.received_at,
                        body = excluded.body,
                        label_ids = excluded.label_ids,
                        updated_at = excluded.updated_at
                    """,
                    (
                        email_id,
                        user_id,
                        normalized["gmail_message_id"],
                        normalized.get("gmail_thread_id"),
                        normalized.get("subject"),
                        normalized.get("sender"),
                        normalized.get("received_at"),
                        normalized["body"],
                        json.dumps(normalized.get("label_ids", [])),
                        now,
                        now,
                    ),
                )
                row = connection.execute(
                    """
                    SELECT id FROM emails
                    WHERE user_id = ? AND gmail_message_id = ?
                    """,
                    (user_id, normalized["gmail_message_id"]),
                ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError("Could not save the Gmail message.") from exc
        return str(row["id"])

    def save_email_analysis(
        self,
        user_id: str,
        email_id: str,
        analysis: dict[str, object],
        *,
        provider: str,
        model: str | None,
    ) -> str:
        analysis_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT id FROM emails WHERE id = ? AND user_id = ?",
                    (email_id, user_id),
                ).fetchone()
                if row is None:
                    raise AnalysisNotFoundError("The requested email was not found.")
                connection.execute(
                    """
                    INSERT INTO email_analyses (
                        id, user_id, email_id, analysis_json, provider, model, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        analysis_id,
                        user_id,
                        email_id,
                        json.dumps(analysis),
                        provider,
                        model,
                        now,
                    ),
                )
                connection.execute(
                    "UPDATE emails SET analysis_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(analysis), now, email_id),
                )
        except AnalysisNotFoundError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not save the email analysis.") from exc
        return analysis_id

    def record_hosted_usage(
        self,
        user_id: str,
        *,
        model: str | None,
        input_units: int | None,
        output_units: int | None,
        estimated_cost: float | None,
        latency_ms: int,
        success: bool,
        error_category: str | None = None,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO hosted_usage (
                        id, user_id, provider, model, input_units, output_units,
                        estimated_cost, latency_ms, success, error_category, created_at
                    ) VALUES (?, ?, 'cloudflare', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        user_id,
                        model,
                        input_units,
                        output_units,
                        estimated_cost,
                        latency_ms,
                        1 if success else 0,
                        error_category,
                        now,
                    ),
                )
        except sqlite3.Error as exc:
            raise DatabaseError("Could not record hosted usage.") from exc

    def hosted_usage_summary(self, user_id: str) -> dict[str, int]:
        now = datetime.now(UTC)
        day_start = datetime(now.year, now.month, now.day, tzinfo=UTC).isoformat()
        month_start = datetime(now.year, now.month, 1, tzinfo=UTC).isoformat()
        try:
            with self._connection() as connection:
                day = connection.execute(
                    """
                    SELECT COUNT(*) AS total FROM hosted_usage
                    WHERE user_id = ? AND created_at >= ?
                    """,
                    (user_id, day_start),
                ).fetchone()
                month = connection.execute(
                    """
                    SELECT COUNT(*) AS total FROM hosted_usage
                    WHERE user_id = ? AND created_at >= ?
                    """,
                    (user_id, month_start),
                ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError("Could not read hosted usage.") from exc
        return {"daily": day["total"], "monthly": month["total"]}

    def update_sync_state(
        self,
        user_id: str,
        gmail_account_id: str,
        *,
        status: str,
        history_id: str | None = None,
        page_token: str | None = None,
        error_category: str | None = None,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        if status not in {"idle", "syncing", "succeeded", "failed"}:
            raise ValueError("Invalid Gmail synchronization status.")
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO sync_state (
                        id, user_id, gmail_account_id, history_id, page_token,
                        last_sync_at, status, error_category, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        gmail_account_id = excluded.gmail_account_id,
                        history_id = COALESCE(excluded.history_id, sync_state.history_id),
                        page_token = excluded.page_token,
                        last_sync_at = CASE WHEN excluded.status = 'succeeded'
                            THEN excluded.last_sync_at ELSE sync_state.last_sync_at END,
                        status = excluded.status,
                        error_category = excluded.error_category,
                        updated_at = excluded.updated_at
                    """,
                    (
                        str(uuid.uuid4()),
                        user_id,
                        gmail_account_id,
                        history_id,
                        page_token,
                        now,
                        status,
                        error_category,
                        now,
                    ),
                )
        except sqlite3.Error as exc:
            raise DatabaseError("Could not update Gmail synchronization state.") from exc

    def save_reply_draft(
        self,
        user_id: str,
        email_id: str,
        draft_text: str,
    ) -> str:
        draft_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT id FROM emails WHERE id = ? AND user_id = ?",
                    (email_id, user_id),
                ).fetchone()
                if row is None:
                    raise AnalysisNotFoundError("The requested email was not found.")
                connection.execute(
                    """
                    INSERT INTO reply_drafts (
                        id, user_id, email_id, draft_text, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'draft', ?, ?)
                    """,
                    (draft_id, user_id, email_id, draft_text, now, now),
                )
        except AnalysisNotFoundError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not save the reply draft.") from exc
        return draft_id

    def get_email(self, user_id: str, email_id: str) -> dict[str, object] | None:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    "SELECT * FROM emails WHERE id = ? AND user_id = ?",
                    (email_id, user_id),
                ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError("Could not read the email.") from exc
        return dict(row) if row is not None else None

    def list_emails(
        self,
        user_id: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, object]]:
        if limit <= 0:
            raise ValueError("Email limit must be a positive integer.")
        try:
            with self._connection() as connection:
                rows = connection.execute(
                    """
                    SELECT id, gmail_message_id, subject, sender, received_at,
                           analysis_json, created_at, updated_at
                    FROM emails
                    WHERE user_id = ?
                    ORDER BY COALESCE(received_at, created_at) DESC
                    LIMIT ?
                    """,
                    (user_id, limit),
                ).fetchall()
        except sqlite3.Error as exc:
            raise DatabaseError("Could not list emails.") from exc
        return [dict(row) for row in rows]

    def set_reply_draft_status(
        self,
        user_id: str,
        draft_id: str,
        status: str,
    ) -> dict[str, object]:
        if status not in {"approved", "rejected"}:
            raise ValueError("Reply draft status must be approved or rejected.")
        now = datetime.now(UTC).isoformat()
        try:
            with self._connection() as connection:
                result = connection.execute(
                    """
                    UPDATE reply_drafts
                    SET status = ?, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (status, now, draft_id, user_id),
                )
                if result.rowcount == 0:
                    raise AnalysisNotFoundError("The reply draft was not found.")
                row = connection.execute(
                    "SELECT * FROM reply_drafts WHERE id = ? AND user_id = ?",
                    (draft_id, user_id),
                ).fetchone()
        except AnalysisNotFoundError:
            raise
        except sqlite3.Error as exc:
            raise DatabaseError("Could not update the reply draft.") from exc
        return dict(row)