// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

//! WORKAROUND for the engine mangling regexes in procedural cosmetic rules.
//!
//! The engine finds the operators of a rule like
//! `example.com##.post:has-text(/^\s*Ad\d+/)` by parsing it as CSS, and gives
//! us their arguments the way CSS would write them: A backslash followed by a
//! letter or digit is an escape sequence there, so `\s` turns into `s` and
//! `\d` into `\d ` (with a space).
//!
//! An escaped backslash survives, though. Thus, we double those backslashes
//! before the engine gets to see a list (`protect`), and undo that for the
//! arguments it returns (`restore`).

use std::borrow::Cow;

/// The operators with an argument which can be (or contain) a regex.
const OPERATORS: [&str; 9] = [
    ":has-text(",
    ":-abp-contains(",
    ":contains(",
    ":matches-attr(",
    ":matches-css(",
    ":matches-css-before(",
    ":matches-css-after(",
    ":matches-path(",
    ":xpath(",
];

/// Whether the engine takes a backslash followed by this for an escape
/// sequence it rewrites.
fn is_mangled(c: char) -> bool {
    c.is_ascii_alphanumeric()
}

/// Get the length of an operator's argument, which starts at the beginning of
/// `text` and ends at the closing parenthesis matching the operator's.
fn argument_len(text: &str) -> Option<usize> {
    let mut depth = 0;
    let mut chars = text.char_indices();
    while let Some((index, c)) = chars.next() {
        match c {
            '\\' => {
                chars.next();
            }
            '(' => depth += 1,
            ')' if depth == 0 => return Some(index),
            ')' => depth -= 1,
            _ => {}
        }
    }
    None
}

fn protect_argument(arg: &str, out: &mut String) {
    let mut chars = arg.chars();
    while let Some(c) = chars.next() {
        out.push(c);
        if c != '\\' {
            continue;
        }
        match chars.next() {
            // An escaped backslash: Double both, to tell it apart from a
            // backslash we doubled when restoring.
            Some('\\') => out.push_str("\\\\\\"),
            Some(next) if is_mangled(next) => {
                out.push('\\');
                out.push(next);
            }
            Some(next) => out.push(next),
            None => {}
        }
    }
}

fn protect_line(line: &str, out: &mut String) {
    let mut rest = line;
    loop {
        let found = OPERATORS
            .iter()
            .filter_map(|op| rest.find(op).map(|index| index + op.len()))
            .min();
        let Some(start) = found else { break };
        let Some(len) = argument_len(&rest[start..]) else {
            break;
        };
        out.push_str(&rest[..start]);
        protect_argument(&rest[start..start + len], out);
        rest = &rest[start + len..];
    }
    out.push_str(rest);
}

/// Prepare the text of a filter list for the engine.
pub fn protect(list: &str) -> Cow<'_, str> {
    if !list.contains('\\') {
        return Cow::Borrowed(list);
    }

    let mut out = String::with_capacity(list.len() + 64);
    for line in list.split_inclusive('\n') {
        // Scriptlets get their arguments unharmed, but could well contain
        // something looking like an operator.
        let cosmetic = line.contains('#') && !line.contains("#+js(");
        if cosmetic && line.contains('\\') && OPERATORS.iter().any(|op| line.contains(op)) {
            protect_line(line, &mut out);
        } else {
            out.push_str(line);
        }
    }
    Cow::Owned(out)
}

/// Get the argument of an operator as it was written in the filter list.
pub fn restore(arg: &str) -> String {
    let mut out = String::with_capacity(arg.len());
    let mut rest = arg;
    while let Some(index) = rest.find("\\\\") {
        out.push_str(&rest[..index]);
        rest = &rest[index + 2..];
        if rest.starts_with("\\\\") {
            // Was an escaped backslash
            out.push_str("\\\\");
            rest = &rest[2..];
        } else if rest.starts_with(is_mangled) {
            out.push('\\');
        } else {
            out.push_str("\\\\");
        }
    }
    out.push_str(rest);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn protects_operator_arguments_only() {
        let cases = [
            // Nothing to do
            ("||example.com^$script", "||example.com^$script"),
            (r"example.com##.a\:b", r"example.com##.a\:b"),
            (r"/ads\d+\.js/$script", r"/ads\d+\.js/$script"),
            (
                r"example.com##+js(rmnt, script, /:has-text(\d)/)",
                r"example.com##+js(rmnt, script, /:has-text(\d)/)",
            ),
            // Escapes the engine keeps are left alone
            (
                r"example.com##.a:has-text(/a\.b\/c\(d/)",
                r"example.com##.a:has-text(/a\.b\/c\(d/)",
            ),
            (
                r"example.com##.a:has-text(/^\s*Ad\d+$/)",
                r"example.com##.a:has-text(/^\\s*Ad\\d+$/)",
            ),
            // Only inside of the arguments, and for all of them
            (
                r"a.com##.\31 x:has-text(/\w/):upward(2) .\32 y:matches-path(/\d\)/)",
                r"a.com##.\31 x:has-text(/\\w/):upward(2) .\32 y:matches-path(/\\d\)/)",
            ),
            (
                r#"a.com##a:matches-attr(href="/[-\w]{2,}/")"#,
                r#"a.com##a:matches-attr(href="/[-\\w]{2,}/")"#,
            ),
            (
                r"a.com##a:matches-css-before(content: /(\s|x)\S/)",
                r"a.com##a:matches-css-before(content: /(\\s|x)\\S/)",
            ),
            (r"a.com##a:has-text(/a\\b/)", r"a.com##a:has-text(/a\\\\b/)"),
            // Unbalanced
            (r"a.com##a:has-text(/\d/", r"a.com##a:has-text(/\d/"),
        ];
        for (input, expected) in cases {
            assert_eq!(protect(input), expected, "{input}");
        }
    }

    #[test]
    fn protects_every_line() {
        let list = "a.com##a:has-text(/\\d/)\r\n! comment \\d\nb.com##b:xpath(//a[\"\\w\"])";
        let expected =
            "a.com##a:has-text(/\\\\d/)\r\n! comment \\d\nb.com##b:xpath(//a[\"\\\\w\"])";
        assert_eq!(protect(list), expected);
    }

    #[test]
    fn restores() {
        let cases = [
            ("Sponsored", "Sponsored"),
            (r"/^\\s*Ad\\d+$/", r"/^\s*Ad\d+$/"),
            (r"/a\.b\/c/", r"/a\.b\/c/"),
            // An escaped backslash, as protected above
            (r"/a\\\\b/", r"/a\\b/"),
            (r"/a\\\\\\d/", r"/a\\\d/"),
            (r"a\\", r"a\\"),
        ];
        for (input, expected) in cases {
            assert_eq!(restore(input), expected, "{input}");
        }
    }

    #[test]
    fn round_trip() {
        // What CSS makes of a protected argument is what we restore.
        for arg in [r"/^\s*Ad\d+\w\.\D\b$/", r"/a\\b/", r"/a\\\d/", r"a\,b"] {
            let rule = format!("a.com##a:has-text({arg})");
            let protected = protect(&rule);
            let (_, protected_arg) = protected.split_once("has-text(").unwrap();
            assert_eq!(restore(protected_arg.strip_suffix(')').unwrap()), arg);
        }
    }
}
