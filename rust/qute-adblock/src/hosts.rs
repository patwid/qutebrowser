// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

//! Lists in the format of a hosts file, which the engine would need to be
//! told about for the whole list:
//!
//! ```text
//! 127.0.0.1 ads.example
//! 0.0.0.0 tracker.example other.example # a comment
//! ```
//!
//! As a rule, such a line would hardly ever match anything. We turn it into
//! `||ads.example^` instead, so that those lists (or even those lines in a
//! list of rules) do what they are meant to.

use std::borrow::Cow;

/// What a line of a hosts file blocking something starts with.
const ADDRESSES: [&str; 4] = ["0.0.0.0", "127.0.0.1", "::", "::1"];

/// Names which are in hosts files for other reasons than blocking them.
const LOCAL_NAMES: [&str; 9] = [
    "localhost",
    "localhost.localdomain",
    "local",
    "broadcasthost",
    "ip6-localhost",
    "ip6-loopback",
    "ip6-allnodes",
    "ip6-allrouters",
    "0.0.0.0",
];

fn is_hostname(name: &str) -> bool {
    !name.is_empty()
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_'))
}

/// Add the rules for a line of a hosts file to `out`, if it is one.
fn convert_line(line: &str, out: &mut String) -> bool {
    let content = line.split('#').next().unwrap_or_default();
    let mut words = content.split_whitespace();
    if !words.next().is_some_and(|word| ADDRESSES.contains(&word)) {
        return false;
    }
    let names: Vec<&str> = words.collect();
    if names.is_empty() || !names.iter().all(|name| is_hostname(name)) {
        return false;
    }

    for name in names {
        if !LOCAL_NAMES.contains(&name.to_ascii_lowercase().as_str()) {
            out.push_str("||");
            out.push_str(name);
            out.push_str("^\n");
        }
    }
    true
}

/// Turn the lines of a filter list which are from a hosts file into rules.
pub fn convert(list: &str) -> Cow<'_, str> {
    let is_candidate = |line: &str| {
        let line = line.trim_start();
        line.starts_with("0.0.0.0") || line.starts_with("127.0.0.1") || line.starts_with("::")
    };
    if !list.lines().any(is_candidate) {
        return Cow::Borrowed(list);
    }

    let mut out = String::with_capacity(list.len() + list.len() / 8);
    for line in list.split_inclusive('\n') {
        if !(is_candidate(line) && convert_line(line, &mut out)) {
            out.push_str(line);
        }
    }
    Cow::Owned(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts() {
        let list = "# A hosts file\n\
                    127.0.0.1 localhost\n\
                    ::1 ip6-localhost ip6-loopback\n\
                    127.0.0.1 ads.example\n\
                    0.0.0.0\ttracker.example other.example # both\r\n\
                    :: v6.example\n\
                    0.0.0.0 0.0.0.0\n";
        assert_eq!(
            convert(list),
            "# A hosts file\n\
             ||ads.example^\n\
             ||tracker.example^\n\
             ||other.example^\n\
             ||v6.example^\n"
        );
    }

    #[test]
    fn leaves_rules_alone() {
        let list = "||ads.example^\n127.0.0.1##.ad\n0.0.0.0.example.com^\n127.0.0.1$script\n\
                    127.0.0.1 ads.example/path\n";
        assert_eq!(convert(list), list);
        assert!(matches!(convert("||ads.example^\n"), Cow::Borrowed(_)));
    }
}
