# Tomato Live
Order dispatch and live tracking backend. FastAPI, PostgreSQL, Redis.

Hosted on a free plan: the first request after idle time can take about a minute.

Live tracking uses SSE, not WebSocket: `GET /api/orders/{id}/track` with the customer's Bearer token. The first message is `snapshot` (status, rider, ETA in seconds). After that you get `status`, `offer`, `assigned`, `location` and `payment` events, and the ETA is recalculated on each update.

## Run locally

Live: https://tomato-live-xwwp.onrender.com (API docs at /docs)

Admin login: set `ADMIN_EMAIL` and `ADMIN_PASSWORD` in the environment, then `POST /api/auth/login`.

    docker compose up -d
    python -m venv venv
    venv\Scripts\activate          # Linux/Mac: source venv/bin/activate
    pip install -r requirements.txt
Copy `.env.example` to `.env`, set JWT_SECRET, then:

    uvicorn app.main:app --env-file .env

API docs: http://localhost:8000/docs

## Test and simulate (server running, EVAL_ENABLED=true, development database)
    pytest -q
    python scripts/simulate.py

    Results on the hosted free plan (0.1 CPU), run with `scripts/simulate.py`:
- 50 riders, 100 orders: 100 of 100 assigned in 67 s, 0 double assignments, max 2 orders per rider.
- 100 riders, 300 orders: 220 of 300 assigned in 183 s, 0 double assignments, max 2 orders per rider. The free CPU share is the limit here; the same run assigns 300 of 300 in about a minute on a normal machine.

## Test logins
- Admin: ADMIN_EMAIL / ADMIN_PASSWORD from the environment.
- Customer, restaurant, rider: `POST /api/auth/register`, or `POST /api/eval/actors`.

## Request bodies
- Create order: `{"restaurant_id":1,"items":[{"name":"Biryani","qty":1,"price":180}],"drop":{"lat":25.13,"lng":82.56}}` plus `Idempotency-Key` header
- Status: `{"status":"ACCEPTED"}`
- Location: `{"lat":25.13,"lng":82.56}`
- Support: `{"question":"why is it late?","order_id":1}`

## Feature status
| Item | Status |
|---|---|
| M1 auth, roles, validation, one error format | Done |
| M2 state machine, idempotent creation | Done |
| M3 rider locations (Redis GEO, 60 s offline) | Done |
| M4 dispatch with 30 s offers | Done |
| M5 live tracking with ETA (SSE) | Done, ETA is straight-line at 20 km/h |
| M6 signed, idempotent payment webhook | Done |
| M7 AI support and delay classification | Partial: grounded tool results, keyword intent, no LLM |
| G1 race tests, G2 simulator | Done |
| Bonus: rate limiting | Done |
| Bonus: batching, surge | Not done |

Known limit: item prices come from the client because there is no menu service.

- Webhook: `POST /api/payments/webhook`, body `{"id":"evt_1","type":"payment.succeeded","data":{"order_id":1,"amount":180}}`, header `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>`. The amount must equal the order total. Signatures older than 5 minutes and repeated event ids are rejected.



## AI usage log

I used Claude (Anthropic) as a coding assistant for this project.

- **What Claude did:** wrote the first version of the backend and tests, and later helped me fix issues found while testing.
- **What I did:** chose the stack (FastAPI, Postgres, Redis), set up Neon, Upstash, GitHub and Render, ran the tests and the simulator, load tested the live URL, and rotated my secrets.
- **Issues found while testing and fixed:** the dispatch worker used too many Redis commands for the free plan, so it now waits for new orders instead of polling. Idle tracking streams timed out, so the Redis socket timeout was increased.
- **Known limits:** M7 support uses keywords and real order data, not an LLM. Only rate limiting is done from the bonus items. On the free host, the full 100 riders / 300 orders run is slower than 2 minutes.