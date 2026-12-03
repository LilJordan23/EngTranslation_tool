"""Packaged version (PyInstaller) entrance: start the local service and open the browser on demand.

Division of labor with `start.bat` / `start_mac.command`: the startup script is responsible for "installing dependencies first if they are not installed, and first if they are not building the frontend"
Build" is the bootloader for source code distribution; this entry is the main of the packaged product, and the runtime dependencies and `frontend/dist` are already in
package, so it only does four things - create a workspace, select a port, start uvicorn, and then decide whether to open the browser according to the platform shell requirements.

Windows single file continues to open the system browser; macOS native SciTrans.app will set `SCITRANS_NO_BROWSER=1`,
The same local service is reused by the AppKit/WKWebView shell, and the user no longer relies on the browser window.

The workspace is fixed in the same directory as the executable file (see config.PROJECT_DIR), and the product is at the user's fingertips.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
# If the default port is occupied by another program, try a few more; if it cannot be tried, it will report an error and exit, and there will be no hard grabbing of the port.
PORT_SPAN = 10
HEALTH_PATH = "/api/health"
# Wait until the server is ready before opening the browser: uvicorn usually takes less than 1 second to start monitoring, and PyMuPDF will be slower to load for the first time.
READY_TIMEOUT_SECONDS = 30.0
_TRUE_VALUES = {"1", "true", "yes", "on"}


def _env_enabled(name: str, default: bool) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw in _TRUE_VALUES


def _env_port(name: str, default: int) -> int:
    try:
        return int((os.environ.get(name) or "").strip() or default)
    except ValueError:
        return default


def _browser_disabled() -> bool:
    """The native macOS shell will set this variable to prevent the background service from opening another system browser window."""
    return _env_enabled("SCITRANS_NO_BROWSER", False)


def _reuse_existing_instance() -> bool:
    """The command line entry is reused by default; native apps must be turned off to avoid connecting to outdated or different versions of services."""
    return _env_enabled("SCITRANS_REUSE_EXISTING", True)


def _port_free(host: str, port: int) -> bool:
    """Use "can bind" to determine whether the port is free.

    Deliberately not setting SO_REUSEADDR: on Windows it will still allow bind to succeed on an already occupied port.
    The detection always returns "idle", and then uvicorn reports an error.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _health_ok(host: str, port: int, timeout: float = 1.0) -> bool:
    url = f"http://{host}:{port}{HEALTH_PATH}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read(4096).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return '"status": "ok"' in body or '"status":"ok"' in body


def _open_browser_when_ready(host: str, port: int) -> None:
    url = f"http://{host}:{port}/"
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _health_ok(host, port):
            webbrowser.open(url)
            return
        time.sleep(0.5)
    # Don’t wait any longer if you can’t get up: type out the address and refresh it yourself to see uvicorn’s error message.
    print(f"[SciTrans] 等了 {READY_TIMEOUT_SECONDS:.0f}s 服务仍未就绪，请手动打开 {url}")


def _select_port(host: str, preferred: int) -> int | None:
    for port in range(preferred, preferred + PORT_SPAN):
        if _port_free(host, port):
            return port
    return None


def _run() -> int:
    # Run from_env first: it will read the .env of the same level as exe (host/port is also allowed to be written in it),
    # By the way, create the workspace directory to avoid the first upload failing because the directory does not exist.
    from app.config import PROJECT_DIR, Settings

    settings = Settings.from_env()
    settings.ensure_dirs()

    host = (os.environ.get("SCITRANS_HOST") or "").strip() or DEFAULT_HOST
    preferred = _env_port("SCITRANS_PORT", DEFAULT_PORT)

    # Already running instances are directly reused: two processes sharing a jobs.db will step on each other's task status (README known limitation).
    if _reuse_existing_instance() and _health_ok(host, preferred):
        print(f"[SciTrans] 已有实例在 http://{host}:{preferred}/ ，直接打开浏览器。")
        if not _browser_disabled():
            webbrowser.open(f"http://{host}:{preferred}/")
        return 0

    port = _select_port(host, preferred)
    if port is None:
        owner_hint = (
            f"netstat -ano | findstr :{preferred}"
            if os.name == "nt"
            else f"lsof -nP -iTCP:{preferred} -sTCP:LISTEN"
        )
        print(
            f"[ERROR] {host}:{preferred}-{preferred + PORT_SPAN - 1} 全被占用。\n"
            f"        查占用：{owner_hint}\n"
            f"        或改端口：在程序同级 .env 里写 SCITRANS_PORT=8010 后重开。"
        )
        return 1
    if port != preferred:
        print(f"[SciTrans] {preferred} 已被占用，改用 {port}。")

    import uvicorn

    from app.main import app

    print("=" * 60)
    print(" SciTrans - 科研 PDF 翻译工作台")
    print(f" 地址     : http://{host}:{port}/")
    print(f" 工作区   : {PROJECT_DIR / 'workspace'}")
    print(" 停止服务 : 在本窗口按 Ctrl+C")
    print("=" * 60)

    if not _browser_disabled():
        threading.Thread(target=_open_browser_when_ready, args=(host, port), daemon=True).start()
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def main() -> None:
    try:
        code = _run()
    except KeyboardInterrupt:
        code = 0
    except Exception:
        traceback.print_exc()
        code = 1
    if code:
        # When you double-click the exe, the window will disappear along with the process. If something goes wrong, you must stop it and let others see it.
        try:
            input("启动失败，按回车关闭窗口 ...")
        except EOFError:
            pass
    sys.exit(code)


if __name__ == "__main__":
    main()
