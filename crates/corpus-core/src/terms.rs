//! Search terms for the full-text list: every word, cut into identifier parts, plus the whole word.
//!
//! A port of the bake-off's `terms` (`bakeoff/score.py`), whose BM25 the bake-off measured, so the engine's
//! full-text list ranks as measured. Chunks and queries go through the same function: an index and a query cut
//! differently miss each other.

use std::sync::LazyLock;

use regex::Regex;

/// Python's `\w+`: runs of letters, numbers and underscores.
static WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{L}\p{N}_]+").expect("valid word pattern"));
/// Python's `\d`: one decimal digit of any script.
static DECIMAL: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\p{Nd}$").expect("valid digit pattern"));

/// The terms of `text`, in order and with repeats: each word's identifier parts (`getUserName` gives get, user and
/// name), then the whole word, both lowercased. The whole word is left out when it is its own only part.
pub fn terms(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for word in WORD.find_iter(text) {
        let word = word.as_str();
        let parts: Vec<String> = word.split('_').flat_map(parts).collect();
        let whole = word.to_lowercase();
        let only_part = parts.len() == 1 && parts[0] == whole;
        out.extend(parts);
        if !only_part {
            out.push(whole);
        }
    }
    out
}

/// The parts Python's `[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+` finds in one piece of a word, lowercased:
/// ASCII letter runs cut where the case changes, an acronym before a capitalised word losing its last capital to it
/// (`HTTPError` gives http and error), and decimal digit runs. Other characters belong to no part.
fn parts(piece: &str) -> Vec<String> {
    let chars: Vec<char> = piece.chars().collect();
    let lower_run = |mut i: usize| {
        while chars.get(i).is_some_and(char::is_ascii_lowercase) {
            i += 1;
        }
        i
    };
    let mut out = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        let start = i;
        if chars[i].is_ascii_uppercase() {
            let mut capitals = i;
            while chars.get(capitals).is_some_and(char::is_ascii_uppercase) {
                capitals += 1;
            }
            let then_lower = chars.get(capitals).is_some_and(char::is_ascii_lowercase);
            i = match (capitals - start, then_lower) {
                (2.., true) => capitals - 1,
                (1, true) => lower_run(capitals),
                _ => capitals,
            };
        } else if chars[i].is_ascii_lowercase() {
            i = lower_run(i);
        } else if is_decimal(chars[i]) {
            while chars.get(i).is_some_and(|&c| is_decimal(c)) {
                i += 1;
            }
        } else {
            i += 1;
            continue;
        }
        out.push(chars[start..i].iter().collect::<String>().to_ascii_lowercase());
    }
    out
}

fn is_decimal(c: char) -> bool {
    c.is_ascii_digit() || (!c.is_ascii() && DECIMAL.is_match(c.encode_utf8(&mut [0; 4])))
}

#[cfg(test)]
mod tests {
    use super::terms;

    /// Written by `bakeoff/score.py`'s `terms` on 2026-10-29, so the port is checked against the measured function.
    const GOLDEN: &[(&str, &[&str])] = &[
        ("getUserName", &["get", "user", "name", "getusername"]),
        ("URLSafeSerializer", &["url", "safe", "serializer", "urlsafeserializer"]),
        ("HTTPError", &["http", "error", "httperror"]),
        ("sc_screen", &["sc", "screen", "sc_screen"]),
        ("parseJSON2Html", &["parse", "json", "2", "html", "parsejson2html"]),
        ("XMLHttpRequest", &["xml", "http", "request", "xmlhttprequest"]),
        (
            "SymphonyElixir.Workspace",
            &["symphony", "elixir", "symphonyelixir", "workspace"],
        ),
        ("__init__", &["init", "__init__"]),
        ("API_KEY", &["api", "key", "api_key"]),
        ("foo123bar", &["foo", "123", "bar", "foo123bar"]),
        ("ABC", &["abc"]),
        ("aB", &["a", "b", "ab"]),
        ("IOError", &["io", "error", "ioerror"]),
        ("v2Beta", &["v", "2", "beta", "v2beta"]),
        (
            "snake_case_with_123_numbers",
            &["snake", "case", "with", "123", "numbers", "snake_case_with_123_numbers"],
        ),
        (
            "CamelCase_and_snake",
            &["camel", "case", "and", "snake", "camelcase_and_snake"],
        ),
        ("x", &["x"]),
        ("_", &["_"]),
        ("e.g.", &["e", "g"]),
        ("", &[]),
        ("çalışma dizini", &["al", "ma", "çalışma", "dizini"]),
        ("İstanbul", &["stanbul", "i\u{307}stanbul"]),
        ("ŞEHİR", &["eh", "r", "şehi\u{307}r"]),
        ("naïveCafé", &["na", "ve", "caf", "naïvecafé"]),
        ("日本語テキスト", &["日本語テキスト"]),
        ("x²", &["x", "x²"]),
        ("٣٤five", &["٣٤", "five", "٣٤five"]),
        ("ΑΣ", &["ας"]),
        (
            "github.com/pallets/itsdangerous · src/itsdangerous/signer.py · Python\ndef sign(self, value):",
            &[
                "github",
                "com",
                "pallets",
                "itsdangerous",
                "src",
                "itsdangerous",
                "signer",
                "py",
                "python",
                "def",
                "sign",
                "self",
                "value",
            ],
        ),
        ("a-b c.d", &["a", "b", "c", "d"]),
        ("MAX_AGE=3600", &["max", "age", "max_age", "3600"]),
        ("fmt::format_to", &["fmt", "format", "to", "format_to"]),
        ("<T: Into<String>>", &["t", "into", "string"]),
    ];

    #[test]
    fn terms_match_the_bake_off_function() {
        for (text, expected) in GOLDEN {
            assert_eq!(terms(text), *expected, "terms of {text:?}");
        }
    }
}
