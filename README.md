# Krikbuzz Live

[Open Krikbuzz Live](https://krikbuzz-live-yubq.onrender.com/) · [Architecture and data model](ARCHITECTURE.md) · [Setup](#installation-instructions) · [API reference](#api-endpoints) · [AI usage log](#ai-usage-log)

Krikbuzz Live is a cricket match centre built for the **AccioJob India AI Open**. The main screen runs a shared simulation of India chasing 183 against Australia. Fans can predict the next over, chat and ask questions about the chase. The separate **Live scores** panel shows real fixtures and player figures from SportScore.

## Test logins

| Role | How to try it | What to check |
| --- | --- | --- |
| Guest | Open the live link in a private window. No sign-in is needed. | Watch the demo advance, open **Scorecard**, then ask “How many runs does India need?” in **Ask the match**. |
| Fan | Open the profile circle, select **Create fan account**, enter a name, a unique test email and a disposable password of 8–128 characters. Select **Create account**. | Submit a prediction before the next over starts. Send a message and check it in another window. Sign out and sign in again with the same email and password. |
| Admin (local) | Create a second local fan account, then follow the role setup below. | Sign back in, open the profile and choose **Simulate one delivery**. Only admins can advance the clock manually. |

There are no pre-created accounts or shared passwords. Public registration always creates a fan. The hosted demo can take time to wake up. Accounts belong to the configured database. Switching to an empty database requires fresh signups.

## Feature status

| Area | Status and limits |
| --- | --- |
| Accounts and roles | Implemented. The server checks fan and admin permissions. |
| Match and WebSocket replay | Implemented for the demo chase. A new delivery arrives every 2.8 seconds while the server runs. Reconnecting viewers can catch up from their last sequence. |
| Predictions and leaderboard | Implemented for the demo. One pick per fan per over. During over 20, wait for the next chase to make a pick. |
| Fan chat | Implemented with rate limits and local filtering. Simple greetings work locally. During AI outages, fans can still send a limited set of cricket cheers and questions. The server asks them to retry messages that need review. |
| Commentary and questions | Implemented. With an AI provider configured, Gemini can generate commentary and classify questions. The server calculates match statistics. Local fallbacks work without a key. |
| Real scores | Implemented as a read-only view. Tap a live or completed match for details. Some fixtures lack player figures, and the provider can delay or limit requests. |
| Mobile, voice and offline access | Responsive UI and offline demo snapshot implemented. Voice input and installation depend on browser support. The last saved demo scorecard remains readable offline after a successful online visit. |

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

## Feature details

- **Authentication & roles** — Fan signup, login, logout, bearer-token sessions stored as SHA-256 hashes, `scrypt` password hashing with per-user salts, and server-side `fan` / `admin` permissions. Public signup always assigns the `fan` role.
- **Live match feed & data model** — Continuous demo T20 chase (`124` deliveries: `120` legal balls, `3` wides, `1` no-ball, `4` wickets, `183` total runs) advancing every `2.8` seconds with monotonic sequence numbers across repeating cycles. Computes runs, wickets, overs, CRR, and RRR accurately on the server.
- **Real-time WebSocket broadcasting & recovery** — Streams live deliveries, commentary updates, chat messages, and leaderboard standings over `/ws`. Reconnecting clients send `?since=<seq>`; the server replays missed balls in order up to a captured watermark before flushing live queued events.
- **Predictions & live leaderboard** — One prediction per fan per over (`0–5`, `6–10`, or `11+`), enforced by the database primary key and locked the moment the over starts. Awards `+10` points for an exact match, `+3` for an adjacent range, and `0` otherwise.
- **Moderated fan chat** — Each fan gets up to 5 attempts every 10 seconds. The server checks for abuse before saving or broadcasting a message. HTTP `422` covers blocked or empty messages, `429` covers the fan rate limit and `503` means the message still needs review. The browser keeps unsent text for editing or retry.
- **Grounded Gemini AI features** — Asynchronous, non-blocking Gemini commentary generation validated against actual delivery facts (checks for unsupported names, shots and statistics), cached in the database under `generated_v1` with exponential backoff and accurate fixture fallback. *Ask the Match* answers questions strictly from stored deliveries and refuses unsupported queries.
- **Responsive UI & accessibility** — Mobile (`320px`–`430px`), tablet (`768px`), and desktop layouts with `>=40–44px` mobile tap targets, `16px` form inputs, visible keyboard focus styles, `aria-current="page"` navigation sync, and clean loading/empty/error states.
- **Bonus: Voice *Ask the Match* & Offline Scorecard PWA** — Browser speech input (`SpeechRecognition` / `webkitSpeechRecognition`), installable manifest & PNG icons, service worker shell caching (excluding `/api/*`, `/ws`, and `Authorization` requests), IndexedDB persistence for actual match deliveries, `OFFLINE` badge with last-updated timestamp, disabled interactive controls offline, and automatic single-socket reconnect.

---

## Technology Stack

| Layer | Technology |
|---|---|
| Backend | Python, FastAPI, Uvicorn (single worker), WebSockets |
| Database | PostgreSQL via Psycopg for hosting, SQLite with write-ahead logging for local use |
| AI Integration | Google Gemini API (OpenAI-compatible Chat Completions via `httpx`) |
| Config | `python-dotenv` (`.env` loaded before AI initialization) |
| Frontend | Vanilla HTML, CSS, JavaScript, custom bundled fonts & SVG sprite |
| Offline / PWA | Web App Manifest, Service Worker, IndexedDB |
| Auth & Security | `hashlib.scrypt`, per-user random salt, SHA-256 session token hashes |
| Tests | Python `unittest`, FastAPI `TestClient`, mocked `httpx` responses |

---

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the component diagram, data model, prediction settlement, WebSocket replay example and design trade-offs.

---

## Installation Instructions

The test suite runs on Python 3.12. If you already have a local copy, open its root folder and skip the clone step.

```bash
git clone https://github.com/mgowthamroyal-ux/Krikbuzz-Live.git
cd Krikbuzz-Live
```

With `DATABASE_URL` empty, the server creates its SQLite tables on first start. To enable AI, copy [.env.example](.env.example) to `.env` before starting the server and set the three AI variables listed below. You can skip this step to try the local fallback.

### Windows (PowerShell)

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python server.py
```

Open [the local app](http://127.0.0.1:8000) and use the [test login instructions](#test-logins).

### Local admin role

Use the same project directory and database as the running local server. The role command changes the configured database. Leave `DATABASE_URL` empty for a local SQLite demo. Replace `your-email@example.com` with the email of the local account you created. Run the command for your platform in a second terminal.

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe admin.py your-email@example.com admin
```

**macOS or Linux**

```bash
.venv/bin/python admin.py your-email@example.com admin
```

Sign out and back in to refresh the profile. To restore fan access, repeat the command with `fan` as the last argument.

To rebuild the optional standalone design preview, run `python make_preview.py` with the virtual environment activated. It creates `Open-Krikbuzz.html`, which is excluded from Git. Use the running server to test sign-in, shared play and real scores.

---

## Environment Variables

Configure these in the server environment or in a local `.env` file (excluded from Git via `.gitignore`). **Never commit secret values.**

| Variable | Description |
|---|---|
| `AI_URL` | Full HTTPS OpenAI-compatible chat completions endpoint (for Gemini: `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions`) |
| `AI_MODEL` | Model identifier (for example: `gemini-3.5-flash-lite`) |
| `AI_KEY` | Provider API secret stored only in the server environment or local `.env` |
| `DATABASE_URL` | Optional private PostgreSQL connection string. Takes precedence over `DB_PATH`. Keep it in the host's environment settings. |
| `DB_PATH` | Optional SQLite path. Defaults to `krikbuzz.sqlite3` beside `server.py`. |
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
| `GET` | `/api/cricket/scorecard?slug=...&start=...` | Match a listed fixture and return its scorecard when available |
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

1. Each delivery in `server.py` gets a strictly increasing integer `seq` that persists in the configured database and never resets across demo chase loops.
2. When a client connects to `/ws?matchId=demo&since=<last_seq>&ui=1`, the server registers the client's send queue and captures `watermark = live["seq"]` in a single uninterrupted event-loop turn.
3. The server replays all stored balls with `since < seq <= watermark` in ascending order, sends `{"type":"ready"}` when `ui=1`, and then flushes queued live messages in order.
4. On the client, `onBall()` ignores any ball with `seq <= lastSeen` (preventing duplicates) and triggers a reconnect on any sequence gap. Slow clients whose queues overflow are disconnected cleanly (`1013`) so they can replay from their last seen sequence.

---

## AI usage log

The entries below summarize development requests and the checks used to evaluate the output. The in-app model has a separate role, described below.

| Tool | Development task | How the output was checked |
| --- | --- | --- |
| ChatGPT / Codex | Helped design the match centre and generate frontend and backend code, including the simulation, WebSocket replay, fan interactions and offline scorecard. | Compared the UI with the intended desktop and mobile layouts. Automated tests exercise delivery order, extra balls, duplicate picks, scoring and role checks. |
| Antigravity and its coding assistant | Helped apply local changes, run the server and tests, and troubleshoot commentary, text encoding and score updates. | Checked terminal results and browser output, including the Windows text rendering and match detail views. |
| ChatGPT / Codex | Generated patches and tests for the SportScore feed, result filtering, selectable scorecards and recovery during provider outages. | Checked fixtures against start times and scores. Tested missing figures, duplicate fixtures, delayed responses and retention of the last matching card. |
| ChatGPT / Codex | Drafted the architecture notes, setup template and reviewer steps. | Compared the documented routes, environment variables and database fields with the source. |
| ChatGPT / Codex | Reproduced a question about yesterday returning the current score. Drafted the question checks and regression tests. | Tested unsupported dates, teams, time windows and current-match questions, including the two-ball recap. |
| ChatGPT / Codex | Added optional PostgreSQL storage, adapted the admin script and wrote a restart test. | Tested with temporary SQLite and local PostgreSQL databases. Checked session recovery, chat, ordered deliveries, rollback and scoring after a retry. |
| ChatGPT / Codex | Investigated greetings rejected during AI failures and updated chat moderation. | Simulated provider limits, timeouts and invalid responses. Checked delivery in two local browser sessions and verified that blocked messages stayed out of chat. |
| ChatGPT / Codex | Reproduced a WebSocket cleanup race and protected the final wait for the send and receive tasks. | Added a regression test that failed before the fix. Checked repeated disconnects and verified that the host can still cancel the connection. |
| ChatGPT / Codex | Investigated provider rate limits, grouped commentary by over and added a persistent request budget. | Used a simulated provider to check both demo loops, partial replies, the chat fallback, and recovery after a rate limit. Tested database restarts with SQLite and local PostgreSQL. |
| ChatGPT / Codex | Added the score and over to match answers and included batters tied for the lead. | Replayed all 124 deliveries and checked the leading batters, six ties and refusals to predict a winner. |
| ChatGPT / Codex | Fixed a saved score showing as live when the browser reported a connection but the match feed was unreachable. | Reproduced the issue at 166/4, opened the scorecard offline and checked ordered replay in Chromium. |

## Gemini AI Integration

**Which match can I ask about?** The assistant uses the current India chase. Try “Who is the top scorer?”, “What did I miss?” or “How many runs does India need?”. The recap covers the last two deliveries. The live header keeps updating while each answer shows the score and over it used. The top scorer answer includes everyone tied for the lead. A vocabulary check rejects unsupported names, dates and other match contexts before keyword matching or model classification. This deliberately limits phrasing. If the app declines a valid question, try one of the suggested prompts.

The match clock saves and broadcasts each ball before doing any AI work. The scoreboard keeps moving during slow responses or outages.

- **Commentary.** The demo repeats a fixed 20-over fixture. With a viewer connected, a cache miss lets `generate_lines()` request one sentence per uncached delivery in that over, including extras. The model receives only fixture facts. Each reply must match its own delivery ID and pass `validate_commentary()` before reuse. Missing or invalid lines leave the fixture text in place. A later miss can retry incomplete coverage.
- **Replay.** Concurrent calls for the same over share one task. `commentary_cache` stores validated sentences under `generated_v1` using model and delivery facts. The server publishes each line only for a ball that has already gone live. With no viewers, the clock can reuse saved lines without requesting new ones.
- **Request limits.** Across this database the server allows 14 model attempts per rolling minute and 480 per rolling 24 hours. Within those totals, commentary can use at most 5 and 60, respectively. Question classification can use 4 and 90. Chat can use any remaining slots. Failed requests count. These limits cannot account for earlier usage outside this database or requests from other apps.
- **Provider errors.** An HTTP 429 pauses all model calls for at least a minute. The server respects numeric `Retry-After` values up to a day. Automatic commentary waits longer after repeated rate limits. Timeouts and server errors trigger separate backoff by feature. Logs omit keys and message contents.
- **Questions.** Common questions use local rules. Gemini can classify other supported phrasing. The server calculates the answer from stored balls.
- **Chat moderation.** The server blocks known abusive words and accepts simple greetings locally. For other messages it asks the configured model and always respects a block. If review fails or runs out of budget, only complete phrases from a narrow set of cheers and cricket questions can pass, including “Great match!” and “Can India win this match?” Adding free text requires review. Chat messages go to other fans. Use **Ask the match** for answers about recorded play.

---

## Offline PWA & Voice Features

- **Installable PWA:** Includes `dist/manifest.webmanifest` (`display: "standalone"`), `dist/assets/icon-192.png`, `dist/assets/icon-512.png`, `dist/assets/k.svg`, and `apple-touch-icon`.
- **App-shell caching only:** `dist/sw.js` precaches the static UI, fonts, icons, and images (`krikbuzz-shell-v6`). It never intercepts or caches `/api/*`, `/ws`, non-`GET`, cross-origin, or `Authorization` requests.
- **Offline scorecard:** `dist/app.js` saves actual received deliveries (never credentials, tokens, or private user data) to IndexedDB (`krikbuzz-offline`). Reopening offline displays the saved scorecard, an **`OFFLINE`** badge, and the exact last-updated timestamp while disabling predictions, chat, *Ask the Match*, sign-in submit, and admin simulation.
- **Auto-reconnect.** The browser can report a network connection even when the match server is unreachable. A failed match request or lost socket puts the demo into offline mode. The client retries with the last sequence number and waits for the server’s `ready` message after replay before marking the score live and enabling online actions.
- **Voice Ask the Match:** When the browser supports `SpeechRecognition` or `webkitSpeechRecognition`, a microphone button populates the *Ask the Match* input using `en-IN` recognition (guarded while offline).

---

## Testing Results

### Automated unit & contract tests (isolated SQLite, `AI_KEY=""`, mocked AI)

Run from the project root in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

- Local runs on Python 3.12 and 3.14 passed 48 tests. The two tests in `test_storage.py` check match data, fan data and the request budget across restarts. The 31 tests in `test_krikbuzz.py` exercise the demo, access controls, AI behavior, chat recovery and PWA. The 15 tests in `test_cricket_scores.py` cover the feed, scorecards, failure recovery and Windows UTF-8 handling. Mocked responses allow these tests to run without live provider credentials.
- **WebSocket disconnects.** On Linux with Python 3.14.10 and Starlette 1.11.2, a local stress run reproduced 96 cancellation errors in 1,000 test connections before the fix. After the change, all 2,000 connections closed cleanly. The test client replayed two deliveries per connection and received a chat event on alternate connections. The new regression test forces host cancellation during cleanup.
- **Syntax checks:** `node --check dist/app.js` (`0`), `node --check dist/sw.js` (`0`), `py_compile` on the Python modules (`0`).

### PostgreSQL checks on a temporary local server

The restart test ran against a separate PostgreSQL database. A fan signed up, posted a message and picked a run range for over 19. After a restart, the same session still worked. The test interrupted the last ball of the over before commit. Retrying saved the ball once and awarded 10 points once. After a second restart, the history, chat and leaderboard still matched.

A local WebSocket run received all 500 updates for 50 clients in order. Five reconnecting clients each recovered three missed deliveries before the next ball. Repeat the test on the deployed URL to measure hosting and network delays.

### Earlier real-time 50-client WebSocket performance test (local loopback `127.0.0.1`)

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

### Public WebSocket check on 25 December 2026 (before PostgreSQL support)

An external test connected 50 read-only clients to the running Render demo. After all clients caught up, each received sequences 148 to 157 in order. For these 500 deliveries, the median observed delay was 103 ms and the maximum was 144 ms. Five clients disconnected for three balls, then recovered every missed ball in order before continuing live.

This sample measured receipt time against the server's `createdAt` timestamp. Clock differences and network location can affect that measurement. It excludes startup and connection time. One initial health request returned HTTP 502 before the app recovered. Local SQLite data on this host can reset when the instance stops.

### Commentary and chat checks with a simulated provider

With a valid response for every row, the first 124 deliveries needed 20 model calls. The next loop used the cache and made zero additional calls. Real responses can be incomplete. A two-window local browser test during a simulated 429 delivered a cricket question, blocked abuse and kept an unreviewed message out of chat. To check live moderation after deployment, send a normal free-form cricket message outside the fallback phrases and verify it in a second window.

### Earlier live Gemini verification (before grouping commentary by over)

- Single API connectivity test (`gemini-3.5-flash-lite`): HTTP `200`, response `"OK"`, `12` total tokens (`11` prompt + `1` completion).
- Live match observation (`5` consecutive deliveries, `seq 4877–4881`): `5 / 5` freshly generated by Gemini, passed `validate_commentary()`, pushed asynchronously via WebSocket, and cached under `generated_v1` (with `105` legacy template rows excluded). Zero invented statistics.

### Live PWA endpoint check

- `/api/health`: `200` (`{"status":"ok"}`)
- `/manifest.webmanifest`: `200` (`application/manifest+json`)
- `/sw.js`: `200` (`Service-Worker-Allowed: /`, `Cache-Control: no-cache`)
- All `3` PWA icons and all `13 / 13` precached shell assets verified on disk and via HTTP `200`.

### Browser verification

To test offline access, open the demo online in a regular browser window and wait for two deliveries. Disconnect, reload the same address, and open the scorecard. Check for the saved score, the update time and disabled prediction and chat controls. Reconnect and watch the score advance. The public cricket feed requires a working connection.

In local Chromium tests, the desktop client restored 166/4 at 18.4 overs while offline even when `navigator.onLine` stayed true. The phone layout also restored the saved card offline. Both clients received two missed deliveries in order and resumed live updates.

A local Chromium check opened the scorecard and Ask the Match at widths of 320, 390 and 1440 pixels. At 390 pixels, reopening offline restored the saved score of 162/4. Reconnecting restored two missed balls. Microphone recognition and install prompts still need checks on a supported device.

---

## Deployment Instructions

Use a Python host that supports WebSockets. For persistent storage on a host with a temporary filesystem, use an external PostgreSQL database. SQLite also works on a persistent disk.

### Render with PostgreSQL

1. Create a dedicated PostgreSQL database in a region close to the web service. For example, in Neon select **Connect**, choose the database and copy the connection string with its TLS settings intact.
2. In the Render web service, open **Environment** and add the private value as `DATABASE_URL`. Keep the existing AI settings. Keep the URL out of Git, logs and screenshots.
3. Deploy the code that includes `storage.py` and the updated requirements. Look for `Match storage ready (PostgreSQL)` in the service logs. Check the connection settings if startup fails. A configured database failure stops startup to prevent accidental writes to a different database.
4. In a private window, create a test fan, post a message and note the latest sequence at `/api/matches`. Restart the service. Check that login works, the message remains and the sequence resumes.

A new database starts with a seeded demo and no users. Switching databases does not import SQLite accounts, chat, picks or history. Back up or migrate any data you need before changing hosts or redeploying. A sleeping web service pauses the demo clock. Watch storage and compute quotas as deliveries accumulate.

### Service settings

- **Build command:** `python -m pip install -r requirements.txt`
- **Start command (also in `Procfile`):** `python -m uvicorn server:app --host 0.0.0.0 --port $PORT --workers 1`
- Set `DATABASE_URL` for PostgreSQL or `DB_PATH` for a persistent SQLite disk. To enable Gemini, set `AI_URL`, `AI_MODEL` and `AI_KEY`.
- Run **one worker and one replica** because the match clock and WebSocket queues live in a single process.

After deploying, verify `/api/health`, `/manifest.webmanifest`, `/sw.js`, live WebSockets, AI commentary, reconnect recovery, and mobile layout over HTTPS in a private window.

---

## Author

**MUDDAKKA GARI GOWTHAM ROYAL**
