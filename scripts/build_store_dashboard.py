"""Generates observability/grafana/dashboards/freshcart-store.json."""
import json
from pathlib import Path

PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
TEMPO = {"type": "tempo", "uid": "tempo"}
REQ = "store_http_requests_total"
DUR = "store_http_request_duration_milliseconds_bucket"

panels, next_id = [], 1


def add(panel, x, y, w, h):
    global next_id
    panel.update(id=next_id, gridPos={"x": x, "y": y, "w": w, "h": h})
    next_id += 1
    panels.append(panel)


def stat(title, expr, unit, thresholds=None, decimals=None):
    p = {
        "type": "stat", "title": title, "datasource": PROM,
        "targets": [{"refId": "A", "datasource": PROM, "expr": expr}],
        "fieldConfig": {"defaults": {"unit": unit, "noValue": "0", "color": {"mode": "thresholds"},
                        "thresholds": {"mode": "absolute", "steps": thresholds or [{"color": "green", "value": None}]}},
                        "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background", "graphMode": "area"},
    }
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    return p


def ts(title, targets, unit, stack=False):
    return {
        "type": "timeseries", "title": title, "datasource": PROM,
        "targets": [{"refId": chr(65 + i), "datasource": PROM, "expr": e, "legendFormat": l}
                    for i, (e, l) in enumerate(targets)],
        "fieldConfig": {"defaults": {"unit": unit, "custom": {"fillOpacity": 12, "lineWidth": 2,
                        "stacking": {"mode": "normal" if stack else "none"}}}, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
    }


def row(title, y):
    global next_id
    panels.append({"type": "row", "title": title, "collapsed": False, "id": next_id,
                   "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})
    next_id += 1


row("Store health (RED)", 0)
add(stat("Requests / s", f"sum(rate({REQ}[2m]))", "reqps", decimals=2), 0, 1, 6, 4)
add(stat("5xx error rate (last 2 min)",
         f'100 * (sum(rate({REQ}{{http_response_status_code=~"5.."}}[2m])) or vector(0)) / clamp_min(sum(rate({REQ}[2m])), 1e-9)',
         "percent", [{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 5}],
         decimals=1), 6, 1, 6, 4)
add(stat("p95 latency", f"histogram_quantile(0.95, sum by (le) (rate({DUR}[5m])))", "ms",
         [{"color": "green", "value": None}, {"color": "orange", "value": 300}, {"color": "red", "value": 1000}]), 12, 1, 6, 4)
add(stat("Orders (last 1h)", 'sum(increase(store_orders_total{status="placed"}[1h]))', "short", decimals=0), 18, 1, 6, 4)

add(ts("Requests by route and status",
       [(f"sum by (http_route, http_response_status_code) (rate({REQ}[1m]))",
         "{{http_route}} {{http_response_status_code}}")], "reqps"), 0, 5, 12, 8)
add(ts("Latency p50 / p95 / p99",
       [(f"histogram_quantile(0.50, sum by (le) (rate({DUR}[5m])))", "p50"),
        (f"histogram_quantile(0.95, sum by (le) (rate({DUR}[5m])))", "p95"),
        (f"histogram_quantile(0.99, sum by (le) (rate({DUR}[5m])))", "p99")], "ms"), 12, 5, 12, 8)

row("Business", 13)
add(ts("Checkout failures by reason",
       [("sum by (reason) (rate(store_checkout_failures_total[5m])) * 60", "{{reason}}")], "short", stack=True), 0, 14, 8, 8)
add(ts("Revenue per minute (₹)", [("sum(rate(store_revenue_inr_total[5m])) * 60", "revenue")], "currencyINR"), 8, 14, 8, 8)
add(ts("Orders per minute by discount code",
       [('sum by (discount_code) (rate(store_orders_total{status="placed"}[5m])) * 60', "{{discount_code}}")],
       "short", stack=True), 16, 14, 8, 8)

row("Logs and traces", 22)
add({"type": "logs", "title": "Store error logs", "datasource": LOKI,
     "targets": [{"refId": "A", "datasource": LOKI,
                  "expr": '{service_name="freshcart-store"} | severity_text=~"ERROR|WARN.*"'}],
     "options": {"showTime": True, "wrapLogMessage": True, "enableLogDetails": True, "sortOrder": "Descending"}},
    0, 23, 12, 10)
add({"type": "table", "title": "Failed traces (click a trace ID)", "datasource": TEMPO,
     "targets": [{"refId": "A", "datasource": TEMPO, "queryType": "traceql", "limit": 20, "tableType": "traces",
                  "query": '{resource.service.name="freshcart-store" && status=error}'}]},
    12, 23, 12, 10)

dashboard = {
    "uid": "freshcart-store", "title": "FreshCart — Store overview", "tags": ["freshcart"],
    "timezone": "browser", "schemaVersion": 39, "version": 1, "editable": True,
    "refresh": "10s", "time": {"from": "now-30m", "to": "now"},
    "panels": panels, "templating": {"list": []}, "annotations": {"list": []},
    "links": [{"title": "AI agent dashboard", "type": "link", "icon": "dashboard",
               "url": "/d/freshcart-agent/freshcart-ai-agent", "targetBlank": False}],
}

out = Path(__file__).resolve().parents[1] / "observability/grafana/dashboards/freshcart-store.json"
out.write_text(json.dumps(dashboard, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"wrote {out} ({len(panels)} panels)")
