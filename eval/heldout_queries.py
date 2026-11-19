"""Builds the held-out query set (eval/heldout_queries.toml): a DRAFT.

Why: the 133 gate queries tuned some ranking settings (fusion depth, file score, per-repo cap, deep weights),
so the benchmark's numbers for our engine are partly numbers on the data that chose them (eval/benchmark/
README.md, threat 1). This set is written for 13 of the 14 repositories of the multi-repo index (microsoft/markitdown
is also in the gate, so it is left out: no repository here is one the settings were tuned on), from each repository's own
documentation and public issues, and never from our miss list (eval/ misses were not read while writing it).

Each query is one developer's question about one repository (track A shape: the answer lives in one repo). Each relevant
file carries a proof, a pattern its text must match in the clone at the pinned commit, so every label was checked
against code. Nothing here is judged yet: a judge round needs the owner's yes. The proofs are the hand-read labels only;
the files a judge would add are not in this file.

Usage (from the engine folder): python3 -I eval/heldout_queries.py [--check]
  default: verify every proof against the clones in data/compare/repos and write eval/heldout_queries.toml and
           eval/heldout_sources.json (each query's provenance as data: issue, docs-index or layout)
  --check: verify the proofs only
"""

# ruff: noqa: S603, S607, E501 (fixed git commands on our own clones; long file paths and queries)

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLONES = HERE.parent / "data" / "compare" / "repos" / "github.com"
OUT = HERE / "heldout_queries.toml"
SOURCES = HERE / "heldout_sources.json"

# (id, stratum, query, source, [(owner/name, path, proof regex), ...])
# source: where the question came from: a documentation page or issue of that repository, never our own results.
QUERIES: list[tuple[str, str, str, str, list[tuple[str, str, str]]]] = [
    (
        "sc-proxy-rotate",
        "how-to",
        "rotate through a list of proxies so each request uses the next one",
        "issue d4vinci/scrapling#215 (ProxyRotator)",
        [("d4vinci/scrapling", "scrapling/engines/toolbelt/proxy_rotation.py", r"class ProxyRotator")],
    ),
    (
        "sc-init-script",
        "how-to",
        "run my own javascript file in every page before the page's own scripts run",
        "issue d4vinci/scrapling#56 (init script for Playwright)",
        [("d4vinci/scrapling", "scrapling/engines/_browsers/_base.py", r"add_init_script\(path=config\.init_script\)")],
    ),
    (
        "sc-retry-after",
        "how-to",
        "wait as long as the server's Retry-After header asks before sending the request again",
        "scrapling/spiders (throttle): taken from the file layout, no doc page read",
        [("d4vinci/scrapling", "scrapling/spiders/throttle.py", r"def parse_retry_after")],
    ),
    (
        "sc-locale",
        "how-to",
        "make the browser report a chosen locale and language to the page",
        "issue d4vinci/scrapling#381 (locale defaults to en-US)",
        [
            (
                "d4vinci/scrapling",
                "scrapling/engines/_browsers/_base.py",
                r"_context_options\[\"locale\"\] = config\.locale",
            )
        ],
    ),
    # ---- earendil-works/pi
    (
        "pi-copilot-login",
        "how-to",
        "sign in to GitHub Copilot with a device code and keep polling until the user approves it",
        "issue earendil-works/pi#6187 (Copilot device authorization hangs)",
        [("earendil-works/pi", "packages/ai/src/auth/oauth/github-copilot.ts", r"githubCopilotOAuth")],
    ),
    (
        "pi-skill-load",
        "how-to",
        "load skill folders from disk and list their descriptions in the system prompt",
        "pi README (skills): taken from the file layout, no doc page read",
        [("earendil-works/pi", "packages/coding-agent/src/core/skills.ts", r"export function loadSkillsFromDir")],
    ),
    (
        "pi-branch-summary",
        "how-to",
        "summarise the conversation branch I am leaving so its context carries over",
        "pi docs (compaction and branching): taken from the file layout, no doc page read",
        [
            (
                "earendil-works/pi",
                "packages/coding-agent/src/core/compaction/branch-summarization.ts",
                r"export async function generateBranchSummary",
            )
        ],
    ),
    (
        "pi-doc-compaction",
        "config-docs",
        "how automatic context compaction is triggered and what settings control it",
        "pi docs index",
        [("earendil-works/pi", "packages/coding-agent/docs/compaction.md", r"(?i)compaction")],
    ),
    (
        "pi-doc-env",
        "config-docs",
        "which environment variables does the coding agent read",
        "pi docs index",
        [("earendil-works/pi", "packages/coding-agent/docs/environment-variables.md", r"(?i)environment variable")],
    ),
    # ---- coleam00/archon
    (
        "ar-loop-until",
        "how-to",
        "keep repeating a workflow loop until a shell check exits successfully",
        "archon README (loop nodes): taken from the file layout, no doc page read",
        [("coleam00/archon", "packages/workflows/src/dag-executor.ts", r"until_bash")],
    ),
    (
        "ar-slack-socket",
        "how-to",
        "receive Slack messages over a socket connection and hand them to a workflow",
        "archon README (chat adapters): taken from the file layout, no doc page read",
        [("coleam00/archon", "packages/adapters/src/chat/slack/adapter.ts", r"socketMode: true")],
    ),
    (
        "ar-worktree",
        "how-to",
        "give every workflow run its own git worktree so parallel runs do not conflict",
        "archon README (isolation): taken from the file layout, no doc page read",
        [("coleam00/archon", "packages/isolation/src/providers/worktree.ts", r"class WorktreeProvider")],
    ),
    (
        "ar-doc-variables",
        "config-docs",
        "which variables can I use inside a workflow node's prompt",
        "archon docs reference index",
        [("coleam00/archon", "packages/docs-web/src/content/docs/reference/variables.md", r"(?i)variable")],
    ),
    # ---- bytedance/deer-flow
    (
        "df-sandbox-audit",
        "how-to",
        "block dangerous shell commands before the agent runs them in the sandbox",
        "deer-flow backend docs (sandbox): taken from the file layout, no doc page read",
        [
            (
                "bytedance/deer-flow",
                "backend/packages/harness/deerflow/agents/middlewares/sandbox_audit_middleware.py",
                r"SandboxAuditMiddleware",
            )
        ],
    ),
    (
        "df-memory-api",
        "how-to",
        "endpoint that returns the agent's saved long-term memory",
        "deer-flow backend API docs: taken from the file layout, no doc page read",
        [("bytedance/deer-flow", "backend/app/gateway/routers/memory.py", r"async def get_memory")],
    ),
    (
        "df-compaction",
        "how-to",
        "replace many old messages with a single summary message to save context",
        "deer-flow backend docs (extension API): taken from the file layout, no doc page read",
        [
            (
                "bytedance/deer-flow",
                "backend/packages/extension-api/deerflow_extension_api/compaction.py",
                r"replaces many messages with one",
            )
        ],
    ),
    (
        "df-doc-config",
        "config-docs",
        "how to configure the models and the sandbox in the configuration file",
        "deer-flow backend docs index",
        [("bytedance/deer-flow", "backend/docs/CONFIGURATION.md", r"(?i)sandbox")],
    ),
    # ---- dograh-hq/dograh
    (
        "dg-circuit-breaker",
        "how-to",
        "stop dialling a campaign when too many calls fail in a row",
        "dograh campaign docs: taken from the file layout, no doc page read",
        [("dograh-hq/dograh", "api/services/campaign/circuit_breaker.py", r"class CircuitBreaker")],
    ),
    (
        "dg-campaign-retry",
        "how-to",
        "schedule another attempt for a campaign call that failed",
        "dograh campaign docs: taken from the file layout, no doc page read",
        [("dograh-hq/dograh", "api/services/campaign/campaign_retry.py", r"def schedule_campaign_retry")],
    ),
    (
        "dg-rate-limit",
        "how-to",
        "limit how many new calls start per second and how many run at once",
        "dograh deployment docs: taken from the file layout, no doc page read",
        [("dograh-hq/dograh", "api/services/call_concurrency/rate_limiter.py", r"class RateLimiter")],
    ),
    (
        "dg-mask-key",
        "identifier",
        "mask_key",
        "dograh configuration service: taken from the file layout, no doc page read",
        [("dograh-hq/dograh", "api/services/configuration/masking.py", r"def mask_key")],
    ),
    (
        "dg-traffic-split",
        "how-to",
        "send a share of campaign calls to each workflow variant",
        "dograh campaign docs: taken from the file layout, no doc page read",
        [("dograh-hq/dograh", "api/services/campaign/traffic_split.py", r"def build_split")],
    ),
    # ---- tauricresearch/tradingagents
    (
        "ta-bull-case",
        "how-to",
        "write the argument for buying a stock from the analysts' reports",
        "tradingagents README (researcher debate): taken from the file layout, no doc page read",
        [
            (
                "tauricresearch/tradingagents",
                "tradingagents/agents/researchers/bull_researcher.py",
                r"def create_bull_researcher",
            )
        ],
    ),
    (
        "ta-vendor-fallback",
        "how-to",
        "choose which data vendor answers a market data request and fall back when it fails",
        "tradingagents README (data vendors): taken from the file layout, no doc page read",
        [("tauricresearch/tradingagents", "tradingagents/dataflows/router.py", r"def get_vendor")],
    ),
    (
        "ta-extract-rating",
        "identifier",
        "extract_rating",
        "tradingagents agents package: taken from the file layout, no doc page read",
        [("tauricresearch/tradingagents", "tradingagents/agents/rating.py", r"def extract_rating")],
    ),
    (
        "ta-date-window",
        "how-to",
        "keep articles published after the trade date out of the analysis",
        "tradingagents README (backtesting): taken from the file layout, no doc page read",
        [("tauricresearch/tradingagents", "tradingagents/dataflows/date_window.py", r"def in_window")],
    ),
    # ---- egonex-ai/understand-anything
    (
        "ua-staleness",
        "how-to",
        "find out whether the saved knowledge graph is behind the latest git commit",
        "issue egonex-ai/understand-anything#76 (running faster, re-analysis)",
        [("egonex-ai/understand-anything", "understand-anything-plugin/packages/core/src/staleness.ts", r"git")],
    ),
    (
        "ua-ignore-filter",
        "identifier",
        "createIgnoreFilter",
        "understand-anything core package: taken from the file layout, no doc page read",
        [
            (
                "egonex-ai/understand-anything",
                "understand-anything-plugin/packages/core/src/ignore-filter.ts",
                r"export function createIgnoreFilter",
            )
        ],
    ),
    (
        "ua-fingerprint",
        "how-to",
        "tell whether a file's structure changed without re-reading all of its content",
        "issue egonex-ai/understand-anything#76 (running faster, re-analysis)",
        [
            (
                "egonex-ai/understand-anything",
                "understand-anything-plugin/packages/core/src/fingerprint.ts",
                r"export function compareFingerprints",
            )
        ],
    ),
    (
        "ua-node-search",
        "how-to",
        "search the graph's nodes by name with fuzzy matching",
        "understand-anything README (search): taken from the file layout, no doc page read",
        [
            (
                "egonex-ai/understand-anything",
                "understand-anything-plugin/packages/core/src/search.ts",
                r"class SearchEngine",
            )
        ],
    ),
    # ---- harry0703/moneyprinterturbo
    (
        "mp-background-music",
        "how-to",
        "add background music to the generated video at a chosen volume",
        "moneyprinterturbo README (features): taken from the file layout, no doc page read",
        [("harry0703/moneyprinterturbo", "app/services/bgm.py", r"def should_use_bgm")],
    ),
    # ---- github/spec-kit
    (
        "sk-register-integration",
        "how-to",
        "register a new coding agent integration so the init command can set it up",
        "spec-kit README (supported agents): taken from the file layout, no doc page read",
        [("github/spec-kit", "src/specify_cli/integrations/__init__.py", r"def _register")],
    ),
    (
        "sk-archive-format",
        "how-to",
        "work out whether a download is a zip or a tarball from its name or its content type",
        "spec-kit installer: taken from the file layout, no doc page read",
        [("github/spec-kit", "src/specify_cli/_download_security.py", r"def archive_format_from_content_type")],
    ),
    (
        "sk-install-ignore",
        "identifier",
        "load_install_ignore",
        "spec-kit installer: taken from the file layout, no doc page read",
        [("github/spec-kit", "src/specify_cli/_install_ignore.py", r"def load_install_ignore")],
    ),
    (
        "sk-doc-presets",
        "config-docs",
        "what is a preset and how do I publish one for the community",
        "spec-kit docs index",
        [("github/spec-kit", "docs/community/presets.md", r"(?i)preset")],
    ),
    # ---- juliusbrussee/caveman
    (
        "cm-statusline",
        "how-to",
        "wire a status line script into the Claude settings during install",
        "caveman README (install): taken from the file layout, no doc page read",
        [("juliusbrussee/caveman", "installer/lib/settings.js", r"statusLine")],
    ),
    (
        "cm-session-mode",
        "how-to",
        "read the saved mode when a Codex session starts and fall back to the default one",
        "issue juliusbrussee/caveman#141 (how to persist the mode)",
        [("juliusbrussee/caveman", ".codex/codex-sessionstart.js", r"function fallbackReadMode")],
    ),
    # ---- panniantong/agent-reach
    (
        "ag-doctor",
        "how-to",
        "check which channels are set up and working",
        "agent-reach README (doctor): taken from the file layout, no doc page read",
        [("panniantong/agent-reach", "agent_reach/runtime/manage.py", r"doctor")],
    ),
    (
        "ag-transcribe-deps",
        "how-to",
        "transcribe audio with whisper and fail clearly when a dependency is missing",
        "issue panniantong/agent-reach#566 (transcribe.sh)",
        [("panniantong/agent-reach", "agent_reach/transcribe.py", r"class MissingDependency")],
    ),
    # ---- phodal/routa
    (
        "ro-acp-session",
        "how-to",
        "create an ACP agent session over the HTTP API without duplicating it when the request is retried",
        "routa README (ACP): taken from the file layout, no doc page read",
        [("phodal/routa", "src/app/api/acp/acp-session-create.ts", r"idempotencyCache")],
    ),
    (
        "ro-kanban-cli",
        "how-to",
        "list and create kanban boards from the command line",
        "routa README (CLI): taken from the file layout, no doc page read",
        [("phodal/routa", "crates/routa-cli/src/commands/kanban.rs", r"pub async fn create_board")],
    ),
    # ---- shubhamsaboo/awesome-llm-apps
    (
        "al-legal-local",
        "how-to",
        "analyse an uploaded legal document with a local model and a vector database",
        "awesome-llm-apps README (local legal agent): taken from the file layout, no doc page read",
        [
            (
                "shubhamsaboo/awesome-llm-apps",
                "advanced_ai_agents/multi_agent_apps/agent_teams/ai_legal_agent_team/local_ai_legal_agent_team/local_legal_agent.py",
                r"def process_document",
            )
        ],
    ),
    # ---- d4vinci/scrapling (documentation)
    (
        "sc-doc-mcp",
        "config-docs",
        "how do I register the scraping server with an MCP client",
        "issue d4vinci/scrapling#50 (MCP server output)",
        [("d4vinci/scrapling", "docs/ai/mcp-server.md", r"(?i)mcp")],
    ),
    # ---- top-up from users' issues: the topic and the failure are the issue's, the wording is ours
    (
        "pi-truncate-tail",
        "how-to",
        "keep the end of a command's output when its last line is far too long for the limit",
        "issue earendil-works/pi#12062 (bash tool loses all output when the tail is one over-long line)",
        [
            ("earendil-works/pi", "packages/coding-agent/src/core/tools/truncate.ts", r"export function truncateTail"),
        ],
    ),
    (
        "pi-retry-dropped",
        "how-to",
        "retry a model request when the provider closes the connection mid-request",
        "issue earendil-works/pi#12064 (Retry 'Connection closed.' provider errors)",
        [
            ("earendil-works/pi", "packages/ai/src/utils/retry.ts", r"export function isRetryableAssistantError"),
        ],
    ),
    (
        "pi-exec-killed",
        "how-to",
        "report a failing exit code when a command an extension runs is killed by a timeout",
        "issue earendil-works/pi#12088 (pi.exec reports code 0 when the command is killed by a signal or times out)",
        [
            ("earendil-works/pi", "packages/coding-agent/src/core/exec.ts", r"killed = true"),
        ],
    ),
    (
        "sc-follow-credentials",
        "how-to",
        "follow a link from a response without sending its credentials to a different site",
        "issue d4vinci/scrapling#558 (Response.follow() inherits credentials when following links to a different origin)",
        [
            ("d4vinci/scrapling", "scrapling/engines/toolbelt/custom.py", r"def follow\("),
        ],
    ),
    (
        "sc-relative-link",
        "how-to",
        "turn a relative link on a page into an absolute address",
        "issue d4vinci/scrapling#563 (<base href> ignored when resolving relative URLs)",
        [
            ("d4vinci/scrapling", "scrapling/parser.py", r"def urljoin\(self, relative_url"),
        ],
    ),
    (
        "sc-cookie-string",
        "how-to",
        "turn a cookie string copied from a browser into name and value pairs",
        "issue d4vinci/scrapling#540 (Cookie strings with spaces or quotes in a value silently lose cookies)",
        [
            ("d4vinci/scrapling", "scrapling/core/utils/_shell.py", r"def _CookieParser"),
        ],
    ),
    (
        "df-doctor-keys",
        "how-to",
        "check that the setup is ready, with a working API key for every configured model",
        "issue bytedance/deer-flow#8182 (make doctor reports Ready when a model key is still a placeholder)",
        [
            ("bytedance/deer-flow", "scripts/doctor.py", r"<your-key>"),
        ],
    ),
    (
        "sk-ps1-new-feature",
        "how-to",
        "create the next numbered feature branch and its spec folder with a PowerShell script",
        "issue github/spec-kit#5398 (create-new-feature.ps1 fails in a project whose path contains square brackets)",
        [
            ("github/spec-kit", "scripts/powershell/create-new-feature.ps1", r"function Get-HighestNumberFromSpecs"),
        ],
    ),
    (
        "sk-remove-extension-skills",
        "how-to",
        "remove the skills an extension installed without deleting the user's own skills",
        "issue github/spec-kit#5381 (Removing supplemental extension skills deletes unrelated user files)",
        [
            ("github/spec-kit", "src/specify_cli/extensions/__init__.py", r"shutil\.rmtree\(skill_subdir\)"),
        ],
    ),
    (
        "dg-bedrock-models",
        "how-to",
        "which Claude models can I choose when I use AWS Bedrock",
        "issue dograh-hq/dograh#964 (AWS Bedrock model list offers Claude Sonnet 4, which Bedrock has already retired)",
        [
            (
                "dograh-hq/dograh",
                "api/services/configuration/registry.py",
                r"us\.anthropic\.claude-sonnet-4-20250514-v1:0",
            ),
        ],
    ),
    (
        "ta-global-news",
        "how-to",
        "fetch market-wide news instead of news about a single company",
        "issue tauricresearch/tradingagents#1678 (Global news returns an unrelated ticker's company news instead of macro news)",
        [
            (
                "tauricresearch/tradingagents",
                "tradingagents/dataflows/vendors/yahoo/news.py",
                r"def get_global_news_yfinance",
            ),
        ],
    ),
    (
        "ua-dockerfile",
        "how-to",
        "read the base image and the build stages from a Dockerfile",
        "issue egonex-ai/understand-anything#730 (Dockerfile parser reads FROM --platform=... as the image and stage name)",
        [
            (
                "egonex-ai/understand-anything",
                "understand-anything-plugin/packages/core/src/plugins/parsers/dockerfile-parser.ts",
                r"export class DockerfileParser",
            ),
        ],
    ),
    (
        "cm-proxy-address",
        "config-docs",
        "what address does the local proxy listen on by default and how do I change it",
        "issue juliusbrussee/caveman#1523 (Default proxy port 8787 is also wrangler dev's default)",
        [
            ("juliusbrussee/caveman", "docs/technical/cli-reference.md", r"Default address is `127\.0\.0\.1:8787`"),
            ("juliusbrussee/caveman", "docs/technical/configuration.md", r"listen: 127\.0\.0\.1:8787"),
        ],
    ),
    (
        "ag-github-links",
        "how-to",
        "read a GitHub file, folder or release link",
        "issue panniantong/agent-reach#930 (read: github.com file / tree / release links fail with BAD_INPUT instead of falling back to web)",
        [
            ("panniantong/agent-reach", "agent_reach/channels/github.py", r"class GitHubChannel\(Channel\)"),
        ],
    ),
    (
        "mp-whisper-subtitles",
        "how-to",
        "generate subtitles from the voice-over with whisper and write them to a subtitle file",
        "issue harry0703/moneyprinterturbo#1761 (Whisper sentence subtitles get zero timestamps when the script splits into more lines)",
        [
            ("harry0703/moneyprinterturbo", "app/services/subtitle.py", r"def create\("),
        ],
    ),
]


def _show(repo: str, path: str) -> str:
    clone = CLONES / f"{repo}.git"
    done = subprocess.run(
        ["git", "-C", str(clone), "show", f"HEAD:{path}"], capture_output=True, text=True, check=False, encoding="utf-8"
    )
    if done.returncode:
        raise SystemExit(f"{repo}: no file {path} at HEAD: {done.stderr.strip()}")
    return done.stdout


def _head(repo: str) -> str:
    clone = CLONES / f"{repo}.git"
    done = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def verify() -> dict[str, str]:
    """Every proof must match its file; returns the pinned commit of each repository used."""
    pins: dict[str, str] = {}
    for qid, _stratum, _text, _source, files in QUERIES:
        for repo, path, proof in files:
            pins.setdefault(repo, _head(repo))
            if not re.search(proof, _show(repo, path)):
                raise SystemExit(f"{qid}: the proof {proof!r} does not match {repo}/{path}")
    return pins


def kind_of(source: str) -> str:
    """How a question was found: a public `issue`, a `docs-index` page, or the file `layout` (no page was read)."""
    if source.startswith("issue "):
        return "issue"
    return "layout" if "taken from the file layout" in source else "docs-index"


def render_sources() -> str:
    """The provenance sidecar: query id -> its kind and its source text (the `# source:` comment, as data)."""
    entries = {qid: {"kind": kind_of(source), "source": source} for qid, _stratum, _text, source, _files in QUERIES}
    return json.dumps(entries, indent=2, ensure_ascii=False) + "\n"


def toml_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render(pins: dict[str, str]) -> str:
    lines = [
        "# Held-out queries, generated by eval/heldout_queries.py; edit that file, not this one. A DRAFT: nothing here",
        "# is judged yet, and the files a judge would add are not listed.",
        "# Pinned commits:",
        *(f"#   {repo}@{sha}" for repo, sha in sorted(pins.items())),
        "",
    ]
    for qid, stratum, text, source, files in QUERIES:
        lines += [
            f"# source: {source}",
            "[[queries]]",
            f"id = {toml_string(qid)}",
            f"stratum = {toml_string(stratum)}",
            f"query = {toml_string(text)}",
            "relevant = [" + ", ".join(toml_string(f"github.com/{repo}/{path}") for repo, path, _ in files) + "]",
            "",
        ]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    pins = verify()
    print(f"{len(QUERIES)} queries, every proof matches its file ({len(pins)} repositories)")
    if "--check" in argv:
        return 0
    text = render(pins)
    tomllib.loads(text)
    OUT.write_text(text, encoding="utf-8")
    SOURCES.write_text(render_sources(), encoding="utf-8")
    print(f"wrote {OUT} and {SOURCES}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
