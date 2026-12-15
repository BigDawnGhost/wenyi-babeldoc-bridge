## English

BabelDOC Bridge 0.3.2 fixes PDF extraction that left out visible text when BabelDOC marked it as possibly covered by a graphic. This release updates the optional Wenyi Desktop plugin and the `wenyi-babeldoc-bridge` Python package. It does not require a change to the Wenyi HTTP client.

### Fixes

- **Text under highlights and comments:** BabelDOC 0.8 marks glyphs that a graphic drawn later may cover. The bridge dropped all of them without checking, so a highlighted line partly covered by a flattened comment was left out of extraction, and after fillback its original text was drawn over the translation. The bridge now runs BabelDOC's own check, as BabelDOC's pipeline does: only pages with such marks are rendered, and text that remains visible is kept and translated.
- **Text hidden under opaque boxes:** Text that is really covered was already left untranslated, but it stayed in the text layer of the output PDF, where it could be selected, copied or found by search. It is now removed. If a page cannot be checked, its marked text is extracted as ordinary text and the service log records a warning.

### Upgrade notes

- **Sessions:** Sessions created by 0.3.1 can still be filled back after the update, with the same paragraphs. The fix applies to PDFs extracted with 0.3.2; to apply it to a PDF you already extracted, extract it again.
- **Installation:** Update the plugin in Wenyi Desktop Settings. For a manual installation, use Python 3.11–3.13, install `wenyi-babeldoc-bridge==0.3.2`, run `uv pip check`, then restart the bridge. A Wenyi client on Python 3.10 can still connect to the newer bridge over HTTP.

---

## 中文

BabelDOC Bridge 0.3.2 修复了 PDF 提取遗漏可见文字的问题：这些文字被 BabelDOC 标记为可能被图形盖住。本次发布更新可选的 Wenyi Desktop 插件和 `wenyi-babeldoc-bridge` Python 包，无需修改 Wenyi HTTP 客户端。

### 问题修复

- **高亮和批注下的文字：** BabelDOC 0.8 会标出可能被后绘制的图形盖住的字形。bridge 以前不加检查就全部丢弃，因此被拍平批注盖住一部分的高亮行会在提取时漏掉，回填后原文还会压在译文上。现在 bridge 与 BabelDOC 自身的流水线一样，运行 BabelDOC 自带的检查：只渲染含有这类标记的页面，仍然可见的文字会保留并翻译。
- **被不透明方框盖住的文字：** 确实被盖住的文字以前已不翻译，但仍留在输出 PDF 的文本层中，可以被选中、复制或搜索到。现在这些文字会被删除。如果某页无法检查，其中被标记的文字按普通文字提取，并在服务日志中记录一条警告。

### 升级说明

- **会话：** 升级后，0.3.1 建立的会话仍可回填，段落不变。此修复只作用于用 0.3.2 提取的 PDF；要让已提取的 PDF 也得到修复，请重新提取。
- **安装：** Desktop 用户可在 Wenyi Desktop 设置中更新插件。手动安装请使用 Python 3.11–3.13，安装 `wenyi-babeldoc-bridge==0.3.2`，运行 `uv pip check`，再重启 bridge。使用 Python 3.10 的 Wenyi 客户端仍可通过 HTTP 连接新版 bridge。
