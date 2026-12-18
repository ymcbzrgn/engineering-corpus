# One brief, as the agent wrote it

The `prior-art-researcher` agent returned this page for one question, unedited, apart from the dated note below. The date, the model, the index and what the run cost come first, so you can judge what you are reading.

**Note (17 December 2026).** The tradingagents lines on this page belong to the pinned commit c4544913. At that commit `_retry_after_seconds` caps the server's Retry-After at 60 seconds (reddit.py:151-165), so "honoured exactly" further down means exactly up to that cap, and the 60 second wait with 20% jitter is only for a header that is missing or cannot be parsed (reddit.py:137-148, :164-165 and :205-226). The current index holds a different commit (121265d), so these links are valid at the pin only. The page itself is left as the agent wrote it.

## The run

- The run was on 2026-11-13.
- The agent was `prior-art-researcher`, run by Claude Code as a subagent on Claude Opus 5.5 (`claude-opus-5-5`).
- The index held 14 public GitHub repos, the set the project uses to test comparisons.
- The agent made 52 calls to the corpus tools (`corpus_read` 24, `corpus_search` 16, `corpus_package` 6, `corpus_usage` 4, `corpus_compare` 1, `corpus_repos` 1) in 862 seconds.
- The run used 99,224 output tokens and 1,802,609 input tokens, of which 1,539,847 were cached context read again on later steps.
- The run cost $3.68, the harness's figure at list prices.
- The engine was the development build of that day, version 0.0.1, before the first release.

## The question

> my Python agent calls an LLM API and sometimes gets rate limits and timeouts. How do serious projects retry a failed LLM or HTTP request with exponential backoff, and which approach fits an app that runs as one process? I want no new services, and I can only copy code under permissive licenses.

## The page

The agent's final report follows. Each line is prefixed with `> ` to quote it; nothing was added, removed or reordered.

> **Question.** How do Python projects retry a failed LLM or HTTP call (429 with Retry-After, timeouts) with exponential backoff inside one process, and which approach fits?
> **Constraints:** Python; one process, no coordination across workers; no new services; copy only permissively licensed code. **Assumptions:** (a) "serious projects" means the 14 indexed repos, all licence class P. (b) A new pip dependency is allowed, since it is not a service. (c) The provider SDK, the HTTP client and sync vs async are unknown, so the pick has to work for all of them. (d) I don't know whether your agent makes calls concurrently.
>
> **Approaches.** The comparison returned three mixed groups. I dropped two markdown test fixtures, regrouped the rest by mechanism, and found A, C and D through extra searches. No ADR or RFC about retry exists in any of the 14 repos, so the "why" column quotes code comments and docs.
>
> | Approach | Mechanism | Repos | Deps | Observable trade-offs | Maintainers' why |
> |---|---|---|---|---|---|
> | A. Tune the SDK's own retry | Pass `max_retries`/`timeout` to the provider client and let it retry | tauricresearch/tradingagents@c454491 tradingagents/llm_clients/factory.py:121; harry0703/moneyprinterturbo@4318f3a app/services/llm.py:256 | openai 2.24.0 (moneyprinterturbo); provider SDKs via LangChain (tradingagents) | No code to own. Only exists where an SDK has the setting. Fixed policy, which pi copies in TypeScript as 408/409/429/5xx/no-status plus Retry-After (earendil-works/pi@8ffea8a packages/ai/src/utils/provider-retry.ts:24). Python SDK defaults are a 600 s timeout and 2 retries (llm.py:259-260, translated) | tradingagents: "A single transient 429 burst used to kill an otherwise-healthy multi-agent run because each provider SDK's max_retries (default 2) was not exposed" (tests/test_llm_max_retries.py:3-4) |
> | B. Hand-written retry loop, SDK retries off | Loop over attempts; sort the error into retry or stop; wait a bounded Retry-After, else a capped 2^n backoff; re-raise at the end | bytedance/deer-flow@35656d6 backend/packages/harness/deerflow/models/claude_provider.py:376; tradingagents tradingagents/dataflows/vendors/reddit.py:205; moneyprinterturbo app/services/material.py:1638; TypeScript: pi provider-retry.ts:107 | Standard library (`time`, `asyncio`, `random`, `email.utils`) plus your client | You write and test it. One policy covers SDK and raw HTTP calls. You decide which timeouts to replay. Sync and async need two loops (deer-flow :376 and :401). Each of the three Python repos tests it | pi: "Their built-in retry timers ignore the request AbortSignal, so callers must invoke the SDK with `maxRetries: 0` and wrap the request with this helper" (:101-103). moneyprinterturbo: a POST read timeout is "unconfirmed", because the server may already have generated and billed; only ConnectTimeout is safe to retry (material.py:1621-1624, translated) |
> | C. In-process pacing | Space requests before sending: either a fixed-RPM FIFO queue or a per-host delay that doubles when blocked and takes Retry-After | deer-flow backend/packages/harness/deerflow/models/request_admission.py:23; d4vinci/scrapling@26dc85a scrapling/spiders/throttle.py:31 | None (deer-flow subclasses langchain_core `BaseRateLimiter`) | Prevents 429s but recovers from neither 429s nor timeouts. Needs your RPM. Works alongside B | deer-flow: "process-local RPM pacing, not TPM accounting or a distributed quota service"; it zeroes SDK `max_retries` because SDK retries "would bypass the admission hook" (backend/docs/CONFIGURATION.md:85-96) |
> | D. Retry decorator (tenacity), lead only | `@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=4, max=10))` (Apache-2.0) | shubhamsaboo/awesome-llm-apps@6c16b23 rag_tutorials/corrective_rag/corrective_rag.py:81; rag_tutorials/rag_agent_cohere/rag_agent_cohere.py:148 | tenacity 8.5.0–9.1.4 | Least code. As written, it has no exception filter and ignores Retry-After. One owner, tutorial apps. No tenacity calls found in deer-flow or moneyprinterturbo (lockfile only, probably a transitive dependency; inference) | None found |
>
> **Backers by owner:** A has 2, B has 3 in Python plus pi in TypeScript, C has 2, and D has 1, so D is only a lead. The comparison tool doesn't flag forks; these look like separate projects, but I can't rule out shared code. I set aside dograh-hq/dograh@5166e40 api/tasks/arq.py:44: it is mechanism A applied to a Redis connection (`Retry(ExponentialBackoff(cap=10, base=0.1), retries=12)`, BSD-2-Clause), and Redis is ruled out. Not found in the corpus: urllib3 `Retry` mounted on a requests Session, or httpx transport-level retries.
>
> **Pick: B, your own loop, with the SDK's `max_retries=0` whenever an SDK sits underneath.** The deciding constraint is that your client is unknown and the general case is any failed HTTP request. A only exists where an SDK offers the setting. B covers SDK calls and raw httpx/requests/urllib calls with one policy, and adds no dependency or service. Its state stays local, which is all one process needs (inference). Recommended shape, drawn from the evidence:
> - **What to retry:** 429, 5xx and connection errors. Auth, payment/credit and other 4xx are final (deer-flow's Jina HTTP client, CONFIGURATION.md:968-974; moneyprinterturbo material.py:1617-1619).
> - **Timeouts:** replay connect timeouts freely. Replay a read timeout on a generation call only if you accept possibly paying twice. moneyprinterturbo refuses (material.py:1655-1668, voice.py:2148-2152), and deer-flow's Jina client never retries read timeouts (CONFIGURATION.md:973-974).
> - **Retry-After:** honour it, but bound it, and the repos bound it differently. deer-flow accepts up to 24 h and otherwise falls back to its own backoff (utils/retry_after.py:7-16). tradingagents caps it at 60 s (reddit.py:151-165). pi fails immediately if the server asks for more than 60 s (provider-retry.ts:39-51).
> - **No hint from the server:** use a capped 2^n backoff. For rate limits, archon uses a flat ~45 s ±50% instead, because exponential "either exhausts before the window opens or over-waits once it does" (coleam00/archon@716bfc1 packages/workflows/src/executor-shared.ts:132-150).
> - **Jitter:** in one process it only matters if calls run concurrently (inference). tradingagents jitters so that "several analyses sharing an IP" don't retry in lockstep (reddit.py:140-141).
> - **What depends on your stack:** only the exception types or status fields you read, and `time.sleep` vs `asyncio.sleep`. The loop itself is the same.
>
> **Runner-up: A.** It wins if every failing call goes through the official OpenAI or Anthropic SDK and you accept its policy: raise `max_retries`, set `timeout`, and copy nothing. For an SDK-only app the evidence doesn't separate A from B. The deciding question then is whether you must refuse to replay timed-out paid calls. C is an add-on to B, worth it only if 429s persist and you know your RPM; turn SDK retries off when you use it.
>
> **Call sites of B.** B rests on no retry library, so these are the code that implements it in three repos. I confirmed all of them by reading; the OpenAI and tenacity sites were first found by name through the usage tool.
> - **deer-flow** claude_provider.py:376-447, anthropic 0.97.0 (backend/uv.lock:252). The loop wraps the parent LangChain model's `_generate`/`_agenerate` and catches only `RateLimitError` and `InternalServerError`. It sleeps with `time.sleep` (sync) or `asyncio.sleep` (async) and re-raises after the last attempt. It waits 2 s·2^(n-1) plus a fixed 20% buffer, unless a bounded Retry-After (seconds or HTTP-date) overrides it. Test: backend/tests/test_claude_retry_after_dates.py:35-68 builds real `Anthropic`/`AsyncAnthropic` clients with `max_retries=0` over `httpx.MockTransport` and asserts 2 requests and a 60 s wait.
> - **moneyprinterturbo** material.py:1613-1707, requests 2.33.1 (requirements.txt:24). Fixed attempt count and backoff table. `ConnectTimeout` is retried; any other exception raises without a replay. voice.py:2150-2152, openai 2.24.0 (requirements.txt:11), uses `OpenAI(api_key=api_key, base_url=base_url, max_retries=0, timeout=120.0)` (MIT) for a paid call. Test: test/services/test_mimo_paid_retries.py:11-45 asserts exactly one submission after `httpx.ReadTimeout`.
> - **tradingagents** reddit.py:205-226, standard-library urllib. One retry on 429. Retry-After is honoured exactly, including 0; otherwise it waits 60 s ±20%. `OSError` timeouts return None. Test: tests/test_reddit_fallback.py:95-136 patches `time.sleep` and asserts 2 calls and waits of 12.0, 0.0 and 48–72 s.
>
> **Licences.** These verdicts are automated and are not legal advice. Class P means you may reuse the code if you keep its copyright and licence notice.
> - bytedance/deer-flow: P (MIT)
> - tauricresearch/tradingagents: P (Apache-2.0)
> - harry0703/moneyprinterturbo: P (MIT)
> - earendil-works/pi: P (MIT)
> - coleam00/archon: P (MIT)
> - d4vinci/scrapling: P (BSD-3-Clause)
> - shubhamsaboo/awesome-llm-apps: P (Apache-2.0)
> - dograh-hq/dograh: P (BSD-2-Clause)
> - tenacity's own licence is not in the corpus.
>
> **Copy candidate.** Paste deer-flow's utils/retry_after.py as-is (27 lines, standard library only) with the MIT notice below. It imports `datetime.UTC` (line 4), so check that your Python version has it. Pair it with the caller pattern at claude_provider.py:435-445, and write the loop itself from the shape above.
>
> - bytedance/deer-flow@35656d6a9fe2ac76ddcf40335ede7361504ddf5b | backend/packages/harness/deerflow/models/claude_provider.py:376-447 | class P (MIT) | pattern only
> - bytedance/deer-flow@35656d6a9fe2ac76ddcf40335ede7361504ddf5b | backend/packages/harness/deerflow/utils/retry_after.py:1-27 | class P (MIT) | copied with notice | notice: Copyright (c) 2025 Bytedance Ltd. and/or its affiliates; Copyright (c) 2025-2026 DeerFlow Authors; MIT License
> - bytedance/deer-flow@35656d6a9fe2ac76ddcf40335ede7361504ddf5b | backend/packages/harness/deerflow/models/request_admission.py:23-54 | class P (MIT) | pattern only
> - bytedance/deer-flow@35656d6a9fe2ac76ddcf40335ede7361504ddf5b | backend/docs/CONFIGURATION.md:85-96 | class P (MIT) | pattern only
> - bytedance/deer-flow@35656d6a9fe2ac76ddcf40335ede7361504ddf5b | backend/docs/CONFIGURATION.md:968-974 | class P (MIT) | pattern only
> - bytedance/deer-flow@35656d6a9fe2ac76ddcf40335ede7361504ddf5b | backend/tests/test_claude_retry_after_dates.py:35-68 | class P (MIT) | pattern only
> - bytedance/deer-flow@35656d6a9fe2ac76ddcf40335ede7361504ddf5b | backend/uv.lock:252-252 | class P (MIT) | pattern only
> - tauricresearch/tradingagents@c4544913a14ed3df5f1ed7b9e8483270ce20682a | tradingagents/llm_clients/factory.py:121-125 | class P (Apache-2.0) | pattern only
> - tauricresearch/tradingagents@c4544913a14ed3df5f1ed7b9e8483270ce20682a | tests/test_llm_max_retries.py:1-6 | class P (Apache-2.0) | pattern only
> - tauricresearch/tradingagents@c4544913a14ed3df5f1ed7b9e8483270ce20682a | tradingagents/dataflows/vendors/reddit.py:137-226 | class P (Apache-2.0) | pattern only
> - tauricresearch/tradingagents@c4544913a14ed3df5f1ed7b9e8483270ce20682a | tests/test_reddit_fallback.py:95-136 | class P (Apache-2.0) | pattern only
> - harry0703/moneyprinterturbo@4318f3a02ea83b4a75efd68e35b8d88a1f3b9d28 | app/services/llm.py:256-268 | class P (MIT) | pattern only
> - harry0703/moneyprinterturbo@4318f3a02ea83b4a75efd68e35b8d88a1f3b9d28 | app/services/material.py:1613-1707 | class P (MIT) | pattern only
> - harry0703/moneyprinterturbo@4318f3a02ea83b4a75efd68e35b8d88a1f3b9d28 | app/services/voice.py:2148-2152 | class P (MIT) | pattern only
> - harry0703/moneyprinterturbo@4318f3a02ea83b4a75efd68e35b8d88a1f3b9d28 | test/services/test_mimo_paid_retries.py:11-45 | class P (MIT) | pattern only
> - harry0703/moneyprinterturbo@4318f3a02ea83b4a75efd68e35b8d88a1f3b9d28 | requirements.txt:11-11 | class P (MIT) | pattern only
> - harry0703/moneyprinterturbo@4318f3a02ea83b4a75efd68e35b8d88a1f3b9d28 | requirements.txt:24-24 | class P (MIT) | pattern only
> - earendil-works/pi@8ffea8a1bfdc32523ab056549b26141018c1e700 | packages/ai/src/utils/provider-retry.ts:24-128 | class P (MIT) | pattern only
> - coleam00/archon@716bfc12208d3c9021e1bc0ccfb191069337f95c | packages/workflows/src/executor-shared.ts:132-150 | class P (MIT) | pattern only
> - d4vinci/scrapling@26dc85a4fa307257fb5c669c80aa44b15acb84c4 | scrapling/spiders/throttle.py:10-97 | class P (BSD-3-Clause) | pattern only
> - shubhamsaboo/awesome-llm-apps@6c16b23f1bacd0fdf240bb5141ef45e59e82c306 | rag_tutorials/corrective_rag/corrective_rag.py:81-83 | class P (Apache-2.0) | pattern only
> - shubhamsaboo/awesome-llm-apps@6c16b23f1bacd0fdf240bb5141ef45e59e82c306 | rag_tutorials/rag_agent_cohere/rag_agent_cohere.py:147-159 | class P (Apache-2.0) | pattern only
> - dograh-hq/dograh@5166e406b48d12d8f4445423605c5f16b5797c41 | api/tasks/arq.py:35-53 | class P (BSD-2-Clause) | pattern only
> - Licence classes are automated verdicts, not legal advice.

## What was checked

Eight of the page's quotations and figures were read against the pinned files, and all eight match. The others were not checked. The agent marks which statements are its own inference and says what it did not find in the corpus. The license verdicts are automated and are not legal advice.
