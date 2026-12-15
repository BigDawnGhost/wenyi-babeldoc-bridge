# Wenyi BabelDOC Bridge repository guide for coding agents

本文件适用于整个仓库。开始修改前先阅读与任务直接相关的源码、测试和 README；若子目录以后出现更具体的 `AGENTS.md`，以更深层文件为准。

## 项目定位与许可证边界

`wenyi-babeldoc-bridge` 是独立的 **AGPL-3.0-only** HTTP 服务。它在独立进程中调用 BabelDOC，把 PDF 抽取为稳定段落，接收 Wenyi 生成的译文，再使用同一份冻结 IL 快照回填排版。

- Wenyi 主仓自有代码采用 GPL-3.0-only；两者只能通过 HTTP/JSON/multipart 协议通信。
- 不要让 Wenyi 主仓 import 本包、BabelDOC 或 pdf2zh，也不要把本仓 AGPL 代码复制进 Wenyi。
- Python 支持范围为 3.11–3.13；BabelDOC 固定 `==0.8.2`，bridge 的 PyO3 扩展固定链接同一上游 Git 提交的 Rust crate。不依赖 pdf2zh、pdf2zh-next 或 bitstring；PyMuPDF 为 `>=1.26.7,<2`。
- 包管理和命令执行优先使用 `uv`。用户部署默认在一个 Wenyi 专用虚拟环境中安装 `wenyi-cli` 和本服务，不复用 pdf2zh-next 环境或 Wenyi 源码工作区的开发环境；共用依赖环境不改变独立 HTTP 进程边界，也不改变各组件的许可证义务。
- 发布版本由 Git 标签通过 `setuptools-scm` 生成，`setuptools-rust` 构建 cp311-abi3 原生扩展；运行时与 API/OpenAPI 版本读取安装包元数据，内部 Cargo 版本不作发行版本。源码构建需要 Rust/Cargo，平台 wheel 安装不需要。可信发布见 `docs/publishing.md`。

## 目录地图

- `src/wenyi_babeldoc_bridge/server.py`：FastAPI 入口、上传文件、内存 session 注册表、错误映射和清理。
- `src/wenyi_babeldoc_bridge/pipeline.py`：加载固定版本的 BabelDOC 并构建其配置；`extract.py`：段落抽取与冻结 session；`fillback.py`：向冻结图的新副本注入译文、排版并生成 PDF；`sessions.py`：session 快照的原子提交、校验与恢复。
- `src/wenyi_babeldoc_bridge/native.py`：原生流程适配；`ir_projection.py`：强类型 IR 与 Python 策略对象之间的投影；`rust/`：固定上游 crate 的 PyO3 入口、快照恢复和原生排版写出。
- `src/wenyi_babeldoc_bridge/glyphs.py`、`math_accents.py`：分段前后共用的字形读取与数学重音识别，不导入任何阶段。
- `src/wenyi_babeldoc_bridge/preservation/`：原生分段之前的版面框策略；阶段边界与新增规则的验证要求见 `docs/zh/architecture.md`。
- `src/wenyi_babeldoc_bridge/schema.py`：`paragraphs.json` / `translations.json` 的纯数据模型、稳定 ID 与验证函数。
- `src/wenyi_babeldoc_bridge/smoke_client.py`：通过真实 HTTP 执行 extract → fillback → delete 的冒烟客户端。
- `src/wenyi_babeldoc_bridge/probe_extract.py`、`probe_fillback.py`：复用生产 pipeline 的人工探针，默认原文回填，不调用翻译服务。
- `tests/`：统一的测试与辅助数据目录，包括 `test_schema.py`、`test_babeldoc_integration.py` 和构建/发布契约。不要将测试模块放入运行包；运行方法见 `docs/zh/installation.md`。
- `README.md`：英文简介与导航；中文入口在 `docs/zh/README.md`。
- `docs/`：英文安装、API、Desktop 与发布指南；`docs/zh/` 保存同名中文文档，行为变更同步两种语言。

## 架构与状态不变量

- 正式调用路径保持 `Wenyi HTTP client → FastAPI server → extract / fillback / sessions → BabelDOC`；schema 层不得反向依赖 server 或这些流程模块。
- `/extract` 创建 session，并持久化后续 `/fillback` 必须复用的原始 IL、修正后 PDF、MediaBox、段落索引、页面范围和版本信息。`session.json` 必须最后原子提交，只有完整快照可以跨进程恢复。
- session 恢复不得加载或执行版面模型。恢复压缩原生图前校验路径、哈希、Python/BabelDOC 版本及引擎提交；旧 pickle/JSON 会话拒绝恢复并要求重新抽取，不反序列化 pickle。
- fillback 会修改 IL，因此每次请求必须从冻结快照加载新副本，不能复用上一次已经注入或排版的对象。失败重试必须保持幂等。
- `_SESSIONS` 的访问必须继续受 `_LOCK` 保护。失败的 extract 和显式 delete 都应清理对应 session 目录，不能删除共享临时根目录。
- 上传文件名必须先取 basename；运行数据只写入 session 专属目录，不要信任客户端提供的绝对路径。
- 段落 ID 固定为 `"{page}:{index}"`，其中 index 是原始页面 IL 中的段落位置。过滤不可翻译段落时不得重新编号，回填也必须使用相同原始位置。
- fillback 必须校验未知、缺失和空译文；不得静默跳过部分译文或把译文写到错误段落。
- 公式、placeholder、样式、box、layout/debug ID 和原始渲染顺序都属于回填身份信息。修改段落拆分或多行 TOC 处理时，要同时验证排版与 ID 映射。
- BabelDOC 的 `high_level` 和 IL 类属于易变接口。升级依赖时必须先验证 extract、fillback、页面范围和生成 PDF，不能只依赖 import 成功。
- 对外 schema 或 HTTP 字段变更必须同步更新中英文 API 文档（`docs/api.md`、`docs/zh/api.md`）、smoke client，以及 Wenyi 主仓中的纯 HTTP bridge 客户端和测试。

## 开发与验证

安装独立环境：

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -e .
```

本仓格式基线与 Wenyi 的 pre-commit 配置一致，固定使用 Ruff 0.12.7，并保持先 lint 修复、后格式化的顺序：

```bash
uvx --from ruff==0.12.7 ruff check --fix .
uvx --from ruff==0.12.7 ruff format .
uvx --from ruff==0.12.7 ruff check .
uvx --from ruff==0.12.7 ruff format --check .
```

安装 `docs/zh/installation.md` 验证一节所列的开发依赖后，在上面的 `.venv` 中运行全范围类型检查和轻量测试：

```bash
uvx --from pyright==1.1.412 pyright --project pyrightconfig.json --warnings
PYTHONPATH=src python -m unittest discover -s tests -p 'test_*.py'
```

类型检查要求零错误、零警告；CI 不运行 Pyright，不能代替这一步。可编辑安装会把原生扩展编进 `src/`。不要用 `--pythonpath` 指向其他环境，也不要把缺少开发依赖或原生扩展造成的诊断当作环境问题放过：先补齐环境，再重新检查。

真实 BabelDOC 验证需要独立环境和明确提供的 PDF；默认不要处理、读取或提交用户私有 PDF。涉及 IL、排版或页面选择时，使用公版或合成样例分别验证：

1. `/extract` 返回合法 schema 和稳定段落 ID；
2. 完整 translations 能回填，缺失/未知 ID 会失败；
3. 生成的单语 PDF 包含译文且页数、页面范围和基本版式合理；
4. `/delete` 能释放 session 和临时目录。

## 代码与交付风格

- 保持 Python 3.11 兼容，不使用更高版本才支持的语法。
- schema 校验优先写成不依赖 BabelDOC 的纯函数，并补快速确定性单测。
- 捕获宽泛异常仅限 BabelDOC 兼容降级或 HTTP 错误边界；新增时应保留清晰错误信息，避免伪装成功。
- 不提交虚拟环境、session、生成 PDF、真实书籍、缓存或调试产物。
- 工作区可能有用户改动；只暂存当前任务文件，不清理或覆盖无关内容。
- 提交前至少运行 Ruff check、Ruff format check、Pyright、轻量测试和 `git diff --check`。只有用户明确要求时才提交或推送，提交信息使用 Conventional Commits。

## Git 与发布

- `main` 是唯一长期集成主干。新工作从最新 `origin/main` 开短期分支，PR 直接合入 `main`，不再经 `master`、`release/**` 或 `publish/**` 中转。
- 发布远端是 `https://github.com/BigDawnGhost/wenyi-babeldoc-bridge.git`；推送前核对实际 remote，不使用 Delta 的 `local` 回链发布，也不套用 Wenyi 主仓的工作流名称或检查项。
- 合并前确认当前 PR 提交的 `Desktop plugin` 模型包、Linux/Windows 运行包与 HTTP 冒烟通过；PR 不运行 macOS，也不组装 `complete-plugin`，不能作为发布验证。`main`、标签和手动构建保留四平台与最终清单/源码包组装。使用 merge commit 保留历史，不直接推送功能改动到 `main`，不强推。
- 合并到 `main` 后会重新运行构建。只有成功验证的 `main` 提交可以作为新发行版来源；手动运行工作流可用于诊断，但分支上的构建成功不等于已合并或可以发布。
- 发布仍需用户明确授权：先验证合并后的 `main` 构建，再在同一提交创建稳定 Git 标签并验证标签构建；发布器同时要求两个完整构建，版本以标签为准。上传标签构建的完整资源到草稿并核验，最后公开为 latest 并调度 PyPI 上传。构建工作流只读，不自动发布，不覆盖已有标签或资源。具体资源与协议见 `docs/desktop.md`，发布流程见 `docs/publishing.md`。
- 旧 `master`、release/publish 分支和已发布标签仅保留历史，不自动删除、改写或将其全部合入新主干；迁移已有提交时先明确范围。
