//! What a document is, for the three kinds an agent asks about by name: the decision record (an ADR, an RFC
//! or KEP, a design note) answers "why did the project choose this, and what did it turn down", the changelog
//! (release notes, migration and upgrade guides) answers "what changed", and the agent instructions (AGENTS.md,
//! skills, agent and command definitions, prompts) answer "how do people steer an agent". The first two are a small
//! share of the docs of a typical repo (1.6% and 0.8% of the markdown of 48 local clones), so a plain semantic query
//! buries them.
//!
//! The decision and changelog rules read the path and, for the ambiguous cases, the first lines of the file. Agent
//! instructions are judged by the path alone, so that the tag, the path rule the server uses for `--agent-files`
//! (`roles.py`) and the search of an index with no tags can never disagree. They come from how projects
//! write these files: a directory convention (`docs/adr/`, `rfcs/`, `keps/`), a numbered title and status line
//! (routa `design-decision-loader.ts:97-130`, ECC `architecture-decision-records/SKILL.md:20-70`), and file names
//! (`CHANGELOG.md`, `docs/releases/`). First match wins, and the exceptions come first: a template, an index, an
//! installer, a fixture or a sample is not a record. Measured on those clones: 306 decision records and 272
//! changelogs, with the false positives found by hand (a skill about ADRs, a CMake file) turned into exceptions.

use std::sync::LazyLock;

use regex::Regex;

/// The kinds a search can ask for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DocKind {
    /// ADRs, RFCs, KEPs and design notes: why a choice was made, and what was turned down.
    Decision,
    /// Changelogs, release notes, migration and upgrade guides: what changed between versions.
    Changelog,
    /// Files written to steer AI agents: AGENTS.md, skills, agent and command definitions, prompts and rules.
    AgentInstructions,
}

impl DocKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Decision => "decision",
            Self::Changelog => "changelog",
            Self::AgentInstructions => "agent-instructions",
        }
    }

    /// The kind named `value`, as a search asks for it; None for any other word.
    pub fn parse(value: &str) -> Option<Self> {
        match value {
            "decision" => Some(Self::Decision),
            "changelog" => Some(Self::Changelog),
            "agent-instructions" => Some(Self::AgentInstructions),
            _ => None,
        }
    }
}

/// The stored tag of a chunk whose file is of none of the kinds. The empty tag is not this one: it marks a row written
/// before tags existed, which the search answers from the path alone.
pub const PLAIN: &str = "plain";

/// The tag stored with each chunk of a file: the kind's name, or `PLAIN`.
pub fn tag(kind: Option<DocKind>) -> &'static str {
    kind.map_or(PLAIN, DocKind::as_str)
}

/// How much of a file's start the content markers read.
const HEAD_LINES: usize = 60;
const HEAD_BYTES: usize = 6000;

/// The start of `text` that `doc_kind` reads for its markers: at most 60 lines and 6,000 bytes, cut on a character.
pub fn head(text: &str) -> &str {
    let mut end = text.len().min(HEAD_BYTES);
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    let capped = &text[..end];
    let lines = capped
        .match_indices('\n')
        .nth(HEAD_LINES - 1)
        .map_or(capped.len(), |(at, _)| at);
    &capped[..lines]
}

const DOC_SUFFIXES: [&str; 5] = [".md", ".mdx", ".rst", ".adoc", ".txt"];
/// `.txt` is left out of the content markers: `CMakeLists.txt` and `requirements.txt` are not documents.
const MARKER_SUFFIXES: [&str; 4] = [".md", ".mdx", ".rst", ".adoc"];

/// Directories whose files are decision records.
const STRONG_DIRS: [&str; 9] = [
    "adr",
    "adrs",
    "decisions",
    "decision-records",
    "architecture-decisions",
    "architecture-decision-records",
    "rfc",
    "rfcs",
    "keps",
];
/// Directories that hold design notes among other things: a file there needs a number or a marker.
const WEAK_DIRS: [&str; 5] = ["design", "designs", "design-docs", "proposals", "enhancements"];
/// Test data, samples and templates show what a record looks like; they are not the project's own.
const SAMPLE_DIRS: [&str; 11] = [
    "test",
    "tests",
    "__tests__",
    "testdata",
    "fixtures",
    "example",
    "examples",
    "sample",
    "samples",
    "template",
    "templates",
];
/// File names written to steer AI agents, as `roles.py` lists them.
const AGENT_NAMES: [&str; 8] = [
    "agents.md",
    "claude.md",
    "gemini.md",
    "skill.md",
    "copilot-instructions.md",
    ".cursorrules",
    ".windsurfrules",
    ".clinerules",
];
/// A tool's own folder: every file in it is agent configuration or instructions.
const AGENT_DIRS: [&str; 8] = [
    ".claude",
    ".codex",
    ".cursor",
    ".windsurf",
    ".clinerules",
    ".roo",
    ".kiro",
    ".gemini",
];
const AGENT_SUFFIXES: [&str; 6] = [
    ".prompt.md",
    ".instructions.md",
    ".chatmode.md",
    ".agent.md",
    ".mdc",
    ".prompty",
];
/// Plugin and repo layouts keep agent definitions, slash commands and prompts in folders of these names, outside any
/// tool folder (`plugins/x/agents/y.md`, `.archon/commands/z.md`, `prompts/system.md`). Only text files count: the same
/// folder names hold code (`src/agents/runner.py`).
const AGENT_LAYOUT_DIRS: [&str; 4] = ["agents", "subagents", "commands", "prompts"];
const AGENT_LAYOUT_SUFFIXES: [&str; 2] = [".md", ".txt"];
/// Pages about agents in a docs site, and the inputs of tests and evals, are not instructions.
const AGENT_LAYOUT_NOT_UNDER: [&str; 14] = [
    "test",
    "tests",
    "__tests__",
    "spec",
    "specs",
    "testdata",
    "fixtures",
    "docs",
    "doc",
    "documentation",
    "eval",
    "evals",
    "benchmark",
    "benchmarks",
];
const AGENT_LAYOUT_INDEX_STEMS: [&str; 6] = ["readme", "index", "_index", "changelog", "contributing", "license"];
/// A directory whose files are changelogs when it is the file's own folder.
const CHANGELOG_DIRS: [&str; 9] = [
    "changelog",
    "changelogs",
    "release-notes",
    "releases",
    "migration",
    "migrations",
    "upgrading",
    "upgrade",
    "news",
];
const CHANGELOG_STEMS: [&str; 11] = [
    "changelog",
    "changes",
    "history",
    "news",
    "releases",
    "upgrading",
    "upgrade",
    "migrating",
    "migration",
    "migrations",
    "whatsnew",
];
/// The words that make a guide a migration or upgrade guide when they sit beside `guide`, `to` or `from`.
const GUIDE_WORDS: [&str; 4] = ["migration", "migrating", "upgrade", "upgrading"];

/// A number the name starts with: `0001-use-postgres`, `1287-in-place-update`.
static NUMBERED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\d{2,5}[-_]").expect("valid numbered pattern"));
/// `adr-12-...`, `rfc0001-...`, `kep-1234-...`.
static PREFIXED: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?:adr|rfc|kep|pep|dep)[-_]?\d+").expect("valid prefixed pattern"));
/// An IETF standard saved as `rfc7231.txt`, not a project's own RFC.
static IETF: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^rfc\d+").expect("valid IETF pattern"));
/// A first or second level title that is a numbered record: `# ADR 12`, `## RFC-0001`.
static TITLE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?im)^#{1,2}\s*(?:adr|rfc|kep|dep)[-\s]?\d+").expect("valid title pattern"));
/// `Status: accepted`, `- **Status**: Superseded`, `status: proposed` in front matter.
static STATUS_LINE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?im)^\s*[-*]?\s*\**status\**\s*[:\-]\s*\**\s*(?:proposed|accepted|deprecated|superseded|rejected|draft|approved)")
        .expect("valid status pattern")
});
/// A `## Status` heading with the status on the next line, as Nygard wrote it.
static STATUS_HEADING: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?im)^#{1,6}\s*status\s*\n+\s*\**(?:proposed|accepted|deprecated|superseded|rejected|draft|approved)")
        .expect("valid status heading pattern")
});
/// The headings of Nygard's and MADR's templates.
static SECTION: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?im)^#{1,6}\s*(context|decision|consequences|alternatives|considered options|decision drivers)\b")
        .expect("valid section pattern")
});

/// The kind of the file at `path` (repo-relative, with `/`), or None. `head` is the start of its text (see `head`);
/// without it only the path counts. Case does not matter.
pub fn doc_kind(path: &str, head: Option<&str>) -> Option<DocKind> {
    // First, and whatever the suffix: an agent file wins over a decision or a changelog, as `roles.kind_of` has it.
    if is_agent_instructions(path) {
        return Some(DocKind::AgentInstructions);
    }
    let lower = path.to_ascii_lowercase();
    let mut dirs: Vec<&str> = lower.split('/').collect();
    let name = dirs.pop().filter(|name| !name.is_empty())?;
    let stem = name.rsplit_once('.').map_or(name, |(stem, _)| stem);
    let is_doc =
        DOC_SUFFIXES.iter().any(|suffix| name.ends_with(suffix)) || (stem == name && CHANGELOG_STEMS.contains(&name));
    if !is_doc || excluded(&dirs, stem) {
        return None;
    }
    if is_decision(&dirs, name, stem, head) {
        return Some(DocKind::Decision);
    }
    is_changelog(&dirs, stem).then_some(DocKind::Changelog)
}

/// Whether the file at `path` (repo-relative, with `/`) is written to steer AI agents: by name, by suffix, inside a tool's
/// own folder, or as a text file in an agent, command or prompt folder. The path alone decides, and case does not
/// matter. `roles.is_agent_instructions` is the same rule; the paths in `tests/data/agent_instructions_paths.tsv` pin
/// the two together.
fn is_agent_instructions(path: &str) -> bool {
    let lower = path.to_ascii_lowercase();
    let (dirs, name) = lower
        .rsplit_once('/')
        .map_or(("", lower.as_str()), |(dirs, name)| (dirs, name));
    let dirs: Vec<&str> = dirs.split('/').collect();
    if AGENT_NAMES.contains(&name)
        || AGENT_SUFFIXES.iter().any(|suffix| name.ends_with(suffix))
        || dirs.iter().any(|dir| AGENT_DIRS.contains(dir))
    {
        return true;
    }
    let stem = name.rsplit_once('.').map_or(name, |(stem, _)| stem);
    AGENT_LAYOUT_SUFFIXES.iter().any(|suffix| name.ends_with(suffix))
        && !AGENT_LAYOUT_INDEX_STEMS.contains(&stem)
        && dirs.iter().any(|dir| AGENT_LAYOUT_DIRS.contains(dir))
        && !dirs.iter().any(|dir| AGENT_LAYOUT_NOT_UNDER.contains(dir))
}

/// Samples, templates, index pages and installers are never records, whatever folder they sit in.
fn excluded(dirs: &[&str], stem: &str) -> bool {
    if dirs.iter().any(|dir| SAMPLE_DIRS.contains(dir)) {
        return true;
    }
    // A KEP is the README of its numbered folder (`keps/sig-node/1287-in-place-update/README.md`).
    let kep_readme = stem == "readme" && dirs.last().is_some_and(|dir| NUMBERED.is_match(dir));
    let index = matches!(stem, "readme" | "index" | "_index" | "contributing" | "template");
    (index && !kep_readme)
        || stem.ends_with("-template")
        || stem.ends_with("_template")
        || stem.starts_with("install")
        || stem.starts_with("uninstall")
        || stem.starts_with("configure")
}

fn is_decision(dirs: &[&str], name: &str, stem: &str, head: Option<&str>) -> bool {
    if dirs.iter().any(|dir| STRONG_DIRS.contains(dir)) {
        // The standards in an `rfc` folder are not the project's own decisions.
        return !(dirs.iter().any(|dir| matches!(*dir, "rfc" | "rfcs")) && IETF.is_match(stem));
    }
    let marked = name_has_marker_suffix(name) && (PREFIXED.is_match(stem) || head.is_some_and(has_marker));
    let weak = dirs.iter().any(|dir| WEAK_DIRS.contains(dir));
    marked || (weak && NUMBERED.is_match(stem))
}

fn name_has_marker_suffix(name: &str) -> bool {
    MARKER_SUFFIXES.iter().any(|suffix| name.ends_with(suffix))
}

/// A numbered title, or a status line with a decision section and a context or consequences section.
fn has_marker(head: &str) -> bool {
    if TITLE.is_match(head) {
        return true;
    }
    let sections: Vec<String> = SECTION
        .captures_iter(head)
        .map(|found| found[1].to_ascii_lowercase())
        .collect();
    let has = |word: &str| sections.iter().any(|section| section == word);
    (STATUS_LINE.is_match(head) || STATUS_HEADING.is_match(head))
        && has("decision")
        && (has("context") || has("consequences"))
}

fn is_changelog(dirs: &[&str], stem: &str) -> bool {
    let words: Vec<&str> = stem
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|word| !word.is_empty())
        .collect();
    CHANGELOG_STEMS.contains(&stem)
        || words
            .iter()
            .any(|word| matches!(*word, "changelog" | "changelogs" | "whatsnew" | "releasenotes"))
        || adjacent(&words, |a| a == "release", |b| b == "notes")
        || adjacent(&words, |a| a == "whats", |b| b == "new")
        || adjacent(
            &words,
            |a| GUIDE_WORDS.contains(&a),
            |b| matches!(b, "guide" | "to" | "from"),
        )
        || adjacent(&words, |a| a == "guide", |b| GUIDE_WORDS.contains(&b))
        || dirs.last().is_some_and(|dir| CHANGELOG_DIRS.contains(dir))
}

/// Whether two words side by side in `words` satisfy `first` and `second`.
fn adjacent(words: &[&str], first: impl Fn(&str) -> bool, second: impl Fn(&str) -> bool) -> bool {
    words.windows(2).any(|two| first(two[0]) && second(two[1]))
}

#[cfg(test)]
mod tests {
    use super::*;

    const NYGARD: &str = "# 7. Use event sourcing\n\nDate: 2024-03-01\n\n## Status\n\nAccepted\n\n## Context\n\nWe need an audit trail.\n\n## Decision\n\nWe will store events.\n\n## Consequences\n\nReads are rebuilt.\n";
    const MADR: &str = "---\nstatus: accepted\ndate: 2024-03-01\n---\n\n# Use event sourcing\n\n## Context and Problem Statement\n\nAudit.\n\n## Decision Outcome\n\nEvents.\n";
    const STATUS_ONLY: &str = "# Notes\n\nStatus: draft\n\nSome thoughts.\n";

    fn kind(path: &str) -> Option<DocKind> {
        doc_kind(path, None)
    }

    #[test]
    fn a_file_in_a_decision_folder_is_a_decision() {
        for path in [
            "docs/adr/ADR-031-ruview-sensing-first-rf-mode.md",
            "doc/adr/0001-record-architecture-decisions.md",
            ".agents/adr/0002-ship-as-a-claude-code-plugin.md",
            "docs/decisions/0005-use-postgres.md",
            "docs/architecture-decisions/use-rust.rst",
            "rfcs/text/0123-foo.md",
            "docs/adr/gap-analysis/census.md",
            "Docs/ADR/0001-X.MD",
        ] {
            assert_eq!(kind(path), Some(DocKind::Decision), "{path}");
        }
    }

    #[test]
    fn a_kep_is_the_readme_of_its_numbered_folder() {
        // From the Kubernetes KEP layout, which this corpus does not hold: keps/<sig>/<number>-<name>/README.md.
        assert_eq!(
            kind("keps/sig-node/1287-in-place-update/README.md"),
            Some(DocKind::Decision)
        );
        assert_eq!(kind("docs/adr/README.md"), None);
    }

    #[test]
    fn an_index_a_template_an_installer_and_a_standard_are_not_decisions() {
        for path in [
            "docs/adr/index.md",
            "docs/adr/template.md",
            "docs/decisions/adr-template.md",
            "docs/decisions/0000_template.md",
            "blueprints/a5c/marketplace/blueprints/adr/install.md",
            "docs/rfcs/rfc7231.txt",
        ] {
            assert_eq!(kind(path), None, "{path}");
        }
    }

    #[test]
    fn agent_instructions_and_samples_are_not_decisions() {
        for path in [
            "skills/architecture-decision-records/SKILL.md",
            ".claude/commands/adr/new.md",
        ] {
            assert_eq!(tagged(path), Some("agent-instructions"), "{path}");
        }
        for path in [
            "test/fixtures/adr/0001-x.md",
            "examples/adr/0001-x.md",
            "tools/adr/templates/0001-x.md",
        ] {
            assert_eq!(kind(path), None, "{path}");
        }
    }

    #[test]
    fn a_design_folder_needs_a_number_or_a_marker() {
        assert_eq!(kind("docs/design/0003-queue-redesign.md"), Some(DocKind::Decision));
        assert_eq!(kind("docs/design/overview.md"), None);
        assert_eq!(
            doc_kind("docs/design/overview.md", Some(NYGARD)),
            Some(DocKind::Decision)
        );
    }

    #[test]
    fn a_decision_outside_the_folders_shows_in_its_name_or_its_start() {
        assert_eq!(
            kind("docs/research/ADR-116-ha-matter-cog-research.md"),
            Some(DocKind::Decision)
        );
        assert_eq!(
            doc_kind("docs/architecture/payments.md", Some(NYGARD)),
            Some(DocKind::Decision)
        );
        assert_eq!(
            doc_kind("docs/architecture/payments.md", Some(MADR)),
            Some(DocKind::Decision)
        );
        let titled = "# ADR-0007: Use event sourcing\n\nSome words.\n";
        assert_eq!(doc_kind("docs/payments.md", Some(titled)), Some(DocKind::Decision));
    }

    #[test]
    fn a_status_line_alone_or_a_plain_page_is_not_a_decision() {
        assert_eq!(doc_kind("docs/notes.md", Some(STATUS_ONLY)), None);
        assert_eq!(
            doc_kind("docs/payments.md", Some("# Payments\n\nHow they work.\n")),
            None
        );
        assert_eq!(doc_kind("docs/payments.md", None), None);
    }

    #[test]
    fn a_text_file_is_judged_by_its_folder_not_its_start() {
        let titled = "# ADR-0007: Use CMake\n";
        assert_eq!(doc_kind("src/CMakeLists.txt", Some(titled)), None);
        assert_eq!(kind("docs/adr/0001-use-cmake.txt"), Some(DocKind::Decision));
    }

    #[test]
    fn a_changelog_shows_in_its_name() {
        for path in [
            "CHANGELOG.md",
            "packages/x/CHANGELOG.md",
            "HISTORY.rst",
            "NEWS",
            "CHANGES.txt",
            "docs/changelog.mdx",
            "docs/releases/v0.19.0-release-notes.md",
            "RELEASE-NOTES.md",
            "docs/whats-new.md",
        ] {
            assert_eq!(kind(path), Some(DocKind::Changelog), "{path}");
        }
    }

    #[test]
    fn a_migration_or_upgrade_guide_is_a_changelog() {
        for path in [
            "docs/migrating-to-v0.5.md",
            "docs/tutorials/migrating_from_beautifulsoup.md",
            "docs/migration-guide.md",
            "MIGRATION_GUIDE_V5.md",
            "docs/upgrade-to-v6.md",
            "docs/upgrading.md",
            "docs/upgrade-guide.md",
        ] {
            assert_eq!(kind(path), Some(DocKind::Changelog), "{path}");
        }
    }

    #[test]
    fn a_changelog_folder_holds_changelogs_only_directly() {
        assert_eq!(kind("releases/v2026.427.0.md"), Some(DocKind::Changelog));
        assert_eq!(kind("changelog/0.3.0.md"), Some(DocKind::Changelog));
        assert_eq!(
            kind("fastlane/metadata/android/en-US/changelogs/35.txt"),
            Some(DocKind::Changelog)
        );
        assert_eq!(kind("docs/releases/2.0.0-rc.1/telegram-handoff.md"), None);
    }

    #[test]
    fn other_pages_about_releases_and_migrations_are_not_changelogs() {
        for path in [
            "review/specialists/data-migration.md",
            "docs/css-to-tailwind-migration.md",
            "RELEASING.md",
            "docs/release-process.md",
            "extensions/template/CHANGELOG.md",
            "src/changelog.rs",
            "docs/index.md",
        ] {
            assert_eq!(kind(path), None, "{path}");
        }
    }

    #[test]
    fn a_decision_about_a_migration_is_a_decision() {
        assert_eq!(kind("docs/adr/0009-migration-guide.md"), Some(DocKind::Decision));
    }

    #[test]
    fn an_empty_or_folder_path_is_nothing() {
        assert_eq!(kind(""), None);
        assert_eq!(kind("docs/adr/"), None);
    }

    #[test]
    fn the_tag_names_the_kind_and_plain_is_not_the_empty_tag() {
        assert_eq!(tag(Some(DocKind::Decision)), "decision");
        assert_eq!(tag(Some(DocKind::Changelog)), "changelog");
        assert_eq!(tag(None), PLAIN);
        assert_ne!(PLAIN, "");
        assert_eq!(DocKind::parse("decision"), Some(DocKind::Decision));
        assert_eq!(DocKind::parse("changelog"), Some(DocKind::Changelog));
        assert_eq!(DocKind::parse("plain"), None);
        assert_eq!(DocKind::parse("Decision"), None);
    }

    /// The paths both rules must agree on: this module's and `roles.is_agent_instructions` in Python, which
    /// `tests/test_roles.py` runs over the same file.
    const AGENT_PATHS: &str = include_str!("../tests/data/agent_instructions_paths.tsv");

    fn agent_path_rows() -> Vec<(bool, &'static str)> {
        AGENT_PATHS
            .lines()
            .filter(|line| !line.is_empty() && !line.starts_with('#'))
            .map(|line| {
                let (expected, path) = line.split_once('\t').expect("a tab between the answer and the path");
                assert!(matches!(expected, "agent" | "other"), "{line}");
                (expected == "agent", path)
            })
            .collect()
    }

    fn tagged(path: &str) -> Option<&'static str> {
        doc_kind(path, None).map(DocKind::as_str)
    }

    #[test]
    fn agent_instructions_are_a_kind_a_search_can_ask_for() {
        assert_eq!(
            DocKind::parse("agent-instructions").map(DocKind::as_str),
            Some("agent-instructions")
        );
        assert_eq!(
            DocKind::parse("agent-instructions").map(|kind| tag(Some(kind))),
            Some("agent-instructions")
        );
        assert_eq!(DocKind::parse("agent_instructions"), None);
    }

    #[test]
    fn the_shared_fixture_holds_both_answers() {
        let rows = agent_path_rows();
        assert!(rows.iter().filter(|(agent, _)| *agent).count() > 40);
        assert!(rows.iter().filter(|(agent, _)| !*agent).count() > 25);
    }

    #[test]
    fn the_path_rule_agrees_with_the_shared_fixture() {
        for (agent, path) in agent_path_rows() {
            assert_eq!(tagged(path) == Some("agent-instructions"), agent, "{path}");
        }
    }

    #[test]
    fn an_agent_file_is_never_a_decision_or_a_changelog_whatever_folder_or_name() {
        for path in [
            ".claude/commands/adr/new.md",
            "skills/architecture-decision-records/SKILL.md",
            "docs/adr/AGENTS.md",
            "docs/adr/0003-use-claude.instructions.md",
            "commands/release-notes.md",
            "agents/migrating-to-v2.md",
            "docs/releases/CLAUDE.md",
        ] {
            assert_eq!(tagged(path), Some("agent-instructions"), "{path}");
        }
        // Where the folder is not an agent folder, the decision and changelog rules are as they were.
        assert_eq!(
            tagged(".agents/adr/0002-ship-as-a-claude-code-plugin.md"),
            Some("decision")
        );
        assert_eq!(tagged("agents/CHANGELOG.md"), Some("changelog"));
        assert_eq!(tagged("docs/agents/overview.md"), None);
    }

    #[test]
    fn the_start_of_a_file_never_makes_or_breaks_an_agent_file() {
        // Path only: a decision-shaped start does not move an agent file, and an agent-shaped start moves nothing.
        assert_eq!(
            doc_kind("agents/payments.md", Some(NYGARD)).map(DocKind::as_str),
            Some("agent-instructions")
        );
        assert_eq!(
            doc_kind("docs/notes.md", Some("---\nname: x\ndescription: y\ntools: z\n---\n")),
            None
        );
        assert_eq!(doc_kind("docs/payments.md", Some(NYGARD)), Some(DocKind::Decision));
    }

    #[test]
    fn a_text_file_is_an_agent_file_only_by_name_suffix_or_tool_folder_outside_the_layout_folders() {
        // A tool folder holds every kind of file; an agent or command folder holds text files only.
        assert_eq!(tagged(".claude/hooks/pre-commit.sh"), Some("agent-instructions"));
        assert_eq!(tagged("src/agents/runner.py"), None);
        assert_eq!(tagged("commands/build.ts"), None);
        assert_eq!(tagged("prompts/system.md"), Some("agent-instructions"));
        assert_eq!(tagged("Prompts/System.TXT"), Some("agent-instructions"));
    }

    #[test]
    fn the_head_is_sixty_lines_and_six_thousand_bytes_cut_on_a_character() {
        let many: String = (1..=100).map(|i| format!("line {i}\n")).collect();
        assert_eq!(head(&many).lines().count(), 60);
        assert!(head(&many).ends_with("line 60"));
        assert_eq!(head("short"), "short");
        let wide = "é".repeat(4000);
        assert!(head(&wide).len() <= 6000);
        assert!(head(&wide).chars().all(|c| c == 'é'));
    }
}
