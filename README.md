# Tomato Live
Order dispatch and live tracking backend. FastAPI, PostgreSQL, Redis.

Hosted on a free plan: the first request after idle time can take about a minute.
No WebSocket: live tracking is SSE at `GET /api/orders/{id}/track` (events: snapshot, status, assigned, location, payment).

## Run locally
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

## AI usage log
- 21 Dec: Claude wrote the first version of the code, tests and docs. (Add what you reviewed, changed and fixed.)
