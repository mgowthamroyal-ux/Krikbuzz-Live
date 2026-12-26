# Krikbuzz Live architecture

The match centre replays an India vs Australia T20 chase for all connected fans. Each fan sees the same deliveries and can predict the next over. The separate **Live scores** panel reads real fixtures from SportScore. Opening a real match leaves the demo clock, predictions and chat unchanged.

## Component diagram

```mermaid
flowchart TD
    UI["Browser · dist/app.js"]
    Local["Service worker and IndexedDB"]
    API["FastAPI · server.py"]
    Feed["cricket_scores.py"]
    Provider["SportScore"]
    Clock["Demo clock · dist/match.json"]
    DB[("PostgreSQL or SQLite")]
    Hub["WebSocket queues"]
    AI["match_ai.py"]
    Model["Gemini"]
    UI <-->|"App shell and saved chase"| Local
    UI <-->|"HTTP requests and responses"| API
    API <-->|"Scores and selected match"| Feed
    Feed <-->|"Fixtures and player figures"| Provider
    UI -.->|"Optional direct retry"| Provider
    Clock -->|"Delivery every 2.8 seconds"| API
    API <-->|"Transactions and history"| DB
    API -->|"Committed events"| Hub
    Hub -->|"Replay and live updates"| UI
    API <-->|"Commentary, questions, moderation"| AI
    AI <-->|"Optional HTTPS request"| Model
```

## What happens during an over

1. On startup, the server restores the latest stored delivery. A new database starts with the first 104 legal balls and their extras, so the chase opens at 17.2 overs. The clock advances through the remaining fixture, then begins a new cycle. An admin can also advance one delivery.
2. A fan chooses a run range for the next over. The server checks the role, innings and over. The database rejects a second pick by that fan for the same over in the same cycle.
3. The server writes each delivery with a new sequence number. On the sixth legal ball it totals the over, including extras, and settles predictions in the same transaction. A correct range earns 10 points, an adjacent range earns 3 and any other pick earns 0.
4. After commit, the server broadcasts the delivery and, at over end, updated standings. If AI is configured, a background task checks the commentary cache. When fans are connected, a cache miss can request independent lines for the uncached deliveries in the same demo over. Future lines stay in the cache until their deliveries go live. A validated update carries the original sequence number, so a slow reply can update the correct ball.

## Reconnecting after a missed ball

The browser sends its last received sequence in `/ws?matchId=demo&since=42&ui=1`. The server registers a queue and records the latest sequence without yielding control. If the latest sequence is 45, it first sends balls 43 through 45 in order. It then sends `ready` and drains events queued during replay, including ball 46 if it has arrived. The browser ignores duplicates, reconnects on a gap and reloads predictions, chat and standings after `ready`.

## Data model

The server creates tables and indexes through `storage.Database.open()`. Setting `DATABASE_URL` selects PostgreSQL with an asynchronous pool of up to six connections. Without a URL, the server opens local SQLite with write-ahead logging and foreign keys.

A PostgreSQL transaction takes the same advisory lock for seeding, advancing the clock and accepting picks. This prevents a pick from slipping past the start of its over. A failed write rolls back the delivery and its points together. The next tick checks for any deliveries already committed before assigning another sequence.

A cycle identifies one run through the demo fixture. Sequence numbers increase across cycles within the same database.

| Table | Key | Stored data and relationships |
| --- | --- | --- |
| `users` | `id` | Unique email, display name, salt, password hash, role and cumulative points. |
| `sessions` | `hash` | A bearer token hash, expiry and `uid` referencing `users.id`. A user can have multiple sessions. |
| `balls` | `seq` | Fixture position, cycle and delivery JSON. An index on `(cycle, seq)` supports ordered history. |
| `predictions` | `(uid, cycle, innings, over)` | `uid` references the fan. The chosen bucket is saved first. Runs and awarded points are filled in at settlement. |
| `chat` | `id` | `uid` references the author. Each row stores the message and creation time. The UI loads the latest 100 messages. |
| `commentary_cache` | `cache_key` | The key combines generation mode, model and delivery facts. A validated sentence can be reused when the same fixture repeats. |
| `ai_requests` | Rolling list of attempts | Each entry holds only the attempt time and purpose. Reservations count toward shared and feature limits. The next reservation drops entries older than 24 hours. |

A short transaction reserves a slot before each provider request. PostgreSQL uses a separate advisory lock so concurrent requests and overlapping deployments share one budget. In SQLite the initial cleanup takes the write lock. The transaction ends before the HTTP call. The limits leave room for moderation while the clock fills the cache. The app cannot see requests to the same provider project from elsewhere.

The browser stores the app shell in Cache Storage and a demo snapshot in IndexedDB. The sign-in session is separate in local storage. Score lists and player figures for real matches use short-lived memory caches and require network access for fresh data.

## Trade-offs

| Decision | Benefit | Cost or next step |
| --- | --- | --- |
| One worker with one clock and a queue per connection | Every fan follows the same ordered stream. A full queue disconnects the slow client so others can continue. | Multiple workers would run competing clocks. Scaling needs a single event producer, a shared database and shared event delivery. |
| External PostgreSQL or local SQLite | A remote database survives replacement of the app server. SQLite keeps local setup simple. Both support ordered replay. | PostgreSQL adds network latency and requires a reachable database. SQLite needs a persistent disk for hosting. Monitor storage as history grows. |
| Optional model calls | Delivery updates continue during provider delays. Server code calculates the match statistics. | Invalid commentary leaves the fixture text in place. Chat accepts simple greetings locally. When configured AI review is unavailable, only a small set of approved cheers and fixed-form cricket questions can also pass. Other messages wait for a manual retry and stay out of the database and WebSocket stream. |
| Poll real scores only while the panel is visible | The server shares a short cache across viewers. Player details load only for a selected match. | Scores can lag and some matches lack player figures. Stale data is labelled. A direct retry contacts SportScore from the browser. |

For setup, test access, routes and the AI usage log, see the [README](README.md).
