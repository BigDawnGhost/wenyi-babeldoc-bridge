## English

BabelDOC Bridge 0.3.1 updates the PDF engine from BabelDOC 0.8.1 to 0.8.2 and tells clients when a saved session can no longer be used. This release updates the optional Wenyi Desktop plugin and the `wenyi-babeldoc-bridge` Python package. It does not require a change to the Wenyi HTTP client.

### Changes

- **BabelDOC 0.8.2:** Extraction, layout and rendering work as in 0.8.1. The bridge no longer creates BabelDOC's translation cache `cache.v1.db`, which it never used.
- **Sessions that cannot be used:** `GET /session/{id}` and `/fillback` return HTTP 410 instead of 500 when the saved files of a session are missing, damaged or belong to other versions. A retry cannot help, so clients can stop at once and extract the PDF again. HTTP 500 now means another failure, after which the session may still be usable.
- **Cleared session directories:** If the system clears the directory of a session while the bridge runs, the bridge answers 404 `session not found`. Before, every request for that session failed until the bridge was restarted.
- **Python programs:** The Wenyi SDK can use the bridge with `wy.PdfBridge()`. See [PDF files](https://bigdawnghost.github.io/wenyi/sdk/manual/pdf) in its documentation.

### Upgrade notes

- **Sessions:** Finish active tasks before updating. The new engine cannot restore sessions of BabelDOC 0.8.1; extract the original PDF again to start a new session. Programs that use `wy.PdfBridge` do this by themselves.
- **Installation:** Update the plugin in Wenyi Desktop Settings. For a manual installation, use Python 3.11–3.13, install `wenyi-babeldoc-bridge==0.3.1`, run `uv pip check`, then restart the bridge. A Wenyi client on Python 3.10 can still connect to the newer bridge over HTTP.

---

## 中文

BabelDOC Bridge 0.3.1 将 PDF 引擎从 BabelDOC 0.8.1 升级到 0.8.2，并在已保存的会话无法再使用时明确告知客户端。本次发布更新可选的 Wenyi Desktop 插件和 `wenyi-babeldoc-bridge` Python 包，无需修改 Wenyi HTTP 客户端。

### 变更

- **BabelDOC 0.8.2：** 提取、排版和生成 PDF 的结果与 0.8.1 相同。bridge 不再创建 BabelDOC 的翻译缓存 `cache.v1.db`，它本来也用不到这个文件。
- **无法使用的会话：** 会话保存的文件缺失、损坏或属于其他版本时，`GET /session/{id}` 和 `/fillback` 返回 HTTP 410，不再返回 500。重试没有用，客户端可以立即停止，重新提取 PDF。现在 HTTP 500 表示其他故障，会话可能仍然可用。
- **会话目录被清理：** 如果 bridge 运行期间系统清理了某个会话的目录，bridge 会返回 404 `session not found`。以前，这个会话的所有请求都会失败，直到重启 bridge。
- **Python 程序：** Wenyi SDK 可以通过 `wy.PdfBridge()` 使用 bridge，见其文档中的 [PDF 文件](https://bigdawnghost.github.io/wenyi/zh/sdk/manual/pdf)。

### 升级说明

- **会话：** 请先完成进行中的任务，再升级。新引擎不能恢复 BabelDOC 0.8.1 的会话；请从原始 PDF 重新提取，建立新会话。使用 `wy.PdfBridge` 的程序会自动重新提取。
- **安装：** Desktop 用户可在 Wenyi Desktop 设置中更新插件。手动安装请使用 Python 3.11–3.13，安装 `wenyi-babeldoc-bridge==0.3.1`，运行 `uv pip check`，再重启 bridge。使用 Python 3.10 的 Wenyi 客户端仍可通过 HTTP 连接新版 bridge。
