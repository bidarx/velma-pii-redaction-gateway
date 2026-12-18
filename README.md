<p align="center">
  <img src="docs/images/banner.png" alt="Velma PII redaction gateway: only redacted audio and text leave the call" width="100%">
</p>

# Velma PII redaction gateway

Redact PII and PHI from live call audio and transcripts before they reach your LLM, webhook or storage. This open-source Python WebSocket gateway sits between a live call (or a voice agent) and everything downstream, and lets **only redacted audio and text through**.

Audio goes to [Modulate Velma](https://docs.modulate.ai/get-started/pii) streaming PII/PHI redaction. The gateway hands the redacted transcript and the redacted audio, with the sensitive ranges silenced, to your sinks: the caller, files, a webhook, an LLM. If redaction errors, stalls or returns something the gateway cannot check, the call is blocked and nothing further is released. [Live results](#results) from a run against the real API are below.

> **Demo only.** Redaction is a model's estimate. It can miss a value or silence more than the value. Run [the leak test](#the-leak-test) on your own audio before you rely on it.

## Table of contents

- [Common questions](#common-questions)
- [Usage](#usage)
- [How it works](#how-it-works)
- [When a call is blocked](#when-a-call-is-blocked)
- [Webhook delivery](#webhook-delivery)
- [The leak test](#the-leak-test)
- [Configuration](#configuration)
- [Repository layout](#repository-layout)
- [Tests](#tests)
- [Results](#results)
- [Limitations](#limitations)
- [Contributing](#contributing)
- [Links](#links)

## Common questions

### How do I keep card numbers and health details out of my LLM?

Send the call audio to this gateway instead of straight to your transcription and LLM stack. Only Velma's redacted transcript reaches your sinks, and the LLM sink gets the redacted transcript of a call only after the call completes. See [Run it for real](#run-it-for-real).

### Does it redact the audio too, or only the transcript?

Both. Each utterance arrives as text with tags such as `<pii:account_balance></pii:account_balance>` in place of the value, plus an MP3 clip in which that range is silenced.

### Which kinds of data does it catch?

Whatever Velma's PII/PHI model detects, and every detected type is redacted. The ten bundled test clips plant one value each, including a professional license number, an account balance, an account recovery code, a device ID, a blood type, a criminal history and a beneficiary's name. See [Velma's PII/PHI docs](https://docs.modulate.ai/get-started/pii) for the full list.

### Is it HIPAA or PCI compliant?

This repo makes no compliance claim. It keeps raw audio and text out of its own logs and audit database, and the [leak test](#the-leak-test) checks that. Ask Modulate about agreements such as a BAA for your use.

### What happens if redaction fails?

The call is blocked. The caller gets a `blocked` message with a reason and the socket closes with code 4500. Sinks get no further output, and the LLM hand-off is skipped. See [When a call is blocked](#when-a-call-is-blocked).

### What does it cost?

Velma lists PII/PHI redaction at $0.05 per hour of audio, with a 60 second minimum per API call ([pricing](https://www.modulate.ai/api-pricing), checked 2026-12-14). The gateway opens one Velma stream per call.

### How is this different from Presidio or text-only redaction?

[Microsoft Presidio](https://github.com/microsoft/presidio) finds and anonymizes PII in text you already have. This gateway takes live audio, gets a redacted transcript and redacted audio back from Velma in one stream, and fails closed, so nothing unredacted reaches the next system even when a step goes wrong.

## Usage

### Try it in two minutes, no keys

Needs Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/modulate-ai/velma-pii-redaction-gateway.git
cd velma-pii-redaction-gateway
uv sync                    # installs the package and the dev group (pytest)

uv run gateway-replay PLN-01
```

`PLN-01` is one of ten bundled clips. The replay starts the real gateway and a **mock Velma**, then streams the clip through the WebSocket as a caller would. Any audio file path works too.

```text
Mock Velma, scenario 'redact'. It returns scripted redactions and silent audio, it does not analyse the audio.
Replaying PLN-01.mp3 (9.7s) at x4

  [  0.0s] speaker 1 (en): Hi, thanks for picking up.
  [  1.8s] speaker 1 (en): My license number is <pii:professional_license_number></pii:professional_license_number>, could you confirm that's correct?
  [  6.4s] speaker 1 (en): Let me know if you need anything else from me.

Result: 3 utterances, 1 redactions {'professional_license_number': 1}, 88173 bytes of redacted audio
Wrote redacted.mp3
```

<p align="center">
  <img src="docs/images/replay.png" alt="gateway-replay: a clean call, with a redaction tag in the second utterance" width="92%">
</p>

Mock scenarios: `redact` (default) and a few others, listed by `gateway-replay --help`. The mock follows Velma's documented frames and close codes and never analyses audio. It finds a bundled clip by hashing its first bytes. `FIXTURES_DIR` points it at your own clips and manifest.

An installed copy works anywhere, not only in a checkout: `pip install .` then `gateway-replay PLN-01`. The clips ship inside the package.

### Run it for real

You need a Velma API key from [platform.modulate.ai](https://platform.modulate.ai/signup-request).

```bash
cp .env.example .env     # set VELMA_API_KEY, optionally GATEWAY_TOKEN, WEBHOOK_URL, LLM_BASE_URL
uv run redaction-gateway
uv run gateway-replay PLN-01 --url ws://127.0.0.1:8080/ws --token <GATEWAY_TOKEN>
```

Point your voice stack at the gateway, and let the next system read the gateway's output. Add `--velma live` to `gateway-replay` to run a clip against the real API in-process (spends credits).

Docker: `docker build -t redaction-gateway . && docker run --env-file .env -p 8080:8080 -v gateway:/data redaction-gateway`. The image runs as a non-root user and has a `HEALTHCHECK` on `/healthz`.

### Deploy to Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/modulate-ai/velma-pii-redaction-gateway)

1. Click the button and sign in to Render. It builds the [`Dockerfile`](Dockerfile) and reads [`render.yaml`](render.yaml).
2. Paste your Velma API key when Render asks for `VELMA_API_KEY`.
3. Click **Apply**. When the deploy finishes, `https://<your-service>.onrender.com/healthz` answers `{"ok": true, ...}`.
4. Read `GATEWAY_TOKEN` under **Environment** in the Render dashboard (Render generated it), and try it:
   `uv run gateway-replay PLN-01 --url wss://<your-service>.onrender.com/ws --token <GATEWAY_TOKEN>`

The blueprint uses the `starter` plan with a 1 GB disk mounted at `/data`, which holds the audit log and the file sink output (`DB_PATH` and `OUT_DIR` in the Dockerfile). That is a paid plan: the free plan has no disk and sleeps when idle. Set `WEBHOOK_URL`, `LLM_BASE_URL` and the other sinks under Environment. Every second of audio you send spends your Velma credits, and anyone with the token can send audio.

## How it works

<p align="center">
  <img src="docs/images/pipeline.png" alt="A call flows from the caller through the gateway and Velma to redacted-only sinks" width="100%">
</p>

```mermaid
flowchart LR
    A["Caller or voice agent"] -->|"WebSocket /ws<br/>Bearer token + audio"| B["Inbox<br/>byte-bounded queue"]
    B -->|"first audio:<br/>take a slot"| P["Stream pool<br/>3 = Velma's default cap"]
    P --> C["Velma streaming<br/>PII/PHI redaction"]
    B -->|"same bytes"| C
    C -->|"utterance JSON + MP3 clip,<br/>done"| D["Pairing<br/>parser"]
    D --> E{"Guard"}
    E --> F["queue: caller echo"]
    E --> G["queue: files"]
    E --> H["queue: webhook<br/>retries, sequence numbers"]
    E --> I["queue: LLM sink<br/>collects text, calls the<br/>model at call end"]
    E -.->|"counts and timings"| J[("Audit log<br/>SQLite")]
    W["Watchdog<br/>idle, data rate, max duration,<br/>done timeout"] -.-> E
```

1. **Connect.** The caller opens `/ws` with its token and gets `ready`. Audio parameters are checked against Velma's rules first.
2. **Wait for audio.** The gateway reads the caller's socket straight away but contacts Velma only when the first audio arrives. A caller that connects and says nothing never takes a Velma slot, and is dropped after `IDLE_TIMEOUT_SECONDS`.
3. **Stream.** Audio is forwarded to Velma unchanged. It goes nowhere else: no sink, log or database row ever receives it.
4. **Pair.** Velma sends an `utterance` JSON frame, followed by a binary MP3 frame **only when** `redacted_audio` is not null. The parser holds the utterance until its audio arrives.
5. **Check and release.** Types, timings and tags are validated, and every message is rebuilt from checked fields. A tag that is not exactly an empty marker is a failure. The guard then queues the event for every sink. Each sink has its own queue and worker, so a slow caller socket does not delay the webhook.
6. **Finish.** After `done`, queued output is flushed and sinks are told how the call ended. The LLM hand-off runs only for completed calls.

**Tags.** A valid marker is exactly `<pii:category></pii:category>` or `<phi></phi>`, where the category is any run of characters that cannot break out of the tag (no whitespace, `<`, `>` or `/`). Velma's docs give no list of categories, and live it has returned `professional_license`, `account_balance`, `firstname`, `lastname` and `beneficiary`, so the pattern is deliberately loose: a category it refused would block every call that contains it. The gateway strips those, and if any `<pii`, `<phi` or `</p` fragment is left, the call fails. Unclosed (`<pii:ssn>123-45-6789`), mismatched, upper-case, padded (`<phi >`) and self-closing (`<pii:ssn/>`) tags all fail, because a value may be sitting next to them.

**Caller protocol.** Send the token as `Authorization: Bearer <token>`, then binary audio frames, then an empty text frame (`""`). Any other text frame is refused (`bad_request`). Raw audio (`mulaw`, `s16le`...) needs `audio_format`, `sample_rate` and `num_channels` in the URL, containers (`mp3`, `wav`...) must not send the last two, same as [Velma](https://docs.modulate.ai/api-reference/redaction/streaming). Optional: `language`, and `realtime=false` when streaming faster than real time. Redaction padding is a server setting callers cannot change.

| Gateway sends | Meaning |
| - | - |
| `{"type":"ready","call_id":"..."}` | The call is accepted. Send audio now. Velma is contacted once it arrives |
| `{"type":"utterance",...,"redacted_audio":{...}\|null}` | Redacted text. A binary MP3 frame follows only when `redacted_audio` is not null |
| `{"type":"done",...,"trailing_redacted_audio":{...}\|null}` | End of call. A binary MP3 frame follows only when it is not null |
| `{"type":"blocked","reason":"..."}` | The call failed closed. The socket then closes with code 4500. See below |

This is Velma's own frame shape, so a client written for Velma works against the gateway. Concatenate the binary frames in order to get the redacted MP3.

## When a call is blocked

The guard is the only path to a sink. When it trips, it releases nothing further for that call, the caller gets `{"type":"blocked","reason":"<reason>"}` and close code 4500, the webhook gets `call.completed` with `"status":"blocked"`, and the LLM hand-off is skipped. Output released before the trip stays released.

| Reason | What happened |
| - | - |
| `velma_unavailable` | Connecting failed or timed out, Velma refused the handshake (any HTTP status, including 401, 403 and 429), the stream dropped, or Velma closed with `1011` |
| `velma_auth` | Close `4001`, `4003` or `4004` |
| `velma_credits` | Close `4029` or `4031`: out of credits or over the monthly limit |
| `velma_capacity` | Close `4030`, or no free local stream slot within `CAPACITY_WAIT_SECONDS` |
| `velma_error` | Velma sent an error message |
| `bad_audio` | Close `1003`, or audio parameters Velma would refuse |
| `bad_params` | The caller's audio parameters failed the gateway's own checks |
| `protocol` | Velma sent something the gateway cannot pair or trust, such as a tag with content |
| `stall` | No `done` within `DONE_TIMEOUT_SECONDS` after the audio ended |
| `backlog` | Audio piled up past `MAX_BUFFERED_BYTES` |
| `idle` | The caller sent no audio for `IDLE_TIMEOUT_SECONDS` |
| `slow_caller` | Audio arrived below `MIN_AUDIO_BYTES_PER_SECOND` |
| `max_duration` | The call ran past `MAX_CALL_SECONDS` |
| `bad_request` | The caller sent something other than audio or the empty end marker |
| `internal` | A bug in the gateway |

## Webhook delivery

- Webhook posts are retried on network errors, 5xx and 429 (`WEBHOOK_RETRIES`, default 2). Each utterance carries a `sequence` number and `call.completed` carries `utterances`, so a receiver can tell when one is missing. **Receivers must de-duplicate on `(call_id, sequence)`:** a retry after a timeout can deliver the same utterance twice.
- A sink that cannot deliver (a dead webhook, a full disk) is logged as `sink_error` and does not affect the others. No sink receives anything unredacted.

## The leak test

`gateway-leaktest` is the check that gates the build. It streams the ten bundled clips (a slice of [VoicePII-Bench-EN](https://github.com/modulate-ai/VoicePII-Bench-EN), one planted value per clip) through a real gateway and searches everything the value could end up in: what the caller received, files, webhook bodies, LLM requests, the audit database, the logs, and with `--check-audio` the redacted audio re-transcribed by Velma.

A value is leaked if it appears whole (ignoring case, spacing and punctuation), if its digits appear in a run of four or more, or if a name or identifier only the value uses appears. A clip with **no redaction tag at all** is also reported, so a gateway that removed nothing cannot pass silently.

It also searches every surface for the **credentials**: the Velma key, the gateway token, and the LLM and webhook secrets. One of those in the logs fails the check, even when every planted value stayed out.

```bash
uv run gateway-leaktest                                    # mock Velma, exit 0 or 1
VELMA_API_KEY=... uv run gateway-leaktest --velma live --speed 1 --check-audio --report docs/results/live-leaktest.json
```

<p align="center">
  <img src="docs/images/leaktest.png" alt="gateway-leaktest against live Velma: 10 clips, 0 leaks" width="92%">
</p>

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the tests and the mock leak test on every push and pull request, and the live one on pushes when a `VELMA_API_KEY` secret is set. The key is visible to that one step only.

## Configuration

Everything is an environment variable. [`.env.example`](.env.example) lists every one. The main ones:

| Variable | Default | Purpose |
| - | - | - |
| `VELMA_API_KEY` | required | Velma key |
| `GATEWAY_TOKEN` | random | Callers and the audit API need it. At least 16 characters. A random one is printed at startup if unset. A configured one is never printed |
| `VELMA_MAX_STREAMS` | `3` | Local cap on concurrent Velma streams. Velma's default is 3 per model |
| `START_REDACTION_PADDING_MS` / `END_REDACTION_PADDING_MS` | `100` / `0` | Extra silence around each redacted range. Raise the end padding if trailing syllables survive |
| `OUT_DIR` | `out` | Transcripts, redacted MP3 and LLM summaries per call. Empty turns the file sink off |
| `WEBHOOK_URL`, `WEBHOOK_SECRET` | empty | One JSON POST per utterance and call end, no audio. HMAC-SHA256 in `X-Gateway-Signature` |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | empty | Hand the redacted transcript of a finished call to an OpenAI-compatible `/chat/completions` |
| `IDLE_TIMEOUT_SECONDS` / `MAX_CALL_SECONDS` | `30` / `3600` | Silent callers and over-long calls end and free their slot |
| `MIN_AUDIO_BYTES_PER_SECOND` / `RATE_WINDOW_SECONDS` | `200` / `10` | Minimum audio rate a caller must keep up. 0 turns the check off |
| `MAX_BUFFERED_BYTES` | `8388608` | Audio held while Velma connects or lags. Bytes, not chunks, because callers choose the chunk size. At least 262144 (one whole message) |
| `DONE_TIMEOUT_SECONDS` | `20` | How long Velma has to send `done` after the audio ends |
| `DB_PATH`, `LOG_LEVEL` | `gateway.db`, `info` | Audit log, log level. At `debug` the token, the Velma key and caller audio stay out of the logs (see Security). Websocket frames are still logged as truncated heads and tails, which hold no transcript text |

Bad values stop startup with one readable list: non-finite or non-positive timeouts, a port outside 1 to 65535, padding over 5000 ms, a `VELMA_STREAM_URL` that is not `ws://` or `wss://`, an unknown `LOG_LEVEL`, a `GATEWAY_TOKEN` under 16 characters, a `MAX_BUFFERED_BYTES` under one message. `.env` supports `export KEY=value` lines and `# comments` after a value.

### Audit log

SQLite in WAL mode. Per utterance: id, timings, speaker, language, character count, tag counts by category, audio window and lag. Never text, never audio. Read it with `GET /api/calls`, `/api/calls/{id}` and `/api/stats` (token required) and `GET /healthz`. Velma's streaming endpoint returns no `redaction_ranges` (only batch does), so the log holds tag counts and clip windows instead. Lag is recorded only for callers that stream in real time.

### Security

- **Token.** Send `Authorization: Bearer <token>`, compared in constant time, and use at least 16 characters. Browsers cannot set headers on a WebSocket, so `?token=` also works, but a token in a URL lands in proxy logs and browser history. The gateway's access log is off, and a filter on uvicorn's loggers masks `token=` and `api_key=` values and drops `Authorization` header lines and `BINARY` frame lines (caller audio), so at `info` the line is `WebSocket /ws?token=***` and at `debug` no header or audio line appears. The leak test runs the server with `main()`'s options at `debug` and fails if the token shows up in any log line, header or URL.
- **Velma key.** Lives in `.env` or the environment. Velma's WebSocket URLs carry it in the query string, so connection logs go through a logger that masks `api_key=` and drops audio bytes (checked at `debug` in the tests and by the live leak test). Errors are scrubbed, and a bad `VELMA_STREAM_URL` is rejected at startup before it can appear in an exception.
- **Webhooks.** Verify `X-Gateway-Signature` against the raw body.
- Rotate any key pasted into a chat, ticket or commit.

## Repository layout

| File | Role |
| - | - |
| `src/redaction_gateway/protocol.py` | Pairing of Velma's JSON and binary frames, tag checks. Pure code, no I/O |
| `src/redaction_gateway/guard.py` | The fail-closed guard and the per-sink queues. The only path to a sink |
| `src/redaction_gateway/session.py` | One call: inbox, Velma stream, watchdog |
| `src/redaction_gateway/velma.py` | Velma client, parameter rules, close-code mapping, stream pool, key-masking logger |
| `src/redaction_gateway/sinks.py` | Caller echo, files, webhook, LLM hand-off |
| `src/redaction_gateway/errors.py` | Failure kinds |
| `src/redaction_gateway/config.py`, `__main__.py` | Settings and their validation, `redaction-gateway` entry point and `.env` loader |
| `src/redaction_gateway/app.py`, `store.py` | `/ws` and `/api/*`, SQLite audit log |
| `src/redaction_gateway/leak.py`, `leaktest.py` | Leak detection and the CLI that fails the build |
| `src/redaction_gateway/mock_velma.py`, `harness.py`, `client.py`, `replay.py` | Mock Velma, in-process stack for tests and CLIs, test caller, replay CLI |
| `src/redaction_gateway/fixtures/` | Ten VoicePII-Bench-EN clips, see [SOURCES.md](src/redaction_gateway/fixtures/SOURCES.md) |
| `docs/images/src/*.html`, `scripts/render-images.sh` | Sources of the banner, pipeline infographic and screenshots, and the script that renders them to `docs/images/*.png` |

## Tests

```bash
uv run pytest -q
```

175 tests in about 40 seconds, no network: frame pairing, tag and category rules, parameter and config rules, the stream pool, the guard and per-sink queues, sinks and webhook retries, the audit store, `.env` loading, the uvicorn log filter against a real debug-level server, key-not-in-logs, and end-to-end calls through the real HTTP and WebSocket stack against the mock Velma, including call limits, tokens, and the leak test on clean output and on a planted value or credential.

## Results

### Verified

| Item | How |
| - | - |
| Pairing, tags, parameter rules, guard, config, leak detection, store, `.env` | Unit tests |
| Ingest, every sink, limits, audit log | End-to-end tests against a **mock** Velma that follows the documented frames and close codes |
| **Live Velma streaming redaction** (MP3 input) | `gateway-leaktest --velma live --speed 1 --check-audio`, all 10 clips, 2026-12-09. 0 of 10 planted values came out anywhere, including the re-transcribed redacted audio. The Velma key and gateway token appeared in no output or log line, even at `debug` or with the token in the URL. All 10 clips had a redaction tag |
| **Live latency** | Lag after the end of speech over 19 utterances: p50 1969 ms, p95 2669 ms, max 2963 ms. It includes Velma ending the utterance at a pause and the connection set-up on every call. Run-to-run spread is about 10 percent. Report: [docs/results/live-leaktest.json](docs/results/live-leaktest.json) |
| **A non-editable install** | `pip install .` in a fresh venv, then `gateway-replay PLN-01` and `gateway-leaktest` run outside the checkout |

### Not yet verified

| Item | Why |
| - | - |
| Accuracy beyond ten clips | One value per clip proves the pipeline, not detection quality. Run your own audio |
| Phone and noisy audio | The fixtures are clean synthetic speech |
| Concurrency above 3 | Needs a key with a raised cap |
| The Docker image and the CI workflow | Written and reviewed, not run: no Docker daemon or GitHub Actions run was available |

Velma named categories differently from the mock (`<pii:professional_license>`) and split `my spouse Anna Kowalski` into `firstname`, `lastname` and `beneficiary` tags, leaving the word "spouse" in the text.

## Limitations

- **Redaction is probabilistic.** All entity types Velma detects are redacted. Per-entity choice is not available.
- **Padded ranges.** Silenced audio can be wider than the words (defaults: 100 ms before, 0 after).
- **Up to 100 ms shorter.** When under 100 ms of audio trails the last utterance, Velma does not return it.
- **Silence suppression looks slow.** A source with Opus DTX sends about one byte every 0.4 s while quiet, which is below `MIN_AUDIO_BYTES_PER_SECOND`. Set it to `0` for such a source.
- **Cost.** Every second of audio sent spends Velma credits.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Links

- [Velma docs](https://docs.modulate.ai) · [PII/PHI Redaction](https://docs.modulate.ai/get-started/pii) · [Streaming API](https://docs.modulate.ai/api-reference/redaction/streaming)
- [Modulate's PII/PHI redaction model](https://www.modulate.ai/blog/velma-pii-phi-redaction-model) · [Pricing](https://www.modulate.ai/api-pricing)
- Related Modulate repos: [VoicePII-Bench-EN](https://github.com/modulate-ai/VoicePII-Bench-EN) (the benchmark the test clips come from) · [velma-browser-streaming-example](https://github.com/modulate-ai/velma-browser-streaming-example) · [velma-mcp](https://github.com/modulate-ai/velma-mcp)

## Licence

MIT. See [LICENSE](LICENSE). Velma is a trademark of Modulate. The test clips are CC-BY-4.0, see [SOURCES.md](src/redaction_gateway/fixtures/SOURCES.md).
