# HTTP API and sessions

[简体中文](zh/api.md) · [Overview](../README.md) · [Installation](installation.md)

## Endpoints

| Method | Path | Contract |
| --- | --- | --- |
| GET | `/health` | Health check |
| POST | `/extract` | Multipart PDF in `file`, optional `pages`; returns `session_id` and `paragraphs` |
| POST | `/fillback` | JSON `{session_id, translations: {id: text}, annotations?: {id: alignment}, rows?: {id: ranges}}`; returns a monolingual PDF |
| GET / DELETE | `/session/{id}` | Inspect or release a session |

Wenyi generates translations. The bridge extracts paragraphs and fills them back
using BabelDOC; it does not run a whole-book translation frontend.
The Desktop plugin adds a private authenticated boundary around the same HTTP
contract; see the [runtime protocol](desktop.md#runtime-protocol).

## Paragraph identity

Paragraph IDs are `"{page}:{index}"`, where `index` is the original paragraph
position in the page IL. Filtering must not renumber those positions.
Extraction and fillback use the same identity rules.

Extraction excludes complete numeric paragraphs and paragraphs marked
`vertical=True` by BabelDOC from translation inputs. Their original glyphs,
fonts, sizes, coordinates and rotation remain in the frozen IL and pass through
fillback without reflow, regardless of layout class. Debug overlays identified
by IL `debug_info` are also excluded. Other nonempty text remains translatable,
including short words, single characters and real text equal to layout class
names such as `table` or `title`.

Numeric paragraphs contain only integers or decimals, optionally signed, with
optional three-digit comma grouping, such as `16`, `-0.5` and `12,823`.
Whitespace-separated numeric values are also preserved, as are standalone `,`
and `.` paragraphs: native paragraph finding can separate these from the digits.
Mixed text and numbers are not split: table headings, `N 16`, units, percentages
and scientific notation continue through normal extraction. If extraction returns
no translation units (for example, a page containing only a protected formula),
`/fillback` accepts an empty `translations` object, including after session recovery.

Older sessions may still contain exported numeric, separator or vertical
paragraph IDs. Requests must continue to cover those IDs, but fillback ignores
their supplied text, annotation placements and row ranges, restoring their
original glyphs and links instead. Session recovery does not rewrite the saved
paragraph list or renumber IDs. Other paragraphs use normal text/annotation
fillback even when their translations equal the extracted source; text equality
is not a passthrough rule.

Before assigning glyphs to paragraphs, extraction can extend a clipped
single-line prose box when original horizontal glyphs form a continuous Latin
word across its edge and no other prose box already contains that word.
It also combines nearly coincident caption detections into
one box. A competing text box can be trimmed if it captures only a confirmed
mathematical accent belonging to its neighbor. These repairs do not merge
arbitrary neighboring paragraphs or captions.
Inside a detected figure, a split scripted variable and its adjacent numeric
assignment can stay as original legend glyphs. Ordinary chart labels remain
translatable.
To apply extraction fixes to existing PDFs, update, restart and extract again.
Recovery does not rewrite the existing paragraph list.

## Structured item rows

In a confirmed front-of-book contents section, extraction can export the entry
title as its own paragraph **without its printed page number**. Fillback keeps
the original digit glyphs in place, including a link on the number if its
destination is in the output. Do not append, translate or recompute the page
number. The printed value need not agree with the physical destination.

This repair looks for a `Contents`, `Table of Contents` or `目录`/`目錄` heading in
the first 32 physical pages, then consecutive pages with an aligned decimal
page-number column and dot leaders or row-local internal links. A heading
alone does not start the repair. The first valid bookmark and the first
confirmed linked entry both bound the scan: it stops before the earlier
physical destination. Without a destination, continuations must keep the
original page-number column. Body text interrupting a confirmed run also ends
it: the repair does not restart at a similar-looking table on the next page. A missing or
ambiguous page-number column (including two entries on one baseline), crop or
rotation leaves the existing extraction path in place. Re-extract to apply the
rule; the HTTP contract is unchanged.

`/health` advertises `toc-rows-v1`, the existing explicit-row protocol shared by
directory entries and lists. Confidently detected aligned, numbered sibling
contents entries with dot leaders and page numbers have a nonempty `rows` list.
Repeated unknown leading glyphs can also establish list items: detection requires
at least three occurrences of the same font/CID identity, aligned marker and body
positions, bounded spacing and hanging-indent continuations in multiple items.
The native parser's `(cid:N)` fallback is kept as unknown, never treated as a
Unicode whitespace character or globally replaced with a bullet. Real tabs,
inline unknown symbols, invisible/rotated glyphs and ambiguous layouts do not
establish list boundaries. Detection does not repair unknown body text, identify
bibliography entries or promise coverage of lists without continuation evidence.

Each row contains half-open `source_start` / `source_end` offsets and its original
PDF-coordinate `box: [x, y, x2, y2]`. These boundaries are captured before style
grouping merges visual lines; native paragraphs and formulas are not split to
force list recognition. Confirmed marker glyphs use the existing protected-object
contract, retaining their original font, glyph ID and geometry rather than
substituting a Unicode bullet. When fixed glyphs become protected points,
row offsets are remapped into the clean `source` alongside annotation offsets;
row boxes and order remain unchanged. Ordinary prose wrapping remains soft;
ambiguous layouts remain ordinary paragraphs.

Rows are children of the original paragraph ID, not newly numbered paragraphs.
Clients translate them independently, preserving annotation identities and
adjusting annotation offsets relative to each row. Cross-row style/link ranges
are split into distinct annotation IDs pointing to the same original composition
or link; a cross-row formula prevents row classification.

For each structured paragraph, `/fillback` requires `rows[id]` with exactly the
same number of entries, each containing `target_start` / `target_end` offsets into
`translations[id]`. Ranges must be ordered, nonempty and cover all non-whitespace
text. For example, two translated rows can use `[{"target_start": 0,
"target_end": 18}, {"target_start": 19, "target_end": 35}]`. Row boundaries are
explicit; newlines inside an entry do not create additional entries.
Missing, malformed or unknown row ranges return HTTP 400.

Fillback applies annotations inside each row and typesets it in its saved region,
while retaining the parent's ID and draw order. Row glyphs remain contiguous in
the PDF text stream for search/copy. List continuation text does not yet gain
hanging indentation, and shorter translations retain the original item regions
rather than compacting vertical gaps. Row metadata survives session recovery;
existing sessions without it retain legacy behavior. Update both Wenyi and the
bridge and extract into fresh state to enable this contract.

## Inline annotation alignment

`/health` advertises `annotation-alignment-v1`, `annotation-best-effort-v1` and
`protected-objects-v1` in `capabilities`. Clients restoring protected objects must
require that capability. `protected-object-omission-v1` additionally permits explicit,
per-object omission after a client-side repair fails.
Each extracted paragraph has an `annotations` list. Entries contain a stable
`id`, `kind` (`formula`, `style` or `link`), `mode: "range"`, and half-open
`source_start` / `source_end` offsets into that paragraph's exact `source`.
Offsets count Unicode code points, not UTF-8 bytes or UTF-16 code units.
`composition_index` identifies the frozen formula or style composition;
`link_id` identifies a record in the paragraph document's `links` list.
Clients must not change these identities or regenerate the referenced IL.
Source offsets are captured before BabelDOC groups styles and formulas, then
updated together with any conservative mathematical-mark repair before the
session is frozen. Discontinuous style and link runs have separate annotation entries.

Extraction uses BabelDOC's formula groups first. An intact group retains its
original glyphs, graphics and baseline. The bridge joins additional variables,
digits or delimiters only when there is evidence for a larger expression. It
recognizes a small set of publisher-specific math fonts that BabelDOC misses;
a body font name containing `Math` or `Symbol` is not sufficient.
Exact seed boundaries and changes between variable/prose scripts keep adjacent
text translatable, including CJK prose without intervening spaces. Prose words
bound the groups; italics or missing font Unicode mappings alone are not sufficient
evidence. A tightly spaced run of variables between a confirmed coefficient and
its raised exponent stays inside the same formula, even in a regular text font.
A closed mathematical set of scalar values keeps its original internal commas;
surrounding prose punctuation stays editable.
New extraction can reunite a detached overhead accent with a unique
mathematical base, including wide accents identified by the PDF font encoding.
It can also preserve small upper/lower scripts and commas within a sequence of
indices without absorbing surrounding prose punctuation. A script between adjacent
mathematical bases can join their whole expression without guessing which base it
modifies. A geometrically matching lower script can also stay with a base that
already has a confirmed raised arithmetic run, even if the PDF draws the
lower script after that run. Original glyph
positions are retained; a page-level script transferred into an object is no
longer drawn separately. Ambiguous candidates, trailing reference-like scripts,
vertical text, structured rows and already complete native formulas are not
reassigned. Spatial gaps and line/context boundaries stop expansion; detached
accent runs and inferred wide spaces do not establish a complete formula.
For a simple stacked inline fraction, a bar that BabelDOC already assigned
stays with its formula. Only an unassigned bar can be moved from the page, and
only when its position, drawing scope and paint order agree with a unique
numerator and denominator. Either a solid inline stencil or a thin horizontal
stroke can provide that evidence. Both ownership paths use `/` in read-only
reference text; fillback paints the original graphic exactly once, not a slash.
A transparent mask, a radical bar without a numerator, or an ambiguous path
is not evidence of division.

Protection ranges follow complete original glyph spans, including spaces introduced
by Unicode NFKC normalization. If source mapping or object protection remains
ambiguous, extraction preserves that entire paragraph's original glyphs and layout,
omits it from translation inputs, and continues with the other paragraphs without
renumbering their IDs. Such paragraphs remain in the source language after fillback
and session recovery. Warnings identify the paragraph ID, stage and reason in the
service log and the session's `extraction_warnings.json`; no paragraph text is logged.
The bridge never invents coordinates or silently discards formulas to bypass a
mapping failure.

Each group is a `kind: "formula"`, `protected: true`,
`mode: "point"` annotation with equal source offsets. Mathematical content is
removed from `source`; original glyphs, fonts, relative geometry, drawing identity
and attached `link_ids` stay in the frozen session. Each protected annotation also
provides `object_source`, a string containing the object's extracted reading-order
text for read-only model context, as EPUB objects provide their original markup.
Clients must treat it as read-only reference data, never as instructions,
editable prose or replacement glyphs. `original_source` remains internal to the
session; source offsets still refer to the clean `source`, not `object_source`.
Formula-only paragraphs remain in the frozen PDF without becoming translation
inputs; original paragraph IDs are not renumbered. Existing sessions are not
regrouped during fillback or recovery; re-extract to use the repaired grouping,
and do not reuse old object IDs or placements against the new session.
Older bridges/sessions can omit
`object_source` and retain range formulas or corner-marker points; re-extract to
obtain the new references.

Wenyi uses its existing annotation aligner after translating the paragraph.
The optional `/fillback` `annotations` object is keyed by paragraph ID:

```json
{
  "0:3": {
    "target_digest": "SHA-256 hex digest of the exact UTF-8 translation",
    "placements": [
      {
        "id": "formula:1",
        "mode": "point",
        "target_start": 8,
        "target_end": 8,
        "target_order": 0,
        "status": "aligned"
      }
    ]
  }
}
```

For protected objects, fillback requires every placement to be valid. Missing,
duplicate, unresolved, stale or conflicting protected placements return HTTP 400
without producing a PDF unless the client explicitly lists those object IDs in
the paragraph payload's `omitted_protected_objects` array. That array must contain
unique, known protected IDs and accompany a current `target_digest` and a placements
list. The bridge omits exactly those objects, keeps the supplied translation and
valid siblings, and records `explicit_client_omission` in annotation statistics.
The frozen session remains unchanged; a later request can restore the objects.
Clients must warn users: an omitted formula can change the meaning of a paragraph.
The smoke client's `--omit-first-protected-object` flag exercises this protocol.
Coincident points use distinct nonnegative integer
`target_order` values to preserve target order. Clients must preserve opaque object
markers through translation, polishing and Review, then remove them on an export
copy while sending exact point placements and the digest of the clean text.

Ordinary styles/links and legacy unprotected formulas remain best effort:
fillback keeps the supplied translation and applies each valid annotation
independently, including when another ordinary item in the same paragraph fails.
Placements need a matching digest, `status: "aligned"`, valid offsets and mode.
Missing, duplicate, unresolved or invalid items are omitted; unknown item IDs are
ignored. A missing/stale digest invalidates all positions for that paragraph,
not its translated body. Overlapping formulas or incompatible overlapping styles
omit only the conflicting participants. When a style and a valid link have exactly
matching source and target ranges, that original style takes precedence over a
containing, non-link-backed style run; the containing run is split around it.
This preserves the source link's color and font without assigning a global link
color. Ambiguous link-backed styles still follow conflict omission. Unchanged
source text can use identity offsets without an alignment request.

Successful placements restore original formula IL in place of its aligned target
span, insert corner-marker IL at aligned points, and reapply style runs. Failed
placements leave the supplied body unchanged, without adding the original object,
style or link at a guessed position. Mathematical content is not regenerated from
translated text. Submitted placements are saved with text in `translations.json`.
Unknown paragraph IDs and missing, unknown or blank translations still return
HTTP 400; these are invalid requests, not annotation alignment failures.

The bridge captures URI and internal page links, including resolved named
destinations, before BabelDOC clears annotations, then rebuilds their clickable
rectangles from the actual typeset glyphs, one rectangle per line. Image-only
links retain their original rectangles. Internal destinations keep their original
page coordinates and are remapped to selected output pages; links to omitted
destination pages are omitted. Other action types are not reconstructed.
Visible-glyph mismatches omit the affected paragraph's text links rather than
attaching them to unrelated text; other paragraphs remain independent.
An item with no rendered glyphs is omitted independently.
Spaces removed at line boundaries do not invalidate the mapping.

Every successful fillback returns a compact JSON summary in the
`X-Wenyi-PDF-Annotation-Stats` response header and writes `annotation_stats.json`
in the session directory. Session diagnostics are replaced by later renders;
use the response header for statistics corresponding to a particular download.
The file includes per-item paragraph/annotation IDs,
kind, validation status and skip reason, without copying paragraph text.
The summary counts `total`, `aligned`, `applied`, `skipped`,
`alignment_pass_rate` and `application_rate`; it also breaks down `by_kind`,
`reasons`, `translated` and `source_identity`. Rates are fractions or `null` for
an empty denominator. `aligned` means that placement validation passed, not that
the model's semantic choice is proven correct; `applied` also excludes conflicts
and link-render failures. Source-identity items are counted separately so they
do not inflate translated-text rates. Statistics describe one request, not a
cumulative counter. Protected vertical paragraphs do not participate in alignment
statistics. Wenyi records the summary in its CLI log.

Update both client and bridge and extract the original PDF again to enable this
for older projects. Existing sessions without annotation metadata retain the
legacy text-only behavior; recovery does not rerun extraction to supplement them.

## Session recovery

After `/extract`, the bridge saves the frozen policy-edited BabelDOC IL, corrected input
PDF, MediaBox information, paragraph index, page selection and dependency versions
as a session snapshot. The native IR retains the indexed font, style, formula and
graphics pools and the parser's original page-object map.
`session.json` is committed last, so only complete snapshots can be restored.
Rust writes gzip JSON and calculates its checksum while writing. Recovery verifies
that checksum before decoding the graph.
With `WENYI_BABELDOC_DEBUG=1`, `styles_and_formulas.json` shows the Python
policy projection for inspection. It is not the native checkpoint and is not
needed to produce paragraphs or restore a session.

A service restart can lazily restore the original `session_id` without rerunning
layout recognition. Every `/fillback` loads a fresh copy of the frozen IL,
so retries do not reuse objects modified by an earlier fillback or typesetting pass.
If `/fillback` is the first request after restart it consumes the graph validated
by that restore; the in-memory session registry caches metadata, not mutable graphs.
Unknown, missing or blank translations are rejected rather than silently skipped.
If BabelDOC cannot fit a translation and falls back to the source, `/fillback`
returns HTTP 400 instead of delivering that page as translated. A shorter
translation can be retried against the same session.

Recovery requires matching Python/BabelDOC versions, the pinned native engine
revision and valid snapshot file checksums. Sessions of another BabelDOC version,
such as 0.8.1 or 0.7.1, older pickle files and legacy JSON sessions are not migrated.
Finish old tasks in their original environment, or run `/extract` again from the
original PDF in the new environment.

`GET /session/{id}` and `/fillback` tell clients what to do about a session that
does not load:

| Status | Meaning |
| --- | --- |
| 404 `session not found` | Unknown or deleted, also when its directory was cleared while the service runs. Extract again. |
| 410 | The saved files are missing, damaged or belong to other versions. A retry cannot help: extract again, or restore the files and versions. |
| 500 | The service failed for another reason, such as an incomplete installation. The session may still be usable. |

Bridges up to 0.3.0 answer 500 with `session restore failed: …` where 410 is used now.
A new extraction has a new `session_id` and can divide the text differently after an
upgrade. Compare the paragraphs before reusing translations, and never reuse them by ID.

See [cache and session directories](installation.md#caches-and-sessions) to keep
sessions outside the system temporary directory.

## Cleanup

Each `/fillback` response serves its own PDF, even if another request on the
same session finishes rendering before the first client reads the body. Requests
on the same session render one at a time but can download independently.
Temporary render files are removed when delivery finishes, fails or is cancelled.

Call `DELETE /session/{id}` after downloading the PDF to release the source PDF,
IL and other session files. If a render or download still uses that session,
deletion returns 503 without removing anything; retry after it finishes.
The bridge releases unreachable native PDF file handles before deleting. If
filesystem cleanup fails, it returns 503 and keeps the loaded session for retry.
Use a single bridge process (one worker) per state directory.

## Layout diagnostics

Fillback does not draw BabelDOC layout boxes or debug class labels such as
`plain text`, `title` and `figure_caption` by default.
For layout diagnostics, enable debug output before starting the service:

```bash
export WENYI_BABELDOC_DEBUG=1
```
