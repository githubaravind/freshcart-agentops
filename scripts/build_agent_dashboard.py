"""Generates observability/grafana/dashboards/freshcart-agent.json  (the "AI agent" dashboard).

Run it again after editing:  python scripts/build_agent_dashboard.py

How the numbers are read: every agent process reports its own running totals under its own
`instance` label. `sum(last_over_time(metric[$__range]))` adds up the final total of every run
that fell inside the time range selected at the top right of Grafana, so the stat panels answer
"how many ... in the last N hours" no matter how many separate runs there were.
"""
import json
from pathlib import Path

PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
TEMPO = {"type": "tempo", "uid": "tempo"}

panels, next_id = [], 1


def total(metric, selector="", by=""):
    """Sum of the final totals of every agent run inside the selected time range."""
    inner = f"last_over_time({metric}{selector}[$__range])"
    return f"sum by ({by}) ({inner})" if by else f"sum({inner})"


def add(panel, x, y, w, h):
    global next_id
    panel.update(id=next_id, gridPos={"x": x, "y": y, "w": w, "h": h})
    next_id += 1
    panels.append(panel)


def targets(queries):
    out = []
    for i, q in enumerate(queries):
        expr, legend = q if isinstance(q, tuple) else (q, "")
        out.append({"refId": chr(65 + i), "datasource": PROM, "expr": expr, "legendFormat": legend,
                    "instant": True, "range": False})
    return out


def stat(title, expr, unit="short", steps=None, decimals=0, description=""):
    return {
        "type": "stat", "title": title, "description": description, "datasource": PROM,
        "targets": targets([expr]),
        "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "noValue": "0",
                                     "color": {"mode": "thresholds"},
                                     "thresholds": {"mode": "absolute", "steps": steps or [{"color": "blue", "value": None}]}},
                        "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background", "graphMode": "none"},
    }


def bars(title, queries, unit="short", description="", overrides=None):
    return {
        "type": "bargauge", "title": title, "description": description, "datasource": PROM,
        "targets": targets(queries),
        "fieldConfig": {"defaults": {"unit": unit, "min": 0, "noValue": "0", "color": {"mode": "palette-classic"}},
                        "overrides": overrides or []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "orientation": "horizontal",
                    "displayMode": "gradient", "showUnfilled": True, "valueMode": "color",
                    "namePlacement": "top"},  # always show the name, even when there is only one bar
    }


def pie(title, queries, description=""):
    return {
        "type": "piechart", "title": title, "description": description, "datasource": PROM,
        "targets": targets(queries),
        "fieldConfig": {"defaults": {"unit": "short", "noValue": "0", "color": {"mode": "palette-classic"}}, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "pieType": "donut",
                    "legend": {"displayMode": "table", "placement": "right", "values": ["value"]},
                    "tooltip": {"mode": "single"}},
    }


def row(title, y):
    global next_id
    panels.append({"type": "row", "title": title, "collapsed": False, "id": next_id,
                   "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})
    next_id += 1


def color_override(name, color):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}]}


CALLS = "gen_ai_client_operation_duration_seconds_count"
BUCKET = "gen_ai_client_operation_duration_seconds_bucket"
OK = '{error_type=""}'
FAILED = '{error_type!=""}'

# ------------------------------------------------------------------ at a glance
row("The AI agent at a glance (time range: top right)", 0)
add(stat("Agent runs", total("agent_runs_total"), description="Issues the agent worked on"), 0, 1, 3, 4)
add(stat("Pull requests opened", total("agent_runs_total", '{outcome="pr_opened"}'),
         steps=[{"color": "green", "value": None}], description="Runs that ended with a PR for a human to review"), 3, 1, 3, 4)
add(stat("Runs that failed", total("agent_runs_total", '{outcome=~"failed|infra_failed"}'),
         steps=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
         description="Includes runs where no model was available (rate limit, no credit)"), 6, 1, 3, 4)
add(stat("LLM calls answered", total(CALLS, OK), steps=[{"color": "green", "value": None}]), 9, 1, 3, 4)
add(stat("LLM calls failed", total(CALLS, FAILED),
         steps=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 10}],
         description="Rate limits, oversized requests, rejected keys, network errors. The router then tries the next provider."),
    12, 1, 3, 4)
add(stat("Tokens used", total("agent_llm_tokens_total"), unit="short"), 15, 1, 3, 4)
add(stat("Time lost to rate limits", total("agent_rate_limit_wait_seconds_total"), unit="s",
         steps=[{"color": "green", "value": None}, {"color": "orange", "value": 30}, {"color": "red", "value": 180}],
         description="Seconds the agent sat waiting because every free-tier provider said 'slow down'"), 18, 1, 3, 4)
add(stat("Average run time",
         f'{total("agent_run_duration_seconds_sum")} / {total("agent_run_duration_seconds_count")}', unit="s"),
    21, 1, 3, 4)

# ------------------------------------------------------------------ models
row("Which model did the work", 5)
add(pie("Answered calls by provider", [(total(CALLS, OK, "gen_ai_system"), "{{gen_ai_system}}")],
        description="The router tries providers in the order set in .env and falls back when one fails"), 0, 6, 8, 8)
add(bars("Tokens by provider",
         [(total("agent_llm_tokens_total", by="gen_ai_system, gen_ai_token_type"), "{{gen_ai_system}} {{gen_ai_token_type}}")],
         description="Input = what the agent sent (issue, code, tool results). Output = what the model wrote."), 8, 6, 8, 8)
add(bars("Speed of an answered call: p50 and p95",
         [(f"histogram_quantile(0.5, sum by (le, gen_ai_system) (last_over_time({BUCKET}{OK}[$__range])))",
           "{{gen_ai_system}} p50"),
          (f"histogram_quantile(0.95, sum by (le, gen_ai_system) (last_over_time({BUCKET}{OK}[$__range])))",
           "{{gen_ai_system}} p95")], unit="s"), 16, 6, 8, 8)

# ------------------------------------------------------------------ failures and fallbacks
row("When the free tiers push back", 14)
add(bars("Failed calls by provider and error",
         [(total(CALLS, FAILED, "gen_ai_system, error_type"), "{{gen_ai_system}} · {{error_type}}")]), 0, 15, 8, 8)
add(bars("Who took over after a failure",
         [(total("agent_llm_fallbacks_total", by="failed_provider, answered_provider, error_type"),
           "{{failed_provider}} → {{answered_provider}} ({{error_type}})")],
         description="Each bar is a moment where one provider failed and another one answered the same request"), 8, 15, 8, 8)
add({"type": "text", "title": "Reading the error codes", "options": {"mode": "markdown", "content": (
    "**429**: free-tier rate limit. The agent waits it out if it is short, otherwise another provider answers.\n\n"
    "**413**: the request is bigger than that provider's per-minute token limit, so it is skipped for the rest of the run.\n\n"
    "**401 / 403**: key rejected or request blocked.\n\n"
    "**400**: bad request, or no credit left (Claude).\n\n"
    "**network**: timeout or no connection.\n\n"
    "Click a failed attempt in *Failed LLM attempts* below to see it inside its trace.")}}, 16, 15, 8, 8)

# ------------------------------------------------------------------ tools
row("What the agent did", 23)
add(bars("Tool calls",
         [(total("agent_tool_calls_total", by="tool, outcome"), "{{tool}} ({{outcome}})")],
         description="list_files, read_file, search, replace_in_file, write_file, run_tests, finish"), 0, 24, 8, 8)
add(bars("Test-suite runs made by the agent",
         [(total("agent_test_runs_total", by="result"), "{{result}}")],
         description="A good run shows one failing run (bug reproduced) and then passing runs (bug fixed)",
         overrides=[color_override("fail", "red"), color_override("pass", "green")]), 8, 24, 8, 8)
add(bars("Average time per tool call",
         [(f'{total("agent_tool_duration_seconds_sum", by="tool")} / {total("agent_tool_duration_seconds_count", by="tool")}',
           "{{tool}}")], unit="s"), 16, 24, 8, 8)

# ------------------------------------------------------------------ traces and logs
row("Runs, traces and logs", 32)
add({"type": "table", "title": "Agent runs (click a trace ID to open the whole run)", "datasource": TEMPO,
     "description": "Tempo searches live data, so runs older than about 30 minutes can drop out of this table. The Agent logs panel below keeps them.",
     "targets": [{"refId": "A", "datasource": TEMPO, "queryType": "traceql", "limit": 20, "tableType": "traces",
                  "query": '{resource.service.name="freshcart-agent" && name="agent.run"}'}]}, 0, 33, 12, 9)
add({"type": "table", "title": "Failed LLM attempts (click a trace ID)", "datasource": TEMPO,
     "description": "Tempo searches live data, so runs older than about 30 minutes can drop out of this table. The Agent logs panel below keeps them.",
     "targets": [{"refId": "A", "datasource": TEMPO, "queryType": "traceql", "limit": 20, "tableType": "traces",
                  "query": '{resource.service.name="freshcart-agent" && status=error && name=~"chat.*"}'}]}, 12, 33, 12, 9)
add({"type": "logs", "title": "Agent logs", "datasource": LOKI,
     "targets": [{"refId": "A", "datasource": LOKI, "expr": '{service_name="freshcart-agent"}'}],
     "options": {"showTime": True, "wrapLogMessage": True, "enableLogDetails": True, "sortOrder": "Descending"}},
    0, 42, 24, 10)

dashboard = {
    "uid": "freshcart-agent", "title": "FreshCart — AI agent", "tags": ["freshcart", "ai", "llm"],
    "timezone": "browser", "schemaVersion": 39, "version": 1, "editable": True,
    "refresh": "10s", "time": {"from": "now-6h", "to": "now"},
    "panels": panels, "templating": {"list": []}, "annotations": {"list": []},
    "links": [{"title": "Store dashboard", "type": "link", "icon": "dashboard",
               "url": "/d/freshcart-store/freshcart-store-overview", "targetBlank": False}],
}

out = Path(__file__).resolve().parents[1] / "observability/grafana/dashboards/freshcart-agent.json"
out.write_text(json.dumps(dashboard, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"wrote {out} ({len(panels)} panels)")
