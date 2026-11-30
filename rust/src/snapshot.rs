//! Reconstitute the pinned upstream IR using public, typed constructors. Pools
//! are rebuilt in ordinal order, including entries not visible to Python policy.
use crate::Result;
use babeldoc_ir::*;
use serde_json::Value;
use std::num::NonZeroUsize;

pub trait Decode: Sized {
    fn decode(value: &Value) -> Result<Self>;
}
fn field<T: Decode>(value: &Value, name: &str) -> Result<T> {
    T::decode(
        value
            .get(name)
            .ok_or_else(|| format!("missing IR field {name}"))?,
    )
}
macro_rules! primitive {
    ($($t:ty),*) => {$(impl Decode for $t {
        fn decode(v: &Value) -> Result<Self> { Ok(serde_json::from_value(v.clone())?) }
    })*};
}
primitive!(
    u8,
    u32,
    usize,
    i64,
    bool,
    f64,
    String,
    NonZeroUsize,
    [u8; 3],
    [f64; 4],
    [f64; 6]
);
impl<T: Decode> Decode for Vec<T> {
    fn decode(v: &Value) -> Result<Self> {
        v.as_array()
            .ok_or("expected IR array")?
            .iter()
            .map(T::decode)
            .collect()
    }
}
impl<T: Decode> Decode for Option<T> {
    fn decode(v: &Value) -> Result<Self> {
        (!v.is_null()).then(|| T::decode(v)).transpose()
    }
}
impl<A: Decode, B: Decode> Decode for (A, B) {
    fn decode(v: &Value) -> Result<Self> {
        let [a, b] = v.as_array().ok_or("expected IR pair")?.as_slice() else {
            return Err("expected IR pair".into());
        };
        Ok((A::decode(a)?, B::decode(b)?))
    }
}
impl<T: Decode, I> Decode for AppendOnlyPool<T, I> {
    fn decode(v: &Value) -> Result<Self> {
        Ok(Self::from_vec(Vec::decode(v)?))
    }
}
impl Decode for StylePool {
    fn decode(v: &Value) -> Result<Self> {
        Ok(Self::from_vec(Vec::decode(v)?))
    }
}
impl Decode for FormulaReport {
    fn decode(v: &Value) -> Result<Self> {
        let entries = Vec::<(FormulaId, FormulaDisposition)>::decode(v)?;
        let ids: Vec<_> = entries.iter().map(|p| p.0).collect();
        Ok(Self::try_new(ids, entries)?)
    }
}
macro_rules! newtype {
    ($t:ident) => {
        impl Decode for $t {
            fn decode(v: &Value) -> Result<Self> {
                Ok(Self(Decode::decode(v)?))
            }
        }
    };
}
macro_rules! object {
    ($t:ident($($f:ident),*)) => {impl Decode for $t {
        fn decode(v: &Value) -> Result<Self> { Ok(Self::new($(field(v,stringify!($f))?),*)) }
    }};
}
macro_rules! record {
    ($t:ident {$($f:ident),*}) => {impl Decode for $t {
        fn decode(v: &Value) -> Result<Self> { Ok(Self { $($f: field(v,stringify!($f))?),* }) }
    }};
}
macro_rules! variants {
    ($t:ident {$($tag:ident $(($inner:ident))? $({$($f:ident),*})?),*}) => {
        impl Decode for $t {
            fn decode(v: &Value) -> Result<Self> {
                let (name, payload) = if let Some(name) = v.as_str() {
                    (name, &Value::Null)
                } else {
                    let map = v.as_object().filter(|m| m.len()==1).ok_or("invalid IR variant")?;
                    let (name,v) = map.iter().next().unwrap();
                    (name.as_str(),v)
                };
                let _ = payload;
                Ok(match name {
                    $(stringify!($tag) => Self::$tag $(({let $inner = Decode::decode(payload)?; $inner}))?
                        $({ $($f: field(payload,stringify!($f))?),* })?,)*
                    _ => return Err(format!("unknown {} variant {name}", stringify!($t)).into()),
                })
            }
        }
    };
}
variants!(FormulaDisposition { Retained { occurrences }, Lost { reason } });
include!("generated.rs");

// The bridge supplies an already aligned translation, not an LLM reply. Use
// upstream's formula/outcome bookkeeping with the actual source and output.
impl Decode for TranslationParagraph {
    fn decode(v: &Value) -> Result<Self> {
        use babeldoc_pipeline_stages::translation::ordinary::{
            build_skipped_translation_outcome, build_translated_outcome,
        };
        let original: Vec<StylesAndFormulasParagraphContent> = field(v, "source_content")?;
        let content = field::<Vec<TranslationParagraphContent>>(v, "content")?;
        let translated = field::<bool>(v, "edited")?;
        let outcome = if translated {
            build_translated_outcome(&original, &content, TranslationPath::Ordinary)
        } else {
            build_skipped_translation_outcome(&original, SkipTranslationReason::SkipTranslationFlag)
        };
        Ok(Self::new(
            field(v, "id")?,
            field(v, "origin")?,
            field(v, "bounding_box")?,
            field(v, "style")?,
            content,
            if translated {
                field(v, "source_content")?
            } else {
                vec![]
            },
            field(v, "scope")?,
            field(v, "unicode")?,
            field(v, "vertical")?,
            field(v, "first_line_indent")?,
            field(v, "render_order")?,
            field(v, "ocr_state")?,
            field(v, "bg_rgb")?,
            outcome,
        ))
    }
}
fn check_index(index: &Value, pool: &Value, label: &str) -> Result<()> {
    let len = pool.as_array().ok_or("missing IR pool")?.len();
    if !usize::decode(index).is_ok_and(|i| i < len) {
        return Err(format!("invalid {label} reference").into());
    }
    Ok(())
}

/// Only follow containers that can carry references, never inline image bytes.
fn check_page_refs(v: &Value, page: &Value, doc: &Value) -> Result<()> {
    match v {
        Value::Array(items) => {
            for item in items {
                check_page_refs(item, page, doc)?;
            }
        }
        Value::Object(fields) => {
            for (name, value) in fields {
                match name.as_str() {
                    "style" if !value.is_null() => check_index(value, &page["styles"], "style")?,
                    "Formula" => check_index(&value["id"], &page["formulas"], "formula")?,
                    "graphic_state" => check_index(value, &doc["graphic_states"], "graphic state")?,
                    "clip" if !value.is_null() => check_index(value, &doc["clips"], "clip")?,
                    "ctm" => check_index(value, &doc["curve_ctms"], "curve CTM")?,
                    "fonts" => {
                        for id in value.as_array().ok_or("invalid font list")? {
                            check_index(id, &doc["fonts"], "font")?;
                        }
                    }
                    "payload" | "kind" => (),
                    _ => check_page_refs(value, page, doc)?,
                }
            }
        }
        _ => (),
    }
    Ok(())
}

/// Reject invalid pool references and cycles before the engine follows them.
pub fn validate(doc: &Value) -> Result<()> {
    let map = doc["page_objects"]
        .as_array()
        .filter(|a| !a.is_empty())
        .ok_or("missing the parser page map")?;
    let mut seen = std::collections::HashSet::new();
    for page in doc["pages"].as_array().ok_or("missing IR pages")? {
        let number: usize = field(page, "page_number")?;
        if !seen.insert(number) || map.get(number) != Some(&page["page_object_id"]) {
            return Err("invalid page identity".into());
        }
        check_page_refs(page, page, doc)?;
    }
    for state in doc["graphic_states"]
        .as_array()
        .ok_or("missing graphics states")?
    {
        let tail = &state["Chain"]["tail"];
        if !tail.is_null() {
            check_index(tail, &doc["graphic_ops"], "graphic op")?;
        }
    }
    for name in ["graphic_ops", "clips"] {
        for (i, entry) in doc[name]
            .as_array()
            .ok_or("missing IR pool")?
            .iter()
            .enumerate()
        {
            if let Some(parent) = field::<Option<usize>>(entry, "parent")?
                && parent >= i
            {
                return Err(format!("invalid {name} parent").into());
            }
        }
    }
    Ok(())
}
