// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

//! Rules about popups (`$popup`), which the engine doesn't know.
//!
//! Such a rule is about a page opening another one in a new tab or window:
//!
//! ```text
//! ||ads.example^$popup,domain=example.com
//! ```
//!
//! To the engine, that's a rule with an option it doesn't recognise, which it
//! drops. However, it's the same as a rule blocking `example.com` from
//! loading a document from `ads.example`. Thus, we turn those rules into such
//! `$document` rules and keep them in an engine of their own, which is asked
//! about what pages open rather than about what they request.

/// What a line needs to contain to be worth a closer look.
const NEEDLE: &str = "popu";

/// Whether this is a rule for requests, rather than a comment or a cosmetic
/// rule (which could contain something looking like options).
fn is_network_rule(line: &str) -> bool {
    !(line.starts_with('!')
        || line.starts_with('[')
        || line.contains("##")
        || line.contains("#@#")
        || line.contains("#?#")
        || line.contains("#$#")
        || line.contains("#%#"))
}

/// Turn a rule into one for the popup engine, if it's about popups.
fn convert(line: &str) -> Option<String> {
    let line = line.trim();
    if !is_network_rule(line) {
        return None;
    }
    let (pattern, options) = line.rsplit_once('$')?;

    let mut is_popup = false;
    let mut has_document = false;
    let mut kept = Vec::new();
    for option in options.split(',') {
        match option {
            // A popunder is a popup staying behind the page opening it.
            "popup" | "popunder" => is_popup = true,
            "doc" | "document" => {
                has_document = true;
                kept.push(option);
            }
            _ => kept.push(option),
        }
    }
    if !is_popup {
        return None;
    }
    if !has_document {
        kept.push("document");
    }
    Some(format!("{pattern}${}", kept.join(",")))
}

/// Get the rules of a filter list which are about popups, as rules blocking
/// the document a popup would load.
pub fn extract(list: &str) -> String {
    let mut out = String::new();
    if !list.contains(NEEDLE) {
        return out;
    }
    for line in list.lines() {
        if !line.contains(NEEDLE) {
            continue;
        }
        if let Some(rule) = convert(line) {
            out.push_str(&rule);
            out.push('\n');
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts() {
        assert_eq!(
            convert("||ads.example^$popup").as_deref(),
            Some("||ads.example^$document")
        );
        assert_eq!(
            convert("||ads.example^$popup,domain=example.com").as_deref(),
            Some("||ads.example^$domain=example.com,document")
        );
        assert_eq!(
            convert("||ads.example^$3p,popunder").as_deref(),
            Some("||ads.example^$3p,document")
        );
        assert_eq!(
            convert("@@||ok.example^$popup,doc").as_deref(),
            Some("@@||ok.example^$doc")
        );
        // The last $ starts the options, the others are part of a regex.
        assert_eq!(
            convert(r"/^https:\/\/[a-z]+\.com\/\?a=[a-z]+$/$popup,3p").as_deref(),
            Some(r"/^https:\/\/[a-z]+\.com\/\?a=[a-z]+$/$3p,document")
        );
    }

    #[test]
    fn leaves_others_alone() {
        assert_eq!(convert("||ads.example^"), None);
        assert_eq!(convert("||ads.example^$script,3p"), None);
        assert_eq!(convert("||ads.example/popup.js$script"), None);
        assert_eq!(convert("||popup.example^$document"), None);
        assert_eq!(convert("! ||ads.example^$popup"), None);
        assert_eq!(convert("example.com##a[href$=\"popup\"]"), None);
        assert_eq!(convert("example.com##+js(nowoif, $popup)"), None);
        assert_eq!(convert("example.com#@#.ad$popup"), None);
    }

    #[test]
    fn extracts() {
        let list = "||a.example^\n||b.example^$popup\r\n! $popup\n||c.example^$3p,popup\n";
        assert_eq!(
            extract(list),
            "||b.example^$document\n||c.example^$3p,document\n"
        );
        assert_eq!(extract("||a.example^\nexample.com##.ad\n"), "");
    }
}
