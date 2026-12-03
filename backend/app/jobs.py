"""Job persistence, progress reporting, and cancellation.

- Job state is stored in `jobs.db`, so completed output remains discoverable
  after a restart.
- Extracted layout is stored in `extracted/<doc_id>.json` and reused with the
  translation cache when a job resumes.
- CPU-heavy extraction and PDF rewriting run through `asyncio.to_thread`.
- Progress callbacks also check cancellation and raise `JobCancelled`.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings
from .harness.timing import StageTimings
from .pdf_engine import (
    TIER_PARTIAL,
    RewriteReport,
    degraded_pages,
    extract_layout,
    layout_path,
    layout_stale_reason,
    layout_tier,
    load_layout,
    load_translations_payload,
    rewrite_pdf,
    rewrite_summary,
    save_layout,
    save_translations,
    translations_path,
)
from .pipeline import (
    CONTEXT_OVERFLOW,
    RETRYABLE,
    ApiError,
    TranslationCache,
    TranslationClient,
    TranslationPipeline,
)
from .qa import audit
from .research import parse_block_id

STAGES = ("queued", "extracting", "translating", "rewriting")
# Final state with a downloadable PDF and non-blocking QA warnings.
TERMINAL_STATUSES = frozenset({"done", "done_with_warnings", "failed", "cancelled"})
# Keep terminal status SQL in sync with the set above.
_TERMINAL_SQL = ", ".join(f"'{status}'" for status in sorted(TERMINAL_STATUSES))
# Interruptions at these stages can reuse the layout and translation cache.
RESUMABLE_STAGES = frozenset({"extracting", "translating", "rewriting"})

# Block actions. `ignore` dismisses a warning without rewriting the PDF.
# `keep` restores the source text. `restore` clears the override.
BLOCK_ACTIONS = frozenset({"keep", "retranslate", "ignore", "restore"})
# Only `ignore` can be applied without rebuilding the output PDF.
_NO_REWRITE_ACTIONS = frozenset({"ignore"})

# Review-note categories attached to stable block IDs.
ANNOTATION_TAGS = ("note", "issue", "suggestion")
ANNOTATION_BODY_MAX = 2000

@dataclass(frozen=True)
class ErrorInfo:
    """Retryability and user guidance derived from an error code."""

    retryable: bool
    user_action: str


# Error codes are persisted; display text and retry policy are derived from this
# catalog. Application logic branches on `error_code`, never on the prose in
# `error`, which may include page numbers and model output.
ERROR_CATALOG: dict[str, ErrorInfo] = {
    "api_key_missing": ErrorInfo(False, "在设置里填入 DEEPSEEK_API_KEY，然后重新翻译。"),
    "api_rejected": ErrorInfo(False, "检查 API Key 与模型名是否正确，确认后重新翻译。"),
    "api_rate_limited": ErrorInfo(True, "等一两分钟再点「继续」，恢复后已译好的部分不会重跑。"),
    "api_unavailable": ErrorInfo(True, "确认网络可达后点「继续」，已译好的部分不会重跑。"),
    "context_overflow": ErrorInfo(False, "原文里有段落超出模型上下文，拆分该段后重新翻译。"),
    "ocr_required": ErrorInfo(
        False,
        "在 .env 里设 OCR_ENGINE=rapidocr 后重新上传；扫描质量过低时请改用带文本层的 PDF。",
    ),
    # `ocr_required` means no text was extracted. This state means most pages
    # are usable but some will be incomplete unless the user opts in.
    "degradation_required": ErrorInfo(
        True,
        "缺文本层的页会缺内容：点「继续」即表示接受，或先在 .env 里设 OCR_ENGINE=rapidocr 再重跑。",
    ),
    "cancelled_by_user": ErrorInfo(False, "如仍需翻译，点「继续」从该阶段续跑。"),
    "interrupted": ErrorInfo(True, "点「继续」从该阶段续跑，已落盘的版面与译文会被复用。"),
    "interrupted_unresumable": ErrorInfo(False, "中断在无法续跑的阶段，请重新上传文件。"),
    "shutdown": ErrorInfo(False, "服务已退出，请重新上传文件再翻译。"),
    "internal": ErrorInfo(False, "这是未预期的内部错误，请连同文件名与上面的说明一起反馈。"),
}
ERROR_CODES = frozenset(ERROR_CATALOG)


def _classify_failure(exc: BaseException) -> str:
    """Map an exception to the persisted error code."""
    if isinstance(exc, ApiError):
        # Preserve a specific API error code when one is available.
        if exc.code in ERROR_CODES:
            return exc.code
        if exc.kind == CONTEXT_OVERFLOW:
            return "context_overflow"
        if exc.kind == RETRYABLE:
            # Distinguish rate limiting from general service failures.
            return "api_rate_limited" if exc.status == 429 else "api_unavailable"
        return "api_rejected"
    return "internal"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    source_path TEXT NOT NULL,
    output_path TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    stats TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    allow_degraded INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    failed_stage TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);

CREATE TABLE IF NOT EXISTS annotations (
    annotation_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    block_id TEXT NOT NULL,
    body TEXT NOT NULL,
    tag TEXT NOT NULL DEFAULT 'note',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_annotations_job ON annotations(job_id);
"""

# `CREATE TABLE IF NOT EXISTS` does not migrate existing tables.
_ADDED_COLUMNS = (
    ("failed_stage", "failed_stage TEXT NOT NULL DEFAULT ''"),
    ("error_code", "error_code TEXT NOT NULL DEFAULT ''"),
    # Persist the user's choice to continue with incomplete pages.
    ("allow_degraded", "allow_degraded INTEGER NOT NULL DEFAULT 0"),
)


class JobCancelled(Exception):
    """Cancellation signal raised from progress callbacks."""


class BlockActionError(Exception):
    """A block action cannot be completed and should map to a client error."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    job_id: str
    filename: str
    source_path: str
    output_path: str
    status: str = "queued"
    stage: str = "queued"
    progress: int = 0
    total: int = 0
    stats: dict[str, object] = field(default_factory=dict)
    error: str = ""
    error_code: str = ""
    # Set only when the user explicitly accepts missing content.
    allow_degraded: bool = False
    cancel_requested: bool = False
    failed_stage: str = ""
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    @property
    def resumable(self) -> bool:
        """Tasks interrupted in the middle stage can be resumed (see `RESUMABLE_STAGES`)."""
        return self.failed_stage in RESUMABLE_STAGES

    @property
    def percent(self) -> int:
        if not self.total:
            return 100 if self.terminal else 0
        return min(100, int(self.progress * 100 / self.total))

    @property
    def error_info(self) -> ErrorInfo | None:
        """The code table entry of `error_code`; it is None when there is no error code or the code is not registered."""
        return ERROR_CATALOG.get(self.error_code)

    @property
    def retryable(self) -> bool:
        """Is there any point in trying the same request again (derived from `error_code`)."""
        info = self.error_info
        return info.retryable if info else False

    @property
    def user_action(self) -> str:
        """What should the user do next (derived from `error_code` and can be displayed directly)."""
        info = self.error_info
        return info.user_action if info else ""

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["percent"] = self.percent
        payload["resumable"] = self.resumable
        # Derive these fields from the error catalog so copy changes need no migration.
        payload["retryable"] = self.retryable
        payload["user_action"] = self.user_action
        return payload


@dataclass
class Annotation:
    """Reviewer comment: A line of free text that falls on a block.

    `block_id` is a stable address for multiplexing and reading (`<page>:<block order>`, both are 0-based), and does not create a separate set of "annotation coordinates"——
    Once the two sets of addresses drift, the comments will be linked to other blocks, but this will not be visible in the report.
    """

    annotation_id: str
    job_id: str
    block_id: str
    body: str
    tag: str = "note"
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        job_id=row["job_id"],
        filename=row["filename"],
        source_path=row["source_path"],
        output_path=row["output_path"],
        status=row["status"],
        stage=row["stage"],
        progress=row["progress"],
        total=row["total"],
        stats=json.loads(row["stats"] or "{}"),
        error=row["error"],
        error_code=row["error_code"],
        allow_degraded=bool(row["allow_degraded"]),
        cancel_requested=bool(row["cancel_requested"]),
        failed_stage=row["failed_stage"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_annotation(row: sqlite3.Row) -> Annotation:
    return Annotation(
        annotation_id=row["annotation_id"],
        job_id=row["job_id"],
        block_id=row["block_id"],
        body=row["body"],
        tag=row["tag"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _block_order(block_id: str) -> tuple[int, int]:
    """Block number → sort key.

    You cannot use `block_id` as a string sort: "10:2" will be sorted before "9:3", and the comments in the report will be out of order.
    There is only one place for analysis: `research.parse_block_id`. We do not rewrite the regular rules here to avoid the two sets of rules from drifting.
    If it cannot be parsed (theoretically it won't exist in the library, unless someone manually changes the DB), it will be ranked at the end, rather than silently inserted at the front.
    """
    return parse_block_id(block_id) or (10**9, 10**9)


class JobStore:
    """Task status table. Multiple threads (to_thread / event loop) share the connection and use locks to serialize writes. """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        # Another process (such as the old worker of uvicorn --reload) waits while temporarily holding the write lock instead of throwing it directly
        # "database is locked" (corresponding to the SQLite concurrent write lock in GUI project bug #36).
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Add the added columns to the existing old database (`ALTER TABLE ADD COLUMN` is reentrant). """
        existing = {row["name"] for row in self._conn.execute("PRAGMA table_info(jobs)")}
        for column, ddl in _ADDED_COLUMNS:
            if column not in existing:
                self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {ddl}")

    def create(self, filename: str, source_path: Path, output_path: Path) -> Job:
        job = Job(
            job_id=uuid.uuid4().hex[:16],
            filename=filename,
            source_path=str(source_path),
            output_path=str(output_path),
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    job_id, filename, source_path, output_path, status, stage,
                    progress, total, stats, error, cancel_requested, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, '{}', '', 0, ?, ?)
                """,
                (
                    job.job_id,
                    job.filename,
                    job.source_path,
                    job.output_path,
                    job.status,
                    job.stage,
                    job.created_at,
                    job.updated_at,
                ),
            )
            self._conn.commit()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None

    def list(self, limit: int = 50) -> list[Job]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row_to_job(row) for row in rows]

    def update(self, job_id: str, **fields: object) -> None:
        if not fields:
            return
        allowed = {
            "status",
            "stage",
            "progress",
            "total",
            "error",
            "error_code",
            "allow_degraded",
            "failed_stage",
            "cancel_requested",
        }
        assignments: list[str] = []
        values: list[object] = []
        for key, value in fields.items():
            if key == "stats":
                assignments.append("stats = ?")
                values.append(json.dumps(value, ensure_ascii=False))
            elif key in allowed:
                assignments.append(f"{key} = ?")
                values.append(value)
        if not assignments:
            return
        assignments.append("updated_at = ?")
        values.append(_now())
        values.append(job_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE jobs SET {', '.join(assignments)} WHERE job_id = ?", values
            )
            self._conn.commit()

    def request_cancel(self, job_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                f"UPDATE jobs SET cancel_requested = 1, updated_at = ? WHERE job_id = ? AND status NOT IN ({_TERMINAL_SQL})",
                (_now(), job_id),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def cancel_requested(self, job_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT cancel_requested FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        return bool(row["cancel_requested"]) if row else False

    def delete(self, job_id: str) -> bool:
        """Deletes a job record along with its comments from the repository. The production file is cleaned up by the caller (see `main.delete_job`)."""
        with self._lock:
            self._conn.execute("DELETE FROM annotations WHERE job_id = ?", (job_id,))
            cursor = self._conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))
            self._conn.commit()
        return cursor.rowcount > 0

    # --------------------------------------------------------------- Comments
    #
    # Different from the same database as the task: the comment is "something written by the person who read the manuscript". When the task is deleted, it will be cleared together (`delete`).
    #Whether the block number exists is verified by the gateway layer using the layout JSON (format 422 / there is no 409 in the layout). This layer only accesses -
    # When the storage layer reads the layout, the two sets of failure reasons, "library" and "file", will be mixed together, and it will not be able to give an accurate code to the frontend.

    def add_annotation(self, job_id: str, block_id: str, body: str, tag: str = "note") -> Annotation:
        annotation = Annotation(
            annotation_id=uuid.uuid4().hex[:16],
            job_id=job_id,
            block_id=block_id,
            body=body,
            tag=tag,
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO annotations (
                    annotation_id, job_id, block_id, body, tag, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    annotation.annotation_id,
                    annotation.job_id,
                    annotation.block_id,
                    annotation.body,
                    annotation.tag,
                    annotation.created_at,
                    annotation.updated_at,
                ),
            )
            self._conn.commit()
        return annotation

    def list_annotations(self, job_id: str) -> list[Annotation]:
        """Return according to the order of blocks in the document, and according to the writing time within the same block.

        Both the panel and the exported report are scenarios of "reading along the manuscript": arranging by creation time will separate two comments on the same block.
        There are more than a dozen items, and you have to look for them in the list yourself when checking. Sorting goes here instead of leaving it to SQL: `ORDER BY block_id`
        It is string order, "10:2" will be sorted before "9:3".
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM annotations WHERE job_id = ?", (job_id,)
            ).fetchall()
        items = [_row_to_annotation(row) for row in rows]
        items.sort(key=lambda item: (*_block_order(item.block_id), item.created_at, item.annotation_id))
        return items

    def get_annotation(self, job_id: str, annotation_id: str) -> Annotation | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM annotations WHERE job_id = ? AND annotation_id = ?",
                (job_id, annotation_id),
            ).fetchone()
        return _row_to_annotation(row) if row else None

    def update_annotation(
        self,
        job_id: str,
        annotation_id: str,
        *,
        body: str | None = None,
        tag: str | None = None,
    ) -> Annotation | None:
        """Correction text/category; if neither is provided, return as is (not an error, just no operation). """
        assignments: list[str] = []
        values: list[object] = []
        if body is not None:
            assignments.append("body = ?")
            values.append(body)
        if tag is not None:
            assignments.append("tag = ?")
            values.append(tag)
        if not assignments:
            return self.get_annotation(job_id, annotation_id)
        assignments.append("updated_at = ?")
        values.append(_now())
        values.extend([job_id, annotation_id])
        with self._lock:
            self._conn.execute(
                f"UPDATE annotations SET {', '.join(assignments)}"
                " WHERE job_id = ? AND annotation_id = ?",
                values,
            )
            self._conn.commit()
        return self.get_annotation(job_id, annotation_id)

    def delete_annotation(self, job_id: str, annotation_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM annotations WHERE job_id = ? AND annotation_id = ?",
                (job_id, annotation_id),
            )
            self._conn.commit()
        return cursor.rowcount > 0

    def mark_interrupted(self) -> int:
        """Converge the non-final state tasks left over from the previous round of processes to the failed state, and record the interruption stage for continued running.

        When the process is forcibly killed (or the EXE/container is directly terminated) lifespan will not be executed, and the `running` state will remain permanently.
        Curry: The front-end progress bar is stuck and will not advance, and the download always returns 409. Clear the account first when starting to avoid "the status is left in the library"
        But no one is responsible for promoting it" (corresponding to GUI project bug #7 state persistence, #26/#27 exception not visible).

        But "clearing accounts" does not mean "doing the task in vain": the extracted JSON and translation cache are still on the disk, `failed_stage`
        By recording the step where the process died, the front-end can give "continue" instead of forcing the user to retransmit (corresponding to the restart and continuation of plan.md).
        """
        with self._lock:
            rows = self._conn.execute(
                f"SELECT job_id, stage FROM jobs WHERE status NOT IN ({_TERMINAL_SQL})"
            ).fetchall()
            for row in rows:
                resumable = row["stage"] in RESUMABLE_STAGES
                self._conn.execute(
                    "UPDATE jobs SET status = 'failed', stage = 'failed', failed_stage = ?, "
                    "error = ?, error_code = ?, updated_at = ? WHERE job_id = ?",
                    (
                        row["stage"] if resumable else "",
                        "服务重启，任务已中断，可点「继续」从该阶段续跑"
                        if resumable
                        else "服务重启，任务已中断，请重新上传",
                        "interrupted" if resumable else "interrupted_unresumable",
                        _now(),
                        row["job_id"],
                    ),
                )
            self._conn.commit()
        return len(rows)

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _rewrite_stats(rewrite: RewriteReport) -> dict[str, object]:
    """Backfill report → `job.stats["rewrite"]`. The first run is shared with the block-level action rearrangement, and the caliber on both sides must be the same. """
    return rewrite_summary(rewrite)


class JobRunner:
    """Run "Extract → Translate → Backfill" as a background task, and continue to write the progress back to `jobs.db`. """

    def __init__(self, settings: Settings, store: JobStore) -> None:
        self.settings = settings
        self.store = store
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # Application-level sharing: All tasks share a translation client (including an AIMD current limiter) and a cache connection.
        # When one set is created for each task, the actual concurrency of uploading N documents at the same time is N × MAX_CONCURRENCY.
        self._client: TranslationClient | None = None
        self._cache: TranslationCache | None = None
        # Gate for the number of tasks running simultaneously; excess tasks will be parked in slots such as queued and will not preempt model quotas.
        self._slots: asyncio.Semaphore | None = None
        # Each task of block-level actions is mutually exclusive: when two actions are concurrent, they will "read the translation → rearrange the entire product", and the staggered execution will
        # Let the one written later overwrite the previous one based on the expired snapshot (the product and stats do not match). The number of tasks is limited and will not be cleared.
        self._action_locks: dict[str, asyncio.Lock] = {}

    def _shared(self) -> tuple[TranslationClient, TranslationCache]:
        """Lazy creation of shared clients and caches.

        `asyncio` primitives (limiter's Condition, slot semaphore) cannot be pre-constructed here:
        `create_app()` will execute JobRunner.__init__ during the import period, and TestClient / uvicorn's
        The run loop is in another thread, and pre-construction will be tied to the wrong loop.
        """
        if self._client is None:
            self._client = TranslationClient(self.settings)
        if self._cache is None:
            self._cache = TranslationCache(self.settings.cache_db)
        return self._client, self._cache

    def _slot_gate(self) -> asyncio.Semaphore:
        if self._slots is None:
            self._slots = asyncio.Semaphore(max(1, self.settings.max_active_jobs))
        return self._slots

    def client(self) -> TranslationClient:
        """Get the application-level shared client to reuse the connection pool and current limiter for question and answer interfaces such as `/chat`."""
        client, _ = self._shared()
        return client

    def update_settings(self, settings: Settings) -> None:
        """Hot swap configuration (typical scenario: the user fills in the API Key in the settings panel).

        The shared client reads `self.settings` on request (see `TranslationClient.complete/_post`),
        So replacing the snapshot in place will take effect. The httpx client is deliberately not rebuilt here: `aclose()` is required to rebuild the old connection.
        It will interrupt the running tasks at the same time, and there are often tasks running when the user changes the Key.
        """
        self.settings = settings
        if self._client is not None:
            self._client.settings = settings

    def submit(self, job_id: str) -> asyncio.Task[None]:
        task = asyncio.create_task(self._run(job_id), name=f"job-{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(job_id, None))
        return task

    async def cancel(self, job_id: str) -> bool:
        if not self.store.request_cancel(job_id):
            return False
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            # If only the flag is set, the cancellation will not take effect until a translation request comes back; canceling the coroutine can make httpx
            # The waiting response is immediately interrupted, and in-transit requests no longer burn the quota in vain.
            task.cancel()
        return True

    async def stop(self, job_id: str) -> None:
        """Abort the task that is still running and wait for it to actually exit, so that it can be called before deleting the task.

        When only setting the cancellation flag (or just `cancel()` without waiting), the coroutine may write the file after the product file is deleted.
        Come out, leaving an orphan product without any mission.
        """
        task = self._tasks.get(job_id)
        if task is None or task.done():
            return
        self.store.request_cancel(job_id)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        if self._client is not None:
            await self._client.close()
        if self._cache is not None:
            self._cache.close()

    def _check_cancel(self, job_id: str) -> None:
        if self.store.cancel_requested(job_id):
            raise JobCancelled(f"任务 {job_id} 已取消")

    def _fail(self, job_id: str, status: str, stage: str, error: str, code: str = "internal") -> None:
        """Enter the final state, and record "which step it stopped before interrupting" into `failed_stage` for continuation judgment.

        If you don't do this, `stage` will be overwritten as failed/cancelled, and the step where the task died will never be found.
        "Continue" is out of the question. `code` is the error code read by the program (see `ERROR_CATALOG`),
        `error` is still a description for people to see.
        """
        current = self.store.get(job_id)
        interrupted = current.stage if current is not None else ""
        self.store.update(
            job_id,
            status=status,
            stage=stage,
            failed_stage=interrupted if interrupted in RESUMABLE_STAGES else "",
            error=error,
            error_code=code,
        )

    def resume(self, job_id: str, allow_degraded: bool = False) -> bool:
        """Continue running from the last interrupted stage: reuse the extracted JSON that has been downloaded, and the cached paragraphs will no longer request the model.

        `allow_degraded=True` is the authorization given by the user at the degradation decision point (see `degradation_required`):
        Clicking "Continue" means "the pages without text layers can be omitted." Once authorization is given, it remains on the task (without the
        Clicking on the parameter will not erase it), and it is not given by default - there is no decision for the user on missing pages.
        """
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            return False
        job = self.store.get(job_id)
        if job is None or not job.resumable or not Path(job.source_path).exists():
            return False
        # Reset to the new state and then dispatch: cancel_requested must be cleared, otherwise the continued coroutine will be judged to be canceled as soon as it enters the door.
        self.store.update(
            job_id,
            status="queued",
            stage="queued",
            failed_stage="",
            progress=0,
            total=0,
            error="",
            error_code="",
            allow_degraded=allow_degraded or job.allow_degraded,
            cancel_requested=False,
        )
        self.submit(job_id)
        return True

    async def apply_block_action(
        self, job_id: str, block_id: str, action: str
    ) -> dict[str, object]:
        """Execute "Keep original text / Retranslate / Ignore / Cancel" for a single block. If necessary, rearrange the entire article and re-inspect the quality.

        `rewrite_pdf` only has the entire entry, so there is no shortcut to "rearrange only one piece": changing one piece also requires rewriting the entire article.
        product. The cost is acceptable - retranslation is usually only one more request (remaining blocks still hit the cache), reordering is native CPU
        live; the advantage is that the product is always the result of "a complete backfill", rather than a file modified by a partial patch.

        Decisions and translations are stored separately: `keep` just "removes this piece during rearrangement", and the translation itself remains in the placement file.
        Therefore, "undo" can put back the original version without re-requesting the model.
        """
        if action not in BLOCK_ACTIONS:
            raise BlockActionError(f"未知动作：{action}")
        job = self.store.get(job_id)
        if job is None:
            raise BlockActionError(f"任务不存在：{job_id}")
        if job.status not in {"done", "done_with_warnings"}:
            raise BlockActionError(f"任务尚未完成（{job.status}），暂时不能处理单块")

        settings = self.settings
        source = Path(job.source_path)
        output = Path(job.output_path)
        tpath = translations_path(source, settings)
        if not tpath.exists():
            # The translation placement was added in this change: the old tasks that were completed before the upgrade did not have this file, and the entire translation will be deleted after rearrangement.
            # Discard (`rewrite_pdf` preserves the original text for unsupplied chunks). It is better to refuse explicitly than to quietly erase the product.
            raise BlockActionError("该任务的译文没有落盘（升级前的旧任务），请重新翻译整篇")

        async with self._action_locks.setdefault(job_id, asyncio.Lock()):
            try:
                layout, ctx = await asyncio.to_thread(load_layout, layout_path(source, settings))
                translations, stored_fingerprint = await asyncio.to_thread(
                    load_translations_payload, tpath
                )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # Bad JSON should not become 500: it is a state that the user can handle just like "the translation is not on disk".
                raise BlockActionError(
                    f"版面或译文文件损坏（{type(exc).__name__}），请重新翻译整篇"
                ) from exc
            # The translation and the layout must have the same source: block numbers may be added, deleted/rearranged after the layout is redrawn, and applying the old translation only by block number will cause other
            # The sentences of the paragraph are written in this block (actual test: old translation + new layout replay, full page serialization). Old format has no fingerprint
            # (empty string) cannot be judged, and the original behavior is used.
            current_fingerprint = str(layout.stats.get("extract_fingerprint") or "")
            if stored_fingerprint and current_fingerprint != stored_fingerprint:
                raise BlockActionError(
                    "译文与当前版面不是同一版抽取结果（版面已重抽），请重新翻译整篇"
                )
            block = layout.blocks_by_id().get(block_id)
            if block is None:
                raise BlockActionError(f"版面里没有这个块：{block_id}")

            stats = dict(job.stats)
            decisions = dict(stats.get("block_decisions") or {})
            failures = dict(stats.get("failures") or {})
            retranslated = False

            if action == "retranslate":
                client, cache = self._shared()
                pipeline = TranslationPipeline(settings, client=client, cache=cache)
                outcome = await pipeline.run(
                    layout, ctx, job_id=job_id, refresh=True, only_block_ids={block_id}
                )
                translated = outcome.translations.get(block_id)
                if translated is None:
                    raise BlockActionError(
                        "重译失败：" + (outcome.failures.get(block_id) or "模型没有返回内容")
                    )
                translations[block_id] = translated
                failures.pop(block_id, None)
                decisions.pop(block_id, None)
                retranslated = True
                self._merge_translate_stats(stats, outcome.stats.as_dict())
            elif action == "keep":
                decisions[block_id] = "keep"
            elif action == "ignore":
                decisions[block_id] = "ignore"
            else:  # restore: clear the decision and make the version of the translation take effect again
                decisions.pop(block_id, None)

            rewritten = action not in _NO_REWRITE_ACTIONS
            if rewritten:
                # `keep` blocks are not included in `translations`, and `rewrite_pdf` naturally leaves the original text on the page.
                effective = {
                    bid: text
                    for bid, text in translations.items()
                    if decisions.get(bid) != "keep"
                }
                rewrite = await asyncio.to_thread(
                    rewrite_pdf, source, output, layout, ctx, effective, settings
                )
                # If the quality inspection fails, the product "has been rescheduled successfully and can be downloaded" should not be judged as a failure: it will be downgraded to an alarm.
                # Write the reason into stats, the status is still completed (rule: diagnostic information must not change the success or failure of the task).
                report = None
                try:
                    report = await asyncio.to_thread(
                        audit, source, output, layout, ctx, effective, rewrite, settings
                    )
                except Exception as exc:  # noqa: BLE001 - Any quality inspection exception should not roll back the product
                    stats["audit_error"] = f"{type(exc).__name__}: {exc}"
                stats["rewrite"] = _rewrite_stats(rewrite)
                if report is not None:
                    stats["quality"] = report.as_dict()
                status = (
                    "done_with_warnings"
                    if report is None or report.warnings
                    else "done"
                )
            else:
                # "Ignore" the immovable product. The product and quality inspection results will remain the same, and the status should not be changed by this step.
                status = job.status

            stats["failures"] = failures
            stats["block_decisions"] = decisions
            if retranslated:
                # First reschedule successfully and then put it to disk: when the rescheduling fails, the new translation is already stored in the cache, and retrying does not require another request.
                await asyncio.to_thread(
                    save_translations,
                    translations,
                    tpath,
                    fingerprint=current_fingerprint,
                )
            self.store.update(job_id, status=status, stats=stats)
            return {
                "job_id": job_id,
                "block_id": block_id,
                "action": action,
                "decision": decisions.get(block_id, ""),
                "status": status,
                "rewritten": rewritten,
            }

    @staticmethod
    def _merge_translate_stats(stats: dict[str, object], extra: dict[str, object]) -> None:
        """Incorporate the cost of single-block retranslation into the task account (modify `stats["translate"]` in place).

        If not, the cost seen on the interface will always be the first run. If the user clicks "Retranslate" several times, it will be considered free.
        """
        merged = stats.get("translate")
        if not isinstance(merged, dict):
            return
        for key in (
            "requests",
            "retries",
            "throttled",
            "cache_misses",
            "prompt_tokens",
            "completion_tokens",
            "tokens_consumed",
        ):
            merged[key] = int(merged.get(key, 0) or 0) + int(extra.get(key, 0) or 0)
        for key in ("cost_estimate", "elapsed_seconds"):
            merged[key] = round(
                float(merged.get(key, 0.0) or 0.0) + float(extra.get(key, 0.0) or 0.0), 6
            )

    async def _run(self, job_id: str) -> None:
        job = self.store.get(job_id)
        if job is None:
            return
        client, cache = self._shared()
        try:
            # Queue gate: Tasks exceeding MAX_ACTIVE_JOBS stop in queued and other slots.
            async with self._slot_gate():
                self._check_cancel(job_id)
                await self._execute(
                    job_id, Path(job.source_path), Path(job.output_path), client, cache
                )
        except JobCancelled as exc:
            self._fail(job_id, "cancelled", "cancelled", str(exc), code="cancelled_by_user")
        except asyncio.CancelledError:
            # The user cancels through the asyncio layer interrupt (see cancel). The task has converged and can be swallowed;
            # The interrupt of process exit (shutdown) must continue to be thrown, otherwise the shutdown process will be stuck.
            user_cancel = self.store.cancel_requested(job_id)
            self._fail(
                job_id,
                "cancelled",
                "cancelled",
                "用户取消" if user_cancel else "进程退出",
                code="cancelled_by_user" if user_cancel else "shutdown",
            )
            if not user_cancel:
                raise
        except Exception as exc:  # Any kind of failure must fall into the task status to facilitate front-end display
            self._fail(
                job_id,
                "failed",
                "failed",
                f"{type(exc).__name__}: {exc}",
                code=_classify_failure(exc),
            )

    async def _execute(
        self,
        job_id: str,
        source: Path,
        output: Path,
        client: TranslationClient,
        cache: TranslationCache,
    ) -> None:
        timings = StageTimings()
        timings.start("extract")
        self.store.update(job_id, status="running", stage="extracting")
        # Task-level configuration snapshot: A task uses the same model/prompt word/term glossary configuration from beginning to end. The user changed the settings midway
        # (or hot-swapping the API Key) only affects new tasks submitted later, otherwise there will be "The cache key is calculated according to the old model, and the request is hit."
        #NewModel" is a self-contradictory state. The key itself is still read upon request, and changing the Key takes effect immediately on new requests.
        settings = self.settings
        cached = layout_path(source, settings)
        reused = False
        if cached.exists():
            # It has been extracted before the interruption: read back JSON directly, eliminating the need for an entire geometric analysis.
            try:
                layout, ctx = await asyncio.to_thread(load_layout, cached)
                reused = True
            except (OSError, ValueError, KeyError, TypeError):
                # JSON truncation/missing fields (disk failure, legacy of non-atomic writes from older versions): press "No Cache"
                # Re-extract instead of letting a bad file permanently block the task in failed - keep the bad file and it will work again next time
                # If hit, delete them all.
                cached.unlink(missing_ok=True)
        if not reused:
            layout, ctx = await asyncio.to_thread(extract_layout, source, settings)
            await asyncio.to_thread(save_layout, layout, cached)
        # Whether it can be reused does not depend on "whether there is JSON", but on fingerprints: algorithm version, original content, OCR configuration, chart/formula/
        # Any changes in the reference strategy will be automatically re-extracted, no longer relying on manual work. Remember to add `--refresh-layout`.
        refresh_reason = ""
        if reused:
            refresh_reason = await asyncio.to_thread(
                layout_stale_reason, layout, source, settings
            )
        if refresh_reason:
            layout, ctx = await asyncio.to_thread(extract_layout, source, settings)
            await asyncio.to_thread(save_layout, layout, cached)
            reused = False
        self._check_cancel(job_id)

        ocr_pages = [int(p) for p in (layout.stats.get("ocr_required_pages") or [])]
        # The criterion is "not a single block was drawn", not "no translatable blocks": the blocks in the Chinese original manuscript will be marked as `native`
        # Leave it as is (see `_is_native_cjk`), which is also a zero-translatable block, but the extraction itself is successful.
        if ocr_pages and layout.stats.get("blocks", 0) == 0:
            # Image PDF will "successfully extract zero content": if no error is reported, the user will only get an untouched copy
            # Output, no reason at all. It clearly fails here and indicates that the text layer is missing; even after turning on OCR, we still get here.
            # Explain that even OCR does not recognize the text on this page. Please explain what is the case.
            hint = (
                "这一页连 OCR 都没识别出文字，可能扫描质量过低或页面本身是空白。"
                if settings.ocr_engine != "off"
                else "需要先 OCR 再翻译（在 .env 里设 OCR_ENGINE=rapidocr 即可启用内置识别）。"
            )
            self.store.update(
                job_id,
                status="failed",
                stage="failed",
                error=f"该 PDF 共 {len(ocr_pages)} 页没有可提取的文本层"
                f"（如第 {ocr_pages[0] + 1} 页），{hint}",
                error_code="ocr_required",
                stats={
                    "extract": layout.stats,
                    "reused_layout": reused,
                    "layout_refresh_reason": refresh_reason,
                },
            )
            return
        # When the quality level is lower than "original lossless restoration", "whether to accept it or not" is the user's decision-making point, so I won't quietly do it for him here.
        #decision. The `ocr` file has been authorized by someone (OCR_ENGINE=rapidocr is a switch turned on by the user himself, and the content is also complete),
        # The only thing that needs to be stopped at this point is `partial`: a few pages have neither text layer nor OCR. If you continue to run these pages, there will be a lack of content.
        # The authorization method is to click "Continue" (`resume(allow_degraded=True)`) - that is the answer to this question.
        tier = layout_tier(layout.stats)
        job = self.store.get(job_id)
        if tier == TIER_PARTIAL and not (job.allow_degraded if job else False):
            missing = degraded_pages(layout.stats)
            pages_text = "、".join(f"第 {page + 1} 页" for page in missing[:5])
            more = f" 等 {len(missing)} 页" if len(missing) > 5 else ""
            self.store.update(
                job_id,
                status="failed",
                stage="failed",
                # Completion can be continued: When the user clicks "Continue", the layout JSON and the translated parts can be directly reused, without re-extracting and re-translating.
                failed_stage="extracting",
                error=f"{pages_text}{more}没有可提取的文本层，"
                f"继续翻译的话这些页会缺内容（其余页正常翻译）",
                error_code="degradation_required",
                stats={
                    "extract": layout.stats,
                    "reused_layout": reused,
                    "layout_refresh_reason": refresh_reason,
                },
            )
            return
        # progress / total uses the "number of texts to be translated after deduplication" throughout the process: press the progress callback to report,
        # The closing value is also set according to it. Mixing "number of translatable blocks" will cause progress to exceed total at the end.
        timings.start("translate")
        self.store.update(
            job_id,
            stage="translating",
            total=0,
            progress=0,
            stats={
                "extract": layout.stats,
                "reused_layout": reused,
                "layout_refresh_reason": refresh_reason,
            },
        )

        def on_progress(done: int, total: int) -> None:
            self._check_cancel(job_id)
            self.store.update(job_id, progress=done, total=total)

        pipeline = TranslationPipeline(settings, client=client, cache=cache)
        # `job_id` is taken all the way to the model call: the shared client presses it to record the number of requests/retries/limits to this task account.
        # When two tasks are concurrent, they will no longer count each other.
        result = await pipeline.run(layout, ctx, progress=on_progress, job_id=job_id)
        self._check_cancel(job_id)
        # The translation is placed on the disk at the end of the task: `rewrite_pdf` is a complete rewrite, without single block entry, and the interface says "Keep the original text /
        #Retranslate / Ignore" If you can only change one piece and rearrange it, you have to let each piece of translation survive this task.
        # With extraction fingerprint: The block number may change after the layout is re-extracted, and translations from different sources will be rejected based on this when the block-level action is read back.
        await asyncio.to_thread(
            save_translations,
            result.translations,
            translations_path(source, settings),
            fingerprint=str(layout.stats.get("extract_fingerprint") or ""),
        )

        timings.start("rewrite")
        self.store.update(job_id, stage="rewriting")
        rewrite = await asyncio.to_thread(
            rewrite_pdf, source, output, layout, ctx, result.translations, settings
        )
        # The backfill report is "I think it's written". The independent quality inspection reads back the placed product and checks it again.
        # Cross-border does not change the product availability, but only downgrades the status to done_with_warnings and lists the problem blocks.
        # When the quality inspection itself throws an exception (the product cannot be read, the font is abnormal), it will not fail: the product has been placed on the market and can be downloaded.
        #Writing the reasons into stats for users to see is more reasonable than letting a good product turn into 409.
        report = None
        audit_error = ""
        timings.start("audit")
        try:
            report = await asyncio.to_thread(
                audit, source, output, layout, ctx, result.translations, rewrite, settings
            )
        except Exception as exc:  # noqa: BLE001
            audit_error = f"{type(exc).__name__}: {exc}"
        stats_payload: dict[str, object] = {
            "extract": layout.stats,
            "reused_layout": reused,
            "layout_refresh_reason": refresh_reason,
            "translate": result.stats.as_dict(),
            "rewrite": _rewrite_stats(rewrite),
            "quality": report.as_dict() if report is not None else None,
            "failures": result.failures,
            # Replace the order of the translation: There is a translation, but the order of the formulas is different from the original text. The original text is retained in the PDF, and the translation can be read in the comparison column.
            "order_mismatched": sorted(result.order_mismatched),
            # Block-level decisions (`block_id` → `keep` / `ignore`). Empty dictionaries must also be sent: the frontend will judge based on this
            # "Which blocks have the user manually intervened in this version of the product?" Missing keys and "no intervention" are two different things on the frontend.
            "block_decisions": {},
            "stage_seconds": timings.finish(),
        }
        if audit_error:
            stats_payload["audit_error"] = audit_error
        self.store.update(
            job_id,
            status="done_with_warnings" if report is None or report.warnings else "done",
            stage="done",
            progress=result.stats.unique_texts,
            total=result.stats.unique_texts,
            stats=stats_payload,
        )
