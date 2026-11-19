//! Lossless line windows: every non-blank line of a file lands in at least one chunk, and chunks are cut
//! only at line boundaries.

use std::collections::HashSet;

/// Lines per window.
pub const WINDOW_LINES: usize = 60;
/// Lines between window starts, so neighbouring windows overlap by ten lines.
pub const WINDOW_STEP: usize = 50;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Chunk {
    /// First line, 1-based.
    pub start_line: usize,
    /// Last line, 1-based and inclusive.
    pub end_line: usize,
    /// The file's lines `start_line..=end_line`, byte for byte, line endings included.
    pub text: String,
    /// What gets embedded: the header line, then `text`.
    pub embed_text: String,
    /// `embed_text` is over the token budget. Only a single line that cannot be split is ever over budget;
    /// the embedder then sees it truncated, while `text` stays whole.
    pub over_budget: bool,
}

/// Splits `text` into windows of [`WINDOW_LINES`] lines that start every [`WINDOW_STEP`] lines.
///
/// A window whose embedded text is over `max_tokens`, as measured by `count_tokens`, is split greedily at
/// line boundaries. Blank windows and blank pieces are dropped; they hold no non-blank line. A range of lines is
/// kept once: a line that is over budget on its own, inside the overlap of two windows, is cut out of both as the
/// same piece, and the store and the fusion know a chunk by its lines.
pub fn chunk_text<E>(
    text: &str,
    header: &str,
    max_tokens: usize,
    count_tokens: impl Fn(&str) -> Result<usize, E>,
) -> Result<Vec<Chunk>, E> {
    let lines: Vec<&str> = text.split_inclusive('\n').collect();
    let mut chunks = Vec::new();
    let mut start = 0;
    while start < lines.len() {
        let end = (start + WINDOW_LINES).min(lines.len());
        push_window(
            &mut chunks,
            &lines[start..end],
            start + 1,
            header,
            max_tokens,
            &count_tokens,
        )?;
        if end == lines.len() {
            break;
        }
        start += WINDOW_STEP;
    }
    let mut seen = HashSet::new();
    chunks.retain(|chunk| seen.insert((chunk.start_line, chunk.end_line)));
    Ok(chunks)
}

fn push_window<E>(
    chunks: &mut Vec<Chunk>,
    lines: &[&str],
    first_line: usize,
    header: &str,
    max_tokens: usize,
    count_tokens: &impl Fn(&str) -> Result<usize, E>,
) -> Result<(), E> {
    let text = lines.concat();
    if text.trim().is_empty() {
        return Ok(());
    }
    let embed_text = embed(header, &text);
    if count_tokens(&embed_text)? <= max_tokens {
        let end_line = first_line + lines.len() - 1;
        chunks.push(Chunk {
            start_line: first_line,
            end_line,
            text,
            embed_text,
            over_budget: false,
        });
        return Ok(());
    }
    let mut i = 0;
    while i < lines.len() {
        // Take at least one line, then extend while the next line still fits.
        let mut j = i + 1;
        while j < lines.len() && count_tokens(&embed(header, &lines[i..=j].concat()))? <= max_tokens {
            j += 1;
        }
        let piece = lines[i..j].concat();
        if !piece.trim().is_empty() {
            let embed_text = embed(header, &piece);
            let over_budget = count_tokens(&embed_text)? > max_tokens;
            let (start_line, end_line) = (first_line + i, first_line + j - 1);
            chunks.push(Chunk {
                start_line,
                end_line,
                text: piece,
                embed_text,
                over_budget,
            });
        }
        i = j;
    }
    Ok(())
}

pub(crate) fn embed(header: &str, text: &str) -> String {
    format!("{header}\n{text}")
}

/// The deterministic context header: `{repo} · {path} · {language}`.
pub fn header(repo: &str, path: &str) -> String {
    format!("{repo} · {path} · {}", language(path))
}

/// A display name for the file's language, from its name or extension; `Text` when unknown.
pub fn language(path: &str) -> &'static str {
    let name = path.rsplit('/').next().unwrap_or(path);
    match name {
        "Makefile" | "GNUmakefile" => "Makefile",
        "Dockerfile" => "Dockerfile",
        "CMakeLists.txt" => "CMake",
        _ => name
            .rsplit_once('.')
            .map_or("Text", |(_, ext)| by_extension(&ext.to_ascii_lowercase())),
    }
}

fn by_extension(ext: &str) -> &'static str {
    match ext {
        "rs" => "Rust",
        "py" | "pyi" => "Python",
        "ts" | "mts" | "cts" => "TypeScript",
        "tsx" => "TSX",
        "js" | "mjs" | "cjs" => "JavaScript",
        "jsx" => "JSX",
        "go" => "Go",
        "java" => "Java",
        "kt" | "kts" => "Kotlin",
        "swift" => "Swift",
        "c" | "h" => "C",
        "cc" | "cpp" | "cxx" | "hh" | "hpp" | "hxx" => "C++",
        "cs" => "C#",
        "rb" => "Ruby",
        "php" => "PHP",
        "scala" => "Scala",
        "dart" => "Dart",
        "ex" | "exs" | "heex" => "Elixir",
        "erl" | "hrl" => "Erlang",
        "lua" => "Lua",
        "zig" => "Zig",
        "hs" => "Haskell",
        "ml" | "mli" => "OCaml",
        "clj" | "cljs" | "cljc" => "Clojure",
        "r" => "R",
        "jl" => "Julia",
        "pl" | "pm" => "Perl",
        "vue" => "Vue",
        "svelte" => "Svelte",
        "groovy" | "gradle" => "Groovy",
        "tf" => "Terraform",
        "proto" => "Protocol Buffers",
        "graphql" | "gql" => "GraphQL",
        "nix" => "Nix",
        "cmake" => "CMake",
        "sh" | "bash" | "zsh" => "Shell",
        "md" | "markdown" => "Markdown",
        "rst" => "reStructuredText",
        "toml" => "TOML",
        "yaml" | "yml" => "YAML",
        "json" => "JSON",
        "html" | "htm" => "HTML",
        "css" => "CSS",
        "scss" => "SCSS",
        "sql" => "SQL",
        "xml" => "XML",
        "svg" => "SVG",
        _ => "Text",
    }
}
