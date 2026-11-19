"""Builds the bake-off gate queries (eval/bakeoff_gate.toml), the no-answer set (eval/bakeoff_noanswer.toml) and the
The training set (eval/bakeoff_train.toml, eval/bakeoff_train_noanswer.toml), which shares no query with the gate.

Every relevant file carries a proof: a regex that must match that file's text in the bake-off export, so each label
was checked against the code it names. Identifier queries are also complete: their definition regex matches no
file outside the labels. The 20 seed queries join as they are; they were verified by reading
the repos (eval/seed_queries.toml). No-answer queries were checked to have no matching code in the export.

Usage: python3 -I eval/bakeoff_queries.py data/bakeoff/export/files.jsonl
"""

import json
import re
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent

MD = "github.com/microsoft/markitdown/packages/"
SH = "github.com/sherlock-project/sherlock/sherlock_project/"
CD = "github.com/chromedevtools/chrome-devtools-mcp/src/"
CR = "github.com/schollz/croc/src/"
SC = "github.com/genymobile/scrcpy/"
SCJ = SC + "server/src/main/java/com/genymobile/scrcpy/"
FM = "github.com/fmtlib/fmt/include/fmt/"
CT = "github.com/apple/container/Sources/"
LS = "github.com/localsend/localsend/"
SY = "github.com/openai/symphony/elixir/lib/symphony_elixir/"
KY = "github.com/sindresorhus/ky/source/"
ID = "github.com/pallets/itsdangerous/src/itsdangerous/"
WD = "github.com/burntsushi/walkdir/src/"

ESCAPE = r"\\x1b\[|\\033\[|\\u001b\["
COLOUR = [
    (FM + "color.h", r"text_style"),
    (SH + "notify.py", r"colorama"),
    (CR + "logger/logger.go", ESCAPE),
    (CR + "termui/termui.go", ESCAPE),
]

# (id, stratum, query, [(relevant file, proof regex), ...])
QUERIES: list[tuple[str, str, str, list[tuple[str, str]]]] = [
    # markitdown
    (
        "markitdown-pptx-notes",
        "how-to",
        "convert a PowerPoint deck to markdown and keep the speaker notes",
        [(MD + "markitdown/src/markitdown/converters/_pptx_converter.py", r"has_notes_slide")],
    ),
    (
        "markitdown-detect-type",
        "how-to",
        "guess a file's type from its bytes before choosing a converter",
        [(MD + "markitdown/src/markitdown/_markitdown.py", r"magika")],
    ),
    (
        "markitdown-xlsx",
        "how-to",
        "turn every sheet of an Excel workbook into a markdown table",
        [(MD + "markitdown/src/markitdown/converters/_xlsx_converter.py", r"sheet")],
    ),
    (
        "markitdown-omml",
        "how-to",
        "convert the math equations in a Word document to LaTeX",
        [(MD + "markitdown/src/markitdown/converter_utils/docx/math/omml.py", r"oMath")],
    ),
    (
        "markitdown-plugins",
        "how-to",
        "load third-party converters from installed plugins, only once",
        [(MD + "markitdown/src/markitdown/_markitdown.py", r"def _load_plugins")],
    ),
    (
        "markitdown-cli",
        "how-to",
        "a command-line tool that converts a file, or standard input when no file is given",
        [(MD + "markitdown/src/markitdown/__main__.py", r"reads from stdin")],
    ),
    (
        "markitdown-zip",
        "how-to",
        "convert every file inside a zip archive to markdown",
        [(MD + "markitdown/src/markitdown/converters/_zip_converter.py", r"zipfile")],
    ),
    (
        "markitdown-ocr",
        "how-to",
        "extract text from scanned PDF pages with OCR during conversion",
        [
            (MD + "markitdown-ocr/src/markitdown_ocr/_pdf_converter_with_ocr.py", r"class PdfConverterWithOCR"),
            (MD + "markitdown-ocr/src/markitdown_ocr/_ocr_service.py", r"class OCRResult"),
        ],
    ),
    (
        "markitdown-mcp",
        "how-to",
        "an MCP tool that converts a URI to markdown",
        [(MD + "markitdown-mcp/src/markitdown_mcp/__main__.py", r"async def convert_to_markdown")],
    ),
    (
        "markitdown-youtube",
        "how-to",
        "fetch the transcript of a YouTube video and put it in the markdown",
        [(MD + "markitdown/src/markitdown/converters/_youtube_converter.py", r"transcript")],
    ),
    (
        "markitdown-converter-base",
        "identifier",
        "DocumentConverter base class with accepts and convert methods",
        [(MD + "markitdown/src/markitdown/_base_converter.py", r"class DocumentConverter:")],
    ),
    # sherlock
    (
        "sherlock-claimed",
        "how-to",
        "decide whether a username is taken on a site from the HTTP status code or an error message in the page",
        [(SH + "sherlock.py", r"errorType|error_type")],
    ),
    (
        "sherlock-response-time",
        "how-to",
        "record how long each HTTP request took with a session hook",
        [(SH + "sherlock.py", r"def response_time")],
    ),
    (
        "sherlock-sites",
        "how-to",
        "load the list of supported websites from a local JSON file or a remote URL",
        [(SH + "sites.py", r"json")],
    ),
    (
        "sherlock-variants",
        "how-to",
        "expand one username pattern into several candidate usernames",
        [(SH + "sherlock.py", r"def multiple_usernames")],
    ),
    (
        "sherlock-print",
        "how-to",
        "print each site's result in colour as soon as it has been checked",
        [(SH + "notify.py", r"class QueryNotifyPrint")],
    ),
    # chrome-devtools-mcp
    (
        "cdm-screenshot",
        "how-to",
        "take a screenshot of the whole page or of one element",
        [(CD + "tools/screenshot.ts", r"screenshot")],
    ),
    (
        "cdm-network",
        "how-to",
        "list the network requests a page made, with their status codes",
        [(CD + "tools/network.ts", r"[Rr]equest")],
    ),
    (
        "cdm-console",
        "how-to",
        "read the console messages the page logged",
        [(CD + "tools/console.ts", r"console"), (CD + "formatters/ConsoleFormatter.ts", r"Console")],
    ),
    (
        "cdm-trace",
        "how-to",
        "record a performance trace and report the page's load metrics",
        [(CD + "tools/performance.ts", r"[Tt]race"), (CD + "processors/PerformanceTrace.ts", r"[Tt]race")],
    ),
    (
        "cdm-heap",
        "how-to",
        "take a heap snapshot and summarise what uses the memory",
        [
            (CD + "tools/memory.ts", r"[Hh]eap"),
            (CD + "processors/HeapSnapshotManager.ts", r"class HeapSnapshotManager"),
        ],
    ),
    (
        "cdm-lighthouse",
        "how-to",
        "run a Lighthouse audit on the current page",
        [(CD + "tools/lighthouse.ts", r"[Ll]ighthouse")],
    ),
    (
        "cdm-emulate",
        "how-to",
        "emulate a slow network connection or a throttled CPU",
        [(CD + "tools/emulation.ts", r"[Tt]hrottl|[Nn]etwork")],
    ),
    (
        "cdm-a11y-snapshot",
        "how-to",
        "a text snapshot of the page's accessibility tree with an id for every element",
        [(CD + "TextSnapshot.ts", r"TextSnapshot"), (CD + "tools/snapshot.ts", r"snapshot")],
    ),
    (
        "cdm-telemetry",
        "how-to",
        "send anonymous usage metrics from a separate watchdog process",
        [
            (CD + "telemetry/ClearcutLogger.ts", r"class ClearcutLogger"),
            (CD + "telemetry/watchdog/ClearcutSender.ts", r"class ClearcutSender"),
        ],
    ),
    ("cdm-input", "how-to", "click, type into and drag elements on the page", [(CD + "tools/input.ts", r"click")]),
    # croc
    (
        "croc-pake",
        "how-to",
        "agree on an encryption key from a short code phrase shared by sender and receiver",
        [(CR + "croc/croc.go", r"pake"), (CR + "pakekey/pakekey.go", r"[Pp]ake")],
    ),
    (
        "croc-encrypt",
        "how-to",
        "encrypt and decrypt every transferred chunk with a symmetric key",
        [(CR + "crypt/crypt.go", r"func Encrypt")],
    ),
    ("croc-compress", "how-to", "compress file data before sending it", [(CR + "compress/compress.go", r"flate|gzip")]),
    (
        "croc-code-phrase",
        "how-to",
        "generate a random code phrase from a word list",
        [(CR + "codephrase/codephrase.go", r"func ")],
    ),
    (
        "croc-relay",
        "how-to",
        "a relay server that pairs two clients and forwards their traffic",
        [(CR + "tcp/tcp.go", r"[Rr]elay")],
    ),
    (
        "croc-resume",
        "how-to",
        "resume an interrupted transfer by sending only the missing chunks",
        [(CR + "croc/chunk_queue.go", r"[Cc]hunk")],
    ),
    (
        "croc-lan-relay",
        "how-to",
        "find a relay on the local network with multicast peer discovery",
        [(CR + "croc/croc.go", r"peerdiscovery")],
    ),
    (
        "croc-ssh",
        "how-to",
        "share a terminal session over SSH through the transfer channel",
        [(CR + "sshshare/host.go", r"[Ss]sh"), (CR + "sshshare/protocol.go", r"[Pp]ake|[Ss]sh")],
    ),
    (
        "croc-cli",
        "config-docs",
        "command-line flags for the relay address, the ports and the code phrase",
        [(CR + "cli/cli.go", r"relay")],
    ),
    # scrcpy
    (
        "scrcpy-decode",
        "how-to",
        "decode the H.264 video stream with FFmpeg into frames",
        [(SC + "app/src/decoder.c", r"avcodec_send_packet")],
    ),
    (
        "scrcpy-tunnel",
        "how-to",
        "open an adb reverse or forward tunnel to talk to the device",
        [(SC + "app/src/adb/adb_tunnel.c", r"reverse|forward")],
    ),
    (
        "scrcpy-record",
        "how-to",
        "record the mirrored screen to an MP4 or MKV file",
        [(SC + "app/src/recorder.c", r"av_interleaved_write_frame")],
    ),
    (
        "scrcpy-clipboard",
        "how-to",
        "keep the computer's clipboard and the device's clipboard in sync",
        [(SC + "app/src/input_manager.c", r"clipboard"), (SCJ + "control/Controller.java", r"[Cc]lipboard")],
    ),
    (
        "scrcpy-hid-keyboard",
        "how-to",
        "simulate a physical keyboard over USB HID",
        [(SC + "app/src/hid/hid_keyboard.c", r"hid_keyboard"), (SC + "app/src/usb/keyboard_aoa.c", r"aoa|AOA")],
    ),
    ("scrcpy-fps", "how-to", "count and log frames per second", [(SC + "app/src/fps_counter.c", r"fps")]),
    (
        "scrcpy-encode",
        "how-to",
        "capture the Android screen and encode it with MediaCodec on the device",
        [(SCJ + "video/SurfaceEncoder.java", r"MediaCodec")],
    ),
    (
        "scrcpy-audio",
        "how-to",
        "play the device's audio with low latency and keep the buffer level steady",
        [(SC + "app/src/audio_player.c", r"audio"), (SC + "app/src/audio_regulator.c", r"regulat")],
    ),
    (
        "scrcpy-cli",
        "config-docs",
        "command-line options for the bit rate, the maximum size and recording",
        [(SC + "app/src/cli.c", r"bit-rate|max-size")],
    ),
    # fmt
    ("fmt-compile", "how-to", "check and compile format strings at compile time", [(FM + "compile.h", r"FMT_COMPILE")]),
    ("fmt-ranges", "how-to", "format containers, tuples and other ranges", [(FM + "ranges.h", r"range_formatter")]),
    ("fmt-chrono", "how-to", "format dates, times and durations", [(FM + "chrono.h", r"chrono")]),
    ("fmt-printf", "how-to", "printf-style formatting with positional arguments", [(FM + "printf.h", r"printf")]),
    (
        "fmt-file",
        "how-to",
        "write formatted output straight to a file with buffering",
        [(FM + "os.h", r"ostream|buffered_file|output_file")],
    ),
    (
        "fmt-dynamic-args",
        "how-to",
        "build the list of format arguments at run time",
        [(FM + "args.h", r"dynamic_format_arg_store")],
    ),
    (
        "fmt-format-to",
        "identifier",
        "format_to that writes formatted output through an output iterator",
        [(FM + "core.h", r"FMT_INLINE auto format_to\(OutputIt&& out")],
    ),
    # apple/container
    (
        "container-pull",
        "how-to",
        "pull an image from a registry",
        [
            (CT + "ContainerCommands/Image/ImagePull.swift", r"[Pp]ull"),
            (CT + "Services/ContainerAPIService/Client/ClientImage.swift", r"pull"),
        ],
    ),
    (
        "container-network",
        "how-to",
        "create a virtual network for containers with vmnet",
        [(CT + "Services/NetworkVmnet/Server/ReservedVmnetNetwork.swift", r"vmnet")],
    ),
    (
        "container-dns",
        "how-to",
        "a DNS server that answers with the addresses of local containers",
        [
            (CT + "DNSServer/DNSServer.swift", r"DNSServer"),
            (CT + "DNSServer/Handlers/HostTableResolver.swift", r"Host"),
        ],
    ),
    (
        "container-run",
        "how-to",
        "run a container from an image with published ports and mounted volumes",
        [(CT + "ContainerCommands/Container/ContainerRun.swift", r"[Rr]un")],
    ),
    (
        "container-logs",
        "how-to",
        "stream a container's logs and follow new output",
        [(CT + "ContainerCommands/Container/ContainerLogs.swift", r"[Ll]og")],
    ),
    (
        "container-exec",
        "how-to",
        "run a command inside a running container",
        [(CT + "ContainerCommands/Container/ContainerExec.swift", r"[Ee]xec")],
    ),
    (
        "container-volume",
        "how-to",
        "create a named volume for container data",
        [(CT + "ContainerCommands/Volume/VolumeCreate.swift", r"[Vv]olume")],
    ),
    (
        "container-stats",
        "how-to",
        "show live CPU and memory usage of running containers",
        [(CT + "ContainerCommands/Container/ContainerStats.swift", r"[Ss]tats")],
    ),
    # localsend
    (
        "localsend-discovery",
        "how-to",
        "announce this device and find others on the local network with multicast",
        [
            (LS + "packages/core/src/discovery/mod.rs", r"[Mm]ulticast"),
            (LS + "packages/core/src/multicast/mod.rs", r"[Mm]ulticast"),
        ],
    ),
    (
        "localsend-cert",
        "how-to",
        "generate a self-signed TLS certificate for the device",
        [(LS + "packages/core/src/crypto/cert.rs", r"[Cc]ert")],
    ),
    (
        "localsend-server-isolate",
        "how-to",
        "run the file-receiving HTTP server in a background isolate",
        [(LS + "packages/localsend_isolates/lib/src/isolate/child/server_isolate.dart", r"[Ss]erver")],
    ),
    (
        "localsend-accept",
        "how-to",
        "let the user accept or decline an incoming file transfer",
        [
            (LS + "app/lib/provider/network/server/controller/receive_controller.dart", r"accept|decline"),
            (LS + "packages/core/src/http/server/mod.rs", r"accept|decline"),
        ],
    ),
    # symphony
    (
        "symphony-orchestrator",
        "how-to",
        "a long-running process that schedules agent runs and retries failed ones",
        [(SY + "orchestrator.ex", r"GenServer")],
    ),
    (
        "symphony-github",
        "how-to",
        "read and update GitHub issues through the API",
        [(SY + "github/client.ex", r"[Gg]it[Hh]ub|github")],
    ),
    ("symphony-linear", "how-to", "an adapter for Linear issues", [(SY + "linear/adapter.ex", r"defmodule")]),
    (
        "symphony-agent-runner",
        "how-to",
        "run one coding agent for a task under a supervisor",
        [(SY + "agent_runner.ex", r"defmodule"), (SY + "agent_runtime_supervisor.ex", r"[Ss]upervisor")],
    ),
    (
        "symphony-config-schema",
        "config-docs",
        "validate the service configuration against a schema",
        [(SY + "config/schema.ex", r"[Ss]chema")],
    ),
    (
        "symphony-codex",
        "how-to",
        "start the Codex app server and talk to it",
        [(SY + "codex/app_server.ex", r"defmodule")],
    ),
    (
        "symphony-dashboard",
        "how-to",
        "show the status of the running agents in a dashboard",
        [(SY + "status_dashboard.ex", r"GenServer|defmodule")],
    ),
    # across repos
    (
        "cross-backoff",
        "cross-repo",
        "retry a failed operation with exponential backoff",
        [
            (KY + "utils/normalize.ts", r"\*\*"),
            (KY + "core/Ky.ts", r"calculateDelay"),
            (SY + "orchestrator.ex", r"backoff"),
        ],
    ),
    (
        "cross-cli-args",
        "cross-repo",
        "parse command-line arguments",
        [
            (SH + "sherlock.py", r"ArgumentParser"),
            (MD + "markitdown/src/markitdown/__main__.py", r"ArgumentParser"),
            (CR + "cli/cli.go", r"cli\."),
            (SC + "app/src/cli.c", r"getopt"),
            (SY + "cli.ex", r"OptionParser"),
        ],
    ),
    (
        "cross-lan-discovery",
        "cross-repo",
        "discover other devices on the local network",
        [(LS + "packages/core/src/discovery/mod.rs", r"[Mm]ulticast"), (CR + "croc/croc.go", r"peerdiscovery")],
    ),
    (
        "cross-walk-dir",
        "cross-repo",
        "walk a directory tree to collect the files in it",
        [(WD + "lib.rs", r"WalkDir"), (CR + "croc/croc.go", r"filepath\.Walk")],
    ),
    (
        "cross-compress",
        "cross-repo",
        "compress a payload with zlib or deflate",
        [(ID + "url_safe.py", r"zlib"), (CR + "compress/compress.go", r"flate")],
    ),
    (
        "cross-timeout",
        "cross-repo",
        "give up on a network request after a timeout",
        [(KY + "utils/timeout.ts", r"TimeoutError"), (SH + "sherlock.py", r"timeout")],
    ),
    (
        "cross-mcp-server",
        "cross-repo",
        "an MCP server that exposes tools to AI agents",
        [
            (CD + "index.ts", r"McpServer|registerTool|server\.tool"),
            (MD + "markitdown-mcp/src/markitdown_mcp/__main__.py", r"mcp|MCP"),
        ],
    ),
    ("cross-colour", "cross-repo", "print coloured text in the terminal", COLOUR),
    # identifier lookups, complete by grep: the definition regex matches no other file in the export
    ("id-ky-httperror", "identifier", "HTTPError", [(KY + "errors/HTTPError.ts", r"export class HTTPError\b")]),
    (
        "id-itsdangerous-timed",
        "identifier",
        "URLSafeTimedSerializer",
        [(ID + "url_safe.py", r"class URLSafeTimedSerializer\(")],
    ),
    (
        "id-walkdir-filter-entry",
        "identifier",
        "where is the FilterEntry iterator defined",
        [(WD + "lib.rs", r"pub struct FilterEntry<")],
    ),
    (
        "id-markitdown-stream-info",
        "identifier",
        "StreamInfo",
        [(MD + "markitdown/src/markitdown/_stream_info.py", r"class StreamInfo:")],
    ),
    ("id-sherlock-query-status", "identifier", "QueryStatus enum", [(SH + "result.py", r"class QueryStatus\(Enum\)")]),
    ("id-cdm-mcp-context", "identifier", "McpContext", [(CD + "McpContext.ts", r"export class McpContext\b")]),
    ("id-scrcpy-screen", "identifier", "struct sc_screen", [(SC + "app/src/screen.h", r"struct sc_screen \{")]),
    (
        "id-fmt-memory-buffer",
        "identifier",
        "basic_memory_buffer",
        [(FM + "format.h", r"class basic_memory_buffer : public")],
    ),
    (
        "id-container-configuration",
        "identifier",
        "ContainerConfiguration struct",
        [(CT + "ContainerResource/Container/ContainerConfiguration.swift", r"public struct ContainerConfiguration:")],
    ),
    (
        "id-localsend-receive-controller",
        "identifier",
        "ReceiveController",
        [(LS + "app/lib/provider/network/server/controller/receive_controller.dart", r"class ReceiveController \{")],
    ),
    (
        "id-symphony-workspace",
        "identifier",
        "SymphonyElixir.Workspace module",
        [(SY + "workspace.ex", r"defmodule SymphonyElixir\.Workspace do")],
    ),
    (
        "id-croc-client-send",
        "identifier",
        "func (c *Client) Send",
        [(CR + "croc/croc.go", r"func \(c \*Client\) Send\(")],
    ),
    # docs and config
    (
        "docs-ky-retry",
        "config-docs",
        "documentation of the retry option: its limit, methods and status codes",
        [("github.com/sindresorhus/ky/readme.md", r"statusCodes")],
    ),
    (
        "docs-markitdown-extras",
        "config-docs",
        "install only the optional dependencies for some file formats",
        [("github.com/microsoft/markitdown/README.md", r"markitdown\[all\]")],
    ),
    (
        "docs-markitdown-mcp",
        "config-docs",
        "run the MarkItDown MCP server with Docker",
        [(MD + "markitdown-mcp/README.md", r"[Dd]ocker")],
    ),
    (
        "docs-scrcpy-wireless",
        "config-docs",
        "connect to an Android device wirelessly over TCP/IP",
        [(SC + "doc/connection.md", r"tcpip")],
    ),
    ("docs-scrcpy-build", "config-docs", "build scrcpy from source", [(SC + "doc/build.md", r"meson")]),
    (
        "docs-container-dns",
        "config-docs",
        "documentation of how container hostnames are resolved by DNS",
        [("github.com/apple/container/docs/architecture/dns.md", r"DNS")],
    ),
    (
        "docs-container-build",
        "config-docs",
        "build the container tool from source with Xcode",
        [("github.com/apple/container/BUILDING.md", r"[Xx]code")],
    ),
    (
        "docs-croc-relay",
        "config-docs",
        "run your own croc relay server",
        [("github.com/schollz/croc/README.md", r"croc relay")],
    ),
    (
        "docs-cdm-client-config",
        "config-docs",
        "add the server to an MCP client's configuration file",
        [
            ("github.com/chromedevtools/chrome-devtools-mcp/README.md", r"mcpServers"),
            ("github.com/chromedevtools/chrome-devtools-mcp/docs/client-configurations.md", r"mcpServers"),
        ],
    ),
    (
        "docs-fmt-syntax",
        "config-docs",
        "the format specification mini-language: fill, align, width and precision",
        [("github.com/fmtlib/fmt/doc/syntax.md", r"precision")],
    ),
    (
        "docs-symphony-front-matter",
        "config-docs",
        "the schema of the workflow file's front matter",
        [("github.com/openai/symphony/SPEC.md", r"Front Matter Schema")],
    ),
    (
        "docs-localsend-contributing",
        "config-docs",
        "set up the Flutter development environment to contribute",
        [("github.com/localsend/localsend/CONTRIBUTING.md", r"[Ff]lutter")],
    ),
    (
        "docs-sherlock-install",
        "config-docs",
        "install sherlock and run it from the command line",
        [("github.com/sherlock-project/sherlock/docs/README.md", r"pipx|pip install")],
    ),
    # Turkish versions of queries above (same labels)
    ("tr-hmac", "turkish", "bir değeri HMAC ile imzala ve imzayı doğrula", [(ID + "signer.py", r"hmac")]),
    (
        "tr-backoff",
        "turkish",
        "başarısız bir isteği üstel geri çekilmeyle yeniden dene",
        [(KY + "utils/normalize.ts", r"\*\*"), (KY + "core/Ky.ts", r"calculateDelay")],
    ),
    (
        "tr-walk-depth",
        "turkish",
        "bir dizin ağacını en az ve en çok derinlikle özyinelemeli olarak gez",
        [(WD + "lib.rs", r"max_depth")],
    ),
    (
        "tr-pptx-notes",
        "turkish",
        "bir PowerPoint sunumunu markdown'a çevir ve konuşmacı notlarını koru",
        [(MD + "markitdown/src/markitdown/converters/_pptx_converter.py", r"has_notes_slide")],
    ),
    (
        "tr-screenshot",
        "turkish",
        "sayfanın ya da tek bir öğenin ekran görüntüsünü al",
        [(CD + "tools/screenshot.ts", r"screenshot")],
    ),
    (
        "tr-croc-encrypt",
        "turkish",
        "aktarılan her parçayı simetrik bir anahtarla şifrele ve çöz",
        [(CR + "crypt/crypt.go", r"func Encrypt")],
    ),
    (
        "tr-scrcpy-record",
        "turkish",
        "yansıtılan ekranı bir MP4 dosyasına kaydet",
        [(SC + "app/src/recorder.c", r"av_interleaved_write_frame")],
    ),
    ("tr-colour", "turkish", "terminale renkli metin yazdır", COLOUR),
    (
        "tr-localsend-discovery",
        "turkish",
        "yerel ağdaki diğer cihazları multicast ile bul",
        [(LS + "packages/core/src/discovery/mod.rs", r"[Mm]ulticast")],
    ),
    (
        "tr-container-pull",
        "turkish",
        "bir kayıt defterinden imaj çek",
        [(CT + "ContainerCommands/Image/ImagePull.swift", r"[Pp]ull")],
    ),
]

# Checked on 2026-10-29: the topic's key terms match nothing in the export.
NO_ANSWER: list[tuple[str, str, str]] = [
    ("none-cnn", "train a convolutional neural network on images", r"Conv2d|convolution"),
    ("none-raytrace", "render a 3D scene with ray tracing", r"ray tracing|raytrac"),
    ("none-apns", "send push notifications to iPhones through APNs", r"APNs|apns"),
    ("none-solidity", "deploy a smart contract written in Solidity", r"solidity|smart contract"),
    ("none-query-planner", "build a cost-based SQL query planner", r"query planner"),
    ("none-quaternion", "rotate a 3D camera with quaternions", r"quaternion"),
    ("none-gc", "a mark-and-sweep garbage collector", r"garbage collector|mark and sweep"),
]


# The training set (eval/bakeoff_train.toml): the same corpus, strata and proofs as the gate, with other
# intents, so ranking weights can be fit on it and the gate stays untouched. Written 2026-10-29.
CTR = "github.com/apple/container/"
CRR = "github.com/schollz/croc/"
CDR = "github.com/chromedevtools/chrome-devtools-mcp/"
FMR = "github.com/fmtlib/fmt/"
IDR = "github.com/pallets/itsdangerous/"
SHR = "github.com/sherlock-project/sherlock/"
WDR = "github.com/burntsushi/walkdir/"
SYR = "github.com/openai/symphony/elixir/lib/"
LSC = LS + "packages/core/src/"
MDC = MD + "markitdown/src/markitdown/converters/"
CTA = CT + "Services/ContainerAPIService/"

TRAIN: list[tuple[str, str, str, list[tuple[str, str]]]] = [
    # container
    (
        "t-container-mac",
        "how-to",
        "check that a MAC address is written as six hex pairs before using it",
        [(CTA + "Client/Utility.swift", r"validMACAddress")],
    ),
    (
        "t-container-kernel-digest",
        "how-to",
        "reject a downloaded kernel archive whose sha256 digest does not match",
        [(CTA + "Server/Kernel/KernelService.swift", r"kernel archive digest mismatch")],
    ),
    (
        "t-container-build-confine",
        "how-to",
        "stop files sent from the build context from escaping it through symlinks",
        [(CT + "ContainerBuild/BuildFSSync.swift", r"pathIsNotChild")],
    ),
    (
        "t-container-kubeconfig",
        "how-to",
        "merge a new cluster's credentials into the user's existing kubeconfig",
        [(CT + "ContainerCluster/Support/ClusterHelper+Kubeconfig.swift", r"static func mergeConfig")],
    ),
    (
        "t-container-plugins",
        "how-to",
        "discover CLI plugins in several directories where an earlier one shadows later ones",
        [(CT + "ContainerPlugin/PluginLoader.swift", r"shadowed plugins")],
    ),
    (
        "t-container-config-layers",
        "config-docs",
        "layer the user and system TOML configuration files so the first match wins",
        [(CT + "ContainerPersistence/ConfigurationLoader.swift", r"first-match-wins")],
    ),
    (
        "t-container-volume-usage",
        "how-to",
        "add up how much disk space the container volumes use",
        [(CTA + "Server/Volumes/VolumesService.swift", r"calculateDiskUsage")],
    ),
    (
        "t-container-memory-bytes",
        "how-to",
        "parse a memory size such as 4g into a number of bytes",
        [(CTA + "Client/Parser.swift", r"memoryStringAsBytes")],
    ),
    (
        "t-container-archive",
        "how-to",
        "pack a directory into a gzipped tar archive and return its SHA-256",
        [(CTA + "Client/Archiver.swift", r"filter: \.gzip")],
    ),
    (
        "t-container-snapshot-gc",
        "how-to",
        "delete unpacked image snapshots that no remaining image needs",
        [(CT + "Services/ContainerImagesService/Server/SnapshotStore.swift", r"keepingSnapshotsFor")],
    ),
    (
        "t-container-node-ready",
        "how-to",
        "poll a cluster node with a probe until it is ready or a timeout passes",
        [(CT + "ContainerCluster/Provisioners/LinuxNodeProvisioner.swift", r"Waiting for node to become ready")],
    ),
    (
        "t-container-progressbar",
        "identifier",
        "ProgressBar class",
        [(CT + "TerminalProgress/ProgressBar.swift", r"final class ProgressBar")],
    ),
    # scrcpy
    (
        "t-scrcpy-camera",
        "how-to",
        "mirror one of the device's cameras instead of its screen",
        [(SCJ + "video/CameraCapture.java", r"android\.hardware\.camera2")],
    ),
    (
        "t-scrcpy-uhid",
        "how-to",
        "create a virtual HID input device on Android through /dev/uhid",
        [(SCJ + "control/UhidManager.java", r"/dev/uhid")],
    ),
    (
        "t-scrcpy-show-touches",
        "how-to",
        "turn show touches back off on exit if it was off before mirroring",
        [(SCJ + "CleanUp.java", r"show_touches")],
    ),
    (
        "t-scrcpy-v4l2",
        "how-to",
        "write the mirrored video to a V4L2 loopback device on Linux",
        [(SC + "app/src/v4l2_sink.c", r"sc_v4l2_sink")],
    ),
    (
        "t-scrcpy-control-serialize",
        "how-to",
        "serialize an injected key or touch event into the binary control protocol",
        [(SC + "app/src/control_msg.c", r"sc_control_msg_serialize")],
    ),
    (
        "t-scrcpy-workarounds",
        "how-to",
        "work around device-specific Android framework bugs when the server starts",
        [(SCJ + "Workarounds.java", r"fillAppInfo")],
    ),
    (
        "t-scrcpy-shortcuts",
        "config-docs",
        "keyboard shortcuts to rotate, flip or pause the mirrored display",
        [(SC + "doc/shortcuts.md", r"Rotate display left")],
    ),
    (
        "t-scrcpy-gamepad-doc",
        "config-docs",
        "the gamepad input modes and how to choose one",
        [(SC + "doc/gamepad.md", r"--gamepad=")],
    ),
    (
        "t-scrcpy-otg",
        "config-docs",
        "use scrcpy as a physical USB keyboard and mouse for the device (OTG mode)",
        [(SC + "doc/otg.md", r"# OTG")],
    ),
    (
        "t-scrcpy-virtual-display",
        "how-to",
        "mirror a new virtual display instead of the device's main screen",
        [(SCJ + "video/NewDisplayCapture.java", r"android\.hardware\.display\.VirtualDisplay")],
    ),
    (
        "t-scrcpy-gamepad-slots",
        "how-to",
        "track several gamepads at once, each with its own button state",
        [(SC + "app/src/hid/hid_gamepad.c", r"sc_hid_gamepad_slot")],
    ),
    (
        "t-scrcpy-affine",
        "identifier",
        "AffineMatrix class",
        [(SCJ + "util/AffineMatrix.java", r"public class AffineMatrix")],
    ),
    # localsend
    (
        "t-localsend-filename",
        "how-to",
        "make a received file name safe on Windows, avoiding reserved names like CON and NUL",
        [(LSC + "util/filename.rs", r"RESERVED_WINDOWS_NAMES")],
    ),
    (
        "t-localsend-pin",
        "how-to",
        "ask the sender for a PIN before accepting a WebRTC transfer",
        [(LSC + "webrtc/webrtc.rs", r"RTCPinMessage")],
    ),
    (
        "t-localsend-web-share",
        "how-to",
        "serve shared files on a web page that any browser can download from",
        [(LSC + "http/server/web.rs", r"DOWNLOAD_HTML")],
    ),
    (
        "t-localsend-ws-backpressure",
        "how-to",
        "drop messages to a slow websocket peer instead of blocking the sender",
        [(LS + "server/src/controller/ws_controller.rs", r"PEER_CHANNEL_CAPACITY")],
    ),
    (
        "t-localsend-timestamps",
        "how-to",
        "keep a received file's modified and accessed times",
        [(LSC + "http/server/common/save.rs", r"struct FileTimestamps")],
    ),
    (
        "t-localsend-stdin",
        "how-to",
        "send text piped through standard input from the command line",
        [(LS + "cli/src/app/sending.rs", r"MAX_STDIN_BYTES")],
    ),
    (
        "t-localsend-device-logs",
        "how-to",
        "remember discovered devices with a bounded log of discovery events",
        [(LSC + "discovery/store.rs", r"MAX_LOGS")],
    ),
    (
        "t-localsend-protocol-version",
        "how-to",
        "choose the protocol version when talking to another device over HTTP",
        [(LSC + "http/client/mod.rs", r"LsHttpClientVersion")],
    ),
    (
        "t-localsend-picker",
        "how-to",
        "pick files to send in an interactive terminal picker",
        [(LS + "cli/src/picker.rs", r"pub struct Picker")],
    ),
    (
        "t-localsend-client-v2",
        "identifier",
        "LsHttpClientV2",
        [(LSC + "http/client/v2.rs", r"pub struct LsHttpClientV2")],
    ),
    # croc
    (
        "t-croc-self-update",
        "how-to",
        "replace the running executable during a self-update, resolving symlinks first",
        [(CR + "cli/update.go", r"func runningExecutable")],
    ),
    (
        "t-croc-stored-key",
        "how-to",
        "generate a random key for a stored transfer that the receiver picks up later",
        [(CR + "storecrypto/storecrypto.go", r"generate stored-transfer key")],
    ),
    (
        "t-croc-manifest-limits",
        "how-to",
        "cap the number and size of the file entries a sender may announce",
        [(CR + "croc/file_manifest.go", r"fileInfoManifestLimits")],
    ),
    (
        "t-croc-derp-cache",
        "how-to",
        "cache the DERP relay map for an hour before revalidating it",
        [(CRR + "internal/tailcat/tailcat.go", r"derpMapCacheMaxAge")],
    ),
    (
        "t-croc-store-rate-limit",
        "how-to",
        "limit how many stored transfers one IP address can create in a time window",
        [(CR + "store/service.go", r"creationWindows\[ip\]")],
    ),
    (
        "t-croc-release-assets",
        "how-to",
        "check that every release asset and the checksum file exist before publishing",
        [(CRR + "packaging/release.py", r"def check_assets")],
    ),
    (
        "t-croc-web-relay",
        "how-to",
        "run a web relay so a browser can send and receive croc transfers",
        [(CR + "webrelay/webrelay.go", r"127\.0\.0\.1:9014")],
    ),
    (
        "t-croc-decompressed-cap",
        "how-to",
        "protect the browser client from chunks that decompress to too much data",
        [(CRR + "web/src/protocol/client.ts", r"MAX_DECOMPRESSED_CHUNK_SIZE")],
    ),
    ("t-croc-connblob", "identifier", "ConnBlob type", [(CRR + "internal/tailcat/tailcat.go", r"type ConnBlob")]),
    # chrome-devtools-mcp
    (
        "t-cdm-localhost",
        "how-to",
        "tell whether a URL points at the local machine, IPv4-mapped loopback included",
        [(CD + "utils/url.ts", r"IPV4_MAPPED_LOOPBACK_REGEX")],
    ),
    (
        "t-cdm-body-timeout",
        "how-to",
        "stop waiting for a network response body after a timeout",
        [(CD + "formatters/NetworkFormatter.ts", r"ResponseBodyTimeoutError")],
    ),
    (
        "t-cdm-latency-buckets",
        "how-to",
        "round tool latencies into buckets before reporting them as telemetry",
        [(CD + "telemetry/transformation.ts", r"bucketizeLatency")],
    ),
    (
        "t-cdm-pid-dir",
        "how-to",
        "write a daemon's pid file into a directory only the current user can open",
        [(CD + "daemon/daemon.ts", r"mode: 0o700")],
    ),
    (
        "t-cdm-trace-batches",
        "how-to",
        "parse a huge trace file in batches instead of decoding it all at once",
        [(CD + "processors/ChunkedTraceParser.ts", r"DEFAULT_MAX_BATCH_BYTES")],
    ),
    (
        "t-cdm-licences",
        "config-docs",
        "fail the bundle build when a dependency's licence is not on an allow list",
        [(CDR + "rollup.config.js", r"allowedLicenses")],
    ),
    (
        "t-cdm-stable-dom",
        "how-to",
        "wait until the DOM stops changing after an action before answering",
        [(CD + "utils/WaitForHelper.ts", r"stableDomFor")],
    ),
    (
        "t-cdm-promise-state",
        "how-to",
        "describe a JavaScript promise's state and result in readable text",
        [(CD + "formatters/RemoteObjectFormatter.ts", r"\[\[PromiseState\]\]")],
    ),
    (
        "t-cdm-select-page",
        "how-to",
        "list the open browser pages and select the one to work on",
        [(CD + "tools/pages.ts", r"export const selectPage")],
    ),
    (
        "t-cdm-browser-manager",
        "identifier",
        "BrowserManager class",
        [(CD + "BrowserManager.ts", r"export class BrowserManager")],
    ),
    # markitdown
    (
        "t-markitdown-rss",
        "how-to",
        "convert an RSS or Atom feed into markdown",
        [(MDC + "_rss_converter.py", r"class RssConverter")],
    ),
    (
        "t-markitdown-outlook",
        "how-to",
        "read the subject, sender and body of an Outlook .msg email",
        [(MDC + "_outlook_msg_converter.py", r"class OutlookMsgConverter")],
    ),
    (
        "t-markitdown-epub",
        "how-to",
        "turn an EPUB e-book into markdown",
        [(MDC + "_epub_converter.py", r"class EpubConverter")],
    ),
    (
        "t-markitdown-ipynb",
        "how-to",
        "convert the cells of a Jupyter notebook to markdown",
        [(MDC + "_ipynb_converter.py", r"class IpynbConverter")],
    ),
    (
        "t-markitdown-csv-escape",
        "how-to",
        "escape pipe characters when turning CSV rows into a markdown table",
        [(MDC + "_csv_converter.py", r"def _escape_table_cell")],
    ),
    (
        "t-markitdown-image-llm",
        "how-to",
        "ask an LLM to describe an image and put the description in the markdown",
        [(MDC + "_image_converter.py", r"_get_llm_description")],
    ),
    (
        "t-markitdown-file-uri",
        "how-to",
        "turn a file:// URI into a local path while refusing UNC and device paths",
        [(MD + "markitdown/src/markitdown/_uri_utils.py", r"_is_unc_or_device_path")],
    ),
    (
        "t-markitdown-pdf-tables",
        "how-to",
        "rebuild the tables on PDF pages as markdown tables",
        [(MDC + "_pdf_converter.py", r"def _to_markdown_table")],
    ),
    (
        "t-markitdown-conversion-exception",
        "identifier",
        "FileConversionException",
        [(MD + "markitdown/src/markitdown/_exceptions.py", r"class FileConversionException")],
    ),
    # symphony
    (
        "t-symphony-jira",
        "how-to",
        "fetch Jira issues in given states through the REST API",
        [(SY + "jira/client.ex", r"defmodule SymphonyElixir\.Jira\.Client")],
    ),
    (
        "t-symphony-specs",
        "how-to",
        "find public Elixir functions that have no @spec",
        [(SY + "specs_check.ex", r"def missing_public_specs")],
    ),
    (
        "t-symphony-workflow-poll",
        "how-to",
        "poll the workflow file every second and reload it when it changes",
        [(SY + "workflow_store.ex", r"@poll_interval_ms 1_000")],
    ),
    (
        "t-symphony-close-prs",
        "how-to",
        "close a workspace's open pull requests with the gh CLI before removing it",
        [(SYR + "mix/tasks/workspace.before_remove.ex", r"maybe_close_open_pull_requests")],
    ),
    (
        "t-symphony-ssh",
        "how-to",
        "run a command on a remote host through ssh in a login shell",
        [(SY + "ssh.ex", r"def remote_shell_command")],
    ),
    (
        "t-symphony-pr-body",
        "how-to",
        "check that a pull request description follows the repository's template",
        [(SYR + "mix/tasks/pr_body.check.ex", r"defmodule Mix\.Tasks\.PrBody\.Check")],
    ),
    (
        "t-symphony-concurrency",
        "how-to",
        "cap concurrent agents per issue state and fall back to a global limit",
        [(SY + "config.ex", r"max_concurrent_agents_by_state")],
    ),
    (
        "t-symphony-tracker",
        "identifier",
        "SymphonyElixir.Tracker behaviour",
        [(SY + "tracker.ex", r"defmodule SymphonyElixir\.Tracker do")],
    ),
    # fmt
    (
        "t-fmt-path",
        "how-to",
        "format std::filesystem::path values, converting wide Windows paths to UTF-8",
        [(FM + "std.h", r"get_path_string")],
    ),
    ("t-fmt-enum", "how-to", "format an enum as its underlying integer value", [(FM + "enum.h", r"underlying_t<E>")]),
    (
        "t-fmt-wchar",
        "how-to",
        "format wide-character strings with wchar_t format strings",
        [(FM + "xchar.h", r"optional wchar_t and exotic character support")],
    ),
    (
        "t-fmt-system-error",
        "how-to",
        "turn Windows system error codes into UTF-8 error messages",
        [(FMR + "src/os.cc", r"class utf8_system_category")],
    ),
    ("t-fmt-c-api", "how-to", "a C API that formats into a caller-provided buffer", [(FM + "fmt-c.h", r"fmt_vformat")]),
    (
        "t-fmt-printable",
        "how-to",
        "generate the table of printable Unicode code points the library uses",
        [(FMR + "support/printable.py", r"def compress_singletons")],
    ),
    (
        "t-fmt-cmake",
        "config-docs",
        "add fmt to a CMake project with its fmt::fmt target",
        [(FMR + "doc/get-started.md", r"fmt::fmt")],
    ),
    (
        "t-fmt-optional",
        "identifier",
        "formatter specialisation for std::optional",
        [(FM + "std.h", r"struct formatter<std::optional<T>, Char")],
    ),
    # ky
    (
        "t-ky-request-streams",
        "how-to",
        "detect whether the runtime supports streaming request bodies",
        [(KY + "core/constants.ts", r"supportsRequestStreams")],
    ),
    (
        "t-ky-network-error",
        "how-to",
        "recognise a network failure from the messages different browsers and runtimes use",
        [(KY + "utils/is-network-error.ts", r"NetworkError when attempting to fetch resource")],
    ),
    (
        "t-ky-force-retry",
        "how-to",
        "force a retry from a hook with a custom delay or a new request",
        [(KY + "errors/ForceRetryError.ts", r"class ForceRetryError")],
    ),
    (
        "t-ky-schema",
        "how-to",
        "validate the JSON response against a schema and report the issues",
        [(KY + "errors/SchemaValidationError.ts", r"Response schema validation failed")],
    ),
    (
        "t-ky-unknown-options",
        "how-to",
        "collect the options ky itself does not know about",
        [(KY + "utils/options.ts", r"findUnknownOptions")],
    ),
    (
        "t-ky-instance",
        "how-to",
        "create an instance with default options and a shortcut for each HTTP method",
        [(KY + "index.ts", r"const createInstance")],
    ),
    (
        "t-ky-is-http-error",
        "identifier",
        "isHTTPError type guard",
        [(KY + "utils/type-guards.ts", r"export function isHTTPError")],
    ),
    # itsdangerous, sherlock, walkdir
    (
        "t-itsdangerous-serializer",
        "how-to",
        "sign a JSON-serialisable object and load it back only if the signature is valid",
        [(ID + "serializer.py", r"class Serializer\(")],
    ),
    (
        "t-itsdangerous-salt-doc",
        "config-docs",
        "documentation of what the salt is for and why the secret key matters",
        [(IDR + "docs/concepts.rst", r"salt is used to distinguish different")],
    ),
    (
        "t-itsdangerous-publish",
        "config-docs",
        "publish the package to PyPI from GitHub Actions",
        [(IDR + ".github/workflows/publish.yaml", r"publish-pypi")],
    ),
    (
        "t-sherlock-schema",
        "config-docs",
        "the JSON schema every entry in the site list must follow",
        [(SHR + "sherlock_project/resources/data.schema.json", r"username_claimed")],
    ),
    (
        "t-sherlock-removed",
        "config-docs",
        "sites that were removed from sherlock and why",
        [(SHR + "docs/removed-sites.md", r"List Of Sites Removed From Sherlock")],
    ),
    (
        "t-sherlock-junit",
        "how-to",
        "summarise site validation results from a JUnit XML report",
        [(SHR + "devel/summarize_site_validation.py", r"def summarize_junit_xml")],
    ),
    (
        "t-walkdir-tree",
        "how-to",
        "print a directory tree with indentation from the command line",
        [(WDR + "walkdir-list/main.rs", r"fn print_paths_tree")],
    ),
    (
        "t-walkdir-hidden-example",
        "config-docs",
        "an example that skips hidden files and directories during a walk",
        [(WDR + "README.md", r"fn is_hidden")],
    ),
    (
        "t-walkdir-ci",
        "config-docs",
        "the CI matrix that tests the crate on Windows, macOS and Linux",
        [(WDR + ".github/workflows/ci.yml", r"windows-latest")],
    ),
    # cross-repo
    (
        "t-cross-xdg-config",
        "cross-repo",
        "find the user's configuration directory, honouring XDG_CONFIG_HOME",
        [
            (CDR + "src/config/ConfigLocator.ts", r"XDG_CONFIG_HOME"),
            (CR + "utils/utils.go", r"XDG_CONFIG_HOME"),
            (CT + "ContainerPersistence/PathUtils.swift", r"XDG_CONFIG_HOME"),
            (LS + "cli/src/main.rs", r"XDG_CONFIG_HOME"),
            (LS + "cli/src/storage/mod.rs", r"XDG_CONFIG_HOME"),
        ],
    ),
    (
        "t-cross-progress",
        "cross-repo",
        "show a progress bar in the terminal while a long task runs",
        [
            (CT + "TerminalProgress/ProgressBar.swift", r"final class ProgressBar"),
            (CR + "termui/progress.go", r"func NewProgress"),
        ],
    ),
    (
        "t-cross-release-script",
        "cross-repo",
        "a script that prepares a release of the project",
        [(CRR + "packaging/release.py", r"def expected_assets"), (FMR + "support/release.py", r"class Git")],
    ),
    # Turkish
    (
        "t-tr-container-mac",
        "turkish",
        "bir MAC adresinin altı onaltılık çiftten oluştuğunu doğrula",
        [(CTA + "Client/Utility.swift", r"validMACAddress")],
    ),
    (
        "t-tr-localsend-filename",
        "turkish",
        "Windows'ta CON ve NUL gibi ayrılmış dosya adlarından kaçın",
        [(LSC + "util/filename.rs", r"RESERVED_WINDOWS_NAMES")],
    ),
    (
        "t-tr-markitdown-rss",
        "turkish",
        "bir RSS ya da Atom akışını markdown'a çevir",
        [(MDC + "_rss_converter.py", r"class RssConverter")],
    ),
    (
        "t-tr-walkdir-tree",
        "turkish",
        "bir dizin ağacını komut satırında girintili olarak yazdır",
        [(WDR + "walkdir-list/main.rs", r"fn print_paths_tree")],
    ),
]

# No-answer queries for the training set, to calibrate a no_strong_match threshold away from the gate's seven.
TRAIN_NO_ANSWER: list[tuple[str, str, str]] = [
    ("t-none-sudoku", "solve a sudoku puzzle with backtracking", r"sudoku"),
    ("t-none-levenshtein", "compute the Levenshtein edit distance between two strings", r"levenshtein|edit distance"),
    ("t-none-crontab", "run jobs on a schedule given as a crontab expression", r"crontab|cron expression"),
    ("t-none-physics", "a physics engine with rigid-body collision detection", r"rigid.?body|collision detection"),
    ("t-none-pkce", "the OAuth 2.0 authorization code flow with PKCE", r"\bpkce\b"),
    ("t-none-fft", "compute a fast Fourier transform of an audio signal", r"fourier|\bfft\b"),
    ("t-none-sql-parser", "parse a SQL SELECT statement into a syntax tree", r"sql parser|parse sql|select statement"),
    ("t-none-faces", "detect faces in a photo", r"face detection|detect faces|facial"),
    ("t-none-rbtree", "insert into and rebalance a red-black tree", r"red.?black"),
    ("t-none-kalman", "smooth noisy sensor readings with a Kalman filter", r"kalman"),
]


def toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def main() -> None:
    export = Path(sys.argv[1])
    texts: dict[str, str] = {}
    for line in export.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        texts[f"{record['repo']}/{record['path']}"] = record["text"]

    problems: list[str] = []
    for qid, stratum, _query, relevant in QUERIES + TRAIN:
        for doc, proof in relevant:
            if doc not in texts:
                problems.append(f"{qid}: {doc} is not in the export")
            elif not re.search(proof, texts[doc]):
                problems.append(f"{qid}: {doc} does not match {proof!r}")
        if stratum == "identifier":
            labelled = {doc for doc, _ in relevant}
            for _doc, proof in relevant:
                extra = sorted(doc for doc, text in texts.items() if doc not in labelled and re.search(proof, text))
                if extra:
                    problems.append(f"{qid}: {proof!r} also matches {', '.join(extra[:3])}")
    everything = "\n".join(texts.values())
    for qid, _query, terms in NO_ANSWER + TRAIN_NO_ANSWER:
        if re.search(terms, everything, re.IGNORECASE):
            problems.append(f"{qid}: {terms!r} matches the export")
    seeds = tomllib.loads((HERE / "seed_queries.toml").read_text(encoding="utf-8"))["queries"]
    for seed in seeds:
        problems.extend(f"{seed['id']}: {doc} is not in the export" for doc in seed["relevant"] if doc not in texts)
    ids = [q[0] for q in QUERIES + TRAIN] + [s["id"] for s in seeds] + [q[0] for q in NO_ANSWER + TRAIN_NO_ANSWER]
    if len(ids) != len(set(ids)):
        problems.append("duplicate query ids")
    gate_texts = {q[2].casefold() for q in QUERIES} | {s["query"].casefold() for s in seeds}
    gate_texts |= {q[1].casefold() for q in NO_ANSWER}
    training = [(qid, query) for qid, _s, query, _r in TRAIN] + [(qid, query) for qid, query, _t in TRAIN_NO_ANSWER]
    problems.extend(f"{qid}: the gate has this query" for qid, query in training if query.casefold() in gate_texts)
    if problems:
        sys.exit("\n".join(problems))

    gate = ["# Bake-off gate queries, generated by eval/bakeoff_queries.py; edit that file, not this one."]
    for seed in seeds:
        gate += [
            "",
            "[[queries]]",
            f"id = {toml_string(seed['id'])}",
            'stratum = "how-to"',
            f"query = {toml_string(seed['query'])}",
            f"relevant = {json.dumps(seed['relevant'])}",
        ]
    for qid, stratum, query, relevant in QUERIES:
        gate += [
            "",
            "[[queries]]",
            f"id = {toml_string(qid)}",
            f"stratum = {toml_string(stratum)}",
            f"query = {toml_string(query)}",
            f"relevant = {json.dumps([doc for doc, _ in relevant])}",
        ]
    (HERE / "bakeoff_gate.toml").write_text("\n".join(gate) + "\n", encoding="utf-8")
    none = ["# Bake-off no-answer queries, generated by eval/bakeoff_queries.py; edit that file, not this one."]
    for qid, query, _terms in NO_ANSWER:
        none += ["", "[[queries]]", f"id = {toml_string(qid)}", f"query = {toml_string(query)}"]
    (HERE / "bakeoff_noanswer.toml").write_text("\n".join(none) + "\n", encoding="utf-8")
    train = ["# Training queries, generated by eval/bakeoff_queries.py; edit that file, not this one. Never the gate."]
    for qid, stratum, query, relevant in TRAIN:
        train += [
            "",
            "[[queries]]",
            f"id = {toml_string(qid)}",
            f"stratum = {toml_string(stratum)}",
            f"query = {toml_string(query)}",
            f"relevant = {json.dumps([doc for doc, _ in relevant])}",
        ]
    (HERE / "bakeoff_train.toml").write_text("\n".join(train) + "\n", encoding="utf-8")
    none = ["# Training no-answer queries, generated by eval/bakeoff_queries.py; edit that file, not this one."]
    for qid, query, _terms in TRAIN_NO_ANSWER:
        none += ["", "[[queries]]", f"id = {toml_string(qid)}", f"query = {toml_string(query)}"]
    (HERE / "bakeoff_train_noanswer.toml").write_text("\n".join(none) + "\n", encoding="utf-8")
    print(
        f"{len(seeds) + len(QUERIES)} gate queries, {len(NO_ANSWER)} no-answer queries "
        f"and {len(TRAIN)} training and {len(TRAIN_NO_ANSWER)} training no-answer queries written"
    )


if __name__ == "__main__":
    main()
