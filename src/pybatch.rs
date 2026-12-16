//! Copy Python sequences into owned Rust values before `Python::detach`.

use std::collections::HashMap;

use pyo3::exceptions::PyTypeError;
use pyo3::prelude::*;
use pyo3::types::{PySequence, PySequenceMethods, PyString};

pub fn extract_text_batch(value: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    extract_sequence(value, "texts", "a sequence of str", |item| {
        item.extract::<String>()
    })
}

pub fn extract_mapping_batch(value: &Bound<'_, PyAny>) -> PyResult<Vec<HashMap<String, String>>> {
    extract_sequence(value, "mappings", "a sequence of dict", |item| {
        item.extract::<HashMap<String, String>>()
    })
}

fn extract_sequence<T>(
    value: &Bound<'_, PyAny>,
    name: &str,
    expected: &str,
    extract_item: impl Fn(&Bound<'_, PyAny>) -> PyResult<T>,
) -> PyResult<Vec<T>> {
    if value.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err(format!(
            "{name} must be {expected}, not str"
        )));
    }
    let seq = value
        .cast::<PySequence>()
        .map_err(|_| PyTypeError::new_err(format!("{name} must be {expected}")))?;
    let len = seq.len()?;
    let mut items = Vec::with_capacity(len);
    for index in 0..len {
        let item = seq.get_item(index)?;
        match extract_item(&item) {
            Ok(owned) => items.push(owned),
            Err(_) => {
                return Err(PyTypeError::new_err(format!(
                    "{name}[{index}] must be {}",
                    item_kind(name)
                )));
            }
        }
    }
    Ok(items)
}

fn item_kind(name: &str) -> &'static str {
    if name == "mappings" {
        "a dict of str"
    } else {
        "str"
    }
}
