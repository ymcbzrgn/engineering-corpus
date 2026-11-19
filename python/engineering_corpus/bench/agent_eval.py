"""Agent-level numbers: scoring what an agent's reply cites and what reached the main conversation.

Three readings, all offline, none of them runs an agent:

- `citations`: the `owner/repo@sha path:line` citations of a reply (with or without `github.com/`), each counted once.
  A cited finding is one distinct citation.
- `map_from_reply` and `score_reply`: the design-explorer's report is "a table with one row per approach" with its repos
  cited as `owner/repo@sha path:line`. The table with the most cited repos is read as a map: a row backed by two or more
  distinct owners (a backer is an owner, as the server counts independence when it knows no better) is an option, a row
  with one owner is a lead, and a repo already in an option is not also a lead. That map is scored with
  `explore_eval.score_problem` against the problem's mechanism labels, so the agent's table and the served
  `corpus_explore` are measured by one rule (coverage, purity, split options, leads missed, unlabelled repos).
- `tokens_per_finding`: for a transcript of the main conversation (messages with a role and content; tool results are
  blocks of type `tool_result`), the o200k_base tokens of every tool result the main conversation received, over the
  distinct findings cited in its final assistant message. In a subagent arm the main conversation receives the
  subagent's report as one result, not the subagent's own tool calls; that is the number the agent-level eval reports.

    python -m engineering_corpus.bench.agent_eval --labels data/compare-judge/mechanism-labels.json \
        --replies DIR --out FILE
    DIR holds one reply per problem as `<problem id>.md`.

The run's own record is the session file `claude plugin eval --keep-temp` leaves in its temp folder
(`<temp>/config/projects/<cwd>/<session>.jsonl`, the subagents' conversations in `<session>/subagents/agent-*.jsonl`):
`messages_from_session` turns the main conversation into the messages `tokens_per_finding` reads, and `session_stats`
counts a conversation's model calls, tool calls and tokens (the agent's efficiency, next to its quality). The harness's
turns, cost and seconds per run are in the run's `aggregate-result.json`.
"""

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from engineering_corpus.bench.explore_eval import (
    Labels,
    MapView,
    OptionView,
    load_labels,
    score_problem,
    summary,
)
from engineering_corpus.server import EXPLORE_MIN_OPTIONS

_CITATION = re.compile(
    r"(?:github\.com/)?(?P<repo>[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+?)@(?P<sha>[0-9a-f]{7,40})"
    r"\s+`?(?P<path>[^\s:`|,;()]+):(?P<line>\d+)"
)
ENCODING = "o200k_base"


class TraceError(ValueError):
    """A transcript that does not have the shape this reads; the message names where."""


@dataclass(frozen=True, slots=True)
class Citation:
    repo: str
    sha: str
    path: str
    line: int


def citations(text: str) -> list[Citation]:
    """Every distinct `owner/repo@sha path:line` in the text, in the order first cited (a range counts by its start)."""
    found: dict[Citation, None] = {}
    for match in _CITATION.finditer(text):
        found[Citation(match["repo"], match["sha"], match["path"], int(match["line"]))] = None
    return list(found)


def _canonical(repo: str) -> str:
    return f"github.com/{repo}".lower()


def _owner(repo: str) -> str:
    return repo.split("/")[1]


def _tables(text: str) -> list[list[str]]:
    """Each contiguous block of lines that start with a pipe."""
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith("|"):
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _rows(block: Sequence[str]) -> list[str]:
    """The data rows of a table block: its header row and its separator row are left out."""
    return [line for line in block[2:] if not re.fullmatch(r"[\s|:-]+", line)]


def map_from_reply(reply: str) -> MapView:
    """The reply's best table as a map: options (two or more owners), leads (one owner, not already in an option)."""
    blocks = [block for block in _tables(reply) if citations("\n".join(block))]
    if not blocks:
        return MapView(status="few_options", options=(), total_options=0, leads=(), total_leads=0)
    best = max(
        enumerate(blocks), key=lambda item: (len({c.repo.lower() for c in citations("\n".join(item[1]))}), item[0])
    )[1]
    options: list[OptionView] = []
    solo: list[str] = []
    for row in _rows(best):
        repos = list(dict.fromkeys(_canonical(c.repo) for c in citations(row)))
        owners = {_owner(repo) for repo in repos}
        if len(owners) >= 2:
            options.append(OptionView(tuple(repos), len(owners)))
        else:
            solo += repos
    in_options = {repo for option in options for repo in option.repos}
    leads = tuple(dict.fromkeys(repo for repo in solo if repo not in in_options))
    status = "ok" if len(options) >= EXPLORE_MIN_OPTIONS else "few_options"
    return MapView(status, tuple(options), len(options), leads, len(leads))


def score_reply(problem: str, reply: str, labels: Labels) -> Any:
    """The reply's table, scored against the problem's labels by the rule that scores a served explore map."""
    return score_problem(problem, map_from_reply(reply), labels)


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, Mapping):
                parts.append(_text_of(block.get("text", block.get("content", ""))))
        return "\n".join(parts)
    return ""


def tokens_per_finding(trace: Sequence[Mapping[str, Any]], *, encoding: Any = None) -> dict[str, Any]:
    """Tokens of every tool result the main conversation received, over the findings cited in its final answer."""
    if encoding is None:
        import tiktoken

        encoding = tiktoken.get_encoding(ENCODING)
    main_tokens = 0
    final = ""
    for index, message in enumerate(trace):
        role = message.get("role") if isinstance(message, Mapping) else None
        if role not in ("user", "assistant", "system"):
            raise TraceError(f"message {index} has no role of user, assistant or system")
        content = message.get("content")
        if role == "assistant":
            final = (
                _text_of([b for b in content if not (isinstance(b, Mapping) and b.get("type") == "tool_use")])
                if isinstance(content, list)
                else _text_of(content)
            )
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, Mapping) and block.get("type") == "tool_result":
                    main_tokens += len(encoding.encode(_text_of(block.get("content", "")), disallowed_special=()))
    findings = len(citations(final))
    return {
        "main_tokens": main_tokens,
        "findings": findings,
        "tokens_per_finding": main_tokens / findings if findings else None,
    }


def _session_rows(path: Path) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise TraceError(f"{path}:{number}: not JSON ({exc.msg})") from exc
        if not isinstance(row, dict):
            raise TraceError(f"{path}:{number}: not a JSON object")
        rows.append(row)
    return rows


def messages_from_session(path: Path, *, sidechain: bool = False) -> list[dict[str, Any]]:
    """The main conversation of a Claude Code session file as role and content messages (`sidechain=True` for a
    subagent's file, whose every record is marked as a sidechain). The file holds one record per content block, every
    block of a model message under the message's id; they are merged back into one message."""
    messages: list[dict[str, Any]] = []
    last_id: str | None = None
    for number, row in enumerate(_session_rows(path), start=1):
        if row.get("type") not in ("user", "assistant") or bool(row.get("isSidechain")) != sidechain:
            continue
        message = row.get("message")
        if not isinstance(message, Mapping):
            raise TraceError(f"{path}: record {number} has no message")
        content = message.get("content")
        blocks = list(content) if isinstance(content, list) else content
        if row["type"] == "assistant" and last_id is not None and message.get("id") == last_id:
            messages[-1]["content"] += blocks if isinstance(blocks, list) else []
            continue
        messages.append({"role": message.get("role", row["type"]), "content": blocks})
        last_id = message.get("id") if row["type"] == "assistant" else None
    return messages


# What the harness appends to the page an agent hands back: the agent's id and its usage.
_AGENT_FOOTER = re.compile(r"\n?agentId: \S+\n<usage>.*?</usage>\s*$", re.DOTALL)


def messages_from_trace(path: Path, *, subagent: bool) -> list[dict[str, Any]]:
    """One conversation of a harness `trace.jsonl` (`claude plugin eval` writes one per run) as role and content
    messages: the main conversation (`subagent=False`) or the spawned agent's (`subagent=True`, the events that
    carry the id of the Agent call). The blocks of a model message arrive as separate events under the message's id,
    with tool results between them, and are merged into the message's first event, so an assistant message keeps its
    `id` and the model turns can be counted."""
    messages: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for number, row in enumerate(_session_rows(path), start=1):
        if row.get("type") not in ("user", "assistant") or bool(row.get("parent_tool_use_id")) != subagent:
            continue
        message = row.get("message")
        if not isinstance(message, Mapping):
            raise TraceError(f"{path}: event {number} has no message")
        content = message.get("content")
        identifier = str(message.get("id")) if row["type"] == "assistant" else None
        if identifier is not None and identifier in by_id:
            by_id[identifier]["content"] += list(content) if isinstance(content, list) else []
            continue
        entry: dict[str, Any] = {"role": message.get("role", row["type"]), "content": content}
        if identifier is not None:
            entry["id"] = identifier
            entry["content"] = list(content) if isinstance(content, list) else content
            by_id[identifier] = entry
        messages.append(entry)
    return messages


def agent_page(path: Path) -> str:
    """What the spawned agent returned: the text of the result of the Agent call in the main conversation of a trace
    (the agent's own last message is not in its events). Empty when the run made no Agent call."""
    main = messages_from_trace(path, subagent=False)
    agent_calls = {
        str(block.get("id"))
        for message in main
        if message["role"] == "assistant" and isinstance(message["content"], list)
        for block in message["content"]
        if isinstance(block, Mapping) and block.get("type") == "tool_use" and block.get("name") == "Agent"
    }
    for message in main:
        if message["role"] != "user" or not isinstance(message["content"], list):
            continue
        for block in message["content"]:
            if (
                isinstance(block, Mapping)
                and block.get("type") == "tool_result"
                and str(block.get("tool_use_id")) in agent_calls
            ):
                return _AGENT_FOOTER.sub("", _text_of(block.get("content", "")))
    return ""


def session_stats(path: Path, *, sidechain: bool = False) -> dict[str, Any]:
    """Model calls, tool calls and tokens of one conversation in a session file (`sidechain=True` for a subagent's
    file). A model message is one call however many records it spans; its usage is read once."""
    usage: dict[str, Mapping[str, Any]] = {}
    tools: dict[str, str] = {}
    stamps: list[datetime] = []
    for row in _session_rows(path):
        if bool(row.get("isSidechain")) != sidechain:
            continue
        if isinstance(row.get("timestamp"), str):
            stamps.append(datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")))
        message = row.get("message")
        if row.get("type") != "assistant" or not isinstance(message, Mapping):
            continue
        usage[str(message.get("id"))] = message.get("usage") or {}
        for block in message.get("content") if isinstance(message.get("content"), list) else []:
            if isinstance(block, Mapping) and block.get("type") == "tool_use":
                tools[str(block.get("id"))] = str(block.get("name"))

    def total(key: str) -> int:
        return sum(int(u.get(key) or 0) for u in usage.values())

    return {
        "model_calls": len(usage),
        "tool_calls": dict(Counter(tools.values())),
        "output_tokens": total("output_tokens"),
        "thinking_tokens": sum(
            int((u.get("output_tokens_details") or {}).get("thinking_tokens") or 0) for u in usage.values()
        ),
        "input_tokens": total("input_tokens"),
        "cache_read_tokens": total("cache_read_input_tokens"),
        "cache_write_tokens": total("cache_creation_input_tokens"),
        "seconds": (max(stamps) - min(stamps)).total_seconds() if stamps else 0.0,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.agent_eval",
        description="score design-explorer replies against the mechanism labels and count their cited findings",
    )
    parser.add_argument("--labels", type=Path, required=True, help="the merged mechanism labels")
    parser.add_argument("--replies", type=Path, required=True, help="a folder of <problem id>.md replies")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    replies = {path.stem: path.read_text(encoding="utf-8") for path in sorted(args.replies.glob("*.md"))}
    labels = load_labels(args.labels, set(replies) | _label_ids(args.labels))
    missing = sorted(set(replies) - set(labels))
    if missing:
        print(f"corpus: no labels for {', '.join(missing)}", file=sys.stderr)
        return 1
    rows = {problem: score_reply(problem, reply, labels[problem]) for problem, reply in replies.items()}
    report = {
        "explore": summary(list(rows.values())),
        "problems": {
            problem: {**asdict(row), "findings": len(citations(replies[problem]))} for problem, row in rows.items()
        },
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report["explore"]))
    return 0


def _label_ids(path: Path) -> set[str]:
    return set(json.loads(path.read_text(encoding="utf-8")))


if __name__ == "__main__":
    raise SystemExit(main())
