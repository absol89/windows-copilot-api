

# Windows Copilot API: a free LLM API powered by Microsoft Copilot

![Windows Copilot API — a free, OpenAI-compatible API for your Microsoft Copilot account](assets/windows-copilot-api-banner.png)

**Using your own Microsoft Copilot account.** No API key, no credits, no paid plan: it turns the free chat at [copilot.com](https://copilot.com) (formerly copilot.microsoft.com) into an API you can call from code.

You can use it in two ways:

- 🐍 **As a Python library:** just call `client.chat("Hi")`. Supports streaming and multi-turn conversations.
- 🔌 **As a local OpenAI-compatible API:** runs a server at `http://localhost:8000/v1` that speaks the OpenAI format, so the official `openai` SDK (and any OpenAI-compatible app) works as a drop-in, with `localhost` in place of OpenAI.

You sign in once in a browser with your Microsoft **or Google** account; your session is saved and refreshed automatically after that.

### CopilotEve gateway integration (ParadigmEve 2.4.7 development)

CopilotEve can serve an optional loopback-only, OpenAI-compatible local gateway
without starting a browser automatically. Run python app.py or the bundled
CopilotEveGateway.exe; GET /health and GET /v1/capabilities work before
sign-in and report that authentication is still required.

Interactive gateway authorization is **explicit**: run python -m copilot login
or CopilotEveGateway.exe --login on Windows. This authorization uses its
own persistent browser context, **not the user's ordinary Edge/Chrome profile**.
ParadigmEve selects the gateway-owned **Microsoft Edge** private profile for
Copilot authorization, regardless of the ordinary Eve Browser preference.
Opening the model picker or selecting the Copilot provider is passive and
does not launch a browser; only an explicit Sign in/Reconnect action opens
Edge. A normal Copilot website login does **not** authorize the gateway.
No browser cookies are silently imported or scraped.

GET /v1/models lists the baseline Auto, Quick response and Think deeper
modes, plus named models previously declared for the **same gateway account**.
POST /v1/capabilities/models takes observed picker labels (for example Auto
and GPT 5.6 Think deeper). This is a local declaration, not proof of Microsoft
entitlement; actual routing remains subject to the signed-in account. Unknown
model names are rejected, and changing accounts invalidates the previous
account's discovered named-model menu.

Each chat request's model now drives the Microsoft tone field rather than
being an ignored label. Work-account chat is **fail-closed** until the gateway
has verified the account tenant and observed its license/scenario routing.
It never substitutes consumer-Free routing for an unverified organization
account. This is a development integration; Microsoft 365 enterprise tenant
  acceptance remains to be tested on a licensed account.

For a work or school account, the gateway authorization window may ask you to
send one ordinary Copilot question before it closes. The question establishes
the actual Chathub license/scenario route; a bare account token does not prove
this. No question is sent automatically, and an unverified organization
session is not marked ready.

For independent state storage set COPILOT_SESSION_DIR to an app-owned private
folder. To use installed Edge or Chrome for *gateway authorization* set
COPILOT_BROWSER_CHANNEL=msedge or chrome. This still uses a gateway-owned
persistent browser context, not the user's daily browsing profile.
The gateway enables Edge's Chromium process sandbox during interactive sign-in;
it does not require disabling the browser sandbox to capture authorization.
Managed-device policies that prohibit browser automation or remote debugging
may still prevent this unofficial gateway from working. Human-verification
challenges remain for the account holder to complete manually.

The interface is unofficial and is not a Microsoft-supported Copilot API.

**ParadigmEve C12 conversation continuity (local source development):** non-streaming
and streaming `/v1/chat/completions` accept `conversation_id` to continue the
same Microsoft conversation; the response includes that ID. The gateway also
accepts `expected_account_fingerprint` (an opaque SHA-256 scope returned by
`/health`) and refuses an account switch before submitting a request to
Microsoft. No access token, OID or email is returned as account identity.
The host must durably bind returned IDs to its own session and refuse ambiguous
retries; the gateway does not infer a conversation from recent Chrome tabs.

**C23 account continuity repair (local debug candidate):** when refreshing an
access token for the same account, preserve the tenant, license and route
observed in the Microsoft Chathub session. The OAuth anchor tenant is not a
substitute for that route. Background recapture must not replace a saved
different account or route, and any contradictory renewed token OID is
rejected before sending. The host offers an explicit private-Edge reconnect
to the *original* account for old account-bound conversations; failed turns
are never automatically replayed. Packaging and installed acceptance remain
separate from source tests.

> **Unofficial project.** Not affiliated with or endorsed by Microsoft. It automates the consumer Copilot web experience for personal use, so use it responsibly and within Microsoft's terms.

---

## Table of contents

- [Why use this?](#why-use-this)
- [Requirements](#requirements)
- [Setup (2 minutes)](#setup-2-minutes)
- [Run with Docker (optional)](#run-with-docker-optional)
- [Usage 1: In Python (no server)](#usage-1-in-python-no-server)
- [Usage 2: As an OpenAI-compatible server](#usage-2-as-an-openai-compatible-server)
- [Command line](#command-line)
- [Concurrency & stress test](#concurrency--stress-test)
- [Rate limiting](#rate-limiting)
- [Project layout](#project-layout)
- [Notes & limitations](#notes--limitations)
- [Troubleshooting](#troubleshooting)
- [Collaboration & support](#collaboration--support)
- [License](#license)
- [Star History](#star-history)

---

## Why use this?

- **Free:** uses your normal signed-in Copilot, no API billing.
- **Drop-in OpenAI replacement:** point any OpenAI client at `localhost` and it just works.
- **Works everywhere you're signed in:** the signed-in path works even in regions where *anonymous* Copilot is blocked (e.g. India).
- **Streaming + conversations:** token-by-token output and multi-turn threads addressed by `conversation_id`.

---

## Requirements

- **Python 3.9+**
- A **Microsoft account** (the free one you use for Copilot is fine)
- Works on Windows, macOS, and Linux

---

## Setup (2 minutes)

```bash
# 1. Clone the project
git clone <your-repo-url>
cd Windows-Copilot-API
```

**2. Create and activate a virtual environment**

On **macOS / Linux**:

```bash
python3 -m venv venv
source venv/bin/activate
```

On **Windows** (PowerShell):

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
```

> On Windows you may need to allow script execution once: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`. In `cmd.exe` activate with `venv\Scripts\activate.bat` instead.

**3. Install dependencies and sign in**

```bash
# Install dependencies
pip install -r requirements.txt

# Install the browser Playwright needs (one-time)
playwright install chromium

# Sign in once: a browser opens, log into your Microsoft or Google account
python -m copilot login
```

The browser **closes by itself** once sign-in is detected — you don't need to press Enter or close it manually. Choose **Yes** if Microsoft asks whether to stay signed in. The steps are logged to `session/login.log` if anything goes wrong. That's it: your token is saved under `session/` (git-ignored, never shared) and reused on every run. **After this, no browser is used:** chatting and token renewal are plain HTTP.

> 🛠️ **Run into trouble during setup or your first run?** Head to the [Troubleshooting](#troubleshooting) section; the bundled diagnostic writes a shareable report.

---

## Run with Docker (optional)

Prefer a container? You can run the OpenAI-compatible server in Docker once you've signed in.

> **Sign in on the host first.** The login step above opens a *visible* browser, which can't run inside the headless container — so run `python -m copilot login` on your host to populate `session/`. The container mounts that folder and renews the chat token over plain HTTP. If the refresh token itself expires, re-run `python -m copilot login` on the host.

```bash
docker compose up --build
# -> Copilot OpenAI-compatible API on http://localhost:8000
```

The [docker-compose.yml](docker-compose.yml) maps port `8000` and bind-mounts your `session/` so the login persists across restarts. Tune `RATE_LIMIT_RPM` / `RATE_LIMIT_BURST` there. To run without Compose, build and pass the same bindings by hand:

```bash
docker build -t windows-copilot-api .
docker run --rm -p 8000:8000 -v "$(pwd)/session:/app/session" windows-copilot-api
```

---

## Usage 1: In Python (no server)

The simplest way if your code is already Python.

```python
from copilot import CopilotClient

client = CopilotClient()                 # loads your signed-in session

# Get a full reply
reply = client.chat("Say hello in one short sentence.")
print(reply.text)

# Continue the SAME conversation — pass the id back
reply2 = client.chat("And now in French?", reply.conversation_id)
print(reply2.text)

# Stream the answer as it's typed
for chunk in client.stream("Tell me a short joke"):
    print(chunk, end="", flush=True)
```

`chat()` returns the full text plus a `conversation_id`; pass that id back to keep the thread going, or omit it to start fresh. `stream()` yields the reply piece by piece.

👉 More: [examples/01_direct_chat.py](examples/01_direct_chat.py), [02_direct_conversation.py](examples/02_direct_conversation.py), [03_direct_stream.py](examples/03_direct_stream.py)

---

## Usage 2: As an OpenAI-compatible server

Start a local server that speaks the OpenAI API, so existing OpenAI tools and SDKs work unchanged.

```bash
python app.py
# -> Copilot OpenAI-compatible API on http://127.0.0.1:8000
```

Then point any OpenAI client at it (the API key is required by the SDK but ignored):

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="unused")

resp = client.chat.completions.create(
    model="copilot",
    messages=[{"role": "user", "content": "Hello!"}],
)
print(resp.choices[0].message.content)
```

Or call it with plain HTTP / `curl`:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"messages": [{"role": "user", "content": "Hello!"}]}'
```

**Endpoints**

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/v1/chat/completions` | Chat (supports `"stream": true` and an optional `"conversation_id"`) |
| `GET`  | `/health` | Gateway readiness, auth/account type and discovered model summary |
| `GET`  | `/v1/capabilities` | Tenant/license/scenario metadata and currently available models |
| `POST` | `/v1/auth/renew` | Renew the sign-in without a chat request or a window; reports `auth_state` |
| `POST` | `/v1/capabilities/models` | Persist model-picker labels explicitly observed for this signed-in account |
| `GET`  | `/v1/models` | OpenAI-compatible list of baseline and account-discovered Copilot modes/models |

Model ids are mapped to the M365 Copilot chat protocol's real `tone` value. The
baseline modes are Auto (`copilot`), Quick response (`quick`) and Think deeper
(`think-deeper`). Named models such as GPT or Claude variants are advertised
only after the signed-in account's picker has explicitly exposed a supported
label and a caller records that discovery through the capabilities endpoint.
Unknown labels are rejected rather than guessed.

The account routing captured at sign-in includes the Chathub tenant plus
license/scenario metadata when the web client exposes it. Consumer accounts
therefore keep the MSA route, while organization accounts can preserve their
own tenant routing instead of inheriting the consumer-Free defaults.

> Change the address with env vars: `HOST=0.0.0.0 PORT=8080 python app.py`.
>
> The server requires `COPILOT_GATEWAY_KEY` (32+ characters) and answers only requests signed with it, as specified in [server/auth.py](server/auth.py). Plain OpenAI clients cannot call it directly; Eve generates this key and sets it when it launches the gateway.

👉 More: [examples/04_server_http.py](examples/04_server_http.py), [05_server_stream.py](examples/05_server_stream.py), [06_server_openai_sdk.py](examples/06_server_openai_sdk.py)

---

## Command line

```bash
python -m copilot login          # sign in and save the session
python -m copilot ask "Hello!"   # quick one-shot question
```

---

## How the session works

Copilot moved from copilot.microsoft.com to **copilot.com**, which runs on the
Microsoft 365 Copilot backend. The bridge talks to it directly over HTTP — a
WebSocket to `substrate.office.com` (see [copilot/protocol.py](copilot/protocol.py)) —
authenticated with your signed-in chat token:

For organizational accounts, the gateway uses the `copilot.cloud.microsoft`
chat WebSocket origin and unquoted `source=officeweb`, matching a captured
Microsoft 365 Copilot Chat connection with the `Starter` license and
`OfficeWebIncludedCopilot` scenario. The consumer route remains unchanged.
This compatibility adjustment has offline tests, but **does not establish
successful live chat or approval for use with company data**; organizational
use must follow the organization's IT/security policies. A failure on a first
request can leave its conversation identity uncertain; do not replay it.

### Eve C22 debug-only organizational chat diagnostics

The gateway generates a *local* 12-character diagnostic ID for each request
and appends that ID to errors shown in Eve. **Only the Eve `-debug` build**
passes `COPILOT_DEBUG_LOG=1` to write bounded metadata-only JSON-lines logs to:

`%APPDATA%\ParadigmEve\copilot-gateway\session\diagnostics\gateway-debug.jsonl`

Actual location is the gateway's `COPILOT_SESSION_DIR/diagnostics/gateway-debug.jsonl`.
View the last 40 events on that computer using PowerShell:

```powershell
$log = Join-Path $env:APPDATA 'ParadigmEve\copilot-gateway\session\diagnostics\gateway-debug.jsonl'
if (Test-Path $log) { Get-Content $log -Tail 40 }
```

Events identify an isolated diagnostic ID, account class (consumer/work),
new/existing conversation, request-ID shape, connection stage, and fallback
decision. **Never** log content, Microsoft user/account/tenant IDs, cookies,
tokens, prompt text, WebSocket URLs, or upstream error text. The log rotates
when it reaches 512 KiB. **Unset, `0`, or anything except exact `1` disables
logging.** Full-request capture separately requires a fresh, manually armed
marker and the same debug flag. Dev/shipping Eve cannot write a capture and
refuses reuse of an already-running debug gateway. Older debug files are not
deleted automatically; the separate auth cache is outside this toggle.

Fallback policy: only a verified HTTP 401/403 when **opening** the socket
allows *one* account-checked token refresh and retry. After chat transmission,
timeout, partial reply, or unknown outcome, the log records `no_replay`; Eve
must start a new chat. Enterprise requests never fall back to consumer routes
or another Microsoft account. A local mocked protocol test does not prove
Microsoft will accept the route; first live test must be an authorized,
non-sensitive new chat.

- **At sign-in:** `python -m copilot login` captures the chat token (valid ~8
  hours) and a refresh token into `session/token.json`.
- **When the token expires:** it's renewed over plain HTTP with the refresh
  token, transparently, in well under a second.
- **If the refresh token expires too:** the bridge re-mints it once from your
  signed-in browser profile, headlessly; if that profile is signed out, run
  `python -m copilot login` again. The **server** never opens a window: it
  returns an error telling you to sign in.

---

## Concurrency & stress test

The server bridges a **single** signed-in Copilot account, and Copilot's chat
socket doesn't tolerate concurrent conversations from one process. So the server
**serializes** upstream calls: parallel HTTP requests queue behind a lock and run
one at a time (see [server/api.py](server/api.py)). This is intentional, and it
means throughput is sequential, not parallel.

You can measure where it breaks with the included stress test, which fires a
batch of simultaneous requests and **doubles the batch size every successful
round** until the first error:

```bash
# Start the server in one terminal
python app.py

# Ramp concurrency in another (1 → 2 → 4 → 8 → …)
python tests/stress.py
python tests/stress.py --max 64 --timeout 120 --url http://localhost:8000
```

**Sample run** (one signed-in account):

| Concurrency | Result | Wall time | Latency (min / median / max) |
| --- | --- | --- | --- |
| 1 | ✓ all ok | 3.7s | 3.7 / 3.7 / 3.7s |
| 2 | ✓ all ok | 4.6s | 3.4 / 4.6 / 4.6s |
| 4 | ✓ all ok | 8.3s | 3.7 / 6.7 / 8.3s |
| 8 | ✗ 1 failed (`HTTP 502`) | 13.3s | 3.5 / 9.7 / 13.3s |

**Highest fully-successful concurrency: 4.** Wall time roughly doubles each round
while *minimum* latency stays flat (~3.5s) — the signature of a serialized queue:
one request runs immediately, the rest wait their turn. The failure at 8 is an
upstream `502` (Copilot rejecting requests under load), not a server crash or
timeout — so the exact break point is flaky and may vary between runs.

> Takeaway: keep concurrent in-flight requests low (≈ 1–4). This is a personal
> bridge, not a high-throughput gateway — and please don't hammer your account.

---

## Rate limiting

Concurrency (above) is *how many at once*; the **rate limit** is *how many per
minute, sustained*. Microsoft publishes none for consumer Copilot, so the bridge
enforces a self-imposed one with a [token bucket](server/ratelimit.py): it caps
accepted requests per minute and returns a standard `429` + `Retry-After` when
you exceed it. Two env vars tune it:

| Env var | Default | Meaning |
| --- | --- | --- |
| `RATE_LIMIT_RPM` | `12` | Requests/minute the bridge accepts. `0` disables the limit. |
| `RATE_LIMIT_BURST` | `4` | How many requests may go back-to-back before pacing kicks in. |

```bash
RATE_LIMIT_RPM=20 RATE_LIMIT_BURST=5 python app.py   # raise it; 0 to disable
```

The default 12 rpm sits safely below the ~15 rpm where a single account starts
seeing upstream `502`s. To find *your* ceiling, run the server with the limiter
off (`RATE_LIMIT_RPM=0`) and push the probe until failures appear:

```bash
python tests/ratelimit.py --rpm 20 --minutes 3
```

**On the client side, use exponential backoff.** Both `429` (bridge limit) and
the occasional `502` (Copilot upstream hiccup) are transient — retry with
growing delays (e.g. 1s, 2s, 4s) and they almost always clear. The official
`openai` SDK does this automatically and honours `Retry-After`; with plain HTTP,
add a few retries yourself.

---

## Project layout

| Path | What it does |
| --- | --- |
| [copilot/](copilot/) | The core library: `CopilotClient`, auth + token refresh, browser sign-in, HTTP driver, protocol |
| [server/](server/) | The FastAPI OpenAI-compatible server |
| [examples/](examples/) | Runnable examples for every feature ([examples/README.md](examples/README.md)) |
| [tests/](tests/) | Test scripts: the concurrency stress test ([tests/stress.py](tests/stress.py)) and the diagnostic & report tool ([tests/diagnostic.py](tests/diagnostic.py)) |
| [app.py](app.py) | Starts the server |

---

## Notes & limitations

- **Sign in once, then reuse.** The cached token refreshes automatically over HTTP; you only re-sign-in if the session fully expires.
- **Daily allowance.** The free copilot.com tier meters usage per day (the reply metadata shows a daily quota that resets at midnight UTC). Use it in moderation, and don't hammer it with automated bulk requests.
- **Text only for now.** Image input isn't supported on the new copilot.com backend yet.
- **Account-specific models.** The gateway always knows the three baseline Copilot modes and can persist additional named models only after they are observed for the signed-in account. A work/education tenant may expose a different set from a personal Free account.
- **Browser and gateway sessions are explicit.** This project keeps its own sign-in/token cache under `session/`. A host application may separately open copilot.com in the user's normal browser for SSO/model visibility, but it should not scrape that browser's credential store to populate this gateway.
- **The old /c/api transport is retired.** A legacy browser-driver experiment that only changed copilot.microsoft.com to copilot.com reached the new site but the old /c/api chat routes returned 405/not-found. Current main uses the M365 SignalR Chathub on substrate.office.com instead.
- **Roughly GPT-4 class.** On GPQA Diamond (198 graduate-level questions, closed-book) it scores **40.9%**, which puts it in the GPT-4 family rather than the reasoning tier (o1/o3). Measured with [tests/gpqa_bench.py](tests/gpqa_bench.py).
- **Your session is private.** Everything in `session/` (browser profile + tokens) stays on your machine and is git-ignored.

---

## Troubleshooting

If sign-in or requests fail, first re-run `python -m copilot login`. If that
doesn't help, run the diagnostic — it writes a shareable report.

```bash
python tests/diagnostic.py                # browser capture + report
python tests/diagnostic.py --report-only  # headless/VPS: report only, no browser
```

The default run opens a browser on the same `session/profile/` the bridge uses
and asks you to send one short message; it captures the chat protocol to
`session/ws_capture.log` (a clean turn shows `update` frames with
`writeAtCursor` text, then a `"type":3` completion). That's what's needed to
follow a protocol change on Microsoft's side.

It also writes `session/diagnostic_report.txt` — environment, the *shape* of your
session (token presence/length/expiry, never the values), a live chat probe, and
redacted log tails. Access tokens, cookies, OAuth codes, and emails are redacted
before anything is written, but your message and the reply appear as plain text,
so skim it before attaching it to a GitHub issue.

---

## Collaboration & support

Need a hand getting this running? Open a [GitHub issue](../../issues) for bugs (for setup/auth problems, attach the redacted `diagnostic_report.txt` from `python tests/diagnostic.py`), start a [discussion](../../discussions) to share ideas, or send a pull request.

And if you're working on something interesting, or looking for someone to build it, I'm always open to a chat. Feel free to reach out:

- X: [@sums001](https://x.com/sums001)
- Email: [devsum0101@gmail.com](mailto:devsum0101@gmail.com)
- Discord: `sum_s_s`

---

## License

Released under the [MIT License](LICENSE). As this is an unofficial project, you remain responsible for complying with Microsoft's terms of service.

---

## Star History

<a href="https://www.star-history.com/?repos=sums001%2FWindows-Copilot-API&type=timeline&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=sums001/Windows-Copilot-API&type=timeline&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=sums001/Windows-Copilot-API&type=timeline&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=sums001/Windows-Copilot-API&type=timeline&legend=top-left" />
 </picture>
</a>
