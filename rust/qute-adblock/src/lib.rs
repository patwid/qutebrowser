// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

//! Python bindings for Brave's adblock engine (the `adblock` crate).
//!
//! Only what qutebrowser's `components/braveadblock.py` needs is exposed. All
//! objects are bound to the thread they were created on.

mod denyallow;
mod directives;
mod escapes;
mod hosts;
mod popups;

use std::collections::HashSet;

use adblock::lists::{FilterSet as AdblockFilterSet, ParseOptions};
use adblock::request::Request;
use adblock::resources::{PermissionMask, Resource};
use adblock::Engine as AdblockEngine;
use pyo3::create_exception;
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

create_exception!(
    qute_adblock._native,
    DeserializationError,
    PyException,
    "Serialized engine data could not be read."
);

/// The permission a filter list needs for its rules to use trusted scriptlets.
const TRUSTED: PermissionMask = PermissionMask::from_bits(1);

/// A set of filter lists to build an `Engine` from.
///
/// With `debug`, the engine keeps the text of the rules, so that
/// `BlockerResult.filter` and `BlockerResult.exception` contain it.
#[pyclass(unsendable)]
struct FilterSet {
    inner: AdblockFilterSet,
    /// The rules about popups, see `popups`.
    popups: AdblockFilterSet,
}

#[pymethods]
impl FilterSet {
    #[new]
    #[pyo3(signature = (debug = false))]
    fn new(debug: bool) -> Self {
        Self {
            inner: AdblockFilterSet::new(debug),
            popups: AdblockFilterSet::new(debug),
        }
    }

    /// Add the text of a filter list. Rules which can't be parsed are ignored.
    /// `!#if` directives are evaluated the way uBlock Origin on Chromium would.
    /// Rules using `denyallow` or `popup` and lines of a hosts file are turned
    /// into what the engine knows.
    ///
    /// The rules of a `trusted` list can use resources passed to
    /// `Engine.use_resources` with a non-zero `permission`.
    #[pyo3(signature = (text, *, trusted = false))]
    fn add_filter_list(&mut self, text: String, trusted: bool) {
        let mut options = ParseOptions::default();
        if trusted {
            options.permissions = TRUSTED;
        }
        let text = directives::apply(&text);
        let text = hosts::convert(&text);
        let text = denyallow::expand(&text);
        let popups = popups::extract(&text);
        if !popups.is_empty() {
            self.popups.add_filter_list(popups, options);
        }
        self.inner
            .add_filter_list(escapes::protect(&text).into_owned(), options);
    }
}

/// The outcome of checking a network request.
#[pyclass(get_all, frozen)]
struct BlockerResult {
    /// Whether the request should be blocked.
    blocked: bool,
    /// The blocking rule which matched, if any (`"<unknown>"` without debug).
    filter: Option<String>,
    /// The exception rule which matched, if any.
    exception: Option<String>,
    /// A `data:` URL to load instead of the request, if any. This doesn't
    /// imply that the request should be blocked.
    redirect: Option<String>,
    /// The URL to request instead (with query parameters removed), if any.
    rewritten_url: Option<String>,
}

/// The cosmetic rules applying to a page.
#[pyclass(get_all, frozen)]
struct UrlSpecificResources {
    /// CSS selectors of elements to hide.
    hide_selectors: HashSet<String>,
    /// Procedural filters and filters with an action, each as JSON.
    procedural_actions: HashSet<String>,
    /// To be passed to `Engine.hidden_class_id_selectors`.
    exceptions: HashSet<String>,
    /// JavaScript to run in the page before its own scripts.
    injected_script: String,
    /// Whether generic rules are disabled on the page.
    generichide: bool,
}

/// The adblock engine.
#[pyclass(unsendable)]
struct Engine {
    inner: AdblockEngine,
    /// What to ask about popups, see `popups`.
    popups: AdblockEngine,
}

/// What serialized data starts with, followed by the length of the data of
/// the main engine (8 bytes, little endian), that data, and the data of the
/// engine for popups.
const SERIALIZED_MAGIC: &[u8] = b"qute-adblock-2\n";

/// What to show for a matching rule when the engine doesn't know its text.
const UNKNOWN_RULE: &str = "<unknown>";

/// Undo `escapes::protect` for a procedural rule (as JSON) of the engine.
fn restore_escapes(rule: &str) -> String {
    if !rule.contains("\\\\") {
        // No doubled backslash (which is escaped once more in JSON).
        return rule.to_owned();
    }
    let Ok(mut parsed) = serde_json::from_str::<serde_json::Value>(rule) else {
        return rule.to_owned();
    };
    let steps = parsed
        .get_mut("selector")
        .and_then(|selector| selector.as_array_mut());
    for step in steps.into_iter().flatten() {
        if step["type"] == "css-selector" {
            continue;
        }
        if let Some(arg) = step["arg"].as_str() {
            step["arg"] = escapes::restore(arg).into();
        }
    }
    parsed.to_string()
}

#[pymethods]
impl Engine {
    #[new]
    fn new(filter_set: &FilterSet) -> Self {
        Self {
            inner: AdblockEngine::new_with_filter_set(filter_set.inner.clone()),
            popups: AdblockEngine::new_with_filter_set(filter_set.popups.clone()),
        }
    }

    /// Check whether the page at `opener_url` may open `url` in a new tab or
    /// window, according to the `$popup` rules.
    ///
    /// Raises ValueError if `url` can't be parsed.
    fn is_popup_blocked(&self, url: &str, opener_url: &str) -> PyResult<bool> {
        let request = Request::new(url, opener_url, "document", "")
            .map_err(|err| PyValueError::new_err(err.to_string()))?;
        Ok(self.popups.check_network_request(&request).should_block())
    }

    /// Check a request for `url` made by the page at `source_url`.
    ///
    /// `request_type` is one of the types used in filter lists (`script`,
    /// `image`, ...). Raises ValueError if `url` can't be parsed.
    fn check_network_request(
        &self,
        url: &str,
        source_url: &str,
        request_type: &str,
    ) -> PyResult<BlockerResult> {
        let request = Request::new(url, source_url, request_type, "")
            .map_err(|err| PyValueError::new_err(err.to_string()))?;
        let result = self.inner.check_network_request(&request);
        Ok(BlockerResult {
            blocked: result.should_block(),
            filter: result
                .filter
                .map(|info| info.raw_line.unwrap_or_else(|| UNKNOWN_RULE.to_owned())),
            exception: result
                .exception
                .map(|info| info.raw_line.unwrap_or_else(|| UNKNOWN_RULE.to_owned())),
            redirect: result.redirect,
            rewritten_url: result.rewritten_url,
        })
    }

    /// Get the Content-Security-Policy directives to add to a response, if any.
    fn csp_directives(
        &self,
        url: &str,
        source_url: &str,
        request_type: &str,
    ) -> PyResult<Option<String>> {
        let request = Request::new(url, source_url, request_type, "")
            .map_err(|err| PyValueError::new_err(err.to_string()))?;
        Ok(self.inner.get_csp_directives(&request))
    }

    /// Get the cosmetic rules for the page at `url`.
    fn url_cosmetic_resources(&self, url: &str) -> UrlSpecificResources {
        let resources = self.inner.url_cosmetic_resources(url);
        UrlSpecificResources {
            hide_selectors: resources.hide_selectors,
            procedural_actions: resources
                .procedural_actions
                .iter()
                .map(|rule| restore_escapes(rule))
                .collect(),
            exceptions: resources.exceptions,
            injected_script: resources.injected_script,
            generichide: resources.generichide,
        }
    }

    /// Get the selectors to hide for the given classes and IDs of a page.
    fn hidden_class_id_selectors(
        &self,
        classes: Vec<String>,
        ids: Vec<String>,
        exceptions: HashSet<String>,
    ) -> Vec<String> {
        self.inner
            .hidden_class_id_selectors(classes, ids, &exceptions)
    }

    /// Set the resources for `$redirect` rules and scriptlets.
    ///
    /// `resources` is a JSON list of objects with `name`, `aliases`, `kind`,
    /// `content` (base64) and optionally `dependencies` and `permission`. They
    /// are not part of the serialized data. Raises ValueError for invalid JSON.
    fn use_resources(&mut self, resources: &str) -> PyResult<()> {
        let resources: Vec<Resource> = serde_json::from_str(resources)
            .map_err(|err| PyValueError::new_err(err.to_string()))?;
        self.inner.use_resources(resources);
        Ok(())
    }

    /// Get the filters as bytes, to load them faster the next time.
    fn serialize<'py>(&self, py: Python<'py>) -> Bound<'py, PyBytes> {
        let inner = self.inner.serialize();
        let popups = self.popups.serialize();
        let mut data = Vec::with_capacity(SERIALIZED_MAGIC.len() + 8 + inner.len() + popups.len());
        data.extend_from_slice(SERIALIZED_MAGIC);
        data.extend_from_slice(&(inner.len() as u64).to_le_bytes());
        data.extend_from_slice(&inner);
        data.extend_from_slice(&popups);
        PyBytes::new(py, &data)
    }

    /// Replace the filters by what `serialize` returned earlier.
    ///
    /// Raises DeserializationError if the data is corrupt, or from another
    /// version of the engine. The filters are left as they were then.
    fn deserialize(&mut self, data: &[u8]) -> PyResult<()> {
        let invalid = || DeserializationError::new_err("unknown format");
        let rest = data.strip_prefix(SERIALIZED_MAGIC).ok_or_else(invalid)?;
        let (len, rest) = rest.split_first_chunk::<8>().ok_or_else(invalid)?;
        let len = usize::try_from(u64::from_le_bytes(*len)).map_err(|_| invalid())?;
        if len > rest.len() {
            return Err(invalid());
        }
        let (inner, popups) = rest.split_at(len);

        // Into a new engine first, so that we don't end up with half of it.
        let mut new_popups = AdblockEngine::default();
        new_popups
            .deserialize(popups)
            .map_err(|err| DeserializationError::new_err(err.to_string()))?;
        self.inner
            .deserialize(inner)
            .map_err(|err| DeserializationError::new_err(err.to_string()))?;
        self.popups = new_popups;
        Ok(())
    }
}

/// Get the paths of the lists a filter list wants to be part of it.
///
/// Those are given with `!#include` directives, relative to where the list
/// itself is from. Ones inside of an `!#if` which isn't for us are left out.
#[pyfunction]
fn includes(text: &str) -> Vec<String> {
    directives::apply(text)
        .lines()
        .filter_map(|line| line.trim().strip_prefix("!#include "))
        .filter_map(|rest| rest.split_whitespace().next())
        .map(str::to_owned)
        .collect()
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("__version__", env!("CARGO_PKG_VERSION"))?;
    module.add(
        "DeserializationError",
        module.py().get_type::<DeserializationError>(),
    )?;
    module.add_function(wrap_pyfunction!(includes, module)?)?;
    module.add_class::<FilterSet>()?;
    module.add_class::<Engine>()?;
    module.add_class::<BlockerResult>()?;
    module.add_class::<UrlSpecificResources>()?;
    Ok(())
}
