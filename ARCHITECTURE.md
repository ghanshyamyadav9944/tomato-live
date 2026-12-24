# Architecture

```mermaid
flowchart LR
  C[Customer / Restaurant / Rider] -->|HTTP| API[FastAPI]
  P[Payment provider] -->|signed webhook| API
  API --> PG[(PostgreSQL)]
  API -->|GEO, queue, streams, rate limit| R[(Redis)]
  W[Dispatch worker] --> R
  W --> PG
  API -->|SSE| C
```
One deployable. The worker is an asyncio task that never runs inside a request.

## Data model
- users: role, location (restaurants), capacity, active (orders being carried)
- orders: status, rider, total, paid, idempotency key + request hash
- offers: order, rider, status, expiry
- webhook_events: ids already processed

## Why no double assignment
Accept runs in one transaction: lock the order row, mark the offer accepted only if pending and unexpired,
add to the rider's load only if below capacity, set the rider. Any failure rolls everything back.
A partial unique index allows only one pending offer per order.

## Late accept
The offer's `expires_at` is checked inside the UPDATE, so it returns 409 OFFER_EXPIRED even if the worker has not run yet.

## Location write scaling
A ping is two Redis commands plus a set read; no SQL. Next step at larger scale: shard the GEO key by city or zone.

## Trade-offs
- Redis sorted set as a delayed queue: simple. The worker sleeps until the next due item and wakes when a new order is queued, so an idle server sends almost no Redis commands. If the server restarts, it re-queues READY orders without a rider from the last 10 minutes. Orders stuck longer than 10 minutes are given up.

- SSE over WebSocket: updates only go one way.
- Each open tracking stream holds a Redis connection and reads the database on every event.
  Many viewers would need one shared reader per process.
- Events are published after the database commit, so a crash in between can lose one event.
