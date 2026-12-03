# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：SciTrans Windows 单文件 / macOS App 发行版。

用法（从项目根运行，见 build_exe.bat / build_mac.command）：
    python -m PyInstaller --noconfirm --clean --distpath build\\dist --workpath build\\work packaging\\scitrans.spec

产物：
    Windows: build\\dist\\SciTrans.exe（单文件，旁边自动生成 workspace\\）
    macOS:   build/mac-server/SciTransServer.app（由 build_mac.command 包进原生 SciTrans.app）

源码保护：应用代码只以**字节码**形式封进 exe 内的 PYZ 归档，发布目录里不存在任何 .py；
`optimize=1` 保留 docstring（`-OO` 会让 cv2 的 `add_docstring` 收到 None 而崩溃）。
这挡得住直接读源码和随手改代码，但挡不住 pyinstxtractor + 反编译器——需要真正的
「拿不到逻辑」得上 Nuitka（编译成 C 再编机器码），那套见 README 的说明。

路径约定：spec 里所有相对路径都以 SPECPATH（本文件所在目录）为基准解析，所以从哪个
目录调用 PyInstaller 都不影响结果。

单文件的运行时约定：onefile 启动时把打包内容解到临时目录，`sys._MEIPASS` 指向那里。
config.py 的 FROZEN 分支正是这么分工的——只读资源（frontend/dist、assets/fonts）走
`_MEIPASS`，可变数据（workspace/、.env）走 exe 所在真实目录，所以拷走单个 exe 就能跑，
上传件、产物、jobs.db 都落在用户手边而不是临时目录里。
"""

import os
import sys

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
BACKEND = os.path.join(ROOT, "backend")
WEB_DIST = os.path.join(ROOT, "frontend", "dist")
FONT_DIR = os.path.join(BACKEND, "assets", "fonts")

datas = [(WEB_DIST, os.path.join("frontend", "dist"))]
# 回填用的字体是可选的（缺省走系统字体 / PyMuPDF 内建字体），放了就打进去。
if os.path.isdir(FONT_DIR):
    datas.append((FONT_DIR, os.path.join("assets", "fonts")))

# OCR 已内置：RapidOCR 3.x + onnxruntime + PP-OCRv6 模型。模型是 rapidocr 包内 data，
# 只装包不收集 data 的话，exe 运行时会在临时目录里找不到 .onnx 而退回“无法识别”。
rapid_datas, rapid_binaries, rapid_hidden = collect_all("rapidocr")
onnx_datas, onnx_binaries, onnx_hidden = collect_all("onnxruntime")
datas += rapid_datas + onnx_datas
binaries = rapid_binaries + onnx_binaries

hiddenimports = [
        # uvicorn 的子模块是按字符串动态导入的，静态分析看不见，漏一个就起不来。
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.loops.asyncio",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "uvicorn.lifespan.off",
        "anyio._backends._asyncio",
        # 上传 PDF 走 multipart 表单解析（starlette 按可用名二选一）。
        "multipart",
        "python_multipart",
        "cv2",
]
hiddenimports += rapid_hidden + onnx_hidden

a = Analysis(
    [os.path.join(BACKEND, "exe_entry.py")],
    pathex=[BACKEND],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 只排除运行时不碰的测试/开发件；numpy/PIL/cv2/onnxruntime 是 OCR 的运行时依赖，
    # 不能再排除，否则 exe 里引擎会缺 DLL。
    excludes=[
        "pytest",
        "_pytest",
        "matplotlib",
        "pandas",
        "tkinter",
        "IPython",
        "rapidocr_onnxruntime",
    ],
    noarchive=False,
    # 保留 docstring（-O，而不是 -OO）：RapidOCR 依赖的 cv2 在 -OO 下会触发
    # `add_docstring` 收到 None 的 TypeError。源码仍以字节码封进 PYZ。
    optimize=1,
)
pyz = PYZ(a.pure)

exe_options = {
    "name": "SciTrans",
    "debug": False,
    "bootloader_ignore_signals": False,
    "strip": False,
    "upx": False,
    "console": True,
    "disable_windowed_traceback": False,
    "argv_emulation": False,
    "target_arch": None,
    "codesign_identity": None,
    "entitlements_file": None,
    # 有 .ico 时填 here：icon=os.path.join(SPECPATH, "scitrans.ico"),
}

# Windows 继续使用单文件 exe。macOS 使用标准 onedir：把依赖放在 .app 内的目录中。
# 单文件 .app 每次启动都要解压近 200 MB，且 PyInstaller 明确警告它会和 macOS 安全机制
# 冲突；onedir 冷启动更快，签名与 Gatekeeper 行为也更稳定。
if sys.platform == "darwin":
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        **exe_options,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name="SciTrans",
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        # 单文件：依赖与数据都收进同一个 exe，不再生成 _internal\\。
        a.binaries,
        a.datas,
        exclude_binaries=False,
        **exe_options,
    )

# macOS 需要的是 Finder 可双击的 .app；Windows 输出上面的单文件 exe。
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="SciTransServer.app",
        bundle_identifier="com.scitrans.server",
        info_plist={
            "CFBundleDisplayName": "SciTrans Server",
            "CFBundleShortVersionString": "0.3.8",
            "CFBundleVersion": "0.3.8",
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
        },
    )
