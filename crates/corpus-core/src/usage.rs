//! The error path of a call site (`corpus_usage`): how the code around a call handles the call failing, read
//! from the file's syntax tree with the grammars the symbol index already ships. No corpus repo classifies this,
//! so the rules are ours, one per language family.

use tree_sitter::{Node, Parser, Tree};

use crate::deps::{Ecosystem, normal_name};
use crate::symbols::grammar;

/// How a call site handles the call failing.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ErrorPath {
    /// Inside a `try` whose handler catches (`except`, `catch`), or a `.catch(...)` on the call's promise.
    Caught,
    /// Handed to the caller: Rust's `?`, or the result returned as it is (`return`, or the function's tail).
    Propagated,
    /// The result is inspected: Go's `if err != nil` or `switch` on the error, Rust's `match` or `if let` on it, a
    /// fallback (`unwrap_or`), or `.ok()`, which turns the error into a `None` on purpose.
    Checked,
    /// Rust's `.unwrap()` or `.expect(...)` on the result: a failure panics.
    Panics,
    /// None of these.
    Unhandled,
}

impl ErrorPath {
    /// A stable snake_case name for reports.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Caught => "caught",
            Self::Propagated => "propagated",
            Self::Checked => "checked",
            Self::Panics => "panics",
            Self::Unhandled => "unhandled",
        }
    }
}

/// How a call site reaches the package. The import check works per file, so in a file that imports requests,
/// `requests.get(url)` needs telling apart from `config.get(key)`: of 3,642 `get(` lines in the corpus's files that
/// import requests, 235 call `requests.get`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reach {
    /// Through the module or a name imported from it: `requests.get`, `useState` after `import { useState } from
    /// 'react'`, `serde_json::from_str`.
    Direct,
    /// On another object (`session.get`): maybe the package's client, maybe a dictionary.
    Method,
}

impl Reach {
    /// A stable name for reports.
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Direct => "direct",
            Self::Method => "method",
        }
    }
}

/// The names a file binds to a module.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct Bindings {
    /// Names the module itself goes by: `requests`, `r` after `import requests as r`, `React` after `import React
    /// from 'react'`, a Rust crate's own name.
    pub modules: Vec<String>,
    /// Names imported from it: `get` after `from requests import get`, `useState` after `import { useState } from
    /// 'react'`, `from_str` after `use serde_json::from_str`.
    pub names: Vec<String>,
    /// A glob import (`from m import *`, `use m::*`): any bare name may come from the module.
    pub glob: bool,
}

/// The error path of the call to `name` on `line` (1-based) of `text`, a file in `language`, with the 1-based line
/// that shows it (the handler, the `?`, the check). None when no rule covers the language or no call to `name` starts
/// on that line.
pub fn error_path(language: &str, text: &str, line: u32, name: &str) -> Option<(ErrorPath, u32)> {
    SourceFile::parse(language, text)?.error_path(line, name)
}

/// The ecosystem whose packages a file in `language` imports: PyPI for Python, npm for JavaScript and TypeScript,
/// Cargo for Rust; None for the rest.
pub fn ecosystem_for(language: &str) -> Option<Ecosystem> {
    match Family::of(language)? {
        Family::Python => Some(Ecosystem::PyPI),
        Family::JavaScript => Some(Ecosystem::Npm),
        Family::Rust => Some(Ecosystem::Cargo),
        Family::Go => Some(Ecosystem::Go),
    }
}

/// The longest module name a package lookup takes. Package names are far shorter (npm's longest is 214 characters), and
/// a Go import path of N bytes would otherwise give N prefixes of up to N bytes each.
const MAX_MODULE_BYTES: usize = 256;

/// The package names an imported module may belong to, longest first. Go: the import path and every shorter prefix,
/// since a module (`github.com/x/y/v2`) holds packages below it (`github.com/x/y/v2/sub`), and none for the standard
/// library, whose paths have no dot in their first element. The other ecosystems: the one normal name. None for a name
/// over `MAX_MODULE_BYTES`, which no real package has.
pub fn package_names(ecosystem: Ecosystem, module: &str) -> Vec<String> {
    if module.len() > MAX_MODULE_BYTES {
        return Vec::new();
    }
    if ecosystem != Ecosystem::Go {
        return vec![normal_name(ecosystem, module)];
    }
    let path = normal_name(ecosystem, module);
    if !path.split('/').next().is_some_and(|host| host.contains('.')) {
        return Vec::new();
    }
    let mut names = vec![path.clone()];
    names.extend(
        path.match_indices('/')
            .rev()
            .map(|(slash, _)| path[..slash].to_string()),
    );
    names
}

/// The name Go code calls an imported package by when the import gives none: the path's last element, without a
/// major-version element (`/v2`), a gopkg.in version (`yaml.v3`) or a `go-` prefix (`go-humanize`), as such packages
/// declare themselves.
fn go_package_name(path: &str) -> String {
    let mut elements: Vec<&str> = path.split('/').collect();
    let is_major = |element: &str| {
        element
            .strip_prefix('v')
            .is_some_and(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
    };
    if elements.len() > 1 && elements.last().is_some_and(|last| is_major(last)) {
        elements.pop();
    }
    let last = elements.last().copied().unwrap_or(path);
    let last = last
        .rsplit_once(".v")
        .filter(|(_, n)| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
        .map_or(last, |(name, _)| name);
    last.strip_prefix("go-").unwrap_or(last).replace('-', "_")
}

/// The name code imports a package by: npm's name as it is, a crate's with `-` read as `_`, a PyPI project's normal
/// name with `-` as `_` (`typing-extensions` → `typing_extensions`). Projects whose module differs (PyYAML's `yaml`)
/// need it given.
pub fn module_of(ecosystem: Ecosystem, normal_name: &str) -> String {
    match ecosystem {
        Ecosystem::Npm => normal_name.to_string(),
        Ecosystem::Cargo | Ecosystem::PyPI => normal_name.replace('-', "_"),
        Ecosystem::Go => normal_name.to_string(),
    }
}

/// A file in a language with rules, parsed once for its call sites and its imports.
pub struct SourceFile<'a> {
    family: Family,
    text: &'a str,
    tree: Tree,
}

impl<'a> SourceFile<'a> {
    /// None for a language without rules or text the parser gives up on.
    pub fn parse(language: &str, text: &'a str) -> Option<Self> {
        let family = Family::of(language)?;
        let (_, language_grammar, _, _) = grammar(language)?;
        let mut parser = Parser::new();
        parser.set_language(&language_grammar).ok()?;
        let tree = parser.parse(text, None)?;
        Some(Self { family, text, tree })
    }

    /// The error path of the call to `name` on `line` (1-based), with the line that shows it; None when no call to
    /// `name` starts on that line.
    pub fn error_path(&self, line: u32, name: &str) -> Option<(ErrorPath, u32)> {
        let call = call_on_line(self.tree.root_node(), self.text, line, name, self.family)?;
        Some(classify(call, self.text.as_bytes(), self.family))
    }

    /// How the call to `name` on `line` reaches the module whose `bindings` are given; None when no call to `name`
    /// starts there, or the call is not the module's (a bare name the file does not import from it, another crate's
    /// path).
    pub fn reach(&self, line: u32, name: &str, bindings: &Bindings) -> Option<Reach> {
        let call = call_on_line(self.tree.root_node(), self.text, line, name, self.family)?;
        let mut callee = call.child_by_field_name("function")?;
        if callee.kind() == "generic_function" {
            callee = callee.child_by_field_name("function")?;
        }
        let source = self.text.as_bytes();
        let bound = |root: Option<&str>| {
            root.is_some_and(|root| {
                bindings
                    .modules
                    .iter()
                    .chain(&bindings.names)
                    .any(|bound| bound == root)
            })
        };
        match callee.kind() {
            "identifier" => {
                let text = callee.utf8_text(source).ok()?;
                (bindings.glob || bindings.names.iter().any(|bound| bound == text)).then_some(Reach::Direct)
            }
            "scoped_identifier" => bound(rust_roots(callee, source).first().copied()).then_some(Reach::Direct),
            _ => Some(if bound(chain_root(callee, source)) {
                Reach::Direct
            } else {
                Reach::Method
            }),
        }
    }

    /// The names the file binds to a package: from the imports `matches` accepts (each as `imported_modules` gives it),
    /// and in Rust from the crate `module` (see `module_of`), which a file names without importing it.
    pub fn bindings(&self, module: &str, matches: &dyn Fn(&str) -> bool) -> Bindings {
        let source = self.text.as_bytes();
        let text_of = |node: Node<'_>| node.utf8_text(source).unwrap_or("").to_owned();
        let mut bindings = Bindings::default();
        if self.family == Family::Rust {
            bindings.modules.push(module.to_owned());
        }
        let mut stack = vec![self.tree.root_node()];
        while let Some(node) = stack.pop() {
            match (self.family, node.kind()) {
                (Family::Python, "import_statement") => {
                    let mut cursor = node.walk();
                    for name in node.children_by_field_name("name", &mut cursor) {
                        let Some(root) = python_root(name, source).filter(|root| matches(root)) else {
                            continue;
                        };
                        // Without an alias the module goes by its own first segment.
                        let bound = name
                            .child_by_field_name("alias")
                            .map_or_else(|| root.to_owned(), text_of);
                        bindings.modules.push(bound);
                    }
                }
                (Family::Python, "import_from_statement")
                    if node
                        .child_by_field_name("module_name")
                        .is_some_and(|name| python_root(name, source).is_some_and(matches)) =>
                {
                    let mut cursor = node.walk();
                    for name in node.children_by_field_name("name", &mut cursor) {
                        let bound = match name.child_by_field_name("alias") {
                            Some(alias) => text_of(alias),
                            None => text_of(name),
                        };
                        bindings.names.push(bound);
                    }
                    let mut cursor = node.walk();
                    bindings.glob |= node
                        .named_children(&mut cursor)
                        .any(|child| child.kind() == "wildcard_import");
                }
                (Family::JavaScript, "import_statement")
                    if node
                        .child_by_field_name("source")
                        .is_some_and(|specifier| package_of(unquoted(&text_of(specifier))).is_some_and(matches)) =>
                {
                    javascript_bindings(node, source, &mut bindings);
                }
                (Family::JavaScript, "variable_declarator") => {
                    let required = node.child_by_field_name("value").is_some_and(|value| {
                        value.kind() == "call_expression"
                            && value
                                .child_by_field_name("function")
                                .is_some_and(|callee| text_of(callee) == "require")
                            && value
                                .child_by_field_name("arguments")
                                .and_then(|arguments| arguments.named_child(0))
                                .is_some_and(|first| package_of(unquoted(&text_of(first))).is_some_and(matches))
                    });
                    if required && let Some(target) = node.child_by_field_name("name") {
                        if target.kind() == "identifier" {
                            bindings.modules.push(text_of(target));
                        } else {
                            javascript_bindings(target, source, &mut bindings);
                        }
                    }
                }
                (Family::Rust, "use_declaration") => {
                    if let Some(argument) = node.child_by_field_name("argument") {
                        rust_bindings(argument, source, module, false, &mut bindings, 0);
                    }
                }
                (Family::Go, "import_spec") => {
                    let path = node
                        .child_by_field_name("path")
                        .map(|path| unquoted(&text_of(path)).to_owned());
                    if let Some(path) = path.filter(|path| matches(path)) {
                        match node.child_by_field_name("name") {
                            Some(name) if name.kind() == "dot" => bindings.glob = true,
                            Some(name) if name.kind() == "package_identifier" => bindings.modules.push(text_of(name)),
                            Some(_) => {}
                            None => bindings.modules.push(go_package_name(&path)),
                        }
                    }
                }
                _ => {}
            }
            let mut cursor = node.walk();
            stack.extend(node.named_children(&mut cursor));
        }
        bindings
    }

    /// The modules the file imports, sorted and without duplicates. Python: `import m`, `from m.x import y`.
    /// JavaScript and TypeScript: `import ... from`, `export ... from`, `require(...)` and `import(...)`, a scoped
    /// specifier keeping two segments as `a5c-ai/babysitter@feb68ab packages/kip-sdk/src/miner/code-miner.ts:435-440`
    /// (MIT) reduces it. Rust: the first segment of every `use` tree and path, `std` among them. Relative imports are
    /// the repo's own files and never count. Go: every import path as written.
    pub fn imported_modules(&self) -> Vec<String> {
        let source = self.text.as_bytes();
        let text_of = |node: Node<'_>| node.utf8_text(source).unwrap_or("");
        let mut modules = std::collections::BTreeSet::new();
        let mut stack = vec![self.tree.root_node()];
        while let Some(node) = stack.pop() {
            match (self.family, node.kind()) {
                (Family::Python, "import_statement") => {
                    let mut cursor = node.walk();
                    modules.extend(
                        node.children_by_field_name("name", &mut cursor)
                            .filter_map(|name| python_root(name, source)),
                    );
                }
                (Family::Python, "import_from_statement") => {
                    modules.extend(
                        node.child_by_field_name("module_name")
                            .and_then(|name| python_root(name, source)),
                    );
                }
                (Family::JavaScript, "import_statement" | "export_statement") => {
                    modules.extend(
                        node.child_by_field_name("source")
                            .and_then(|specifier| package_of(unquoted(text_of(specifier)))),
                    );
                }
                (Family::JavaScript, "call_expression") => {
                    let loads = node.child_by_field_name("function").is_some_and(|callee| {
                        callee.kind() == "import" || (callee.kind() == "identifier" && text_of(callee) == "require")
                    });
                    if loads {
                        modules.extend(
                            node.child_by_field_name("arguments")
                                .and_then(|arguments| arguments.named_child(0))
                                .filter(|first| first.kind() == "string")
                                .and_then(|specifier| package_of(unquoted(text_of(specifier)))),
                        );
                    }
                }
                (Family::Rust, "use_declaration") => {
                    modules.extend(
                        node.child_by_field_name("argument")
                            .map_or_else(Vec::new, |argument| rust_roots(argument, source)),
                    );
                }
                (Family::Rust, "scoped_identifier" | "scoped_type_identifier") => {
                    modules.extend(rust_roots(node, source).first().copied());
                }
                (Family::Go, "import_spec") => {
                    modules.extend(node.child_by_field_name("path").map(|path| unquoted(text_of(path))));
                }
                _ => {}
            }
            let mut cursor = node.walk();
            stack.extend(node.named_children(&mut cursor));
        }
        modules.into_iter().map(str::to_owned).collect()
    }
}

/// The identifier a callee chain starts from: `r` in `r.Session().get`, `z` in `z.string().parse`, `client` in
/// `client.get`.
fn chain_root<'s>(callee: Node<'_>, source: &'s [u8]) -> Option<&'s str> {
    let mut node = callee;
    loop {
        node = match node.kind() {
            "attribute" | "member_expression" => node.child_by_field_name("object")?,
            "field_expression" => node.child_by_field_name("value")?,
            "selector_expression" => node.child_by_field_name("operand")?,
            "call" | "call_expression" => node.child_by_field_name("function")?,
            "parenthesized_expression" => node.named_child(0)?,
            "identifier" => return node.utf8_text(source).ok(),
            _ => return None,
        };
    }
}

/// The names an `import` clause or a destructuring `require` binds: default and namespace imports name the module,
/// named imports and destructured properties name things from it.
fn javascript_bindings(node: Node<'_>, source: &[u8], bindings: &mut Bindings) {
    let text_of = |node: Node<'_>| node.utf8_text(source).unwrap_or("").to_owned();
    let mut stack = vec![node];
    while let Some(node) = stack.pop() {
        match node.kind() {
            "import_clause" => {
                let mut cursor = node.walk();
                for child in node.named_children(&mut cursor) {
                    match child.kind() {
                        "identifier" => bindings.modules.push(text_of(child)),
                        _ => stack.push(child),
                    }
                }
            }
            "namespace_import" => {
                let mut cursor = node.walk();
                if let Some(name) = node
                    .named_children(&mut cursor)
                    .find(|child| child.kind() == "identifier")
                {
                    bindings.modules.push(text_of(name));
                }
            }
            "import_specifier" => {
                let bound = node
                    .child_by_field_name("alias")
                    .or_else(|| node.child_by_field_name("name"));
                bindings.names.extend(bound.map(text_of));
            }
            "shorthand_property_identifier_pattern" => bindings.names.push(text_of(node)),
            "pair_pattern" => bindings.names.extend(node.child_by_field_name("value").map(text_of)),
            _ => {
                let mut cursor = node.walk();
                stack.extend(node.named_children(&mut cursor));
            }
        }
    }
}

/// A `use` tree or path nested deeper than this is not real code (the deepest in the wild has a handful of levels).
/// Below it nothing is read, so one crafted file cannot recurse until the stack overflows, which would end the indexer.
const MAX_USE_DEPTH: usize = 64;

/// The names a `use` tree binds from `module`; `inside` says the path so far is under it.
fn rust_bindings(node: Node<'_>, source: &[u8], module: &str, inside: bool, bindings: &mut Bindings, depth: usize) {
    if depth > MAX_USE_DEPTH {
        return;
    }
    let text_of = |node: Node<'_>| node.utf8_text(source).unwrap_or("").to_owned();
    let under = |path: Option<Node<'_>>| {
        inside || path.is_some_and(|path| rust_roots(path, source).first().copied() == Some(module))
    };
    match node.kind() {
        "identifier" if inside => bindings.names.push(text_of(node)),
        "scoped_identifier" if under(Some(node)) => {
            bindings.names.extend(node.child_by_field_name("name").map(text_of));
        }
        "use_as_clause" => {
            let path = node.child_by_field_name("path");
            let alias = node.child_by_field_name("alias").map(text_of);
            if path.is_some_and(|path| path.kind() == "identifier" && !inside && text_of(path) == module) {
                bindings.modules.extend(alias);
            } else if under(path) {
                bindings.names.extend(alias);
            }
        }
        "scoped_use_list" if under(node.child_by_field_name("path")) => {
            if let Some(list) = node.child_by_field_name("list") {
                rust_bindings(list, source, module, true, bindings, depth + 1);
            }
        }
        "use_list" => {
            let mut cursor = node.walk();
            for child in node.named_children(&mut cursor) {
                rust_bindings(child, source, module, inside, bindings, depth + 1);
            }
        }
        "use_wildcard" => {
            let mut cursor = node.walk();
            bindings.glob |= node
                .named_children(&mut cursor)
                .any(|path| inside || rust_roots(path, source).first().copied() == Some(module));
        }
        _ => {}
    }
}

/// The first segment of a Python import (`os` in `os.path`); None for a relative import, which is the repo's own.
fn python_root<'s>(node: Node<'_>, source: &'s [u8]) -> Option<&'s str> {
    let dotted = match node.kind() {
        "aliased_import" => node.child_by_field_name("name")?,
        "dotted_name" => node,
        _ => return None,
    };
    dotted.named_child(0)?.utf8_text(source).ok()
}

fn unquoted(literal: &str) -> &str {
    literal.trim_matches(|c| matches!(c, '"' | '\'' | '`'))
}

/// The package an import specifier names: two segments for a scoped one (`@types/node/fs` → `@types/node`), one for
/// the rest (`lodash/fp` → `lodash`). None for a relative or absolute path or a scheme (`node:fs`).
fn package_of(specifier: &str) -> Option<&str> {
    if specifier.is_empty() || specifier.starts_with(['.', '/']) || specifier.contains(':') {
        return None;
    }
    let segments = if specifier.starts_with('@') { 2 } else { 1 };
    let end = specifier
        .match_indices('/')
        .nth(segments - 1)
        .map_or(specifier.len(), |(slash, _)| slash);
    Some(&specifier[..end])
}

/// The first segments of a Rust path or `use` tree (`serde_json` in `serde_json::Value`); `crate`, `self` and `super`
/// are the crate's own, so they never count.
fn rust_roots<'s>(node: Node<'_>, source: &'s [u8]) -> Vec<&'s str> {
    rust_roots_within(node, source, 0)
}

fn rust_roots_within<'s>(node: Node<'_>, source: &'s [u8], depth: usize) -> Vec<&'s str> {
    if depth > MAX_USE_DEPTH {
        return Vec::new();
    }
    match node.kind() {
        "identifier" => node.utf8_text(source).ok().into_iter().collect(),
        "scoped_identifier" | "scoped_type_identifier" | "scoped_use_list" | "use_as_clause" => node
            .child_by_field_name("path")
            .map_or_else(Vec::new, |path| rust_roots_within(path, source, depth + 1)),
        "use_wildcard" | "use_list" => {
            let mut cursor = node.walk();
            node.named_children(&mut cursor)
                .flat_map(|child| rust_roots_within(child, source, depth + 1))
                .collect()
        }
        _ => Vec::new(),
    }
}

/// The language families with rules.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Family {
    Python,
    /// JavaScript, JSX, TypeScript and TSX share these node kinds.
    JavaScript,
    Rust,
    Go,
}

impl Family {
    fn of(language: &str) -> Option<Self> {
        match language {
            "Python" => Some(Self::Python),
            "JavaScript" | "JSX" | "TypeScript" | "TSX" => Some(Self::JavaScript),
            "Rust" => Some(Self::Rust),
            "Go" => Some(Self::Go),
            _ => None,
        }
    }

    fn call_kind(self) -> &'static str {
        match self {
            Self::Python => "call",
            _ => "call_expression",
        }
    }

    /// Node kinds the call's value flows up through on its way to a statement: member access, a further call on it,
    /// an `await`, parentheses.
    fn carries_value(self, kind: &str) -> bool {
        match self {
            Self::Python => matches!(kind, "attribute" | "call" | "await" | "parenthesized_expression"),
            Self::JavaScript => matches!(
                kind,
                "member_expression" | "call_expression" | "await_expression" | "parenthesized_expression"
            ),
            Self::Rust => matches!(
                kind,
                "field_expression" | "call_expression" | "await_expression" | "parenthesized_expression"
            ),
            Self::Go => matches!(
                kind,
                "selector_expression" | "call_expression" | "parenthesized_expression"
            ),
        }
    }
}

/// The call whose callee is the identifier `name` starting on `line`; a `name` passed as an argument is not one.
fn call_on_line<'t>(root: Node<'t>, text: &str, line: u32, name: &str, family: Family) -> Option<Node<'t>> {
    let skip = usize::try_from(line.checked_sub(1)?).ok()?;
    let start: usize = text.split_inclusive('\n').take(skip).map(str::len).sum();
    let row = text.get(start..)?.lines().next()?;
    let identifier = |c: char| c.is_alphanumeric() || c == '_';
    for (offset, _) in row.match_indices(name) {
        let (begin, end) = (start + offset, start + offset + name.len());
        let bounded = text[..begin].chars().next_back().is_none_or(|c| !identifier(c))
            && text[end..].chars().next().is_none_or(|c| !identifier(c));
        let Some(mut node) = root.descendant_for_byte_range(begin, end).filter(|_| bounded) else {
            continue;
        };
        while let Some(parent) = node.parent() {
            if parent.kind() == family.call_kind() {
                let callee = parent.child_by_field_name("function");
                if callee.is_some_and(|callee| callee.start_byte() <= begin && end <= callee.end_byte()) {
                    return Some(parent);
                }
                break;
            }
            node = parent;
        }
    }
    None
}

fn line_of(row: usize) -> u32 {
    u32::try_from(row + 1).unwrap_or(u32::MAX)
}

/// Whether `child` is the `field` child of `parent`.
fn is_field(parent: Node<'_>, field: &str, child: Node<'_>) -> bool {
    parent
        .child_by_field_name(field)
        .is_some_and(|node| node.id() == child.id())
}

fn classify(call: Node<'_>, source: &[u8], family: Family) -> (ErrorPath, u32) {
    let start = |node: Node<'_>| line_of(node.start_position().row);
    let text_of = |node: Node<'_>| node.utf8_text(source).unwrap_or("");
    // Follow the call's value up to its statement.
    let mut current = call;
    while let Some(parent) = current.parent() {
        match (family, parent.kind()) {
            (Family::Rust, "try_expression") => return (ErrorPath::Propagated, line_of(parent.end_position().row)),
            (Family::Rust, "match_expression" | "let_condition") if is_field(parent, "value", current) => {
                return (ErrorPath::Checked, start(parent));
            }
            (Family::Rust, "field_expression") if is_field(parent, "value", current) => {
                if let Some(field) = parent.child_by_field_name("field") {
                    match text_of(field) {
                        "unwrap" | "expect" => return (ErrorPath::Panics, start(field)),
                        "unwrap_or" | "unwrap_or_else" | "unwrap_or_default" | "ok" => {
                            return (ErrorPath::Checked, start(field));
                        }
                        _ => {}
                    }
                }
            }
            (Family::JavaScript, "member_expression") if is_field(parent, "object", current) => {
                let property = parent.child_by_field_name("property");
                if let Some(property) = property.filter(|property| text_of(*property) == "catch")
                    && parent.parent().is_some_and(|outer| outer.kind() == "call_expression")
                {
                    return (ErrorPath::Caught, start(property));
                }
            }
            _ => {}
        }
        if !family.carries_value(parent.kind()) {
            break;
        }
        current = parent;
    }
    if family == Family::Go
        && let Some(line) = go_err_check(current, source)
    {
        return (ErrorPath::Checked, line);
    }
    if family == Family::Rust && rust_returns(current) {
        return (ErrorPath::Propagated, start(call));
    }
    if matches!(family, Family::Python | Family::JavaScript) {
        let mut node = call;
        while let Some(parent) = node.parent() {
            if parent.kind() == "try_statement" && is_field(parent, "body", node) {
                let handler = match family {
                    Family::Python => {
                        let mut cursor = parent.walk();
                        parent
                            .named_children(&mut cursor)
                            .find(|child| matches!(child.kind(), "except_clause" | "except_group_clause"))
                    }
                    _ => parent.child_by_field_name("handler"),
                };
                if let Some(handler) = handler {
                    return (ErrorPath::Caught, start(handler));
                }
            }
            node = parent;
        }
    }
    (ErrorPath::Unhandled, start(call))
}

/// Whether the value is returned as it is: `return value` or a function body's tail expression.
fn rust_returns(value: Node<'_>) -> bool {
    let Some(parent) = value.parent() else {
        return false;
    };
    match parent.kind() {
        "return_expression" => true,
        "block" => {
            let tail = parent
                .named_child_count()
                .checked_sub(1)
                .and_then(|last| u32::try_from(last).ok())
                .and_then(|last| parent.named_child(last));
            tail.is_some_and(|tail| tail.id() == value.id())
                && parent.parent().is_some_and(|body| body.kind() == "function_item")
        }
        _ => false,
    }
}

/// How many statements after an assignment Go code may test its error before the check counts as missing.
const GO_CHECK_WINDOW: usize = 3;

/// Go's convention: the call's results are assigned, one of them an error variable (`err`, `readErr`), and an `if` or a
/// tagless `switch` tests that variable, either as the assignment's own `if` (`if _, err := f(); err != nil`) or within
/// the next few statements. Returns the line of that `if` or `switch`.
fn go_err_check(value: Node<'_>, source: &[u8]) -> Option<u32> {
    let list = value.parent().filter(|node| node.kind() == "expression_list")?;
    let assignment = list
        .parent()
        .filter(|node| matches!(node.kind(), "short_var_declaration" | "assignment_statement"))
        .filter(|node| is_field(*node, "right", list))?;
    let left = assignment.child_by_field_name("left")?;
    let mut cursor = left.walk();
    let error_names: Vec<&str> = left
        .named_children(&mut cursor)
        .filter_map(|node| node.utf8_text(source).ok())
        .filter(|name| *name == "err" || name.ends_with("Err"))
        .collect();
    let mentions_error = |node: Option<Node<'_>>| {
        node.and_then(|node| node.utf8_text(source).ok())
            .is_some_and(|text| error_names.iter().any(|name| text.contains(name)))
    };
    let tests_error = |statement: &Node<'_>| match statement.kind() {
        "if_statement" => mentions_error(statement.child_by_field_name("condition")),
        "expression_switch_statement" => mentions_error(Some(*statement)),
        _ => false,
    };
    if let Some(parent) = assignment
        .parent()
        .filter(|parent| is_field(*parent, "initializer", assignment))
    {
        return tests_error(&parent).then(|| line_of(parent.start_position().row));
    }
    std::iter::successors(assignment.next_named_sibling(), |node| node.next_named_sibling())
        .take(GO_CHECK_WINDOW)
        .find(tests_error)
        .map(|check| line_of(check.start_position().row))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn path(language: &str, text: &str, line: u32, name: &str) -> Option<(&'static str, u32)> {
        error_path(language, text, line, name).map(|(path, at)| (path.as_str(), at))
    }

    /// A use tree nested this deep is not real code. Each shape is read on the test's small stack: an unbounded
    /// recursion over it overflowed that, and in the indexer ends the process on one crafted file.
    #[test]
    fn a_deeply_nested_use_tree_is_read_without_overflowing_the_stack() {
        let depth = 100_000;
        let braces = format!("use serde::{}x{};\n", "a::{".repeat(depth), "}".repeat(depth));
        let path = format!("use {}x;\n", "a::".repeat(depth));
        let group = format!("use {}x{};\n", "{".repeat(depth), "}".repeat(depth));
        let alias = format!("use {}x as y{};\n", "a::{".repeat(depth), "}".repeat(depth));
        let wildcard = format!("use {}*{};\n", "a::{".repeat(depth), "}".repeat(depth));
        for text in [&braces, &path, &group, &alias, &wildcard] {
            let file = SourceFile::parse("Rust", text).expect("Rust parses");
            let bindings = file.bindings("a", &|_| true);
            assert!(bindings.names.len() <= 1, "{} names", bindings.names.len());
            let _ = file.bindings("serde", &|_| true);
            let _ = file.imported_modules();
        }
    }

    #[test]
    fn a_use_tree_as_deep_as_real_code_still_binds_its_names() {
        let text = "use serde::{de::{self, Deserialize}, ser::{Serialize as S, Serializer}};\nuse serde_json::*;\n";
        let file = SourceFile::parse("Rust", text).expect("Rust parses");
        let bindings = file.bindings("serde", &|_| true);
        assert_eq!(bindings.names, ["Deserialize", "S", "Serializer"]);
        assert_eq!(bindings.modules, ["serde"]);
        let json = file.bindings("serde_json", &|_| true);
        assert!(json.glob);
        assert_eq!(file.imported_modules(), ["serde", "serde_json"]);
    }

    const PYTHON: &str = "import requests\n\ndef fetch(url):\n    try:\n        response = requests.get(url)\n    except requests.RequestException as error:\n        log(error)\n    return requests.get(url)\n";

    #[test]
    fn python_try_except_catches_and_its_handler_does_not() {
        assert_eq!(path("Python", PYTHON, 5, "get"), Some(("caught", 6)));
        assert_eq!(path("Python", PYTHON, 8, "get"), Some(("unhandled", 8)));
        // A call inside the handler is not protected by that handler.
        assert_eq!(path("Python", PYTHON, 7, "log"), Some(("unhandled", 7)));
        let finally_only = "try:\n    run()\nfinally:\n    close()\n";
        assert_eq!(path("Python", finally_only, 2, "run"), Some(("unhandled", 2)));
    }

    const JAVASCRIPT: &str = "async function load(url) {\n  try {\n    await fetch(url);\n  } catch (error) {\n    report(error);\n  }\n  fetch(url).catch(report);\n  return fetch(url);\n}\n";

    #[test]
    fn javascript_and_typescript_catch_with_try_or_a_catch_call() {
        assert_eq!(path("JavaScript", JAVASCRIPT, 3, "fetch"), Some(("caught", 4)));
        assert_eq!(path("JavaScript", JAVASCRIPT, 7, "fetch"), Some(("caught", 7)));
        assert_eq!(path("JavaScript", JAVASCRIPT, 8, "fetch"), Some(("unhandled", 8)));
        let typescript = "async function load(url: string): Promise<void> {\n  try {\n    await client.get(url);\n  } catch (error: unknown) {\n    throw error;\n  }\n}\n";
        assert_eq!(path("TypeScript", typescript, 3, "get"), Some(("caught", 4)));
    }

    const RUST: &str = "fn run(text: &str) -> Result<Value, Error> {\n    let first = serde_json::from_str(text)?;\n    let second: Value = serde_json::from_str(text).unwrap();\n    match serde_json::from_str::<Value>(text) {\n        Ok(v) => v,\n        Err(e) => return Err(e.into()),\n    };\n    if let Err(error) = serde_json::from_str::<Value>(text) {\n        eprintln!(\"{error}\");\n    }\n    let body = client.get(url).send().await?;\n    serde_json::from_str::<Value>(text);\n    let fallback = serde_json::from_str(text).unwrap_or_default();\n    Ok(first)\n}\nfn parse(text: &str) -> Result<Value, Error> {\n    serde_json::from_str(text)\n}\nfn parse_again(text: &str) -> Result<Value, Error> {\n    return serde_json::from_str(text);\n}\nfn maybe(text: &str) -> Option<Value> {\n    serde_json::from_str(text).ok()\n}\n";

    #[test]
    fn rust_propagates_panics_checks_or_drops() {
        assert_eq!(path("Rust", RUST, 2, "from_str"), Some(("propagated", 2)));
        assert_eq!(path("Rust", RUST, 3, "from_str"), Some(("panics", 3)));
        assert_eq!(path("Rust", RUST, 4, "from_str"), Some(("checked", 4)));
        assert_eq!(path("Rust", RUST, 8, "from_str"), Some(("checked", 8)));
        // Through a chain of calls and an `.await`.
        assert_eq!(path("Rust", RUST, 11, "get"), Some(("propagated", 11)));
        assert_eq!(path("Rust", RUST, 12, "from_str"), Some(("unhandled", 12)));
        assert_eq!(path("Rust", RUST, 13, "from_str"), Some(("checked", 13)));
        // Returned to the caller, as the function's tail or with `return`.
        assert_eq!(path("Rust", RUST, 17, "from_str"), Some(("propagated", 17)));
        assert_eq!(path("Rust", RUST, 20, "from_str"), Some(("propagated", 20)));
        // `.ok()` turns the error into a `None` on purpose.
        assert_eq!(path("Rust", RUST, 23, "from_str"), Some(("checked", 23)));
    }

    const GO: &str = "func load(path string) error {\n\tdata, err := os.ReadFile(path)\n\tif err != nil {\n\t\treturn err\n\t}\n\tif _, err := os.Stat(path); err != nil {\n\t\treturn err\n\t}\n\tos.ReadFile(path)\n\tbody, _ := os.ReadFile(path)\n\t_ = data\n\t_ = body\n\treturn nil\n}\nfunc config(path string) {\n\traw, err := os.ReadFile(path)\n\tswitch {\n\tcase err != nil:\n\t\treturn\n\t}\n\tdata, readErr := os.ReadFile(path)\n\tline := string(data)\n\tif readErr == nil && line != \"\" {\n\t\tuse(raw)\n\t}\n}\n";

    #[test]
    fn go_checks_err_after_the_call_or_in_the_if() {
        assert_eq!(path("Go", GO, 2, "ReadFile"), Some(("checked", 3)));
        assert_eq!(path("Go", GO, 6, "Stat"), Some(("checked", 6)));
        assert_eq!(path("Go", GO, 9, "ReadFile"), Some(("unhandled", 9)));
        assert_eq!(path("Go", GO, 10, "ReadFile"), Some(("unhandled", 10)));
        // A tagless `switch` that tests the error, and an `if` two statements later.
        assert_eq!(path("Go", GO, 16, "ReadFile"), Some(("checked", 17)));
        assert_eq!(path("Go", GO, 21, "ReadFile"), Some(("checked", 23)));
    }

    #[test]
    fn no_rule_or_no_call_gives_none() {
        assert_eq!(path("Markdown", "# get\n", 1, "get"), None);
        assert_eq!(path("Python", PYTHON, 1, "get"), None);
        // `get` passed as a value is not a call to it.
        assert_eq!(path("Python", "handlers = map(get, items)\n", 1, "get"), None);
    }

    #[test]
    fn imports_are_read_per_language_and_relative_ones_are_local() {
        let imports = |language: &str, text: &str, module: &str| {
            SourceFile::parse(language, text).is_some_and(|file| file.imported_modules().iter().any(|m| m == module))
        };
        assert!(imports("Python", "import requests\n", "requests"));
        assert!(imports(
            "Python",
            "from requests.adapters import HTTPAdapter\n",
            "requests"
        ));
        assert!(imports("Python", "import os, requests as r\n", "requests"));
        assert!(!imports("Python", "import requests_toolbelt\n", "requests"));
        assert!(!imports("Python", "from .requests import session\n", "requests"));
        assert!(!imports(
            "Python",
            "# import requests\nname = 'import requests'\n",
            "requests"
        ));
        assert!(imports("TypeScript", "import { z } from \"zod\";\n", "zod"));
        assert!(imports("JavaScript", "const fp = require('lodash/fp');\n", "lodash"));
        assert!(imports(
            "TSX",
            "import type { Stats } from '@types/node/fs';\n",
            "@types/node"
        ));
        assert!(imports(
            "JavaScript",
            "const chalk = await import(\"chalk\");\n",
            "chalk"
        ));
        assert!(imports("TypeScript", "export { parse } from 'yaml';\n", "yaml"));
        assert!(!imports("JavaScript", "import x from './lodash';\n", "lodash"));
        assert!(!imports("JavaScript", "import x from 'lodash-es';\n", "lodash"));
        assert!(imports("Rust", "use serde_json::Value;\n", "serde_json"));
        assert!(imports(
            "Rust",
            "fn f(s: &str) { let _ = serde_json::from_str::<u8>(s); }\n",
            "serde_json"
        ));
        assert!(!imports(
            "Rust",
            "use my_serde_json::Value;\n// serde_json::from_str is slow\n",
            "serde_json"
        ));
        assert!(SourceFile::parse("Markdown", "import requests\n").is_none());
    }

    #[test]
    fn a_package_is_imported_by_its_module_name() {
        assert_eq!(module_of(Ecosystem::Cargo, "serde-json"), "serde_json");
        assert_eq!(module_of(Ecosystem::Npm, "@types/node"), "@types/node");
        assert_eq!(module_of(Ecosystem::PyPI, "typing-extensions"), "typing_extensions");
    }

    #[test]
    fn a_call_reaches_the_package_directly_or_on_another_object() {
        let reach = |language: &str, text: &str, module: &str, line: u32, name: &str| {
            let file = SourceFile::parse(language, text).expect("parsed");
            file.reach(line, name, &file.bindings(module, &|imported| imported == module))
                .map(Reach::as_str)
        };
        let python = "import requests as r\nfrom requests import get\n\nr.get(url)\nget(url)\nsession.get(url)\nconfig.get('k')\nr.Session().get(url)\n";
        assert_eq!(reach("Python", python, "requests", 4, "get"), Some("direct"));
        assert_eq!(reach("Python", python, "requests", 5, "get"), Some("direct"));
        assert_eq!(reach("Python", python, "requests", 6, "get"), Some("method"));
        assert_eq!(reach("Python", python, "requests", 7, "get"), Some("method"));
        assert_eq!(reach("Python", python, "requests", 8, "get"), Some("direct"));
        // A function of the file's own with the same name is not the package's.
        let local = "import requests\n\ndef get(url):\n    return url\n\nget('x')\n";
        assert_eq!(reach("Python", local, "requests", 6, "get"), None);

        let javascript = "import React, { useState } from 'react';\nimport * as z from 'zod';\nconst yaml = require('yaml');\n\nReact.useState(0);\nuseState(1);\nz.string().parse(x);\nschema.parse(x);\nyaml.parse(text);\n";
        assert_eq!(reach("JavaScript", javascript, "react", 5, "useState"), Some("direct"));
        assert_eq!(reach("JavaScript", javascript, "react", 6, "useState"), Some("direct"));
        assert_eq!(reach("JavaScript", javascript, "zod", 7, "parse"), Some("direct"));
        assert_eq!(reach("JavaScript", javascript, "zod", 8, "parse"), Some("method"));
        assert_eq!(reach("JavaScript", javascript, "yaml", 9, "parse"), Some("direct"));

        let rust = "use serde_json::{from_str, Value};\nuse reqwest as http;\n\nfn f() {\n    serde_json::from_str::<Value>(s);\n    from_str::<Value>(s);\n    http::get(url);\n    client.get(url);\n    toml::from_str::<Value>(s);\n}\n";
        assert_eq!(reach("Rust", rust, "serde_json", 5, "from_str"), Some("direct"));
        assert_eq!(reach("Rust", rust, "serde_json", 6, "from_str"), Some("direct"));
        assert_eq!(reach("Rust", rust, "reqwest", 7, "get"), Some("direct"));
        assert_eq!(reach("Rust", rust, "reqwest", 8, "get"), Some("method"));
        // Another crate's path is not this one's.
        assert_eq!(reach("Rust", rust, "serde_json", 9, "from_str"), None);
    }

    #[test]
    fn a_file_lists_the_modules_it_imports() {
        let modules = |language: &str, text: &str| {
            SourceFile::parse(language, text).map_or_else(Vec::new, |file| file.imported_modules())
        };
        assert_eq!(
            modules(
                "Python",
                "import os, requests as r\nfrom yaml import safe_load\nfrom . import local\n"
            ),
            ["os", "requests", "yaml"]
        );
        assert_eq!(
            modules(
                "TypeScript",
                "import { z } from 'zod';\nimport x from './x';\nconst fp = require('lodash/fp');\nexport * from '@scope/pkg/sub';\n"
            ),
            ["@scope/pkg", "lodash", "zod"]
        );
        assert_eq!(
            modules(
                "Rust",
                "use serde_json::Value;\nuse crate::local;\nfn f() { tokio::spawn(async {}); std::mem::drop(1); }\n"
            ),
            ["serde_json", "std", "tokio"]
        );
        assert_eq!(
            modules(
                "Go",
                "package main\n\nimport (\n\t\"fmt\"\n\tu \"github.com/google/uuid\"\n)\nimport \"gopkg.in/yaml.v3\"\n"
            ),
            ["fmt", "github.com/google/uuid", "gopkg.in/yaml.v3"]
        );
    }

    #[test]
    fn a_go_call_reaches_its_package_by_name_or_alias() {
        let go = "package main\n\nimport (\n\t\"github.com/google/uuid\"\n\ty \"github.com/x/y/v2\"\n\t\"gopkg.in/yaml.v3\"\n)\n\nfunc f() {\n\tuuid.New()\n\ty.New()\n\tyaml.Marshal(v)\n\tobj.New()\n\tNew()\n}\n";
        let reach = |module: &str, line: u32, name: &str| {
            let file = SourceFile::parse("Go", go).expect("parsed");
            file.reach(line, name, &file.bindings(module, &|imported| imported == module))
                .map(Reach::as_str)
        };
        assert_eq!(reach("github.com/google/uuid", 10, "New"), Some("direct"));
        assert_eq!(reach("github.com/x/y/v2", 11, "New"), Some("direct"));
        assert_eq!(reach("gopkg.in/yaml.v3", 12, "Marshal"), Some("direct"));
        assert_eq!(reach("github.com/google/uuid", 13, "New"), Some("method"));
        // A bare call is the package's only after a dot import.
        assert_eq!(reach("github.com/google/uuid", 14, "New"), None);
        assert_eq!(super::ecosystem_for("Go"), Some(Ecosystem::Go));
    }

    #[test]
    fn an_overlong_import_names_no_package() {
        // Corpus text: a file can hold an import path of any length, and every Go prefix would be a new string.
        let long = format!("a.b/{}", "c/".repeat(200));
        assert!(package_names(Ecosystem::Go, &long).is_empty());
        assert!(package_names(Ecosystem::Npm, &"x".repeat(300)).is_empty());
        assert_eq!(
            package_names(Ecosystem::Go, "github.com/x/y/v2/sub"),
            [
                "github.com/x/y/v2/sub",
                "github.com/x/y/v2",
                "github.com/x/y",
                "github.com/x",
                "github.com"
            ]
        );
    }
}
