# Contributing

Thanks for helping. Small, focused changes are easiest to review.

## Setup

```bash
uv sync
uv run pytest -q
```

Python 3.11 or newer. The suite takes about 35 seconds and needs no network and no Velma key.

## Ground rules

- **Do not guess Velma field names, close codes or limits.** Check [docs.modulate.ai](https://docs.modulate.ai) and link the page in your change.
- **Nothing sensitive goes past the guard.** Every sink is reached through `Guard.deliver`, and events are built only by `protocol.Pairing`. A new output path is a new sink in `sinks.py`, not a side channel.
- **Fail closed.** If a new message or state does not clearly fit the protocol, raise `ProtocolViolation` or a `GatewayError`. Do not skip it and carry on.
- **Sinks only through the guard, and slow sinks stay isolated.** Each sink has its own queue. Never `await` one sink inside another's handler.
- **No content in logs, errors or the audit database.** Log call ids, counts, timings and reasons. Anything that can contain a Velma URL goes through `velma.scrub`.
- **Tests never spend credits.** Use `redaction_gateway.harness.Stack` and the mock Velma. A live check belongs in the pull request description: `gateway-leaktest --velma live --speed 1 --check-audio`.
- **Credentials stay out of every output.** `gateway-leaktest` searches for the Velma key, the gateway token and the LLM and webhook secrets. Never put a token or key in a URL that gets logged, and log exceptions without tracebacks where a URL could be in them.
- A new failure path needs a `FailureKind` and an end-to-end test in `tests/test_gateway.py` that proves nothing sensitive reaches any sink.
- A new mock scenario needs a README mention and a test that uses it.

## Pull requests

Say what changed and why, and paste the output of `uv run pytest -q`. If you touched the guard, pairing or leak checks, include a leak test run.
