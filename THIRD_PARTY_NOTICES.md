# 第三方组件与素材声明

本仓库以 **AGPL-3.0-or-later** 发布（见 [LICENSE](LICENSE)）。下表列出随源码或 `SciTrans.exe`
一起分发的第三方组件、许可与注意事项。**这不是法律意见**；商业使用前请自行核对上游许可。

## 运行时依赖（后端，随 exe 打包）

| 组件 | 版本下限 | 许可 | 说明 |
|---|---|---|---|
| [PyMuPDF](https://pymupdf.readthedocs.io/) / MuPDF | 1.27.2 | **AGPL-3.0 或 Artifex 商业许可** | PDF 模块及其他代码使用此依赖；不能满足 AGPL 条件时，请向 Artifex 核实商业许可。 |
| [FastAPI](https://fastapi.tiangolo.com/) | 0.138.1 | MIT | HTTP 网关。 |
| [Uvicorn](https://www.uvicorn.org/) | 0.49.0 | BSD-3-Clause | ASGI 服务器。 |
| [HTTPX](https://www.python-httpx.org/) | 0.25.2 | BSD-3-Clause | 模型调用。 |
| [Pydantic](https://docs.pydantic.dev/) | 2.13.3 | MIT | 请求/响应模型。 |
| [python-multipart](https://github.com/Kludex/python-multipart) | 0.0.32 | Apache-2.0 | 分块上传。 |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) | 3.10 | Apache-2.0 | 扫描件 OCR；3.x 自带 PP-OCRv6 模型。 |
| [ONNX Runtime](https://onnxruntime.microsoft.com/) | 1.17 | MIT | OCR 的 CPU 推理后端。 |
| PP-OCRv6 模型 | 随 RapidOCR | Apache-2.0 | 来自 [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)，随 exe 内置。 |

OCR 相关组件已打进 `SciTrans.exe`（约 100MB），不再是可选依赖；如需移除，删掉
`backend/requirements.txt` 里的 `rapidocr` / `onnxruntime` 并重新打包即可，源码仍可设
`OCR_ENGINE=off` 不加载引擎。

构建工具：[PyInstaller](https://pyinstaller.org/)（GPL-2.0-or-later，含 bootloader 例外），
仅用于生成 exe，不改变源码许可。

## 前端依赖（构建进 `frontend/dist`）

| 组件 | 许可 | 说明 |
|---|---|---|
| [React](https://react.dev/) / React DOM | MIT | 界面框架。 |
| [pdf.js](https://mozilla.github.io/pdf.js/)（`pdfjs-dist`） | Apache-2.0 | PDF 渲染；完整许可见 [licenses/Apache-2.0.txt](licenses/Apache-2.0.txt)。 |
| [Zustand](https://zustand.docs.pmnd.rs/) | MIT | 状态管理。 |
| [Zod](https://zod.dev/) | MIT | 响应校验。 |
| [Vite](https://vite.dev/) / [TypeScript](https://www.typescriptlang.org/) | MIT / Apache-2.0 | 构建与类型检查（开发期）。 |

各包的完整版权声明与许可文本随 `node_modules` 安装；构建产物中保留的第三方代码仍受其原许可约束。
MIT 通用文本见 [licenses/MIT.txt](licenses/MIT.txt)。

这份清单概述直接依赖，不是所有传递依赖的完整清单。发布 exe 前应根据该次构建的实际依赖
和模型文件收集版权、许可及必要通知，并随二进制一起提供；PyMuPDF / MuPDF 的许可要求也
应按所选授权遵守。

## 字体与素材

- **不随仓库或 exe 分发任何字体文件。** 中文字体在运行时从操作系统查找（Windows 用 SimFang /
  Times，macOS 用 Songti / PingFang 等）；这些字体的再分发权属于系统/字体厂商，本项目不打包它们。
- 早期版本曾把 **Blackadder ITC**（商业字体）放在 `frontend/public/fonts/` 下；因没有再分发授权，
  该文件及其 `@font-face` 已移除，界面退回系统书写体。
- 仓库**不包含**论文原文 PDF、论文页面截图或含论文正文的标注文件。`proj.pdf`、`ui-concept.png`、
  `workspace/labels/` 均已从版本控制移出并加入 `.gitignore`。
- `baseline/*.json` 只保存块结构指纹（块号、类别、取整 bbox、哈希），不含论文正文。

## 文档

公开仓库只保留 `README.md` 与本声明；开发过程记录、评估报告与设计稿属于内部材料，不随仓库发布。
