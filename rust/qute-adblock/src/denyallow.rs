// SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
//
// SPDX-License-Identifier: GPL-3.0-or-later

//! Rules with the `denyallow` option, which the engine doesn't know.
//!
//! uBlock Origin's lists use it to block everything a site loads from
//! elsewhere, other than from a couple of hosts it needs:
//!
//! ```text
//! *$script,3p,denyallow=cdn.example|captcha.example,domain=example.com
//! ```
//!
//! The engine drops such a rule. We turn it into a rule without the option,
//! and an exception with the same options for every host:
//!
//! ```text
//! *$script,3p,domain=example.com
//! @@||cdn.example^$script,3p,domain=example.com
//! @@||captcha.example^$script,3p,domain=example.com
//! ```
//!
//! This is not quite the same: The exceptions also apply to what another rule
//! would block from those hosts (for the same site and kind of request). That
//! beats not having the rule at all, though.
//!
//! Only rules about any URL are handled (which is all but a few). For others
//! the exceptions would cover much more than the rule, and for a rule which is
//! an exception itself there is no way to express this.

use std::borrow::Cow;

const OPTION: &str = "denyallow=";

/// Get the rules to use instead of the given one, if it uses `denyallow`.
fn expand_rule(line: &str, out: &mut String) -> bool {
    let rule = line.trim();
    if rule.starts_with('!') || rule.contains('#') {
        // A comment or a cosmetic rule
        return false;
    }
    let Some((pattern, options)) = rule.rsplit_once('$') else {
        return false;
    };
    if !(pattern.is_empty() || pattern == "*") {
        return false;
    }

    let mut hosts = None;
    let mut block_options = Vec::new();
    let mut exception_options = Vec::new();
    for option in options.split(',') {
        if let Some(value) = option.strip_prefix(OPTION) {
            hosts = Some(value);
            continue;
        }
        block_options.push(option);
        // An exception doesn't need to be important to apply to our own
        // rule, and "badfilter" is about the rule we block with.
        if option != "important" && option != "badfilter" {
            exception_options.push(option);
        }
    }
    let Some(hosts) = hosts else {
        return false;
    };
    // "~host" isn't something uBlock Origin supports here either.
    let valid_host = |host: &str| {
        !host.is_empty()
            && host
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_'))
    };
    if block_options.is_empty() || !hosts.split('|').all(valid_host) {
        return false;
    }

    out.push_str("*$");
    out.push_str(&block_options.join(","));
    out.push('\n');
    if !block_options.contains(&"badfilter") {
        let exception_options = exception_options.join(",");
        for host in hosts.split('|') {
            out.push_str("@@||");
            out.push_str(host);
            out.push_str("^$");
            out.push_str(&exception_options);
            out.push('\n');
        }
    }
    true
}

/// Replace the rules of a filter list using `denyallow`.
pub fn expand(list: &str) -> Cow<'_, str> {
    if !list.contains(OPTION) {
        return Cow::Borrowed(list);
    }

    let mut out = String::with_capacity(list.len() + 4096);
    for line in list.split_inclusive('\n') {
        if !(line.contains(OPTION) && expand_rule(line, &mut out)) {
            out.push_str(line);
        }
    }
    Cow::Owned(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn expanded(rule: &str) -> Option<String> {
        let mut out = String::new();
        expand_rule(rule, &mut out).then_some(out)
    }

    #[test]
    fn expands() {
        assert_eq!(
            expanded("*$script,3p,denyallow=cdn.example|captcha.example,domain=example.com")
                .as_deref(),
            Some(
                "*$script,3p,domain=example.com\n\
                 @@||cdn.example^$script,3p,domain=example.com\n\
                 @@||captcha.example^$script,3p,domain=example.com\n"
            )
        );
        assert_eq!(
            expanded("$frame,denyallow=a.example,from=example.com,important").as_deref(),
            Some(
                "*$frame,from=example.com,important\n\
                 @@||a.example^$frame,from=example.com\n"
            )
        );
    }

    #[test]
    fn badfilter() {
        // Only disables the rule we block with. The exceptions of that rule
        // staying around doesn't block more than before.
        assert_eq!(
            expanded("*$script,denyallow=a.example,domain=example.com,badfilter").as_deref(),
            Some("*$script,domain=example.com,badfilter\n")
        );
    }

    #[test]
    fn leaves_others_alone() {
        assert_eq!(expanded("||ads.example^$script,3p"), None);
        // An exception
        assert_eq!(
            expanded("@@*$script,denyallow=a.example,domain=b.example"),
            None
        );
        // Not about any URL
        assert_eq!(
            expanded("/ads/$script,denyallow=a.example,domain=b.example"),
            None
        );
        assert_eq!(expanded("||x.example^$denyallow=a.example"), None);
        // Nothing left to say what to block
        assert_eq!(expanded("*$denyallow=a.example"), None);
        assert_eq!(expanded("*$script,denyallow=,domain=b.example"), None);
        assert_eq!(
            expanded("*$script,denyallow=~a.example,domain=b.example"),
            None
        );
        assert_eq!(
            expanded("! *$script,denyallow=a.example,domain=b.example"),
            None
        );
        assert_eq!(
            expanded("b.example##+js(x, $script,denyallow=a.example)"),
            None
        );
    }

    #[test]
    fn whole_list() {
        let list = "||a.example^\r\n*$xhr,denyallow=b.example,domain=c.example\r\n||d.example^";
        assert_eq!(
            expand(list),
            "||a.example^\r\n*$xhr,domain=c.example\n@@||b.example^$xhr,domain=c.example\n||d.example^"
        );
        assert!(matches!(expand("||a.example^\n"), Cow::Borrowed(_)));
    }
}
