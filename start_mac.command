#!/bin/bash
# SciTrans macOS launcher. It prepares Python, builds the frontend and opens the browser.

set -u
cd "$(dirname "$0")" || exit 1

HOST="${SCITRANS_HOST:-127.0.0.1}"
PORT="${SCITRANS_PORT:-8000}"
if [ "$HOST" = "0.0.0.0" ] || [ "$HOST" = "::" ]; then
  BROWSER_HOST="127.0.0.1"
else
  BROWSER_HOST="$HOST"
fi
URL="http://${BROWSER_HOST}:${PORT}/"

export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1
export PIP_DISABLE_PIP_VERSION_CHECK=1

pause_on_error() {
  echo
  echo "[ERROR] $1"
  echo
  printf "按回车关闭窗口 ..."
  read -r _
  exit 1
}

python_supported() {
  candidate="${1:-}"
  [ -n "$candidate" ] && [ -x "$candidate" ] || return 1
  "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))' >/dev/null 2>&1
}

choose_python() {
  if python_supported "${SCITRANS_PYTHON:-}"; then
    printf '%s\n' "$SCITRANS_PYTHON"
    return 0
  fi
  for candidate in \
    /opt/homebrew/bin/python3.12 \
    /opt/homebrew/bin/python3.11 \
    /opt/homebrew/bin/python3.10 \
    /opt/homebrew/bin/python3.13 \
    /opt/homebrew/bin/python3.14 \
    /opt/homebrew/bin/python3 \
    /usr/local/bin/python3.12 \
    /usr/local/bin/python3.11 \
    /usr/local/bin/python3.10 \
    /usr/local/bin/python3 \
    "/Library/Frameworks/Python.framework/Versions/Current/bin/python3" \
    "$(command -v python3 2>/dev/null || true)"
  do
    if python_supported "$candidate"; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

open_url() {
  /usr/bin/open "$URL" >/dev/null 2>&1 || true
}

health_is_ok() {
  body="$(/usr/bin/curl -fsS --max-time 2 "${URL}api/health" 2>/dev/null || true)"
  case "$body" in
    *'"status":"ok"'*|*'"status": "ok"'*) return 0 ;;
    *) return 1 ;;
  esac
}

echo "============================================================"
echo " SciTrans - macOS portable launcher"
echo " folder : $PWD"
echo " url    : $URL"
echo "============================================================"

# Reuse the existing environment, then fall back to a supported system interpreter.
SYSTEM_PYTHON=""
if [ -x ".venv/bin/python" ] && python_supported ".venv/bin/python"; then
  PYTHON="$PWD/.venv/bin/python"
  echo "[1/4] python  : .venv"
else
  SYSTEM_PYTHON="$(choose_python || true)"
  if [ -z "$SYSTEM_PYTHON" ]; then
    pause_on_error "未找到 Python 3.10+。请先安装 Python，例如执行：brew install python@3.12"
  fi
  echo "[1/4] python  : $(basename "$SYSTEM_PYTHON") ($("$SYSTEM_PYTHON" -c 'import platform; print(platform.python_version())'))"
  echo "      creating .venv ..."
  "$SYSTEM_PYTHON" -m venv .venv || pause_on_error "创建 .venv 失败。请确认 Python 安装完整。"
  PYTHON="$PWD/.venv/bin/python"
fi

if ! "$PYTHON" -c "import fastapi, fitz, uvicorn, httpx, pydantic, multipart" >/dev/null 2>&1; then
  echo "[2/4] deps    : installing backend/requirements.txt (首次可能需要几分钟) ..."
  "$PYTHON" -m pip install --upgrade pip || pause_on_error "升级 pip 失败，请检查网络或代理。"
  "$PYTHON" -m pip install -r backend/requirements.txt || pause_on_error "安装后端依赖失败，请检查网络或代理。"
else
  echo "[2/4] deps    : ready"
fi

if [ -f "frontend/dist/index.html" ]; then
  echo "[3/4] frontend: frontend/dist ready"
else
  command -v npm >/dev/null 2>&1 || pause_on_error "未找到 npm。请先安装 Node.js 22.13+，例如：brew install node"
  echo "[3/4] frontend: building ..."
  (
    cd frontend || exit 1
    npm ci
    npm run build
  ) || pause_on_error "前端构建失败。可进入 frontend 目录手动执行 npm ci && npm run build。"
fi

if health_is_ok; then
  echo "[4/4] server  : SciTrans 已在运行，直接打开浏览器"
  open_url
  exit 0
fi

if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  pause_on_error "端口 $PORT 已被其他程序占用。可执行 SCITRANS_PORT=8010 ./start_mac.command 换端口。"
fi

echo "[4/4] server  : uvicorn app.main:app on ${HOST}:${PORT}"
echo "      browser : opening shortly; press Ctrl+C in this window to stop"
echo "------------------------------------------------------------"

(
  for _ in $(seq 1 60); do
    if health_is_ok; then
      open_url
      exit 0
    fi
    sleep 0.5
  done
) &

cd backend || pause_on_error "backend 目录不存在。"
"$PYTHON" -m uvicorn app.main:app --host "$HOST" --port "$PORT"
STATUS=$?

if [ "$STATUS" -eq 0 ] || [ "$STATUS" -eq 130 ]; then
  echo
  echo "[SciTrans] server stopped."
  exit 0
fi
pause_on_error "服务异常退出（exit code $STATUS）。"
