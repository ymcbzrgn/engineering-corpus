"""Starts the Engineering Corpus MCP server over stdio for Claude Desktop.

Claude Desktop runs this with uv, which has installed engineering-corpus from this bundle's pyproject.toml. The
arguments are `corpus serve`'s own: `--data-dir FOLDER`. Only the protocol goes to stdout.
"""

import sys

from engineering_corpus.cli import main

sys.exit(main(["serve", *sys.argv[1:]]))
