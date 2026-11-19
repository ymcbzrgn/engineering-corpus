use std::convert::Infallible;

use corpus_core::chunk::{Chunk, chunk_text, header, language};

fn numbered_lines(n: usize) -> String {
    (1..=n).map(|i| format!("line {i}\n")).collect()
}

fn never_full(_: &str) -> Result<usize, Infallible> {
    Ok(0)
}

fn line_count(text: &str) -> Result<usize, Infallible> {
    Ok(text.lines().count())
}

fn byte_len(text: &str) -> Result<usize, Infallible> {
    Ok(text.len())
}

fn ranges(chunks: &[Chunk]) -> Vec<(usize, usize)> {
    chunks.iter().map(|c| (c.start_line, c.end_line)).collect()
}

#[test]
fn a_small_file_is_one_chunk_with_the_header_on_top() {
    let text = "fn main() {}\n";
    let chunks = chunk_text(text, "a/b · src/main.rs · Rust", 1024, never_full).unwrap();
    let expected = Chunk {
        start_line: 1,
        end_line: 1,
        text: text.to_owned(),
        embed_text: format!("a/b · src/main.rs · Rust\n{text}"),
        over_budget: false,
    };
    assert_eq!(chunks, [expected]);
}

#[test]
fn windows_are_sixty_lines_and_start_every_fifty() {
    let windows = |n| ranges(&chunk_text(&numbered_lines(n), "h", 1024, never_full).unwrap());
    assert_eq!(windows(60), [(1, 60)]);
    assert_eq!(windows(61), [(1, 60), (51, 61)]);
    assert_eq!(windows(120), [(1, 60), (51, 110), (101, 120)]);
}

#[test]
fn empty_and_blank_text_give_no_chunks() {
    assert!(chunk_text("", "h", 1024, never_full).unwrap().is_empty());
    assert!(chunk_text("\n  \n\t\r\n", "h", 1024, never_full).unwrap().is_empty());
}

#[test]
fn line_endings_and_a_missing_final_newline_are_kept() {
    let text = "a\r\nb\r\nc";
    let chunks = chunk_text(text, "h", 1024, never_full).unwrap();
    assert_eq!(ranges(&chunks), [(1, 3)]);
    assert_eq!(chunks[0].text, text);
}

#[test]
fn an_over_budget_window_splits_at_line_boundaries() {
    // The budget is the header line plus ten lines.
    let chunks = chunk_text(&numbered_lines(60), "h", 11, line_count).unwrap();
    assert_eq!(
        ranges(&chunks),
        [(1, 10), (11, 20), (21, 30), (31, 40), (41, 50), (51, 60)]
    );
    assert!(chunks.iter().all(|c| !c.over_budget));
}

#[test]
fn a_single_line_over_budget_becomes_its_own_flagged_chunk() {
    let long = "x".repeat(200);
    let text = format!("short\n{long}\nshort\n");
    let chunks = chunk_text(&text, "h", 50, byte_len).unwrap();
    assert_eq!(ranges(&chunks), [(1, 1), (2, 2), (3, 3)]);
    assert_eq!(chunks[1].text, format!("{long}\n"));
    assert_eq!(
        chunks.iter().map(|c| c.over_budget).collect::<Vec<_>>(),
        [false, true, false]
    );
}

#[test]
fn a_line_over_budget_inside_the_overlap_of_two_windows_is_one_chunk() {
    // Lines 51 to 60 belong to two windows. A line there that is over budget on its own is cut out of both windows
    // as the same piece; the store and the fusion identify a chunk by its lines, so it must be kept once.
    let mut lines: Vec<String> = (1..=100).map(|i| format!("l{i}\n")).collect();
    lines[54] = format!("{}\n", "x".repeat(300));
    let chunks = chunk_text(&lines.concat(), "h", 200, byte_len).unwrap();
    let long: Vec<_> = chunks
        .iter()
        .filter(|c| (c.start_line, c.end_line) == (55, 55))
        .collect();
    assert_eq!(long.len(), 1, "{:?}", ranges(&chunks));
    assert!(long[0].over_budget);
    assert_eq!(long[0].text, lines[54]);
    // everything else is as it was: the neighbours still cover lines 51 to 54 and 56 to 60 in each window
    for line in (51..=54).chain(56..=60) {
        assert!(
            chunks.iter().any(|c| c.start_line <= line && line <= c.end_line),
            "line {line}"
        );
    }
}

#[test]
fn token_counter_errors_propagate() {
    let result = chunk_text(&numbered_lines(3), "h", 10, |_: &str| {
        Err::<usize, _>("tokenizer failed")
    });
    assert_eq!(result, Err("tokenizer failed"));
}

#[test]
fn headers_name_the_repo_path_and_language() {
    assert_eq!(
        header("pallets/itsdangerous", "src/itsdangerous/signer.py"),
        "pallets/itsdangerous · src/itsdangerous/signer.py · Python"
    );
    for (path, expected) in [
        ("src/lib.rs", "Rust"),
        ("README.md", "Markdown"),
        ("source/index.TS", "TypeScript"),
        ("Makefile", "Makefile"),
        ("docker/Dockerfile", "Dockerfile"),
        ("lib/main.dart", "Dart"),
        ("lib/app.ex", "Elixir"),
        ("test/app_test.exs", "Elixir"),
        ("CMakeLists.txt", "CMake"),
        ("LICENSE", "Text"),
        ("a.unknown", "Text"),
    ] {
        assert_eq!(language(path), expected, "{path}");
    }
}

/// xorshift64*, so the property test needs no extra dependency and stays reproducible.
struct Rng(u64);

impl Rng {
    fn below(&mut self, n: usize) -> usize {
        let mut x = self.0;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.0 = x;
        (x.wrapping_mul(0x2545_F491_4F6C_DD1D) % n as u64) as usize
    }
}

#[test]
fn every_non_blank_line_is_covered_and_chunks_are_exact_slices() {
    let head = "repo · path · Text";
    let mut rng = Rng(0x9E37_79B9_7F4A_7C15);
    for _ in 0..300 {
        let n = rng.below(250);
        let lines: Vec<String> = (0..n)
            .map(|_| match rng.below(5) {
                0 => "\n".to_owned(),
                1 => "   \t\n".to_owned(),
                2 => format!("{}\r\n", "y".repeat(rng.below(40))),
                _ => format!("{}\n", "x".repeat(1 + rng.below(120))),
            })
            .collect();
        let text = lines.concat();
        let budget = 20 + rng.below(400);
        let chunks = chunk_text(&text, head, budget, byte_len).unwrap();

        let mut covered = vec![false; n];
        for c in &chunks {
            assert!(1 <= c.start_line && c.start_line <= c.end_line && c.end_line <= n);
            assert_eq!(c.text, lines[c.start_line - 1..c.end_line].concat());
            assert_eq!(c.embed_text, format!("{head}\n{}", c.text));
            assert!(!c.text.trim().is_empty());
            let fits = c.embed_text.len() <= budget;
            assert_eq!(c.over_budget, !fits);
            assert!(
                fits || c.start_line == c.end_line,
                "only a single line may exceed the budget"
            );
            covered[c.start_line - 1..c.end_line].fill(true);
        }
        for (i, line) in lines.iter().enumerate() {
            assert!(line.trim().is_empty() || covered[i], "line {} is not covered", i + 1);
        }
        let mut keys = ranges(&chunks);
        keys.sort_unstable();
        keys.dedup();
        assert_eq!(
            keys.len(),
            chunks.len(),
            "two chunks with the same lines: {:?}",
            ranges(&chunks)
        );
        assert_eq!(chunks, chunk_text(&text, head, budget, byte_len).unwrap());
    }
}
