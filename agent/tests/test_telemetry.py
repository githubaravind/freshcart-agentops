import json
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agent import telemetry  # noqa: E402
from agent.agent import run_agent  # noqa: E402
from agent.llm import LLMError, LLMResult, LLMRouter, ToolCall  # noqa: E402


# ---- the exporter itself

def test_nested_spans_share_a_trace_and_errors_are_marked(otel):
    tel, cap = otel
    with telemetry.span("outer", {"agent.issue": 1}) as outer:
        with telemetry.span("inner"):
            pass
        with pytest.raises(ValueError):
            with telemetry.span("boom"):
                raise ValueError("bad")
    tel.flush()
    spans = {s["name"]: s for s in cap.spans()}
    assert set(spans) == {"outer", "inner", "boom"}
    assert spans["inner"]["parentSpanId"] == spans["outer"]["spanId"] == outer.span_id
    assert len({s["traceId"] for s in spans.values()}) == 1
    assert "parentSpanId" not in spans["outer"]
    assert spans["boom"]["status"]["code"] == 2 and "ValueError" in spans["boom"]["status"]["message"]
    assert spans["outer"]["status"]["code"] == 1 and spans["outer"]["attrs"]["agent.issue"] == 1


def test_metrics_are_cumulative_and_histogram_buckets_add_up(otel):
    tel, cap = otel
    telemetry.count("agent.test.runs", 1, {"result": "fail"})
    telemetry.count("agent.test.runs", 1, {"result": "pass"})
    telemetry.count("agent.test.runs", 1, {"result": "pass"})
    for seconds in (0.05, 0.3, 5, 500):  # the last one is above the biggest bucket
        telemetry.observe("gen_ai.client.operation.duration", seconds, {"gen_ai.system": "groq"}, unit="s")
    tel.flush()
    telemetry.count("agent.test.runs", 1, {"result": "pass"})
    tel.flush()  # second export carries the new running total, not just the difference
    assert cap.total("agent.test.runs", result="pass") == 3 and cap.total("agent.test.runs", result="fail") == 1
    (attrs, point), = cap.metric("gen_ai.client.operation.duration")
    assert attrs == {"gen_ai.system": "groq"} and point["count"] == "4" and point["sum"] == pytest.approx(505.35)
    assert point["bucketCounts"][-1] == "1"  # overflow bucket


def test_secrets_never_leave_the_machine(otel):
    tel, cap = otel
    with telemetry.span("x", {"note": "key=SECRET123 end"}) as s:
        s.fail("HTTP 401 for SECRET123")
        telemetry.log("WARN", "provider said SECRET123 is invalid", {"detail": "SECRET123"})
    tel.flush()
    assert "SECRET123" not in json.dumps([p for _, p in cap.requests])
    assert "***" in json.dumps([p for _, p in cap.requests])


def test_logs_carry_the_trace_they_belong_to(otel):
    tel, cap = otel
    with telemetry.span("run") as run:
        telemetry.log("WARN", "something odd", {"agent.issue": 4})
    telemetry.log("INFO", "outside any span")
    tel.flush()
    inside, outside = cap.logs()
    assert inside["traceId"] == run.trace_id and inside["spanId"] == run.span_id and inside["severityText"] == "WARN"
    assert "traceId" not in outside


def test_disabled_telemetry_is_a_silent_no_op():
    tel = telemetry.Telemetry(None, post=lambda *a: pytest.fail("must not send"))
    with tel.span("x") as span:
        span.set("a", 1).fail("ignored")
    tel.count("c")
    tel.observe("h", 1.0)
    tel.log("INFO", "x")
    tel.flush()
    assert tel.enabled is False


def test_unreachable_collector_warns_once_then_gives_up():
    notes, calls = [], []

    def dead(url, body):
        calls.append(url)
        raise urllib.error.URLError("connection refused")

    tel = telemetry.Telemetry("http://localhost:1", post=dead, notify=notes.append, flush_interval=3600)
    for _ in range(5):
        tel.count("c")
        tel.flush()
    assert len(notes) == 1 and "docker compose up" in notes[0]
    assert len(calls) == 3 and tel.enabled is False  # stopped trying after three failures


def test_a_rejecting_collector_is_reported_as_rejecting_not_unreachable():
    import io
    notes = []

    def refuse(url, body):
        raise urllib.error.HTTPError(url, 400, "Bad Request", {}, io.BytesIO(b"unknown field"))

    tel = telemetry.Telemetry("http://localhost:4318", post=refuse, notify=notes.append, flush_interval=3600)
    tel.count("c")
    tel.flush()
    assert len(notes) == 1 and "rejected /v1/metrics" in notes[0] and "HTTP 400" in notes[0] and "unknown field" in notes[0]


def test_real_http_roundtrip_hits_the_three_otlp_paths():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, self.headers["Content-Type"], json.loads(body)))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}"
        ok, note = telemetry.ping(endpoint)
        assert ok and "reachable" in note
        tel = telemetry.Telemetry(endpoint, flush_interval=3600)
        with tel.span("agent.run"):
            tel.log("INFO", "hello")
        tel.count("agent.runs", 1, {"outcome": "pr_opened"})
        tel.flush()
    finally:
        server.shutdown()
    paths = sorted(p for p, _, _ in seen)
    assert paths == ["/v1/logs", "/v1/metrics", "/v1/traces", "/v1/traces"]  # ping + the real export
    assert {ct for _, ct, _ in seen} == {"application/json"}
    assert telemetry.ping("http://127.0.0.1:9")[0] is False


# ---- the router and the agent loop report what they do

class Fake:
    def __init__(self, name, outcomes):
        self.name, self.model, self.outcomes = name, "m-" + name, list(outcomes)

    def complete(self, messages, tools):
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResult(text=outcome, tool_calls=[], provider=self.name, model=self.model,
                         input_tokens=100, output_tokens=7, latency_s=0.8, finish_reason="stop")


def test_router_reports_failed_attempts_fallbacks_and_tokens(otel):
    tel, cap = otel
    router = LLMRouter([Fake("gemini", [LLMError("HTTP 429", status=429, body="Quota exceeded PerDay")]),
                        Fake("groq", ["done"])], sleep=lambda s: None)
    assert router.complete([], []).provider == "groq"
    tel.flush()
    chat = {s["attrs"]["gen_ai.system"]: s for s in cap.spans()}
    assert chat["gemini"]["status"]["code"] == 2 and chat["gemini"]["attrs"]["error.type"] == "429"
    assert chat["gemini"]["attrs"]["http.response.status_code"] == 429
    assert chat["groq"]["status"]["code"] == 1 and chat["groq"]["attrs"]["gen_ai.usage.input_tokens"] == 100
    assert cap.total("gen_ai.client.operation.duration", **{"gen_ai.system": "gemini", "error.type": "429"}) == 1
    assert cap.total("gen_ai.client.operation.duration", **{"gen_ai.system": "groq"}) == 1
    assert cap.total("agent.llm.fallbacks", **{"failed.provider": "gemini", "answered.provider": "groq",
                                               "error.type": "429"}) == 1
    assert cap.total("agent.llm.tokens", **{"gen_ai.system": "groq", "gen_ai.token.type": "input"}) == 100
    assert cap.total("agent.llm.tokens", **{"gen_ai.system": "groq", "gen_ai.token.type": "output"}) == 7
    warn = [r for r in cap.logs() if r["severityText"] == "WARN"]
    assert warn and warn[0]["attrs"]["error.type"] == "429"


def test_router_counts_time_spent_waiting_for_rate_limits(otel):
    tel, cap = otel
    clock = {"t": 1000.0}

    def sleep(seconds):
        clock["t"] += seconds

    gemini = Fake("gemini", [LLMError("HTTP 429", status=429, body='"retryDelay": "20s"'), "answer"])
    router = LLMRouter([gemini], sleep=sleep, now=lambda: clock["t"], notify=lambda m: None)
    assert router.complete([], []).text == "answer"
    tel.flush()
    assert cap.total("agent.rate_limit.wait") == 21.0
    assert any(s["name"] == "rate_limit_wait" for s in cap.spans())
    assert cap.total("gen_ai.client.operation.duration", **{"error.type": "429"}) == 1


class FakeSandbox:
    def __init__(self):
        self.runs = 0

    def call(self, name, args):
        if name == "run_tests":
            self.runs += 1
            return "exit code: 1\n1 failed" if self.runs == 1 else "exit code: 0\n5 passed"
        if name == "read_file":
            return "ERROR: no such file"
        return "ok"


class Scripted:
    def __init__(self, script):
        self.script = list(script)

    def describe(self):
        return "scripted"

    def complete(self, messages, tools):
        name, args = self.script.pop(0)
        return LLMResult(text="", tool_calls=[ToolCall(f"c{len(self.script)}", name, args)], provider="scripted",
                         model="test", input_tokens=10, output_tokens=2)


def test_agent_loop_counts_tools_failures_and_test_runs(otel):
    tel, cap = otel
    llm = Scripted([("read_file", {"path": "nope.py"}), ("run_tests", {}), ("run_tests", {}),
                    ("finish", {"status": "fixed", "root_cause": "r", "summary": "s"})])
    result = run_agent(llm, FakeSandbox(), {"number": 1, "title": "t", "body": "b"}, log=lambda *_: None)
    assert result.status == "fixed"
    tel.flush()
    assert cap.total("agent.test.runs", result="fail") == 1 and cap.total("agent.test.runs", result="pass") == 1
    assert cap.total("agent.tool.calls", tool="read_file", outcome="error") == 1
    assert cap.total("agent.tool.calls", tool="run_tests", outcome="ok") == 2
    assert cap.total("agent.tool.calls", tool="finish") == 1
    assert cap.total("agent.tool.duration", tool="run_tests") == 2  # histogram observation count
    spans = cap.spans()
    steps = [s for s in spans if s["name"] == "agent.step"]
    tools = [s for s in spans if s["name"].startswith("execute_tool")]
    assert len(steps) == 4 and len(tools) == 3
    assert all(t["parentSpanId"] in {s["spanId"] for s in steps} for t in tools)
    failed_read = next(s for s in tools if s["attrs"]["gen_ai.tool.name"] == "read_file")
    assert failed_read["status"]["code"] == 2
