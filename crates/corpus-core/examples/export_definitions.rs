//! Bake-off tool (2026-10-30): the symbol definitions of every file in a bake-off export, for the
//! definition-aware lexical lever (`bakeoff/definitions.py`). Reads `files.jsonl` (repo, path, language, text) and
//! writes one JSON line per file with its definitions: name, kind and lines, from the same tagger the engine uses.
//!
//! Usage: cargo run -p corpus-core --example export_definitions -- data/bakeoff/export/files.jsonl OUT.jsonl
use std::io::{BufRead, BufReader, BufWriter, Write};

use corpus_core::symbols::Tagger;
use serde_json::{Value, json};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args().skip(1);
    let (Some(input), Some(output)) = (args.next(), args.next()) else {
        return Err("usage: export_definitions FILES.jsonl OUT.jsonl".into());
    };
    let mut tagger = Tagger::new();
    let mut out = BufWriter::new(std::fs::File::create(&output)?);
    let (mut files, mut tagged, mut definitions) = (0, 0, 0);
    for line in BufReader::new(std::fs::File::open(&input)?).lines() {
        let file: Value = serde_json::from_str(&line?)?;
        let field = |key: &str| file.get(key).and_then(Value::as_str).unwrap_or_default().to_string();
        files += 1;
        let Some(symbols) = tagger.symbols(&field("language"), &field("text"))? else {
            continue;
        };
        tagged += 1;
        let defs: Vec<Value> = symbols
            .symbols
            .iter()
            .filter(|symbol| symbol.is_definition)
            .map(|symbol| {
                json!([
                    symbol.name,
                    symbol.kind,
                    symbol.name_line,
                    symbol.start_line,
                    symbol.end_line
                ])
            })
            .collect();
        definitions += defs.len();
        writeln!(
            out,
            "{}",
            json!({"repo": field("repo"), "path": field("path"), "definitions": defs})
        )?;
    }
    out.flush()?;
    eprintln!("{files} files, {tagged} with a grammar, {definitions} definitions");
    Ok(())
}
