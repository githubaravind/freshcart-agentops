"""OpenTelemetry for the fixer agent: traces, metrics and logs, standard library only.

The store uses the official OpenTelemetry SDK (it runs in a container). The agent runs on your
own machine as plain Python with no third-party packages, so this module speaks OTLP over
HTTP + JSON directly to the same collector (http://localhost:4318). Nothing else changes: the
collector fans the data out to Tempo (traces), Prometheus (metrics) and Loki (logs), and
Grafana shows it.

Design rules
- Telemetry must never break or slow a fix. Sending happens on a background thread with a short
  timeout; if the collector is not running, one note is printed and the agent carries on.
- Off by default (tests, CI). `configure()` switches it on for `run` and `watch`.
- No prompts, issue text, file contents or keys are recorded: only sizes, names, timings, counts.
  Any API key or token that slips into an error message is replaced with *** before sending.

Metric names follow the OpenTelemetry GenAI conventions where one exists
(`gen_ai.client.operation.duration`, `gen_ai.system`, `gen_ai.request.model`).
"""
from __future__ import annotations

import atexit
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request

SERVICE_NAME = "freshcart-agent"
SERVICE_VERSION = "0.4.0"

INTERNAL, SERVER, CLIENT = 1, 2, 3  # OTLP span kinds
_SEVERITY = {"DEBUG": 5, "INFO": 9, "WARN": 13, "ERROR": 17}

LATENCY_BOUNDS = (0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128)  # seconds
TOOL_BOUNDS = (0.01, 0.05, 0.1, 0.5, 1, 2, 5, 10, 30, 60)
RUN_BOUNDS = (5, 10, 20, 30, 60, 120, 300, 600)


# --------------------------------------------------------------------------- spans

class NoopSpan:
    """Returned when telemetry is off, so call sites never need an `if`."""
    trace_id = span_id = ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def set(self, key, value):
        return self

    def update(self, attrs):
        return self

    def fail(self, message):
        return self


NOOP = NoopSpan()


class Span:
    def __init__(self, tel: "Telemetry", name: str, kind: int, attrs: dict | None, parent: "Span | None"):
        self._tel = tel
        self.name, self.kind = name, kind
        self.attrs = {k: v for k, v in (attrs or {}).items() if v is not None}
        self.trace_id = parent.trace_id if parent else secrets.token_hex(16)
        self.span_id = secrets.token_hex(8)
        self.parent_id = parent.span_id if parent else ""
        self.start_ns = time.time_ns()
        self.end_ns = 0
        self.status = 1  # 1 = ok, 2 = error
        self.message = ""

    def set(self, key: str, value) -> "Span":
        if value is not None:
            self.attrs[key] = value
        return self

    def update(self, attrs: dict) -> "Span":
        for k, v in attrs.items():
            self.set(k, v)
        return self

    def fail(self, message: str) -> "Span":
        self.status, self.message = 2, message
        return self

    def __enter__(self) -> "Span":
        self._tel._push(self)
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc is not None:
            self.fail(f"{exc_type.__name__}: {exc}")
            self.attrs.setdefault("error.type", exc_type.__name__)
        self.end_ns = time.time_ns()
        self._tel._pop(self)
        self._tel._record(self)
        return False


# --------------------------------------------------------------------------- the exporter

def _http_post(url: str, body: bytes) -> None:
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "freshcart-fixer/1.0"})
    with urllib.request.urlopen(request, timeout=3) as response:
        response.read()


class Telemetry:
    def __init__(self, endpoint: str | None = None, service: str = SERVICE_NAME, instance_id: str | None = None,
                 scrub: list[str] | None = None, post=_http_post, flush_interval: float = 5.0, notify=print):
        self.endpoint = (endpoint or "").rstrip("/")
        self.enabled = bool(self.endpoint)
        self.service = service
        self.instance_id = instance_id or f"agent-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self._scrub = [s for s in (scrub or []) if s]
        self._post, self._notify, self._interval = post, notify, flush_interval
        self._lock = threading.RLock()
        self._local = threading.local()
        self._spans: list[Span] = []
        self._logs: list[dict] = []
        self._counters: dict[tuple, float] = {}
        self._hists: dict[tuple, list] = {}  # key -> [count, sum, bucket_counts]
        self._meta: dict[str, dict] = {}
        self._dirty = False
        self._failures = 0
        self._started_ns = time.time_ns()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- lifecycle
    def start(self) -> None:
        if self.enabled and self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="otel-flush", daemon=True)
            self._thread.start()
            atexit.register(self.shutdown)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            self.flush()

    def shutdown(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        self.flush()

    # ---- spans
    def _stack(self) -> list:
        if not hasattr(self._local, "stack"):
            self._local.stack = []
        return self._local.stack

    def _push(self, span: Span) -> None:
        self._stack().append(span)

    def _pop(self, span: Span) -> None:
        stack = self._stack()
        if span in stack:
            stack.remove(span)

    def current(self):
        stack = self._stack()
        return stack[-1] if stack else None

    def span(self, name: str, attrs: dict | None = None, kind: int = INTERNAL):
        if not self.enabled:
            return NOOP
        return Span(self, name, kind, attrs, self.current())

    def _record(self, span: Span) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._spans.append(span)

    # ---- metrics
    @staticmethod
    def _key(name: str, attrs: dict | None) -> tuple:
        return (name, tuple(sorted((str(k), str(v)) for k, v in (attrs or {}).items() if v is not None)))

    def count(self, name: str, value: float = 1, attrs: dict | None = None, unit: str = "", description: str = "") -> None:
        if not self.enabled:
            return
        with self._lock:
            self._meta.setdefault(name, {"kind": "sum", "unit": unit, "description": description})
            key = self._key(name, attrs)
            self._counters[key] = self._counters.get(key, 0.0) + value
            self._dirty = True

    def observe(self, name: str, value: float, attrs: dict | None = None, unit: str = "",
                bounds: tuple = LATENCY_BOUNDS, description: str = "") -> None:
        if not self.enabled:
            return
        with self._lock:
            meta = self._meta.setdefault(name, {"kind": "histogram", "unit": unit, "description": description,
                                                "bounds": list(bounds)})
            key = self._key(name, attrs)
            entry = self._hists.setdefault(key, [0, 0.0, [0] * (len(meta["bounds"]) + 1)])
            entry[0] += 1
            entry[1] += value
            index = next((i for i, b in enumerate(meta["bounds"]) if value <= b), len(meta["bounds"]))
            entry[2][index] += 1
            self._dirty = True

    # ---- logs
    def log(self, level: str, body: str, attrs: dict | None = None) -> None:
        if not self.enabled:
            return
        span = self.current()
        record = {
            "timeUnixNano": str(time.time_ns()), "observedTimeUnixNano": str(time.time_ns()),
            "severityNumber": _SEVERITY.get(level.upper(), 9), "severityText": level.upper(),
            "body": {"stringValue": self._clean(body)},
            "attributes": self._kv(attrs or {}),
        }
        if span is not None:
            record["traceId"], record["spanId"] = span.trace_id, span.span_id
        with self._lock:
            self._logs.append(record)

    # ---- encoding (OTLP/HTTP JSON)
    def _clean(self, text, limit: int = 500) -> str:
        text = str(text)
        for secret in self._scrub:
            text = text.replace(secret, "***")
        return text if len(text) <= limit else text[:limit] + "..."

    def _any(self, value) -> dict:
        if isinstance(value, bool):
            return {"boolValue": value}
        if isinstance(value, int):
            return {"intValue": str(value)}
        if isinstance(value, float):
            return {"doubleValue": value}
        return {"stringValue": self._clean(value)}

    def _kv(self, attrs: dict) -> list[dict]:
        return [{"key": str(k), "value": self._any(v)} for k, v in attrs.items() if v is not None]

    def _resource(self) -> dict:
        return {"attributes": self._kv({
            "service.name": self.service, "service.version": SERVICE_VERSION,
            "service.instance.id": self.instance_id,
            "deployment.environment": os.getenv("DEPLOY_ENV", "local"),
            "telemetry.sdk.language": "python", "telemetry.sdk.name": "freshcart-stdlib-otlp",
        })}

    def _span_json(self, s: Span) -> dict:
        out = {
            "traceId": s.trace_id, "spanId": s.span_id, "name": s.name, "kind": s.kind,
            "startTimeUnixNano": str(s.start_ns), "endTimeUnixNano": str(s.end_ns),
            "attributes": self._kv(s.attrs),
            "status": {"code": s.status, **({"message": self._clean(s.message, 300)} if s.message else {})},
        }
        if s.parent_id:
            out["parentSpanId"] = s.parent_id
        return out

    def traces_payload(self, spans: list[Span]) -> dict:
        return {"resourceSpans": [{"resource": self._resource(), "scopeSpans": [
            {"scope": {"name": "freshcart.agent"}, "spans": [self._span_json(s) for s in spans]}]}]}

    def logs_payload(self, records: list[dict]) -> dict:
        return {"resourceLogs": [{"resource": self._resource(), "scopeLogs": [
            {"scope": {"name": "freshcart.agent"}, "logRecords": records}]}]}

    def metrics_payload(self) -> dict:
        """Cumulative totals since this process started (what Prometheus expects)."""
        now = str(time.time_ns())
        start = str(self._started_ns)
        metrics = []
        with self._lock:
            for name, meta in self._meta.items():
                base = {"name": name, "unit": meta["unit"], "description": meta["description"]}
                if meta["kind"] == "sum":
                    points = [{"attributes": self._kv(dict(attrs)), "startTimeUnixNano": start, "timeUnixNano": now,
                               "asDouble": value}
                              for (n, attrs), value in self._counters.items() if n == name]
                    base["sum"] = {"dataPoints": points, "aggregationTemporality": 2, "isMonotonic": True}
                else:
                    points = [{"attributes": self._kv(dict(attrs)), "startTimeUnixNano": start, "timeUnixNano": now,
                               "count": str(count), "sum": total, "bucketCounts": [str(c) for c in buckets],
                               "explicitBounds": meta["bounds"]}
                              for (n, attrs), (count, total, buckets) in self._hists.items() if n == name]
                    base["histogram"] = {"dataPoints": points, "aggregationTemporality": 2}
                if points:
                    metrics.append(base)
        return {"resourceMetrics": [{"resource": self._resource(), "scopeMetrics": [
            {"scope": {"name": "freshcart.agent"}, "metrics": metrics}]}]}

    # ---- sending
    def flush(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            spans, self._spans = self._spans, []
            logs, self._logs = self._logs, []
            send_metrics, self._dirty = self._dirty, False
        if spans:
            self._send("/v1/traces", self.traces_payload(spans))
        if logs:
            self._send("/v1/logs", self.logs_payload(logs))
        if send_metrics:
            self._send("/v1/metrics", self.metrics_payload())

    def _send(self, path: str, payload: dict) -> None:
        if not self.enabled:
            return
        try:
            self._post(self.endpoint + path, json.dumps(payload).encode("utf-8"))
            self._failures = 0
        except urllib.error.HTTPError as err:  # reached the collector, but it refused the data
            self._failures += 1
            if self._failures == 1:
                detail = err.read().decode("utf-8", "replace")[:200] if hasattr(err, "read") else ""
                self._notify(f"  (telemetry: the collector at {self.endpoint} rejected {path}: HTTP {err.code} {detail}. "
                             f"The agent keeps working without it.)")
            if self._failures >= 3:
                self.enabled = False
        except (urllib.error.URLError, OSError, ValueError) as err:
            self._failures += 1
            if self._failures == 1:
                self._notify(f"  (telemetry: cannot reach the collector at {self.endpoint}: {err}. "
                             f"Is `docker compose up -d` running? The agent keeps working without it.)")
            if self._failures >= 3:
                self.enabled = False


# --------------------------------------------------------------------------- module-level API

_tel = Telemetry(None)  # disabled until configure() is called


def configure(endpoint: str | None, scrub: list[str] | None = None, **kwargs) -> Telemetry:
    global _tel
    _tel = Telemetry(endpoint, scrub=scrub, **kwargs)
    _tel.start()
    return _tel


def get() -> Telemetry:
    return _tel


def span(name: str, attrs: dict | None = None, kind: int = INTERNAL):
    return _tel.span(name, attrs, kind)


def count(name: str, value: float = 1, attrs: dict | None = None, unit: str = "", description: str = "") -> None:
    _tel.count(name, value, attrs, unit, description)


def observe(name: str, value: float, attrs: dict | None = None, unit: str = "", bounds: tuple = LATENCY_BOUNDS,
            description: str = "") -> None:
    _tel.observe(name, value, attrs, unit, bounds, description)


def log(level: str, body: str, attrs: dict | None = None) -> None:
    _tel.log(level, body, attrs)


def flush() -> None:
    _tel.flush()


def shutdown() -> None:
    _tel.shutdown()


def ping(endpoint: str) -> tuple[bool, str]:
    """Is an OTLP collector listening? Sends an empty (harmless) trace export."""
    try:
        _http_post(endpoint.rstrip("/") + "/v1/traces", b'{"resourceSpans":[]}')
        return True, f"collector reachable at {endpoint}"
    except (urllib.error.URLError, OSError) as err:
        return False, f"collector not reachable at {endpoint} ({err})"
