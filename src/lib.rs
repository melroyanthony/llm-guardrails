mod bias_scorer;
mod injection_detector;
mod output_validator;
mod pii_redactor;
#[cfg(feature = "python")]
mod pybatch;

pub use bias_scorer::{bias_score, bias_score_batch};
pub use injection_detector::{
    injection_analyse, injection_analyse_batch, injection_candidate_score,
    injection_candidate_score_batch, injection_score, injection_score_batch,
};
pub use output_validator::{validate_output, validate_output_batch};
pub use pii_redactor::{pii_restore, pii_restore_batch, redact_text, redact_text_batch};

#[cfg(feature = "python")]
use pyo3::prelude::*;

#[cfg(feature = "python")]
#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pii_redactor::pii_redact, m)?)?;
    m.add_function(wrap_pyfunction!(pii_redactor::pii_redact_batch, m)?)?;
    m.add_function(wrap_pyfunction!(pii_redactor::pii_restore_py, m)?)?;
    m.add_function(wrap_pyfunction!(pii_redactor::pii_restore_batch_py, m)?)?;
    m.add_function(wrap_pyfunction!(injection_detector::injection_score_py, m)?)?;
    m.add_function(wrap_pyfunction!(
        injection_detector::injection_score_batch_py,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(
        injection_detector::injection_candidate_score_py,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(
        injection_detector::injection_candidate_score_batch_py,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(
        injection_detector::injection_analyse_py,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(
        injection_detector::injection_analyse_batch_py,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(
        injection_detector::injection_list_rules,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(bias_scorer::bias_score_py, m)?)?;
    m.add_function(wrap_pyfunction!(bias_scorer::bias_score_batch_py, m)?)?;
    m.add_function(wrap_pyfunction!(output_validator::output_validate, m)?)?;
    m.add_function(wrap_pyfunction!(
        output_validator::output_validate_batch,
        m
    )?)?;
    Ok(())
}
