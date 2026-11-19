"""Another line-window size over the export's files, the engine's chunker with other numbers.

Usage: python -I bakeoff/windows.py WINDOW_LINES WINDOW_STEP --out DIR [--export DIR]
Rebuilds each file from the export's overlapping chunks, then cuts it as `chunk.rs` does: a window over the token budget
splits greedily at line boundaries, and blank windows are dropped. Counts tokens with the engine's tokenizer, which pads
and truncates nothing.
"""

import argparse
import json
from collections import defaultdict
from pathlib import Path

from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parent.parent
TOKENIZER = (
    ROOT
    / "data/bakeoff-models/hub/models--Teradata--granite-embedding-english-r2/snapshots"
    / "cb87d70caafcbb4b13471cee19238c50d2548a7f/tokenizer.json"
)
MAX_TOKENS = 1024


def file_lines(chunks: list[dict[str, object]]) -> list[str]:
    """The file's lines; a line no chunk holds was blank."""
    by_number: dict[int, str] = {}
    for chunk in chunks:
        for offset, line in enumerate(str(chunk["text"]).splitlines(keepends=True)):
            by_number[int(chunk["start_line"]) + offset] = line
    return [by_number.get(number, "\n") for number in range(1, max(by_number) + 1)]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("window", type=int)
    parser.add_argument("step", type=int)
    parser.add_argument("--export", type=Path, default=ROOT / "data/bakeoff/export")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    tokenizer = Tokenizer.from_file(str(TOKENIZER))

    def fits(text: str) -> bool:
        return len(tokenizer.encode(text).ids) <= MAX_TOKENS

    files: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for line in (args.export / "chunks.jsonl").read_text(encoding="utf-8").splitlines():
        chunk = json.loads(line)
        files[(chunk["repo"], chunk["path"])].append(chunk)
    out: list[dict[str, object]] = []
    for (repo, path), chunks in files.items():
        head = str(chunks[0]["embed_text"]).split("\n", 1)[0]
        lines = file_lines(chunks)
        spans: list[tuple[int, int]] = []
        start = 0
        while start < len(lines):
            end = min(start + args.window, len(lines))
            if fits(f"{head}\n{''.join(lines[start:end])}"):
                spans.append((start, end))
            else:
                at = start
                while at < end:
                    stop = at + 1
                    while stop < end and fits(f"{head}\n{''.join(lines[at : stop + 1])}"):
                        stop += 1
                    spans.append((at, stop))
                    at = stop
            if end == len(lines):
                break
            start += args.step
        for first, last in spans:
            text = "".join(lines[first:last])
            if text.strip():
                embed_text = f"{head}\n{text}"
                out.append(
                    {
                        "repo": repo,
                        "commit": chunks[0]["commit"],
                        "path": path,
                        "start_line": first + 1,
                        "end_line": last,
                        "text": text,
                        "embed_text": embed_text,
                        "over_budget": not fits(embed_text),
                    }
                )
    args.out.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(chunk, ensure_ascii=False) + "\n" for chunk in out)
    (args.out / "chunks.jsonl").write_text(body, encoding="utf-8")
    tokens = sorted(len(tokenizer.encode(str(chunk["embed_text"])).ids) for chunk in out)
    over = sum(bool(chunk["over_budget"]) for chunk in out)
    print(f"{args.window}/{args.step}: {len(out)} chunks, median {tokens[len(tokens) // 2]} tokens, {over} over budget")


if __name__ == "__main__":
    main()
