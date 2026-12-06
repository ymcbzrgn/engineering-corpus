"""The `corpus` command: index, search, export bake-off chunks, evaluate, and serve over MCP."""

import argparse
import difflib
import hashlib
import ipaddress
import json
import math
import os
import re
import shlex
import shutil
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from importlib import metadata, resources
from pathlib import Path

from engineering_corpus._core import Engine, version
from engineering_corpus.evaluate import EvalError, evaluate_queries, load_queries
from engineering_corpus.github import RATE_LIMITED, fetch_repo_labels, fetch_stars, verify_hosted_slice
from engineering_corpus.intake import (
    IntakeError,
    canonical_guess,
    filter_repos,
    load_slice_config,
    owner_prefixes,
    register_slice,
    validate_allowed_host,
)
from engineering_corpus.invisible import show_invisible
from engineering_corpus.licence import LicenceClass, classify_spdx
from engineering_corpus.registry import (
    Repo,
    SecretScan,
    clear_indexed,
    list_repos,
    open_registry,
    remove_repo,
    set_head_commit,
    set_labels,
    set_upstream,
    upsert_repo,
)
from engineering_corpus.stars import slice_from_stars

UNSCANNED_HELP = "skip the Betterleaks secret scan; only for private experiments, never for an index you share or serve"
DEMO_DATA = Path.home() / ".cache" / "engineering-corpus" / "demo"
DEMO_QUERIES = ("verify an HMAC signature", "walk a directory tree up to a maximum depth")
# The plugin commands for Claude Code and Codex, as the README gives them; a test keeps them equal to what the repo
# ships.
PLUGIN_COMMANDS = (
    "claude plugin marketplace add ymcbzrgn/engineering-corpus",
    "claude plugin install engineering-corpus@engineering-corpus",
    "codex plugin marketplace add ymcbzrgn/engineering-corpus",
    "codex plugin add engineering-corpus@engineering-corpus",
)
# What every refusal of an index this engine cannot read starts with (`format.rs` in the core).
INDEX_FORMAT_REFUSAL = "index format: "
# Indexing a repo again leaves the rows it replaced in an old version of the table. A run gives back the space of the
# versions older than this; a week stays, so a server that is reading one is not cut off.
OLD_VERSIONS_KEPT_SECONDS = 7 * 24 * 3600
# The names `SkipReason::as_str` gives the files the walk leaves out (`walk.rs` in the core); a test keeps the two
# lists equal.
SKIP_REASONS = (
    "excluded_dir",
    "lockfile",
    "excluded_suffix",
    "too_large",
    "lfs_pointer",
    "binary",
    "non_utf8_content",
    "minified",
    "licence_text",
    "translation",
    "translated_doc",
    "generated",
    "symlink",
    "submodule",
    "non_utf8_path",
    "unsafe_path",
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# A token is printable ASCII with no spaces; anything else would break the header or leak into an error message.
_TOKEN = re.compile(r"[\x21-\x7e]{1,1000}")


def default_data_dir() -> Path:
    """The data folder when `--data-dir` is not given: ENGINEERING_CORPUS_DATA, else one folder per user.

    Not ./data: `corpus index` run anywhere must fill the index that the plugin's `corpus serve`, started in the user's
    project, reads. The XDG base directory spec places it, on every platform, so one path documents it everywhere.
    """
    if folder := os.environ.get("ENGINEERING_CORPUS_DATA"):
        return Path(folder).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME", "")
    # The spec ignores a relative path.
    base = Path(xdg) if os.path.isabs(xdg) else Path.home() / ".local" / "share"
    return base / "engineering-corpus"


def _github_token() -> str | None:
    """GH_TOKEN, else GITHUB_TOKEN, as `gh` reads them; never printed. A malformed one is refused, not sent."""
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        if token := os.environ.get(name):
            if not _TOKEN.fullmatch(token):
                raise IntakeError(
                    f"{name} holds characters a token cannot have; fix it, or run `unset {name}` to ask GitHub "
                    "without a token (it allows fewer requests an hour)"
                )
            return token
    return None


def _hit_count(value: str) -> int:
    """`-k`: a whole number from 1 to 100, the engine's limit. Checked here so a bad value is a usage error."""
    try:
        k = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {value!r}") from None
    if not 1 <= k <= 100:
        raise argparse.ArgumentTypeError(f"must be between 1 and 100, got {k}")
    return k


def _tolerance(value: str) -> float:
    """`--tolerance`: a non-negative number, checked here so a bad value is a usage error."""
    try:
        tolerance = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not tolerance >= 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {value}")
    return tolerance


def _offline_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--offline", action="store_true", help="use locally installed models and skip remote lookups")
    parser.add_argument("--model-dir", type=Path, help="local Granite model directory (default: DATA_DIR/models)")


def _local_models(args: argparse.Namespace) -> Path | None:
    if args.offline:
        return (args.model_dir or args.data_dir / "models").expanduser()
    if args.model_dir is not None:
        raise IntakeError("--model-dir requires --offline")
    return None


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--data-dir",
        # An MCP client's config starts the server with no shell, so a "~" in it arrives as it is.
        type=lambda value: Path(value).expanduser(),
        default=default_data_dir(),
        help="clones, index, registry and embedding model (default: %(default)s; ENGINEERING_CORPUS_DATA moves it)",
    )
    parser = argparse.ArgumentParser(
        prog="corpus", description="Index Git repositories and serve them to coding agents that cite their sources."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version()}")
    commands = parser.add_subparsers(dest="command", required=True)
    index = commands.add_parser("index", parents=[common], help="index a local Git folder or repos from a slice config")
    index.add_argument(
        "config",
        type=Path,
        nargs="?",
        default=Path("slice.toml"),
        metavar="SOURCE",
        help="Git folder or slice TOML file (default: ./slice.toml)",
    )
    _offline_options(index)
    index.add_argument("--hosted", action="store_true", help="require verified public personal GitHub repos")
    index.add_argument("--allow-unscanned", action="store_true", help=UNSCANNED_HELP)
    index.add_argument(
        "--prune",
        action="store_true",
        help="first remove every registered repo this run does not accept: one the file no longer lists, or lists "
        "but intake rejects (an excluded owner); refused when the file accepts none",
    )
    index.add_argument(
        "--list-skipped",
        type=_skip_reasons,
        metavar="REASONS",
        default=frozenset(),
        help="after each repo's line, list the files left out for these reasons, one per line with its reason: `all`, "
        "or some of " + ", ".join(SKIP_REASONS) + " separated by commas",
    )
    index.add_argument(
        "--rebuild",
        action="store_true",
        help="drop the whole index and embed again, only the repos this file accepts (other registered repos stay "
        "registered, unindexed); what a new engine version asks for when it cannot read the index",
    )
    remove = commands.add_parser(
        "remove", parents=[common], help="take repos out of the index and the registry, and delete their clones"
    )
    remove.add_argument(
        "repos", nargs="+", metavar="CANONICAL_ID", help="registered repos, as `corpus search --repo` names them"
    )
    search = commands.add_parser("search", parents=[common], help="search the index")
    _offline_options(search)
    search.add_argument("query")
    search.add_argument("-k", type=_hit_count, default=8, help="number of hits (1-100, default 8)")
    search.add_argument(
        "--repo", action="append", dest="repos", metavar="CANONICAL_ID", help="only this repo; repeatable"
    )
    evaluation = commands.add_parser("eval", parents=[common], help="run the seed queries and score the ranking")
    evaluation.add_argument("--queries", type=Path, default=Path("eval/seed_queries.toml"))
    evaluation.add_argument("--out", type=Path, help="JSON report (default: <data-dir>/eval/latest.json)")
    evaluation.add_argument(
        "--baseline", type=Path, help="a previous report; exit 1 if Recall@20 or nDCG@10 falls below it"
    )
    evaluation.add_argument(
        "--tolerance", type=_tolerance, default=0.0, help="how far below the baseline still passes (default 0)"
    )
    evaluation.add_argument(
        "--deep", action="store_true", help="score deep search: the reranker adds seconds per query"
    )
    chunks = commands.add_parser(
        "chunks", parents=[common], help="write a config's files and chunks as JSONL, without embedding (bake-off)"
    )
    chunks.add_argument("config", type=Path, nargs="?", default=Path("slice.toml"), help="default: ./slice.toml")
    chunks.add_argument("--out", type=Path, required=True, help="directory for files.jsonl and chunks.jsonl")
    chunks.add_argument("--allow-unscanned", action="store_true", help=UNSCANNED_HELP)
    exp = commands.add_parser(
        "export-shards",
        parents=[common],
        help="export chunks not yet in the index into JSONL shards for remote GPU embedding",
    )
    exp.add_argument("config", type=Path, nargs="?", default=Path("slice.toml"), help="default: ./slice.toml")
    exp.add_argument("--out", type=Path, required=True, help="directory for shard-NNNN.jsonl and manifest.json")
    exp.add_argument("--shard-size", type=int, default=100_000, help="chunks per shard file (default: 100000)")
    exp.add_argument("--allow-unscanned", action="store_true", help=UNSCANNED_HELP)
    exp.add_argument("--hosted", action="store_true", help="require verified public personal GitHub repos")
    emb = commands.add_parser(
        "embed-shards",
        parents=[common],
        help="embed exported JSONL shards into ECVEC01 binary vector shards (GPU or CPU)",
    )
    emb.add_argument("shards_dir", type=Path, help="directory containing shard-NNNN.jsonl files")
    emb.add_argument("--out", type=Path, required=True, help="directory for shard-NNNN.ecvec files")
    emb.add_argument(
        "--smoke-chunks",
        type=int,
        default=None,
        help="measure throughput on the first N unique chunks before embedding all shards "
        "(default: 10000 with --max-hours)",
    )
    emb.add_argument(
        "--max-hours",
        type=float,
        default=None,
        help="abort with exit code 2 if the smoke speed gate projects more than this many hours",
    )
    emb.add_argument(
        "--total-chunks",
        type=int,
        default=None,
        help="override total chunk count used to project hours during the smoke speed gate",
    )
    mrg = commands.add_parser(
        "merge-shards",
        parents=[common],
        help="merge precomputed ECVEC01 vector shards into the index by embed_key with periodic version pruning",
    )
    mrg.add_argument("config", type=Path, nargs="?", default=Path("slice.toml"), help="default: ./slice.toml")
    mrg.add_argument("--vectors-dir", type=Path, required=True, help="directory containing shard-NNNN.ecvec files")
    mrg.add_argument("--prune", action="store_true", help="first remove registered repos not accepted by config")
    mrg.add_argument(
        "--prune-every",
        type=int,
        default=25,
        help="prune old LanceDB table versions after every N repos (default: 25; 0 disables mid-run pruning)",
    )
    mrg.add_argument(
        "--prune-age-seconds",
        type=int,
        default=0,
        help="age threshold for pruning old LanceDB versions during merge (default: 0 for offline merge)",
    )
    mrg.add_argument("--allow-unscanned", action="store_true", help=UNSCANNED_HELP)
    mrg.add_argument("--hosted", action="store_true", help="require verified public personal GitHub repos")
    mrg.add_argument(
        "--hosted-decisions", type=Path, help="with --hosted, verify a fresh decision file without API calls"
    )
    mrg.add_argument("--hosted-decisions-sha256", help="trusted expected SHA256 of the hosted decision file")
    mrg.add_argument("--hosted-slice-sha256", help="trusted expected SHA256 of the slice file")
    mrg.add_argument(
        "--allow-public-organizations",
        action="store_true",
        help="with --hosted-decisions, accept verified non-member organizations",
    )
    decisions = commands.add_parser("hosted-decisions", help="verify a hosted slice on GitHub and write its decisions")
    decisions.add_argument("config", type=Path, help="the exact slice to be merged")
    decisions.add_argument("--protected-owners-file", type=Path, required=True, help="file of excluded owner prefixes")
    decisions.add_argument("--out", type=Path, required=True, help="new file for the verified decisions")
    decisions.add_argument(
        "--allow-public-organizations",
        action="store_true",
        help="also verify public repositories from organizations the user has not joined",
    )
    decisions.add_argument(
        "--licence-admit",
        type=Path,
        help="reviewed (repo, pin) list; those pins may be accepted when GitHub names no licence for the pin but the "
        "licence file is the same blob GitHub names today (source github-current-same-blob)",
    )
    stars = commands.add_parser("stars", help="write a slice config from a GitHub user's public stars, for `index`")
    stars.add_argument("login", help="the GitHub user whose stars to list")
    stars.add_argument("--out", type=Path, default=Path("stars.toml"), help="default: ./stars.toml")
    stars.add_argument(
        "--exclude-owner",
        action="append",
        default=[],
        metavar="PREFIX",
        help="leave out owners whose name starts with this (case-insensitive); repeatable; name every organisation "
        "you work for, so none of their repos is ever indexed",
    )
    stars.add_argument("--force", action="store_true", help="write over an existing file, keeping its exclude_owners")
    bench = commands.add_parser(
        "bench",
        parents=[common],
        help="the head-to-head benchmark: score recorded answers; --record asks our server for missing ones",
    )
    bench.add_argument(
        "--queries",
        type=Path,
        action="append",
        help="query files, repeatable; a later file replaces queries by id "
        "(default: eval/bakeoff_gate.toml, then eval/bakeoff_turkish_en.toml)",
    )
    bench.add_argument(
        "--tool",
        choices=["engineering-corpus", "sourcegraph", "searchcode", "github"],
        default="engineering-corpus",
        help="our server (default) or a public code search tool; github needs GH_TOKEN",
    )
    bench.add_argument(
        "--form", choices=["query", "keywords"], default="query", help="the query as written (default) or keywords"
    )
    bench.add_argument(
        "--pins", type=Path, default=Path("bakeoff/corpus.toml"), help="pinned commits for Sourcegraph's repo filter"
    )
    bench.add_argument("--judged", type=Path, help="the judge's grades, {query id: {file: 0-3}} (files 2-3 count)")
    bench.add_argument("--store", type=Path, required=True, help="the recorded answers, one JSON file per request")
    bench.add_argument("--record", action="store_true", help="ask our server (over stdio) for answers the store lacks")
    bench.add_argument("--refresh", action="store_true", help="ask again for every answer")
    bench.add_argument("--out", type=Path, help="write the report as JSON")
    demo = commands.add_parser("demo", help="index two small pinned repos, run sample searches, show how to connect")
    demo.add_argument("--data-dir", type=Path, default=DEMO_DATA, help=f"default: {DEMO_DATA}")
    hook = commands.add_parser(
        "hook",
        parents=[common],
        help="the plugin's hooks: read a hook's JSON on stdin, print prior art or a provenance note",
    )
    hook.add_argument(
        "event",
        choices=["write", "prompt"],
        help="write: before a new code file; prompt: on a prompt with a block of code, fenced or not",
    )
    serve = commands.add_parser(
        "serve", parents=[common], help="serve the index to MCP clients over stdio, or Streamable HTTP with --http"
    )
    _offline_options(serve)
    serve.add_argument(
        "--http", action="store_true", help="serve Streamable HTTP at http://HOST:PORT/mcp instead of stdio"
    )
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP address (default 127.0.0.1; any other needs --token-file, or --allow-remote-bind and a proxy "
        "with auth in front)",
    )
    serve.add_argument(
        "--allow-remote-bind",
        action="store_true",
        help="listen on a non-loopback --host although the HTTP server has no authentication of its own (see "
        "--token-file): only behind a proxy that adds it, or in a container whose port is published on localhost only "
        "(-p 127.0.0.1:8765:8765)",
    )
    serve.add_argument("--port", type=_port, default=8765, help="HTTP port (default 8765)")
    serve.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        type=_allowed_host,
        metavar="NAME[:PORT]",
        help="a Host the HTTP server answers besides localhost, 127.0.0.1 and [::1]: the name a reverse proxy sends "
        "(repeatable; NAME alone allows any port; any other Host gets 421, any other Origin 403)",
    )
    serve.add_argument(
        "--tools",
        type=_tools,
        default=None,
        metavar="WHAT",
        help="the tools to serve: all (the default), core (corpus_search, corpus_read, corpus_grep, "
        "corpus_context), or a "
        "comma-separated list of core and tool names, such as core,corpus_compare. Every tool costs context in every "
        "conversation; a server that serves fewer offers no agent prompts",
    )
    serve.add_argument(
        "--token-file",
        type=Path,
        metavar="PATH",
        help="a file holding the bearer token every HTTP request except `GET /livez` must carry as "
        "`Authorization: Bearer <token>`: the current token on line 1 and, during a rotation, the previous one on "
        "line 2 (32 to 256 printable ASCII characters each; make one with `openssl rand -base64 32 > PATH`, then "
        "`chmod 600 PATH`). A file, not a value: a token on the command line shows in `ps`. The file is read again "
        "when it changes",
    )
    serve.add_argument(
        "--max-queued-seconds",
        type=_seconds,
        default=None,
        metavar="S",
        help="refuse a tool call at once (503, Retry-After: 1) when the calls in flight and its own weight would take "
        "more than S seconds of service time; a call that finds nothing else running always runs, and two searches "
        "always fit (default: no limit). Deep searches use the ordinary search weight, which undercounts their cost; "
        "use --no-deep with this cap",
    )
    serve.add_argument(
        "--no-deep",
        action="store_true",
        help="serve no deep search: `deep=true` is refused with a message, and the reranker (about 1.4 GB, about ten "
        "more seconds of every core for one search) is never loaded",
    )
    serve.add_argument(
        "--agent-files",
        choices=["include", "warn", "exclude"],
        default="warn",  # server.DEFAULT_AGENT_FILES: this module does not import the server until it serves
        help="files written to steer AI agents (AGENTS.md, CLAUDE.md, ...): warn serves them with a warning, include "
        "serves them as they are, exclude hides them (default warn)",
    )
    return parser


def _is_loopback(host: str) -> bool:
    """Whether `host` can only be reached from this machine: an IPv4 or IPv6 loopback address, or `localhost`."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# The tools `corpus serve` can serve; a test keeps these equal to the server's own lists (this module does not
# import the server until it serves).
TOOL_NAMES = (
    "corpus_search",
    "corpus_compare",
    "corpus_explore",
    "corpus_read",
    "corpus_grep",
    "corpus_symbols",
    "corpus_references",
    "corpus_context",
    "corpus_package",
    "corpus_usage",
    "corpus_repos",
    "corpus_status",
)
CORE_TOOLS = ("corpus_search", "corpus_read", "corpus_grep", "corpus_context")


def _tools(value: str) -> tuple[str, ...] | None:
    """`--tools`: `all`, or a comma-separated list of `core` and tool names, each once, in order; None is all."""
    if value == "all":
        return None
    chosen: list[str] = []
    for part in value.split(","):
        names = CORE_TOOLS if part == "core" else (part,) if part in TOOL_NAMES else None
        if names is None:
            raise argparse.ArgumentTypeError(
                f"{part!r} is not a tool or a profile: use all, or a list of core and these tools: "
                f"{', '.join(TOOL_NAMES)}"
            )
        chosen.extend(name for name in names if name not in chosen)
    return tuple(chosen)


def _seconds(value: str) -> float:
    """`--max-queued-seconds`: a positive, finite number of seconds."""
    try:
        seconds = float(value)
    except ValueError:
        seconds = math.nan
    if not (math.isfinite(seconds) and seconds > 0):
        raise argparse.ArgumentTypeError(f"{value!r} is not a positive number of seconds")
    return seconds


def _allowed_host(value: str) -> str:
    """`--allowed-host`: a Host header value, lower-cased; a bad one is a usage error."""
    try:
        return validate_allowed_host(value)
    except IntakeError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port number: {value!r}") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be between 1 and 65535, not {port}")
    return port


def _warn_if_unscanned(scan_secrets: bool, prescanned: bool = False) -> None:
    if prescanned:
        print(
            "corpus: the demo repos were scanned for secrets when they were pinned, so this run skips the scan",
            file=sys.stderr,
        )
    elif not scan_secrets:
        print(
            "corpus: warning: secret scanning is off (--allow-unscanned); do not share or serve this output",
            file=sys.stderr,
        )


def _forget(canonical_ids: Sequence[str], registry: Path, engine: Engine) -> int:
    """Remove each repo from the index and the clones, then from the registry; returns how many failed. The registry
    goes last, so a repo whose removal failed stays registered and can be removed again."""
    failed = 0
    for canonical_id in canonical_ids:
        try:
            engine.remove_repo(canonical_id)
        except (ValueError, RuntimeError) as exc:
            # One repo's failure must not stop the others.
            failed += 1
            print(f"failed {canonical_id}: {exc}", file=sys.stderr)
            continue
        with open_registry(registry) as conn:
            remove_repo(conn, canonical_id)
        print(f"removed {canonical_id}", flush=True)
    return failed


def _forget_index_state(registry: Path, accepted: set[str], pruned: bool) -> None:
    """The index was just dropped: the registry stops claiming it holds any commit. Only the repos the run accepts are
    embedded again, so it names the other registered ones, which --prune is about to remove."""
    with open_registry(registry) as conn:
        clear_indexed(conn)
        others = [repo.canonical_id for repo in list_repos(conn) if repo.canonical_id not in accepted]
    print("corpus: dropped the index; it is embedded again for the repos in this file only", file=sys.stderr)
    if not pruned:
        for canonical_id in others:
            print(f"corpus: not in this config, so unindexed: {canonical_id}", file=sys.stderr)


# `corpus remove` lists the registered ids in full up to this many; beyond it, it says where to find them.
REGISTERED_SHOWN = 8


def _not_registered(unknown: Sequence[str], registered: set[str]) -> IntakeError:
    """`corpus remove` named repos the registry does not hold: the registered id each was probably meant to be, and for
    the rest what is registered."""
    by_name = {canonical_id.removeprefix("github.com/"): canonical_id for canonical_id in registered}
    hints, unexplained = [], False
    for value in unknown:
        meant = canonical_guess(value)
        if meant not in registered:
            close = difflib.get_close_matches(value.lower().removeprefix("github.com/"), list(by_name), 1, 0.8)
            meant = by_name[close[0]] if close else None
        if meant is None:
            unexplained = True
        else:
            hints.append(f"did you mean {meant} for {value}?")
    text = f"not registered: {', '.join(unknown)}"
    if hints:
        text += f" ({' '.join(hints)})"
    if not unexplained:
        return IntakeError(text)
    if not registered:
        return IntakeError(f"{text}; nothing is registered yet: run `corpus index <slice config>`")
    if len(registered) <= REGISTERED_SHOWN:
        return IntakeError(f"{text}; registered: {', '.join(sorted(registered))}")
    return IntakeError(f"{text}; {len(registered)} repos are registered, and the corpus_repos tool lists them")


def _remove(canonical_ids: Sequence[str], data_dir: Path, engine: Engine | None = None) -> int:
    """`corpus remove`: every repo must be registered, and none is removed otherwise."""
    registry = data_dir / "registry.sqlite"
    with open_registry(registry) as conn:
        registered = {repo.canonical_id for repo in list_repos(conn)}
    unknown = [canonical_id for canonical_id in canonical_ids if canonical_id not in registered]
    if unknown:
        raise _not_registered(unknown, registered)
    return 1 if _forget(list(dict.fromkeys(canonical_ids)), registry, engine or Engine(data_dir)) else 0


def _skip_reasons(text: str) -> frozenset[str]:
    """The value of `--list-skipped`: `all`, or reasons separated by commas."""
    names = text.split(",")
    unknown = [name for name in names if name != "all" and name not in SKIP_REASONS]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unknown skip reason {unknown[0]!r}; use all, or some of {', '.join(SKIP_REASONS)} separated by commas"
        )
    return frozenset(SKIP_REASONS) if "all" in names else frozenset(names)


def _skip_breakdown(skipped: Sequence[tuple[str, str]]) -> str:
    """` (3 too_large, 1 minified)`: how many files each reason left out, most first, ties by name."""
    counts = Counter(reason for _path, reason in skipped)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return f" ({', '.join(f'{count} {reason}' for reason, count in ranked)})" if ranked else ""


def _print_skipped(skipped: Sequence[tuple[str, str]], reasons: frozenset[str]) -> None:
    """One line per skipped file of the chosen reasons. A path comes from the repo's author: hidden format characters
    and terminal controls in it are shown as markers, so it cannot move the cursor or reorder the line."""
    for path, reason in skipped:
        if reason in reasons:
            shown = _CONTROL.sub(lambda m: f"<U+{ord(m.group()):04X}>", show_invisible(path))
            print(f"  {reason}: {shown}")


def _index(
    config_path: Path,
    data_dir: Path,
    scan_secrets: bool = True,
    prescanned: bool = False,
    engine: Engine | None = None,
    prune: bool = False,
    rebuild: bool = False,
    list_skipped: frozenset[str] = frozenset(),
    local_models: Path | None = None,
    hosted: bool = False,
) -> int:
    source = config_path.expanduser()
    local = source.resolve() if source.is_dir() else None
    if local_models is not None and local is None:
        raise IntakeError("--offline requires a local Git folder")
    if hosted and local is not None:
        raise IntakeError("--hosted requires a GitHub slice config")
    if local is not None and prune:
        raise IntakeError("--prune requires a slice config")
    registry = data_dir / "registry.sqlite"
    token = _github_token() if local is None else None
    verified_labels = {}
    ineligible = {}
    unverified = {}
    if local is None:
        config = load_slice_config(config_path)
        if hosted:
            config, verified_labels, ineligible, unverified = verify_hosted_slice(
                config, token, resolve=fetch_repo_labels
            )
            for canonical_id, reason in {**ineligible, **unverified}.items():
                print(f"skipped {canonical_id}: {reason}", file=sys.stderr)
            if (prune or rebuild) and (unverified or not verified_labels):
                # Apply confirmed revocations even when the bulk operation cannot proceed.
                if ineligible:
                    _forget(list(ineligible), registry, engine or Engine(data_dir))
                if unverified:
                    raise IntakeError("--prune and --rebuild require conclusive verification of every hosted candidate")
        with open_registry(registry) as conn:
            report = register_slice(conn, config)
            repos, rejections = report.accepted, report.rejected
            accepted = {repo.canonical_id for repo in repos}
            handled = accepted | ineligible.keys()
            stale = (
                [repo.canonical_id for repo in list_repos(conn) if repo.canonical_id not in handled] if prune else []
            )
        pins = {spec.canonical_id: spec.commit for spec in config.repos}
        overrides = {spec.canonical_id: list(spec.licence_overrides) for spec in config.repos}
    else:
        name = re.sub(r"[^a-z0-9._-]", "-", local.name.lower())[:64].strip(".-") or "repo"
        digest = hashlib.sha256(os.fsencode(local)).hexdigest()[:32]
        canonical_id = f"local/git/{name}-{digest}"
        repos = [Repo(canonical_id, local.as_uri(), "git", "HEAD", None, LicenceClass.U, "unknown")]
        accepted = {canonical_id}
        rejections, stale, pins, overrides = [], [], {}, {}
    if prune and not accepted:
        raise IntakeError(
            f"--prune would remove every registered repo, since {config_path} accepts none; "
            "name the repos to remove with `corpus remove`"
        )
    if rebuild and not accepted:
        raise IntakeError(
            f"--rebuild would drop the index and embed nothing, since {config_path} accepts none; "
            "fix the file, or delete the data folder to start over"
        )
    # First, so a folder this engine cannot read is refused before any other output.
    if local_models is not None:
        engine = Engine(data_dir, rebuild=rebuild, models_dir=local_models, offline=True)
        if rebuild:
            _forget_index_state(registry, accepted, prune)
    elif rebuild:
        # Before anything is pruned or embedded, and before the registry forgets the index it described.
        engine = Engine(data_dir, rebuild=True)
        _forget_index_state(registry, accepted, prune)
    engine = engine or Engine(data_dir)
    for rejection in rejections:
        print(f"skipped {rejection.spec.canonical_id}: {rejection.reason}", file=sys.stderr)
    _warn_if_unscanned(scan_secrets, prescanned)
    if scan_secrets:
        secret_scan = SecretScan.BETTERLEAKS
    else:
        secret_scan = SecretScan.PRESCANNED if prescanned else SecretScan.UNSCANNED
    # Pruning first frees the disk and the index before the long embedding run starts.
    failed = len(ineligible) + len(unverified) + _forget([*ineligible, *stale], registry, engine)
    # Trust labels: one GitHub request per repo, with the user's token when there is one. Once GitHub says the
    # hourly budget is spent, the rest of the run would only collect the same refusal.
    labels_blocked = local is not None or hosted
    for number, repo in enumerate(repos, start=1):
        # Before the clone: a repo GitHub says is private never reaches the disk. Without a token GitHub answers 404
        # for a private repo, and the clone, which runs with no credentials, fails the same way.
        labels, why = verified_labels.get(repo.canonical_id), None
        if not labels_blocked:
            _host, owner, name = repo.canonical_id.split("/")
            labels, why = fetch_repo_labels(owner, name, token)
        if labels is not None and labels.private:
            print(
                f"skipped {repo.canonical_id}: GitHub reports it as private; the engine indexes public repos only",
                file=sys.stderr,
            )
            failed += _forget([repo.canonical_id], registry, engine)
            continue
        # Embedding a large repo takes minutes on the CPU, so say which one is running.
        print(f"indexing {repo.canonical_id} ({number}/{len(repos)})...", file=sys.stderr, flush=True)
        try:
            result = engine.index_repo(
                repo.canonical_id,
                str(local) if local is not None else repo.url,
                repo.default_branch,
                repo.licence_class.value,
                repo.licence_spdx,
                repo.licence_source,
                pins.get(repo.canonical_id),
                scan_secrets=scan_secrets,
                licence_overrides=overrides.get(repo.canonical_id, []),
            )
        except (ValueError, RuntimeError) as exc:
            # One repo's failure (a dropped connection, say) must not stop the others.
            failed += 1
            print(f"failed {repo.canonical_id}: {exc}", file=sys.stderr)
            continue
        now = datetime.now(UTC).isoformat(timespec="seconds")
        # A short transaction per repo, so the registry is never locked during a long embedding run.
        with open_registry(registry) as conn:
            if local is not None:
                upsert_repo(conn, repo)
            set_head_commit(
                conn, repo.canonical_id, result.head_commit, secret_scan, commit_date=result.head_commit_date
            )
            # A failed tag listing or label lookup keeps the last known values and the time they were found.
            if local is None and result.upstream_error is None:
                set_upstream(conn, repo.canonical_id, result.newest_tag, checked_at=now)
            if labels is not None:
                set_labels(
                    conn,
                    repo.canonical_id,
                    archived=labels.archived,
                    pushed_at=labels.pushed_at,
                    checked_at=now,
                    fork=labels.fork,
                    fork_source=labels.fork_source,
                )
        if result.upstream_error is not None:
            print(f"upstream tags not checked for {repo.canonical_id}: {result.upstream_error}", file=sys.stderr)
        if why is not None:
            print(f"trust labels not read for {repo.canonical_id}: {why}", file=sys.stderr)
            if why == RATE_LIMITED:
                labels_blocked = True
                print("trust labels skipped for the remaining repos of this run", file=sys.stderr)
        for place in result.unmatched_overrides:
            print(f"warning: {repo.canonical_id}: licence override {place!r} matches no file", file=sys.stderr)
        line = f"{repo.canonical_id} @ {result.head_commit[:7]}: {result.files} files, {result.chunks} chunks"
        line += f", {len(result.skipped)} skipped{_skip_breakdown(result.skipped)}"
        if result.over_budget:
            line += f", {result.over_budget} over the token budget"
        if result.secrets_masked:
            line += f", {result.secrets_masked} secrets masked"
        if result.reused:
            line += f", {result.reused} unchanged (vectors reused)"
        if result.dependencies:
            line += f", {result.dependencies} dependency fact{'' if result.dependencies == 1 else 's'}"
        if result.not_parsed:
            count = len(result.not_parsed)
            line += f", {count} dependency file{'' if count == 1 else 's'} not parsed"
        if result.newest_tag:
            line += f", newest tag {result.newest_tag[0]}"
        if labels is not None and labels.archived:
            line += ", archived upstream"
        print(line, flush=True)
        _print_skipped(result.skipped, list_skipped)
    _free_old_versions(engine)
    return 1 if failed else 0


def _free_old_versions(engine: Engine) -> None:
    """Removes the old table versions the run left, and says how much that freed. The index is already written, so a
    failure here is a warning."""
    try:
        versions, freed = engine.prune_old_versions(OLD_VERSIONS_KEPT_SECONDS)
    except (ValueError, RuntimeError) as exc:
        print(f"warning: could not remove old index versions: {exc}", file=sys.stderr)
        return
    if versions:
        print(
            f"removed {versions} old index version{'' if versions == 1 else 's'}, freed {freed / 1e6:.0f} MB",
            file=sys.stderr,
        )


def _stars(login: str, out: Path, exclude_owners: Sequence[str], force: bool) -> int:
    """`corpus stars`: the login's public stars as a slice config at `out`, written only from a complete list."""
    token = _github_token()
    # Every check before the first request: without a token, a long list spends most of the hourly budget.
    if not out.parent.is_dir():
        raise IntakeError(
            f"{out.parent} does not exist; make it with `mkdir -p {shlex.quote(str(out.parent))}`, "
            "or give --out a folder that exists"
        )
    owner_prefixes(exclude_owners)
    if out.exists():
        if not force:
            raise IntakeError(
                f"{out} exists, and may hold your edits; pass --force to write it again (its exclude_owners stay)"
            )
        exclude_owners = [*load_slice_config(out).exclude_owners, *exclude_owners]
    repos, why = fetch_stars(login, token)
    if repos is None:
        print(f"corpus: could not read {login}'s stars: {why}; nothing written", file=sys.stderr)
        return 1
    report = slice_from_stars(login, repos, exclude_owners, now=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    partial = out.with_name(f".{out.name}.partial")
    partial.write_text(report.text, encoding="utf-8")
    os.replace(partial, out)
    reasons = Counter(reason for _, reason in report.skipped)
    skipped = (
        "; skipped: " + ", ".join(f"{reason} {count}" for reason, count in reasons.most_common()) if reasons else ""
    )
    noun = "repo" if report.written == 1 else "repos"
    print(f"wrote {out}: {report.written} {noun} from {login}'s {len(repos)} stars{skipped}")
    if not repos:
        print("no public stars: a private profile shows its stars only to a token of that account (GH_TOKEN)")
    if report.organisations:
        named = ", ".join(f"{owner} ({count})" for owner, count in report.organisations)
        print(f"organisations: {named}. Add any you work for with --exclude-owner and write the file again (--force).")
    print(f"next: corpus index {out}")
    return 0


def _bench(
    tool: str,
    form: str,
    pins: Path,
    queries: Sequence[Path],
    judged: Path | None,
    store: Path,
    data_dir: Path,
    record: bool,
    refresh: bool,
    out: Path | None,
) -> int:
    """`corpus bench`: one tool on track A, scored only from recorded answers."""
    from engineering_corpus.bench.public import run_public
    from engineering_corpus.bench.run import describe, run_ours
    from engineering_corpus.bench.store import ReplayError
    from engineering_corpus.bench.tools import OURS

    try:
        if tool == OURS:
            result = run_ours(queries, judged, store, data_dir, record_missing=record, refresh=refresh)
        else:
            token = _github_token() if tool == "github" else None
            result = run_public(
                tool,
                queries,
                judged,
                store,
                form=form,
                pins_path=pins,
                record_missing=record,
                refresh=refresh,
                token=token,
            )
    except ReplayError as exc:
        way_out = (
            "record it with --record"
            if exc.kind == "missing"
            else "delete that entry from the store, or ask everything again with --refresh"
        )
        print(f"corpus: {exc}; {way_out}", file=sys.stderr)
        return 1
    print(describe(result))
    if out is not None:
        out.write_text(json.dumps({"tools": [asdict(result)]}, indent=2) + "\n", encoding="utf-8")
    return 0


def _demo_engine(data_dir: Path) -> Engine:
    """The demo's data folder is disposable, so an index another version made is built again instead of refused.

    Its index is its own, but the model (about 600 MB) is the one `corpus index` uses, so the demo and the user's own
    data folder download it once between them.
    """
    models = default_data_dir() / "models"
    try:
        return Engine(data_dir, models_dir=models)
    except RuntimeError as exc:
        if not str(exc).startswith(INDEX_FORMAT_REFUSAL):
            raise
    print("corpus: the demo index was made by another version and is built again", file=sys.stderr)
    engine = Engine(data_dir, rebuild=True, models_dir=models)
    with open_registry(data_dir / "registry.sqlite") as conn:
        clear_indexed(conn)
    return engine


def _demo(data_dir: Path) -> int:
    """Index the bundled demo repos once, show a few searches, and print how to connect an agent."""
    if shutil.which("git") is None:
        print(
            "Git is required to run the demo. Install it from https://git-scm.com/downloads, "
            "then run the command again.",
            file=sys.stderr,
        )
        return 1
    data_dir.mkdir(parents=True, exist_ok=True)
    config_path = data_dir / "demo.toml"
    demo = resources.files("engineering_corpus").joinpath("demo.toml").read_text(encoding="utf-8")
    config_path.write_text(demo, encoding="utf-8")
    config = load_slice_config(config_path)
    # One engine, so the model loads once for indexing and searching.
    engine = _demo_engine(data_dir)
    with open_registry(data_dir / "registry.sqlite") as conn:
        heads = {repo.canonical_id: repo.head_commit for repo in list_repos(conn)}
    # An index from before full-text search is rebuilt, though its commits match.
    if engine.full_text_ready() and all(heads.get(spec.canonical_id) == spec.commit for spec in config.repos):
        print("corpus: the demo repos are already indexed", file=sys.stderr)
    else:
        print(
            "corpus: indexing the demo repos; the first run downloads the embedding model (about 600 MB)",
            file=sys.stderr,
        )
        status = _index(config_path, data_dir, scan_secrets=False, prescanned=True, engine=engine)
        if status:
            return status
    for query in DEMO_QUERIES:
        print(f"\n$ corpus search {query!r}")
        _search(query, 3, None, data_dir, engine)
    print(_connect_text(_serve_command(data_dir)))
    return 0


def _connect_text(serve: str) -> str:
    """How to connect an agent once the demo has run. The plugins come first: they bring the seven research agents, and
    `claude mcp add` only the tools. Inside the Docker image only the image line is offered, since a plugin starts
    `uvx engineering-corpus` on the host, and a host that needs the image may have no wheel for it."""
    add = f"claude mcp add engineering-corpus -- {serve}"
    if os.environ.get("ENGINEERING_CORPUS_IMAGE"):
        return f"\nUse it from Claude Code:\n  {add}"
    plugins = PLUGIN_COMMANDS
    return (
        "\nConnect your agent. The plugin brings the seven research agents and the tools. They read the index you "
        "build with `corpus index`, not this demo's.\n"
        f"  {plugins[0]}\n  {plugins[1]}\n"
        "In Codex:\n"
        f"  {plugins[2]}\n  {plugins[3]}\n"
        "To search this demo's index from Claude Code with the tools alone, and no agents:\n"
        f"  {add}"
    )


def _serve_command(data_dir: Path) -> str:
    """The command that serves `data_dir` with this install: uvx for a package from an index, else this interpreter.

    PEP 610: only an install from a direct URL (a checkout, an editable install) has direct_url.json. Suggesting uvx
    there would fetch whatever package holds the name on PyPI instead.
    """
    serve = ["serve", "--data-dir", str(data_dir)]
    # In the Docker image the interpreter and the data exist only inside the container (README, "In Docker").
    image = os.environ.get("ENGINEERING_CORPUS_IMAGE")
    if image:
        return shlex.join(["docker", "run", "-i", "--rm", "-v", "corpus:/data", image, *serve])
    if metadata.distribution("engineering-corpus").read_text("direct_url.json") is None:
        return shlex.join(["uvx", "engineering-corpus", *serve])
    return shlex.join([sys.executable, "-m", "engineering_corpus.cli", *serve])


def _chunks(config_path: Path, out: Path, data_dir: Path, scan_secrets: bool = True) -> int:
    """Clone, pin, walk and chunk every accepted repo, and write the files and chunks the bake-off arms share."""
    config = load_slice_config(config_path)
    accepted, rejected = filter_repos(config.repos, config.exclude_owners)
    for rejection in rejected:
        print(f"skipped {rejection.spec.canonical_id}: {rejection.reason}", file=sys.stderr)
    out.mkdir(parents=True, exist_ok=True)
    _warn_if_unscanned(scan_secrets)
    engine = Engine(data_dir)
    failed = 0
    with (
        (out / "files.jsonl").open("w", encoding="utf-8") as files_out,
        (out / "chunks.jsonl").open("w", encoding="utf-8") as chunks_out,
    ):
        for number, spec in enumerate(accepted, start=1):
            print(f"chunking {spec.canonical_id} ({number}/{len(accepted)})...", file=sys.stderr, flush=True)
            try:
                export = engine.chunk_repo(
                    spec.canonical_id, spec.url, spec.default_branch, spec.commit, scan_secrets=scan_secrets
                )
            except (ValueError, RuntimeError) as exc:
                failed += 1
                print(f"failed {spec.canonical_id}: {exc}", file=sys.stderr)
                continue
            licence_class = classify_spdx(spec.licence).licence_class.value
            base: dict[str, object] = {"repo": spec.canonical_id, "commit": export.head_commit}
            for path, language, text in export.files:
                record = {**base, "path": path, "language": language, "licence_class": licence_class, "text": text}
                files_out.write(json.dumps(record) + "\n")
            for path, start_line, end_line, text, embed_text, over_budget in export.chunks:
                record = {
                    **base,
                    "path": path,
                    "start_line": start_line,
                    "end_line": end_line,
                    "text": text,
                    "embed_text": embed_text,
                    "over_budget": over_budget,
                }
                chunks_out.write(json.dumps(record) + "\n")
            summary = f"{len(export.files)} files, {len(export.chunks)} chunks, {len(export.skipped)} skipped"
            if export.secrets_masked:
                summary += f", {export.secrets_masked} secrets masked"
            print(f"{spec.canonical_id} @ {export.head_commit[:7]}: {summary}", flush=True)
    return 1 if failed else 0


def _search(
    query: str,
    k: int,
    repos: list[str] | None,
    data_dir: Path,
    engine: Engine | None = None,
    *,
    local_models: Path | None = None,
) -> int:
    # Paths come from repo authors: bidi controls in one could reorder the line on screen.
    from engineering_corpus.server import show_invisible

    for hit in (engine or _searchable(data_dir, local_models=local_models)).search(query, k, repos):
        path = show_invisible(hit.path)
        print(f"{hit.score:.3f}  {hit.repo}  {path}:{hit.start_line}-{hit.end_line}  [{hit.licence_class}]")
    return 0


# The metrics a ranking change must not lower.
GATE_METRICS = ("recall@20", "ndcg@10")


def _eval(
    queries_path: Path,
    out: Path | None,
    data_dir: Path,
    baseline: Path | None = None,
    tolerance: float = 0.0,
    deep: bool = False,
) -> int:
    queries = load_queries(queries_path)
    engine = Engine(data_dir, models_dir=models_for(data_dir))
    report = evaluate_queries(queries, engine.deep_search if deep else engine.search)
    for metric, value in report.metrics.items():
        print(f"{metric:<10} {value:.3f}")
    if report.proof_metrics is not None:
        print("proofs alone, for information: " + ", ".join(f"{m} {v:.3f}" for m, v in report.proof_metrics.items()))
    for qid, rank in report.first_relevant_rank.items():
        if rank is None or rank > 10:
            print(f"miss {qid}: first relevant file at rank {rank}")
    out = out or data_dir / "eval" / "latest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "engine": version(),
        "queries": len(queries),
        "metrics": report.metrics,
        "proof_metrics": report.proof_metrics,
        "first_relevant_rank": report.first_relevant_rank,
    }
    out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"report: {out}")
    return 0 if baseline is None else _gate(report.metrics, baseline, tolerance)


def _gate(metrics: dict[str, float], baseline_path: Path, tolerance: float) -> int:
    """Compares the gate metrics with a previous report: 1 when one falls below it by more than `tolerance`."""
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))["metrics"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise EvalError(f"cannot read the baseline {baseline_path}: {exc}") from exc
    for metric in GATE_METRICS:
        if not isinstance(baseline.get(metric), int | float):
            raise EvalError(f"baseline has no {metric}: {baseline_path}")
    print("eval gate: " + ", ".join(f"{m} {metrics[m]:.3f} (baseline {baseline[m]:.3f})" for m in GATE_METRICS))
    failed = [m for m in GATE_METRICS if metrics[m] < baseline[m] - tolerance - 1e-9]
    for metric in failed:
        print(
            f"eval gate failed: {metric} {metrics[metric]:.3f} is below the baseline {baseline[metric]:.3f} "
            f"by more than {tolerance:.3f}",
            file=sys.stderr,
        )
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "demo":
            return _demo(args.data_dir)
        if args.command == "stars":
            return _stars(args.login, args.out, args.exclude_owner, args.force)
        if args.command == "bench":
            queries = args.queries or [Path("eval/bakeoff_gate.toml"), Path("eval/bakeoff_turkish_en.toml")]
            return _bench(
                args.tool,
                args.form,
                args.pins,
                queries,
                args.judged,
                args.store,
                args.data_dir,
                args.record,
                args.refresh,
                args.out,
            )
        if args.command == "hook":
            from engineering_corpus import hooks

            return hooks.main([args.event], data_dir=args.data_dir)
        if args.command == "index":
            return _index(
                args.config,
                args.data_dir,
                scan_secrets=not args.allow_unscanned,
                prune=args.prune,
                rebuild=args.rebuild,
                list_skipped=args.list_skipped,
                local_models=_local_models(args),
                hosted=args.hosted,
            )
        if args.command == "remove":
            return _remove(args.repos, args.data_dir)
        if args.command == "search":
            return _search(args.query, args.k, args.repos, args.data_dir, local_models=_local_models(args))
        if args.command == "chunks":
            return _chunks(args.config, args.out, args.data_dir, scan_secrets=not args.allow_unscanned)
        if args.command == "export-shards":
            from engineering_corpus.shards import export_shards

            return export_shards(
                args.config,
                args.out,
                args.data_dir,
                shard_size=args.shard_size,
                scan_secrets=not args.allow_unscanned,
                hosted=args.hosted,
                github_token=_github_token() if args.hosted else None,
            )
        if args.command == "embed-shards":
            from engineering_corpus.shards import embed_shards

            return embed_shards(
                args.shards_dir,
                args.out,
                args.data_dir,
                smoke_chunks=args.smoke_chunks,
                max_hours=args.max_hours,
                total_chunks=args.total_chunks,
            )
        if args.command == "hosted-decisions":
            from engineering_corpus.hosted_decisions import create_hosted_decisions, load_licence_admit

            slice_sha, decision_sha = create_hosted_decisions(
                args.config,
                args.protected_owners_file,
                args.out,
                _github_token(),
                allow_public_organizations=args.allow_public_organizations,
                licence_admit=load_licence_admit(args.licence_admit) if args.licence_admit else None,
            )
            print(f"slice_sha256 {slice_sha}")
            print(f"decisions_sha256 {decision_sha}")
            return 0
        if args.command == "merge-shards":
            from engineering_corpus.hosted_decisions import HostedDecisions
            from engineering_corpus.shards import merge_shards

            decisions = None
            if args.allow_public_organizations and args.hosted_decisions is None:
                raise IntakeError("--allow-public-organizations requires --hosted-decisions")
            if any(
                value is not None
                for value in (args.hosted_decisions, args.hosted_decisions_sha256, args.hosted_slice_sha256)
            ):
                if not args.hosted:
                    raise IntakeError("a hosted decision file requires --hosted")
                if args.hosted_decisions is None:
                    raise IntakeError("expected hosted hashes require --hosted-decisions")
                decisions = HostedDecisions(
                    args.hosted_decisions,
                    args.hosted_decisions_sha256,
                    args.hosted_slice_sha256,
                    allow_public_organizations=args.allow_public_organizations,
                )
            return merge_shards(
                args.config,
                args.vectors_dir,
                args.data_dir,
                scan_secrets=not args.allow_unscanned,
                prune=args.prune,
                prune_every=args.prune_every,
                prune_age_seconds=args.prune_age_seconds,
                github_token=_github_token() if decisions is None else None,
                hosted=args.hosted,
                hosted_decisions=decisions,
            )
        if args.command == "eval":
            return _eval(args.queries, args.out, args.data_dir, args.baseline, args.tolerance, args.deep)
        from engineering_corpus.server import serve

        if args.http and not args.allow_remote_bind and args.token_file is None and not _is_loopback(args.host):
            raise IntakeError(
                f"--host {args.host!r} is not a loopback address, and the HTTP server has no authentication, so it "
                "would answer anyone who can reach it. Use 127.0.0.1, or give --token-file, or pass "
                "--allow-remote-bind when a proxy with authentication is in front, or the port is published on "
                "localhost only"
            )
        if args.allowed_host and not args.http:
            raise IntakeError("--allowed-host applies to the HTTP server: add --http")
        if args.token_file is not None and not args.http:
            raise IntakeError("--token-file applies to the HTTP server: add --http")
        if args.max_queued_seconds is not None and not args.http:
            raise IntakeError("--max-queued-seconds applies to the HTTP server: add --http")
        local_models = _local_models(args)
        serve(
            args.data_dir,
            http=args.http,
            host=args.host,
            port=args.port,
            agent_files=args.agent_files,
            allowed_hosts=tuple(args.allowed_host),
            token_file=args.token_file,
            tools=args.tools,
            max_queued_seconds=args.max_queued_seconds,
            deep=not args.no_deep,
            **({"local_models": local_models} if local_models is not None else {}),
        )
        return 0
    except (IntakeError, EvalError) as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError) as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 1


def models_for(data_dir: Path) -> Path:
    """The folder `data_dir`'s engine reads the embedding model from, and downloads it into if nobody has it.

    The data folder's own `models/` when it holds the model, else the default data folder's (where `corpus demo` and
    `corpus index` put it), else the data folder's own. So the connect line the demo prints, `serve --data-dir <demo
    folder>`, and `corpus search` and `corpus eval` on that folder find the model the demo downloaded instead of
    fetching about 600 MB again, and a data folder given with its own models keeps them. The Docker image sets
    ENGINEERING_CORPUS_DATA=/data, so `/data/models` is the default folder's there.
    """
    own = data_dir / "models"
    for folder in (own, default_data_dir() / "models"):
        if _holds_the_model(folder):
            return folder
    return own


def _holds_the_model(folder: Path) -> bool:
    """Whether the downloader's cache in `folder` has a file the model is made of: a snapshot folder (hf-hub's layout,
    `models--<owner>--<name>/snapshots/<revision>/`) with a file in it. A `.DS_Store`, a half-finished `blobs/*.part`
    (linked into `snapshots/` only when whole), a snapshot linked to a blob that is gone, or a folder that cannot be
    read does not count: it must not win over a complete model and cost the download again.
    """
    try:
        return any(
            entry.is_file()
            for snapshot in folder.glob("models--*/snapshots/*")
            if snapshot.is_dir()
            for entry in snapshot.iterdir()
        )
    except OSError:
        return False


def _demo_search_commands(data_dir: Path) -> str:
    """How to run the demo and search it, for a folder that has nothing indexed. Inside the Docker image the home
    folder is the container's own layer, which `--rm` discards, and `corpus` is not a command on a prompt: the demo
    lives on the volume (README, "In Docker") and the commands are `docker run`, as `_serve_command` has them."""
    if image := os.environ.get("ENGINEERING_CORPUS_IMAGE"):
        volume = ["--rm", "-v", "corpus:/data", image]
        demo = shlex.join(["docker", "run", "-it", *volume, "demo", "--data-dir", "/data/demo"])
        search = shlex.join(["docker", "run", *volume, "search", "QUERY", "--data-dir", "/data/demo"])
        return f"Run the demo, then search its folder: `{demo}`, then `{search}`"
    return (
        "Index some with `corpus index CONFIG`, or run `corpus demo` and search its folder: "
        f"`corpus search QUERY --data-dir {DEMO_DATA}`"
    )


def _searchable(data_dir: Path, *, local_models: Path | None = None) -> Engine:
    """The engine over `data_dir` for a search, once something is indexed there.

    `corpus search` typed by hand after `corpus demo` looks in the default folder, and the demo's index is in its own:
    without this it loaded the model, printed nothing, exited 0 and left an empty `index/` behind. The registry is read
    first, so a folder with nothing indexed is refused before any engine is opened (no model loads, nothing is created).
    """
    from engineering_corpus.registry import has_indexed_repo

    if not has_indexed_repo(data_dir / "registry.sqlite"):
        raise RuntimeError(f"no repos are indexed in {data_dir}. {_demo_search_commands(data_dir)}")
    if local_models is not None:
        return Engine(data_dir, models_dir=local_models, offline=True)
    return Engine(data_dir, models_dir=models_for(data_dir))


if __name__ == "__main__":
    sys.exit(main())
