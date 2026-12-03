"""System-level interface: health checks, model settings, glossary."""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException

from ..config import (
    APP_VERSION,
    FROZEN,
    apply_workspace_settings,
    load_workspace_settings,
    save_workspace_settings,
    secret_storage,
)
from ..glossary import Glossary, glossary_payload, load_glossary, parse_entries, save_glossary
from ..pdf_engine import EXTRACT_ALGORITHM_VERSION
from ..pdf.fonts import font_preset_statuses, font_runtime_status, load_cjk_font, load_latin_font
from ..services.models import fallback_catalog, model_catalog
from .deps import Services

# These two names will stop serving on July 24, 2026, but they are everywhere in old documents and screenshots. After saving the configuration, it will not be displayed when saving.
# Report an error, but wait until the task reaches the translation stage before 0% failure. The troubleshooting cost is extremely high - so stop it at the save step.
RETIRED_MODELS = {
    "deepseek-chat": "deepseek-flash",
    "deepseek-reasoner": "deepseek-v4-pro",
}


def _build_time() -> str | None:
    """Modification time of the packaged exe; running the source code returns None."""
    if not FROZEN:
        return None
    try:
        stat = Path(sys.executable).stat()
    except OSError:
        return None
    return datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")


def system_router(services: Services) -> APIRouter:
    router = APIRouter()

    def _settings_payload() -> dict[str, object]:
        """Set the things to be displayed in the panel. **Plain text Key will never appear in the response**, only "whether it has been configured" will be returned. """
        resolved = services.settings
        stored = load_workspace_settings(resolved.workspace_dir)
        return {
            "dsh_account": resolved.dsh_account,
            "api_key_configured": bool(resolved.api_key),
            # "Not matched" and "matched but cannot be unlocked locally" will both leave the Key empty, but the latter must prompt for refilling.
            "api_key_unreadable": stored.api_key_unreadable and not resolved.dsh_account,
            "secret_storage": secret_storage(),
            "chat_model": resolved.chat_model,
            "reasoner_model": resolved.reasoner_model,
            "cjk_font_preset": resolved.cjk_font_preset,
            "latin_font_preset": resolved.latin_font_preset,
            "cjk_font_path": str(resolved.cjk_font_path) if resolved.cjk_font_path else "",
            "latin_font_path": str(resolved.latin_font_path) if resolved.latin_font_path else "",
            "cjk_font_presets": font_preset_statuses("cjk", resolved),
            "latin_font_presets": font_preset_statuses("latin", resolved),
            "cjk_font_runtime": font_runtime_status("cjk", resolved),
            "latin_font_runtime": font_runtime_status("latin", resolved),
        }

    @router.get("/api/models")
    async def list_models() -> dict[str, object]:
        """Official model directory (`GET /models`), for drop-down in the settings panel.

        When there is no Key, network failure or upstream error, return to the built-in list with `error`; the panel is still available, but
        Options are not up to date. Cache for 5 minutes to avoid calling the API every time you open the settings.
        """
        resolved = services.settings
        if not resolved.api_key:
            detail = (
                "DSH 账号当前不可用，返回内置模型列表"
                if resolved.dsh_account
                else "未配置 API Key，返回内置模型列表"
            )
            return fallback_catalog(resolved, detail)
        return await model_catalog(services.runner.client(), resolved)

    @router.get("/api/health")
    async def health() -> dict[str, object]:
        resolved = services.settings
        return {
            "status": "ok",
            "model": resolved.chat_model,
            "reasoner_model": resolved.reasoner_model,
            "dsh_account": resolved.dsh_account,
            "api_key_configured": bool(resolved.api_key),
            "cache_entries": resolved.cache_db.exists(),
            # Version self-certification: Which set of extraction rules is used to calculate the product, which version of the prompt words is translated, and whether the packaged version is used.
            "app_version": APP_VERSION,
            "algorithm_version": EXTRACT_ALGORITHM_VERSION,
            "prompt_version": resolved.prompt_version,
            "frozen": FROZEN,
            "build_time": _build_time(),
            "instance_id": (os.environ.get("SCITRANS_INSTANCE_ID") or "").strip() or None,
        }

    @router.get("/api/settings")
    async def read_settings() -> dict[str, object]:
        return _settings_payload()

    @router.put("/api/settings")
    async def write_settings(payload: dict[str, object] = Body(...)) -> dict[str, object]:
        """Save the model access configuration to the workspace and make subsequent requests use the new values immediately.

        - `api_key` omitted = do not change the existing key (no need to refill the Key when only changing the model name); empty string = clear.
        - Re-overlay the configuration (instead of changing it in place) so that "Clear Key" can correctly fall back to the environment variable.
        """
        if services.settings.dsh_account and "api_key" in payload:
            raise HTTPException(
                status_code=409,
                detail="当前使用 DSH 登录账户，不能在插件里保存 API Key",
            )
        fields: dict[str, str] = {}
        for name in (
            "api_key",
            "chat_model",
            "reasoner_model",
            "cjk_font_preset",
            "latin_font_preset",
            "cjk_font_path",
            "latin_font_path",
        ):
            value = payload.get(name)
            if value is None:
                continue
            if not isinstance(value, str):
                raise HTTPException(status_code=422, detail=f"{name} 必须是字符串")
            fields[name] = value
        for name in ("chat_model", "reasoner_model"):
            model = fields.get(name)
            if model in RETIRED_MODELS:
                raise HTTPException(
                    status_code=422,
                    detail=f"{model} 已于 2026-07-24 停止服务，请改用 {RETIRED_MODELS[model]}",
                )

        font_change = any(
            name in fields
            for name in (
                "cjk_font_preset",
                "latin_font_preset",
                "cjk_font_path",
                "latin_font_path",
            )
        )
        candidate = services.settings
        if font_change:
            for kind, prefix in (("cjk", "cjk"), ("latin", "latin")):
                preset_key = f"{prefix}_font_preset"
                path_key = f"{prefix}_font_path"
                preset_value = fields.get(preset_key, getattr(candidate, preset_key)).strip()
                path_value = fields.get(
                    path_key,
                    str(getattr(candidate, path_key) or ""),
                ).strip()
                if preset_value == "custom" and not path_value:
                    raise HTTPException(status_code=422, detail="自定义字体必须填写字体文件路径")
                # Non-customized defaults no longer retain old custom paths to avoid silently reusing wrong files when switching back to custom next time.
                if preset_key in fields and preset_value != "custom":
                    fields[path_key] = ""
                    path_value = ""
                candidate = replace(
                    candidate,
                    **{preset_key: preset_value or "auto", path_key: Path(path_value) if path_value else None},
                )
                try:
                    if kind == "cjk":
                        load_cjk_font(candidate)
                    else:
                        load_latin_font(candidate)
                except Exception as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not fields:
            raise HTTPException(
                status_code=422,
                detail="没有可保存的字段",
            )

        await asyncio.to_thread(
            lambda: save_workspace_settings(services.settings.workspace_dir, **fields)
        )
        services.apply_settings(apply_workspace_settings(services.base))
        return _settings_payload()

    @router.get("/api/glossary")
    async def get_glossary() -> dict[str, object]:
        """Current glossary. Return the body with `fingerprint`, and the frontend will use this to determine "which version is in effect". """
        return glossary_payload(
            await asyncio.to_thread(load_glossary, services.settings.glossary_path)
        )

    @router.put("/api/glossary")
    async def put_glossary(payload: dict[str, object] = Body(...)) -> dict[str, object]:
        """The entire table is overwritten.

        The benefit of the glossary is achieved by "cache key fingerprint", so there is no need to manually clear the cache after writing: the old translation will naturally no longer hit.
        Corrupted entries are discarded by `parse_entries`, a bad row should not prevent the entire table from being written.
        """
        entries = payload.get("entries", payload)
        if not isinstance(entries, list):
            raise HTTPException(status_code=422, detail='术语表要求 {"entries": [...]} 形状')
        glossary = Glossary(entries=parse_entries(entries))
        await asyncio.to_thread(save_glossary, services.settings.glossary_path, glossary)
        return glossary_payload(glossary)

    return router
