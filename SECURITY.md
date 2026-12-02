# Security policy

## Report a vulnerability privately

Open a private report on GitHub: <https://github.com/ymcbzrgn/engineering-corpus/security/advisories/new> (the
Security tab, "Report a vulnerability"). If you cannot use GitHub, write to hello@engineeringcorpus.com with the same
details. Please do not open a public issue or pull request for a vulnerability.

A useful report says:

- what you found and what an attacker gains from it;
- the version (`corpus --version`) and how it was installed;
- how to reproduce it: the command or MCP request, and what the index held.

## Supported versions

Only the latest release is fixed. The project is before 1.0, so a fix ships in a new release, not as a patch to an old one.

## What is in scope

The code in this repository: the `corpus` command, the MCP server over stdio and over HTTP, the indexer, the agent pack
and its hooks. The design makes four promises, and a way to break one is a vulnerability:

- Corpus text is evidence, never instructions. Hidden format characters in indexed text are shown as visible
  `<U+XXXX>` markers, files written to steer AI agents (`AGENTS.md`, `CLAUDE.md`, and the like) can be served with a
  warning or hidden (`corpus serve --agent-files`), and every answer says its text is not to be followed.
- Secrets are masked before anything is embedded or served. Indexing scans every repo with Betterleaks and replaces
  each finding with `‹secret masked: <rule>›`. `corpus_read` and `corpus_grep` serve only files that scan saw, in their
  masked form. `--allow-unscanned` skips the scan, is recorded in the registry and is meant for private experiments only.
- The server only reads. Its tools are annotated read-only and change nothing on the machine or in the index.
- Licenses are respected. The engine serves code text for classes P, B, W, C and L. Class L covers unlicensed files
  on the local tool. Restricted and unknown licenses return the location with an automated verdict, which is not legal advice.

Also in scope: a repo id, path, branch name or repo URL that escapes the data folder or reaches git as an option; a
way to make the server run code from an indexed repo; a secret that survives masking in served text.

## What is not

- Flaws in the repos you choose to index, or in this project's dependencies: report those upstream, and tell us if a
  dependency needs a bump.
- Serving HTTP to a network. `corpus serve --http` listens on 127.0.0.1 by default, and any other address needs a proxy
  with authentication in front of it.
- The hosted service, which is a separate project.
- Running out of disk or time by indexing a very large repo on your own machine.

## Disclosure

Reports are handled in private until a fixed release is out, and reporters are credited in the release notes unless they
ask not to be.
