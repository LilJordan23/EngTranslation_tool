#!/bin/bash
# Build build/mac-dist/SciTrans.app from the local project.

set -u
cd "$(dirname "$0")" || exit 1

export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1
export PIP_DISABLE_PIP_VERSION_CHECK=1
export PYINSTALLER_CONFIG_DIR="$PWD/build/pyinstaller-cache"

fail() {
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

echo "============================================================"
echo " SciTrans - build macOS app"
echo " folder : $PWD"
echo "============================================================"

if [ -x ".venv-build/bin/python" ] && python_supported ".venv-build/bin/python"; then
  PYTHON="$PWD/.venv-build/bin/python"
else
  SYSTEM_PYTHON="$(choose_python || true)"
  [ -n "$SYSTEM_PYTHON" ] || fail "未找到 Python 3.10+。请先执行：brew install python@3.12"
  echo "[1/6] venv    : creating .venv-build ..."
  "$SYSTEM_PYTHON" -m venv .venv-build || fail "创建打包环境失败。"
  PYTHON="$PWD/.venv-build/bin/python"
fi

echo "[2/6] deps    : installing runtime dependencies ..."
"$PYTHON" -m pip install --upgrade pip || fail "升级 pip 失败。"
"$PYTHON" -m pip install -r backend/requirements.txt || fail "安装运行依赖失败。"
"$PYTHON" -c "import PyInstaller" >/dev/null 2>&1 || {
  echo "      installing pyinstaller ..."
  "$PYTHON" -m pip install "pyinstaller>=6.6" || fail "安装 PyInstaller 失败。"
}

command -v npm >/dev/null 2>&1 || fail "未找到 npm。请先安装 Node.js 22.13+，例如：brew install node"
echo "[3/6] frontend: building production bundle ..."
(
  cd frontend || exit 1
  if [ ! -d node_modules ]; then
    npm ci
  fi
  npm run build
) || fail "前端构建失败。"

echo "[4/6] packer  : running PyInstaller (首次可能需要几分钟) ..."
"$PYTHON" -m PyInstaller \
  --noconfirm \
  --clean \
  --distpath build/mac-server \
  --workpath build/mac-work \
  packaging/scitrans.spec || fail "PyInstaller 打包失败，请查看 build/mac-work 下的日志。"

SERVER_APP="build/mac-server/SciTransServer.app"
[ -d "$SERVER_APP" ] || fail "没有生成 $SERVER_APP。"

APP="build/mac-dist/SciTrans.app"
STAGING="build/mac-dist/.SciTrans.app.staging"
SWIFT_CACHE="build/mac-work/swift-module-cache"
ARCH="$(uname -m)"
ICON="build/mac-server/SciTransServer.app/Contents/Resources/icon-windowed.icns"

command -v swiftc >/dev/null 2>&1 || fail "未找到 Swift 编译器。请先安装 Xcode Command Line Tools：xcode-select --install"

echo "[5/6] launcher: compiling native AppKit shell ..."
rm -rf "$STAGING"
mkdir -p "$STAGING/Contents/MacOS" "$STAGING/Contents/Resources" "$SWIFT_CACHE"
swiftc -O \
  -target "${ARCH}-apple-macos11.0" \
  -module-cache-path "$SWIFT_CACHE" \
  -framework AppKit \
  -framework WebKit \
  packaging/macos/SciTransLauncher.swift \
  -o "$STAGING/Contents/MacOS/SciTrans" || fail "Swift 启动器编译失败。"

cp packaging/macos/Info.plist "$STAGING/Contents/Info.plist"
printf 'APPL????' > "$STAGING/Contents/PkgInfo"
cp -R "$SERVER_APP" "$STAGING/Contents/Resources/SciTransServer.app"
if [ -f "$ICON" ]; then
  cp "$ICON" "$STAGING/Contents/Resources/icon-windowed.icns"
fi

if [ -d "$APP" ]; then
  BACKUP="$APP.backup-$(date +%Y%m%d-%H%M%S)"
  mv "$APP" "$BACKUP"
  echo "      previous app moved to $BACKUP"
fi
mv "$STAGING" "$APP"

if command -v codesign >/dev/null 2>&1; then
  echo "[6/6] signing : ad-hoc code signature ..."
  codesign --force --deep --sign - "$APP/Contents/Resources/SciTransServer.app" \
    || fail "内嵌服务 ad-hoc 签名失败。"
  codesign --force --deep --sign - "$APP" || fail "ad-hoc 签名失败。"
  codesign --verify --deep --strict "$APP" || fail "应用签名校验失败。"
else
  echo "[6/6] signing : codesign unavailable, skipped"
fi

cp .env.example build/mac-dist/.env.example
echo
echo "[done] $PWD/$APP"
echo "       双击 SciTrans.app 会打开原生窗口，并自动启动内嵌的本地服务。"
echo "       未公证的本地构建首次打开时，如被 Gatekeeper 拦截，请右键应用并选择“打开”。"
open build/mac-dist 2>/dev/null || true
