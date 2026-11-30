## English

BabelDOC Bridge 0.3.0 upgrades the PDF engine from BabelDOC 0.7.1 to 0.8.1. This release updates the optional Wenyi Desktop plugin and the `wenyi-babeldoc-bridge` Python package. It does not require a change to the Wenyi HTTP client.

### Fixes

- **Inline math:** Formulas already recognized by BabelDOC keep their glyphs, graphics and baseline. A simple stacked fraction keeps its original bar without drawing it twice. A body font with `Math` or `Symbol` in its name no longer makes a passage untranslatable on that evidence alone.
- **Translations that do not fit:** If the engine falls back to the original paragraph, fillback returns HTTP 400 instead of delivering the source text as a translation. Shorten the translation and retry with the same session.

### Upgrade notes

- **Sessions:** Finish active tasks before updating. The new engine cannot restore BabelDOC 0.7.1 snapshots; extract the original PDF again to start a new session.
- **Installation:** Update the plugin in Wenyi Desktop Settings. For a manual installation, use Python 3.11–3.13, install `wenyi-babeldoc-bridge==0.3.0`, run `uv pip check`, then restart the bridge. A Wenyi client on Python 3.10 can still connect to the newer bridge over HTTP.

---

## 中文

BabelDOC Bridge 0.3.0 将 PDF 引擎从 BabelDOC 0.7.1 升级到 0.8.1。本次发布更新可选的 Wenyi Desktop 插件和 `wenyi-babeldoc-bridge` Python 包，无需修改 Wenyi HTTP 客户端。

### 问题修复

- **行内公式：** BabelDOC 已识别的完整公式保留原字形、图形和基线。简单堆叠分数保留原横线，不会重复绘制。正文字体名称中含有 `Math` 或 `Symbol`，不再单凭这一点就把整段排除在翻译之外。
- **译文排不下时：** 如果引擎回退到原段落，回填会返回 HTTP 400，不会把原文当作译文交付。可缩短译文，在同一会话中重试。

### 升级说明

- **会话：** 请先完成进行中的任务，再升级。新引擎不能恢复 BabelDOC 0.7.1 的快照；请从原始 PDF 重新提取，建立新会话。
- **安装：** Desktop 用户可在 Wenyi Desktop 设置中更新插件。手动安装请使用 Python 3.11–3.13，安装 `wenyi-babeldoc-bridge==0.3.0`，运行 `uv pip check`，再重启 bridge。使用 Python 3.10 的 Wenyi 客户端仍可通过 HTTP 连接新版 bridge。
