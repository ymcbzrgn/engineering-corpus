//! Licence detection: what a licence file grants, and what a source file's own SPDX tag says. The text
//! matcher is the `spdx` crate's. A notice names many licences it does not grant, so its verdict is the match that
//! covers the most of the file, not every mention, and a file the matcher cannot place gives nothing: the caller then
//! serves its location only (golden set v1).

use std::collections::{BTreeMap, HashMap};

use spdx::detection::scan::Scanner;
use spdx::detection::{Store, TextData};

use crate::walk::FileBlob;

/// The lowest match score that counts, as measured on golden set v1.
const CONFIDENCE: f32 = 0.8;
/// A whole-file match at this score ends the scan.
const SHALLOW_LIMIT: f32 = 0.99;
const MAX_PASSES: u16 = 10;
/// An SPDX tag sits in a file's header. Corpus text is untrusted, so the first lines are all that is read.
const HEADER_LINES: usize = 20;
/// No real expression is longer; a longer line is prose.
const MAX_EXPRESSION_BYTES: usize = 120;
const TAG: &str = "SPDX-License-Identifier:";
/// The verdict on a licence file that takes back what its licence grants: class R, so its folder serves location only.
pub const RESTRICTED_TERMS: &str = "LicenseRef-restricted-terms";
/// The mark a permissive grant takes when its licence file also holds a clause about names or logos (class B). It joins
/// the grant's own name with AND, so the grant stays visible and the highest class wins: `MIT AND LicenseRef-branding-terms`.
pub const BRANDING_TERMS: &str = "LicenseRef-branding-terms";
/// Words that make a licence file's clause one about names or logos. Whole words only: "analogous" holds "logo".
const BRANDING_WORDS: &[&str] = &["logo", "logos", "branding"];
/// The one clause that restricts a copyleft licence: beside one, a word on commercial licences offers a second choice.
const COMMONS_CLAUSE: &str = "commons clause";
/// Wording that restricts a permissive grant, in lower case. The matcher cannot see it: Commons Clause appended to a
/// licence text, or "for non-commercial purposes only" written into one, still scores as that licence.
const RESTRICTING_WORDS: &[&str] = &[
    COMMONS_CLAUSE,
    "non-commercial",
    "noncommercial",
    "non commercial",
    "commercial use",
    "commercial purpose",
    "commercial license",
    "commercial licence",
    "used commercially",
    "not sell",
    "not to sell",
    "additional condition",
    "additional restriction",
    "enterprise license",
    "enterprise licence",
    "multi-tenant",
    "multitenant",
    "source available",
    "source-available",
];
/// The sentences of standard licences that hold those words and widen a grant, taken out first: Unlicense, CC0, and the
/// SSLeay text large Apache projects bundle below their own (measured on about 3,400 licence files). Whole sentences,
/// because the same words also write gated terms ("commercial or non-commercial use requires an agreement").
const PERMITTING_WORDS: &[&str] = &[
    "for any purpose, commercial or non-commercial",
    "including without limitation commercial purposes",
    "including without limitation commercial, advertising or promotional purposes",
    "free for commercial and non-commercial use as long as the following conditions",
];

/// The matcher, with the SPDX licence texts loaded (about 75 ms and 75 MB).
pub struct Detector {
    store: Store,
}

#[derive(Debug)]
pub struct DetectorError(String);

impl std::fmt::Display for DetectorError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "cannot load the licence texts: {}", self.0)
    }
}

impl std::error::Error for DetectorError {}

impl Detector {
    pub fn new() -> Result<Self, DetectorError> {
        Ok(Self {
            store: Store::load_inline().map_err(|err| DetectorError(err.to_string()))?,
        })
    }

    /// What a licence file grants, as an SPDX expression: an expression standing on a line of its own decides first,
    /// then the match that covers the most of the file. None when neither is found. Wording that restricts the grant
    /// beats both, so a clause added to a licence is never served as that licence.
    pub fn licence_file(&self, text: &str) -> Option<String> {
        let grant = text
            .lines()
            .find_map(expression_line)
            .or_else(|| self.covered_match(text));
        if restricts(text, grant.as_deref()) {
            return Some(RESTRICTED_TERMS.to_owned());
        }
        // Served like P: only the verdict says what the clause is about. A stricter class keeps its own.
        match grant {
            Some(grant) if classify(Some(&grant)).class == LicenceClass::P && names_branding(text) => {
                let named = if grant.contains(' ') {
                    format!("({grant})")
                } else {
                    grant
                };
                Some(format!("{named} AND {BRANDING_TERMS}"))
            }
            grant => grant,
        }
    }

    fn covered_match(&self, text: &str) -> Option<String> {
        let scanner = Scanner::new(&self.store)
            .confidence_threshold(CONFIDENCE)
            .shallow_limit(SHALLOW_LIMIT)
            .optimize(true)
            .max_passes(MAX_PASSES);
        let found = scanner.scan(&TextData::new(text));
        if let Some(licence) = found.license.filter(|_| found.score >= CONFIDENCE) {
            // Apache-2.0 without its appendix reads closest to Pixar's variant of it.
            if licence.name == "Pixar" && !text.contains("Pixar") {
                return Some("Apache-2.0".to_owned());
            }
            return Some(licence.name.to_owned());
        }
        found
            .containing
            .iter()
            .max_by_key(|part| part.line_range.1.saturating_sub(part.line_range.0))
            .map(|part| part.license.name.to_owned())
    }
}

/// Whether `text` has a word of `BRANDING_WORDS`, as a whole word in any case.
fn names_branding(text: &str) -> bool {
    text.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .any(|word| BRANDING_WORDS.contains(&word))
}

/// Whether `text` restricts `grant`. A licence already known to be restricted keeps its name.
fn restricts(text: &str, grant: Option<&str>) -> bool {
    let mut words = text.to_lowercase().split_whitespace().collect::<Vec<_>>().join(" ");
    for permitting in PERMITTING_WORDS {
        words = words.replace(permitting, "");
    }
    match classify(grant).class {
        LicenceClass::R => false,
        LicenceClass::W | LicenceClass::C => words.contains(COMMONS_CLAUSE),
        _ => RESTRICTING_WORDS.iter().any(|word| words.contains(word)),
    }
}

/// The reviewed override for `path`, from the nearest of `overrides`, folder or file to expression: carve-outs named
/// only in prose, which no matcher can read.
pub fn override_for<'a>(overrides: &'a [(String, String)], path: &str) -> Option<&'a str> {
    overrides
        .iter()
        .filter(|(place, _)| {
            path.strip_prefix(place.as_str())
                .is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
        })
        .max_by_key(|(place, _)| place.len())
        .map(|(_, expression)| expression.as_str())
}

/// Where a file's licence verdict came from, most specific first.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LicenceSource {
    /// The file's own SPDX tag.
    Header,
    /// The nearest folder with a licence file.
    File,
    /// The repo's declared licence, from the intake config.
    Config,
    /// Nothing says, so the file serves its location only.
    Unknown,
}

impl LicenceSource {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Header => "header",
            Self::File => "file",
            Self::Config => "config",
            Self::Unknown => "unknown",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Verdict {
    /// An SPDX expression; None when nothing could be placed.
    pub expression: Option<String>,
    pub source: LicenceSource,
}

/// What the licence files of one tree grant, by folder.
#[derive(Debug, Default)]
pub struct TreeLicences {
    /// Folder (empty for the root) → its grant, or None when it holds licence files and none could be placed.
    folders: BTreeMap<String, Option<String>>,
}

impl TreeLicences {
    /// Reads `files`, the licence files of the tree. A folder's plain `LICENSE`, `LICENCE` or `COPYING` decides it, a
    /// `COPYING.LESSER` before that, since LGPL projects ship the GPL beside it. Only without one do named siblings
    /// (`LICENSE-MIT`, `LICENSE-APACHE`) count, joined by OR: beside a plain licence they cover named parts, and an OR
    /// would serve the whole folder under the more permissive one. An empty file is no licence file. Each text is read
    /// once, by its blob.
    pub fn new(detector: &Detector, files: &[FileBlob]) -> Self {
        let mut by_folder: BTreeMap<&str, Vec<&FileBlob>> = BTreeMap::new();
        for file in files {
            let (folder, name) = file.path.rsplit_once('/').unwrap_or(("", &file.path));
            if licence_rank(name).is_some() && !file.text.trim().is_empty() {
                by_folder.entry(folder).or_default().push(file);
            }
        }
        let mut read: HashMap<String, Option<String>> = HashMap::new();
        let mut verdict = |file: &&FileBlob| {
            read.entry(file.blob_sha.clone())
                .or_insert_with(|| detector.licence_file(&file.text))
                .clone()
        };
        let mut folders = BTreeMap::new();
        for (folder, mut in_folder) in by_folder {
            in_folder.sort_by_key(|file| (licence_rank(file_name(&file.path)), file.path.clone()));
            let best = in_folder
                .iter()
                .filter_map(|file| licence_rank(file_name(&file.path)))
                .min();
            let deciding: Vec<&&FileBlob> = in_folder
                .iter()
                .filter(|file| licence_rank(file_name(&file.path)) == best)
                .collect();
            let mut grants: Vec<String> = deciding.iter().copied().filter_map(&mut verdict).collect();
            grants.sort();
            grants.dedup();
            // A page in the docs that talks about the licence grants nothing, and hides nothing either.
            let page = is_docs_folder(folder) && deciding.iter().all(|file| is_page(file_name(&file.path)));
            if page && grants.iter().all(|grant| grant == RESTRICTED_TERMS) {
                continue;
            }
            let grant = (!grants.is_empty()).then(|| grants.join(" OR "));
            folders.insert(folder.to_owned(), grant);
        }
        Self { folders }
    }

    /// The verdict for the file at `path`: its own tag, the nearest licence folder, then the repo's `declared`
    /// licence. Below the root, a licence file that could not be placed decides too, so proprietary terms in a
    /// folder stay location-only for all of it; only the root falls back to what the repo declares.
    pub fn verdict(&self, path: &str, text: &str, declared: Option<&str>) -> Verdict {
        self.verdict_with_root(path, text, declared, false)
    }

    /// An unrecognised root licence counts as its own verdict for local sources too.
    pub(crate) fn verdict_local(&self, path: &str, text: &str, declared: Option<&str>) -> Verdict {
        self.verdict_with_root(path, text, declared, true)
    }

    fn verdict_with_root(&self, path: &str, text: &str, declared: Option<&str>, strict_root: bool) -> Verdict {
        if let Some(expression) = header_expression(text) {
            return Verdict {
                expression: Some(expression),
                source: LicenceSource::Header,
            };
        }
        let mut folder = path.rsplit_once('/').map_or("", |(folder, _)| folder);
        loop {
            if let Some(grant) = self.folders.get(folder)
                && (grant.is_some() || !folder.is_empty() || strict_root)
            {
                return Verdict {
                    expression: grant.clone(),
                    source: LicenceSource::File,
                };
            }
            if folder.is_empty() {
                break;
            }
            folder = folder.rsplit_once('/').map_or("", |(parent, _)| parent);
        }
        Verdict {
            expression: declared.map(str::to_owned),
            source: declared.map_or(LicenceSource::Unknown, |_| LicenceSource::Config),
        }
    }
}

fn is_docs_folder(folder: &str) -> bool {
    folder.split('/').any(|part| {
        ["docs", "doc", "documentation"]
            .iter()
            .any(|name| part.eq_ignore_ascii_case(name))
    })
}

fn is_page(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    [".md", ".mdx", ".rst"].iter().any(|suffix| lower.ends_with(suffix))
}

fn file_name(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or(path)
}

/// How much a file's name says it is the folder's licence, lowest first; None for a name that grants nothing by
/// itself (`NOTICE`, `PATENTS`, `COPYRIGHT`).
fn licence_rank(name: &str) -> Option<u8> {
    let lower = name.to_ascii_lowercase();
    let stem = [".md", ".mdx", ".txt", ".rst"]
        .iter()
        .find_map(|suffix| lower.strip_suffix(suffix))
        .unwrap_or(&lower);
    match stem {
        "copying.lesser" | "license.lesser" | "licence.lesser" => Some(0),
        "license" | "licence" | "copying" | "unlicense" => Some(1),
        _ if ["license", "licence", "copying"]
            .iter()
            .any(|word| stem.starts_with(word)) =>
        {
            Some(2)
        }
        _ => None,
    }
}

/// The licence classes behind the serving policy: snippets for P, B, W and C files, location only for R and U.
/// Declared from the most to the least permissive: OR offers a choice, so it takes the lowest of its operands; AND
/// binds them all, so it takes the highest.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum LicenceClass {
    /// Permissive.
    P,
    /// Permissive with branding terms.
    B,
    /// Weak copyleft.
    W,
    /// Copyleft.
    C,
    /// Restricted: source-available or non-commercial terms.
    R,
    /// Unknown or missing.
    U,
}

impl LicenceClass {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::P => "P",
            Self::B => "B",
            Self::W => "W",
            Self::C => "C",
            Self::R => "R",
            Self::U => "U",
        }
    }
}

/// Exact SPDX identifiers, including the deprecated ones the GitHub API still reports (GPL-3.0, LGPL-2.1, ...).
const KNOWN: &[(&str, LicenceClass)] = &[
    (RESTRICTED_TERMS, LicenceClass::R),
    (BRANDING_TERMS, LicenceClass::B),
    ("MIT", LicenceClass::P),
    ("MIT-0", LicenceClass::P),
    ("Apache-2.0", LicenceClass::P),
    ("BSD-2-Clause", LicenceClass::P),
    ("BSD-3-Clause", LicenceClass::P),
    ("ISC", LicenceClass::P),
    ("0BSD", LicenceClass::P),
    ("Unlicense", LicenceClass::P),
    ("CC0-1.0", LicenceClass::P),
    ("Python-2.0", LicenceClass::P),
    ("Python-2.0.1", LicenceClass::P),
    ("PSF-2.0", LicenceClass::P),
    ("Zlib", LicenceClass::P),
    ("BSL-1.0", LicenceClass::P),
    ("LGPL-2.0", LicenceClass::W),
    ("LGPL-2.0-only", LicenceClass::W),
    ("LGPL-2.0-or-later", LicenceClass::W),
    ("LGPL-2.1", LicenceClass::W),
    ("LGPL-2.1-only", LicenceClass::W),
    ("LGPL-2.1-or-later", LicenceClass::W),
    ("LGPL-3.0", LicenceClass::W),
    ("LGPL-3.0-only", LicenceClass::W),
    ("LGPL-3.0-or-later", LicenceClass::W),
    ("MPL-2.0", LicenceClass::W),
    ("EPL-1.0", LicenceClass::W),
    ("EPL-2.0", LicenceClass::W),
    ("GPL-2.0", LicenceClass::C),
    ("GPL-2.0-only", LicenceClass::C),
    ("GPL-2.0-or-later", LicenceClass::C),
    ("GPL-3.0", LicenceClass::C),
    ("GPL-3.0-only", LicenceClass::C),
    ("GPL-3.0-or-later", LicenceClass::C),
    ("AGPL-3.0", LicenceClass::C),
    ("AGPL-3.0-only", LicenceClass::C),
    ("AGPL-3.0-or-later", LicenceClass::C),
    ("BUSL-1.1", LicenceClass::R),
    ("SSPL-1.0", LicenceClass::R),
    ("Elastic-2.0", LicenceClass::R),
    ("CC-BY-NC-4.0", LicenceClass::R),
    ("CC-BY-NC-SA-4.0", LicenceClass::R),
    ("CC-BY-NC-ND-4.0", LicenceClass::R),
    ("PolyForm-Noncommercial-1.0.0", LicenceClass::R),
    ("PolyForm-Small-Business-1.0.0", LicenceClass::R),
];
/// Exceptions add permissions to the licence they follow (`GPL-2.0-only WITH Classpath-exception-2.0`); one not on this
/// list fails closed, since its text was never reviewed.
const EXCEPTIONS: &[&str] = &[
    "Linux-syscall-note",
    "Classpath-exception-2.0",
    "LLVM-exception",
    "GCC-exception-3.1",
    "Autoconf-exception-3.0",
    "Bison-exception-2.2",
    "OpenJDK-assembly-exception-1.0",
    "Swift-exception",
    "LGPL-3.0-linking-exception",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Classified {
    /// The expression in canonical case; None for a missing value or NOASSERTION.
    pub spdx: Option<String>,
    pub class: LicenceClass,
}

/// Classifies an SPDX identifier or expression. Missing values and NOASSERTION are unknown. OR takes its most permissive
/// operand and AND its most restrictive; WITH keeps the class of the licence before it. An unrecognised identifier
/// counts as U, so it fails closed under AND; a malformed expression is U as a whole and keeps the declared string.
/// A value longer than [`MAX_EXPRESSION_BYTES`] is no expression: it is unknown and never parsed, since the parser
/// recurses once per nested parenthesis, and a declared licence comes from a slice file or a repo's own metadata.
pub fn classify(declared: Option<&str>) -> Classified {
    let value = declared.unwrap_or("").trim();
    if value.is_empty() || value.len() > MAX_EXPRESSION_BYTES || value.eq_ignore_ascii_case("NOASSERTION") {
        return Classified {
            spdx: None,
            class: LicenceClass::U,
        };
    }
    let words = words(value);
    match parse_or(&words, 0) {
        Some((spdx, class, end)) if end == words.len() => Classified {
            spdx: Some(spdx),
            class,
        },
        _ => Classified {
            spdx: Some(value.to_owned()),
            class: LicenceClass::U,
        },
    }
}

fn words(value: &str) -> Vec<&str> {
    let mut words = Vec::new();
    let mut rest = value.trim_start();
    while let Some(first) = rest.chars().next() {
        let end = if matches!(first, '(' | ')') {
            1
        } else {
            rest.find(|c: char| c.is_whitespace() || matches!(c, '(' | ')'))
                .unwrap_or(rest.len())
        };
        words.push(&rest[..end]);
        rest = rest[end..].trim_start();
    }
    words
}

type Parsed = Option<(String, LicenceClass, usize)>;

fn parse_or(words: &[&str], at: usize) -> Parsed {
    let (mut text, mut class, mut at) = parse_and(words, at)?;
    while words.get(at).is_some_and(|word| word.eq_ignore_ascii_case("OR")) {
        let (right, right_class, next) = parse_and(words, at + 1)?;
        text = format!("{text} OR {right}");
        class = class.min(right_class);
        at = next;
    }
    Some((text, class, at))
}

fn parse_and(words: &[&str], at: usize) -> Parsed {
    let (mut text, mut class, mut at) = parse_with(words, at)?;
    while words.get(at).is_some_and(|word| word.eq_ignore_ascii_case("AND")) {
        let (right, right_class, next) = parse_with(words, at + 1)?;
        text = format!("{text} AND {right}");
        class = class.max(right_class);
        at = next;
    }
    Some((text, class, at))
}

fn parse_with(words: &[&str], at: usize) -> Parsed {
    let (text, class, at) = parse_atom(words, at)?;
    if !words.get(at).is_some_and(|word| word.eq_ignore_ascii_case("WITH")) {
        return Some((text, class, at));
    }
    let named = *words.get(at + 1)?;
    let exception = EXCEPTIONS.iter().find(|known| known.eq_ignore_ascii_case(named))?;
    Some((format!("{text} WITH {exception}"), class, at + 2))
}

fn parse_atom(words: &[&str], at: usize) -> Parsed {
    let word = *words.get(at)?;
    if word == "(" {
        let (text, class, at) = parse_or(words, at + 1)?;
        return (words.get(at) == Some(&")")).then(|| (format!("({text})"), class, at + 1));
    }
    if word == ")" || ["AND", "OR", "WITH"].iter().any(|op| word.eq_ignore_ascii_case(op)) {
        return None;
    }
    // The deprecated `+` suffix means "or later" and keeps the base licence's class.
    let (base, plus) = word.strip_suffix('+').map_or((word, ""), |base| (base, "+"));
    Some(match KNOWN.iter().find(|(name, _)| name.eq_ignore_ascii_case(base)) {
        Some((name, class)) => (format!("{name}{plus}"), *class, at + 1),
        None => (word.to_owned(), LicenceClass::U, at + 1),
    })
}

/// The expression in a source file's `SPDX-License-Identifier` tag, read from its header.
pub fn header_expression(text: &str) -> Option<String> {
    text.lines().take(HEADER_LINES).find_map(|line| {
        let (_, rest) = line.split_once(TAG)?;
        tag_value(rest)
    })
}

/// A tag's value. The tag is the file's own word, so whatever has the shape of an expression counts, ids the parser
/// refuses too (`GPL-2.0+`, `MIT/Apache-2.0`, `UNLICENSED`): `classify` reads those it knows and the rest fail safe.
fn tag_value(text: &str) -> Option<String> {
    let text = text.trim().trim_end_matches("*/").trim_end_matches("-->").trim_end();
    if text.is_empty() || text.len() > MAX_EXPRESSION_BYTES {
        return None;
    }
    let spaced = text.replace('/', " OR ");
    let plain = spaced.replace(['(', ')'], " ");
    let shaped = plain.split_whitespace().enumerate().all(|(at, word)| {
        if at % 2 == 1 {
            ["AND", "OR", "WITH"].iter().any(|op| word.eq_ignore_ascii_case(op))
        } else {
            word.chars().all(|c| c.is_ascii_alphanumeric() || "-.+:_".contains(c))
        }
    });
    shaped.then_some(spaced)
}

/// The expression a line holds on its own, or after the SPDX tag, comment marks aside.
fn expression_line(line: &str) -> Option<String> {
    let line = line.trim().trim_start_matches(['/', '#', '*', ' ']).trim();
    line.strip_prefix(TAG).map_or_else(|| expression(line), tag_value)
}

fn expression(text: &str) -> Option<String> {
    if text.is_empty() || text.len() > MAX_EXPRESSION_BYTES {
        return None;
    }
    spdx::Expression::parse(text).ok().map(|_| text.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    const MIT: &str = "MIT License\n\nCopyright (c) 2026 A Person\n\nPermission is hereby granted, free of charge, to any person obtaining a copy\nof this software and associated documentation files (the \"Software\"), to deal\nin the Software without restriction, including without limitation the rights\nto use, copy, modify, merge, publish, distribute, sublicense, and/or sell\ncopies of the Software, and to permit persons to whom the Software is\nfurnished to do so, subject to the following conditions:\n\nThe above copyright notice and this permission notice shall be included in all\ncopies or substantial portions of the Software.\n\nTHE SOFTWARE IS PROVIDED \"AS IS\", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\nIMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\nFITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE\nAUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER\nLIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,\nOUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\nSOFTWARE.\n";

    #[test]
    fn a_licence_text_is_matched_and_a_notice_by_what_it_covers() {
        let detector = Detector::new().expect("store");
        assert_eq!(detector.licence_file(MIT).as_deref(), Some("MIT"));
        // A root notice that carves directories out of a grant: the grant is what it covers most.
        let terms = "Parts of this repository are under their own terms: see app/proprietary/LICENSE and engine/LICENSE, and\nthe files named in NOTICE. The enterprise directory is proprietary and may not be copied without a contract.\n\n".repeat(3);
        let notice = format!("{terms}Everything else:\n\n{MIT}");
        assert_eq!(detector.licence_file(&notice).as_deref(), Some("MIT"));
    }

    #[test]
    fn proprietary_terms_and_prose_give_nothing() {
        let detector = Detector::new().expect("store");
        let terms = "Copyright (c) 2026 A Company. All rights reserved.\n\nYou may not copy, modify or distribute this software. Use requires a written agreement.\n";
        assert_eq!(detector.licence_file(terms), None);
        // A grant in one prose sentence is not a licence text: nothing, so it serves location only.
        assert_eq!(detector.licence_file("Bun itself is MIT-licensed.\n"), None);
        assert_eq!(detector.licence_file(""), None);
    }

    #[test]
    fn an_expression_on_its_own_line_decides_first() {
        let detector = Detector::new().expect("store");
        let notice = format!("# Licence notice\n\nAGPL-3.0-only\n\nThird-party assets keep their own terms.\n\n{MIT}");
        assert_eq!(detector.licence_file(&notice).as_deref(), Some("AGPL-3.0-only"));
        let dual = "SPDX-License-Identifier: MIT OR Apache-2.0\n";
        assert_eq!(detector.licence_file(dual).as_deref(), Some("MIT OR Apache-2.0"));
    }

    const ISC: &str = "ISC License\n\nCopyright (c) 2026 A Person\n\nPermission to use, copy, modify, and/or distribute this software for any\npurpose with or without fee is hereby granted, provided that the above\ncopyright notice and this permission notice appear in all copies.\n\nTHE SOFTWARE IS PROVIDED \"AS IS\" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH\nREGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND\nFITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,\nINDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM\nLOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR\nOTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR\nPERFORMANCE OF THIS SOFTWARE.\n";
    const TERMS: &str = "Copyright (c) 2026 A Company. All rights reserved. Copying is forbidden.\n";

    fn blob(path: &str, text: &str) -> FileBlob {
        FileBlob {
            path: path.to_owned(),
            blob_sha: format!("{:040x}", path.len() + text.len() * 1000),
            text: text.to_owned(),
        }
    }

    fn tree(files: &[(&str, &str)]) -> TreeLicences {
        let blobs: Vec<FileBlob> = files.iter().map(|(path, text)| blob(path, text)).collect();
        TreeLicences::new(&Detector::new().expect("store"), &blobs)
    }

    fn says(tree: &TreeLicences, path: &str) -> (Option<String>, LicenceSource) {
        let verdict = tree.verdict(path, "fn f() {}\n", Some("Apache-2.0"));
        (verdict.expression, verdict.source)
    }

    #[test]
    fn the_nearest_licence_folder_decides_a_file() {
        let tree = tree(&[
            ("LICENSE", MIT),
            ("vendor/og/LICENSE.txt", ISC),
            ("app/proprietary/LICENSE", TERMS),
        ]);
        let file = LicenceSource::File;
        assert_eq!(says(&tree, "src/main.rs"), (Some("MIT".to_owned()), file));
        assert_eq!(says(&tree, "vendor/og/deep/er/x.c"), (Some("ISC".to_owned()), file));
        // Terms nothing can place keep the whole folder location-only, whatever the root grants.
        assert_eq!(says(&tree, "app/proprietary/sub/x.py"), (None, file));
    }

    #[test]
    fn a_page_about_the_licence_and_an_empty_file_say_nothing() {
        let page = "License\n=======\n\nThis project is under the terms in the LICENSE file at its root.\n";
        let tree = tree(&[
            ("LICENSE", MIT),
            ("docs/license.rst", page),
            ("site/docs/pages/LICENSE.md", page),
            ("packages/vscode/LICENSE", ""),
            ("docs/legal/LICENSE", TERMS),
        ]);
        let root = (Some("MIT".to_owned()), LicenceSource::File);
        assert_eq!(says(&tree, "docs/api.rst"), root);
        assert_eq!(says(&tree, "site/docs/pages/a.md"), root);
        assert_eq!(says(&tree, "packages/vscode/a.ts"), root);
        // Only a page: terms in a plain licence file under the docs still keep their folder location-only.
        assert_eq!(says(&tree, "docs/legal/a.md"), (None, LicenceSource::File));
    }

    #[test]
    fn a_files_own_tag_comes_first_and_the_declared_licence_last() {
        let licences = tree(&[("LICENSE", MIT)]);
        let verdict = licences.verdict("src/a.rs", "// SPDX-License-Identifier: GPL-2.0-only\n", None);
        assert_eq!(verdict.expression.as_deref(), Some("GPL-2.0-only"));
        assert_eq!(verdict.source, LicenceSource::Header);

        // Nothing placed at the root: the repo's declared licence takes over there.
        let unplaced = tree(&[("LICENSE", TERMS)]);
        assert_eq!(
            says(&unplaced, "src/a.rs"),
            (Some("Apache-2.0".to_owned()), LicenceSource::Config)
        );
        let none = tree(&[]);
        assert_eq!(
            says(&none, "a.rs"),
            (Some("Apache-2.0".to_owned()), LicenceSource::Config)
        );
        assert_eq!(
            none.verdict("a.rs", "x\n", None),
            Verdict {
                expression: None,
                source: LicenceSource::Unknown
            }
        );
    }

    #[test]
    fn a_plain_licence_decides_its_folder_and_only_named_siblings_mean_or() {
        // `LICENSE.harfbuzz` covers named files; an OR would serve all of them under the more permissive one.
        let beside = tree(&[
            ("og/LICENSE", ISC),
            ("og/LICENSE.harfbuzz", MIT),
            ("LICENSE-ASSETS", MIT),
        ]);
        assert_eq!(says(&beside, "og/a.c").0.as_deref(), Some("ISC"));
        let dual = tree(&[("veil/LICENSE-MIT", MIT), ("veil/LICENSE-ISC", ISC)]);
        assert_eq!(says(&dual, "veil/a.rs").0.as_deref(), Some("ISC OR MIT"));
        // LGPL projects ship the GPL beside the terms that relax it.
        let lesser = tree(&[("COPYING", "GPL-3.0-only\n"), ("COPYING.LESSER", "LGPL-3.0-only\n")]);
        assert_eq!(says(&lesser, "a.c").0.as_deref(), Some("LGPL-3.0-only"));
        // A notice grants nothing by itself.
        let notice = tree(&[("NOTICE", "GPL-3.0-only\n"), ("PATENTS", MIT)]);
        assert_eq!(says(&notice, "a.c").1, LicenceSource::Config);
    }

    #[test]
    fn an_expression_longer_than_any_real_one_is_unknown_and_never_parsed() {
        let unknown = Classified {
            spdx: None,
            class: LicenceClass::U,
        };
        // Parentheses nest the recursive parser one frame each: this overflowed the stack and ended the process.
        for hostile in [
            "(".repeat(100_000),
            format!("{}MIT{}", "(".repeat(50_000), ")".repeat(50_000)),
            vec!["MIT"; 50_000].join(" OR "),
            vec!["MIT"; 50_000].join(" AND "),
            "x".repeat(1_000_000),
            "é".repeat(MAX_EXPRESSION_BYTES / 2 + 1),
        ] {
            assert_eq!(classify(Some(&hostile)), unknown, "{} bytes", hostile.len());
            assert_eq!(classify(Some(&format!("  {hostile}  "))), unknown);
        }
        // The edge: an expression of 120 bytes is read, one of 121 is not.
        let at_limit = format!("{}MIT {}", "(".repeat(58), ")".repeat(58));
        assert_eq!(at_limit.len(), MAX_EXPRESSION_BYTES);
        assert_eq!(classify(Some(&at_limit)).class, LicenceClass::P);
        let over = format!("{}MIT {}", "(".repeat(58), ")".repeat(59));
        assert_eq!(over.len(), MAX_EXPRESSION_BYTES + 1);
        assert_eq!(classify(Some(&over)), unknown);
    }

    #[test]
    fn classes_follow_or_and_with_and_fail_closed() {
        let class = |declared: &str| classify(Some(declared)).class;
        assert_eq!(class("mit"), LicenceClass::P);
        assert_eq!(classify(Some("mit")).spdx.as_deref(), Some("MIT"));
        assert_eq!(class("MIT OR GPL-3.0-only"), LicenceClass::P);
        assert_eq!(class("MIT AND GPL-3.0-only"), LicenceClass::C);
        assert_eq!(class("(MIT OR GPL-3.0-only) AND BUSL-1.1"), LicenceClass::R);
        assert_eq!(class("GPL-2.0-only WITH Classpath-exception-2.0"), LicenceClass::C);
        assert_eq!(class("GPL-2.0+"), LicenceClass::C);
        // Unreviewed exceptions, unknown identifiers and broken expressions fail closed.
        assert_eq!(class("GPL-2.0-only WITH Made-up-exception"), LicenceClass::U);
        assert_eq!(class("MIT AND Made-Up-1.0"), LicenceClass::U);
        assert_eq!(classify(Some("MIT OR")).spdx.as_deref(), Some("MIT OR"));
        assert_eq!(class("MIT OR"), LicenceClass::U);
        assert_eq!(class("(MIT"), LicenceClass::U);
        assert_eq!(classify(None).spdx, None);
        assert_eq!(classify(Some(" noassertion ")).spdx, None);
    }

    #[test]
    fn the_library_gpl_2_is_weak_copyleft_like_its_later_versions() {
        // The licence policy puts the LGPL family in class W, so a Library GPL 2 file serves its snippet and not its location only
        // (golden set v2, G18 and G33).
        for id in [
            "LGPL-2.0",
            "LGPL-2.0-only",
            "LGPL-2.0-or-later",
            "LGPL-2.0+",
            "lgpl-2.0",
        ] {
            assert_eq!(classify(Some(id)).class, LicenceClass::W, "{id}");
        }
        assert_eq!(classify(Some("lgpl-2.0")).spdx.as_deref(), Some("LGPL-2.0"));
        assert_eq!(classify(Some("LGPL-2.0-only AND MIT")).class, LicenceClass::W);
    }

    #[test]
    fn a_source_file_speaks_through_its_header_tag_only() {
        for (text, expected) in [
            (
                "// SPDX-License-Identifier: Apache-2.0\nfn main() {}\n",
                Some("Apache-2.0"),
            ),
            (
                "#!/bin/sh\n# SPDX-License-Identifier: MIT OR BSD-3-Clause\n",
                Some("MIT OR BSD-3-Clause"),
            ),
            (
                "/* SPDX-License-Identifier: GPL-2.0-only */\nint x;\n",
                Some("GPL-2.0-only"),
            ),
            ("<!-- SPDX-License-Identifier: MIT -->\n", Some("MIT")),
            // Tags the parser refuses still speak, and `classify` reads them.
            ("// SPDX-License-Identifier: GPL-2.0+\n", Some("GPL-2.0+")),
            ("// SPDX-License-Identifier: UNLICENSED\n", Some("UNLICENSED")),
            ("// SPDX-License-Identifier: Proprietary\n", Some("Proprietary")),
            (
                "// SPDX-License-Identifier: GPL-2.0 WITH Linux-syscall-note\n",
                Some("GPL-2.0 WITH Linux-syscall-note"),
            ),
            (
                "// SPDX-License-Identifier: MIT/Apache-2.0\n",
                Some("MIT OR Apache-2.0"),
            ),
            (
                "// SPDX-License-Identifier: (MIT OR Apache-2.0) AND BSD-3-Clause\n",
                Some("(MIT OR Apache-2.0) AND BSD-3-Clause"),
            ),
            // Prose that is no expression, and an expression-shaped word without the tag.
            ("// SPDX-License-Identifier: see LICENSE for details\n", None),
            ("MIT\n", None),
        ] {
            assert_eq!(header_expression(text).as_deref(), expected, "{text}");
        }
        for (tag, expected) in [
            ("GPL-2.0+", LicenceClass::C),
            ("AGPL-3.0", LicenceClass::C),
            ("UNLICENSED", LicenceClass::U),
            ("Proprietary", LicenceClass::U),
            ("MIT OR Apache-2.0", LicenceClass::P),
            ("GPL-2.0 WITH Linux-syscall-note", LicenceClass::C),
        ] {
            assert_eq!(classify(Some(tag)).class, expected, "{tag}");
        }
        // Past the header it is text about licences, not a tag: this very file holds such strings.
        let deep = format!("{}// SPDX-License-Identifier: MIT\n", "x\n".repeat(HEADER_LINES));
        assert_eq!(header_expression(&deep), None);
    }

    #[test]
    fn a_restriction_beats_the_licence_it_was_added_to() {
        let detector = Detector::new().expect("texts");
        let clause = "\n\n\"Commons Clause\" License Condition v1.0\n\nThe Software is provided to you by the \
                      Licensor under the License, as defined below, subject to the following condition.\n";
        let edited = MIT.replace(
            "publish, distribute",
            "publish, distribute for non-commercial purposes only",
        );
        for text in [
            format!("{MIT}{clause}"),
            format!("{clause}{MIT}"),
            edited,
            format!("{MIT}\nThe Software may not be used for any commercial purpose.\n"),
            format!("{MIT}\nYou may not\nsell the Software.\n"),
            format!("{MIT}\nAdditional conditions apply to multi-tenant hosting.\n"),
            // An expression on a line of its own does not outrank the terms under it.
            format!("MIT\n{clause}"),
            format!("GPL-3.0-only\n{clause}"),
            // A clause alone grants nothing, but it is no mere unknown either.
            clause.to_owned(),
        ] {
            assert_eq!(
                detector.licence_file(&text).as_deref(),
                Some(RESTRICTED_TERMS),
                "{text}"
            );
        }
        assert_eq!(classify(Some(RESTRICTED_TERMS)).class, LicenceClass::R);
    }

    const LOGO_CLAUSE: &str = "\nYou may not remove or replace the project's logo in the user interface.\n";

    #[test]
    fn a_permissive_licence_with_a_branding_clause_is_class_b_and_keeps_its_name() {
        let detector = Detector::new().expect("texts");
        for (base, name) in [(MIT, "MIT"), (ISC, "ISC")] {
            let found = detector.licence_file(&format!("{base}{LOGO_CLAUSE}"));
            assert_eq!(
                found.as_deref(),
                Some(format!("{name} AND LicenseRef-branding-terms").as_str())
            );
            let classified = classify(found.as_deref());
            assert_eq!(classified.class, LicenceClass::B);
            assert_eq!(classified.spdx.as_deref(), found.as_deref());
        }
        // "Branding" alone counts too, in any case.
        let found = detector.licence_file(&format!("{MIT}\nThe Product Branding must stay.\n"));
        assert_eq!(found.as_deref(), Some("MIT AND LicenseRef-branding-terms"));
    }

    #[test]
    fn a_choice_of_licences_is_wrapped_so_the_branding_clause_binds_both() {
        let detector = Detector::new().expect("texts");
        let found = detector.licence_file(&format!("MIT OR Apache-2.0\n{LOGO_CLAUSE}"));
        assert_eq!(
            found.as_deref(),
            Some("(MIT OR Apache-2.0) AND LicenseRef-branding-terms")
        );
        assert_eq!(classify(found.as_deref()).class, LicenceClass::B);
    }

    #[test]
    fn words_that_only_contain_logo_are_no_branding_clause() {
        let detector = Detector::new().expect("texts");
        let found = detector.licence_file(&format!(
            "{MIT}\nAnalogous terms apply; see the catalogue and the logograph.\n"
        ));
        assert_eq!(found.as_deref(), Some("MIT"));
        assert_eq!(detector.licence_file(MIT).as_deref(), Some("MIT"));
    }

    #[test]
    fn a_restriction_still_beats_a_branding_clause() {
        let detector = Detector::new().expect("texts");
        let both = format!("{MIT}{LOGO_CLAUSE}\nAdditional conditions apply to multi-tenant hosting.\n");
        assert_eq!(detector.licence_file(&both).as_deref(), Some(RESTRICTED_TERMS));
    }

    #[test]
    fn branding_terms_lift_a_permissive_class_to_b_and_never_lower_a_stricter_one() {
        let class = |expression: &str| classify(Some(expression)).class;
        assert_eq!(class("Apache-2.0 AND LicenseRef-branding-terms"), LicenceClass::B);
        assert_eq!(class("MPL-2.0 AND LicenseRef-branding-terms"), LicenceClass::W);
        assert_eq!(class("GPL-3.0-only AND LicenseRef-branding-terms"), LicenceClass::C);
        // OR offers a choice, so the lowest operand wins.
        assert_eq!(class("MIT OR LicenseRef-branding-terms"), LicenceClass::P);
    }

    #[test]
    fn a_file_under_a_branding_licence_is_served_as_b() {
        let tree = tree(&[("LICENSE", &format!("{MIT}{LOGO_CLAUSE}"))]);
        let (expression, source) = says(&tree, "src/main.rs");
        assert_eq!(expression.as_deref(), Some("MIT AND LicenseRef-branding-terms"));
        assert_eq!(source, LicenceSource::File);
        assert_eq!(classify(expression.as_deref()).class, LicenceClass::B);
    }

    #[test]
    fn the_sentences_of_standard_licences_restrict_nothing() {
        let restricted = |text: &str, grant: &str| restricts(text, Some(grant));
        assert!(!restricted(
            "for any purpose, commercial or non-commercial",
            "Unlicense"
        ));
        assert!(!restricted(
            "for any purposes, including without limitation commercial purposes",
            "CC0-1.0"
        ));
        // Bundled below the grant, as in Apache Arrow's and Google Highway's licence files.
        let ssleay = "free for commercial and\nnon-commercial use as long as the following conditions are aheared to";
        assert!(!restricted(ssleay, "Apache-2.0"));
        let cc0 = "including without limitation commercial, advertising or promotional purposes";
        assert!(!restricted(cc0, "Apache-2.0"));
        // Beside copyleft, these words are its own text or a second licence on offer.
        assert!(!restricted("commercial use of the program", "EPL-2.0"));
        assert!(!restricted("occasionally and noncommercially", "GPL-3.0-only"));
        assert!(!restricted("a commercial license is available", "AGPL-3.0-only"));
        assert!(!restricted("all other commercial damages or losses", "Apache-2.0"));
    }

    #[test]
    fn the_same_words_restrict_outside_those_sentences() {
        let restricted = |text: &str, grant: &str| restricts(text, Some(grant));
        for text in [
            "Free for commercial use by companies with annual revenue under $1M.",
            "Free for commercial use only for registered partners.",
            "Use of the Software, commercial or non-commercial, requires a signed agreement.",
            "Use in a commercial and non-commercial setting only after paying the fee.",
            "occasionally and noncommercially",
            "for commercial purposes only with our consent",
            "for non-commercial use only",
        ] {
            assert!(restricted(text, "MIT"), "{text}");
        }
        assert!(restricted("for commercial purposes", "Unlicense"));
        assert!(restricted("under the commons clause", "GPL-3.0-only"));
        assert!(restricts("non-commercial", None));
    }

    #[test]
    fn a_tag_in_a_licence_file_speaks_as_it_does_in_a_source_file() {
        let detector = Detector::new().expect("texts");
        let text = "// SPDX-License-Identifier: GPL-2.0+\n";
        assert_eq!(detector.licence_file(text).as_deref(), Some("GPL-2.0+"));
    }

    #[test]
    fn the_nearest_reviewed_override_decides() {
        let overrides = [
            ("assets".to_owned(), "CC-BY-NC-4.0".to_owned()),
            ("assets/open".to_owned(), "MIT".to_owned()),
            ("src/one.py".to_owned(), "Apache-2.0".to_owned()),
        ];
        let of = |path| override_for(&overrides, path);
        assert_eq!(of("assets/a.png"), Some("CC-BY-NC-4.0"));
        assert_eq!(of("assets/deep/a.png"), Some("CC-BY-NC-4.0"));
        assert_eq!(of("assets/open/a.png"), Some("MIT"));
        assert_eq!(of("src/one.py"), Some("Apache-2.0"));
        assert_eq!(of("assetsmore/a.png"), None);
        assert_eq!(of("src/one.pyc"), None);
        assert_eq!(of("a.png"), None);
    }

    #[test]
    fn a_licence_named_as_restricted_keeps_its_name() {
        let detector = Detector::new().expect("texts");
        let text = "BUSL-1.1\n\nA commercial license is available.\n";
        assert_eq!(detector.licence_file(text).as_deref(), Some("BUSL-1.1"));
    }

    #[test]
    fn a_page_in_the_docs_that_discusses_commercial_use_restricts_nothing() {
        let detector = Detector::new().expect("texts");
        let page = FileBlob {
            path: "docs/license.mdx".to_owned(),
            blob_sha: "a".to_owned(),
            text: "Commercial use needs a commercial license.\n".to_owned(),
        };
        let tree = TreeLicences::new(&detector, &[page]);
        let verdict = tree.verdict("docs/guide.md", "", Some("MIT"));
        assert_eq!(verdict.expression.as_deref(), Some("MIT"));
    }
}
