# SciTrans

SciTrans 是一个面向英文科研论文的本地阅读工具，提供 PDF 原位翻译和 AI 阅读。
翻译后的文字会尽量写回原版面，图片、表格、公式和参考文献位置保持不变。也可以直接基于原始 PDF
页面进行总结、精读、脑图和追问。

项目支持两种运行方式：

- DeepSeek Harness 插件：在论文页面右侧完成翻译、总结、精读、脑图和 AI 解读。
- 桌面版：在 macOS 或 Windows 上通过启动脚本运行，也可以打包为系统应用。

## 功能

- PDF 原位翻译与双语对照
- 扫描页 OCR
- 行内公式和独立公式保护
- 总结、精读、脑图和 AI 解读
- 基于原始 PDF 页面的图文阅读
- KaTeX 公式渲染
- 术语表、批注和全文检索
- DSH 登录账户模型代理
- macOS 与 Windows 启动和打包
- CPU 运行，无需 GPU 或 PyTorch

复杂表格、扫描公式和低清图片仍可能存在识别或排版误差，使用时应对照原文检查。

## 环境要求

- Node.js 22.13+ 与 npm
- 首次安装依赖时需要网络
- DSH 插件需要 DeepSeek Harness `0.2.2-rc.5` 以上、`0.3.0` 以下
- 独立版翻译和论文解读需要配置模型 API Key

DSH 插件会优先使用本机 Python 3.10+。没有可用解释器时，插件会把隔离的 Python 3.12
下载到数据目录，不需要管理员权限。可以通过 `SCITRANS_PYTHON` 指定解释器，或设置
`SCITRANS_PYTHON_DOWNLOAD=0` 禁止自动下载。

## DSH 插件

### 从市场索引安装

1. 打开 DeepSeek Harness 的“插件”。
2. 在“实验性插件”中启用“自定义插件索引”。
3. 打开“发现”并添加索引源：

   ```text
   https://raw.githubusercontent.com/LilJordan23/EngTranslation_tool/main/market/index.json
   ```

4. 搜索“SciTrans 论文翻译”，安装后重启 DeepSeek Harness。
5. 在左栏打开 SciTrans。

### 从源码安装

```bash
git clone https://github.com/LilJordan23/EngTranslation_tool.git
cd EngTranslation_tool
npm run build:plugin
dsh plugin --profile default add .
dsh --profile default
```

插件首次启动时会在数据目录创建 Python 虚拟环境并安装依赖。由于包含 OCR 运行库，第一次
准备可能需要几分钟并需要网络连接。

插件数据默认保存在 `$DSH_HOME/workspace/scitrans/`。未设置 `DSH_HOME` 时使用
`~/.dsh/workspace/scitrans/`。DSH 插件通过本机临时代理调用当前登录账户，不读取或保存
DSH 凭据。

## 桌面版

### macOS

双击 `start_mac.command`。脚本会准备 Python 环境、安装依赖、构建前端并打开浏览器：

<http://localhost:8000>

如果脚本没有执行权限，可以在终端运行：

```bash
chmod +x start_mac.command
./start_mac.command
```

### Windows

双击 `start.bat`。脚本会准备 Python 环境、安装依赖、构建前端并打开浏览器。

两个启动脚本都不会向系统 Python 全局安装依赖。启动前请确认 Python 和 Node.js 已加入
系统 `PATH`。

## 配置模型

启动后，在网页的“模型接入”面板中填写 API Key。设置会立即生效，无需重启。

也可以复制 `.env.example` 为 `.env`，或通过环境变量配置。日常使用推荐网页面板。换机器或
换系统账户后，通常需要重新填写一次 API Key。

论文正文和选区文字会发送给所配置的模型服务。工作区、数据库和日志默认保存在本机。

## 开发

后端：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
cd backend
python -m uvicorn app.main:app --reload --port 8000
```

前端：

```bash
cd frontend
npm ci
npm run dev
```

前端开发地址为 <http://localhost:5173>。

重新构建 DSH 插件前端：

```bash
npm run build:plugin
```

运行 DSH 宿主端测试：

```bash
npm run test:host
```

## 测试

后端：

```bash
cd backend
python -m pytest -q
```

前端：

```bash
cd frontend
npm run typecheck
npm run build
```

## 打包

| 平台 | 脚本 | 产物 |
| --- | --- | --- |
| Windows | `build_exe.bat` | `build\dist\SciTrans.exe` |
| macOS | `build_mac.command` | `build/mac-dist/SciTrans.app` |

Windows 打包前需要先生成前端产物：

```bat
cd frontend
npm ci
npm run build
cd ..
build_exe.bat
```

macOS 使用 `build_mac.command` 在本机构建。PyInstaller 不支持交叉编译，Apple Silicon 和
Intel 应用需要分别在对应架构的 Mac 上打包。

未经过 Apple Developer ID 公证的 `.app` 首次打开时，可能需要在 Finder 中右键应用并选择
“打开”。

## 数据位置

- 源码运行：项目根目录下的 `workspace/`
- Windows 打包版：`SciTrans.exe` 同级的 `workspace/`
- macOS 打包版：`~/Library/Application Support/SciTrans/workspace/`
- DSH 插件：`$DSH_HOME/workspace/scitrans/`

可以通过 `SCITRANS_WORKSPACE` 修改数据目录。

## 架构

```text
lib/                  DSH 宿主端：路由、静态资源、Python 服务生命周期
lib/client.js         DSH 浏览器端：侧栏入口与 iframe 面板
lib/dsh-llm-relay.js  DSH 登录账户到插件后端的本机临时模型代理
web/                  DSH 插件构建后的前端资源
market/               DSH 插件市场索引与图标
backend/app/          FastAPI、PDF 抽取、翻译、OCR 与 AI 阅读
frontend/src/         React 前端源码，供桌面版和 DSH 插件共用
packaging/            macOS/Windows 桌面打包配置
```

## 使用限制

- 服务默认只监听本机，没有登录或权限隔离，不要直接暴露到公网。
- 扫描件、复杂公式、跨栏内容和图表附近的文字需要人工核对。
- 源码模式默认关闭 OCR，可设置 `OCR_ENGINE=rapidocr` 启用；打包版默认启用。
- 参考文献默认跳过，可通过 `SKIP_REFERENCES=false` 开启翻译。
- 不要同时运行两个实例，它们会共享同一个任务数据库。

更多环境变量见 [.env.example](.env.example)。

## 许可证

本项目以 GNU AGPL-3.0-or-later 发布，详见 [LICENSE](LICENSE)。

项目依赖 PyMuPDF / MuPDF，其 AGPL 许可是本项目采用 AGPL 的主要原因。第三方组件、字体和
素材许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
