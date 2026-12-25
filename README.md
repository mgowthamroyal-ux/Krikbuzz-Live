# Krikbuzz Live

A real-time T20 cricket match centre built for the **AccioJob India AI Open**. One FastAPI worker runs a continuous India vs. Australia chase, broadcasts every delivery over WebSockets with ordered missed-ball recovery, powers fan predictions and moderated live chat, generates grounded ball-by-ball commentary using Google Gemini, and supports offline scorecard viewing as an installable Progressive Web App (PWA).

---

## Real cricket scores

Start the FastAPI server and open **Live scores** in the desktop header or **Scores** in the mobile navigation. The tabs show live matches, upcoming fixtures and recent results in Indian Standard Time. When no match is live, the Live tab shows the next fixtures or latest results. Close the panel to return to the India vs Australia demo. Predictions, chat, commentary and Ask the Match remain tied to that demo.

[Powered by SportScore](https://sportscore.com/). Keep this credit visible in the scores panel. No separate API key is required. Coverage and timing depend on the provider. Only matches marked live by the provider get a live badge.

Tap a match in any tab or use Enter on a focused card. The back arrow and Escape return to your place in the list. The close button returns to the app. Upcoming matches show the start time in IST.

For live matches and results, the app opens the summary immediately. It requests overs and player figures from `/api/cricket/scorecard` only for the selected fixture. The server checks the teams, start time, status and scores because the same SportScore link can cover more than one meeting. It shares the response for up to a minute while the score is unchanged. Missing player figures leave the summary available. RR is the run rate per six legal balls, calculated when the feed includes overs and a single innings score.

- The server combines the cricket widget and UTC calendar days from yesterday through the next two days. Each request returns up to 50 matches. Overlapping fixtures are listed once.
- The visible panel checks every minute. All viewers share one server cache per worker for 60 seconds. No polling runs when the panel is closed or the tab is hidden.
- A partial response gets a warning. When both current feeds fail, the server can return a labelled snapshot for up to ten minutes. Without a recent snapshot it returns HTTP 503. The app never substitutes demo scores.
- The browser can keep the last visible scores on screen during a disconnect. It checks again on reconnect. The real match feed requires an internet connection and is excluded from offline storage and the standalone preview.
- During a delay, reopening the panel can show the last list and player figures for up to ten minutes. The page remembers up to 12 scorecards in memory. Reuse requires the same teams, start time, match status and both scores. Saved figures are labelled with the time they were received. Reloading the page clears them.
- If only player figures fail, the direct button retries that match without replacing the full list.
- If the scores request fails or the server returns a delayed snapshot, tap **Load directly from SportScore** while online. This lets your browser request a shorter match list and selected scorecards directly from SportScore without sending cookies or a referrer. Closing the panel or a failed direct refresh restores the normal server route.

---

## Features

- **Authentication & roles** — Fan signup, login, logout, bearer-token sessions stored as SHA-256 hashes, `scrypt` password hashing with per-user salts, and server-side `fan` / `admin` permissions. Public signup always assigns the `fan` role.
- **Live match feed & data model** — Continuous demo T20 chase (`124` deliveries: `120` legal balls, `3` wides, `1` no-ball, `4` wickets, `183` total runs) advancing every `2.8` seconds with monotonic sequence numbers across repeating cycles. Computes runs, wickets, overs, CRR, and RRR accurately on the server.
- **Real-time WebSocket broadcasting & recovery** — Streams live deliveries, commentary updates, chat messages, and leaderboard standings over `/ws`. Reconnecting clients send `?since=<seq>`; the server replays missed balls in order up to a captured watermark before flushing live queued events.
- **Predictions & live leaderboard** — One prediction per fan per over (`0–5`, `6–10`, or `11+`), enforced by the database primary key and locked the moment the over starts. Awards `+10` points for an exact match, `+3` for an adjacent range, and `0` otherwise.
- **Moderated fan chat** — Real-time chat capped at `5` attempts per `10` seconds per fan, combining a local word-list check with optional Gemini moderation (fails closed with HTTP `422` when a configured moderation request fails).
- **Grounded Gemini AI features** — Asynchronous, non-blocking Gemini commentary generation validated against actual delivery facts (never inventing players, shot directions, fielding positions, or stats), cached in SQLite under `generated_v1` with exponential backoff and accurate fixture fallback. *Ask the Match* answers questions strictly from stored deliveries and refuses unsupported queries.
- **Responsive UI & accessibility** — Mobile (`320px`–`430px`), tablet (`768px`), and desktop layouts with `>=40–44px` mobile tap targets, `16px` form inputs, visible keyboard focus styles, `aria-current="page"` navigation sync, and clean loading/empty/error states.
- **Bonus: Voice *Ask the Match* & Offline Scorecard PWA** — Browser speech input (`SpeechRecognition` / `webkitSpeechRecognition`), installable manifest & PNG icons, service worker shell caching (excluding `/api/*`, `/ws`, and `Authorization` requests), IndexedDB persistence for actual match deliveries, `OFFLINE` badge with last-updated timestamp, disabled interactive controls offline, and automatic single-socket reconnect.

---

## Technology Stack

| Layer | Technology |
|---|---|
| Backend | Python, FastAPI, Uvicorn (single worker), WebSockets |
| Database | SQLite (`WAL` mode, foreign keys enabled) |
| AI Integration | Google Gemini API (OpenAI-compatible Chat Completions via `httpx`) |
| Config | `python-dotenv` (`.env` loaded before AI initialization) |
| Frontend | Vanilla HTML, CSS, JavaScript, custom bundled fonts & SVG sprite |
| Offline / PWA | Web App Manifest, Service Worker, IndexedDB |
| Auth & Security | `hashlib.scrypt`, per-user random salt, SHA-256 session token hashes |
| Tests | Python `unittest`, FastAPI `TestClient`, mocked `httpx` responses |

---

## Architecture

```mermaid
flowchart LR
    Browser["Web / PWA Client (HTML, CSS, JS)"]
    SW["Service Worker (app shell cache only)"]
    IDB["IndexedDB (saved scorecard + seq)"]
    API["FastAPI Server (server.py, 1 worker)"]
    API -->|"Read-only scores"| Scores["cricket_scores.py · SportScore"]
    Clock["Match Simulator (every 2.8s)"]
    WS["WebSocket Hub (/ws?since=seq)"]
    DB["SQLite WAL (users, sessions, balls, predictions, chat, commentary_cache)"]
    AI["match_ai.py (validation + backoff)"]
    Gemini["Google Gemini API (OpenAI-compatible)"]

    Browser <-->|"App shell (offline-safe)"| SW
    Browser <-->|"Actual deliveries"| IDB
    Browser -->|"REST /api/* (auth, picks, chat, ask)"| API
    Browser <-->|"WS /ws (replay + live)"| WS
    Clock -->|"persist + settle"| DB
    Clock -->|"immediate ball event"| WS
    Clock -.->|"async background task"| AI
    API <--> DB
    API --> WS
    API --> AI
    AI <-->|"validated cache"| DB
    AI -.->|"HTTPS POST (non-blocking)"| Gemini
```

---

## Installation Instructions

### Windows (PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

*(Note: README previously recommended Python 3.11 or 3.12; development and verification also ran on Python 3.14.10.)*

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python server.py
```

Open `http://127.0.0.1:8000`. Sign up through the profile icon to predict or chat. To promote an existing local account to admin (or back to fan):

```bash
python admin.py your-email@example.com admin
```

Sign out and back in after changing a role.

To rebuild the standalone offline design preview (`Open-Krikbuzz.html`, excluded from Git):

```bash
python make_preview.py
```

---

## Environment Variables

Configure these in the server environment or in a local `.env` file (excluded from Git via `.gitignore`). **Never commit secret values.**

| Variable | Description |
|---|---|
| `AI_URL` | Full HTTPS OpenAI-compatible chat completions endpoint (for Gemini: `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions`) |
| `AI_MODEL` | Model identifier (for example: `gemini-3.5-flash-lite`) |
| `AI_KEY` | Provider API secret stored only in the server environment or local `.env` |
| `DB_PATH` | Optional filesystem path for the SQLite database file (recommended on a persistent disk in production) |
| `PORT` | Optional listening port (defaults to `8000`) |

When `AI_URL`, `AI_MODEL`, or `AI_KEY` is missing, `match_ai.ENABLED` stays `False` and the server falls back cleanly to fixture commentary, rule-based *Ask the Match* answers, and the local chat word-list filter.

---

## API Endpoints

| Method / Protocol | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/health` | Health check (`{"status":"ok"}`) |
| `POST` | `/api/auth/signup` | Create a fan account, return bearer token and user |
| `POST` | `/api/auth/login` | Authenticate user, return bearer token and user |
| `POST` | `/api/auth/logout` | Revoke the current bearer session |
| `GET` | `/api/cricket/scores` | Real matches grouped into `live`, `upcoming`, and `finished` with `checked_at`, `partial`, and `stale` |
| `GET` | `/api/matches` | Match summary with latest delivery snapshot |
| `GET` | `/api/matches/demo/balls?since=0` | Ordered delivery history after sequence `since` |
| `POST` | `/api/matches/demo/simulate` | Admin-only extra delivery |
| `POST` | `/api/matches/demo/predictions` | Submit next-over prediction (`innings: 2`, `over`, `bucket`) |
| `GET` | `/api/matches/demo/predictions` | Current fan's predictions for the active cycle |
| `GET` | `/api/matches/demo/leaderboard` | Fan rankings and points |
| `GET` | `/api/matches/demo/chat` | Latest 100 chat messages |
| `POST` | `/api/matches/demo/chat` | Post moderated chat message (`5` attempts / `10 s`) |
| `POST` | `/api/matches/demo/ask` | Grounded Q&A over stored deliveries |
| `WS` | `/ws?matchId=demo&since=0&ui=1` | Ordered replay followed by live balls, commentary, chat, and standings |
| `GET` | `/manifest.webmanifest` | PWA Web App Manifest |
| `GET` | `/sw.js` | Service Worker (`Service-Worker-Allowed: /`, `Cache-Control: no-cache`) |

Interactive HTTP request/response schemas are available at `/docs` on the running server.

---

## WebSocket & Reconnection Mechanism

1. Each delivery in `server.py` gets a strictly increasing integer `seq` that persists in SQLite and never resets across demo chase loops.
2. When a client connects to `/ws?matchId=demo&since=<last_seq>&ui=1`, the server registers the client's send queue and captures `watermark = live["seq"]` in a single uninterrupted event-loop turn.
3. The server replays all stored balls with `since < seq <= watermark` in ascending order, sends `{"type":"ready"}` when `ui=1`, and then flushes queued live messages in order.
4. On the client, `onBall()` ignores any ball with `seq <= lastSeen` (preventing duplicates) and triggers a reconnect on any sequence gap. Slow clients whose queues overflow are disconnected cleanly (`1013`) so they can replay from their last seen sequence.

---

## Gemini AI Integration

- **Non-blocking generation:** `advance()` persists and broadcasts each ball immediately before spawning `enrich(b)` in the background. Live scoreboard updates never wait on Gemini.
- **Strict grounding validator:** `generate_commentary(b)` passes only factual ball fields (`batter`, `bowler`, `label`, `runs`, `extra`, `wicket`, `legal`, `total`, `wickets`). `validate_commentary()` checks single-sentence formatting, allowed player names, outcome consistency (`0/1/2/3/4/6`, `wide`, `no-ball`, `wicket`), numeric accuracy, and blocks invented shot directions, fielding positions, dismissal methods, or match statistics.
- **Caching & deduplication:** Validated sentences are cached in SQLite `commentary_cache` under `choice='generated_v1'` keyed by model + delivery facts (excluding legacy template-selection entries). Concurrent requests for identical deliveries share one in-flight task via `inflight_narration`.
- **Rate limits & fallback:** HTTP `429` (honouring numeric `Retry-After`), HTTP `5xx`, and timeouts trigger exponential backoff (`2 s` to `60 s`) and fall back accurately to fixture commentary.
- **Ask the Match & moderation:** *Ask the Match* handles common intents locally and uses Gemini only to classify unmatched questions; all numbers are computed on the server. Chat moderation combines regex filtering with Gemini review and fails closed when enabled.

---

## Offline PWA & Voice Features

- **Installable PWA:** Includes `dist/manifest.webmanifest` (`display: "standalone"`), `dist/assets/icon-192.png`, `dist/assets/icon-512.png`, `dist/assets/k.svg`, and `apple-touch-icon`.
- **App-shell caching only:** `dist/sw.js` precaches the static UI, fonts, icons, and images (`krikbuzz-shell-v2`). It never intercepts or caches `/api/*`, `/ws`, non-`GET`, cross-origin, or `Authorization` requests.
- **Offline scorecard:** `dist/app.js` saves actual received deliveries (never credentials, tokens, or private user data) to IndexedDB (`krikbuzz-offline`). Reopening offline displays the saved scorecard, an **`OFFLINE`** badge, and the exact last-updated timestamp while disabling predictions, chat, *Ask the Match*, sign-in submit, and admin simulation.
- **Auto-reconnect:** When connectivity returns, the client cancels backoff timers, reconnects a single WebSocket with `since=<saved_seq>`, restores missed deliveries in order without duplicates, and re-enables online features.
- **Voice Ask the Match:** When the browser supports `SpeechRecognition` or `webkitSpeechRecognition`, a microphone button populates the *Ask the Match* input using `en-IN` recognition (guarded while offline).

---

## Testing Results

### Automated unit & contract tests (isolated SQLite, `AI_KEY=""`, mocked AI)

Run locally with:

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

- The real scores update passed 21 tests on Python 3.12 in a local rerun. Seven tests in `test_cricket_scores.py` cover feed responses, duplicate matches, caching, connection failures and recovery. These tests use mocked provider responses.
- **Known test-environment flake:** `starlette 1.11.2` + `Python 3.14` intermittently raises `concurrent.futures._base.CancelledError` inside `TestClient.websocket_connect.__exit__` during teardown on `test_live_and_ordered_replay` / `test_chat_and_questions` (after their assertions execute). Both tests passed individually in prior runs, and live Uvicorn WebSocket connections are unaffected.
- **Syntax checks:** `node --check dist/app.js` (`0`), `node --check dist/sw.js` (`0`), `py_compile` on the Python modules (`0`).

### Real-time 50-client WebSocket performance test (local loopback `127.0.0.1`)

- Connected clients: `50 / 50`
- Deliveries received (`10` consecutive balls): `500 / 500`
- Average latency (from server `createdAt`): `16.46 ms`
- Maximum latency (from server `createdAt`): `31.30 ms`
- Missing deliveries: `0`
- Duplicate deliveries: `0`
- Out-of-order clients: `0`
- Reconnection recovery (`5` clients disconnected for `3` balls, reconnected with `since`): `5 / 5` restored in order before `ready`, no duplicates
- All deliveries within 1 second: `YES`

*(Loopback measurements reflect local machine performance; deployed internet latency depends on hosting region and client network.)*

### Live Gemini verification

- Single API connectivity test (`gemini-3.5-flash-lite`): HTTP `200`, response `"OK"`, `12` total tokens (`11` prompt + `1` completion).
- Live match observation (`5` consecutive deliveries, `seq 4877–4881`): `5 / 5` freshly generated by Gemini, passed `validate_commentary()`, pushed asynchronously via WebSocket, and cached under `generated_v1` (with `105` legacy template rows excluded). Zero invented statistics.

### Live PWA endpoint check

- `/api/health`: `200` (`{"status":"ok"}`)
- `/manifest.webmanifest`: `200` (`application/manifest+json`)
- `/sw.js`: `200` (`Service-Worker-Allowed: /`, `Cache-Control: no-cache`)
- All `3` PWA icons and all `13 / 13` precached shell assets verified on disk and via HTTP `200`.

### Pending manual browser checks

Visual pixel rendering across `320px`, `360px`, `390px`, `430px`, `768px`, and desktop, microphone voice capture, desktop/mobile PWA install prompts, and an interactive DevTools Offline → Close → Reopen → Online walkthrough remain to be confirmed manually in a browser (and again on the deployed HTTPS URL).

---

## Deployment Instructions

Use a Python host that supports WebSockets and a persistent disk:

- **Build command:** `python -m pip install -r requirements.txt`
- **Start command (also in `Procfile`):** `python -m uvicorn server:app --host 0.0.0.0 --port $PORT --workers 1`
- **Environment variables:** Set `DB_PATH` to a file on the mounted persistent disk, plus `AI_URL`, `AI_MODEL`, and `AI_KEY` if enabling Gemini.
- **Important:** Run exactly **one worker and one replica** because the match clock, SQLite database, and WebSocket broadcast fan-out live in a single process.

After deploying, verify `/api/health`, `/manifest.webmanifest`, `/sw.js`, live WebSockets, AI commentary, reconnect recovery, and mobile layout over HTTPS in a private window.

---

## Author

**MUDDAKKA GARI GOWTHAM ROYAL**
