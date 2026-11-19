# engineering-corpus (npm)

A launcher for [Engineering Corpus](https://github.com/ymcbzrgn/engineering-corpus), research agents that study how
open-source projects solved your problem and cite every source. The engine is a Python package; this package runs it through
[uv](https://docs.astral.sh/uv/), pinned to the same version as this package.

```sh
npx engineering-corpus demo      # index two small repos and try three searches
npx engineering-corpus serve     # the MCP server over stdio
```

To use it from an MCP client, the command is `npx` and the arguments are `-y engineering-corpus serve`. Update with
`npx engineering-corpus@latest`. It needs uv on the PATH; without it the command says so and exits with status 127.
