"""Route shared dependencies: settings, task search, layout/translation files and public validation.

The routing module only receives `Services` and no longer blocks `resolved` / `store` / `runner`:

- `settings` is mutable (`PUT /api/settings` will replace it entirely), and each request reads the current value;
- `job_or_404` / `require_layout` / `require_api_key` collect duplicate 404/409 in one place;
- The file path is uniformly taken from here, and `layout_path(job.source_path, resolved)` no longer appears in the route.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from fastapi import HTTPException

from ..config import Settings
from ..jobs import Job, JobRunner, JobStore
from ..pdf_engine import (
    DocumentLayout,
    layout_path,
    load_layout,
    load_translations,
    translations_path,
)
from ..research import Paragraph, build_index

MAX_STEM_CHARS = 60
_UNSAFE_STEM_RE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff._-]+")


def safe_stem(filename: str | None) -> str:
    """Converge the file names sent by the browser into stems that can be safely downloaded.

    `Path(...).stem` only removes the directory part, and may still leave `:` `*` `?` `"` `<` `>` `|` etc. Windows
    Illegal characters and overlong names will throw `OSError [WinError 123]` when directly spelled into the path.
    """
    stem = _UNSAFE_STEM_RE.sub("_", Path(filename or "document").stem).strip("._-")
    return stem[:MAX_STEM_CHARS] or "document"


def attachment(filename: str) -> dict[str, str]:
    """Download response headers. Give both the ASCII surname and the `filename*` of RFC 5987.

    The paper name is basically in Chinese: if only the former is given, it will turn into a string of question marks, if only the latter is given, old browsers will not recognize it (put `filename=`
    Unescaped non-ASCII header values are inherently illegal).
    """
    fallback = safe_stem(filename).encode("ascii", "ignore").decode().strip("._-") or "download"
    return {
        "Content-Disposition": (
            f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(filename)}'
        )
    }


@dataclass
class Services:
    """Services shared within the application life cycle: settings, task libraries, executors."""

    base: Settings
    settings: Settings
    store: JobStore
    runner: JobRunner
    on_settings_changed: Callable[[Settings], None] = field(default=lambda _settings: None)

    #---------------------------------------------------------------- Tasks and files
    def job_or_404(self, job_id: str) -> Job:
        job = self.store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"任务不存在：{job_id}")
        return job

    def layout_file(self, job: Job) -> Path:
        return layout_path(job.source_path, self.settings)

    def translations_file(self, job: Job) -> Path:
        return translations_path(job.source_path, self.settings)

    def require_layout(self, job: Job, detail: str = "版面结构尚未生成") -> Path:
        path = self.layout_file(job)
        if not path.exists():
            raise HTTPException(status_code=409, detail=detail)
        return path

    def read_layout(self, job: Job) -> DocumentLayout:
        return load_layout(self.require_layout(job))[0]

    def layout_or_none(self, job: Job) -> DocumentLayout | None:
        """None will be returned if the layout JSON cannot be read - the export report will be downgraded accordingly and the reason will be stated."""
        path = self.layout_file(job)
        return load_layout(path)[0] if path.exists() else None

    def translations_or_none(self, job: Job) -> dict[str, str] | None:
        path = self.translations_file(job)
        return load_translations(path) if path.exists() else None

    #-------------------------------------------------------------Public verification
    def require_api_key(self, detail: str = "未配置 DEEPSEEK_API_KEY，无法调用模型") -> None:
        if not self.settings.api_key:
            raise HTTPException(status_code=409, detail=detail)

    def research_index(self, job: Job, detail: str = "版面结构尚未生成，无法检索") -> list[Paragraph]:
        """Create a study index when reading the layout; return to the full block when the entire Chinese manuscript is in `skip_translate`."""
        layout = load_layout(self.require_layout(job, detail))[0]
        index = build_index(layout)
        return index or build_index(layout, translatable_only=False)

    #------------------------------------------------------------- Set hot update
    def apply_settings(self, settings: Settings) -> None:
        """Replace the current configuration and let the shared client synchronize with app.state to get the new value."""
        self.settings = settings
        self.runner.update_settings(settings)
        self.on_settings_changed(settings)
