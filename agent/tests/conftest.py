"""Shared helpers: a fake OTLP collector and a checker for the OTLP/HTTP JSON the agent sends."""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agent import telemetry  # noqa: E402

HEX32, HEX16, DIGITS = re.compile(r"^[0-9a-f]{32}$"), re.compile(r"^[0-9a-f]{16}$"), re.compile(r"^\d+$")


def check_attributes(attrs):
    for kv in attrs:
        assert set(kv) == {"key", "value"} and isinstance(kv["key"], str), kv
        (kind, value), = kv["value"].items()
        assert kind in ("stringValue", "intValue", "doubleValue", "boolValue"), kv
        if kind == "intValue":
            assert isinstance(value, str) and re.match(r"^-?\d+$", value), kv  # 64-bit ints travel as strings
        elif kind == "stringValue":
            assert isinstance(value, str)
        elif kind == "boolValue":
            assert isinstance(value, bool)
        else:
            assert isinstance(value, float)


def check_resource(resource):
    check_attributes(resource["attributes"])
    names = {kv["key"]: kv["value"] for kv in resource["attributes"]}
    assert names["service.name"] == {"stringValue": "freshcart-agent"}
    assert "service.instance.id" in names


def check_traces(payload):
    for rs in payload["resourceSpans"]:
        check_resource(rs["resource"])
        for ss in rs["scopeSpans"]:
            for s in ss["spans"]:
                assert HEX32.match(s["traceId"]) and HEX16.match(s["spanId"]), s
                assert "parentSpanId" not in s or HEX16.match(s["parentSpanId"]), s
                assert isinstance(s["name"], str) and s["name"] and s["kind"] in (1, 2, 3, 4, 5)
                assert DIGITS.match(s["startTimeUnixNano"]) and DIGITS.match(s["endTimeUnixNano"])
                assert int(s["endTimeUnixNano"]) >= int(s["startTimeUnixNano"])
                check_attributes(s["attributes"])
                assert s["status"]["code"] in (0, 1, 2)


def check_metrics(payload):
    for rm in payload["resourceMetrics"]:
        check_resource(rm["resource"])
        for sm in rm["scopeMetrics"]:
            for m in sm["metrics"]:
                assert m["name"] and ("sum" in m) != ("histogram" in m), m
                body = m.get("sum") or m["histogram"]
                assert body["aggregationTemporality"] == 2  # cumulative: what Prometheus expects
                assert body["dataPoints"], m
                for dp in body["dataPoints"]:
                    check_attributes(dp["attributes"])
                    assert DIGITS.match(dp["startTimeUnixNano"]) and DIGITS.match(dp["timeUnixNano"])
                    if "sum" in m:
                        assert body["isMonotonic"] is True
                        assert isinstance(dp.get("asDouble"), float) or "asInt" in dp
                    else:
                        bounds = dp["explicitBounds"]
                        assert bounds == sorted(bounds) and len(dp["bucketCounts"]) == len(bounds) + 1
                        assert all(isinstance(c, str) and DIGITS.match(c) for c in dp["bucketCounts"])
                        assert sum(int(c) for c in dp["bucketCounts"]) == int(dp["count"])
                        assert isinstance(dp["sum"], (int, float))


def check_logs(payload):
    for rl in payload["resourceLogs"]:
        check_resource(rl["resource"])
        for sl in rl["scopeLogs"]:
            for rec in sl["logRecords"]:
                assert DIGITS.match(rec["timeUnixNano"]) and isinstance(rec["severityNumber"], int)
                assert "stringValue" in rec["body"]
                check_attributes(rec["attributes"])
                assert "traceId" not in rec or HEX32.match(rec["traceId"])


CHECKERS = {"/v1/traces": check_traces, "/v1/metrics": check_metrics, "/v1/logs": check_logs}


def attrs_of(items):
    out = {}
    for kv in items:
        (kind, value), = kv["value"].items()
        out[kv["key"]] = int(value) if kind == "intValue" else value
    return out


class Capture:
    """Stands in for the collector: every export is validated, then kept for the test to inspect."""

    def __init__(self):
        self.requests = []  # (path, payload)

    def __call__(self, url, body):
        path = "/" + url.split("//", 1)[1].split("/", 1)[1]
        payload = json.loads(body)
        CHECKERS[path](payload)
        self.requests.append((path, payload))

    def spans(self):
        return [{**s, "attrs": attrs_of(s["attributes"])}
                for path, p in self.requests if path == "/v1/traces"
                for rs in p["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]

    def logs(self):
        return [{**r, "attrs": attrs_of(r["attributes"])}
                for path, p in self.requests if path == "/v1/logs"
                for rl in p["resourceLogs"] for sl in rl["scopeLogs"] for r in sl["logRecords"]]

    def metric(self, name):
        """Latest cumulative data points of one metric: list of (attributes, point)."""
        latest = None
        for path, p in self.requests:
            if path != "/v1/metrics":
                continue
            for rm in p["resourceMetrics"]:
                for sm in rm["scopeMetrics"]:
                    for m in sm["metrics"]:
                        if m["name"] == name:
                            latest = m
        if latest is None:
            return []
        body = latest.get("sum") or latest["histogram"]
        return [(attrs_of(dp["attributes"]), dp) for dp in body["dataPoints"]]

    def total(self, name, **labels):
        """Counter value (or histogram observation count) summed over points matching the labels."""
        total = 0.0
        for attrs, dp in self.metric(name):
            if all(str(attrs.get(k)) == str(v) for k, v in labels.items()):
                total += dp["asDouble"] if "asDouble" in dp else int(dp["count"])
        return total


@pytest.fixture()
def otel(monkeypatch):
    """Telemetry switched on, exporting to an in-memory 'collector'. Call tel.flush() to send."""
    capture = Capture()
    tel = telemetry.Telemetry("http://collector:4318", post=capture, flush_interval=3600,
                              scrub=["SECRET123"], notify=lambda *_: None)
    monkeypatch.setattr(telemetry, "_tel", tel)
    return tel, capture
