"""Runtime configuration loaded from environment variables.

Models, concurrency limits, quality thresholds, fonts, and pricing are kept here
so deployment settings can be adjusted without editing application code.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

# Under PyInstaller, `__file__` points to the temporary bundle directory and
# cannot be used to locate writable data.
# * BUNDLE_DIR: read-only bundled resources
# * PROJECT_DIR: writable workspace and configuration
# macOS builds use Application Support; Windows builds keep them beside the exe.
FROZEN = bool(getattr(sys, "frozen", False))

# Shared by `/api/health`, OpenAPI, and the packaging scripts.
APP_VERSION = "0.2.7"


def _frozen_project_dir(
    executable: Path,
    *,
    platform: str | None = None,
    home: Path | None = None,
) -> Path:
    """Return the writable data directory for a frozen build.

    A macOS `.app` bundle may be replaced during an upgrade and its install
    directory may be read-only, so runtime data belongs in Application Support.
    Single-file Windows executables keep the PyInstaller convention of storing
    data beside the executable.
    """
    executable = executable.resolve()
    platform = platform or sys.platform
    home = home or Path.home()
    if platform == "darwin":
        if any(parent.suffix.lower() == ".app" for parent in executable.parents):
            return home / "Library" / "Application Support" / "SciTrans"
    return executable.parent


if FROZEN:
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    PROJECT_DIR = _frozen_project_dir(Path(sys.executable))
else:
    BUNDLE_DIR = Path(__file__).resolve().parents[1]
    PROJECT_DIR = BUNDLE_DIR.parent

BACKEND_DIR = BUNDLE_DIR
DEFAULT_FONT_DIR = BUNDLE_DIR / "assets" / "fonts"
FRONTEND_DIST_DIR = BUNDLE_DIR / "frontend" / "dist" if FROZEN else PROJECT_DIR / "frontend" / "dist"

SETTINGS_FILENAME = "settings.json"
SETTINGS_VERSION = 1
# Prefixes identify the backend used to encrypt a stored API key.
_DPAPI_TAG = "dpapi:v1:"
_KEYCHAIN_TAG = "keychain:v1:"
_PLAIN_TAG = "plain:v1:"
# Shared Keychain service name; each workspace uses a random account UUID.
_KEYCHAIN_SERVICE = "SciTrans"

_WRITE_LOCK = threading.Lock()

# Windows CJK font candidates, in preference order.
# FangSong matches the weight of typical paper text more closely than other
# built-in faces. The remaining entries are ordered fallbacks.
WINDOWS_FONT_CANDIDATES = (
    Path(r"C:\Windows\Fonts\simfang.ttf"),
    Path(r"C:\Windows\Fonts\msyh.ttc"),
    Path(r"C:\Windows\Fonts\msyhbd.ttc"),
    Path(r"C:\Windows\Fonts\simhei.ttf"),
    Path(r"C:\Windows\Fonts\simsun.ttc"),
)

# Latin, numeric, and Greek glyphs use a separate serif family. FangSong's
# Latin glyphs are narrow and do not match the source paper. If none of these
# files exist, rendering falls back to PyMuPDF's built-in Times-Roman.
WINDOWS_LATIN_FONT_CANDIDATES = (
    Path(r"C:\Windows\Fonts\times.ttf"),
    Path(r"C:\Windows\Fonts\timesbd.ttf"),
    Path(r"C:\Windows\Fonts\georgia.ttf"),
    Path(r"C:\Windows\Fonts\constan.ttf"),
)

# macOS CJK candidates for automatic font selection. Songti.ttc can be read but
# is not always writable by PyMuPDF, so it is intentionally absent from this
# automatic chain.
MAC_FONT_CANDIDATES = (
    Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
    Path("/System/Library/Fonts/STHeiti Light.ttc"),
    Path("/System/Library/Fonts/STHeiti Medium.ttc"),
    Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
    Path("/Library/Fonts/Arial Unicode.ttf"),
)

# macOS Latin serif candidates, ordered like the Windows list.
MAC_LATIN_FONT_CANDIDATES = (
    Path("/System/Library/Fonts/Supplemental/Times New Roman.ttf"),
    Path("/Library/Fonts/Times New Roman.ttf"),
    Path("/System/Library/Fonts/Supplemental/Georgia.ttf"),
)


@dataclass(frozen=True)
class FontPreset:
    """A selectable font preset with paths ordered by preference."""

    value: str
    label: str
    paths: tuple[Path, ...]


@lru_cache(maxsize=None)
def _mac_asset_font(name: str) -> tuple[Path, ...]:
    """Locate a macOS font stored under a versioned AssetsV2 hash directory.

    Returns an empty tuple when the font is unavailable so callers can disable
    the preset before it is selected.
    """
    root = Path("/System/Library/AssetsV2")
    if not root.is_dir():
        return ()
    return tuple(sorted(root.glob(f"**/AssetData/{name}")))


def _system_cjk_candidates() -> tuple[Path, ...]:
    """Return the system CJK font candidates for the current platform."""
    if sys.platform == "darwin":
        return MAC_FONT_CANDIDATES
    return WINDOWS_FONT_CANDIDATES


def _system_latin_candidates() -> tuple[Path, ...]:
    """Return the system Latin serif candidates for the current platform."""
    if sys.platform == "darwin":
        return MAC_LATIN_FONT_CANDIDATES
    return WINDOWS_LATIN_FONT_CANDIDATES


def cjk_font_presets() -> tuple[FontPreset, ...]:
    """Return selectable CJK fonts for the current platform."""
    if sys.platform == "darwin":
        return (
            FontPreset("auto", "自动（推荐可写字体）", MAC_FONT_CANDIDATES),
            FontPreset("hiragino-sans-gb", "冬青黑体简体中文", (Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),)),
            FontPreset("stheiti-light", "华文黑体 Light", (Path("/System/Library/Fonts/STHeiti Light.ttc"),)),
            FontPreset("stheiti-medium", "华文黑体 Medium", (Path("/System/Library/Fonts/STHeiti Medium.ttc"),)),
            FontPreset("arial-unicode", "Arial Unicode", (
                Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
                Path("/Library/Fonts/Arial Unicode.ttf"),
            )),
            FontPreset("apple-li-sung", "苹果宋体 Light", _mac_asset_font("AppleLiSung-Light.ttf")),
            FontPreset("simsong", "宋体-简（SimSong）", _mac_asset_font("SimSong.ttc")),
            FontPreset("lisong-pro", "丽宋 Pro", _mac_asset_font("LiSongPro.ttf")),
            FontPreset("lihei-pro", "丽黑 Pro", _mac_asset_font("LiHeiPro.ttf")),
            FontPreset("stxihei", "华文细黑", _mac_asset_font("STXIHEI.ttf")),
            FontPreset("kaiti", "楷体", _mac_asset_font("Kai.ttf") + _mac_asset_font("Kaiti.ttc")),
            FontPreset("yuanti", "圆体", _mac_asset_font("Yuanti.ttc")),
            FontPreset("pingfang", "苹方", _mac_asset_font("PingFang.ttc")),
            FontPreset("custom", "自定义字体文件", ()),
        )
    return (
        FontPreset("auto", "自动（推荐可写字体）", WINDOWS_FONT_CANDIDATES),
        FontPreset("fang-song", "仿宋", (Path(r"C:\Windows\Fonts\simfang.ttf"),)),
        FontPreset("microsoft-yahei", "微软雅黑", (
            Path(r"C:\Windows\Fonts\msyh.ttc"),
            Path(r"C:\Windows\Fonts\msyhbd.ttc"),
        )),
        FontPreset("simhei", "黑体", (Path(r"C:\Windows\Fonts\simhei.ttf"),)),
        FontPreset("simsun", "宋体", (Path(r"C:\Windows\Fonts\simsun.ttc"),)),
        FontPreset("custom", "自定义字体文件", ()),
    )


def latin_font_presets() -> tuple[FontPreset, ...]:
    """Return selectable Latin serif fonts for the current platform."""
    if sys.platform == "darwin":
        return (
            FontPreset("auto", "自动", MAC_LATIN_FONT_CANDIDATES),
            FontPreset("times-new-roman", "Times New Roman", (
                Path("/System/Library/Fonts/Supplemental/Times New Roman.ttf"),
                Path("/Library/Fonts/Times New Roman.ttf"),
            )),
            FontPreset("georgia", "Georgia", (Path("/System/Library/Fonts/Supplemental/Georgia.ttf"),)),
            FontPreset("custom", "自定义字体文件", ()),
        )
    return (
        FontPreset("auto", "自动", WINDOWS_LATIN_FONT_CANDIDATES),
        FontPreset("times-new-roman", "Times New Roman", (Path(r"C:\Windows\Fonts\times.ttf"),)),
        FontPreset("georgia", "Georgia", (Path(r"C:\Windows\Fonts\georgia.ttf"),)),
        FontPreset("custom", "自定义字体文件", ()),
    )


def font_preset_options(kind: str) -> tuple[FontPreset, ...]:
    """Return presets for `cjk` or `latin`; other kinds use the Latin list."""
    return cjk_font_presets() if kind == "cjk" else latin_font_presets()


def font_preset(kind: str, value: str) -> FontPreset | None:
    return next((item for item in font_preset_options(kind) if item.value == value), None)


def _env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env_str(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env_str(name, str(default)))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    return _env_str(name, "1" if default else "0").lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = _env_str(name, ",".join(default))
    items = tuple(part.strip() for part in raw.split(",") if part.strip())
    return items or default


def _dsh_relay_credentials() -> tuple[str, str] | None:
    """Return the current DSH relay URL/token only if it is a usable loopback endpoint."""
    if not _env_bool("SCITRANS_DSH_ACCOUNT", False):
        return None
    url = _env_str("SCITRANS_DSH_LLM_URL", "").rstrip("/")
    token = _env_str("SCITRANS_DSH_LLM_TOKEN", "")
    if not url or not token:
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/") != "/v1"
    ):
        return None
    return url, token


def load_dotenv(path: Path, *, override: bool = False) -> int:
    """Read `KEY=VALUE` in `.env` into `os.environ` and return the number of entries actually written.

    Deliberately not introducing python-dotenv: it only supports `KEY=VALUE`, `#` comments, and optional paired quotes, which is sufficient and has zero dependencies.
    Existing real environment variables are not overwritten by default, maintaining the convention of "process environment > .env file";
    Keys saved in the interface still have the highest priority (see `apply_workspace_settings`).
    """
    if not path.is_file():
        return 0
    written = 0
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").lstrip()
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or not name:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if override or name not in os.environ:
            os.environ[name] = value
            written += 1
    return written


# --------------------------------------------------------------------------------------
# Workspace configuration file: Let the API Key follow the workspace directory without having to reset the environment variables on each machine
# --------------------------------------------------------------------------------------


class _DataBlob(ctypes.Structure):
    """DPAPI's `DATA_BLOB`. """

    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


_CRYPT: tuple[object, object] | None = None


def _crypt():
    """Lazy preparation of DPAPI entry, returns `(crypt32, kernel32)`; non-Windows returns None.

    `ctypes.WinDLL` does not exist on non-Windows, so it can only be retrieved after entering the function, and cannot be evaluated at the top level of the module.
    """
    global _CRYPT
    if os.name != "nt":
        return None
    if _CRYPT is None:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        blob = ctypes.POINTER(_DataBlob)
        crypt32.CryptProtectData.argtypes = [
            blob,
            ctypes.c_wchar_p,
            blob,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            blob,
        ]
        crypt32.CryptProtectData.restype = ctypes.c_bool
        crypt32.CryptUnprotectData.argtypes = [
            blob,
            ctypes.POINTER(ctypes.c_wchar_p),
            blob,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            blob,
        ]
        crypt32.CryptUnprotectData.restype = ctypes.c_bool
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        _CRYPT = (crypt32, kernel32)
    return _CRYPT


def secret_storage() -> str:
    """What kind of disk protection can this machine provide for keys: `"dpapi"` / `"keychain"` / `"plain"`.

    It only reports "whether the system has an available keystore", which does not represent the actual key used in the current workspace;
    The panel will decide based on this whether to prompt "The key can only be saved in clear text".
    """
    if _crypt() is not None:
        return "dpapi"
    if sys.platform == "darwin" and shutil.which("security"):
        return "keychain"
    return "plain"


def _dpapi(raw: bytes, *, protect: bool) -> bytes | None:
    """DPAPI encryption/decryption, returns None on failure. The ciphertext is bound to "current Windows user" and cannot be decrypted when changing machines. """
    crypt = _crypt()
    if crypt is None or not raw:
        return None
    crypt32, kernel32 = crypt
    # The buffer must remain in this stack frame: DataBlob.pbData only stores addresses and does not leave Python object references.
    buf = ctypes.create_string_buffer(raw, len(raw))
    source = _DataBlob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    target = _DataBlob()
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # The second parameter (description string/description string output parameter) is passed None. Both sides are legal and there is no distinction here.
    if not call(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target)):
        return None
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def _keychain_seal(raw: bytes) -> str | None:
    """Write the key into the macOS keychain and return an account that can be written to disk; return None on failure.

    Use the `security` command that comes with the system to create a "universal password". The key is kept by the system and bound to the currently logged in user.
    Equivalent to DPAPI's "bind current Windows user" semantics: this after the workspace is copied to another user/machine
    The item does not exist and cannot be opened → the frontend prompts to refill. Any exception returns None and falls back to clear text by the caller.
    """
    if sys.platform != "darwin":
        return None
    account = uuid.uuid4().hex
    try:
        proc = subprocess.run(
            [
                "security",
                "add-generic-password",
                "-U",
                "-a",
                account,
                "-s",
                _KEYCHAIN_SERVICE,
                "-w",
                raw.decode("utf-8"),
            ],
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    return account if proc.returncode == 0 else None


def _keychain_unseal(account: str) -> bytes | None:
    """Press account to retrieve the key from the macOS keychain; item does not exist (changed user/machine) and returns None. """
    if sys.platform != "darwin":
        return None
    try:
        proc = subprocess.run(
            [
                "security",
                "find-generic-password",
                "-a",
                account,
                "-s",
                _KEYCHAIN_SERVICE,
                "-w",
            ],
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.rstrip(b"\n")


def _encode_secret(value: str) -> str:
    raw = value.encode("utf-8")
    sealed = _dpapi(raw, protect=True)
    if sealed is not None:
        return _DPAPI_TAG + base64.b64encode(sealed).decode("ascii")
    account = _keychain_seal(raw)
    if account is not None:
        return _KEYCHAIN_TAG + base64.b64encode(account.encode("ascii")).decode("ascii")
    # Neither DPAPI nor Keychain: Reduced to marked plaintext, at least making "this is plaintext" visible at a glance.
    return _PLAIN_TAG + base64.b64encode(raw).decode("ascii")


def _decode_secret(stored: str) -> str | None:
    """Restore the key to disk; `None` means that the ciphertext exists but cannot be decrypted (the directory has been copied to another machine or another user)."""
    try:
        if stored.startswith(_DPAPI_TAG):
            raw = _dpapi(base64.b64decode(stored[len(_DPAPI_TAG) :]), protect=False)
        elif stored.startswith(_KEYCHAIN_TAG):
            account = base64.b64decode(stored[len(_KEYCHAIN_TAG) :]).decode("ascii")
            raw = _keychain_unseal(account)
        elif stored.startswith(_PLAIN_TAG):
            raw = base64.b64decode(stored[len(_PLAIN_TAG) :])
        else:
            return None
        return raw.decode("utf-8") if raw is not None else None
    except ValueError:
        return None


@dataclass(frozen=True)
class WorkspaceSettings:
    """Interpretation results of `workspace/settings.json`.

    `api_key_unreadable` specifically distinguishes between "no key is configured" and "key is configured but cannot be decoded locally": both will cause
    `api_key` is empty, but the latter must prompt the user to fill it in again and cannot be quietly treated as unmatched.
    """

    values: dict[str, str]
    api_key_unreadable: bool = False


def _read_settings_file(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def load_workspace_settings(workspace_dir: Path) -> WorkspaceSettings:
    """Read workspace configuration. Missing or damaged files will always be configured as empty (environment variables will be added). """
    payload = _read_settings_file(Path(workspace_dir) / SETTINGS_FILENAME)
    values: dict[str, str] = {}
    raw_model = payload.get("chat_model")
    if isinstance(raw_model, str) and raw_model.strip():
        values["chat_model"] = raw_model.strip()
    raw_reasoner = payload.get("reasoner_model")
    if isinstance(raw_reasoner, str) and raw_reasoner.strip():
        values["reasoner_model"] = raw_reasoner.strip()
    for key in (
        "cjk_font_preset",
        "latin_font_preset",
        "cjk_font_path",
        "latin_font_path",
    ):
        raw = payload.get(key)
        if isinstance(raw, str) and raw.strip():
            values[key] = raw.strip()
    stored_key = payload.get("api_key")
    unreadable = False
    if isinstance(stored_key, str) and stored_key:
        decoded = _decode_secret(stored_key)
        if decoded is None:
            unreadable = True
        elif decoded:
            values["api_key"] = decoded
    return WorkspaceSettings(values=values, api_key_unreadable=unreadable)


def save_workspace_settings(
    workspace_dir: Path,
    *,
    api_key: str | None = None,
    chat_model: str | None = None,
    reasoner_model: str | None = None,
    cjk_font_preset: str | None = None,
    latin_font_preset: str | None = None,
    cjk_font_path: str | None = None,
    latin_font_path: str | None = None,
) -> None:
    """Merge and write the workspace configuration: `None` means no changes, and an empty string means clearing the override.

    Merging semantics is necessary: ​​changing a model name on the interface cannot erase the filled-in Key.
    """
    path = Path(workspace_dir) / SETTINGS_FILENAME
    payload = _read_settings_file(path)
    payload["version"] = SETTINGS_VERSION
    if chat_model is not None:
        if chat_model.strip():
            payload["chat_model"] = chat_model.strip()
        else:
            payload.pop("chat_model", None)
    if reasoner_model is not None:
        if reasoner_model.strip():
            payload["reasoner_model"] = reasoner_model.strip()
        else:
            payload.pop("reasoner_model", None)
    for key, value in (
        ("cjk_font_preset", cjk_font_preset),
        ("latin_font_preset", latin_font_preset),
        ("cjk_font_path", cjk_font_path),
        ("latin_font_path", latin_font_path),
    ):
        if value is None:
            continue
        if value.strip():
            payload[key] = value.strip()
        else:
            payload.pop(key, None)
    if api_key is not None:
        if api_key.strip():
            payload["api_key"] = _encode_secret(api_key.strip())
        else:
            payload.pop("api_key", None)

    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp")
    # Write the temporary file first and then os.replace (same as glossary.py): half JSON will make the key unreadable.
    with _WRITE_LOCK:
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)


def apply_workspace_settings(settings: "Settings") -> "Settings":
    """Overlay workspace configuration onto `settings`.

    The priority is **Workspace File>Environment Variables**: the Key filled in by the user on the interface must prevail over the keys that may remain on the machine.
    Old environment variables, otherwise the problem of "clicking save but still having the old key" is almost impossible to troubleshoot.
    """
    stored = dict(load_workspace_settings(settings.workspace_dir).values)
    if settings.dsh_account:
        # The login hand-off is process-local and must win over any old manually saved Key.
        stored.pop("api_key", None)
    return replace(settings, **stored) if stored else settings


@dataclass(frozen=True)
class Settings:
    """System operating parameters. The default value of the field is the recommended configuration and can be overridden by environment variables. """

    workspace_dir: Path
    api_key: str = ""
    base_url: str = "https://api.deepseek.com"
    dsh_account: bool = False
    # The old name deepseek-chat / deepseek-reasoner has stopped serving on 2026-07-24 (V3.2 series).
    chat_model: str = "deepseek-flash"
    reasoner_model: str = "deepseek-flash"
    source_lang: str = "en"
    target_lang: str = "zh"
    prompt_version: str = "1.2"
    temperature: float = 0.1

    # Concurrency: AIMD floats within this range
    max_concurrency: int = 5
    min_concurrency: int = 1
    # The upper limit of the number of tasks that can be run simultaneously at the application level; tasks that exceed the limit are stopped in queued queue to avoid the concurrency of each of N documents.
    max_active_jobs: int = 2
    max_retries: int = 5
    request_timeout: float = 60.0
    max_placeholder_retries: int = 1

    # Layout and backfill
    cjk_font_path: Path | None = None
    latin_font_path: Path | None = None
    # `auto` will select by writability; `custom` uses the path above. The remaining values come from platform font presets.
    cjk_font_preset: str = "auto"
    latin_font_preset: str = "auto"
    min_font_size: float = 6.0
    # Chinese line high multiple. 1.5 is the common line spacing of CJK text: Latin can be read according to 1.2, but the same line spacing will be read in Chinese.
    # Seems crowded. Increasing the size will make the two-part font size smaller (less space can be placed at the same height), and the font spacing itself is not controlled here.
    line_height_ratio: float = 1.5
    space_gap_ratio: float = 0.22
    math_dominant_ratio: float = 0.35
    min_block_chars: int = 3
    translate_tables: bool = False
    skip_references: bool = True
    # Headers and footers (conference name/journal name/page number) are not translated: they are not the content of the paper, and translating them into Chinese only breaks the format convention
    skip_header_footer: bool = True
    # Keep the original text of inline formula blocks with subscripts/fractions and other structures to avoid backfilling and compressing the formulas into ordinary characters.
    protect_inline_math: bool = True
    # Whether the translation should follow the centered arrangement of the original page. On by default: the title, author and centered caption maintain the horizontal position of the original page;
    #Always align left when turned off.
    center_align: bool = True
    # Cross-paragraph/cross-page context: Send the first few blocks of original text on the same page and the beginning of the document (approximate title/abstract) to the prompt along with the text.
    # Only references such as This / These / the model at the beginning of the paragraph have antecedents to rely on. The default off is intentional: it changes prompt
    # All cache keys will be replaced, and projects that are not actively opened should not be quietly retranslated.
    passage_context: bool = False
    # Recognition of scanned documents/text-converted documents: When non-text content covers the page and the number of characters in the text layer is lower than the threshold, it is determined as ocr_required
    ocr_graphics_area_ratio: float = 0.25
    ocr_max_chars_per_page: int = 64
    # OCR engine: `off` only marks pages that require OCR, and `rapidocr` does identify the hit pages.
    # The source code is turned off by default (to avoid being stuck when dependencies are not installed); the packaged version has a built-in engine, and the default is rapidocr.
    ocr_engine: str = "off"
    # Fixed page margin mask can reduce vertical stamp interference, but may cut off the border text; it can be turned off by setting OCR_MARGIN_MASK=0.
    ocr_margin_mask: bool = True

    # Glossary (glossary.py): The maximum number of hit terms injected into a single paragraph to prevent the prompt from getting out of control when the glossary becomes larger.
    glossary_max_terms: int = 40

    cors_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")

    # Independent quality inspection (qa.py) threshold: if any item exceeds the limit, the task will be marked as done_with_warnings
    qa_max_untranslated_ratio: float = 0.1
    qa_max_overflow_ratio: float = 0.05
    qa_max_min_size_ratio: float = 0.15
    # Blocks with "output font size/original block font size" lower than `qa_font_shrink_ratio` are recorded for further investigation. `min_font_size` only catches
    # "Shrunk to 6pt and bottomed out" is the extreme: a piece of text is reduced from 10pt to 7.5pt. Readers also feel that the font is smaller, but they can't get into that part.
    # `qa_max_font_shrink_ratio` bounds the share of written blocks allowed to trigger this warning.
    qa_font_shrink_ratio: float = 0.75
    qa_max_font_shrink_ratio: float = 0.05
    qa_max_residual_english_ratio: float = 0.1
    qa_max_non_target_drift: float = 0.02
    # The upper limit of **position** drift in non-target areas. `qa_max_non_target_drift` only compares word frequency: the entire line is squeezed out and misaligned up and down
    # The quantity can be exactly the same. This item is compared according to the word center with the same coordinate. Normally it should be 0 (the coordinates of the unmodified text remain unchanged), leave a little
    # Margin brings sub-point jitter to the rewritten content stream.
    qa_max_position_drift: float = 0.01
    qa_max_file_growth: float = 3.0
    # Term compliance rate lower bound. The term compliance rate previously only had "how many items injected" in the extraction statistics, and the number of injections is not equal to the number of compliance:
    # A model can receive a glossary and still ignore it. This check compares source-term hits with
    # the agreed translations found in the generated PDF, with a small margin for line wrapping.
    qa_min_glossary_compliance: float = 0.9

    # Cost estimate unit price (yuan/million tokens), only used for log prompts, not as a basis for billing
    price_input_miss: float = 2.0
    price_input_hit: float = 0.5
    price_output: float = 8.0

    @property
    def upload_dir(self) -> Path:
        return self.workspace_dir / "uploads"

    @property
    def output_dir(self) -> Path:
        return self.workspace_dir / "outputs"

    @property
    def extract_dir(self) -> Path:
        return self.workspace_dir / "extracted"

    @property
    def cache_db(self) -> Path:
        return self.workspace_dir / "cache.db"

    @property
    def glossary_path(self) -> Path:
        return self.workspace_dir / "glossary.json"

    def ensure_dirs(self) -> None:
        for path in (self.workspace_dir, self.upload_dir, self.output_dir, self.extract_dir):
            path.mkdir(parents=True, exist_ok=True)

    def font_candidates(self, kind: str) -> tuple[Path, ...]:
        """Return candidate files by font default; whether they can actually be written is detected by `pdf/fonts.py`.

        `auto` retains compatibility with old configurations: explicit paths, packaged font directories and system fonts are all tried in order. Explicitly select a
        Only this default is recognized during the default to prevent the user from selecting Song font but being quietly replaced by another "writable" font.
        """
        preset_value = (
            self.cjk_font_preset if kind == "cjk" else self.latin_font_preset
        ).strip() or "auto"
        explicit = self.cjk_font_path if kind == "cjk" else self.latin_font_path
        explicit_path = Path(explicit) if explicit else None
        selected = font_preset(kind, preset_value)

        if preset_value == "custom":
            return (explicit_path,) if explicit_path is not None else ()
        if selected is None:
            return ()
        if preset_value != "auto":
            return selected.paths

        candidates: list[Path] = []
        if explicit_path is not None:
            candidates.append(explicit_path)
        if kind == "cjk" and DEFAULT_FONT_DIR.is_dir():
            for pattern in ("*.otf", "*.ttf", "*.ttc"):
                candidates.extend(
                    candidate
                    for candidate in sorted(DEFAULT_FONT_DIR.glob(pattern))
                    if "bold" not in candidate.name.lower()
                )
        candidates.extend(selected.paths)
        # Remove duplication but maintain priority; the same system font may have one candidate in two directories.
        return tuple(dict.fromkeys(candidates))

    def resolve_cjk_font(self) -> Path | None:
        """Returns the first existing CJK candidate; actual writability continues to be verified by the font loader."""
        return next((path for path in self.font_candidates("cjk") if path.is_file()), None)

    def resolve_latin_font(self) -> Path | None:
        """Returns the first existing Spanish candidate; actual writability is continued to be verified by the font loader."""
        return next((path for path in self.font_candidates("latin") if path.is_file()), None)

    @classmethod
    def from_env(cls, workspace_dir: Path | None = None) -> "Settings":
        # Allow configuration to be written in .env of the project root (see .env.example for template). Real environment variables that have been set take precedence.
        load_dotenv(PROJECT_DIR / ".env")
        ws = workspace_dir or Path(
            _env_str("SCITRANS_WORKSPACE", str(PROJECT_DIR / "workspace"))
        )
        font_env = _env_str("CJK_FONT_PATH", "")
        latin_font_env = _env_str("LATIN_FONT_PATH", "")
        cjk_preset_env = _env_str(
            "CJK_FONT_PRESET", "custom" if font_env else "auto"
        )
        latin_preset_env = _env_str(
            "LATIN_FONT_PRESET", "custom" if latin_font_env else "auto"
        )
        relay = _dsh_relay_credentials()
        api_key = relay[1] if relay else _env_str("DEEPSEEK_API_KEY", "")
        base_url = relay[0] if relay else _env_str(
            "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
        ).rstrip("/")
        return cls(
            workspace_dir=ws,
            api_key=api_key,
            base_url=base_url,
            dsh_account=relay is not None,
            chat_model=_env_str("TRANSLATE_MODEL", "deepseek-flash"),
            reasoner_model=_env_str("REASONER_MODEL", "deepseek-flash"),
            source_lang=_env_str("SOURCE_LANG", "en"),
            target_lang=_env_str("TARGET_LANG", "zh"),
            prompt_version=_env_str("PROMPT_VERSION", "1.2"),
            temperature=_env_float("TRANSLATE_TEMPERATURE", 0.1),
            max_concurrency=_env_int("MAX_CONCURRENCY", 5),
            min_concurrency=_env_int("MIN_CONCURRENCY", 1),
            max_active_jobs=_env_int("MAX_ACTIVE_JOBS", 2),
            max_retries=_env_int("MAX_RETRIES", 5),
            request_timeout=_env_float("REQUEST_TIMEOUT", 60.0),
            max_placeholder_retries=_env_int("MAX_PLACEHOLDER_RETRIES", 1),
            cjk_font_path=Path(font_env) if font_env else None,
            latin_font_path=Path(latin_font_env) if latin_font_env else None,
            cjk_font_preset=cjk_preset_env,
            latin_font_preset=latin_preset_env,
            min_font_size=_env_float("MIN_FONT_SIZE", 6.0),
            line_height_ratio=_env_float("LINE_HEIGHT_RATIO", 1.5),
            space_gap_ratio=_env_float("SPACE_GAP_RATIO", 0.22),
            math_dominant_ratio=_env_float("MATH_DOMINANT_RATIO", 0.35),
            min_block_chars=_env_int("MIN_BLOCK_CHARS", 3),
            translate_tables=_env_bool("TRANSLATE_TABLES", False),
            skip_references=_env_bool("SKIP_REFERENCES", True),
            skip_header_footer=_env_bool("SKIP_HEADER_FOOTER", True),
            protect_inline_math=_env_bool("PROTECT_INLINE_MATH", True),
            center_align=_env_bool("CENTER_ALIGN", True),
            passage_context=_env_bool("PASSAGE_CONTEXT", False),
            ocr_graphics_area_ratio=_env_float("OCR_GRAPHICS_AREA_RATIO", 0.25),
            ocr_max_chars_per_page=_env_int("OCR_MAX_CHARS_PER_PAGE", 64),
            # The packaged application has built-in RapidOCR: scanned documents are directly available by default; running the source code is still turned off by default.
            # Prevent developers who have not installed optional dependencies from being stuck by "missing engine" (set OCR_ENGINE=rapidocr when necessary).
            ocr_engine=_env_str("OCR_ENGINE", "rapidocr" if FROZEN else "off").strip().lower(),
            ocr_margin_mask=_env_bool("OCR_MARGIN_MASK", True),
            glossary_max_terms=_env_int("GLOSSARY_MAX_TERMS", 40),
            cors_origins=_env_list(
                "CORS_ORIGINS", ("http://localhost:5173", "http://127.0.0.1:5173")
            ),
            qa_max_untranslated_ratio=_env_float("QA_MAX_UNTRANSLATED_RATIO", 0.1),
            qa_max_overflow_ratio=_env_float("QA_MAX_OVERFLOW_RATIO", 0.05),
            qa_max_min_size_ratio=_env_float("QA_MAX_MIN_SIZE_RATIO", 0.15),
            qa_font_shrink_ratio=_env_float("QA_FONT_SHRINK_RATIO", 0.75),
            qa_max_font_shrink_ratio=_env_float("QA_MAX_FONT_SHRINK_RATIO", 0.05),
            qa_max_residual_english_ratio=_env_float("QA_MAX_RESIDUAL_ENGLISH_RATIO", 0.1),
            qa_max_non_target_drift=_env_float("QA_MAX_NON_TARGET_DRIFT", 0.02),
            qa_max_position_drift=_env_float("QA_MAX_POSITION_DRIFT", 0.01),
            qa_min_glossary_compliance=_env_float("QA_MIN_GLOSSARY_COMPLIANCE", 0.9),
            qa_max_file_growth=_env_float("QA_MAX_FILE_GROWTH", 3.0),
        )
