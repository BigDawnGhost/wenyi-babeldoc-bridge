//! Bridge-owned stage boundary. No translation providers or HTTP code live here.
mod annotation_ranges;
mod checkpoint;
mod formula;
mod inline;
mod links;
mod policy;
mod snapshot;

use babeldoc_font_core::{FontFace, FontFamily, FontMapper, PrimaryFontFamily, SourceFontStyle};
use babeldoc_ir as ir;
use babeldoc_pipeline_stages::stages::{
    layout_parser::{self, Coordinate, ModelBox, PageResult},
    paragraph_finder,
    paragraph_finder_inputs::{ParagraphFinderConfig, ParagraphFinderInputs, RandomDebugIdSource},
    styles_and_formulas,
    styles_and_formulas_config::StylesAndFormulasConfig,
    typesetting::Typesetting,
};
use babeldoc_pipeline_stages::{NoopCancellation, NoopProgress, StageContext};
use babeldoc_writer_core as writer;
use pyo3::{exceptions::PyRuntimeError, prelude::*};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use snapshot::Decode;
use std::{
    collections::{BTreeMap, HashMap},
    path::PathBuf,
    sync::Arc,
};

const REVISION: &str = "9db85baad07e55dfd896f7b55507f9099925c9dd";
const SCHEMA: &str = "wenyi-babeldoc-native/v2";
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
fn error(error: impl std::fmt::Display) -> PyErr {
    PyRuntimeError::new_err(error.to_string())
}

#[derive(Deserialize)]
struct FontSpec {
    path: PathBuf,
    font_name: String,
    ascent: f64,
    descent: f64,
    encoding_length: i64,
}
#[derive(Deserialize)]
struct FontConfig {
    assets: BTreeMap<String, FontSpec>,
    normal: Vec<String>,
    script: Vec<String>,
    fallback: Vec<String>,
    base: Vec<String>,
    primary: Option<String>,
}
struct Fonts {
    config: FontConfig,
    faces: BTreeMap<String, Arc<FontFace>>,
    mapper: Arc<FontMapper>,
}
impl Fonts {
    fn load(json: &str) -> Result<Self> {
        let config: FontConfig = serde_json::from_str(json)?;
        let faces: BTreeMap<_, _> = config
            .assets
            .iter()
            .map(|(id, spec)| FontFace::load(id, &spec.path).map(|face| (id.clone(), face)))
            .collect::<std::result::Result<_, _>>()?;
        let group = |ids: &[String]| -> Result<Vec<Arc<FontFace>>> {
            ids.iter()
                .map(|id| {
                    faces
                        .get(id)
                        .cloned()
                        .ok_or_else(|| format!("missing font {id}").into())
                })
                .collect()
        };
        let mapper = FontMapper::new(
            FontFamily {
                normal: group(&config.normal)?,
                script: group(&config.script)?,
                fallback: group(&config.fallback)?,
                base: group(&config.base)?,
            },
            PrimaryFontFamily::from_option(config.primary.as_deref()),
        )?;
        Ok(Self {
            config,
            faces,
            mapper: Arc::new(mapper),
        })
    }
    fn source_styles(&self) -> Result<HashMap<String, SourceFontStyle>> {
        let mut styles = HashMap::new();
        for (id, face) in &self.faces {
            let flags = face.pdf_font_flags()?;
            let traits = face.traits();
            styles.insert(
                id.clone(),
                SourceFontStyle {
                    bold: traits.bold,
                    italic: traits.italic,
                    monospaced: traits.monospaced,
                    serif: flags.serif,
                },
            );
        }
        let base = self.config.base.first().ok_or("missing base font")?;
        styles.insert("base".into(), styles[base]);
        Ok(styles)
    }
}

#[pyclass(frozen, module = "wenyi_babeldoc_bridge._native")]
struct FontAssets {
    fonts: Arc<Fonts>,
}

#[pymethods]
impl FontAssets {
    #[new]
    fn new(py: Python<'_>, json: String) -> PyResult<Self> {
        py.detach(|| {
            Ok(Self {
                fonts: Arc::new(Fonts::load(&json).map_err(error)?),
            })
        })
    }
}

#[derive(Serialize, Deserialize)]
struct Snapshot<A> {
    schema: String,
    revision: String,
    artifact: A,
}

#[derive(Serialize)]
enum Stage {
    Layout(ir::LayoutParserIrDocument),
    Paragraphs(ir::ParagraphFinderIrDocument),
    Styles(ir::StylesAndFormulasIrDocument),
    Translation(ir::TranslationIrDocument),
    Writer(ir::WriterIrDocument),
}

impl Stage {
    fn read(value: Value, checkpoint: bool) -> Result<Self> {
        let map = value
            .as_object()
            .filter(|m| m.len() == 1)
            .ok_or("invalid IR stage")?;
        let (stage, data) = map.iter().next().unwrap();
        snapshot::validate(data)?;
        Ok(match stage.as_str() {
            "Layout" => Self::Layout(Decode::decode(data)?),
            "Styles" => Self::Styles(Decode::decode(data)?),
            "Translation" if !checkpoint => Self::Translation(Decode::decode(data)?),
            "Writer" if !checkpoint => Self::Writer(Decode::decode(data)?),
            _ => return Err(format!("unsupported IR stage: {stage}").into()),
        })
    }
}

#[pyclass(module = "wenyi_babeldoc_bridge._native")]
struct Document {
    stage: Option<Stage>,
}

#[derive(Deserialize)]
struct LayoutBox {
    xyxy: [f64; 4],
    precision: [u8; 4],
    conf: f64,
    class_name: String,
}
#[derive(Deserialize)]
struct LayoutPage {
    page_number: i64,
    mediabox: [f64; 2],
    boxes: Vec<LayoutBox>,
}

#[pymethods]
impl Document {
    #[staticmethod]
    #[pyo3(signature = (path, pages=None))]
    fn parse(py: Python<'_>, path: String, pages: Option<Vec<usize>>) -> PyResult<Self> {
        py.detach(move || {
            let parsed = babeldoc_parser_core::parse(
                path,
                babeldoc_parser_core::Config {
                    pages,
                    ..Default::default()
                },
            )
            .map_err(error)?;
            Ok(Self {
                stage: Some(Stage::Layout(layout_parser::from_parser(parsed.document))),
            })
        })
    }
    #[staticmethod]
    fn restore(py: Python<'_>, json: String) -> PyResult<Self> {
        py.detach(move || Self::from_snapshot(serde_json::from_str(&json).map_err(error)?))
    }
    #[staticmethod]
    fn restore_checkpoint(py: Python<'_>, path: PathBuf, sha256: &str) -> PyResult<Self> {
        py.detach(|| Self::from_snapshot(checkpoint::read(&path, sha256).map_err(error)?))
    }
    fn write_checkpoint(&self, py: Python<'_>, path: PathBuf) -> PyResult<String> {
        py.detach(|| checkpoint::write(&path, &self.snapshot_data()?).map_err(error))
    }
    fn snapshot(&self, py: Python<'_>) -> PyResult<String> {
        py.detach(|| serde_json::to_string(&self.snapshot_data()?).map_err(error))
    }
    fn artifact(&self, py: Python<'_>) -> PyResult<String> {
        py.detach(|| {
            serde_json::to_string(
                self.stage
                    .as_ref()
                    .ok_or_else(|| error("IR already consumed"))?,
            )
            .map_err(error)
        })
    }
    fn replace_artifact(&mut self, py: Python<'_>, json: String) -> PyResult<()> {
        py.detach(|| {
            let artifact = serde_json::from_str(&json).map_err(error)?;
            self.stage = Some(Stage::read(artifact, false).map_err(error)?);
            Ok(())
        })
    }
    fn layout(&mut self, py: Python<'_>, json: String, debug: bool) -> PyResult<()> {
        py.detach(|| {
            let pages: Vec<LayoutPage> = serde_json::from_str(&json).map_err(error)?;
            let mut by_number = HashMap::with_capacity(pages.len());
            for page in &pages {
                // Match the first model result for each selected page, as before.
                by_number.entry(page.page_number).or_insert(page);
            }
            let Some(Stage::Layout(document)) = &mut self.stage else {
                return Err(error("expected layout IR"));
            };
            let numbers: Vec<_> = document
                .pages()
                .iter()
                .map(|p| i64::from(p.page_number().0))
                .collect();
            for (index, number) in numbers.iter().enumerate() {
                let page = by_number
                    .get(number)
                    .ok_or_else(|| error("layout result missing for selected page"))?;
                let mut boxes = Vec::new();
                for item in &page.boxes {
                    if item.precision.iter().any(|bits| ![32, 64].contains(bits)) {
                        return Err(error("unsupported model coordinate precision"));
                    }
                    boxes.push(ModelBox {
                        xyxy: std::array::from_fn(|axis| {
                            if item.precision[axis] == 32 {
                                Coordinate::F32(item.xyxy[axis] as f32)
                            } else {
                                Coordinate::F64(item.xyxy[axis])
                            }
                        }),
                        conf: item.conf,
                        class_name: item.class_name.clone(),
                    });
                }
                layout_parser::apply_model(
                    document,
                    &PageResult {
                        index: Some(index),
                        mediabox: Some(page.mediabox),
                        boxes,
                    },
                )
                .map_err(error)?;
            }
            layout_parser::fallback_in_place(document, debug, &NoopProgress).map_err(error)
        })
    }
    /// Run BabelDOC's render-verified occluded text stage on layout IR, as the
    /// upstream pipeline does before ParagraphFinder. Returns the reason when
    /// verification could not run; its candidates are then cleared so their
    /// text is extracted, as upstream does for pages it cannot verify.
    fn filter_occluded(
        &mut self,
        py: Python<'_>,
        config: &Bound<'_, PyAny>,
        executor: Py<PyAny>,
    ) -> PyResult<Option<String>> {
        let document = match self.stage.take() {
            Some(Stage::Layout(document)) => document,
            other => {
                self.stage = other;
                return Err(error("expected layout IR"));
            }
        };
        if document
            .pages()
            .iter()
            .all(|page| page.case3_candidates().is_empty())
        {
            self.stage = Some(Stage::Layout(document));
            return Ok(None);
        }
        // Upstream consumes the document and fails the run when a render
        // callback fails; keep a copy so extraction can continue unverified.
        let mut unverified = document.clone();
        match _rust_il::occluded_text_filter::process(
            py,
            document,
            config,
            Some(executor),
            _rust_il::callbacks::CancelFlag::default(),
        ) {
            Ok(document) => {
                self.stage = Some(Stage::Layout(document));
                Ok(None)
            }
            Err(reason) => {
                for page in unverified.pages_mut() {
                    page.case3_candidates_mut().clear();
                }
                self.stage = Some(Stage::Layout(unverified));
                Ok(Some(reason.to_string()))
            }
        }
    }
    fn paragraphs(
        &mut self,
        py: Python<'_>,
        fonts: PyRef<'_, FontAssets>,
        debug: bool,
        split_short_lines: bool,
        short_line_split_factor: f64,
    ) -> PyResult<()> {
        let fonts = Arc::clone(&fonts.fonts);
        py.detach(|| {
            let Some(Stage::Layout(document)) = self.stage.take() else {
                return Err(error("expected layout IR"));
            };
            self.stage = Some(Stage::Paragraphs(
                paragraph_finder::process_with(
                    &mut ParagraphFinderInputs {
                        config: &ParagraphFinderConfig {
                            debug,
                            split_short_lines,
                            short_line_split_factor,
                            ..Default::default()
                        },
                        font_mapper: &fonts.mapper,
                        debug_ids: &mut RandomDebugIdSource,
                    },
                    document,
                    &mut StageContext::new(&NoopCancellation, &NoopProgress),
                )
                .map_err(error)?,
            ));
            Ok(())
        })
    }
    fn styles(&mut self, py: Python<'_>, fonts: PyRef<'_, FontAssets>) -> PyResult<()> {
        let fonts = Arc::clone(&fonts.fonts);
        py.detach(|| {
            let Some(Stage::Paragraphs(document)) = self.stage.take() else {
                return Err(error("expected paragraph IR"));
            };
            self.stage = Some(Stage::Styles(
                styles_and_formulas::process(
                    &StylesAndFormulasConfig::new((*fonts.mapper).clone()),
                    document,
                    &mut StageContext::new(&NoopCancellation, &NoopProgress),
                )
                .map_err(error)?,
            ));
            Ok(())
        })
    }
    fn typeset(
        &mut self,
        py: Python<'_>,
        fonts: PyRef<'_, FontAssets>,
        language: String,
    ) -> PyResult<()> {
        let fonts = Arc::clone(&fonts.fonts);
        py.detach(|| {
            let styles = fonts.source_styles().map_err(error)?;
            let Some(Stage::Translation(document)) = self.stage.take() else {
                return Err(error("expected translation IR"));
            };
            let rendered = Typesetting::new(&language, Arc::clone(&fonts.mapper), true, styles)
                .process_from_translation(
                    document,
                    &mut StageContext::new(&NoopCancellation, &NoopProgress),
                )
                .map_err(error)?;
            for page in rendered.pages() {
                for para in page.paragraphs() {
                    if matches!(para.translation_outcome(), ir::ParagraphTranslationOutcome::Translated { .. })
                        && !matches!(para.typesetting_outcome(), ir::ParagraphTypesettingOutcome::Fitted { .. })
                    {
                        return Err(pyo3::exceptions::PyValueError::new_err(format!(
                            "BabelDOC could not typeset translation on page {} (paragraph {}): {:?}; shorten the translation or check its font",
                            page.page_number().0 + 1, para.id().0, para.typesetting_outcome()
                        )));
                    }
                }
            }
            self.stage = Some(Stage::Writer(into_writer(rendered)));
            Ok(())
        })
    }
    fn write(
        &mut self,
        py: Python<'_>,
        source: String,
        output: String,
        fonts: PyRef<'_, FontAssets>,
        debug: bool,
    ) -> PyResult<()> {
        let fonts = Arc::clone(&fonts.fonts);
        py.detach(|| {
            self.write_pdf(&source, &output, &fonts, debug)
                .map_err(error)
        })
    }
}

impl Document {
    fn snapshot_data(&self) -> PyResult<Snapshot<&Stage>> {
        Ok(Snapshot {
            schema: SCHEMA.into(),
            revision: REVISION.into(),
            artifact: self
                .stage
                .as_ref()
                .ok_or_else(|| error("IR already consumed"))?,
        })
    }

    fn from_snapshot(snapshot: Snapshot<Value>) -> PyResult<Self> {
        if snapshot.schema != SCHEMA || snapshot.revision != REVISION {
            return Err(error(
                "native snapshot version mismatch; extract the PDF again",
            ));
        }
        Ok(Self {
            stage: Some(Stage::read(snapshot.artifact, true).map_err(error)?),
        })
    }

    fn write_pdf(&mut self, source: &str, output: &str, fonts: &Fonts, debug: bool) -> Result<()> {
        let mut pdf = writer::PdfDocument::load(source)?;
        let Some(Stage::Writer(doc)) = &mut self.stage else {
            return Err("expected writer IR".into());
        };
        let metadata: BTreeMap<_, _> = fonts
            .config
            .assets
            .iter()
            .map(|(id, spec)| {
                (
                    id.clone(),
                    writer::FontMetadata {
                        font_name: spec.font_name.clone(),
                        ascent: spec.ascent,
                        descent: spec.descent,
                        encoding_length: spec.encoding_length,
                    },
                )
            })
            .collect();
        let mut assets: Vec<_> = fonts
            .faces
            .iter()
            .map(|(id, face)| writer::FontAsset {
                id,
                face,
                metadata: &metadata[id],
            })
            .collect();
        let base = fonts.config.base.first().ok_or("missing base font")?;
        assets.push(writer::FontAsset {
            id: "base",
            face: &fonts.faces[base],
            metadata: &metadata[base],
        });
        let mut used = writer::used_font_ids(doc);
        if debug {
            used.extend(writer::debug_used_font_ids(doc));
        }
        let installed = writer::add_fonts_with_used_ids_and_debug(
            &mut pdf,
            doc,
            &assets,
            &used,
            debug,
            |_| Ok(()),
        )?;
        let widths = writer::collect_exact_font_widths(&pdf, doc, &installed);
        let mut tracker = writer::FormWriteTracker::default();
        for page in doc.pages() {
            let options = writer::BuildOptions {
                debug,
                merge_text_blocks: true,
                font_widths: widths.get(page.page_number()).cloned(),
                ..Default::default()
            };
            let result = writer::build_page_output(doc, page, &options)?;
            writer::apply_page_output_with_ir_tracked(
                &mut pdf,
                &result,
                doc.page_objects(),
                &mut tracker,
            )?;
        }
        pdf.save(output)?;
        Ok(())
    }
}

// The upstream Python runner keeps this stage transition private. Move the
// typed fields, rather than round-tripping the rendered document through JSON.
fn into_writer(mut doc: ir::TypesettingIrDocument) -> ir::WriterIrDocument {
    fn glyph(c: ir::TypesettingCharacter) -> ir::WriterCharacter {
        let payload = c.payload().clone().into_writer();
        c.into_writer(payload)
    }
    let pages = std::mem::take(doc.pages_mut())
        .into_iter()
        .map(|mut p| {
            let xobjects = p
                .xobjects()
                .iter()
                .cloned()
                .map(|v| v.into_writer())
                .collect();
            let layouts = p
                .layouts()
                .iter()
                .cloned()
                .map(|v| v.into_writer())
                .collect();
            let rects = std::mem::take(p.debug_rectangles_mut())
                .into_iter()
                .map(|v| v.into_writer())
                .collect();
            let labels = std::mem::take(p.debug_labels_mut())
                .into_iter()
                .map(|mut v| {
                    let chars = std::mem::take(v.rendered_characters_mut())
                        .into_iter()
                        .map(glyph)
                        .collect();
                    v.into_writer(chars)
                })
                .collect();
            let paras = std::mem::take(p.paragraphs_mut())
                .into_iter()
                .map(|mut para| {
                    let content = std::mem::take(para.content_mut())
                        .into_iter()
                        .map(|item| match item {
                            ir::TypesettingParagraphContent::Formula { id } => {
                                ir::WriterParagraphContent::Formula { id }
                            }
                            ir::TypesettingParagraphContent::RenderedCharacter { value } => {
                                ir::WriterParagraphContent::RenderedCharacter {
                                    value: glyph(value),
                                }
                            }
                        })
                        .collect();
                    para.into_writer(content)
                })
                .collect();
            let chars = p
                .ungrouped_characters()
                .iter()
                .cloned()
                .map(glyph)
                .collect();
            let curves = std::mem::take(p.curves_mut())
                .into_iter()
                .map(|v| v.into_writer())
                .collect();
            let forms = std::mem::take(p.forms_mut())
                .into_iter()
                .map(|v| v.into_writer())
                .collect();
            p.into_writer(
                xobjects, layouts, rects, labels, paras, chars, curves, forms,
            )
        })
        .collect();
    doc.into_writer(pages)
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("BABELDOC_VERSION", "0.8.2")?;
    module.add("BABELDOC_REVISION", REVISION)?;
    module.add_class::<FontAssets>()?;
    module.add_class::<Document>()?;
    module.add_function(wrap_pyfunction!(
        formula::math_attachment_candidates,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(formula::protect_source, module)?)?;
    module.add_function(wrap_pyfunction!(inline::exact_link_styles, module)?)?;
    module.add_function(wrap_pyfunction!(inline::target_runs, module)?)?;
    module.add_function(wrap_pyfunction!(links::inline_source_ranges, module)?)?;
    module.add_function(wrap_pyfunction!(links::original_link_boxes, module)?)?;
    module.add_function(wrap_pyfunction!(links::rendered_link_boxes, module)?)?;
    module.add_function(wrap_pyfunction!(links::select_output_links, module)?)?;
    annotation_ranges::register(module)?;
    Ok(())
}
