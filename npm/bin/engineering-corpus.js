#!/usr/bin/env node
"use strict";

// `npx engineering-corpus <args>` is `uvx engineering-corpus@<this package's version> <args>`: the engine is a Python
// package with a native extension, so this wrapper only hands over to uv, which fetches the right wheel. stdio is
// inherited, so for `serve` the MCP protocol travels between the client and the engine, and nothing else is ever
// written to stdout from here.

const { spawn } = require("node:child_process");
const { version } = require("../package.json");

const child = spawn("uvx", [`engineering-corpus@${version}`, ...process.argv.slice(2)], { stdio: "inherit" });

child.on("error", (error) => {
  if (error.code === "ENOENT") {
    process.stderr.write(
      "engineering-corpus: uvx was not found. Install uv (https://docs.astral.sh/uv/), then run this again.\n",
    );
    process.exit(127);
  }
  process.stderr.write(`engineering-corpus: could not start uvx: ${error.message}\n`);
  process.exit(1);
});

// A client that stops the wrapper stops the engine with it.
for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) {
  process.on(signal, () => child.kill(signal));
}

child.on("exit", (code, signal) => {
  if (signal) {
    process.removeAllListeners(signal);
    process.kill(process.pid, signal);
    return;
  }
  process.exit(code ?? 1);
});
