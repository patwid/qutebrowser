// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

//! The `!#if` directives of filter lists, which the engine takes for comments.
//!
//! uBlock Origin's lists use them a lot, to have rules for a certain browser
//! only, or as an alternative for blockers lacking some capability:
//!
//! ```text
//! !#if cap_html_filtering
//! example.com##^script:has-text(ads)
//! !#else
//! example.com##+js(remove-node-text, script, ads)
//! !#endif
//! ```
//!
//! Without handling them, we'd end up with the rules of both branches. This
//! follows what uBlock Origin does (`preparser` in its
//! `static-filtering-parser.js`).

use std::borrow::Cow;

/// What we are, in terms of what a token can stand for.
const ENVIRONMENT: [&str; 2] = ["ublock", "chromium"];

/// What a token of a condition stands for (`"false"`: never true).
fn token_meaning(token: &str) -> Option<&'static str> {
    Some(match token {
        "ext_ublock" => "ublock",
        "ext_ubol" => "ubol",
        "ext_devbuild" => "devbuild",
        "env_brave" => "brave",
        "env_chromium" | "adguard_ext_chromium" | "adguard_ext_opera" => "chromium",
        "env_edge" | "adguard_ext_edge" => "edge",
        "env_firefox" | "adguard_ext_firefox" => "firefox",
        "env_legacy" => "legacy",
        "env_mobile" => "mobile",
        "env_mv3" | "adguard_ext_chromium_mv3" => "mv3",
        "env_safari" => "safari",
        "cap_html_filtering" => "html_filtering",
        "cap_ipaddress" => "ipaddress",
        "adguard" => "adguard",
        "false"
        | "ext_abp"
        | "adguard_app_android"
        | "adguard_app_cli"
        | "adguard_app_ios"
        | "adguard_app_mac"
        | "adguard_app_windows"
        | "adguard_ext_android_cb"
        | "adguard_ext_safari" => "false",
        // A capability we never heard of is one we don't have.
        _ if token.starts_with("cap_") => "false",
        _ => return None,
    })
}

/// Evaluate a single (possibly negated) token, None if it's unknown.
fn evaluate_token(token: &str) -> Option<bool> {
    let (negated, token) = match token.strip_prefix('!') {
        Some(rest) => (true, rest),
        None => (false, token),
    };
    let meaning = token_meaning(token)?;
    Some(ENVIRONMENT.contains(&meaning) != negated)
}

/// Evaluate the condition of an `!#if`, None if we can't tell.
///
/// Like in uBlock Origin, there is no operator precedence: The tokens are
/// combined from left to right.
fn evaluate(expr: &str) -> Option<bool> {
    let expr = expr.trim();
    let expr = expr
        .strip_prefix('(')
        .and_then(|inner| inner.strip_suffix(')'))
        .unwrap_or(expr);

    let mut words = expr.split_whitespace();
    let mut result = evaluate_token(words.next()?)?;
    while let Some(operator) = words.next() {
        let state = evaluate_token(words.next()?)?;
        match operator {
            "||" => result = result || state,
            "&&" => result = result && state,
            _ => return None,
        }
    }
    Some(result)
}

/// An `!#if` we're inside of.
struct Block {
    /// Whether we could evaluate its condition. If not, we keep everything.
    known: bool,
    /// Whether the lines of the current branch are to be dropped.
    discard: bool,
}

/// Get the argument of a directive, if `line` is that directive.
fn directive<'a>(line: &'a str, name: &str) -> Option<&'a str> {
    let rest = line.strip_prefix("!#")?.strip_prefix(name)?;
    // "!#if" but not "!#iffy"
    let is_word_end = rest
        .chars()
        .next()
        .is_none_or(|c| !(c.is_ascii_alphanumeric() || c == '_'));
    is_word_end.then_some(rest)
}

/// Drop the lines of a filter list which aren't meant for us.
pub fn apply(list: &str) -> Cow<'_, str> {
    if !list.contains("!#if") {
        return Cow::Borrowed(list);
    }

    let mut out = String::with_capacity(list.len());
    let mut stack: Vec<Block> = Vec::new();
    for line in list.split_inclusive('\n') {
        let trimmed = line.trim_end();
        if let Some(expr) = directive(trimmed, "if") {
            let result = evaluate(expr);
            stack.push(Block {
                known: result.is_some(),
                discard: result == Some(false),
            });
        } else if directive(trimmed, "else").is_some() {
            if let Some(block) = stack.last_mut() {
                block.discard = !block.discard;
            }
        } else if directive(trimmed, "endif").is_some() {
            stack.pop();
        } else if !stack.iter().any(|block| block.known && block.discard) {
            out.push_str(line);
        }
    }
    Cow::Owned(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn conditions() {
        assert_eq!(evaluate("ext_ublock"), Some(true));
        assert_eq!(evaluate("env_chromium"), Some(true));
        assert_eq!(evaluate("!env_chromium"), Some(false));
        assert_eq!(evaluate("env_firefox"), Some(false));
        assert_eq!(evaluate("!env_mobile"), Some(true));
        assert_eq!(evaluate("cap_html_filtering"), Some(false));
        assert_eq!(evaluate("!cap_html_filtering"), Some(true));
        assert_eq!(evaluate("cap_something_new"), Some(false));
        assert_eq!(evaluate("false"), Some(false));
        assert_eq!(evaluate("!false"), Some(true));
        assert_eq!(evaluate("ext_abp"), Some(false));
        assert_eq!(evaluate("(ext_ublock || adguard)"), Some(true));
        assert_eq!(evaluate("env_firefox || env_chromium"), Some(true));
        assert_eq!(evaluate("env_chromium && env_mobile"), Some(false));
        assert_eq!(evaluate("env_chromium && !env_mobile"), Some(true));
        assert_eq!(evaluate("no_idea"), None);
        assert_eq!(evaluate("env_chromium && no_idea"), None);
        assert_eq!(evaluate("env_chromium ^ env_mobile"), None);
        assert_eq!(evaluate("env_chromium &&"), None);
        assert_eq!(evaluate(""), None);
    }

    #[test]
    fn without_directives() {
        let list = "||example.com^\n! a comment\n";
        assert!(matches!(apply(list), Cow::Borrowed(_)));
    }

    #[test]
    fn if_else() {
        let list = "a\n!#if env_firefox\nb\n!#else\nc\n!#endif\nd\n";
        assert_eq!(apply(list), "a\nc\nd\n");
        let list = "a\r\n!#if env_chromium\r\nb\r\n!#else\r\nc\r\n!#endif\r\nd";
        assert_eq!(apply(list), "a\r\nb\r\nd");
    }

    #[test]
    fn nested() {
        let list = "!#if env_chromium\na\n!#if env_mobile\nb\n!#else\nc\n!#endif\nd\n!#endif\n";
        assert_eq!(apply(list), "a\nc\nd\n");
        let list = "!#if env_mobile\na\n!#if env_chromium\nb\n!#else\nc\n!#endif\nd\n!#endif\ne\n";
        assert_eq!(apply(list), "e\n");
    }

    #[test]
    fn unknown_condition() {
        // Both branches are kept, like in uBlock Origin.
        let list = "!#if no_idea\na\n!#else\nb\n!#endif\n";
        assert_eq!(apply(list), "a\nb\n");
    }

    #[test]
    fn unbalanced() {
        assert_eq!(apply("!#else\na\n!#endif\nb\n!#if false\nc\n"), "a\nb\n");
        assert_eq!(apply("!#iffy\n!#if false\na\n"), "!#iffy\n");
    }
}
