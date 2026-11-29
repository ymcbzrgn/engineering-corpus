//! Reads the HEAD tree of a bare clone with gitoxide and keeps the files worth indexing.
//! Every skipped file names the rule that dropped it.

use std::collections::{HashMap, HashSet};
use std::fmt;
use std::path::Path;

use gix::objs::tree::EntryKind;
use gix::prelude::FindExt;

use crate::chunk::language;
use crate::read::is_safe_path;

/// Files larger than this are skipped, except source files, tests written in a programming language, and Markdown and
/// reStructuredText documents outside test folders, which may be as large as `MAX_SOURCE_FILE_BYTES`.
pub const MAX_FILE_BYTES: u64 = 300_000;
/// The cap for a file in a programming language. A long module holds answers a long changelog or data file does not,
/// and the minified and generated checks still drop bundles and machine output after the size check. A test in a test
/// folder (`TEST_DIRS`) has it too: of the 29 test files over the general cap in 58 local clones, 23 were hand-written
/// tests, 3 were vendored copies of googletest (`VENDORED_TEST_FRAMEWORKS`, which keep the general cap) and 3 were over
/// this cap. Data and Markdown in a test folder keep the general cap.
/// `read::MAX_READ_BYTES` is not below it, so every file the walk keeps can be read and searched.
pub const MAX_SOURCE_FILE_BYTES: u64 = 2_000_000;
/// The cap for a Markdown or reStructuredText file that is not in a test folder: a long README, spec or changelog is
/// hand-written prose that answers questions, where a long data file is not. It is the source cap, so the read and scan
/// limits above that one cover it too. Other text, configuration and data files keep `MAX_FILE_BYTES`, and the minified
/// and generated checks still drop what only looks like a document.
pub const MAX_DOC_FILE_BYTES: u64 = MAX_SOURCE_FILE_BYTES;
/// A document over `MAX_FILE_BYTES` with more lines than this is `too_large` however few bytes it has: its line windows
/// (one every 50 lines) are what is embedded, at about 1.6 chunks a second, and 40,000 lines are 800 windows, about eight
/// minutes. A file of ordinary prose reaches `MAX_DOC_FILE_BYTES` at some 30,000 lines, so this stops only a file of short
/// lines: 2,000,000 bytes of one-word lines are 40,000 windows or more.
pub const MAX_DOC_LINES: usize = 40_000;
/// A file over `MAX_FILE_BYTES` that is not a long document, and has more lines than this, is `too_large`: 100,000
/// lines are 2,000 windows, about twenty minutes of embedding. No file in 74 local clones has more than 46,251 lines,
/// so this stops only a data table or a generated file of short lines that the minified check cannot see.
pub const MAX_SOURCE_LINES: usize = 100_000;
/// A NUL byte in this many leading bytes marks a file as binary.
const BINARY_SNIFF_BYTES: usize = 8 * 1024;
const LFS_POINTER_MAX_BYTES: usize = 1024;
const LFS_POINTER_PREFIX: &[u8] = b"version https://git-lfs.github.com/spec/v1";
/// Minified-bundle heuristic: at least 2000 bytes, and a first line over 1000 bytes or an average line over 300.
const MINIFIED_MIN_BYTES: usize = 2000;
const MINIFIED_FIRST_LINE_BYTES: usize = 1000;
const MINIFIED_AVERAGE_LINE_BYTES: usize = 300;

/// A file is skipped when any parent directory has one of these names.
pub(crate) const EXCLUDED_DIRS: &[&str] = &[
    "node_modules",
    "vendor",
    "dist",
    "build",
    ".next",
    "out",
    "coverage",
    "__pycache__",
    "target",
    ".git",
    "third_party",
    "bower_components",
    ".venv",
    "venv",
];
pub(crate) const LOCKFILES: &[&str] = &[
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lock",
    "bun.lockb",
    "go.sum",
    "Cargo.lock",
    "poetry.lock",
    "Pipfile.lock",
    "uv.lock",
    "pdm.lock",
    "composer.lock",
    "Gemfile.lock",
    "mix.lock",
    "pubspec.lock",
    "Podfile.lock",
    "packages.lock.json",
    "flake.lock",
];
/// Matched against the whole lower-cased file name, so compound endings such as `.min.js` work.
const EXCLUDED_SUFFIXES: &[&str] = &[
    // images
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".bmp",
    ".ico",
    ".webp",
    ".avif",
    ".tif",
    ".tiff",
    ".psd",
    // audio and video
    ".mp3",
    ".wav",
    ".flac",
    ".ogg",
    ".m4a",
    ".mp4",
    ".mov",
    ".avi",
    ".mkv",
    ".webm",
    // archives and packages
    ".zip",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".xz",
    ".7z",
    ".rar",
    ".zst",
    ".jar",
    ".war",
    ".whl",
    ".egg",
    // fonts
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    // documents
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    // generated: test snapshots and Xcode project files
    ".snap",
    ".snapshot",
    ".pbxproj",
    // model weights and data files
    ".safetensors",
    ".bin",
    ".pt",
    ".pth",
    ".ckpt",
    ".onnx",
    ".h5",
    ".pb",
    ".tflite",
    ".gguf",
    ".npy",
    ".npz",
    ".pkl",
    ".pickle",
    ".parquet",
    ".arrow",
    ".feather",
    ".avro",
    ".orc",
    ".sqlite",
    ".sqlite3",
    ".db",
    // compiled code
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".a",
    ".o",
    ".obj",
    ".class",
    ".pyc",
    ".pyo",
    ".wasm",
    // bundles and source maps
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".chunk.js",
    ".map",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FileBlob {
    /// Repo-relative path with `/` separators.
    pub path: String,
    /// The git blob SHA-1, which doubles as a content hash.
    pub blob_sha: String,
    /// The file content. Always valid UTF-8: other files are skipped, so chunks stay lossless.
    pub text: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SkipReason {
    ExcludedDir,
    Lockfile,
    ExcludedSuffix,
    TooLarge,
    LfsPointer,
    Binary,
    NonUtf8Content,
    Minified,
    /// A licence or notice text: legal boilerplate, never a search answer. Licence detection reads it separately.
    LicenceText,
    /// Marked as generated in its first lines (`DO NOT EDIT`, `@generated`, ...), or a documentation aggregate named
    /// `llms-full` or `llms-txt`: it repeats what its source says.
    Generated,
    /// A translation catalogue (strings in an `i18n`, `l10n`, `locale(s)`, `translations` or `lang` folder): data,
    /// and every language repeats the same keys. A set of language modules written as code counts too
    /// (`translation_modules`).
    Translation,
    /// Documentation in another language (`docs/ko/`, `README_pt.md`, `guide.ja.md`): the engine is English only, so
    /// it answers no query and costs the most embedding time per useful hit.
    TranslatedDoc,
    Symlink,
    Submodule,
    NonUtf8Path,
    /// A path `corpus_read` refuses (`read::is_safe_path`): an empty, `.` or `..` component, a NUL, or more than 4,096
    /// bytes. Git stores such names, and a file kept under one would be found by search and never readable.
    UnsafePath,
}

impl SkipReason {
    /// A stable snake_case name for reports.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::ExcludedDir => "excluded_dir",
            Self::Lockfile => "lockfile",
            Self::ExcludedSuffix => "excluded_suffix",
            Self::TooLarge => "too_large",
            Self::LfsPointer => "lfs_pointer",
            Self::Binary => "binary",
            Self::NonUtf8Content => "non_utf8_content",
            Self::Minified => "minified",
            Self::LicenceText => "licence_text",
            Self::Translation => "translation",
            Self::TranslatedDoc => "translated_doc",
            Self::Generated => "generated",
            Self::Symlink => "symlink",
            Self::Submodule => "submodule",
            Self::NonUtf8Path => "non_utf8_path",
            Self::UnsafePath => "unsafe_path",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Skipped {
    /// Repo-relative path; lossy for non-UTF-8 paths.
    pub path: String,
    pub reason: SkipReason,
}

#[derive(Debug)]
pub struct Walk {
    pub head_commit: String,
    /// The head commit's committer date in ISO 8601 with its offset (`2026-10-30T12:34:56+03:00`); None when the commit
    /// records no readable time.
    pub head_commit_date: Option<String>,
    /// Sorted by path.
    pub files: Vec<FileBlob>,
    /// Sorted by path.
    pub skipped: Vec<Skipped>,
}

#[derive(Debug)]
pub struct WalkError(gix::Error);

impl fmt::Display for WalkError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "cannot read the git tree: {}", self.0)
    }
}

impl std::error::Error for WalkError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        Some(&self.0)
    }
}

impl From<gix::Error> for WalkError {
    fn from(err: gix::Error) -> Self {
        Self(err)
    }
}

/// Walks the HEAD tree of the repository at `repo_dir` (bare or not).
pub fn walk(repo_dir: &Path) -> Result<Walk, WalkError> {
    let repo = gix::open(repo_dir)?;
    let commit = repo.head_commit()?;
    let head_commit = commit.id.to_string();
    let head_commit_date = commit
        .time()
        .ok()
        .and_then(|time| time.format(gix::date::time::format::ISO8601_STRICT).ok());
    let mut recorder = gix::traverse::tree::Recorder::default();
    commit.tree()?.traverse().breadthfirst(&mut recorder)?;

    let modules = translation_modules(
        recorder
            .records
            .iter()
            .filter(|entry| matches!(entry.mode.kind(), EntryKind::Blob | EntryKind::BlobExecutable))
            .filter_map(|entry| std::str::from_utf8(&entry.filepath).ok()),
    );
    let mut files = Vec::new();
    let mut skipped = Vec::new();
    let mut buf = Vec::new();
    for entry in &recorder.records {
        let kind = entry.mode.kind();
        if matches!(kind, EntryKind::Tree) {
            continue;
        }
        let Ok(path) = std::str::from_utf8(&entry.filepath) else {
            let path = String::from_utf8_lossy(&entry.filepath).into_owned();
            skipped.push(Skipped {
                path,
                reason: SkipReason::NonUtf8Path,
            });
            continue;
        };
        let by_entry = match kind {
            EntryKind::Link => Some(SkipReason::Symlink),
            EntryKind::Commit => Some(SkipReason::Submodule),
            _ if !is_safe_path(path) => Some(SkipReason::UnsafePath),
            _ => skip_by_path(path).or_else(|| modules.contains(path).then_some(SkipReason::Translation)),
        };
        if let Some(reason) = by_entry {
            skipped.push(Skipped {
                path: path.to_owned(),
                reason,
            });
            continue;
        }
        if repo.find_header(entry.oid)?.size() > size_cap(path) {
            skipped.push(Skipped {
                path: path.to_owned(),
                reason: SkipReason::TooLarge,
            });
            continue;
        }
        let data = repo.objects.find_blob(&entry.oid, &mut buf)?.data;
        match text_worth_indexing(data) {
            Ok(text) if exceeds_line_ceiling(path, text) => skipped.push(Skipped {
                path: path.to_owned(),
                reason: SkipReason::TooLarge,
            }),
            Ok(text) => files.push(FileBlob {
                path: path.to_owned(),
                blob_sha: entry.oid.to_string(),
                text: text.to_owned(),
            }),
            Err(reason) => skipped.push(Skipped {
                path: path.to_owned(),
                reason,
            }),
        }
    }
    files.sort_by(|a, b| a.path.cmp(&b.path));
    skipped.sort_by(|a, b| a.path.cmp(&b.path));
    Ok(Walk {
        head_commit,
        head_commit_date,
        files,
        skipped,
    })
}

/// Folder names that hold tests, fixtures or specs. Linguist's `vendor.yml` treats `testdata/` and `test/fixtures/`
/// the same way.
const TEST_DIRS: [&str; 6] = ["test", "tests", "__tests__", "testdata", "spec", "fixtures"];

/// File names that start like a vendored copy of a C++ test framework (`gtest.h`, `gmock-gtest-all.cc`): a test folder
/// holds them beside the project's own tests, and they are thousands of lines of someone else's code. The list is what the
/// 58 local clones showed, not a catalogue of frameworks: an unknown one is indexed, which costs search noise, not safety.
const VENDORED_TEST_FRAMEWORKS: [&str; 2] = ["gtest", "gmock"];

/// Whether a folder in the path (never the file's own name) is named like one of `TEST_DIRS`, in any letter case.
fn in_test_folder(path: &str) -> bool {
    path.rsplit_once('/').is_some_and(|(dirs, _)| {
        dirs.split('/')
            .any(|dir| TEST_DIRS.iter().any(|test_dir| dir.eq_ignore_ascii_case(test_dir)))
    })
}

/// Whether `path`, which is in a test folder, is a test in a programming language that may have the source cap: not
/// Markdown or reStructuredText, whose cap is the document rule's, and not a vendored test framework.
fn is_test_source(path: &str) -> bool {
    let name = path.rsplit('/').next().unwrap_or(path).to_ascii_lowercase();
    !matches!(language(path), "Markdown" | "reStructuredText")
        && !VENDORED_TEST_FRAMEWORKS.iter().any(|stem| name.starts_with(stem))
}

/// Whether `path` is a Markdown or reStructuredText file outside a test folder (`in_test_folder`).
fn is_long_document(path: &str) -> bool {
    matches!(language(path), "Markdown" | "reStructuredText") && !in_test_folder(path)
}

/// The most bytes the walk reads of `path`: the source cap for a file in a programming language (a test in a test folder
/// too, unless it is a vendored framework) and the document cap for Markdown and reStructuredText outside test folders,
/// and the general cap for any other text, configuration or data file and for anything else in a test folder.
fn size_cap(path: &str) -> u64 {
    if is_long_document(path) {
        MAX_DOC_FILE_BYTES
    } else if matches!(
        language(path),
        "Text" | "TOML" | "YAML" | "JSON" | "HTML" | "CSS" | "SCSS" | "SQL" | "XML" | "SVG"
    ) || (in_test_folder(path) && !is_test_source(path))
    {
        MAX_FILE_BYTES
    } else {
        MAX_SOURCE_FILE_BYTES
    }
}

/// Whether `text`, the content of the file at `path`, has too many lines to embed: a long document over
/// `MAX_DOC_LINES`, any other file over `MAX_SOURCE_LINES`. Only a file over `MAX_FILE_BYTES` is judged: a smaller one
/// was always kept.
fn exceeds_line_ceiling(path: &str, text: &str) -> bool {
    let ceiling = if is_long_document(path) {
        MAX_DOC_LINES
    } else {
        MAX_SOURCE_LINES
    };
    text.len() as u64 > MAX_FILE_BYTES && text.bytes().filter(|byte| *byte == b'\n').count() > ceiling
}

fn skip_by_path(path: &str) -> Option<SkipReason> {
    let (dirs, name) = path.rsplit_once('/').map_or(("", path), |(dirs, name)| (dirs, name));
    if !dirs.is_empty() && dirs.split('/').any(|dir| EXCLUDED_DIRS.contains(&dir)) {
        return Some(SkipReason::ExcludedDir);
    }
    if LOCKFILES.contains(&name) {
        return Some(SkipReason::Lockfile);
    }
    let lower = name.to_ascii_lowercase();
    if EXCLUDED_SUFFIXES.iter().any(|suffix| lower.ends_with(suffix)) {
        return Some(SkipReason::ExcludedSuffix);
    }
    if is_licence_text(dirs, name, &lower) {
        return Some(SkipReason::LicenceText);
    }
    if is_translation(dirs, &lower) {
        return Some(SkipReason::Translation);
    }
    if is_translated_doc(dirs, &lower) {
        return Some(SkipReason::TranslatedDoc);
    }
    if is_docs_aggregate(&lower) {
        return Some(SkipReason::Generated);
    }
    None
}

/// The marks code generators put in a file's first lines: Go's `Code generated ... DO NOT EDIT.`, Dart's `GENERATED
/// CODE - DO NOT MODIFY BY HAND`, `@generated`, `automatically generated`. A bare `DO NOT EDIT` is not enough.
fn is_generated(text: &str) -> bool {
    let head = text.lines().take(5).collect::<Vec<_>>().join("\n").to_ascii_lowercase();
    let marks = [
        "@generated",
        "code generated by",
        "automatically generated",
        "auto-generated",
        "autogenerated",
    ];
    marks.iter().any(|mark| head.contains(mark))
        || (head.contains("generated") && (head.contains("do not edit") || head.contains("do not modify")))
}

/// Whether `lower`, a file name in lower case, is a documentation aggregate: `llms-full` or `llms-txt` with a document
/// extension. A documentation tool concatenates a whole site's pages into one such file, so it repeats pages that are
/// indexed on their own, and for a scraped site it is somebody else's text under this repo's licence. A project's own
/// short `llms.txt` index stays: it is first-party. The name is matched whole, so a test file `llms-txt.test.mjs` or a
/// page `llms-full-guide.md` is not an aggregate.
fn is_docs_aggregate(lower: &str) -> bool {
    const STEMS: [&str; 2] = ["llms-full", "llms-txt"];
    const EXTENSIONS: [&str; 4] = ["md", "mdx", "markdown", "txt"];
    lower
        .rsplit_once('.')
        .is_some_and(|(stem, extension)| STEMS.contains(&stem) && EXTENSIONS.contains(&extension))
}

/// A strings file inside a translation folder. Code there (`src/i18n/index.ts`, say) is kept.
fn is_translation(dirs: &str, lower: &str) -> bool {
    const FOLDERS: [&str; 6] = ["i18n", "l10n", "locale", "locales", "translations", "lang"];
    const DATA: [&str; 9] = [
        ".json",
        ".arb",
        ".po",
        ".pot",
        ".yaml",
        ".yml",
        ".properties",
        ".strings",
        ".xliff",
    ];
    dirs.split('/')
        .any(|dir| FOLDERS.contains(&dir.to_ascii_lowercase().as_str()))
        && DATA.iter().any(|suffix| lower.ends_with(suffix))
}

/// Folders whose language modules are translation catalogues. `lang` is not one of them: for code it also holds
/// language grammars.
const MODULE_FOLDERS: [&str; 5] = ["i18n", "l10n", "locale", "locales", "translations"];
/// The programming languages a catalogue is written in when it is code (`de.ts`, `pt_BR.py`): the ones the web, mobile and
/// server translation systems use. A language not listed here keeps today's rule.
const MODULE_LANGUAGES: [&str; 14] = [
    "TypeScript",
    "TSX",
    "JavaScript",
    "JSX",
    "Python",
    "Ruby",
    "PHP",
    "Go",
    "Kotlin",
    "Swift",
    "Dart",
    "Java",
    "C#",
    "Elixir",
];

/// The paths, out of `paths`, of translation catalogues written as code: `is_translation` cannot see them, because it
/// lists data suffixes only. A file counts when it sits under a translation folder (`MODULE_FOLDERS`), is written in one of
/// `MODULE_LANGUAGES`, is named by a non-English language code (`de.ts`, `zh-CN.ts`, `pt_BR.py`), and has at least two
/// other files named that way in its own folder: a set of catalogues, never a lone `zh.ts` beside `en.ts`. The English
/// catalogue is where the strings come from and stays. Every language repeats the same keys, so a set costs embedding time
/// (the engine is English only) and answers no query; measured on 58 local clones, 43 files of about 2,600 chunks, in
/// three repos.
fn translation_modules<'a>(paths: impl IntoIterator<Item = &'a str>) -> HashSet<&'a str> {
    let mut folders: HashMap<&str, Vec<&str>> = HashMap::new();
    for path in paths {
        let (dirs, name) = path.rsplit_once('/').map_or(("", path), |(dirs, name)| (dirs, name));
        let named_by_a_language = name
            .rsplit_once('.')
            .is_some_and(|(stem, _)| language_of(&stem.to_ascii_lowercase(), false).is_some());
        if named_by_a_language {
            folders.entry(dirs).or_default().push(path);
        }
    }
    folders
        .into_iter()
        .filter(|(dirs, files)| {
            files.len() > 2
                && dirs
                    .split('/')
                    .any(|dir| MODULE_FOLDERS.contains(&dir.to_ascii_lowercase().as_str()))
        })
        .flat_map(|(_, files)| files)
        .filter(|path| MODULE_LANGUAGES.contains(&language(path)))
        .collect()
}

/// Prose written in another language, in one of three shapes. Only documentation files are looked at: code in a
/// language folder (`docs/de/example.py`) stays.
/// - a language folder under a documentation or locale folder: `docs/ko/`, `docs/locales/ar/`, `website/i18n/zh-Hans/`,
///   `src/content/zh/`, `docs/source/ko/`. A folder named like a code that is also an ordinary word (`it`, `id`, `no`,
///   `ca`, `cs`, `et`) is not taken for a language, and a top-level `pt/` is a package, not a translation;
/// - `README`, `CHANGELOG`, `CONTRIBUTING`, `CODE_OF_CONDUCT` or `SECURITY` with a language after a dot, an
///   underscore or a hyphen: `README_pt-BR.md`, `README.zh-CN.md`, `CHANGELOG_zh.md`. Here a country code stands for its
///   language too (`README_CN.md`, `README_JP.md`), which a folder name never does: a top-level `cn/` can be source;
/// - `<name>.<language>.<ext>`: `guide.ja.md`.
///
/// English (`en`, `en-US`) is never a translation.
fn is_translated_doc(dirs: &str, lower: &str) -> bool {
    const DOC_EXTENSIONS: [&str; 6] = [".md", ".mdx", ".markdown", ".rst", ".txt", ".adoc"];
    // Folders whose language subfolders are translations.
    const PARENTS: [&str; 16] = [
        "docs",
        "doc",
        "documentation",
        "i18n",
        "l10n",
        "locale",
        "locales",
        "translation",
        "translations",
        "lang",
        "languages",
        "content",
        "site",
        "website",
        "wiki",
        "gitbooks",
    ];
    // Sphinx and Hugging Face keep them in `docs/source/<language>/`.
    const DOC_ROOTS: [&str; 3] = ["docs", "doc", "documentation"];
    const STEMS: [&str; 5] = ["readme", "changelog", "contributing", "code_of_conduct", "security"];
    // Codes that are also ordinary folder names: not read as a language when they name a folder.
    const AMBIGUOUS_FOLDERS: [&str; 7] = ["ca", "cs", "et", "id", "it", "ml", "no"];

    let Some(extension) = DOC_EXTENSIONS.iter().find(|extension| lower.ends_with(**extension)) else {
        return false;
    };
    let stem = &lower[..lower.len() - extension.len()];

    let folders: Vec<String> = dirs.split('/').map(str::to_ascii_lowercase).collect();
    for (i, folder) in folders.iter().enumerate().skip(1) {
        let Some(language) = language_of(folder, false) else {
            continue;
        };
        if AMBIGUOUS_FOLDERS.contains(&language) {
            continue;
        }
        let parent = folders[i - 1].as_str();
        let under_docs = parent == "source" && i >= 2 && DOC_ROOTS.contains(&folders[i - 2].as_str());
        if PARENTS.contains(&parent) || under_docs {
            return true;
        }
    }

    if let Some((name, tail)) = stem.rsplit_once('.')
        && !name.is_empty()
        && language_of(tail, false).is_some()
    {
        return true;
    }
    STEMS.iter().any(|known| {
        stem.strip_prefix(known)
            .and_then(|rest| rest.strip_prefix(['.', '_', '-']))
            .is_some_and(|code| language_of(code, true).is_some())
    })
}

/// The language of a code like `pt`, `pt-br`, `zh_tw` or `zh-hans` (already lower case): a two-letter ISO 639-1 code of a
/// language documentation is translated into, with an optional region or script. `en` is not one of them. With
/// `country_codes`, the codes READMEs use for a language they are not (`cn`, `jp`, `kr`, `tw`, `ua`, `br`) count too.
fn language_of(code: &str, country_codes: bool) -> Option<&'static str> {
    const COUNTRIES: &[&str] = &["br", "cn", "jp", "kr", "tw", "ua"];
    const LANGUAGES: &[&str] = &[
        "ar", "bg", "bn", "ca", "cs", "da", "de", "el", "es", "et", "fa", "fi", "fr", "he", "hi", "hr", "hu", "id",
        "it", "ja", "ka", "ko", "lt", "lv", "ml", "ms", "nl", "no", "pl", "pt", "ro", "ru", "sk", "sl", "sr", "sv",
        "ta", "te", "th", "tr", "uk", "ur", "vi", "zh",
    ];
    let (base, region) = match code.split_once(['-', '_']) {
        Some((base, region)) => (base, Some(region)),
        None => (code, None),
    };
    let plain_region = |region: &str| {
        (region.len() == 2 && region.bytes().all(|b| b.is_ascii_lowercase()))
            || matches!(region, "hans" | "hant" | "latn" | "cyrl")
    };
    if region.is_some_and(|region| !plain_region(region)) {
        return None;
    }
    LANGUAGES
        .iter()
        .chain(COUNTRIES.iter().filter(|_| country_codes))
        .copied()
        .find(|language| *language == base)
}

/// `LICENSE`, `LICENSE-MIT`, `COPYING.LESSER`, `NOTICE.md`, `LICENSES/MIT.txt` and the like. Embedded, such a file is
/// mostly the chunk header, so a query that matches the repo name ranks it first. `license.rs` is code and stays.
/// Whether `path` names a licence text, wherever it sits: the rules above can skip it for other reasons first.
pub(crate) fn is_licence_path(path: &str) -> bool {
    let (dirs, name) = path.rsplit_once('/').map_or(("", path), |(dirs, name)| (dirs, name));
    is_licence_text(dirs, name, &name.to_ascii_lowercase())
}

fn is_licence_text(dirs: &str, name: &str, lower: &str) -> bool {
    const LEGAL_STEMS: [&str; 9] = [
        "license",
        "licence",
        "licenses",
        "licences",
        "copying",
        "copyright",
        "unlicense",
        "notice",
        "patents",
    ];
    let parent = dirs.rsplit('/').next().unwrap_or(dirs);
    let in_licences_dir = parent.eq_ignore_ascii_case("licenses") || parent.eq_ignore_ascii_case("licences");
    let stem = lower.split(['.', '-']).next().unwrap_or(lower);
    (in_licences_dir || LEGAL_STEMS.contains(&stem))
        && matches!(language(name), "Text" | "Markdown" | "reStructuredText")
}

/// Returns the file's text if it is worth indexing, or the rule that drops it.
fn text_worth_indexing(data: &[u8]) -> Result<&str, SkipReason> {
    if data.len() < LFS_POINTER_MAX_BYTES && data.starts_with(LFS_POINTER_PREFIX) {
        return Err(SkipReason::LfsPointer);
    }
    if data[..data.len().min(BINARY_SNIFF_BYTES)].contains(&0) {
        return Err(SkipReason::Binary);
    }
    let text = std::str::from_utf8(data).map_err(|_| SkipReason::NonUtf8Content)?;
    if is_minified(data) {
        return Err(SkipReason::Minified);
    }
    if is_generated(text) {
        return Err(SkipReason::Generated);
    }
    Ok(text)
}

fn is_minified(data: &[u8]) -> bool {
    if data.len() < MINIFIED_MIN_BYTES {
        return false;
    }
    let first_line = data.iter().position(|&b| b == b'\n').unwrap_or(data.len());
    let newlines = data.iter().filter(|&&b| b == b'\n').count();
    let lines = newlines + usize::from(data.last() != Some(&b'\n'));
    first_line > MINIFIED_FIRST_LINE_BYTES || data.len() / lines.max(1) > MINIFIED_AVERAGE_LINE_BYTES
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn source_files_get_the_higher_cap_and_documents_and_data_keep_the_general_one() {
        for path in [
            "src/a.py",
            "web/App.tsx",
            "crates/x/src/lib.rs",
            "Makefile",
            "build.gradle",
            "api.proto",
            "packages/workflows/src/dag-executor.ts",
            "packages/cli/src/index.ts",
            // The marker is in the file's name, not in a folder: it keeps the source cap.
            "packages/workflows/src/dag-executor.test.ts",
            "src/test_helpers/util.py",
            "src/latest/a.py",
            "src/contest/a.py",
            "src/testing/a.py",
            "src/specs/a.rb",
        ] {
            assert_eq!(size_cap(path), MAX_SOURCE_FILE_BYTES, "{path}");
        }
        for path in [
            "notes.txt",
            "NOTES",
            "docs/page.mdx",
            "docs/dump.weird",
            "data/openapi.json",
            "conf/app.yaml",
            "conf/app.toml",
            "site/index.html",
            "assets/icon.svg",
            "db/schema.sql",
            "style/main.css",
            "style/main.SCSS",
            "pom.xml",
        ] {
            assert_eq!(size_cap(path), MAX_FILE_BYTES, "{path}");
        }
    }

    #[test]
    fn markdown_and_restructuredtext_outside_test_folders_get_the_document_cap() {
        for path in [
            "README.md",
            "CHANGELOG.md",
            "docs/spec.rst",
            "notes.markdown",
            "pkg/docs/Guide.MD",
        ] {
            assert_eq!(size_cap(path), MAX_DOC_FILE_BYTES, "{path}");
        }
        // In a test folder, and any other kind of text, the general cap stays.
        for path in [
            "tests/fixtures/big.md",
            "spec/api.rst",
            "docs/testdata/x.md",
            "notes.txt",
            "docs/a.mdx",
        ] {
            assert_eq!(size_cap(path), MAX_FILE_BYTES, "{path}");
        }
    }

    #[test]
    fn the_line_ceiling_judges_only_long_documents_over_the_general_cap() {
        let short_lines = |lines: usize| "a\n".repeat(lines);
        let over_cap = |lines: usize| format!("{}{}", "x".repeat(MAX_FILE_BYTES as usize), short_lines(lines));
        // At the ceiling a document is kept; one line more is not.
        assert!(!exceeds_line_ceiling("a.md", &over_cap(MAX_DOC_LINES - 1)));
        assert!(exceeds_line_ceiling("a.md", &over_cap(MAX_DOC_LINES + 1)));
        // Not a document, or a test folder, or under the general cap: never judged.
        assert!(!exceeds_line_ceiling("a.txt", &over_cap(MAX_DOC_LINES + 1)));
        assert!(!exceeds_line_ceiling("tests/a.md", &over_cap(MAX_DOC_LINES + 1)));
        assert!(!exceeds_line_ceiling("a.md", &short_lines(MAX_DOC_LINES + 1)));
    }

    #[test]
    fn a_source_file_over_the_general_cap_is_judged_by_its_own_line_ceiling() {
        let short_lines = |lines: usize| "a\n".repeat(lines);
        let over_cap = |lines: usize| format!("{}{}", "x".repeat(MAX_FILE_BYTES as usize), short_lines(lines));
        assert!(!exceeds_line_ceiling("a.c", &over_cap(MAX_SOURCE_LINES - 1)));
        assert!(exceeds_line_ceiling("a.c", &over_cap(MAX_SOURCE_LINES + 1)));
        // A real 46,000-line header is between the two ceilings and stays.
        assert!(!exceeds_line_ceiling("a.c", &over_cap(46_251)));
        // Under the general cap a file is never judged.
        assert!(!exceeds_line_ceiling("a.c", &short_lines(MAX_SOURCE_LINES + 1)));
    }

    #[test]
    fn the_document_cap_is_the_source_cap() {
        assert_eq!(MAX_DOC_FILE_BYTES, MAX_SOURCE_FILE_BYTES);
    }

    #[test]
    fn a_test_in_a_test_folder_has_the_source_cap_but_vendored_frameworks_data_and_markdown_do_not() {
        for path in [
            "tests/test_channels.py",
            "src/test/java/Big.java",
            "web/__tests__/app.tsx",
            "pkg/testdata/big.go",
            "spec/models/user_spec.rb",
            "app/fixtures/data.py",
            "Tests/Core/Big.swift",
            "a/Test/b/c.cs",
            "test/format_test.cc",
            "test/gtest_helpers_are_not_the_framework/x.cc",
        ] {
            assert_eq!(size_cap(path), MAX_SOURCE_FILE_BYTES, "{path}");
        }
        for path in [
            "test/gtest/gmock-gtest-all.cc",
            "test/gtest/gtest.h",
            "test/gtest/gmock/gmock.h",
            "Test/GTest.h",
            "tests/fixtures/big.json",
            "tests/data/big.yaml",
            "tests/notes.txt",
            "tests/page.html",
            "spec/api.rst",
            "tests/fixtures/big.md",
            "tests/dump.weird",
        ] {
            assert_eq!(size_cap(path), MAX_FILE_BYTES, "{path}");
        }
    }

    #[test]
    fn the_source_cap_is_above_the_general_one() {
        const { assert!(MAX_SOURCE_FILE_BYTES > MAX_FILE_BYTES) };
    }

    #[test]
    fn excluded_dirs_match_parent_directories_only() {
        assert_eq!(skip_by_path("node_modules/a.js"), Some(SkipReason::ExcludedDir));
        assert_eq!(skip_by_path("src/vendor/a.go"), Some(SkipReason::ExcludedDir));
        // A file named like an excluded directory is kept.
        assert_eq!(skip_by_path("build"), None);
        assert_eq!(skip_by_path("src/build"), None);
    }

    #[test]
    fn suffixes_match_the_whole_file_name_case_insensitively() {
        assert_eq!(skip_by_path("public/app.min.js"), Some(SkipReason::ExcludedSuffix));
        assert_eq!(skip_by_path("LOGO.PNG"), Some(SkipReason::ExcludedSuffix));
        assert_eq!(skip_by_path("src/minimal.js"), None);
    }

    #[test]
    fn licence_texts_are_skipped_but_licence_code_is_kept() {
        for name in [
            "LICENSE",
            "license",
            "LICENSE-MIT",
            "LICENSE.txt",
            "LICENSE.md",
            "COPYING",
            "COPYING.LESSER",
            "UNLICENSE",
            "docs/NOTICE",
            "LICENSES/MIT.txt",
        ] {
            assert_eq!(skip_by_path(name), Some(SkipReason::LicenceText), "{name}");
        }
        for name in [
            "src/license.rs",
            "lib/license-checker.js",
            "notice.py",
            "src/licenses/mit.py",
        ] {
            assert_eq!(skip_by_path(name), None, "{name}");
        }
    }

    #[test]
    fn translation_catalogues_are_skipped_but_their_code_is_kept() {
        for path in [
            "app/assets/i18n/de.json",
            "config/locales/fr.yml",
            "res/l10n/app_en.arb",
            "Translations/x.po",
        ] {
            assert_eq!(skip_by_path(path), Some(SkipReason::Translation), "{path}");
        }
        for path in [
            "src/i18n/index.ts",
            "src/locales.json",
            "i18n.json",
            "docs/translations.md",
        ] {
            assert_eq!(skip_by_path(path), None, "{path}");
        }
    }

    #[test]
    fn language_modules_in_a_translation_folder_are_translations_only_as_a_set() {
        let set = |paths: &[&'static str]| {
            let mut found: Vec<&str> = translation_modules(paths.iter().copied()).into_iter().collect();
            found.sort_unstable();
            found
        };
        // Three or more language-named files in one translation folder: the non-English code modules among them.
        assert_eq!(
            set(&[
                "app/i18n/de.ts",
                "app/i18n/fr.ts",
                "app/i18n/es.ts",
                "app/i18n/en.ts",
                "app/i18n/index.ts"
            ]),
            ["app/i18n/de.ts", "app/i18n/es.ts", "app/i18n/fr.ts"]
        );
        // A lone module, or one beside a single other translation, is kept; so is a set under `lang` or an ordinary folder.
        assert!(set(&["i18n/zh.ts", "i18n/en.ts"]).is_empty());
        assert!(set(&["i18n/de.ts", "i18n/fr.ts", "i18n/en.ts"]).is_empty());
        assert!(set(&["lang/de.ts", "lang/fr.ts", "lang/es.ts"]).is_empty());
        assert!(set(&["src/de.ts", "src/fr.ts", "src/es.ts"]).is_empty());
        // Siblings must share the folder, in any letter case of its name.
        assert!(set(&["i18n/de.ts", "app/i18n/fr.ts", "lib/i18n/es.ts"]).is_empty());
        assert_eq!(set(&["Locales/de.ts", "Locales/fr.ts", "Locales/es.ts"]).len(), 3);
        // A language the rule does not list, and a name that is not a language code, are not modules.
        assert!(set(&["l10n/de.rs", "l10n/fr.rs", "l10n/es.rs"]).is_empty());
        assert_eq!(
            set(&[
                "locales/pt_BR.py",
                "locales/de.py",
                "locales/es.py",
                "locales/__init__.py",
                "locales/en.py"
            ]),
            ["locales/de.py", "locales/es.py", "locales/pt_BR.py"]
        );
        // A name with no extension is not a module: `de` could be anything.
        assert!(set(&["i18n/de", "i18n/fr", "i18n/es"]).is_empty());
    }

    #[test]
    fn translated_docs_are_skipped() {
        // Documentation written in another language: a language folder under a docs or locale folder (Docusaurus, VitePress,
        // Sphinx, Starlight), `README_pt.md` and its kin, and `guide.ja.md`. The engine is English only.
        for path in [
            "docs/ko/guide/a.md",
            "docs/zh-CN/a.mdx",
            "docs/pt-BR/CONTRIBUTING.md",
            "docs/locales/ar/ai/mcp-server.md",
            "docs/locales/ko/changelog.md",
            "docs/source/ko/accelerate.md",
            "website/i18n/zh-Hans/docusaurus-plugin-content-docs/current/a.md",
            "frontend/src/content/zh/application/index.mdx",
            "README_pt.md",
            "README_pt-BR.md",
            "README.zh-CN.md",
            "README-ja.md",
            "READMEs/README.es-ES.md",
            "readme_i18n/README_it_IT.md",
            "README_it.md",
            "CHANGELOG_zh.md",
            "i18n/README_ar.md",
            "i18n/README_te.md",
            "readme_i18n/README_ml_IN.md",
            "docs/superpowers/specs/design.zh.md",
            "guide.ja.rst",
            // Scrapling's layout: `docs/locales/<language>/` and `docs/README_<code>.md`, where some codes are countries
            // (CN, JP, KR, TW), not languages.
            "docs/locales/pt-BR/ai/mcp-server.md",
            "docs/README_AR.md",
            "docs/README_CN.md",
            "docs/README_JP.md",
            "docs/README_PT_BR.md",
            "README_KR.md",
            "README.zh-TW.md",
        ] {
            assert_eq!(
                skip_by_path(path).map(SkipReason::as_str),
                Some("translated_doc"),
                "{path}"
            );
        }
    }

    #[test]
    fn english_docs_and_ordinary_folders_are_not_taken_for_translations() {
        for path in [
            "README.md",
            "docs/guide.md",
            "docs/en/a.md",
            "docs/en-US/a.md",
            "docs/source/en/a.md",
            "docs/source/api/a.md",
            "README_en.md",
            "README_NOTES.md",
            "how-to-do-it.md",
            "docs/id-generation.md",
            // Language codes that are also folder names: kept as folders, however plausible a translation.
            "docs/it/a.md",
            "docs/id/a.md",
            "docs/no/a.md",
            "docs/ca/a.md",
            "docs/cs/a.md",
            "docs/ui/a.md",
            "docs/api/db/a.md",
            "docs/ml/a.md",
            // A country code names a translated README, never a folder: `cn/` and `jp/` can be source code.
            "cn/README.md",
            "jp/notes.md",
            "src/cn/guide.md",
            "README_cn_notes.md",
            // Only documentation is a translated doc: code in a language folder stays.
            "docs/de/example.py",
            "src/de/mod.rs",
            // Not under a docs or locale folder: a top-level `pt/` is a package, not a translation.
            "it/README.md",
            "pt/README.md",
            "src/pt/notes.md",
        ] {
            assert_eq!(skip_by_path(path), None, "{path}");
        }
    }

    #[test]
    fn a_locale_folder_keeps_its_data_rule_and_adds_the_doc_rule() {
        // Strings stay a translation catalogue; prose in the same folders is a translated doc.
        assert_eq!(
            skip_by_path("docs/locales/ko/strings.json"),
            Some(SkipReason::Translation)
        );
        assert_eq!(skip_by_path("config/locales/fr.yml"), Some(SkipReason::Translation));
        assert_eq!(
            skip_by_path("docs/locales/ko/changelog.md").map(SkipReason::as_str),
            Some("translated_doc")
        );
    }

    #[test]
    fn test_snapshots_and_xcode_projects_are_skipped() {
        for path in [
            "tests/__snapshots__/a.test.ts.snap",
            "tests/b.snapshot",
            "App.xcodeproj/project.pbxproj",
        ] {
            assert_eq!(skip_by_path(path), Some(SkipReason::ExcludedSuffix), "{path}");
        }
    }

    #[test]
    fn llms_full_and_llms_txt_pages_are_generated_documentation_aggregates() {
        for path in [
            "llms-full.txt",
            "public/llms-full.txt",
            "docs/LLMS-FULL.TXT",
            "references/llms-full.md",
            "references/llms-txt.md",
            "site/llms-txt.txt",
            "site/llms-full.mdx",
            "site/llms-txt.markdown",
        ] {
            assert_eq!(skip_by_path(path).map(SkipReason::as_str), Some("generated"), "{path}");
        }
    }

    #[test]
    fn other_llms_names_are_not_aggregates() {
        for path in [
            // The projects' own short indexes stay: first-party, small and useful to an agent.
            "llms.txt",
            "docs/llms.txt",
            "references/llms.md",
            // A prefix or a different extension is something else: tests, code, templates, other pages.
            "test/llms-txt.test.mjs",
            "src/pages/llms.txt.ts",
            "blog/src/llms-blog.njk",
            "docs/llms-full-guide.md",
            "docs/llms-fullstack.txt",
            "docs/llms-full/index.md",
            "src/llms-full.ts",
            "references/other.md",
        ] {
            assert_eq!(skip_by_path(path), None, "{path}");
        }
    }

    #[test]
    fn files_marked_as_generated_are_recognised() {
        for head in [
            "// Code generated by protoc-gen-go. DO NOT EDIT.\npackage x\n",
            "// GENERATED CODE - DO NOT MODIFY BY HAND\npart of 'a.dart';\n",
            "/// Generated file. Do not edit.\n",
            "# @generated by a build tool\n",
            "// This file is automatically generated.\n",
        ] {
            assert!(is_generated(head), "{head}");
        }
        let later = format!("{}// Code generated by x. DO NOT EDIT.\n", "fn a() {}\n".repeat(5));
        for head in [
            "// generated ids stay stable\nfn x() {}\n",
            "fn main() {}\n// DO NOT EDIT below\n",
            &later,
        ] {
            assert!(!is_generated(head), "{head}");
        }
    }

    #[test]
    fn minified_needs_size_and_long_lines() {
        assert!(!is_minified(&vec![b'x'; 1999]));
        assert!(is_minified(&[vec![b'x'; 2500], b"\nshort\n".to_vec()].concat()));
        assert!(is_minified(&[b"a\n".to_vec(), vec![b'x'; 2000]].concat()));
        let normal: Vec<u8> = b"let x = 1;\n".repeat(400);
        assert!(!is_minified(&normal));
    }
}
