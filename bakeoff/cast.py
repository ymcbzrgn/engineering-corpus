"""cAST chunker arm: cut code files along their syntax tree instead of fixed line windows.

It follows astchunk's split-merge (yilinjz/astchunk @ 82029ad, MIT, src/astchunk/astchunk_builder.py:46-178), sized in
tokens of the engine's reference tokenizer (Jina v2 code, special tokens included) rather than in characters:
- a file whose embedded text fits the budget is one chunk;
- otherwise sibling nodes are packed greedily into windows. A node over the budget closes the window and is cut
  along its children in the same way; only siblings merge.
- then, unlike astchunk, fragments under 32 tokens join the next window (the last one joins the window before it),
  since split-merge alone cuts `export class Ky {` off its body. --strict skips this step.
Chunks hold whole lines, so a window that starts or ends mid-line takes the rest of that line. Files without a
grammar here keep the engine's line windows unchanged, so the arms differ only in how code is cut.

--symbol-header adds the enclosing definitions to the header line, for example `... · Swift · struct Client >
func send(...)`: the no-LLM form of contextual retrieval (docs/legacy-reference.md:1576).

Usage: python -I cast.py --export data/bakeoff/export --out DIR [--budget 1024] [--symbol-header] [--strict]
"""

import argparse
import bisect
import importlib
import itertools
import json
import statistics
import sys
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer
from tree_sitter import Language, Node, Parser

ARMS = Path(__file__).resolve().parent / "arms.toml"
# File suffix -> (grammar module, language function). .h files are C (scrcpy) and C++ (fmt); the C++ grammar takes
# both, and the stats report its parse error rate. Dart has no grammar wheel from its grammar's repo (pyproject.toml).
GRAMMARS = {
    ".c": ("c", "language"),
    ".h": ("cpp", "language"),
    ".cc": ("cpp", "language"),
    ".cpp": ("cpp", "language"),
    ".cxx": ("cpp", "language"),
    ".hh": ("cpp", "language"),
    ".hpp": ("cpp", "language"),
    ".ex": ("elixir", "language"),
    ".exs": ("elixir", "language"),
    ".go": ("go", "language"),
    ".java": ("java", "language"),
    ".js": ("javascript", "language"),
    ".jsx": ("javascript", "language"),
    ".mjs": ("javascript", "language"),
    ".cjs": ("javascript", "language"),
    ".py": ("python", "language"),
    ".rs": ("rust", "language"),
    ".swift": ("swift", "language"),
    ".ts": ("typescript", "language_typescript"),
    ".mts": ("typescript", "language_typescript"),
    ".cts": ("typescript", "language_typescript"),
    ".tsx": ("typescript", "language_tsx"),
}
# Node types that name an enclosing definition in --symbol-header.
DEFINITIONS = (
    "class",
    "function",
    "method",
    "struct",
    "enum",
    "interface",
    "impl",
    "trait",
    "protocol",
    "extension",
    "module",
    "namespace",
    "constructor",
)
TINY = 32


def split_inclusive(text: str) -> list[str]:
    """Lines with their newline, split on "\\n" only, like the engine's line chunker (`split_inclusive('\\n')`)."""
    parts = text.split("\n")
    return [p + "\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


@dataclass(frozen=True, slots=True)
class Window:
    start: int  # byte offsets into the file
    end: int
    path: tuple[str, ...]  # signatures of the enclosing definitions, outermost first


def reference_tokenizer() -> Tokenizer:
    arms = tomllib.loads(ARMS.read_text(encoding="utf-8"))["embedders"]
    jina = next(a for a in arms if a["name"] == "jina-v2-code")
    tokenizer = Tokenizer.from_file(hf_hub_download(jina["model"], "tokenizer.json", revision=jina["revision"]))
    tokenizer.no_padding()
    tokenizer.no_truncation()
    return tokenizer


def parser_for(suffix: str, cache: dict[str, Parser]) -> Parser | None:
    if suffix not in GRAMMARS:
        return None
    if suffix not in cache:
        module, function = GRAMMARS[suffix]
        cache[suffix] = Parser(Language(getattr(importlib.import_module(f"tree_sitter_{module}"), function)()))
    return cache[suffix]


def signature(node: Node, data: bytes) -> str:
    """The definition's first line that is not an attribute or decorator, without its opening brace or colon.

    A C or C++ function uses its declarator (name and parameters): scrcpy puts `static bool` on a line of its own.
    """
    declarator = node.child_by_field_name("declarator") if node.type == "function_definition" else None
    if declarator is not None:
        node = declarator
    for line in data[node.start_byte : node.end_byte].split(b"\n"):
        text = line.decode("utf-8", "replace").strip()
        if text and not text.startswith(("@", "#[")):
            return text.rstrip("{:").strip()[:120]
    return ""


def joined_path(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
    """The deeper path when one encloses the other, else what they share."""
    if a == b[: len(a)]:
        return b
    if b == a[: len(b)]:
        return a
    shared = 0
    while a[shared] == b[shared]:
        shared += 1
    return a[:shared]


class FileCutter:
    def __init__(self, text: str, tokenizer: Tokenizer, cap: int, symbols: bool, strict: bool) -> None:
        self.data = text.encode("utf-8")
        self.cap = cap
        # Without --strict, windows leave room for a fragment under TINY tokens to join them (coalesce).
        self.pack_cap = cap if strict else cap - TINY
        self.strict = strict
        self.symbols = symbols
        self.tokenizer = tokenizer
        self.path_costs: dict[tuple[str, ...], int] = {(): 0}
        # Token starts as byte offsets, from one pass over the whole file: the size of any span is then two bisects.
        char_bytes = [0]
        for ch in text:
            char_bytes.append(char_bytes[-1] + len(ch.encode("utf-8")))
        offsets = tokenizer.encode(text, add_special_tokens=False).offsets
        self.starts = [char_bytes[start] for start, _ in offsets]
        self.line_starts = [0] + [i + 1 for i, b in enumerate(self.data) if b == 0x0A]

    def size(self, start: int, end: int) -> int:
        return bisect.bisect_left(self.starts, end) - bisect.bisect_left(self.starts, start)

    def path_cost(self, path: tuple[str, ...]) -> int:
        """Tokens that `path` adds to the header line."""
        if path not in self.path_costs:
            suffix = " · " + " > ".join(path)
            self.path_costs[path] = len(self.tokenizer.encode(suffix, add_special_tokens=False).ids)
        return self.path_costs[path]

    def cut(self, root: Node) -> list[Window]:
        if self.size(0, len(self.data)) <= self.cap:
            return [Window(0, len(self.data), ())]
        windows = self.pack(root.children, ())
        return windows if self.strict else self.coalesce(windows)

    def coalesce(self, windows: list[Window]) -> list[Window]:
        """Join fragments under TINY tokens (`export class Ky {` cut off from its body, a closing `};`) to the next
        window, or the last one to the window before it. Split-merge alone leaves them: 20% of TypeScript chunks."""
        out: list[Window] = []
        pending: Window | None = None
        for window in windows:
            if pending is not None:
                window = Window(pending.start, window.end, joined_path(pending.path, window.path))
                pending = None
            if self.size(window.start, window.end) < TINY:
                pending = window
            else:
                out.append(window)
        if pending is not None:
            joined = joined_path(out[-1].path, pending.path) if out else ()
            if out and self.size(out[-1].start, pending.end) <= self.cap - self.path_cost(joined):
                out[-1] = Window(out[-1].start, pending.end, joined)
            else:
                out.append(pending)
        return out

    def pack(self, nodes: list[Node], path: tuple[str, ...]) -> list[Window]:
        cap = self.pack_cap - self.path_cost(path)
        windows: list[Window] = []
        start = end = -1
        for node in nodes:
            if start >= 0 and self.size(start, node.end_byte) <= cap:
                end = node.end_byte
                continue
            if start >= 0:
                windows.append(Window(start, end, path))
                start = -1
            if self.size(node.start_byte, node.end_byte) <= cap:
                start, end = node.start_byte, node.end_byte
            elif node.child_count:
                inner = path
                kind = node.type
                if self.symbols and "body" not in kind and "arrow" not in kind and any(w in kind for w in DEFINITIONS):
                    name = signature(node, self.data)
                    inner = (*path, name) if name else path
                windows.extend(self.pack(node.children, inner))
            else:
                windows.extend(self.split_lines(node.start_byte, node.end_byte, path))
        if start >= 0:
            windows.append(Window(start, end, path))
        return windows

    def split_lines(self, start: int, end: int, path: tuple[str, ...]) -> list[Window]:
        """A leaf over the budget (a huge literal): greedy whole lines, a single line over budget on its own."""
        bounds = [start, *(b for b in self.line_starts if start < b < end), end]
        windows: list[Window] = []
        cap = self.pack_cap - self.path_cost(path)
        first = bounds[0]
        for a, b in itertools.pairwise(bounds[1:]):
            if self.size(first, b) > cap:
                windows.append(Window(first, a, path))
                first = a
        windows.append(Window(first, end, path))
        return windows

    def line_of(self, offset: int) -> int:
        return bisect.bisect_right(self.line_starts, offset)  # 1-based


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--budget", type=int, default=1024)
    parser.add_argument("--symbol-header", action="store_true")
    parser.add_argument("--strict", action="store_true", help="astchunk split-merge only, without coalescing")
    args = parser.parse_args()

    tokenizer = reference_tokenizer()
    special = len(tokenizer.encode("", add_special_tokens=True).ids)
    line_chunks: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for line in (args.export / "chunks.jsonl").read_text(encoding="utf-8").splitlines():
        chunk = json.loads(line)
        line_chunks[(chunk["repo"], chunk["path"])].append(chunk)

    parsers: dict[str, Parser] = {}
    out: list[dict[str, object]] = []
    stats: dict[str, Counter[str]] = defaultdict(Counter)
    sizes: dict[str, list[int]] = defaultdict(list)
    for line in (args.export / "files.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        key = (record["repo"], record["path"])
        if not line_chunks[key]:
            continue
        suffix = Path(record["path"]).suffix.lower()
        grammar = parser_for(suffix, parsers)
        if grammar is None:
            out.extend(line_chunks[key])
            stats["line windows"]["files"] += 1
            stats["line windows"]["chunks"] += len(line_chunks[key])
            continue
        header = str(line_chunks[key][0]["embed_text"]).split("\n", 1)[0]
        text = record["text"]
        tree = grammar.parse(text.encode("utf-8"))
        counts = stats[suffix]
        counts["files"] += 1
        counts["parse errors"] += tree.root_node.has_error
        cap = args.budget - special - len(tokenizer.encode(header + "\n", add_special_tokens=False).ids)
        cutter = FileCutter(text, tokenizer, cap, args.symbol_header, args.strict)
        lines = split_inclusive(text)
        covered: set[int] = set()
        for window in cutter.cut(tree.root_node):
            first, last = cutter.line_of(window.start), cutter.line_of(max(window.start, window.end - 1))
            body = "".join(lines[first - 1 : last])
            if not body.strip():
                continue
            covered.update(range(first, last + 1))
            head = f"{header} · {' > '.join(window.path)}" if window.path else header
            embed_text = f"{head}\n{body}"
            tokens = len(tokenizer.encode(embed_text, add_special_tokens=True).ids)
            counts["chunks"] += 1
            counts["over budget"] += tokens > args.budget
            counts["tiny"] += tokens < TINY
            sizes[suffix].append(tokens)
            out.append(
                {
                    "repo": record["repo"],
                    "commit": record["commit"],
                    "path": record["path"],
                    "start_line": first,
                    "end_line": last,
                    "text": body,
                    "embed_text": embed_text,
                    "over_budget": tokens > args.budget,
                }
            )
        missed = [n for n, ln in enumerate(lines, start=1) if ln.strip() and n not in covered]
        counts["uncovered lines"] += len(missed)

    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "chunks.jsonl").open("w", encoding="utf-8") as handle:
        for chunk in out:
            handle.write(json.dumps(chunk, ensure_ascii=False) + "\n")
    report = {
        "budget": args.budget,
        "symbol_header": args.symbol_header,
        "strict": args.strict,
        "chunks": len(out),
        "by_suffix": {
            s: {**c, "median_tokens": statistics.median(sizes[s]) if sizes[s] else None}
            for s, c in sorted(stats.items())
        },
    }
    (args.out / "stats.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    if any(c["uncovered lines"] for c in stats.values()):
        sys.exit("some non-blank lines are in no chunk")


if __name__ == "__main__":
    main()
