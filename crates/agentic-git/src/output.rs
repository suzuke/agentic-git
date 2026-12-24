//! Presentation only. Never use terminal preferences to select data or grant access.
use std::io::{self, IsTerminal};

fn compact(terminal: bool, preference: Option<&str>) -> bool {
    match preference {
        Some("full") => false,
        Some("compact") => true,
        _ => terminal,
    }
}

pub(crate) fn stdout() -> bool {
    compact(
        io::stdout().is_terminal(),
        std::env::var("AGENTIC_GIT_OUTPUT").ok().as_deref(),
    )
}

pub(crate) fn stderr() -> bool {
    compact(
        io::stderr().is_terminal(),
        std::env::var("AGENTIC_GIT_OUTPUT").ok().as_deref(),
    )
}

// Only an explicit request opts a managed Git process into operator
// diagnostics. A pipe is the normal way an agent receives tool results.
pub(crate) fn full_diagnostics() -> bool {
    std::env::var("AGENTIC_GIT_OUTPUT").as_deref() == Ok("full")
}

pub(crate) fn chinese() -> bool {
    ["AGENTIC_GIT_LANG", "LC_ALL", "LC_MESSAGES", "LANG"]
        .into_iter()
        .filter_map(|key| std::env::var(key).ok().filter(|s| !s.is_empty()))
        .next()
        .is_some_and(|s| s.starts_with("zh_") || s.starts_with("zh-") || s == "zh")
}

pub(crate) fn text<'a>(en: &'a str, zh: &'a str) -> &'a str {
    if chinese() {
        zh
    } else {
        en
    }
}

// A branch, path or Git diagnostic must not add fake output lines or terminal escapes.
pub(crate) fn inline(value: &str) -> String {
    let mut out = String::new();
    for ch in value.chars() {
        if ch.is_control() || matches!(ch, '\u{2028}'..='\u{202e}' | '\u{2066}'..='\u{2069}') {
            out.extend(ch.escape_default());
        } else {
            out.push(ch);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn terminal_defaults_and_explicit_overrides() {
        for terminal in [true, false] {
            assert_eq!(compact(terminal, None), terminal);
            assert_eq!(compact(terminal, Some("other")), terminal);
            assert!(!compact(terminal, Some("full")));
            assert!(compact(terminal, Some("compact")));
        }
    }

    #[test]
    fn untrusted_text_fits_on_one_line() {
        assert_eq!(inline("草稿\n\x1b[2J\r"), r"草稿\n\u{1b}[2J\r");
        assert_eq!(inline("demo/playground"), "demo/playground");
    }
}
