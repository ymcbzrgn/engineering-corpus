//! Dependency facts from lockfiles: which packages, at which versions, a repository uses.
//!
//! The evidence pass (`read_dependencies`) reads lockfiles as blobs at the indexed commit; nothing in the repository
//! runs. Each entry becomes one fact with the lockfile path and line, so a hit can cite where a version came
//! from. A file in a format or version this module does not know gives a "not parsed" receipt with the reason, never a
//! guess. Reads `Cargo.lock` (versions 1 to 4), npm's `package-lock.json` and `npm-shrinkwrap.json` (lockfile versions
//! 2 and 3), bun's `bun.lock` (versions 1 and 2), pnpm's `pnpm-lock.yaml` (version 9), `uv.lock` (version 1) and pip's
//! requirements files, a manifest whose facts carry the constraint and only a pinned version, and Go's `go.mod`; the
//! other Python lockfiles follow. No URL in a fact carries credentials (`without_credentials`).

use std::collections::HashMap;
use std::path::Path;

use gix::objs::tree::EntryKind;
use gix::prelude::FindExt;
use serde_json::Value;

use crate::walk::{EXCLUDED_DIRS, LOCKFILES, WalkError};

/// The package ecosystem a fact belongs to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Ecosystem {
    Cargo,
    Npm,
    PyPI,
    Go,
}

/// Why a package is installed, where the lockfile says so (npm does; `Cargo.lock` does not).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Scope {
    Prod,
    Dev,
    Optional,
    /// Needed by a dev dependency or an optional one.
    DevOptional,
    Peer,
}

/// Where a package comes from, as the lockfile records it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Source {
    /// A package registry, by its index URL as written (crates.io: `https://github.com/rust-lang/crates.io-index`).
    Registry(String),
    /// A git repository and, when recorded, the exact commit.
    Git { url: String, rev: Option<String> },
    /// No source recorded: a member of the same workspace or a path dependency.
    Local,
    /// Any other source string, kept as written.
    Other(String),
}

impl Ecosystem {
    /// Every ecosystem this module reads.
    pub const ALL: [Self; 4] = [Self::Cargo, Self::Npm, Self::PyPI, Self::Go];

    /// The ecosystem with this storage name.
    pub fn from_name(name: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|ecosystem| ecosystem.as_str() == name)
    }

    /// A stable lower-case name for storage, the package URL type (`cargo`, `npm`, `pypi`, `golang`).
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Cargo => "cargo",
            Self::Npm => "npm",
            Self::PyPI => "pypi",
            Self::Go => "golang",
        }
    }
}

impl Scope {
    /// A stable snake_case name for storage.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Prod => "prod",
            Self::Dev => "dev",
            Self::Optional => "optional",
            Self::DevOptional => "dev_optional",
            Self::Peer => "peer",
        }
    }
}

impl Source {
    /// The kind for storage (`registry`, `git`, `local` or `other`), the URL or string as recorded (empty for a local
    /// package) and the git commit.
    pub fn parts(&self) -> (&'static str, &str, Option<&str>) {
        match self {
            Self::Registry(url) => ("registry", url, None),
            Self::Git { url, rev } => ("git", url, rev.as_deref()),
            Self::Local => ("local", "", None),
            Self::Other(source) => ("other", source, None),
        }
    }
}

/// One package entry in a lockfile, or one requirement in a manifest.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Dependency {
    pub ecosystem: Ecosystem,
    /// The name used for matching, in the ecosystem's normal form (`normal_name`); an npm alias
    /// (`"node_modules/foo": {"name": "bar"}`) matches as the real name.
    pub name: String,
    /// The name as the file writes it (npm: the installed folder's name).
    pub written: String,
    /// The resolved version, or a manifest's exact pin; for a git dependency with no version of its own, the commit.
    /// None when a manifest states only a constraint.
    pub version: Option<String>,
    /// The version constraint as a manifest writes it (`>=4.2,<5.0`); None in lockfiles, which resolve.
    pub constraint: Option<String>,
    /// The environment marker that limits where it applies (Python: `sys_platform == "linux"`).
    pub marker: Option<String>,
    pub source: Source,
    /// None when the file does not record it.
    pub scope: Option<Scope>,
    /// The file's path in the repository.
    pub path: String,
    /// The 1-based line of the entry's header; 0 when the file puts its entries on one line.
    pub line: u32,
}

/// What reading one lockfile gave.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Parsed {
    Facts(Vec<Dependency>),
    /// The file could not be read as a lockfile this module knows; `reason` says why.
    NotParsed {
        path: String,
        reason: String,
    },
}

/// A dependency file larger than this gives a "not parsed" receipt; the largest in the corpus is 1.8 MB (2026-10-30).
pub const MAX_DEPENDENCY_FILE_BYTES: u64 = 20_000_000;

/// Folders whose dependency files are test inputs, not the repository's own (bun keeps over a hundred lockfiles under
/// `test/`). Matched in any case.
const TEST_DIRS: &[&str] = &[
    "test",
    "tests",
    "__tests__",
    "fixture",
    "fixtures",
    "__fixtures__",
    "testdata",
];

/// Reads the dependency files in the HEAD tree of the repository at `repo_dir` (bare or not) as blobs: one outcome per
/// file, in path order. Files under the walker's excluded folders (`node_modules`, `vendor`, ...) or under test folders
/// are not the repository's own and are skipped, as are symbolic links. A lockfile in a format with no reader, a file
/// over `MAX_DEPENDENCY_FILE_BYTES` and a file that is not UTF-8 each give a "not parsed" receipt.
pub fn read_dependencies(repo_dir: &Path) -> Result<Vec<Parsed>, WalkError> {
    let repo = gix::open(repo_dir)?;
    let mut recorder = gix::traverse::tree::Recorder::default();
    repo.head_commit()?.tree()?.traverse().breadthfirst(&mut recorder)?;
    let mut found: Vec<(&str, Kind, gix::ObjectId)> = recorder
        .records
        .iter()
        .filter(|entry| matches!(entry.mode.kind(), EntryKind::Blob | EntryKind::BlobExecutable))
        .filter_map(|entry| {
            let path = std::str::from_utf8(&entry.filepath).ok()?;
            Some((path, dependency_file(path)?, entry.oid))
        })
        .collect();
    found.sort_by_key(|(path, ..)| *path);
    let mut outcomes = Vec::with_capacity(found.len());
    let mut buf = Vec::new();
    for (path, kind, oid) in found {
        let not_parsed = |reason: String| Parsed::NotParsed {
            path: path.to_string(),
            reason,
        };
        let Kind::Read(parse) = kind else {
            let name = path.rsplit('/').next().unwrap_or(path);
            outcomes.push(not_parsed(format!("no reader for {name}")));
            continue;
        };
        let size = repo.find_header(oid)?.size();
        if size > MAX_DEPENDENCY_FILE_BYTES {
            outcomes.push(not_parsed(format!(
                "{size} bytes, over the {MAX_DEPENDENCY_FILE_BYTES}-byte limit"
            )));
            continue;
        }
        let data = repo.objects.find_blob(&oid, &mut buf)?.data;
        outcomes.push(match std::str::from_utf8(data) {
            Ok(text) => parse(path, text),
            Err(_) => not_parsed("not UTF-8 text".to_string()),
        });
    }
    Ok(outcomes)
}

/// A dependency file, known by its name.
#[derive(Clone, Copy)]
enum Kind {
    Read(fn(&str, &str) -> Parsed),
    /// A lockfile in a format with no reader: it gets a receipt, and its blob is not read.
    NoReader,
}

/// What `path` is to the evidence pass; None when it is not one of the repository's own dependency files.
fn dependency_file(path: &str) -> Option<Kind> {
    let (dirs, name) = path.rsplit_once('/').unwrap_or(("", path));
    let not_own =
        |dir: &str| EXCLUDED_DIRS.contains(&dir) || TEST_DIRS.iter().any(|test| dir.eq_ignore_ascii_case(test));
    if dirs.split('/').any(not_own) {
        return None;
    }
    let parse: fn(&str, &str) -> Parsed = match name {
        "Cargo.lock" => parse_cargo_lock,
        "package-lock.json" | "npm-shrinkwrap.json" => parse_package_lock,
        "bun.lock" => parse_bun_lock,
        "pnpm-lock.yaml" => parse_pnpm_lock,
        "uv.lock" => parse_uv_lock,
        "go.mod" => parse_go_mod,
        // Checksums of every module the build may touch; go.mod is the list of what it uses.
        "go.sum" => return None,
        _ if is_requirements(dirs, name) => parse_requirements,
        _ if LOCKFILES.contains(&name) => return Some(Kind::NoReader),
        _ => return None,
    };
    Some(Kind::Read(parse))
}

/// pip's requirements files by the names projects give them: `requirements.txt`, `requirements-dev.txt`,
/// `lint-requirements.txt`, and any `.txt` file in a `requirements` folder.
fn is_requirements(dirs: &str, name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    let parent = dirs.rsplit('/').next().unwrap_or(dirs);
    lower.ends_with(".txt") && (lower.contains("requirements") || parent.eq_ignore_ascii_case("requirements"))
}

/// The ecosystem whose packages the dependency file at `path` lists, whether a reader handles it or not; None for a
/// file outside Cargo, npm and PyPI.
pub fn file_ecosystem(path: &str) -> Option<Ecosystem> {
    let (dirs, name) = path.rsplit_once('/').unwrap_or(("", path));
    match name {
        "Cargo.lock" => Some(Ecosystem::Cargo),
        "package-lock.json" | "npm-shrinkwrap.json" | "bun.lock" | "bun.lockb" | "pnpm-lock.yaml" | "yarn.lock" => {
            Some(Ecosystem::Npm)
        }
        "uv.lock" | "poetry.lock" | "Pipfile.lock" | "pdm.lock" => Some(Ecosystem::PyPI),
        "go.mod" | "go.sum" => Some(Ecosystem::Go),
        _ if is_requirements(dirs, name) => Some(Ecosystem::PyPI),
        _ => None,
    }
}

/// The name `name` is matched by in `ecosystem`: Cargo lowercases and reads `_` as `-`, as crates.io does; npm
/// lowercases; PyPI lowercases and reads every run of `-`, `_` and `.` as one `-` (PEP 503); Go lowercases the module
/// path, which the module proxy treats case-insensitively.
pub fn normal_name(ecosystem: Ecosystem, name: &str) -> String {
    match ecosystem {
        Ecosystem::Cargo => name.to_lowercase().replace('_', "-"),
        Ecosystem::Npm => name.to_lowercase(),
        Ecosystem::PyPI => pep503(name),
        Ecosystem::Go => name.to_lowercase(),
    }
}

/// The longest package query read; npm's longest name is 214 characters.
const MAX_QUERY_BYTES: usize = 256;

/// A package as the `uses` filter and the package check ask for it: `[ecosystem:]name[@version]`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PackageQuery {
    /// None asks every ecosystem.
    pub ecosystem: Option<Ecosystem>,
    pub name: String,
    pub version: Option<String>,
}

impl PackageQuery {
    /// Reads `name` or `name@version`, either with an ecosystem prefix (`cargo:`, `npm:`, `pypi:`); an npm scope's
    /// `@` belongs to the name (`@types/node@20`). None for anything else: an empty part, an unknown ecosystem, or a
    /// character that is not printable ASCII.
    pub fn parse(spec: &str) -> Option<Self> {
        if spec.is_empty() || spec.len() > MAX_QUERY_BYTES || !spec.bytes().all(|b| b.is_ascii_graphic()) {
            return None;
        }
        let (ecosystem, rest) = match spec.split_once(':') {
            Some((prefix, rest)) => (Some(Ecosystem::from_name(prefix)?), rest),
            None => (None, spec),
        };
        let scoped = rest.strip_prefix('@');
        let (bare, version) = match scoped.unwrap_or(rest).rsplit_once('@') {
            Some((bare, version)) => (bare, Some(version)),
            None => (scoped.unwrap_or(rest), None),
        };
        let scope_ok = scoped.is_none()
            || bare
                .split_once('/')
                .is_some_and(|(scope, n)| !scope.is_empty() && !n.is_empty());
        if bare.is_empty() || bare.contains(['@', ':']) || !scope_ok || version.is_some_and(str::is_empty) {
            return None;
        }
        Some(Self {
            ecosystem,
            name: if scoped.is_some() {
                format!("@{bare}")
            } else {
                bare.to_string()
            },
            version: version.map(str::to_string),
        })
    }

    /// The `(ecosystem, normal name)` pairs to look up, one per ecosystem asked.
    pub fn names(&self) -> Vec<(Ecosystem, String)> {
        self.ecosystems()
            .into_iter()
            .map(|ecosystem| (ecosystem, normal_name(ecosystem, &self.name)))
            .collect()
    }

    /// The ecosystems asked: the one named, or all of them.
    pub fn ecosystems(&self) -> Vec<Ecosystem> {
        self.ecosystem
            .map_or(Ecosystem::ALL.to_vec(), |ecosystem| vec![ecosystem])
    }

    /// Whether a fact with `version` is what the query asks for: any fact when it names no version, otherwise a fact
    /// whose version is the one asked or lies under it at a dot (`1` and `1.0` match `1.0.228`; `1.0` does not match
    /// `1.01.0`). A fact without a version never matches a versioned query.
    pub fn matches_version(&self, version: Option<&str>) -> bool {
        let Some(asked) = &self.version else {
            return true;
        };
        version.is_some_and(|version| {
            version
                .strip_prefix(asked.as_str())
                .is_some_and(|rest| rest.is_empty() || rest.starts_with('.'))
        })
    }
}

/// Reads a `go.mod` (go.dev/ref/mod#go-mod-file). Since Go 1.17 it lists every module the build needs, indirect ones
/// marked `// indirect`, so it serves as the lockfile: one fact per requirement, at the version it names, from the
/// default module proxy (recorded empty). A `replace` to a path makes the module local; one to another module records
/// that module and version as the source. `module` (the project itself), `go`, `toolchain`, `godebug`, `exclude`,
/// `retract`, `tool` and `ignore` give no facts; any other directive, a requirement without exactly a path and a
/// version, or a block left open refuses the file.
pub fn parse_go_mod(path: &str, text: &str) -> Parsed {
    let not_parsed = |reason: String| Parsed::NotParsed {
        path: path.to_string(),
        reason,
    };
    let unquote = |token: &str| token.trim_matches(|c| c == '"' || c == '`').to_string();
    let mut requirements = Vec::new();
    let mut replacements: Vec<(String, Option<String>, Source)> = Vec::new();
    let mut block: Option<(&str, u32)> = None;
    for (index, raw) in text.lines().enumerate() {
        let number = u32::try_from(index + 1).unwrap_or(u32::MAX);
        let line = raw.split("//").next().unwrap_or("").trim();
        if line.is_empty() {
            continue;
        }
        let (directive, rest) = match block {
            Some(_) if line == ")" => {
                block = None;
                continue;
            }
            Some((directive, _)) => (directive, line),
            None => {
                let (word, rest) = line.split_once(char::is_whitespace).unwrap_or((line, ""));
                if rest.trim() == "(" {
                    block = Some((word, number));
                    continue;
                }
                (word, rest.trim())
            }
        };
        match directive {
            "require" => {
                let fields: Vec<&str> = rest.split_whitespace().collect();
                let [module, version] = fields.as_slice() else {
                    return not_parsed(format!(
                        "line {number}: a requirement needs a module path and a version"
                    ));
                };
                requirements.push((number, unquote(module), unquote(version)));
            }
            "replace" => {
                let Some((old, new)) = rest.split_once("=>") else {
                    return not_parsed(format!("line {number}: a replacement needs =>"));
                };
                let old: Vec<String> = old.split_whitespace().map(unquote).collect();
                let new: Vec<String> = new.split_whitespace().map(unquote).collect();
                let (Some(old_module), Some(new_target)) = (old.first(), new.first()) else {
                    return not_parsed(format!("line {number}: a replacement needs a module on both sides"));
                };
                let source =
                    if new_target.starts_with("./") || new_target.starts_with("../") || new_target.starts_with('/') {
                        Source::Local
                    } else {
                        Source::Other(new.join(" "))
                    };
                replacements.push((old_module.clone(), old.get(1).cloned(), source));
            }
            "module" | "go" | "toolchain" | "godebug" | "exclude" | "retract" | "tool" | "ignore" => {}
            _ => return not_parsed(format!("line {number}: unknown directive")),
        }
    }
    if let Some((_, opened)) = block {
        return not_parsed(format!("line {opened}: a block never closed"));
    }
    let facts = requirements
        .into_iter()
        .map(|(line, module, version)| {
            let source = replacements
                .iter()
                .find(|(old, old_version, _)| *old == module && old_version.as_ref().is_none_or(|v| *v == version))
                .map_or(Source::Registry(String::new()), |(_, _, source)| source.clone());
            Dependency {
                ecosystem: Ecosystem::Go,
                name: normal_name(Ecosystem::Go, &module),
                written: module,
                version: Some(version),
                constraint: None,
                marker: None,
                source,
                scope: None,
                path: path.to_string(),
                line,
            }
        })
        .collect();
    Parsed::Facts(facts)
}

/// The newest `Cargo.lock` format Cargo writes today (version 4, Rust 1.83 and later).
const NEWEST_CARGO_LOCK: u32 = 4;

/// Reads a `Cargo.lock`. Only `name`, `version` and `source` inside `[[package]]` tables are used; everything else
/// (checksums, dependency lists, the version 1 `[metadata]` table) is skipped.
pub fn parse_cargo_lock(path: &str, text: &str) -> Parsed {
    let top = |key: &str, value: &str| match key {
        "version" => match value.parse::<u32>() {
            Ok(v) if (1..=NEWEST_CARGO_LOCK).contains(&v) => Ok(()),
            Ok(v) => Err(format!("unsupported Cargo.lock version {v}")),
            Err(_) => Err("the Cargo.lock version is not a number".to_string()),
        },
        _ => Ok(()),
    };
    let facts = package_tables(text, top)
        .and_then(|entries| entries.into_iter().map(|entry| cargo_fact(path, entry)).collect());
    receipt(path, facts)
}

fn cargo_fact(path: &str, entry: Entry) -> Result<Dependency, String> {
    let line = entry.line;
    let written = entry
        .name
        .ok_or_else(|| format!("line {line}: a package without a name"))?;
    let version = entry
        .version
        .ok_or_else(|| format!("line {line}: a package has no version"))?;
    let source = match entry.source.as_deref() {
        None => None,
        Some(raw) => {
            Some(quoted(raw).ok_or_else(|| format!("line {line}: a package has a source that is not a plain string"))?)
        }
    };
    Ok(Dependency {
        ecosystem: Ecosystem::Cargo,
        name: normal_name(Ecosystem::Cargo, &written),
        written,
        version: Some(version),
        constraint: None,
        marker: None,
        source: cargo_source(source.as_deref()),
        scope: None,
        path: path.to_string(),
        line,
    })
}

/// `registry+URL`, `sparse+URL` and `git+URL?query#commit`, as Cargo writes them; no source means a local package.
fn cargo_source(source: Option<&str>) -> Source {
    let Some(source) = source else { return Source::Local };
    if let Some(url) = source.strip_prefix("registry+") {
        return Source::Registry(without_credentials(url));
    }
    if source.starts_with("sparse+") {
        return Source::Registry(without_credentials(source));
    }
    if let Some(rest) = source.strip_prefix("git+") {
        return git_source(rest);
    }
    Source::Other(source.to_string())
}

/// Reads bun's text lockfile, `bun.lock` (lockfile versions 1 and 2, bun 1.2 and later), which is JSON with trailing
/// commas. Each `packages` entry is an array whose first item is `name@spec`; the second, for a registry package, is
/// the tarball URL, or empty for the project's default registry (npm's unless bunfig.toml says otherwise), recorded
/// as an empty registry rather than guessed. A workspace member takes its version from the `workspaces` map and is
/// skipped without one; `file:` and `link:` folders are skipped; a `github:` or `git+` package's version is its commit.
/// Any other spec refuses the file.
pub fn parse_bun_lock(path: &str, text: &str) -> Parsed {
    let not_parsed = |reason: String| Parsed::NotParsed {
        path: path.to_string(),
        reason,
    };
    let lock: Value = match serde_json::from_str(&without_trailing_commas(text)) {
        Ok(value) => value,
        Err(error) => return not_parsed(format!("not JSON: {error}")),
    };
    match lock.get("lockfileVersion").and_then(Value::as_u64) {
        Some(1 | 2) => {}
        Some(version) => return not_parsed(format!("unsupported bun.lock version {version}")),
        None => return not_parsed("no lockfileVersion".to_string()),
    }
    let Some(packages) = lock.get("packages").and_then(Value::as_object) else {
        return not_parsed("no packages map".to_string());
    };
    let workspaces = lock.get("workspaces");
    let lines = key_lines(text);
    // Reasons give a line, not the key: the text is raw. A file on one line has no key at a line's start.
    let line_of = |key: &str| lines.get(key).copied().unwrap_or(1);
    let mut facts = Vec::new();
    for (key, entry) in packages {
        let Some(first) = entry.get(0).and_then(Value::as_str) else {
            return not_parsed(format!("line {}: not a package entry", line_of(key)));
        };
        let cannot_read = || not_parsed(format!("line {}: cannot read this entry", line_of(key)));
        let Some(at) = first.get(1..).and_then(|rest| rest.find('@')).map(|i| i + 1) else {
            return cannot_read();
        };
        let (name, spec) = (&first[..at], &first[at + 1..]);
        let (version, source) = if let Some(folder) = spec.strip_prefix("workspace:") {
            let version = workspaces
                .and_then(|w| w.get(folder))
                .and_then(|w| w.get("version"))
                .and_then(Value::as_str);
            let Some(version) = version else { continue };
            (version.to_string(), Source::Local)
        } else if spec.starts_with("file:") || spec.starts_with("link:") {
            continue;
        } else if let Some(rest) = spec.strip_prefix("github:") {
            let Some((repo, commit)) = rest.split_once('#') else {
                return cannot_read();
            };
            (
                commit.to_string(),
                Source::Git {
                    url: format!("github:{repo}"),
                    rev: Some(commit.to_string()),
                },
            )
        } else if let Some(rest) = spec.strip_prefix("git+") {
            let source = git_source(rest);
            let Source::Git { rev: Some(commit), .. } = &source else {
                return cannot_read();
            };
            (commit.clone(), source)
        } else if spec.starts_with(|c: char| c.is_ascii_digit()) {
            let registry = entry.get(1).and_then(Value::as_str).unwrap_or_default();
            (spec.to_string(), Source::Registry(origin(registry)))
        } else {
            return cannot_read();
        };
        facts.push(Dependency {
            ecosystem: Ecosystem::Npm,
            name: normal_name(Ecosystem::Npm, name),
            written: key.clone(),
            version: Some(version),
            constraint: None,
            marker: None,
            source,
            scope: None,
            path: path.to_string(),
            line: lines.get(key.as_str()).copied().unwrap_or(0),
        });
    }
    facts.sort_by_key(|fact| fact.line);
    Parsed::Facts(facts)
}

/// JSON with trailing commas (bun's lockfile) as plain JSON: a comma whose next non-blank character closes an object
/// or an array is dropped. Commas inside strings stay.
fn without_trailing_commas(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let (mut in_string, mut escaped) = (false, false);
    for (i, &c) in chars.iter().enumerate() {
        if in_string {
            out.push(c);
            if escaped {
                escaped = false;
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                in_string = false;
            }
            continue;
        }
        if c == '"' {
            in_string = true;
        } else if c == ','
            && chars[i + 1..]
                .iter()
                .find(|c| !c.is_whitespace())
                .is_some_and(|c| matches!(c, '}' | ']'))
        {
            continue;
        }
        out.push(c);
    }
    out
}

/// Reads pnpm's `pnpm-lock.yaml` (lockfile version 9, written by pnpm 9 and later) from its `packages` section, line
/// by line: pnpm writes each package as a two-space-indented key `name@version` (quoted when it starts with `@`), with
/// its `resolution` as a one-line map below it, so no YAML library is needed. An integrity hash alone means the
/// project's default registry, recorded empty; `commit` with `repo` a git source; `tarball` a registry when the URL is a
/// registry tarball, otherwise the URL; `directory` a local package, skipped without a version. A key whose version
/// part is not a version takes it from the `version` line below, or for git from the commit. The `importers` and
/// `snapshots` sections repeat these packages and are not read.
pub fn parse_pnpm_lock(path: &str, text: &str) -> Parsed {
    let not_parsed = |reason: String| Parsed::NotParsed {
        path: path.to_string(),
        reason,
    };
    let version = text
        .lines()
        .find_map(|line| line.strip_prefix("lockfileVersion:"))
        .map(|v| v.trim().trim_matches(['\'', '"']));
    match version {
        Some(v) if v.split('.').next() == Some("9") => {}
        Some(_) => return not_parsed("unsupported pnpm lockfile version".to_string()),
        None => return not_parsed("no lockfileVersion".to_string()),
    }
    // each package key with its line, its resolution map and its `version` line
    let mut entries: Vec<(u32, String, Option<String>, Option<String>)> = Vec::new();
    let mut in_packages = false;
    for (index, line) in text.lines().enumerate() {
        if !line.is_empty() && !line.starts_with(' ') {
            in_packages = line.trim_end() == "packages:";
            continue;
        }
        let content = line.trim();
        if !in_packages || content.is_empty() {
            continue;
        }
        let indent = line.len() - line.trim_start().len();
        if indent == 2 && content.ends_with(':') {
            let key = content.trim_end_matches(':').trim_matches(['\'', '"']).to_string();
            entries.push((index as u32 + 1, key, None, None));
        } else if indent == 4
            && let Some(entry) = entries.last_mut()
        {
            if let Some(value) = content.strip_prefix("resolution:") {
                entry.2 = Some(value.trim().to_string());
            } else if let Some(value) = content.strip_prefix("version:") {
                entry.3 = Some(value.trim().trim_matches(['\'', '"']).to_string());
            }
        }
    }
    let mut facts = Vec::new();
    for (line, key, resolution, declared) in entries {
        let Some(at) = key.get(1..).and_then(|rest| rest.find('@')).map(|i| i + 1) else {
            return not_parsed(format!("line {line}: cannot read this package key"));
        };
        let (name, spec) = (&key[..at], &key[at + 1..]);
        let spec = spec.split_once('(').map_or(spec, |(version, _peers)| version);
        let fields: HashMap<&str, &str> = resolution
            .as_deref()
            .and_then(|map| map.strip_prefix('{')?.strip_suffix('}'))
            .map(|inner| inner.split(", ").filter_map(|pair| pair.split_once(": ")).collect())
            .unwrap_or_default();
        let semver = spec.starts_with(|c: char| c.is_ascii_digit()).then(|| spec.to_string());
        let no_version = || not_parsed(format!("line {line}: a package has no version"));
        let (version, source) = if fields.contains_key("directory") {
            let Some(version) = declared else { continue };
            (version, Source::Local)
        } else if let (Some(commit), Some(repo)) = (fields.get("commit"), fields.get("repo")) {
            let source = Source::Git {
                url: without_credentials(repo),
                rev: Some((*commit).to_string()),
            };
            (declared.unwrap_or_else(|| (*commit).to_string()), source)
        } else if let Some(tarball) = fields.get("tarball") {
            let source = if tarball.contains("/-/") {
                Source::Registry(origin(tarball))
            } else {
                Source::Other(without_credentials(tarball))
            };
            let Some(version) = declared.or(semver) else {
                return no_version();
            };
            (version, source)
        } else if fields.contains_key("integrity") {
            let Some(version) = semver.or(declared) else {
                return no_version();
            };
            (version, Source::Registry(String::new()))
        } else {
            return not_parsed(format!(
                "line {line}: a package has a resolution this reader does not know"
            ));
        };
        facts.push(Dependency {
            ecosystem: Ecosystem::Npm,
            name: normal_name(Ecosystem::Npm, name),
            written: name.to_string(),
            version: Some(version),
            constraint: None,
            marker: None,
            source,
            scope: None,
            path: path.to_string(),
            line,
        });
    }
    Parsed::Facts(facts)
}

/// A URL with the user info (`user:token@`) of an http(s) address removed, so a fact never carries a credential a file
/// happened to hold. `ssh://git@host` keeps its user, which names the protocol, not a secret.
fn without_credentials(url: &str) -> String {
    let Some((scheme, rest)) = url.split_once("://") else {
        return url.to_string();
    };
    if !scheme.ends_with("http") && !scheme.ends_with("https") {
        return url.to_string();
    }
    let authority = rest.find('/').map_or(rest, |end| &rest[..end]);
    match authority.rfind('@') {
        Some(at) => format!("{scheme}://{}", &rest[at + 1..]),
        None => url.to_string(),
    }
}

/// `scheme://host` of a URL, without user info; empty for anything that is not a URL.
fn origin(url: &str) -> String {
    let clean = without_credentials(url);
    clean.split_once("://").map_or(String::new(), |(scheme, rest)| {
        format!("{scheme}://{}", rest.split('/').next().unwrap_or(rest))
    })
}

/// The `uv.lock` format version uv writes today; `revision` changes within a version and does not matter here.
const UV_LOCK_VERSION: u32 = 1;

/// Reads a `uv.lock`, the same way as a `Cargo.lock`. A package with no version is skipped when its source is local
/// (the project itself, or a workspace member whose version is set at build time); anywhere else it refuses the file.
pub fn parse_uv_lock(path: &str, text: &str) -> Parsed {
    let top = |key: &str, value: &str| match key {
        "version" => match value.parse::<u32>() {
            Ok(UV_LOCK_VERSION) => Ok(()),
            _ => Err("unsupported uv.lock version".to_string()),
        },
        _ => Ok(()),
    };
    let facts = package_tables(text, top).and_then(|entries| {
        let mut facts = Vec::new();
        for entry in entries {
            facts.extend(uv_fact(path, entry)?);
        }
        Ok(facts)
    });
    receipt(path, facts)
}

fn uv_fact(path: &str, entry: Entry) -> Result<Option<Dependency>, String> {
    let line = entry.line;
    let written = entry
        .name
        .ok_or_else(|| format!("line {line}: a package without a name"))?;
    let source = entry
        .source
        .as_deref()
        .and_then(uv_source)
        .ok_or_else(|| format!("line {line}: a package has a source this reader does not know"))?;
    let Some(version) = entry.version else {
        return if source == Source::Local {
            Ok(None)
        } else {
            Err(format!("line {line}: a package has no version"))
        };
    };
    Ok(Some(Dependency {
        ecosystem: Ecosystem::PyPI,
        name: normal_name(Ecosystem::PyPI, &written),
        written,
        version: Some(version),
        constraint: None,
        marker: None,
        source,
        scope: None,
        path: path.to_string(),
        line,
    }))
}

/// Reads a pip requirements file (`requirements*.txt`), a manifest: one fact per named requirement, with its
/// constraint as written (blanks dropped), its version when the constraint is an exact pin (`==` or `===`, no
/// wildcard, no second clause), its environment marker and its source. `--index-url` or `-i` names the registry for
/// the whole file, as pip reads it; without one the registry is recorded empty, the project's default. A bare VCS or
/// archive URL is a fact when its `#egg=` names the package, and gives none otherwise (the name is only known once it
/// is built). Other options (`-r`, `-c`, `-e`, `--hash`, ...) and local paths (`.`, `./pkg`) give no fact. A line that
/// is none of these refuses the file. A line continued with `\` counts from its first line.
pub fn parse_requirements(path: &str, text: &str) -> Parsed {
    let lines = logical_lines(text);
    let index = lines.iter().find_map(|(_, line)| index_url(line)).unwrap_or_default();
    let mut facts = Vec::new();
    for (start, line) in &lines {
        if line.starts_with('-') || is_local_path(line) {
            continue;
        }
        if ["git+", "hg+", "svn+", "bzr+", "http://", "https://"]
            .iter()
            .any(|scheme| line.starts_with(scheme))
        {
            let url = line.split_whitespace().next().unwrap_or(line);
            let egg = url
                .split_once("#egg=")
                .map(|(_, rest)| rest.split('&').next().unwrap_or(rest));
            if let Some(name) = egg.filter(|name| !name.is_empty()) {
                facts.push(Dependency {
                    ecosystem: Ecosystem::PyPI,
                    name: normal_name(Ecosystem::PyPI, name),
                    written: name.to_string(),
                    version: None,
                    constraint: None,
                    marker: None,
                    source: pip_url_source(url),
                    scope: None,
                    path: path.to_string(),
                    line: *start,
                });
            }
            continue;
        }
        let Some(requirement) = requirement(line) else {
            return Parsed::NotParsed {
                path: path.to_string(),
                reason: format!("line {start}: cannot read this line"),
            };
        };
        facts.push(Dependency {
            ecosystem: Ecosystem::PyPI,
            name: normal_name(Ecosystem::PyPI, requirement.name),
            written: requirement.name.to_string(),
            version: requirement.version,
            constraint: requirement.constraint,
            marker: requirement.marker,
            source: requirement
                .url
                .map_or_else(|| Source::Registry(index.clone()), pip_url_source),
            scope: None,
            path: path.to_string(),
            line: *start,
        });
    }
    Parsed::Facts(facts)
}

/// One requirement line, PEP 508's `name[extras] specifiers ; marker` or `name[extras] @ url ; marker`.
struct Requirement<'a> {
    name: &'a str,
    constraint: Option<String>,
    version: Option<String>,
    marker: Option<String>,
    url: Option<&'a str>,
}

fn requirement(line: &str) -> Option<Requirement<'_>> {
    // per-requirement options (`--hash=...`, `--config-settings ...`) follow the requirement after a blank
    let bytes = line.as_bytes();
    let options = (1..bytes.len()).find(|&i| bytes[i - 1].is_ascii_whitespace() && line[i..].starts_with("--"));
    let line = options.map_or(line, |i| line[..i].trim_end());
    let end = line
        .find(|c: char| !(c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-')))
        .unwrap_or(line.len());
    let name = &line[..end];
    if !name.starts_with(|c: char| c.is_ascii_alphanumeric()) {
        return None;
    }
    let mut rest = line[end..].trim_start();
    if let Some(extras) = rest.strip_prefix('[') {
        rest = extras.split_once(']')?.1.trim_start();
    }
    let (spec, marker) = match rest.split_once(';') {
        Some((spec, marker)) => (spec.trim(), Some(marker.trim().to_string())),
        None => (rest.trim(), None),
    };
    if let Some(url) = spec.strip_prefix('@') {
        let url = url.trim();
        return (!url.is_empty()).then_some(Requirement {
            name,
            constraint: None,
            version: None,
            marker,
            url: Some(url),
        });
    }
    if !spec.is_empty() && !spec.starts_with(['=', '<', '>', '!', '~']) {
        return None;
    }
    let constraint = (!spec.is_empty()).then(|| spec.split_whitespace().collect::<String>());
    let version = constraint
        .as_deref()
        .and_then(|c| c.strip_prefix("===").or_else(|| c.strip_prefix("==")))
        .filter(|v| !v.is_empty() && !v.contains([',', '*']))
        .map(str::to_string);
    Some(Requirement {
        name,
        constraint,
        version,
        marker,
        url: None,
    })
}

/// The file's lines with `\` continuations joined and comments dropped (`#` at the start or after a blank, so a
/// URL's `#egg=` stays), each with the number of its first line; blank lines are left out.
fn logical_lines(text: &str) -> Vec<(u32, String)> {
    let mut out = Vec::new();
    let (mut current, mut start) = (String::new(), 0);
    let mut flush = |current: &mut String, start: u32| {
        let line = without_comment(current).trim().to_string();
        current.clear();
        if !line.is_empty() {
            out.push((start, line));
        }
    };
    for (index, raw) in text.lines().enumerate() {
        if current.is_empty() {
            start = index as u32 + 1;
        }
        match raw.strip_suffix('\\') {
            Some(body) => {
                current.push_str(body);
                current.push(' ');
            }
            None => {
                current.push_str(raw);
                flush(&mut current, start);
            }
        }
    }
    flush(&mut current, start);
    out
}

fn without_comment(line: &str) -> &str {
    let bytes = line.as_bytes();
    let at = (0..bytes.len()).find(|&i| bytes[i] == b'#' && (i == 0 || bytes[i - 1].is_ascii_whitespace()));
    at.map_or(line, |i| &line[..i])
}

fn index_url(line: &str) -> Option<String> {
    let rest = line.strip_prefix("--index-url").or_else(|| line.strip_prefix("-i"))?;
    let rest = rest.strip_prefix('=').unwrap_or(rest);
    rest.split_whitespace().next().map(without_credentials)
}

fn is_local_path(line: &str) -> bool {
    line == "."
        || line.starts_with("./")
        || line.starts_with("../")
        || line.starts_with('/')
        || line.starts_with("file:")
}

/// pip's VCS form `git+URL@rev#egg=name` (the revision after the last `@` of the path, so `ssh://git@host` keeps its
/// user) gives a git source; any other URL is kept as written.
fn pip_url_source(url: &str) -> Source {
    let Some(rest) = url.strip_prefix("git+") else {
        return Source::Other(without_credentials(url));
    };
    let rest = rest.split_once('#').map_or(rest, |(before, _)| before);
    let host = rest.find("://").map_or(0, |i| i + 3);
    let path = rest[host..].find('/').map_or(rest.len(), |i| host + i);
    match rest[path..].rfind('@') {
        Some(at) => Source::Git {
            url: without_credentials(&rest[..path + at]),
            rev: Some(rest[path + at + 1..].to_string()),
        },
        None => Source::Git {
            url: without_credentials(rest),
            rev: None,
        },
    }
}

/// The inline tables uv writes: `{ registry = URL }`, `{ git = URL?query#commit }`, `{ url = URL }`, and the local
/// kinds `editable`, `virtual`, `path` and `directory`. Anything else is None.
fn uv_source(raw: &str) -> Option<Source> {
    let inner = raw.strip_prefix('{')?.strip_suffix('}')?;
    let (kind, value) = inner.split(',').next()?.split_once('=')?;
    let value = quoted(value)?;
    match kind.trim() {
        "registry" => Some(Source::Registry(without_credentials(&value))),
        "git" => Some(git_source(&value)),
        "url" => Some(Source::Other(without_credentials(&value))),
        "editable" | "virtual" | "path" | "directory" => Some(Source::Local),
        _ => None,
    }
}

/// `URL?query#commit` (the query names a branch, tag or subdirectory; the fragment is the exact commit).
fn git_source(rest: &str) -> Source {
    let (address, rev) = match rest.split_once('#') {
        Some((address, rev)) => (address, Some(rev.to_string())),
        None => (rest, None),
    };
    let url = address.split_once('?').map_or(address, |(url, _)| url);
    Source::Git {
        url: without_credentials(url),
        rev,
    }
}

/// PEP 503's normal form of a Python package name: lowercase, every run of `-`, `_` and `.` one `-`.
fn pep503(name: &str) -> String {
    let mut out = String::with_capacity(name.len());
    let mut separator = false;
    for c in name.chars() {
        if matches!(c, '-' | '_' | '.') {
            separator = true;
            continue;
        }
        if separator && !out.is_empty() {
            out.push('-');
        }
        separator = false;
        out.extend(c.to_lowercase());
    }
    out
}

/// One `[[package]]` table as read: its header line, `name` and `version` as plain strings, and `source` as written
/// (a string in `Cargo.lock`, an inline table in `uv.lock`).
#[derive(Default)]
struct Entry {
    line: u32,
    name: Option<String>,
    version: Option<String>,
    source: Option<String>,
}

/// Reads the `[[package]]` tables of a TOML lockfile, line by line. `top` checks each key the file sets before its
/// first table (its own format version); later tables such as `[[patch.unused]]` or `[package.metadata]` are skipped,
/// so their keys are never read as the file's.
fn package_tables(text: &str, top: impl Fn(&str, &str) -> Result<(), String>) -> Result<Vec<Entry>, String> {
    let mut entries = Vec::new();
    let mut entry: Option<Entry> = None;
    let mut in_tables = false;
    for (index, raw) in text.lines().enumerate() {
        let number = index as u32 + 1;
        let line = raw.trim();
        if line.starts_with('[') {
            in_tables = true;
            entries.extend(entry.take());
            if line == "[[package]]" {
                entry = Some(Entry {
                    line: number,
                    ..Entry::default()
                });
            }
            continue;
        }
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        let key = key.trim();
        let Some(fields) = entry.as_mut() else {
            if !in_tables {
                top(key, value.trim())?;
            }
            continue;
        };
        match key {
            "name" | "version" => {
                let text = quoted(value).ok_or_else(|| format!("line {number}: {key} is not a plain string"))?;
                if key == "name" {
                    fields.name = Some(text);
                } else {
                    fields.version = Some(text);
                }
            }
            "source" => fields.source = Some(value.trim().to_string()),
            _ => {}
        }
    }
    entries.extend(entry);
    if entries.is_empty() {
        return Err("no [[package]] entries".to_string());
    }
    Ok(entries)
}

fn receipt(path: &str, facts: Result<Vec<Dependency>, String>) -> Parsed {
    match facts {
        Ok(facts) => Parsed::Facts(facts),
        Err(reason) => Parsed::NotParsed {
            path: path.to_string(),
            reason,
        },
    }
}

/// Reads npm's `package-lock.json`, or an `npm-shrinkwrap.json`, which has the same format (lockfile versions 2 and 3,
/// written by npm 7 and later), from its `packages` map:
/// one fact per installed package or workspace folder, in file order. Links to workspace folders are skipped, since
/// the folders are facts themselves; the root entry (`""`) is the project, not a dependency. Two kinds of entry have no
/// version and are skipped too: a folder outside `node_modules` (a private workspace package) and an optional package
/// npm recorded but did not install here (a build for another platform). Any other entry without one refuses the file.
pub fn parse_package_lock(path: &str, text: &str) -> Parsed {
    let not_parsed = |reason: String| Parsed::NotParsed {
        path: path.to_string(),
        reason,
    };
    let lock: Value = match serde_json::from_str(text) {
        Ok(value) => value,
        Err(error) => return not_parsed(format!("not JSON: {error}")),
    };
    match lock.get("lockfileVersion").and_then(Value::as_u64) {
        Some(2 | 3) => {}
        Some(version) => return not_parsed(format!("unsupported lockfileVersion {version}")),
        None => return not_parsed("no lockfileVersion".to_string()),
    }
    let Some(packages) = lock.get("packages").and_then(Value::as_object) else {
        return not_parsed("no packages map".to_string());
    };
    let lines = key_lines(text);
    // Reasons give a line, not the key: the text is raw. A file on one line has no key at a line's start.
    let line_of = |key: &str| lines.get(key).copied().unwrap_or(1);
    let mut facts = Vec::new();
    for (key, entry) in packages {
        if key.is_empty() || entry.get("link").and_then(Value::as_bool) == Some(true) {
            continue;
        }
        let Some(version) = entry.get("version").and_then(Value::as_str) else {
            let folder = !key.contains("node_modules/");
            if folder || entry.get("optional").and_then(Value::as_bool) == Some(true) {
                continue;
            }
            return not_parsed(format!("line {}: a package has no version", line_of(key)));
        };
        let declared = entry.get("name").and_then(Value::as_str);
        let written = match key.rsplit_once("node_modules/") {
            Some((_, folder)) => folder,
            None => declared.unwrap_or(key),
        };
        facts.push(Dependency {
            ecosystem: Ecosystem::Npm,
            name: normal_name(Ecosystem::Npm, declared.unwrap_or(written)),
            written: written.to_string(),
            version: Some(version.to_string()),
            constraint: None,
            marker: None,
            source: npm_source(key, entry),
            scope: Some(npm_scope(entry)),
            path: path.to_string(),
            line: lines.get(key.as_str()).copied().unwrap_or(0),
        });
    }
    facts.sort_by_key(|fact| fact.line);
    Parsed::Facts(facts)
}

/// The line of each key that opens a line with an object or an array (`"node_modules/x": {`, `"x": [`), as npm and
/// bun lay out their lockfiles.
fn key_lines(text: &str) -> HashMap<&str, u32> {
    let mut lines = HashMap::new();
    for (index, line) in text.lines().enumerate() {
        let Some(rest) = line.trim_start().strip_prefix('"') else {
            continue;
        };
        let Some((key, after)) = rest.split_once('"') else {
            continue;
        };
        if after
            .trim_start()
            .strip_prefix(':')
            .is_some_and(|value| value.trim_start().starts_with(['{', '[']))
        {
            lines.entry(key).or_insert(index as u32 + 1);
        }
    }
    lines
}

/// A registry tarball (`<registry>/<name>/-/<file>.tgz`) gives the registry; `git+URL#commit` a git source; `file:`
/// and a workspace folder with no URL are local. Anything else is kept as written.
fn npm_source(key: &str, entry: &Value) -> Source {
    let Some(resolved) = entry.get("resolved").and_then(Value::as_str) else {
        return if key.contains("node_modules/") {
            Source::Other(String::new())
        } else {
            Source::Local
        };
    };
    if let Some(rest) = resolved.strip_prefix("git+") {
        return git_source(rest);
    }
    if resolved.starts_with("file:") {
        return Source::Local;
    }
    if (resolved.starts_with("https://") || resolved.starts_with("http://")) && resolved.contains("/-/") {
        return Source::Registry(origin(resolved));
    }
    Source::Other(without_credentials(resolved))
}

fn npm_scope(entry: &Value) -> Scope {
    let flag = |key: &str| entry.get(key).and_then(Value::as_bool) == Some(true);
    if flag("peer") {
        Scope::Peer
    } else if flag("devOptional") {
        Scope::DevOptional
    } else if flag("dev") {
        Scope::Dev
    } else if flag("optional") {
        Scope::Optional
    } else {
        Scope::Prod
    }
}

/// The content of a basic TOML string (`"..."`) with no escapes, which is all Cargo writes for these keys.
fn quoted(value: &str) -> Option<String> {
    let inner = value.trim().strip_prefix('"')?.strip_suffix('"')?;
    (!inner.contains(['"', '\\'])).then(|| inner.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    const V4: &str = r#"# This file is automatically @generated by Cargo.
# It is not intended for manual editing.
version = 4

[[package]]
name = "aho-corasick"
version = "1.1.3"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "8e60d3430d3a69478ad0993f19238d2df97c507009a52b3c10addcd7f6bcb916"
dependencies = [
 "memchr",
]

[[package]]
name = "my-app"
version = "0.1.0"
dependencies = [
 "aho-corasick",
 "tree_magic",
]

[[package]]
name = "tree_magic"
version = "0.2.3"
source = "git+https://github.com/example/tree_magic?branch=main#0123456789abcdef0123456789abcdef01234567"

[[package]]
name = "Serde_JSON"
version = "1.0.145"
source = "sparse+https://index.crates.io/"
"#;

    fn facts(parsed: Parsed) -> Vec<Dependency> {
        match parsed {
            Parsed::Facts(facts) => facts,
            Parsed::NotParsed { reason, .. } => panic!("expected facts, got: {reason}"),
        }
    }

    fn reason(parsed: Parsed) -> String {
        match parsed {
            Parsed::NotParsed { reason, .. } => reason,
            Parsed::Facts(facts) => panic!("expected a not-parsed receipt, got {} facts", facts.len()),
        }
    }

    #[test]
    fn reads_every_package_with_its_version_source_and_line() {
        let got = facts(parse_cargo_lock("Cargo.lock", V4));
        let summary: Vec<(&str, &str, &Source, u32)> = got
            .iter()
            .map(|d| (d.written.as_str(), d.version.as_deref().unwrap(), &d.source, d.line))
            .collect();
        assert_eq!(
            summary,
            vec![
                (
                    "aho-corasick",
                    "1.1.3",
                    &Source::Registry("https://github.com/rust-lang/crates.io-index".into()),
                    5
                ),
                ("my-app", "0.1.0", &Source::Local, 14),
                (
                    "tree_magic",
                    "0.2.3",
                    &Source::Git {
                        url: "https://github.com/example/tree_magic".into(),
                        rev: Some("0123456789abcdef0123456789abcdef01234567".into())
                    },
                    22
                ),
                (
                    "Serde_JSON",
                    "1.0.145",
                    &Source::Registry("sparse+https://index.crates.io/".into()),
                    27
                ),
            ]
        );
        assert!(
            got.iter()
                .all(|d| d.path == "Cargo.lock" && d.ecosystem == Ecosystem::Cargo)
        );
    }

    #[test]
    fn matches_names_the_way_crates_io_does() {
        let got = facts(parse_cargo_lock("Cargo.lock", V4));
        let names: Vec<&str> = got.iter().map(|d| d.name.as_str()).collect();
        assert_eq!(names, vec!["aho-corasick", "my-app", "tree-magic", "serde-json"]);
    }

    #[test]
    fn keeps_two_versions_of_one_crate_apart() {
        let text = "version = 3\n\n[[package]]\nname = \"syn\"\nversion = \"1.0.109\"\n\n[[package]]\nname = \"syn\"\nversion = \"2.0.87\"\n";
        let got = facts(parse_cargo_lock("Cargo.lock", text));
        assert_eq!(
            got.iter().map(|d| d.version.as_deref().unwrap()).collect::<Vec<_>>(),
            vec!["1.0.109", "2.0.87"]
        );
    }

    #[test]
    fn reads_the_version_1_format_and_skips_its_metadata_table() {
        let text = "[[package]]\nname = \"libc\"\nversion = \"0.2.40\"\nsource = \"registry+https://github.com/rust-lang/crates.io-index\"\n\n[metadata]\n\"checksum libc 0.2.40 (registry+https://github.com/rust-lang/crates.io-index)\" = \"abc\"\n";
        let got = facts(parse_cargo_lock("Cargo.lock", text));
        assert_eq!(got.len(), 1);
        assert_eq!(
            (got[0].written.as_str(), got[0].version.as_deref().unwrap()),
            ("libc", "0.2.40")
        );
    }

    #[test]
    fn skips_unused_patch_tables_after_the_packages() {
        // seen in a real lockfile: `[[patch.unused]]` tables carry their own `version` keys, which are not the file's
        let text = "version = 4\n\n[[package]]\nname = \"x\"\nversion = \"0.1.0\"\n\n[[patch.unused]]\nname = \"y\"\nversion = \"2.1.2\"\n";
        let got = facts(parse_cargo_lock("Cargo.lock", text));
        assert_eq!(got.iter().map(|d| d.written.as_str()).collect::<Vec<_>>(), vec!["x"]);
    }

    const NPM_V3: &str = r#"{
  "name": "my-app",
  "version": "1.0.0",
  "lockfileVersion": 3,
  "requires": true,
  "packages": {
    "": {
      "name": "my-app",
      "version": "1.0.0",
      "workspaces": [
        "packages/*"
      ]
    },
    "node_modules/@types/node": {
      "version": "22.10.1",
      "resolved": "https://registry.npmjs.org/@types/node/-/node-22.10.1.tgz",
      "dev": true
    },
    "node_modules/bar-alias": {
      "name": "bar",
      "version": "2.0.0",
      "resolved": "https://registry.npmjs.org/bar/-/bar-2.0.0.tgz"
    },
    "node_modules/fsevents": {
      "version": "2.3.3",
      "resolved": "https://registry.npmjs.org/fsevents/-/fsevents-2.3.3.tgz",
      "optional": true
    },
    "node_modules/gitdep": {
      "version": "1.0.0",
      "resolved": "git+ssh://git@github.com/example/gitdep.git#0123456789abcdef0123456789abcdef01234567"
    },
    "node_modules/lodash": {
      "version": "4.17.21",
      "resolved": "https://registry.npmjs.org/lodash/-/lodash-4.17.21.tgz"
    },
    "node_modules/lodash/node_modules/Old-Name": {
      "version": "0.1.0",
      "resolved": "https://registry.npmjs.org/Old-Name/-/Old-Name-0.1.0.tgz",
      "peer": true
    },
    "node_modules/ws-a": {
      "resolved": "packages/ws-a",
      "link": true
    },
    "packages/ws-a": {
      "name": "ws-a",
      "version": "0.1.0"
    }
  }
}
"#;

    #[test]
    fn reads_npm_packages_in_file_order_with_scope_source_and_line() {
        let got = facts(parse_package_lock("package-lock.json", NPM_V3));
        let npm = || Source::Registry("https://registry.npmjs.org".into());
        type Row<'a> = (&'a str, &'a str, &'a str, Source, Option<Scope>, u32);
        let summary: Vec<Row> = got
            .iter()
            .map(|d| {
                (
                    d.name.as_str(),
                    d.written.as_str(),
                    d.version.as_deref().unwrap(),
                    d.source.clone(),
                    d.scope,
                    d.line,
                )
            })
            .collect();
        assert_eq!(
            summary,
            vec![
                ("@types/node", "@types/node", "22.10.1", npm(), Some(Scope::Dev), 14),
                ("bar", "bar-alias", "2.0.0", npm(), Some(Scope::Prod), 19),
                ("fsevents", "fsevents", "2.3.3", npm(), Some(Scope::Optional), 24),
                (
                    "gitdep",
                    "gitdep",
                    "1.0.0",
                    Source::Git {
                        url: "ssh://git@github.com/example/gitdep.git".into(),
                        rev: Some("0123456789abcdef0123456789abcdef01234567".into())
                    },
                    Some(Scope::Prod),
                    29
                ),
                ("lodash", "lodash", "4.17.21", npm(), Some(Scope::Prod), 33),
                ("old-name", "Old-Name", "0.1.0", npm(), Some(Scope::Peer), 37),
                ("ws-a", "ws-a", "0.1.0", Source::Local, Some(Scope::Prod), 46),
            ]
        );
        assert!(
            got.iter()
                .all(|d| d.ecosystem == Ecosystem::Npm && d.path == "package-lock.json")
        );
    }

    #[test]
    fn npm_sources_other_than_a_registry() {
        let lock = |resolved: &str| {
            format!(
                r#"{{"lockfileVersion": 3, "packages": {{"node_modules/x": {{"version": "1.0.0", "resolved": "{resolved}"}}}}}}"#
            )
        };
        let source = |resolved: &str| {
            facts(parse_package_lock("package-lock.json", &lock(resolved)))[0]
                .source
                .clone()
        };
        assert_eq!(source("file:../x"), Source::Local);
        assert_eq!(
            source("https://codeload.github.com/o/x/tar.gz/abc"),
            Source::Other("https://codeload.github.com/o/x/tar.gz/abc".into())
        );
        assert_eq!(
            source("git+https://github.com/o/x.git"),
            Source::Git {
                url: "https://github.com/o/x.git".into(),
                rev: None
            }
        );
    }

    #[test]
    fn a_project_with_no_dependencies_has_no_facts() {
        let text = r#"{"lockfileVersion": 3, "packages": {"": {"name": "app", "version": "1.0.0"}}}"#;
        assert_eq!(facts(parse_package_lock("package-lock.json", text)), Vec::new());
    }

    #[test]
    fn skips_versionless_folders_and_uninstalled_optional_packages() {
        // both seen in real lockfiles: a private workspace package with no version, and a platform-specific optional
        // package npm recorded but did not install here
        let text = r#"{"lockfileVersion": 3, "packages": {
            "tests-js": {"name": "@acme/tests"},
            "node_modules/kernel-darwin-arm64": {"optional": true},
            "node_modules/a": {"version": "1.0.0", "resolved": "https://registry.npmjs.org/a/-/a-1.0.0.tgz"}}}"#;
        let got = facts(parse_package_lock("package-lock.json", text));
        assert_eq!(got.iter().map(|d| d.name.as_str()).collect::<Vec<_>>(), vec!["a"]);
    }

    #[test]
    fn a_lockfile_on_one_line_has_no_line_numbers() {
        let text = r#"{"lockfileVersion":3,"packages":{"node_modules/a":{"version":"1.0.0","resolved":"https://registry.npmjs.org/a/-/a-1.0.0.tgz"}}}"#;
        assert_eq!(facts(parse_package_lock("package-lock.json", text))[0].line, 0);
    }

    #[test]
    fn refuses_npm_lockfiles_it_cannot_read() {
        assert_eq!(
            reason(parse_package_lock(
                "package-lock.json",
                r#"{"lockfileVersion": 1, "dependencies": {}}"#
            )),
            "unsupported lockfileVersion 1"
        );
        assert_eq!(
            reason(parse_package_lock("package-lock.json", r#"{"packages": {}}"#)),
            "no lockfileVersion"
        );
        assert_eq!(
            reason(parse_package_lock("package-lock.json", r#"{"lockfileVersion": 3}"#)),
            "no packages map"
        );
        assert_eq!(
            reason(parse_package_lock(
                "package-lock.json",
                r#"{"lockfileVersion": 3, "packages": {"node_modules/x": {}}}"#
            )),
            "line 1: a package has no version"
        );
        assert!(reason(parse_package_lock("package-lock.json", "{ not json")).starts_with("not JSON: "));
    }

    const UV: &str = r#"version = 1
revision = 3
requires-python = ">=3.12"

[[package]]
name = "my-project"
source = { virtual = "." }

[[package]]
name = "anyio"
version = "4.9.0"
source = { registry = "https://pypi.org/simple" }
dependencies = [
    { name = "idna" },
]
sdist = { url = "https://files.pythonhosted.org/packages/a/anyio-4.9.0.tar.gz", hash = "sha256:00", size = 1 }
wheels = [
    { url = "https://files.pythonhosted.org/packages/a/anyio-4.9.0-py3-none-any.whl", hash = "sha256:00", size = 1 },
]

[[package]]
name = "Zope.Interface"
version = "7.2"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "torch"
version = "2.5.1+cpu"
source = { url = "https://download.pytorch.org/whl/cpu/torch-2.5.1%2Bcpu-cp312-cp312-linux_x86_64.whl" }

[[package]]
name = "forked"
version = "0.3.0"
source = { git = "https://github.com/example/forked?rev=main#0123456789abcdef0123456789abcdef01234567" }

[[package]]
name = "member"
version = "0.1.0"
source = { editable = "packages/member" }

[package.optional-dependencies]
dev = [
    { name = "pytest" },
]

[package.metadata]
requires-dist = [{ name = "anyio", specifier = ">=4" }]
"#;

    #[test]
    fn reads_uv_packages_with_their_source_and_line() {
        let got = facts(parse_uv_lock("uv.lock", UV));
        let pypi = || Source::Registry("https://pypi.org/simple".into());
        type Row<'a> = (&'a str, &'a str, &'a str, Source, u32);
        let summary: Vec<Row> = got
            .iter()
            .map(|d| {
                (
                    d.name.as_str(),
                    d.written.as_str(),
                    d.version.as_deref().unwrap(),
                    d.source.clone(),
                    d.line,
                )
            })
            .collect();
        assert_eq!(
            summary,
            vec![
                ("anyio", "anyio", "4.9.0", pypi(), 9),
                ("zope-interface", "Zope.Interface", "7.2", pypi(), 21),
                (
                    "torch",
                    "torch",
                    "2.5.1+cpu",
                    Source::Other(
                        "https://download.pytorch.org/whl/cpu/torch-2.5.1%2Bcpu-cp312-cp312-linux_x86_64.whl".into()
                    ),
                    26
                ),
                (
                    "forked",
                    "forked",
                    "0.3.0",
                    Source::Git {
                        url: "https://github.com/example/forked".into(),
                        rev: Some("0123456789abcdef0123456789abcdef01234567".into())
                    },
                    31
                ),
                ("member", "member", "0.1.0", Source::Local, 36),
            ]
        );
        assert!(got.iter().all(|d| d.ecosystem == Ecosystem::PyPI && d.scope.is_none()));
    }

    #[test]
    fn refuses_uv_lockfiles_it_cannot_read() {
        assert_eq!(
            reason(parse_uv_lock(
                "uv.lock",
                "version = 2\n[[package]]\nname = \"x\"\nversion = \"1\"\nsource = { registry = \"r\" }\n"
            )),
            "unsupported uv.lock version"
        );
        assert_eq!(
            reason(parse_uv_lock(
                "uv.lock",
                "version = 1\n[[package]]\nname = \"x\"\nsource = { registry = \"r\" }\n"
            )),
            "line 2: a package has no version"
        );
        assert_eq!(
            reason(parse_uv_lock(
                "uv.lock",
                "version = 1\n[[package]]\nname = \"x\"\nversion = \"1\"\nsource = { weird = \"r\" }\n"
            )),
            "line 2: a package has a source this reader does not know"
        );
    }

    const BUN: &str = r#"{
  "lockfileVersion": 1,
  "workspaces": {
    "": {
      "name": "my-app",
      "dependencies": {
        "lodash": "^4.17.21",
      },
    },
    "packages/ws-a": {
      "name": "ws-a",
      "version": "0.1.0",
    },
    "packages/ws-b": {
      "name": "ws-b",
    },
  },
  "packages": {
    "@types/node": ["@types/node@22.10.1", "", { "dependencies": { "undici-types": "~6.20.0" } }, "sha512-AAAA"],

    "bar-alias": ["bar@2.0.0", "", {}, "sha512-BBBB"],

    "gitdep": ["gitdep@github:example/gitdep#0123456", {}, "example-gitdep-0123456"],

    "local-thing": ["local-thing@file:../local-thing", {}],

    "lodash": ["lodash@4.17.21", "https://registry.example.com/lodash/-/lodash-4.17.21.tgz", {}, "sha512-CCCC"],

    "ws-a": ["ws-a@workspace:packages/ws-a"],

    "ws-b": ["ws-b@workspace:packages/ws-b"],
  }
}
"#;

    #[test]
    fn reads_bun_packages_from_the_text_lockfile() {
        let got = facts(parse_bun_lock("bun.lock", BUN));
        type Row<'a> = (&'a str, &'a str, &'a str, Source, u32);
        let summary: Vec<Row> = got
            .iter()
            .map(|d| {
                (
                    d.name.as_str(),
                    d.written.as_str(),
                    d.version.as_deref().unwrap(),
                    d.source.clone(),
                    d.line,
                )
            })
            .collect();
        assert_eq!(
            summary,
            vec![
                (
                    "@types/node",
                    "@types/node",
                    "22.10.1",
                    Source::Registry(String::new()),
                    19
                ),
                ("bar", "bar-alias", "2.0.0", Source::Registry(String::new()), 21),
                (
                    "gitdep",
                    "gitdep",
                    "0123456",
                    Source::Git {
                        url: "github:example/gitdep".into(),
                        rev: Some("0123456".into())
                    },
                    23
                ),
                (
                    "lodash",
                    "lodash",
                    "4.17.21",
                    Source::Registry("https://registry.example.com".into()),
                    27
                ),
                ("ws-a", "ws-a", "0.1.0", Source::Local, 29),
            ]
        );
        assert!(
            got.iter()
                .all(|d| d.ecosystem == Ecosystem::Npm && d.scope.is_none() && d.path == "bun.lock")
        );
    }

    #[test]
    fn a_git_spec_with_an_at_sign_keeps_the_package_name() {
        let text = r#"{"lockfileVersion": 1, "packages": {"sshdep": ["sshdep@git+ssh://git@github.com/example/sshdep.git#abcdef1", {}, "x"],},}"#;
        let got = facts(parse_bun_lock("bun.lock", text));
        let git = Source::Git {
            url: "ssh://git@github.com/example/sshdep.git".into(),
            rev: Some("abcdef1".into()),
        };
        assert_eq!(
            (got[0].name.as_str(), got[0].version.as_deref().unwrap(), &got[0].source),
            ("sshdep", "abcdef1", &git)
        );
    }

    #[test]
    fn refuses_bun_lockfiles_it_cannot_read() {
        let lock = |version: u32, entry: &str| {
            format!("{{\"lockfileVersion\": {version}, \"packages\": {{\"x\": {entry},}},}}")
        };
        assert_eq!(
            reason(parse_bun_lock("bun.lock", &lock(3, r#"["x@1.0.0", "", {}, "h"]"#))),
            "unsupported bun.lock version 3"
        );
        assert_eq!(
            reason(parse_bun_lock(
                "bun.lock",
                &lock(1, r#"["x@https://example.com/x.tgz", {}]"#)
            )),
            "line 1: cannot read this entry"
        );
        assert_eq!(
            reason(parse_bun_lock("bun.lock", &lock(1, r#"["no-spec"]"#))),
            "line 1: cannot read this entry"
        );
        assert_eq!(
            reason(parse_bun_lock("bun.lock", &lock(1, r#"{}"#))),
            "line 1: not a package entry"
        );
        assert!(reason(parse_bun_lock("bun.lock", "{ not json")).starts_with("not JSON: "));
    }

    #[test]
    fn trailing_commas_go_but_commas_inside_strings_stay() {
        assert_eq!(
            without_trailing_commas(r#"{"a": [1, 2,], "b": "x,]", "c": "q\",}",}"#),
            r#"{"a": [1, 2], "b": "x,]", "c": "q\",}"}"#
        );
    }

    const REQUIREMENTS: &str = r#"# Core
requests==2.32.3
Django>=4.2,<5.0
numpy
torch==2.5.1 ; sys_platform == "linux"
My_Package[extra1,extra2]===1.0.0
uvicorn[standard] >=0.30  # the server
pkg @ git+https://github.com/example/pkg.git@v1.2#egg=pkg
other @ https://example.com/other-1.0.tar.gz
-r base.txt
-c constraints.txt
-e .
--index-url https://pypi.example.com/simple
flask==3.0.0 \
    --hash=sha256:aaaa \
    --hash=sha256:bbbb
.
"#;

    #[test]
    fn reads_requirements_with_constraint_pin_marker_and_line() {
        let got = facts(parse_requirements("requirements.txt", REQUIREMENTS));
        let index = || Source::Registry("https://pypi.example.com/simple".into());
        type Row<'a> = (
            &'a str,
            &'a str,
            Option<&'a str>,
            Option<&'a str>,
            Option<&'a str>,
            Source,
            u32,
        );
        let summary: Vec<Row> = got
            .iter()
            .map(|d| {
                (
                    d.name.as_str(),
                    d.written.as_str(),
                    d.version.as_deref(),
                    d.constraint.as_deref(),
                    d.marker.as_deref(),
                    d.source.clone(),
                    d.line,
                )
            })
            .collect();
        assert_eq!(
            summary,
            vec![
                (
                    "requests",
                    "requests",
                    Some("2.32.3"),
                    Some("==2.32.3"),
                    None,
                    index(),
                    2
                ),
                ("django", "Django", None, Some(">=4.2,<5.0"), None, index(), 3),
                ("numpy", "numpy", None, None, None, index(), 4),
                (
                    "torch",
                    "torch",
                    Some("2.5.1"),
                    Some("==2.5.1"),
                    Some(r#"sys_platform == "linux""#),
                    index(),
                    5
                ),
                (
                    "my-package",
                    "My_Package",
                    Some("1.0.0"),
                    Some("===1.0.0"),
                    None,
                    index(),
                    6
                ),
                ("uvicorn", "uvicorn", None, Some(">=0.30"), None, index(), 7),
                (
                    "pkg",
                    "pkg",
                    None,
                    None,
                    None,
                    Source::Git {
                        url: "https://github.com/example/pkg.git".into(),
                        rev: Some("v1.2".into())
                    },
                    8
                ),
                (
                    "other",
                    "other",
                    None,
                    None,
                    None,
                    Source::Other("https://example.com/other-1.0.tar.gz".into()),
                    9
                ),
                ("flask", "flask", Some("3.0.0"), Some("==3.0.0"), None, index(), 14),
            ]
        );
        assert!(got.iter().all(|d| d.ecosystem == Ecosystem::PyPI && d.scope.is_none()));
    }

    #[test]
    fn a_requirements_file_without_an_index_uses_the_default_registry() {
        let got = facts(parse_requirements("requirements.txt", "requests\n"));
        assert_eq!(got[0].source, Source::Registry(String::new()));
    }

    #[test]
    fn a_wildcard_or_a_range_is_no_pin() {
        let got = facts(parse_requirements(
            "requirements.txt",
            "a==1.*\nb==1.0,!=1.0.1\nc == 2.0\n",
        ));
        let pins: Vec<Option<&str>> = got.iter().map(|d| d.version.as_deref()).collect();
        assert_eq!(pins, vec![None, None, Some("2.0")]);
        assert_eq!(got[2].constraint.as_deref(), Some("==2.0"));
    }

    #[test]
    fn a_bare_vcs_line_is_a_fact_only_when_it_names_its_package() {
        // seen in the corpus: `git+https://github.com/huggingface/transformers.git@main`, valid for pip, whose package
        // name is only known once it is built
        let text = "git+https://github.com/example/named.git@v2#egg=named-pkg\ngit+https://github.com/example/unnamed.git@main\n";
        let got = facts(parse_requirements("requirements.txt", text));
        assert_eq!(got.len(), 1);
        assert_eq!((got[0].name.as_str(), got[0].line), ("named-pkg", 1));
        assert_eq!(
            got[0].source,
            Source::Git {
                url: "https://github.com/example/named.git".into(),
                rev: Some("v2".into())
            }
        );
    }

    #[test]
    fn a_refusal_never_repeats_the_text_it_cannot_read() {
        // Reasons are served (`corpus_package`, `corpus_usage`), and these readers see the raw file, never the masked
        // text: a line they refuse can hold a secret.
        let url = "https://user:s3cret@example.com/x.tgz";
        let bun = |entries: &str| format!("{{\"lockfileVersion\": 1, \"packages\": {{{entries}}},}}");
        let pnpm = |packages: &str| format!("lockfileVersion: '9.0'\n\npackages:\n\n{packages}");
        for refused in [
            parse_requirements("requirements.txt", &format!("\"pkg\" {url}\n")),
            parse_bun_lock("bun.lock", &bun(&format!("\"x\": [\"x@{url}\", {{}}],"))),
            parse_bun_lock("bun.lock", &bun("\"s3cret\": [\"no-spec\"],")),
            parse_bun_lock("bun.lock", &bun("\"s3cret\": {},")),
            parse_pnpm_lock("pnpm-lock.yaml", &pnpm("  s3cret:\n    resolution: {integrity: x}\n")),
            parse_pnpm_lock("pnpm-lock.yaml", &pnpm("  s3cret@1.0.0:\n    resolution: {odd: x}\n")),
            parse_pnpm_lock(
                "pnpm-lock.yaml",
                &pnpm("  s3cret@file:x:\n    resolution: {integrity: x}\n"),
            ),
            parse_pnpm_lock("pnpm-lock.yaml", "lockfileVersion: 's3cret'\n"),
            parse_go_mod("go.mod", "module m\ns3cret x\n"),
            parse_go_mod("go.mod", "module m\ns3cret (\n"),
            parse_cargo_lock("Cargo.lock", "version = s3cret\n"),
            parse_cargo_lock("Cargo.lock", "[[package]]\nname = \"s3cret\"\n"),
            parse_uv_lock("uv.lock", "version = s3cret\n"),
            parse_uv_lock("uv.lock", "version = 1\n[[package]]\nname = \"s3cret\"\n"),
            parse_package_lock(
                "package-lock.json",
                r#"{"lockfileVersion": 3, "packages": {"node_modules/s3cret": {}}}"#,
            ),
        ] {
            let refused = reason(refused);
            assert!(!refused.contains("s3cret"), "{refused}");
        }
    }

    #[test]
    fn refuses_a_requirement_line_it_cannot_read() {
        // seen in the corpus: a quoted name, which pip cannot read either
        assert_eq!(
            reason(parse_requirements(
                "requirements.txt",
                "requests\n\"routellm[serve,eval]\"\n"
            )),
            "line 2: cannot read this line"
        );
        assert_eq!(
            reason(parse_requirements("requirements.txt", "pkg @\n")),
            "line 1: cannot read this line"
        );
        assert_eq!(
            reason(parse_requirements("requirements.txt", "pkg 1.0\n")),
            "line 1: cannot read this line"
        );
    }

    const PNPM: &str = r#"lockfileVersion: '9.0'

settings:
  autoInstallPeers: true

importers:

  .:
    dependencies:
      lodash:
        specifier: ^4.17.21
        version: 4.17.21

packages:

  '@babel/code-frame@7.26.2':
    resolution: {integrity: sha512-AAAA}
    engines: {node: '>=6.9.0'}

  camelcase@https://codeload.github.com/example/camelcase/tar.gz/aeb6b15f:
    resolution: {tarball: https://codeload.github.com/example/camelcase/tar.gz/aeb6b15f}
    version: 6.2.0

  hue@git+https://github.com/example/hue.git#ec3d1d18:
    resolution: {commit: ec3d1d18, repo: https://github.com/example/hue.git, type: git}
    version: 2.0.0

  lodash@4.17.21:
    resolution: {integrity: sha512-BBBB}

  local-pkg@file:packages/local-pkg:
    resolution: {directory: packages/local-pkg, type: directory}

  priv@https://token@tarballs.example.com/priv-1.0.0.tgz:
    resolution: {tarball: https://token@tarballs.example.com/priv-1.0.0.tgz}
    version: 1.0.0

snapshots:

  lodash@4.17.21: {}
"#;

    #[test]
    fn reads_pnpm_packages_from_the_packages_section() {
        let got = facts(parse_pnpm_lock("pnpm-lock.yaml", PNPM));
        type Row<'a> = (&'a str, Option<&'a str>, Source, u32);
        let summary: Vec<Row> = got
            .iter()
            .map(|d| (d.name.as_str(), d.version.as_deref(), d.source.clone(), d.line))
            .collect();
        assert_eq!(
            summary,
            vec![
                ("@babel/code-frame", Some("7.26.2"), Source::Registry(String::new()), 16),
                (
                    "camelcase",
                    Some("6.2.0"),
                    Source::Other("https://codeload.github.com/example/camelcase/tar.gz/aeb6b15f".into()),
                    20
                ),
                (
                    "hue",
                    Some("2.0.0"),
                    Source::Git {
                        url: "https://github.com/example/hue.git".into(),
                        rev: Some("ec3d1d18".into())
                    },
                    24
                ),
                ("lodash", Some("4.17.21"), Source::Registry(String::new()), 28),
                (
                    "priv",
                    Some("1.0.0"),
                    Source::Other("https://tarballs.example.com/priv-1.0.0.tgz".into()),
                    34
                ),
            ]
        );
        assert!(
            got.iter()
                .all(|d| d.ecosystem == Ecosystem::Npm && d.path == "pnpm-lock.yaml")
        );
    }

    #[test]
    fn refuses_pnpm_lockfiles_it_cannot_read() {
        assert_eq!(
            reason(parse_pnpm_lock(
                "pnpm-lock.yaml",
                "lockfileVersion: 5.4\npackages:\n  /a/1.0.0:\n"
            )),
            "unsupported pnpm lockfile version"
        );
        assert_eq!(
            reason(parse_pnpm_lock("pnpm-lock.yaml", "packages:\n")),
            "no lockfileVersion"
        );
        let lock = |entry: &str| format!("lockfileVersion: '9.0'\n\npackages:\n\n{entry}");
        assert_eq!(
            reason(parse_pnpm_lock(
                "pnpm-lock.yaml",
                &lock("  nameless:\n    resolution: {integrity: x}\n")
            )),
            "line 5: cannot read this package key"
        );
        assert_eq!(
            reason(parse_pnpm_lock(
                "pnpm-lock.yaml",
                &lock("  t@https://example.com/t.tgz:\n    resolution: {tarball: https://example.com/t.tgz}\n")
            )),
            "line 5: a package has no version"
        );
    }

    #[test]
    fn credentials_never_reach_a_fact() {
        assert_eq!(
            without_credentials("https://user:secret@registry.example.com/a.tgz"),
            "https://registry.example.com/a.tgz"
        );
        assert_eq!(
            without_credentials("https://token@example.com/x"),
            "https://example.com/x"
        );
        assert_eq!(
            without_credentials("ssh://git@github.com/o/r.git"),
            "ssh://git@github.com/o/r.git"
        );
        assert_eq!(
            without_credentials("https://example.com/a@b"),
            "https://example.com/a@b"
        );
        let pip = facts(parse_requirements(
            "requirements.txt",
            "pkg @ https://user:secret@files.example.com/pkg-1.0.tar.gz\n",
        ));
        assert_eq!(
            pip[0].source,
            Source::Other("https://files.example.com/pkg-1.0.tar.gz".into())
        );
        let npm = r#"{"lockfileVersion": 3, "packages": {"node_modules/a": {"version": "1.0.0", "resolved": "https://u:p@npm.example.com/a/-/a-1.0.0.tgz"}}}"#;
        assert_eq!(
            facts(parse_package_lock("package-lock.json", npm))[0].source,
            Source::Registry("https://npm.example.com".into())
        );
    }

    #[test]
    fn a_git_source_without_a_commit_keeps_the_url() {
        let text =
            "version = 4\n[[package]]\nname = \"x\"\nversion = \"0.1.0\"\nsource = \"git+https://example.com/x.git\"\n";
        assert_eq!(
            facts(parse_cargo_lock("Cargo.lock", text))[0].source,
            Source::Git {
                url: "https://example.com/x.git".into(),
                rev: None
            }
        );
    }

    #[test]
    fn an_unknown_source_is_kept_as_written() {
        let text = "version = 4\n[[package]]\nname = \"x\"\nversion = \"0.1.0\"\nsource = \"path+file:///tmp/x\"\n";
        assert_eq!(
            facts(parse_cargo_lock("Cargo.lock", text))[0].source,
            Source::Other("path+file:///tmp/x".into())
        );
    }

    #[test]
    fn refuses_a_lockfile_version_it_does_not_know() {
        assert_eq!(
            reason(parse_cargo_lock(
                "Cargo.lock",
                "version = 9\n[[package]]\nname = \"x\"\nversion = \"1\"\n"
            )),
            "unsupported Cargo.lock version 9"
        );
    }

    #[test]
    fn refuses_a_package_without_a_version_or_a_name() {
        assert_eq!(
            reason(parse_cargo_lock(
                "Cargo.lock",
                "version = 4\n[[package]]\nname = \"x\"\n"
            )),
            "line 2: a package has no version"
        );
        assert_eq!(
            reason(parse_cargo_lock(
                "Cargo.lock",
                "version = 4\n[[package]]\nversion = \"1.0.0\"\n"
            )),
            "line 2: a package without a name"
        );
    }

    #[test]
    fn refuses_a_value_that_is_not_a_plain_string() {
        let text = "version = 4\n[[package]]\nname = \"x\"\nversion = { workspace = true }\n";
        assert_eq!(
            reason(parse_cargo_lock("Cargo.lock", text)),
            "line 4: version is not a plain string"
        );
    }

    #[test]
    fn refuses_a_file_with_no_packages() {
        assert_eq!(
            reason(parse_cargo_lock("Cargo.lock", "# empty\nversion = 4\n")),
            "no [[package]] entries"
        );
        assert_eq!(reason(parse_cargo_lock("Cargo.lock", "")), "no [[package]] entries");
    }

    #[test]
    fn storage_names_are_stable() {
        assert_eq!(
            Ecosystem::ALL.map(Ecosystem::as_str),
            ["cargo", "npm", "pypi", "golang"]
        );
        assert_eq!(
            [
                Scope::Prod,
                Scope::Dev,
                Scope::Optional,
                Scope::DevOptional,
                Scope::Peer
            ]
            .map(Scope::as_str),
            ["prod", "dev", "optional", "dev_optional", "peer"]
        );
        let git = Source::Git {
            url: "https://github.com/a/b".to_string(),
            rev: Some("abc".to_string()),
        };
        let sources = [
            Source::Registry(String::new()),
            git,
            Source::Local,
            Source::Other("file:x".to_string()),
        ];
        assert_eq!(
            sources.iter().map(Source::parts).collect::<Vec<_>>(),
            [
                ("registry", "", None),
                ("git", "https://github.com/a/b", Some("abc")),
                ("local", "", None),
                ("other", "file:x", None),
            ]
        );
    }

    #[test]
    fn package_queries_read_the_ecosystem_the_name_and_the_version() {
        let query = |ecosystem, name: &str, version: Option<&str>| {
            Some(PackageQuery {
                ecosystem,
                name: name.to_string(),
                version: version.map(str::to_string),
            })
        };
        assert_eq!(PackageQuery::parse("serde@1"), query(None, "serde", Some("1")));
        assert_eq!(
            PackageQuery::parse("npm:@types/node@20.1"),
            query(Some(Ecosystem::Npm), "@types/node", Some("20.1"))
        );
        assert_eq!(PackageQuery::parse("@types/node"), query(None, "@types/node", None));
        assert_eq!(
            PackageQuery::parse("pypi:Requests"),
            query(Some(Ecosystem::PyPI), "Requests", None)
        );
        for bad in [
            "", "@", "@/x", "serde@", "x@1@2", "go:x", "pypi:", "a b", "café", "x@1 2",
        ] {
            assert_eq!(PackageQuery::parse(bad), None, "{bad:?}");
        }
    }

    #[test]
    fn a_package_query_looks_up_each_ecosystems_normal_name() {
        let names = PackageQuery::parse("Foo_Bar.baz").expect("valid").names();
        assert_eq!(
            names,
            [
                (Ecosystem::Cargo, "foo-bar.baz".to_string()),
                (Ecosystem::Npm, "foo_bar.baz".to_string()),
                (Ecosystem::PyPI, "foo-bar-baz".to_string()),
                (Ecosystem::Go, "foo_bar.baz".to_string()),
            ]
        );
        assert_eq!(
            PackageQuery::parse("pypi:Foo_Bar").expect("valid").names(),
            [(Ecosystem::PyPI, "foo-bar".to_string())]
        );
    }

    #[test]
    fn a_version_matches_itself_and_the_versions_under_it() {
        let query = PackageQuery::parse("serde@1.0").expect("valid");
        assert!(query.matches_version(Some("1.0")));
        assert!(query.matches_version(Some("1.0.228")));
        assert!(!query.matches_version(Some("1.01.0")));
        assert!(!query.matches_version(Some("11.0.0")));
        assert!(!query.matches_version(None));
        let any = PackageQuery::parse("serde").expect("valid");
        assert!(any.matches_version(None) && any.matches_version(Some("2.0.0")));
    }

    #[test]
    fn dependency_files_name_the_ecosystem_they_list() {
        let cases = [
            ("Cargo.lock", Some(Ecosystem::Cargo)),
            ("web/yarn.lock", Some(Ecosystem::Npm)),
            ("bun.lockb", Some(Ecosystem::Npm)),
            ("npm-shrinkwrap.json", Some(Ecosystem::Npm)),
            ("poetry.lock", Some(Ecosystem::PyPI)),
            ("requirements/dev.txt", Some(Ecosystem::PyPI)),
            ("go.sum", Some(Ecosystem::Go)),
            ("Gemfile.lock", None),
            ("src/main.rs", None),
        ];
        for (path, ecosystem) in cases {
            assert_eq!(file_ecosystem(path), ecosystem, "{path}");
        }
    }

    const GO_MOD: &str = "module github.com/acme/tool\n\ngo 1.22\ntoolchain go1.22.4\n\nrequire github.com/google/uuid v1.6.0\n\nrequire (\n\tgithub.com/BurntSushi/toml v1.4.0\n\tgolang.org/x/sync v0.8.0 // indirect\n\t\"example.com/quoted\" v0.1.0\n)\n\nreplace github.com/BurntSushi/toml => ../toml\n\nreplace golang.org/x/sync v0.8.0 => github.com/fork/sync v0.8.1\n\nexclude golang.org/x/net v0.1.0\n";

    #[test]
    fn go_mod_requires_become_facts_with_their_sources() {
        let Parsed::Facts(facts) = parse_go_mod("go.mod", GO_MOD) else {
            panic!("parsed");
        };
        assert_eq!(
            facts
                .iter()
                .map(|f| (
                    f.name.as_str(),
                    f.written.as_str(),
                    f.version.as_deref(),
                    f.line,
                    &f.source
                ))
                .collect::<Vec<_>>(),
            [
                (
                    "github.com/google/uuid",
                    "github.com/google/uuid",
                    Some("v1.6.0"),
                    6,
                    &Source::Registry(String::new())
                ),
                (
                    "github.com/burntsushi/toml",
                    "github.com/BurntSushi/toml",
                    Some("v1.4.0"),
                    9,
                    &Source::Local
                ),
                (
                    "golang.org/x/sync",
                    "golang.org/x/sync",
                    Some("v0.8.0"),
                    10,
                    &Source::Other("github.com/fork/sync v0.8.1".to_string())
                ),
                (
                    "example.com/quoted",
                    "example.com/quoted",
                    Some("v0.1.0"),
                    11,
                    &Source::Registry(String::new())
                ),
            ]
        );
        assert!(facts.iter().all(|f| f.ecosystem == Ecosystem::Go && f.path == "go.mod"));
    }

    #[test]
    fn go_mod_refuses_what_it_does_not_know() {
        let reason = |text: &str| match parse_go_mod("go.mod", text) {
            Parsed::NotParsed { reason, .. } => reason,
            Parsed::Facts(_) => panic!("refused"),
        };
        assert_eq!(reason("module m\nfrobnicate x\n"), "line 2: unknown directive");
        assert_eq!(
            reason("module m\nrequire (\n\ta v1.0.0\n"),
            "line 2: a block never closed"
        );
        assert_eq!(
            reason("module m\nrequire a\n"),
            "line 2: a requirement needs a module path and a version"
        );
        // A go.mod without requirements is still read: it depends on nothing.
        assert_eq!(
            parse_go_mod("go.mod", "module m\n\ngo 1.22\n"),
            Parsed::Facts(Vec::new())
        );
        assert_eq!(Ecosystem::from_name("golang"), Some(Ecosystem::Go));
        assert_eq!(file_ecosystem("tools/go.mod"), Some(Ecosystem::Go));
    }

    #[test]
    fn index_urls_and_sparse_registries_lose_their_credentials() {
        let requirements = "--index-url https://user:s3cret@pypi.example.com/simple\nrequests==2.32.3\n";
        let Parsed::Facts(facts) = parse_requirements("requirements.txt", requirements) else {
            panic!("parsed");
        };
        assert_eq!(
            facts[0].source,
            Source::Registry("https://pypi.example.com/simple".to_string())
        );
        let lock = "version = 4\n\n[[package]]\nname = \"serde\"\nversion = \"1.0.0\"\nsource = \"sparse+https://user:s3cret@index.example.com/\"\n";
        let Parsed::Facts(facts) = parse_cargo_lock("Cargo.lock", lock) else {
            panic!("parsed");
        };
        assert_eq!(
            facts[0].source,
            Source::Registry("sparse+https://index.example.com/".to_string())
        );
    }
}
