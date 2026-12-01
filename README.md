# FreshCart AgentOps

An online grocery store, an **AI agent that turns GitHub issues into tested pull
requests**, and a **Grafana observability stack** that watches both the store
and the LLM. All of it runs locally with Docker.

The story it demonstrates:

1. Real traffic hits the store; Grafana shows an error spike on checkout.
2. You click from the error to its trace and log line, and file a GitHub issue.
3. The fixer agent picks up the issue, reads the code, reproduces the bug with
   a test, fixes it, runs the suite and opens a pull request.
4. CI goes green, you merge and redeploy, and the error rate in Grafana drops.
5. A second dashboard shows what the agent itself did: which LLM answered
   (free tier or Claude fallback), tokens, latency, cost and every tool call.

```mermaid
flowchart LR
  user[Shoppers / loadgen] --> store[FreshCart store<br/>FastAPI + Postgres]
  store -- OTLP --> col[OTel Collector]
  agent[Fixer agent] -- OTLP --> col
  col --> prom[Prometheus<br/>metrics]
  col --> loki[Loki<br/>logs]
  col --> tempo[Tempo<br/>traces]
  prom & loki & tempo --> graf[Grafana]
  gh[GitHub issues] --> agent
  agent -- branch + PR --> gh
  agent -- primary --> free[Free-tier LLM<br/>Gemini / Groq]
  agent -. fallback .-> claude[Claude API]
  gh -- Actions CI --> ci[pytest]
```

## Build plan

| Step | What gets built | Status |
|------|-----------------|--------|
| **1** | Grocery store (FastAPI, Postgres, web UI) with OpenTelemetry traces, metrics and logs; OTel Collector, Prometheus, Loki, Tempo and Grafana with a provisioned dashboard; load generator; tests; CI workflow | ✅ this commit |
| **2** | Move `setup/github` to `.github`, push to GitHub, turn on Actions CI, create the `agent-fix` label and file the demo issues (texts in `docs/DEMO_BUGS.md`) | next |
| **3** | The fixer agent: LLM router (Gemini → Groq → Claude fallback), sandboxed tools (list/read/search/edit files, run tests), agent loop, branch + PR via the GitHub API, polling for `agent-fix` issues | |
| **4** | LLM observability: OpenTelemetry GenAI spans for every model call and tool call, token/cost/latency/fallback metrics, and an "AI agent" Grafana dashboard | |
| **5** | Demo runbook and polish: a scripted 10-minute walkthrough for presenting to professionals | |

## Step 1 — run it

**You need:** Docker Desktop (Windows: WSL 2 backend, give it at least 4 GB RAM)
and Git. Python 3.12 is only needed if you want to run the tests outside Docker.

```powershell
cd "D:\Grocery store"
docker compose up -d --build          # first run pulls images; takes a few minutes
docker compose --profile load up -d   # optional: start simulated shoppers
docker compose ps                     # everything should be "running"/"healthy"
```

| Open | URL |
|------|-----|
| Store | http://localhost:8000 |
| Grafana (dashboard opens on the home page) | http://localhost:3000 |
| Prometheus | http://localhost:9090 |
| API docs (Swagger) | http://localhost:8000/docs |

**Things to try**

- Add items, apply `SAVE10` or `FLAT50`, and place an order.
- Put **Alphonso Mangoes** in the cart and check out: you get an error toast
  with a trace ID. In Grafana, the 5xx stat turns red; open the trace in the
  *Failed traces* panel and use *Logs for this span* to jump to the stack trace.
- *Explore → Tempo* lets you search traces with TraceQL, e.g. `{status=error}` or `{span.cart.discount_code="SAVE10"}`.

**Stop / reset**

```powershell
docker compose --profile load down    # stop everything
docker compose --profile load down -v # stop and wipe database + metrics
```

## Step 2 — put it on GitHub

1. Create an **empty** repo at https://github.com/new (no README, no .gitignore).
2. Push the code (moves `setup\github` to `.github`, commits, pushes):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\step2-push.ps1 -RepoUrl https://github.com/YOUR-USERNAME/freshcart-agentops.git
   ```
3. Check the repo's **Actions** tab: the CI run should go green.
4. Create a fine-grained token (this repo only; Contents, Issues, Pull requests = read & write), then
   `Copy-Item .env.example .env` and fill in `GITHUB_TOKEN` and `GITHUB_REPO`.
5. Create the `agent-fix` label and the five demo issues:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\step2-create-issues.ps1
   ```

## Run the tests

```powershell
docker compose run --rm store pytest -v
```

or, with a local Python 3.12:

```powershell
cd store
python -m venv .venv; .venv\Scripts\activate
pip install -r requirements.txt
pytest -v
```

The suite passes on purpose: the five planted bugs (see `docs/DEMO_BUGS.md`)
are exactly the cases the tests don't cover yet. Writing those tests is part of
the agent's job in Step 3.

## What is instrumented

| Signal | Source | Where to see it |
|--------|--------|-----------------|
| Traces | FastAPI and SQLAlchemy auto-instrumentation plus manual spans `cart.price`, `checkout.check_stock`, `checkout.reserve_stock`, `checkout.save_order` | Tempo, *Failed traces* panel |
| Metrics | `store_http_requests_total`, `store_http_request_duration_milliseconds` (RED), `store_orders_total`, `store_revenue_inr_total`, `store_checkout_failures_total{reason}`, `store_low_stock_events_total`, `store_cart_value_inr` | Prometheus, dashboard |
| Logs | Python `logging` exported over OTLP; every record carries `trace_id`/`span_id` | Loki, *Store error logs* panel |
| Service graph | Tempo metrics-generator → Prometheus remote-write | Explore → Tempo → Service graph |

## Project layout

```
docker-compose.yml           whole local stack
store/                       the grocery store (the agent will only be allowed to edit here)
  app/main.py                API routes, RED-metrics middleware, checkout flow
  app/pricing.py             discounts, delivery, GST (money in paise)
  app/inventory.py           stock checks
  app/catalog.py             seed products + search
  app/telemetry.py           OpenTelemetry setup and metric instruments
  app/static/                web UI (vanilla JS)
  tests/                     pytest suite run by CI
loadgen/                     simulated shoppers
observability/               collector, Prometheus, Loki, Tempo, Grafana provisioning + dashboards
scripts/build_store_dashboard.py   regenerates the Grafana dashboard JSON
scripts/step2-*.ps1          push to GitHub, create label + demo issues
docs/DEMO_BUGS.md            presenter notes + issue texts for the demo
setup/github/                CI workflow + issue template; move to .github/ in Step 2:
                             Move-Item setup\github .github
.env.example                 keys for Steps 2–3 (copy to .env)
```

## Troubleshooting

- **Port already in use** (8000, 3000, 9090, 3100, 3200, 4317, 4318): stop
  the other program or change the left-hand port in `docker-compose.yml`.
- **Dashboard is empty**: start the load generator, wait about 30 seconds
  (metrics are exported every 10 s), and check `docker compose logs otel-collector`.
- **Store keeps restarting**: `docker compose logs store`. Usually Postgres
  wasn't ready yet; it recovers on its own.
