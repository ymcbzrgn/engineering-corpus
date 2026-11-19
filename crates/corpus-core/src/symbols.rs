//! Definitions and references from tree-sitter tag queries: the symbol layer that `corpus_symbols`,
//! `corpus_references` and later `corpus_context` stand on.
//!
//! Each grammar crate ships the tags query GitHub's code navigation uses (`queries/tags.scm`), and `tree-sitter-tags`
//! runs it. References are found by name, so they are inferred, not resolved.

use std::collections::HashMap;
use std::fmt;

use tree_sitter::Language;
use tree_sitter_tags::{TagsConfiguration, TagsContext};

/// Longest doc line kept; the permalink has the rest.
const MAX_DOC_CHARS: usize = 200;
/// A pattern in tree-sitter-c-sharp 0.23.5's tags query whose capture, `@module`, tree-sitter-tags rejects. The line
/// above it in the query already tags namespaces as `@definition.module`, so dropping it loses nothing.
const C_SHARP_BAD_PATTERN: &str = "(namespace_declaration name: (identifier) @name) @module\n";

/// One tag: a definition or a reference, with 1-based lines.
#[derive(Debug, Clone, PartialEq)]
pub struct Symbol {
    pub name: String,
    /// The query's syntax type: function, method, class, interface, module, call, ...
    pub kind: String,
    pub is_definition: bool,
    /// The line of the name itself.
    pub name_line: u32,
    /// The lines of the tagged node: the whole definition, or the call.
    pub start_line: u32,
    pub end_line: u32,
    /// The first line of the doc comment the query attached, if any.
    pub doc: Option<String>,
}

/// The symbols of one file.
#[derive(Debug, Clone, PartialEq)]
pub struct FileSymbols {
    pub symbols: Vec<Symbol>,
    /// tree-sitter recovered from syntax errors in the file; its tags may miss some symbols.
    pub has_errors: bool,
}

#[derive(Debug)]
pub enum SymbolError {
    /// A bundled tags query does not compile against its grammar.
    Query {
        language: &'static str,
        error: tree_sitter_tags::Error,
    },
    Tags(tree_sitter_tags::Error),
}

impl fmt::Display for SymbolError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Query { language, error } => write!(f, "{language} tags query: {error}"),
            Self::Tags(error) => write!(f, "tagging: {error}"),
        }
    }
}

impl std::error::Error for SymbolError {}

/// The languages with a grammar and a tags query, by the names `chunk::language` gives.
pub const LANGUAGES: [&str; 16] = [
    "C",
    "C#",
    "C++",
    "Dart",
    "Elixir",
    "Go",
    "Java",
    "JavaScript",
    "JSX",
    "PHP",
    "Python",
    "Ruby",
    "Rust",
    "Swift",
    "TSX",
    "TypeScript",
];

/// The grammar, tags query and locals query for a language name. TypeScript's own query covers only what TypeScript
/// adds to JavaScript, and its grammar extends JavaScript's, so TS and TSX files run both queries. Only the locals
/// queries that use tree-sitter-tags' three captures (scope, definition, reference) are used: JavaScript's,
/// TypeScript's and Ruby's. Swift's and Dart's add captures of their own, which tree-sitter-tags rejects.
pub(crate) fn grammar(language: &str) -> Option<(&'static str, Language, String, &'static str)> {
    let (name, grammar, tags, locals): (&'static str, Language, String, &'static str) = match language {
        "C" => (
            "C",
            tree_sitter_c::LANGUAGE.into(),
            tree_sitter_c::TAGS_QUERY.into(),
            "",
        ),
        "C#" => (
            "C#",
            tree_sitter_c_sharp::LANGUAGE.into(),
            tree_sitter_c_sharp::TAGS_QUERY.replace(C_SHARP_BAD_PATTERN, ""),
            // The crate exports its locals query only behind a build flag.
            "",
        ),
        "C++" => (
            "C++",
            tree_sitter_cpp::LANGUAGE.into(),
            tree_sitter_cpp::TAGS_QUERY.into(),
            "",
        ),
        "Dart" => (
            "Dart",
            tree_sitter_dart::LANGUAGE.into(),
            tree_sitter_dart::TAGS_QUERY.into(),
            "",
        ),
        "Elixir" => (
            "Elixir",
            tree_sitter_elixir::LANGUAGE.into(),
            tree_sitter_elixir::TAGS_QUERY.into(),
            "",
        ),
        "Go" => (
            "Go",
            tree_sitter_go::LANGUAGE.into(),
            tree_sitter_go::TAGS_QUERY.into(),
            "",
        ),
        "Java" => (
            "Java",
            tree_sitter_java::LANGUAGE.into(),
            tree_sitter_java::TAGS_QUERY.into(),
            "",
        ),
        "JavaScript" | "JSX" => (
            "JavaScript",
            tree_sitter_javascript::LANGUAGE.into(),
            tree_sitter_javascript::TAGS_QUERY.into(),
            tree_sitter_javascript::LOCALS_QUERY,
        ),
        "PHP" => (
            "PHP",
            tree_sitter_php::LANGUAGE_PHP.into(),
            tree_sitter_php::TAGS_QUERY.into(),
            "",
        ),
        "Python" => (
            "Python",
            tree_sitter_python::LANGUAGE.into(),
            tree_sitter_python::TAGS_QUERY.into(),
            "",
        ),
        "Ruby" => (
            "Ruby",
            tree_sitter_ruby::LANGUAGE.into(),
            tree_sitter_ruby::TAGS_QUERY.into(),
            tree_sitter_ruby::LOCALS_QUERY,
        ),
        "Rust" => (
            "Rust",
            tree_sitter_rust::LANGUAGE.into(),
            tree_sitter_rust::TAGS_QUERY.into(),
            "",
        ),
        "Swift" => (
            "Swift",
            tree_sitter_swift::LANGUAGE.into(),
            tree_sitter_swift::TAGS_QUERY.into(),
            "",
        ),
        "TSX" | "TypeScript" => (
            if language == "TSX" { "TSX" } else { "TypeScript" },
            if language == "TSX" {
                tree_sitter_typescript::LANGUAGE_TSX.into()
            } else {
                tree_sitter_typescript::LANGUAGE_TYPESCRIPT.into()
            },
            format!(
                "{}\n{}",
                tree_sitter_javascript::TAGS_QUERY,
                tree_sitter_typescript::TAGS_QUERY
            ),
            tree_sitter_typescript::LOCALS_QUERY,
        ),
        _ => return None,
    };
    Some((name, grammar, tags, locals))
}

/// Tags files one at a time. Each language's query compiles once, on its first file.
pub struct Tagger {
    configs: HashMap<&'static str, TagsConfiguration>,
    context: TagsContext,
}

impl Default for Tagger {
    fn default() -> Self {
        Self::new()
    }
}

impl Tagger {
    pub fn new() -> Self {
        Self {
            configs: HashMap::new(),
            context: TagsContext::new(),
        }
    }

    /// The symbols of `text`, a file in `language` (a `chunk::language` name); None when no grammar covers it.
    pub fn symbols(&mut self, language: &str, text: &str) -> Result<Option<FileSymbols>, SymbolError> {
        let Some((name, grammar, tags, locals)) = grammar(language) else {
            return Ok(None);
        };
        if !self.configs.contains_key(name) {
            let config = TagsConfiguration::new(grammar, &tags, locals)
                .map_err(|error| SymbolError::Query { language: name, error })?;
            self.configs.insert(name, config);
        }
        let config = &self.configs[name];
        let line_starts: Vec<usize> = std::iter::once(0)
            .chain(text.match_indices('\n').map(|(i, _)| i + 1))
            .collect();
        let line_of = |byte: usize| line_starts.partition_point(|&start| start <= byte);
        let (tags, has_errors) = self
            .context
            .generate_tags(config, text.as_bytes(), None)
            .map_err(SymbolError::Tags)?;
        let mut symbols = Vec::new();
        for tag in tags {
            let tag = tag.map_err(SymbolError::Tags)?;
            // Node boundaries fall on character boundaries, so this only skips what is not text.
            let Some(name) = text.get(tag.name_range.clone()) else {
                continue;
            };
            let last = tag.range.end.max(tag.range.start + 1) - 1;
            symbols.push(Symbol {
                name: name.to_owned(),
                kind: config.syntax_type_name(tag.syntax_type_id).to_owned(),
                is_definition: tag.is_definition,
                name_line: line_number(tag.span.start.row),
                start_line: line_number(line_of(tag.range.start) - 1),
                end_line: line_number(line_of(last) - 1),
                doc: tag.docs.as_deref().and_then(first_line),
            });
        }
        Ok(Some(FileSymbols { symbols, has_errors }))
    }
}

/// A 0-based row as a 1-based line, saturating at `u32::MAX`.
fn line_number(row: usize) -> u32 {
    u32::try_from(row + 1).unwrap_or(u32::MAX)
}

fn first_line(docs: &str) -> Option<String> {
    let line = docs.lines().map(str::trim).find(|line| !line.is_empty())?;
    Some(line.chars().take(MAX_DOC_CHARS).collect())
}

#[cfg(test)]
mod tests {
    use super::{LANGUAGES, Symbol, Tagger};

    fn find<'a>(symbols: &'a [Symbol], name: &str, is_definition: bool) -> &'a Symbol {
        symbols
            .iter()
            .find(|s| s.name == name && s.is_definition == is_definition)
            .unwrap_or_else(|| panic!("no {name} (definition: {is_definition}) in {symbols:#?}"))
    }

    #[test]
    fn every_bundled_query_compiles_against_its_grammar() {
        let mut tagger = Tagger::new();
        for language in LANGUAGES {
            assert!(tagger.symbols(language, "").expect(language).is_some(), "{language}");
        }
        assert!(tagger.symbols("Kotlin", "fun main() {}").expect("no grammar").is_none());
    }

    #[test]
    fn rust_definitions_and_references() {
        let text = "/// Signs a value.\npub fn sign(value: &str) -> String {\n    helper(value)\n}\n\nfn helper(v: &str) -> String {\n    v.to_owned()\n}\n";
        let found = Tagger::new().symbols("Rust", text).expect("tags").expect("Rust");
        assert!(!found.has_errors);
        let sign = find(&found.symbols, "sign", true);
        assert_eq!(
            (sign.kind.as_str(), sign.name_line, sign.start_line, sign.end_line),
            ("function", 2, 2, 4)
        );
        // Rust's query attaches no doc comments; only Go's, JavaScript's and Ruby's do.
        assert_eq!(sign.doc, None);
        let call = find(&found.symbols, "helper", false);
        assert_eq!((call.kind.as_str(), call.name_line), ("call", 3));
        assert_eq!(find(&found.symbols, "helper", true).start_line, 6);
    }

    #[test]
    fn go_keeps_the_doc_comment() {
        let text =
            "package sign\n\n// Sign signs a value.\nfunc Sign(value string) string {\n\treturn helper(value)\n}\n";
        let found = Tagger::new().symbols("Go", text).expect("tags").expect("Go");
        let sign = find(&found.symbols, "Sign", true);
        assert_eq!((sign.name_line, sign.doc.as_deref()), (4, Some("Sign signs a value.")));
        assert_eq!(find(&found.symbols, "helper", false).name_line, 5);
    }

    #[test]
    fn python_classes_methods_and_calls() {
        let text = "class Signer:\n    def sign(self, value):\n        return make_signature(value)\n";
        let found = Tagger::new().symbols("Python", text).expect("tags").expect("Python");
        let class = find(&found.symbols, "Signer", true);
        assert_eq!((class.kind.as_str(), class.start_line, class.end_line), ("class", 1, 3));
        assert_eq!(find(&found.symbols, "sign", true).name_line, 2);
        assert_eq!(find(&found.symbols, "make_signature", false).name_line, 3);
    }

    #[test]
    fn typescript_runs_the_javascript_query_too() {
        let text = "interface Options {\n  retries: number;\n}\n\nexport function retry(times: number): void {\n  backoff(times);\n}\n";
        let found = Tagger::new()
            .symbols("TypeScript", text)
            .expect("tags")
            .expect("TypeScript");
        assert_eq!(find(&found.symbols, "Options", true).kind, "interface");
        assert_eq!(find(&found.symbols, "retry", true).start_line, 5);
        assert_eq!(find(&found.symbols, "backoff", false).name_line, 6);
    }

    #[test]
    fn broken_code_still_gives_its_tags() {
        let text = "fn ok() {}\nfn broken( {\n";
        let found = Tagger::new().symbols("Rust", text).expect("tags").expect("Rust");
        assert!(found.has_errors);
        assert_eq!(find(&found.symbols, "ok", true).name_line, 1);
    }
}
