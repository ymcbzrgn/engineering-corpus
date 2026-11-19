"""The starter corpus's selection: a REFERENCE, not an index.

Status: v0.1 ships no starter corpus: every user indexes their own stars. If a curated list is ever used it is
the small preset below (3 repos per language, at most 3,000 predicted chunks each: 34 repos, about 48,000 chunks). The
larger presets were priced in handoff 036 (`PER_LANGUAGE`, `MAX_CHUNKS` and `MAX_REPOS` change them).

Why: a new user should get a corpus worth searching with one command. This script writes down the criteria, applies
them the same way to every candidate, and prices the result before anyone indexes anything.

    gather: read each candidate's public metadata and its git tree listing from the GitHub API (GET only, one request at
            a time, a pause between them; nothing is cloned or indexed). Writes data/starter/facts.json.
    assess: apply the criteria offline to the facts, pick a set, write eval/starter_corpus.toml (a slice config that
            `corpus index` takes) and data/starter/assessment.json, and print the cost.

Usage (from the engine folder): .venv/bin/python -I eval/starter_corpus.py gather|assess

The criteria (every one must hold; a rejected candidate lists every one it fails):
- public, not private, not a fork, not archived, not a mirror;
- licence: GitHub's SPDX id classifies as P (permissive) or B (permissive with branding terms) by the engine's own rules
  (`engineering_corpus.licence`), so snippets are allowed on every hit;
- active: pushed within ACTIVE_DAYS; established: created at least MIN_AGE_DAYS ago; signal: at least MIN_STARS stars;
- tests and docs: at least MIN_TEST_FILES test files and MIN_DOC_PAGES doc pages besides a root README, counted among
  the files the index would keep;
- size: predicted chunks between MIN_CHUNKS and MAX_CHUNKS, from the walker's own path and size rules applied to the
  tree listing (`survives`, `crates/corpus-core/src/walk.rs:13-130`) and CHUNKS_PER_MB, which is measured, not guessed:
  552 chunks per MB of kept text, pooled over the 14 night-index repositories (per repository 453 to 648; the walker
  rule predicts the engine's file count within 0 to 6%).
The set is then picked greedily, never past a per-language quota, the repo and chunk budgets, or a repo that adds no
uncovered problem area while another does; ties go to more stars. The problem areas are tagged by hand below, which is
a judgement; the language comes from GitHub.

The owner of a candidate is the part before the slash. Before any clone or index of any candidate, the list of owners is
shown to the owner.
"""

# ruff: noqa: S603, S607, E501, SIM905 (fixed gh commands on names from the list below; long tables and paths)

import json
import re
import subprocess
import sys
import time
import tomllib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
FACTS = ENGINE / "data" / "starter" / "facts.json"
ASSESSMENT = ENGINE / "data" / "starter" / "assessment.json"
OUT = HERE / "starter_corpus.toml"

ACTIVE_DAYS = 180
MIN_AGE_DAYS = 365
MIN_STARS = 500
MIN_TEST_FILES = 5
MIN_DOC_PAGES = 3
MIN_CHUNKS = 300
MAX_CHUNKS = 3_000
CHUNKS_PER_MB = 552
CHUNKS_LOW, CHUNKS_HIGH = 0.82, 1.17
ACCEPTED_CLASSES = frozenset({"P", "B"})
PACE_SECONDS = 1.5

# The index on disk and the rate, from the 14 night-index repositories (data/compare): 853 MB for 106,757 chunks, and
# 0.55 to 0.83 chunks a second on the CPU in the nightly runs (median about 0.68).
INDEX_BYTES_PER_CHUNK = 8000
CHUNKS_PER_SECOND = (0.55, 0.68, 0.83)

# The walker's rules (crates/corpus-core/src/walk.rs): a file is skipped under these directories, by these names, by these
# suffixes, or when larger than its cap. Content rules (binary, minified, generated, translations, and a Markdown or
# reStructuredText file over 300,000 bytes with more than 40,000 lines) need the file text.
# The cap is the general one for configuration, data and other text, and the source one for a file in a programming
# language and for a Markdown or reStructuredText file (the walker's `MAX_DOC_FILE_BYTES` equals it); `chunk::language`
# decides which, by file name and extension, and a test reads the Rust tables to keep this mirror equal to them.
MAX_FILE_BYTES = 300_000
MAX_SOURCE_FILE_BYTES = 2_000_000
DOC_EXTENSIONS = frozenset({"md", "markdown", "rst"})
SOURCE_NAMES = frozenset({"Makefile", "GNUmakefile", "Dockerfile", "CMakeLists.txt"})
# A source or Markdown file in a folder with one of these names (any letter case) keeps the general cap: vendored test
# libraries such as googletest live there, and a test folder's long files answer little (`walk.rs` `TEST_DIRS`).
CAP_TEST_FOLDERS = frozenset({"test", "tests", "__tests__", "testdata", "spec", "fixtures"})
SOURCE_EXTENSIONS = frozenset(
    "rs py pyi ts mts cts tsx js mjs cjs jsx go java kt kts swift c h cc cpp cxx hh hpp hxx cs rb php scala dart ex exs "
    "heex erl hrl lua zig hs ml mli clj cljs cljc r jl pl pm vue svelte groovy gradle tf proto graphql gql nix cmake sh "
    "bash zsh".split()
)
EXCLUDED_DIRS = frozenset(
    "node_modules vendor dist build .next out coverage __pycache__ target .git third_party bower_components .venv venv".split()
)
LOCKFILES = frozenset(
    "package-lock.json npm-shrinkwrap.json pnpm-lock.yaml yarn.lock bun.lock bun.lockb go.sum Cargo.lock poetry.lock "
    "Pipfile.lock uv.lock pdm.lock composer.lock Gemfile.lock mix.lock pubspec.lock Podfile.lock packages.lock.json "
    "flake.lock".split()
)
SUFFIXES = tuple(
    ".png .jpg .jpeg .gif .bmp .ico .webp .avif .tif .tiff .psd .mp3 .wav .flac .ogg .m4a .mp4 .mov .avi .mkv .webm .zip "
    ".tar .gz .tgz .bz2 .xz .7z .rar .zst .jar .war .whl .egg .woff .woff2 .ttf .otf .eot .pdf .doc .docx .xls .xlsx "
    ".ppt .pptx .snap .snapshot .pbxproj .safetensors .bin .pt .pth .ckpt .onnx .h5 .pb .tflite .gguf .npy .npz .pkl "
    ".pickle .parquet .arrow .feather .avro .orc .sqlite .sqlite3 .db .exe .dll .so .dylib .a .o .obj .class .pyc .pyo "
    ".wasm .min.js .min.css .bundle.js .chunk.js .map".split()
)
TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "specs", "testdata"})
TEST_NAME = re.compile(r"(^test_|_test\.|\.test\.|\.spec\.|_spec\.|Tests?\.(java|kt|cs|swift|php|scala)$)")
PROSE = (".md", ".mdx", ".rst", ".adoc")

# (owner/name, problem areas): the pool the criteria are applied to. Areas are a judgement; GitHub decides the rest.
CANDIDATES: list[tuple[str, tuple[str, ...]]] = [
    # Python
    ("pallets/flask", ("web",)),
    ("pallets/click", ("cli",)),
    ("pallets/jinja", ("parsing",)),
    ("pallets/werkzeug", ("web", "http")),
    ("psf/requests", ("http",)),
    ("encode/httpx", ("http",)),
    ("encode/starlette", ("web",)),
    ("tiangolo/fastapi", ("web", "data")),
    ("pydantic/pydantic", ("data",)),
    ("Textualize/rich", ("cli", "ui")),
    ("Textualize/textual", ("cli", "ui")),
    ("pytest-dev/pytest", ("testing",)),
    ("celery/celery", ("concurrency",)),
    ("aio-libs/aiohttp", ("http", "web")),
    ("python-attrs/attrs", ("data",)),
    ("hynek/structlog", ("observability",)),
    ("psf/black", ("parsing", "devtools")),
    ("tqdm/tqdm", ("cli",)),
    ("Delgan/loguru", ("observability",)),
    ("agronholm/anyio", ("concurrency",)),
    ("marshmallow-code/marshmallow", ("data",)),
    ("langchain-ai/langgraph", ("ai", "concurrency")),
    ("modelcontextprotocol/python-sdk", ("ai",)),
    ("pydantic/pydantic-ai", ("ai",)),
    ("openai/openai-agents-python", ("ai",)),
    ("anthropics/anthropic-sdk-python", ("ai", "http")),
    # TypeScript and JavaScript
    ("expressjs/express", ("web",)),
    ("fastify/fastify", ("web",)),
    ("honojs/hono", ("web",)),
    ("colinhacks/zod", ("data",)),
    ("trpc/trpc", ("web", "data")),
    ("axios/axios", ("http",)),
    ("sindresorhus/got", ("http",)),
    ("tj/commander.js", ("cli",)),
    ("pinojs/pino", ("observability",)),
    ("drizzle-team/drizzle-orm", ("data",)),
    ("chalk/chalk", ("cli",)),
    ("yargs/yargs", ("cli",)),
    ("sindresorhus/execa", ("cli", "concurrency")),
    ("mswjs/msw", ("testing", "http")),
    ("modelcontextprotocol/typescript-sdk", ("ai",)),
    ("preactjs/preact", ("ui",)),
    ("solidjs/solid", ("ui",)),
    ("vitest-dev/vitest", ("testing",)),
    ("lodash/lodash", ("data",)),
    # Go
    ("gin-gonic/gin", ("web",)),
    ("go-chi/chi", ("web",)),
    ("labstack/echo", ("web",)),
    ("spf13/cobra", ("cli",)),
    ("spf13/viper", ("cli", "data")),
    ("stretchr/testify", ("testing",)),
    ("uber-go/zap", ("observability",)),
    ("go-gorm/gorm", ("data",)),
    ("charmbracelet/bubbletea", ("cli", "ui")),
    ("caddyserver/caddy", ("web", "infra")),
    ("valyala/fasthttp", ("http", "web")),
    ("prometheus/client_golang", ("observability",)),
    ("golang-jwt/jwt", ("security",)),
    ("jackc/pgx", ("data",)),
    ("rs/zerolog", ("observability",)),
    ("nats-io/nats-server", ("concurrency", "infra")),
    ("etcd-io/bbolt", ("data",)),
    # Rust
    ("BurntSushi/ripgrep", ("cli", "parsing")),
    ("tokio-rs/tokio", ("concurrency",)),
    ("tokio-rs/axum", ("web",)),
    ("clap-rs/clap", ("cli",)),
    ("serde-rs/serde", ("data",)),
    ("hyperium/hyper", ("http",)),
    ("sharkdp/bat", ("cli",)),
    ("sharkdp/fd", ("cli",)),
    ("tokio-rs/tracing", ("observability",)),
    ("rayon-rs/rayon", ("concurrency",)),
    ("seanmonstar/reqwest", ("http",)),
    ("diesel-rs/diesel", ("data",)),
    ("ratatui/ratatui", ("cli", "ui")),
    ("launchbadge/sqlx", ("data",)),
    ("rustls/rustls", ("security",)),
    # Java and Kotlin
    ("square/okhttp", ("http",)),
    ("square/retrofit", ("http",)),
    ("google/gson", ("data",)),
    ("FasterXML/jackson-core", ("data",)),
    ("mockito/mockito", ("testing",)),
    ("ktorio/ktor", ("web", "http")),
    ("Kotlin/kotlinx.coroutines", ("concurrency",)),
    ("square/moshi", ("data",)),
    ("JetBrains/Exposed", ("data",)),
    # C and C++
    ("nlohmann/json", ("data", "parsing")),
    ("google/googletest", ("testing",)),
    ("libuv/libuv", ("concurrency",)),
    ("jqlang/jq", ("parsing", "cli")),
    ("catchorg/Catch2", ("testing",)),
    ("gabime/spdlog", ("observability",)),
    ("CLIUtils/CLI11", ("cli",)),
    ("simdjson/simdjson", ("parsing",)),
    ("fmtlib/fmt", ("devtools",)),
    # C#
    ("JamesNK/Newtonsoft.Json", ("data",)),
    ("serilog/serilog", ("observability",)),
    ("App-vNext/Polly", ("concurrency", "http")),
    ("xunit/xunit", ("testing",)),
    ("StackExchange/Dapper", ("data",)),
    ("AutoMapper/AutoMapper", ("data",)),
    # Ruby
    ("sinatra/sinatra", ("web",)),
    ("rack/rack", ("web",)),
    ("rubocop/rubocop", ("parsing", "devtools")),
    ("jekyll/jekyll", ("devtools",)),
    ("rspec/rspec-core", ("testing",)),
    ("heartcombo/devise", ("security",)),
    # PHP
    ("guzzle/guzzle", ("http",)),
    ("composer/composer", ("devtools",)),
    ("Seldaek/monolog", ("observability",)),
    ("sebastianbergmann/phpunit", ("testing",)),
    ("symfony/console", ("cli",)),
    # Swift
    ("Alamofire/Alamofire", ("http",)),
    ("vapor/vapor", ("web",)),
    ("apple/swift-argument-parser", ("cli",)),
    ("apple/swift-nio", ("concurrency",)),
    # Elixir, shell and infrastructure
    ("phoenixframework/phoenix", ("web",)),
    ("elixir-ecto/ecto", ("data",)),
    ("bats-core/bats-core", ("testing",)),
    ("nvm-sh/nvm", ("devtools",)),
    ("traefik/traefik", ("web", "infra")),
]


def size_cap(path: str) -> int:
    """The largest size the walker keeps for this file: the source cap for a file in a programming language or a
    Markdown or reStructuredText file, unless it sits in a test folder."""
    *folders, name = path.split("/")
    extension = name.rpartition(".")[2].lower() if "." in name else ""
    is_source = name in SOURCE_NAMES or extension in SOURCE_EXTENSIONS or extension in DOC_EXTENSIONS
    in_test_folder = any(folder.lower() in CAP_TEST_FOLDERS for folder in folders)
    return MAX_SOURCE_FILE_BYTES if is_source and not in_test_folder else MAX_FILE_BYTES


def survives(path: str, size: int) -> bool:
    """Whether the walker would keep this file, judging by its path and size alone."""
    parts = path.split("/")
    if size > size_cap(path) or any(part in EXCLUDED_DIRS for part in parts[:-1]):
        return False
    return parts[-1] not in LOCKFILES and not parts[-1].lower().endswith(SUFFIXES)


def _is_test(path: str) -> bool:
    parts = path.split("/")
    return any(part.lower() in TEST_DIRS for part in parts[:-1]) or bool(TEST_NAME.search(parts[-1]))


@dataclass(frozen=True, slots=True)
class Assessment:
    repo: str
    accepted: bool
    reasons: tuple[str, ...]
    measures: dict[str, Any]


def _days_since(stamp: str, today: date) -> int:
    return (today - datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()).days


def assess(facts: Mapping[str, Any], today: date) -> Assessment:
    """Apply every criterion to one candidate's facts; the reasons list every one it fails."""
    from engineering_corpus.licence import classify_spdx

    repo = str(facts["repo"])
    reasons: list[str] = []
    for key in ("private", "fork", "archived", "mirror"):
        if facts.get(key):
            reasons.append(f"{key}")
    licence = classify_spdx(facts.get("spdx"))
    if licence.licence_class.value not in ACCEPTED_CLASSES:
        reasons.append(f"licence {facts.get('spdx')!r} is class {licence.licence_class.value}, not P or B")
    idle = _days_since(str(facts["pushed_at"]), today)
    if idle > ACTIVE_DAYS:
        reasons.append(f"inactive: last push {idle} days ago (limit {ACTIVE_DAYS})")
    age = _days_since(str(facts["created_at"]), today)
    if age < MIN_AGE_DAYS:
        reasons.append(f"young: created {age} days ago (needs {MIN_AGE_DAYS})")
    if int(facts["stars"]) < MIN_STARS:
        reasons.append(f"stars: {facts['stars']} (needs {MIN_STARS})")
    measures: dict[str, Any] = {
        "language": facts.get("language") or "Other",
        "stars": int(facts["stars"]),
        "spdx": licence.spdx,
        "licence_class": licence.licence_class.value,
        "default_branch": facts["default_branch"],
    }
    if facts.get("skipped_tree"):
        pass  # the gatherer did not list the tree: the repo already fails a cheap criterion
    elif facts.get("tree_truncated"):
        reasons.append("truncated: the tree listing is too large to count (a repository far over the size cap)")
    else:
        kept = [(str(p), int(s)) for p, s in facts["files"] if survives(str(p), int(s))]
        tests = sum(_is_test(p) for p, _ in kept)
        docs = sum(p.lower().endswith(PROSE) and "/" in p and not _is_test(p) for p, _ in kept)
        readme = any(p.lower().startswith("readme") and "/" not in p for p, _ in kept)
        megabytes = sum(s for _, s in kept) / 1e6
        chunks = round(CHUNKS_PER_MB * megabytes)
        measures |= {
            "surviving_files": len(kept),
            "surviving_mb": round(megabytes, 3),
            "predicted_chunks": chunks,
            "test_files": tests,
            "doc_pages": docs,
        }
        if tests < MIN_TEST_FILES:
            reasons.append(f"tests: {tests} test files (needs {MIN_TEST_FILES})")
        if not readme or docs < MIN_DOC_PAGES:
            reasons.append(f"docs: {docs} doc pages{'' if readme else ' and no root README'} (needs {MIN_DOC_PAGES})")
        if not MIN_CHUNKS <= chunks <= MAX_CHUNKS:
            reasons.append(f"size: about {chunks} chunks (allowed {MIN_CHUNKS} to {MAX_CHUNKS})")
    return Assessment(repo, not reasons, tuple(reasons), measures)


def select(
    assessed: Sequence[Assessment],
    *,
    per_language: int,
    max_repos: int,
    chunk_budget: int,
    areas: Mapping[str, Sequence[str]],
    area_target: int = 2,
) -> list[Assessment]:
    """Greedy pick among the accepted: the repo covering the most areas still under `area_target` first, then the
    most stars; never past a language's quota, `max_repos` or the predicted-chunk budget."""
    remaining = [a for a in assessed if a.accepted]
    chosen: list[Assessment] = []
    per_lang: Counter[str] = Counter()
    cover: Counter[str] = Counter()
    total = 0
    while remaining and len(chosen) < max_repos:
        fits = [
            a
            for a in remaining
            if per_lang[a.measures["language"]] < per_language
            and total + a.measures["predicted_chunks"] <= chunk_budget
        ]
        if not fits:
            break
        best = min(
            fits,
            key=lambda a: (
                -sum(cover[area] < area_target for area in areas.get(a.repo, ())),
                -a.measures["stars"],
                a.repo,
            ),
        )
        chosen.append(best)
        remaining.remove(best)
        per_lang[best.measures["language"]] += 1
        total += best.measures["predicted_chunks"]
        for area in areas.get(best.repo, ()):
            cover[area] += 1
    return chosen


def render_slice(selected: Sequence[Assessment], areas: Mapping[str, Sequence[str]], today: date) -> str:
    """A slice config `corpus index` accepts, one commented [[repos]] table per pick."""
    lines = [
        f"# Starter corpus: a PROPOSAL, generated by eval/starter_corpus.py on {today.isoformat()}; not indexed.",
        "# Edit eval/starter_corpus.py (the criteria and the pool), not this file. Owners are the part before the slash.",
        "# Each repo: stars, language, licence class, predicted chunks (a measured model, see the script's docstring).",
        "",
    ]
    for a in selected:
        m = a.measures
        lines += [
            f"# {a.repo}: {m['stars']} stars, {m['language']}, class {m['licence_class']}, "
            f"about {m['predicted_chunks']} chunks, areas: {', '.join(areas.get(a.repo, ())) or 'none'}",
            "[[repos]]",
            f'url = "https://github.com/{a.repo}"',
            f'default_branch = "{m["default_branch"]}"',
            f'licence = "{m["spdx"]}"',
            "",
        ]
    return "\n".join(lines)


def _gh(path: str, jq: str) -> Any:
    out = subprocess.run(["gh", "api", path, "--jq", jq], capture_output=True, text=True, timeout=120, check=False)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip()[:200] or f"gh exited {out.returncode}")
    return json.loads(out.stdout)


def gather(repos: Sequence[str], out: Path, today: date) -> dict[str, Any]:
    """Metadata, then the tree listing for the repos that pass the cheap checks: GET only, one at a time."""
    found: dict[str, Any] = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    for repo in repos:
        if repo.lower() in found:
            continue
        time.sleep(PACE_SECONDS)
        try:
            meta = _gh(
                f"repos/{repo}",
                "{repo: .full_name, default_branch, spdx: .license.spdx_id, archived, fork, private, "
                "mirror: (.mirror_url != null), pushed_at, created_at, stars: .stargazers_count, language}",
            )
        except RuntimeError as exc:
            found[repo.lower()] = {"repo": repo, "error": str(exc)}
            continue
        cheap = assess({**meta, "tree_truncated": True, "files": []}, today)
        if all(r.startswith("truncated") for r in cheap.reasons):
            time.sleep(PACE_SECONDS)
            try:
                tree = _gh(
                    f"repos/{repo}/git/trees/{meta['default_branch']}?recursive=1",
                    '{truncated, files: [.tree[] | select(.type == "blob") | [.path, .size]]}',
                )
                meta |= {"tree_truncated": bool(tree["truncated"]), "files": tree["files"]}
            except RuntimeError as exc:
                meta |= {"tree_truncated": True, "files": [], "error": str(exc)}
        else:
            meta |= {"tree_truncated": True, "files": [], "skipped_tree": "failed a cheap criterion"}
        found[repo.lower()] = meta
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(found), encoding="utf-8")
    return found


def cost(chosen: Sequence[Assessment]) -> dict[str, Any]:
    chunks = sum(a.measures["predicted_chunks"] for a in chosen)
    return {
        "repos": len(chosen),
        "chunks": chunks,
        "chunks_range": [round(chunks * CHUNKS_LOW), round(chunks * CHUNKS_HIGH)],
        "index_gb": round(chunks * INDEX_BYTES_PER_CHUNK / 1e9, 2),
        "hours_at_slow_typical_fast": [round(chunks / rate / 3600, 1) for rate in CHUNKS_PER_SECOND],
    }


PER_LANGUAGE = 3
MAX_REPOS = 60
CHUNK_BUDGET = 200_000


def propose(
    found: Mapping[str, Any], today: date, areas: Mapping[str, Sequence[str]]
) -> tuple[list[Assessment], list[Assessment], dict[str, Any]]:
    """Assess every readable candidate, pick the set, and say what was rejected, unreadable and what the pick costs."""
    readable = [v for v in found.values() if "error" not in v or "files" in v]
    assessed = [assess(v, today) for v in readable]
    chosen = select(assessed, per_language=PER_LANGUAGE, max_repos=MAX_REPOS, chunk_budget=CHUNK_BUDGET, areas=areas)
    report: dict[str, Any] = {
        "criteria": {
            "ACTIVE_DAYS": ACTIVE_DAYS,
            "MIN_AGE_DAYS": MIN_AGE_DAYS,
            "MIN_STARS": MIN_STARS,
            "MIN_TEST_FILES": MIN_TEST_FILES,
            "MIN_DOC_PAGES": MIN_DOC_PAGES,
            "MIN_CHUNKS": MIN_CHUNKS,
            "MAX_CHUNKS": MAX_CHUNKS,
            "CHUNKS_PER_MB": CHUNKS_PER_MB,
            "PER_LANGUAGE": PER_LANGUAGE,
            "MAX_REPOS": MAX_REPOS,
            "CHUNK_BUDGET": CHUNK_BUDGET,
        },
        "assessed": [asdict(a) for a in assessed],
        "selected": [a.repo for a in chosen],
        "rejected": {a.repo: list(a.reasons) for a in assessed if not a.accepted},
        "unreadable": {v["repo"]: v["error"] for v in found.values() if "error" in v and "files" not in v},
        "cost": cost(chosen),
    }
    return assessed, chosen, report


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1 or argv[0] not in {"gather", "assess"}:
        print(__doc__, file=sys.stderr)
        return 2
    today = date.today()
    areas = {repo: tags for repo, tags in CANDIDATES}
    if argv[0] == "gather":
        found = gather([repo for repo, _ in CANDIDATES], FACTS, today)
        errors = [k for k, v in found.items() if "error" in v and "files" not in v]
        print(f"{len(found)} candidates read into {FACTS}; {len(errors)} not readable: {', '.join(errors) or 'none'}")
        return 0
    assessed, chosen, report = propose(json.loads(FACTS.read_text(encoding="utf-8")), today, areas)
    ASSESSMENT.parent.mkdir(parents=True, exist_ok=True)
    ASSESSMENT.write_text(json.dumps(report, indent=1), encoding="utf-8")
    OUT.write_text(render_slice(chosen, areas, today), encoding="utf-8")
    tomllib.loads(OUT.read_text(encoding="utf-8"))
    print(
        f"{sum(a.accepted for a in assessed)} of {len(assessed)} candidates pass; "
        f"{len(chosen)} picked; cost {report['cost']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
