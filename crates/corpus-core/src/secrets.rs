//! Masks secrets in a repo's files before they are chunked, embedded or served, with Betterleaks 1.x.
//!
//! The scan runs on a temp copy, each file in its own numbered folder under two names: its own, for the rules that go
//! by a file's name (`.tf`, `.yaml`), and a neutral one, because the scanner's default allowlist skips whole paths
//! (`go.sum`, `vendor/`, `node_modules/`, lockfiles) or files by a name that looks like an archive. Each copy starts
//! with a neutral line, because the scanner also skips, in silence, text whose first bytes look like a binary format
//! (`MZ_SERVICE=x`, `%!TEX`, `PK`). Nothing of the repo sits in the scanned root, so its `.gitleaks.toml` cannot replace
//! the rules. The ignore folder is empty, the config variables are cleared, `allow` comments are ignored and validation
//! stays off, so the scan never touches the network and a repo cannot switch it off.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fmt;
use std::path::Path;
use std::process::Command;

use crate::read::MAX_READ_BYTES;
use crate::walk::FileBlob;

/// Whether `prepare_repo` scans for secrets. `Skip` is for private experiments only (`--allow-unscanned`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SecretScan {
    Betterleaks,
    Skip,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Finding {
    pub path: String,
    pub rule: String,
    pub secret: String,
    /// Found by decoding the text (a `decoded:` tag): `secret` is the decoded value, not what the file holds.
    pub decoded: bool,
    /// The lines the finding spans in the file, 1-based, as the report gives them.
    pub start_line: u32,
    pub end_line: u32,
}

#[derive(Debug)]
pub enum SecretScanError {
    Missing(String),
    Version(String),
    Io(std::io::Error),
    Failed(String),
    Report(String),
}

impl fmt::Display for SecretScanError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Missing(bin) => write!(
                f,
                "secret scanning needs Betterleaks 1.x, but {bin:?} is not on PATH: install it (brew install \
                 betterleaks), set BETTERLEAKS to its path, or pass --allow-unscanned for a private experiment"
            ),
            Self::Version(found) => write!(f, "secret scanning needs Betterleaks 1.x, found {found:?}"),
            Self::Io(err) => write!(f, "cannot prepare the secret scan: {err}"),
            Self::Failed(stderr) => write!(f, "Betterleaks failed: {stderr}"),
            Self::Report(reason) => write!(f, "cannot read the Betterleaks report: {reason}"),
        }
    }
}

impl std::error::Error for SecretScanError {}

impl From<std::io::Error> for SecretScanError {
    fn from(err: std::io::Error) -> Self {
        Self::Io(err)
    }
}

/// The second name of every scanned file; no path in the scanner's default allowlist matches it.
const NEUTRAL_NAME: &str = "corpus-scan-copy.txt";
/// The longest file name, in bytes, that Linux and macOS accept: a longer one cannot be hard-linked, and a repo with
/// such a name in its tree (git itself has no limit) must not fail the whole scan.
const MAX_NAME_BYTES: usize = 255;

/// Whether a scanned copy also gets the file's own name, so the scanner's path rules see it: not the neutral name
/// (the copy has it already), not `.` or `..`, and not a name no file system takes. Such a file is scanned under the
/// neutral name only.
fn has_own_name(name: &str) -> bool {
    !name.eq_ignore_ascii_case(NEUTRAL_NAME) && name != "." && name != ".." && name.len() <= MAX_NAME_BYTES
}
/// The first line of every scanned copy; reported lines come back one lower.
const FIRST_LINE: &str = "corpus scan copy\n";
/// Betterleaks skips, without a word, a file larger than this many megabytes of 1,000,000 bytes (measured: a
/// 2,000,017-byte file is skipped at 2 and scanned at 3). A scanned copy is the file and one line more, so the limit
/// must clear the largest file `corpus_read` serves, or a secret in it would pass as scanned and clean.
const MAX_TARGET_MEGABYTES: u64 = 3;
const _: () = assert!(MAX_TARGET_MEGABYTES * 1_000_000 > MAX_READ_BYTES + FIRST_LINE.len() as u64);
const CONFIG_VARS: &[&str] = &[
    "BETTERLEAKS_CONFIG",
    "GITLEAKS_CONFIG",
    "BETTERLEAKS_CONFIG_TOML",
    "GITLEAKS_CONFIG_TOML",
];

/// Scans `files` with the Betterleaks binary named by `$BETTERLEAKS`, or `betterleaks` on PATH. A file with a finding
/// is usually reported twice, once per name; `mask` counts it once.
pub fn scan(files: &[FileBlob]) -> Result<Vec<Finding>, SecretScanError> {
    let bin = std::env::var("BETTERLEAKS").unwrap_or_else(|_| "betterleaks".to_owned());
    let version = Command::new(&bin)
        .arg("version")
        .output()
        .map_err(|_| SecretScanError::Missing(bin.clone()))?;
    let found = String::from_utf8_lossy(&version.stdout).trim().to_owned();
    if !version.status.success() || !found.trim_start_matches('v').starts_with("1.") {
        return Err(SecretScanError::Version(found));
    }

    let tmp = tempfile::tempdir()?;
    let root = tmp.path().join("scan");
    let ignore = tmp.path().join("ignore");
    std::fs::create_dir_all(&root)?;
    std::fs::create_dir_all(&ignore)?;
    for (number, file) in files.iter().enumerate() {
        let folder = root.join(number.to_string());
        std::fs::create_dir(&folder)?;
        let neutral = folder.join(NEUTRAL_NAME);
        std::fs::write(&neutral, format!("{FIRST_LINE}{}", file.text))?;
        let name = file.path.rsplit('/').next().unwrap_or(&file.path);
        if has_own_name(name) {
            std::fs::hard_link(&neutral, folder.join(name))?;
        }
    }
    let report = tmp.path().join("report.json");
    let mut cmd = Command::new(&bin);
    cmd.current_dir(tmp.path())
        .args([
            "dir",
            "scan",
            "--no-banner",
            "--log-level",
            "error",
            "--ignore-gitleaks-allow",
        ])
        .args(["--exit-code", "0", "--max-target-megabytes"])
        .arg(MAX_TARGET_MEGABYTES.to_string())
        .args(["-f", "json"])
        .arg("-i")
        .arg(&ignore)
        .arg("-r")
        .arg(&report);
    for var in CONFIG_VARS {
        cmd.env_remove(var);
    }
    let out = cmd.output()?;
    if !out.status.success() {
        return Err(SecretScanError::Failed(
            String::from_utf8_lossy(&out.stderr).trim().to_owned(),
        ));
    }
    let paths: Vec<&str> = files.iter().map(|file| file.path.as_str()).collect();
    parse_report(&std::fs::read_to_string(report)?, Path::new("scan"), &paths)
}

/// Findings from a Betterleaks 1.x JSON report of files laid out as `scan` lays them out: the folder under `root` is
/// the file's number in `paths`.
pub fn parse_report(json: &str, root: &Path, paths: &[&str]) -> Result<Vec<Finding>, SecretScanError> {
    let value: serde_json::Value =
        serde_json::from_str(json).map_err(|err| SecretScanError::Report(err.to_string()))?;
    let items = value
        .as_array()
        .ok_or_else(|| SecretScanError::Report("expected a JSON array".to_owned()))?;
    let mut findings = Vec::with_capacity(items.len());
    for item in items {
        let field = |name: &str| {
            item.get(name)
                .and_then(serde_json::Value::as_str)
                .ok_or_else(|| SecretScanError::Report(format!("a finding has no {name}")))
        };
        let line = |name: &str| {
            item.get(name)
                .and_then(serde_json::Value::as_u64)
                .and_then(|n| u32::try_from(n).ok())
                .ok_or_else(|| SecretScanError::Report(format!("a finding has no {name}")))
        };
        let file = Path::new(field("File")?);
        let number = file
            .strip_prefix(root)
            .ok()
            .and_then(|relative| relative.components().next())
            .and_then(|folder| folder.as_os_str().to_str())
            .and_then(|folder| folder.parse::<usize>().ok());
        let Some(path) = number.and_then(|number| paths.get(number)) else {
            return Err(SecretScanError::Report(format!(
                "a finding in an unknown file: {file:?}"
            )));
        };
        findings.push(Finding {
            path: (*path).to_owned(),
            rule: field("RuleID")?.to_owned(),
            secret: field("Secret")?.to_owned(),
            decoded: item
                .get("Tags")
                .and_then(serde_json::Value::as_array)
                .is_some_and(|tags| {
                    tags.iter()
                        .filter_map(serde_json::Value::as_str)
                        .any(|tag| tag.starts_with("decoded:"))
                }),
            start_line: line("StartLine")?.saturating_sub(1),
            end_line: line("EndLine")?.saturating_sub(1),
        });
    }
    Ok(findings)
}

/// Masks the union of findings in each file without changing its line endings. Verbatim matches are located
/// in the original text, including overlapping occurrences. A decoded, empty or missing value uses its
/// reported whole lines, or the whole file if those lines are invalid.
pub fn mask(files: &mut [FileBlob], findings: &[Finding]) -> usize {
    let mut by_path: HashMap<&str, Vec<&Finding>> = HashMap::new();
    for finding in findings {
        by_path.entry(finding.path.as_str()).or_default().push(finding);
    }
    files
        .iter_mut()
        .filter_map(|file| {
            let findings = by_path.get(file.path.as_str())?;
            let (text, count) = mask_file(&file.text, findings);
            file.text = text;
            Some(count)
        })
        .sum()
}

/// Byte offsets in the original file. The longest match names an overlapping group, with the smallest
/// rule ID as the tie-break. Its original length is kept when the group's coverage expands.
struct MaskSpan<'a> {
    start: usize,
    end: usize,
    longest: usize,
    rule: &'a str,
}

fn mask_file(text: &str, findings: &[&Finding]) -> (String, usize) {
    // A trailing newline belongs to its line. An empty file has one empty line for a reported whole-line mask.
    let lines: Vec<_> = if text.is_empty() {
        vec![""]
    } else {
        text.split_inclusive('\n').collect()
    };
    let mut verbatim: BTreeMap<&str, &str> = BTreeMap::new();
    let mut whole_lines: BTreeMap<usize, &str> = BTreeMap::new();
    let mut reported_spans = BTreeSet::new();
    for finding in findings {
        let rule = finding.rule.as_str();
        if !finding.decoded && !finding.secret.is_empty() && text.contains(finding.secret.as_str()) {
            verbatim
                .entry(&finding.secret)
                .and_modify(|other| *other = (*other).min(rule))
                .or_insert(rule);
            continue;
        }

        let (start, end) = (finding.start_line as usize, finding.end_line as usize);
        let span = if (1..=end).contains(&start) && end <= lines.len() {
            start - 1..end
        } else {
            0..lines.len()
        };
        if !reported_spans.insert((span.start, span.end, rule)) {
            continue;
        }
        for line in span {
            whole_lines
                .entry(line)
                .and_modify(|other| *other = (*other).min(rule))
                .or_insert(rule);
        }
    }

    let mut spans = Vec::new();
    for (secret, rule) in verbatim {
        let Some(first) = secret.chars().next() else { continue };
        let mut from = 0;
        while let Some(relative) = text[from..].find(secret) {
            let start = from + relative;
            spans.push(MaskSpan {
                start,
                end: start + secret.len(),
                longest: secret.len(),
                rule,
            });
            // Advance only one character, so another occurrence of the same value can overlap this one.
            from = start + first.len_utf8();
        }
    }
    spans.sort_unstable_by_key(|span| span.start);
    let mut merged: Vec<MaskSpan<'_>> = Vec::new();
    for span in spans {
        if let Some(last) = merged.last_mut()
            && span.start < last.end
        {
            last.end = last.end.max(span.end);
            if span.longest > last.longest || (span.longest == last.longest && span.rule < last.rule) {
                last.longest = span.longest;
                last.rule = span.rule;
            }
        } else {
            merged.push(span);
        }
    }

    // Count overlapping verbatim matches as one occurrence and duplicate reported ranges once.
    let count = merged.len() + reported_spans.len();
    let mut output = String::with_capacity(text.len());
    let mut offset = 0;
    let mut first_span = 0;
    for (number, line) in lines.into_iter().enumerate() {
        let body = line
            .strip_suffix("\r\n")
            .or_else(|| line.strip_suffix('\n'))
            .unwrap_or(line);
        if let Some(rule) = whole_lines.get(&number) {
            // A whole-line finding takes precedence over narrower matches on this line.
            push_marker(&mut output, rule);
        } else {
            while first_span < merged.len() && merged[first_span].end <= offset {
                first_span += 1;
            }
            let mut copied = 0;
            for span in &merged[first_span..] {
                if span.start >= offset + body.len() {
                    break;
                }
                let start = span.start.saturating_sub(offset);
                let end = (span.end - offset).min(body.len());
                if start < end {
                    output.push_str(&body[copied..start]);
                    push_marker(&mut output, span.rule);
                    copied = end;
                }
            }
            output.push_str(&body[copied..]);
        }
        output.push_str(&line[body.len()..]);
        offset += line.len();
    }
    (output, count)
}

fn push_marker(output: &mut String, rule: &str) {
    output.push_str("‹secret masked: ");
    output.push_str(rule);
    output.push('›');
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_file_name_no_file_system_takes_is_scanned_under_the_neutral_name_only() {
        assert!(has_own_name(&"a".repeat(MAX_NAME_BYTES)));
        assert!(!has_own_name(&"a".repeat(MAX_NAME_BYTES + 1)));
        assert!(!has_own_name("CORPUS-scan-copy.TXT"));
        assert!(!has_own_name(".."));
        assert!(!has_own_name("."));
        assert!(has_own_name("new\nline.md"));
    }

    fn file(path: &str, text: &str) -> FileBlob {
        FileBlob {
            path: path.to_owned(),
            blob_sha: "0".repeat(40),
            text: text.to_owned(),
        }
    }

    fn finding(path: &str, rule: &str, secret: &str, start_line: u32, end_line: u32) -> Finding {
        Finding {
            path: path.to_owned(),
            rule: rule.to_owned(),
            secret: secret.to_owned(),
            decoded: false,
            start_line,
            end_line,
        }
    }

    fn decoded(path: &str, rule: &str, secret: &str, line: u32) -> Finding {
        Finding {
            decoded: true,
            ..finding(path, rule, secret, line, line)
        }
    }

    #[test]
    fn mask_replaces_secrets_and_keeps_every_line_number() {
        let key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----";
        let mut files = [
            file(
                "a.py",
                &format!("token = 'ghp_abc'\nx = 1\ntoken2 = 'ghp_abc'\n{key}\nend\n"),
            ),
            file("b.py", "token = 'ghp_abc'\n"),
        ];
        let found = [
            finding("a.py", "github-pat", "ghp_abc", 1, 1),
            finding("a.py", "private-key", key, 4, 6),
        ];
        assert_eq!(mask(&mut files, &found), 3);
        let lines: Vec<&str> = files[0].text.lines().collect();
        assert_eq!(lines.len(), 7);
        assert_eq!(lines[0], "token = '‹secret masked: github-pat›'");
        assert_eq!(lines[3..6], ["‹secret masked: private-key›"; 3]);
        assert_eq!(lines[6], "end");
        assert_eq!(files[1].text, "token = 'ghp_abc'\n");
    }

    #[test]
    fn a_longer_secret_wins_over_one_it_contains() {
        let mut files = [file("a.py", "k = 'AKIA1234SECRET'\n")];
        let found = [
            finding("a.py", "short", "AKIA1234", 1, 1),
            finding("a.py", "long", "AKIA1234SECRET", 1, 1),
        ];
        assert_eq!(mask(&mut files, &found), 1);
        assert_eq!(files[0].text, "k = '‹secret masked: long›'\n");
    }

    #[test]
    fn overlapping_findings_mask_the_union_for_every_order() {
        use crate::{chunk, index::embed_key};

        let path = "example.ts";
        let original = "before πWXéYZω after\r\nleft 012345 right\r\nfull two\r\nfull three\nkeep\n";
        let expected = "before ‹secret masked: alpha› after\r\nleft ‹secret masked: repeat› right\r\n‹secret masked: alpha-line›\r\n‹secret masked: zeta-line›\nkeep\n";
        let findings = [
            finding(path, "zeta", "πWXéYZ", 1, 1),
            finding(path, "alpha", "WXéYZω", 1, 1),
            finding(path, "repeat", "0123", 2, 2),
            finding(path, "repeat", "2345", 2, 2),
            decoded(path, "zeta-line", "fixture-only", 4),
            Finding {
                end_line: 4,
                ..decoded(path, "zeta-line", "fixture-only", 3)
            },
            decoded(path, "alpha-line", "fixture-only", 3),
            decoded(path, "alpha-line", "fixture-only", 3),
        ];
        let summarize = |text: &str| {
            let chunks = chunk::chunk_text(text, &chunk::header("fixture/repo", path), 68, |value| {
                Ok::<_, std::convert::Infallible>(value.chars().count())
            })
            .expect("fixture chunking");
            let ranges: Vec<_> = chunks.iter().map(|c| (c.start_line, c.end_line)).collect();
            let mut keys = BTreeMap::new();
            for c in chunks {
                *keys.entry(embed_key("fixture", &c.embed_text)).or_insert(0) += 1;
            }
            (ranges, keys)
        };
        let expected_summary = summarize(expected);
        let check = |order: &[usize], seed| {
            let findings: Vec<_> = order.iter().map(|&i| &findings[i]).collect();
            let findings: Vec<_> = findings
                .into_iter()
                .map(|f| Finding {
                    path: f.path.clone(),
                    rule: f.rule.clone(),
                    secret: f.secret.clone(),
                    decoded: f.decoded,
                    start_line: f.start_line,
                    end_line: f.end_line,
                })
                .collect();
            let mut files = [file(path, original)];
            assert_eq!(mask(&mut files, &findings), 5, "redaction count for permutation {seed}");
            assert!(files[0].text == expected, "masked bytes for permutation {seed}");
            assert!(
                summarize(&files[0].text) == expected_summary,
                "chunk/key fingerprint for permutation {seed}"
            );
        };
        check(&(0..findings.len()).rev().collect::<Vec<_>>(), 0);
        for seed in 1..=24_u64 {
            let mut state = seed;
            let mut order: Vec<_> = (0..findings.len()).collect();
            for upper in (1..order.len()).rev() {
                state = state.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1);
                order.swap(upper, ((state >> 32) as usize) % (upper + 1));
            }
            check(&order, seed);
        }
    }

    #[test]
    fn masks_overlapping_occurrences_of_one_finding() {
        let mut files = [file("a.py", "··⟪λλλλ⟫··\n")];
        let found = [finding("a.py", "fixture", "λλλ", 1, 1)];
        assert_eq!(mask(&mut files, &found), 1);
        assert!(files[0].text == "··⟪‹secret masked: fixture›⟫··\n");
    }

    #[test]
    fn overlapping_multiline_matches_keep_line_endings_and_surrounding_text() {
        let mut files = [file("a.py", "left abc\r\ndef right\nlast")];
        let found = [
            finding("a.py", "alpha", "abc\r\nde", 1, 2),
            finding("a.py", "zeta", "bc\r\ndef", 1, 2),
        ];
        assert_eq!(mask(&mut files, &found), 1);
        assert!(files[0].text == "left ‹secret masked: alpha›\r\n‹secret masked: alpha› right\nlast");
    }

    #[test]
    fn a_decoded_secret_masks_its_lines_whole_even_beside_the_plain_one() {
        // Betterleaks decodes hex, base64, percent-encoding and unicode escapes and reports the decoded value; its
        // lines say where the encoded text is.
        let mut files = [
            file("a.py", "T = 'ghp_abc'\nB = '6768705f616263'\r\nend\n"),
            file("b.py", "T = 'ghp_abc'; B = '6768705f616263'\nend\n"),
        ];
        let found = [
            finding("a.py", "github-pat", "ghp_abc", 1, 1),
            decoded("a.py", "github-pat", "ghp_abc", 2),
            // A report can repeat a finding; it is masked and counted once.
            decoded("a.py", "github-pat", "ghp_abc", 2),
            finding("b.py", "github-pat", "ghp_abc", 1, 1),
            decoded("b.py", "github-pat", "ghp_abc", 1),
        ];
        assert_eq!(mask(&mut files, &found), 4);
        assert_eq!(
            files[0].text,
            "T = '‹secret masked: github-pat›'\n‹secret masked: github-pat›\r\nend\n"
        );
        assert_eq!(files[1].text, "‹secret masked: github-pat›\nend\n");
    }

    #[test]
    fn a_secret_the_file_does_not_hold_masks_its_lines_or_the_whole_file() {
        let mut files = [
            file("a.py", "one\ntwo\nthree"),
            file("b.py", "one\ntwo\n"),
            file("c.py", "one\ntwo\n"),
        ];
        let found = [
            finding("a.py", "generic-api-key", "not in the file", 2, 3),
            // Lines the file does not have: nothing says where the secret is, so all of the file goes.
            finding("b.py", "generic-api-key", "zzz", 7, 7),
            // An empty secret names no text, so its lines go too.
            finding("c.py", "generic-api-key", "", 1, 1),
        ];
        assert_eq!(mask(&mut files, &found), 3);
        let marker = "‹secret masked: generic-api-key›";
        assert_eq!(files[0].text, format!("one\n{marker}\n{marker}"));
        assert_eq!(files[1].text, format!("{marker}\n{marker}\n"));
        assert_eq!(files[2].text, format!("{marker}\ntwo\n"));
    }

    #[test]
    fn the_report_maps_files_back_to_repo_paths() {
        let json = concat!(
            r#"[{"File": "scan/1/config.py", "RuleID": "github-pat", "Secret": "ghp_x", "#,
            r#""StartLine": 6, "EndLine": 7, "Tags": []}, "#,
            r#"{"File": "scan/0/corpus-scan-copy.txt", "RuleID": "github-pat", "Secret": "ghp_x", "StartLine": 3, "#,
            r#""EndLine": 3, "Tags": ["decoded:hex", "decode-depth:1"]}]"#
        );
        let paths = ["b.py", "src/config.py"];
        assert_eq!(
            parse_report(json, Path::new("scan"), &paths).expect("parse"),
            [
                finding("src/config.py", "github-pat", "ghp_x", 5, 6),
                decoded("b.py", "github-pat", "ghp_x", 2)
            ]
        );
        // A file the scan was not given cannot be masked, so it fails the scan.
        assert!(matches!(
            parse_report(json, Path::new("scan"), &paths[..1]),
            Err(SecretScanError::Report(_))
        ));
        assert!(matches!(
            parse_report(
                r#"[{"File": "scan/0/a", "RuleID": "r", "Secret": "s", "StartLine": 1}]"#,
                Path::new("scan"),
                &paths
            ),
            Err(SecretScanError::Report(_))
        ));
        assert!(matches!(
            parse_report("{}", Path::new("scan"), &paths),
            Err(SecretScanError::Report(_))
        ));
        assert!(matches!(
            parse_report(r#"[{"File": "scan/0/a"}]"#, Path::new("scan"), &paths),
            Err(SecretScanError::Report(_))
        ));
    }
}
