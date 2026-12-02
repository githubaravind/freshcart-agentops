import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agent import llm  # noqa: E402
from agent.llm import LLMError, LLMResult, LLMRouter, to_anthropic  # noqa: E402

CONVERSATION = [
    {"role": "system", "content": "be brief"},
    {"role": "user", "content": "fix it"},
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call:1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.py"})}},
        {"id": "call:2", "type": "function", "function": {"name": "search", "arguments": json.dumps({"pattern": "x"})}},
    ]},
    {"role": "tool", "tool_call_id": "call:1", "name": "read_file", "content": "file text"},
    {"role": "tool", "tool_call_id": "call:2", "name": "search", "content": "hits"},
]


def test_to_anthropic_groups_parallel_tool_results_and_cleans_ids():
    system, msgs = to_anthropic(CONVERSATION)
    assert system == "be brief"
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    uses = [b for b in msgs[1]["content"] if b["type"] == "tool_use"]
    assert [u["id"] for u in uses] == ["call_1", "call_2"] and uses[0]["input"] == {"path": "a.py"}
    results = msgs[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["call_1", "call_2"]


class Fake:
    def __init__(self, name, outcomes):
        self.name, self.model, self.outcomes, self.calls = name, "m", list(outcomes), 0

    def complete(self, messages, tools):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResult(text=outcome, tool_calls=[], provider=self.name, model=self.model)


def router(*providers):
    return LLMRouter(list(providers), sleep=lambda s: None)


def test_falls_back_when_first_provider_is_rate_limited_and_cools_it_down():
    gemini = Fake("gemini", [LLMError("quota", status=429)])
    groq = Fake("groq", ["a", "b"])
    r = router(gemini, groq)
    first = r.complete([], [])
    assert first.provider == "groq" and first.failures[0]["provider"] == "gemini"
    second = r.complete([], [])
    assert second.provider == "groq" and gemini.calls == 1  # not retried while cooling down


def test_transient_error_is_retried_once_on_same_provider():
    gemini = Fake("gemini", [LLMError("boom", status=503, retryable=True), "ok"])
    result = router(gemini).complete([], [])
    assert result.text == "ok" and gemini.calls == 2 and result.failures == []


def test_bad_key_is_skipped_for_the_rest_of_the_run():
    gemini = Fake("gemini", [LLMError("bad key", status=401)])
    claude = Fake("anthropic", ["x", "y"])
    r = router(gemini, claude)
    r.complete([], [])
    r.complete([], [])
    assert gemini.calls == 1


def test_all_failing_raises_with_summary():
    r = router(Fake("gemini", [LLMError("down", status=400)]), Fake("groq", [LLMError("down", status=400)]))
    with pytest.raises(LLMError, match="All LLM providers failed"):
        r.complete([], [])


def test_no_keys_gives_clear_message():
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        LLMRouter([]).complete([], [])


def test_openai_compat_parses_tool_calls(monkeypatch):
    def fake_post(url, headers, payload, timeout=120):
        assert url == llm.ENDPOINTS["gemini"] and payload["tool_choice"] == "auto"
        return {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
            {"id": "", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"app/main.py\"}"}}]}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 5}}
    monkeypatch.setattr(llm, "_post", fake_post)
    res = llm.OpenAICompatProvider("gemini", "k", "m").complete([{"role": "user", "content": "hi"}], [])
    assert res.tool_calls[0].name == "read_file" and res.tool_calls[0].arguments == {"path": "app/main.py"}
    assert res.tool_calls[0].id.startswith("call_") and (res.input_tokens, res.output_tokens) == (11, 5)


def test_anthropic_parses_tool_use(monkeypatch):
    def fake_post(url, headers, payload, timeout=120):
        assert headers["x-api-key"] == "k" and payload["tools"][0]["input_schema"]
        return {"content": [{"type": "text", "text": "ok"}, {"type": "tool_use", "id": "toolu_1", "name": "search", "input": {"pattern": "x"}}],
                "usage": {"input_tokens": 7, "output_tokens": 3}, "stop_reason": "tool_use"}
    monkeypatch.setattr(llm, "_post", fake_post)
    tools = [{"name": "search", "description": "d", "parameters": {"type": "object", "properties": {}}}]
    res = llm.AnthropicProvider("k", "m").complete(CONVERSATION, tools)
    assert res.text == "ok" and res.tool_calls[0].arguments == {"pattern": "x"} and res.output_tokens == 3


def test_gemini_keeps_thought_signature_and_gets_dummy_for_foreign_calls():
    own = {"id": "a", "type": "function", "function": {"name": "x", "arguments": "{}"},
           "extra_content": {"google": {"thought_signature": "SIG"}}}
    foreign = {"id": "b", "type": "function", "function": {"name": "x", "arguments": "{}"}}
    msgs = [{"role": "assistant", "content": None, "tool_calls": [own, foreign]}]
    out = llm.OpenAICompatProvider("gemini", "k", "m")._prepare(msgs)[0]["tool_calls"]
    assert out[0]["extra_content"]["google"]["thought_signature"] == "SIG"
    assert out[1]["extra_content"]["google"]["thought_signature"] == "skip_thought_signature_validator"
    assert "extra_content" not in foreign  # original messages are not mutated


def test_groq_never_receives_extra_content():
    call = {"id": "a", "type": "function", "function": {"name": "x", "arguments": "{}"},
            "extra_content": {"google": {"thought_signature": "SIG"}}}
    out = llm.OpenAICompatProvider("groq", "k", "m")._prepare([{"role": "assistant", "content": None, "tool_calls": [call]}])
    assert "extra_content" not in out[0]["tool_calls"][0]


def test_signature_is_parsed_from_gemini_response(monkeypatch):
    sig = {"google": {"thought_signature": "SIG"}}
    monkeypatch.setattr(llm, "_post", lambda *a, **k: {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "z", "type": "function", "extra_content": sig, "function": {"name": "search", "arguments": "{}"}}]}}]})
    res = llm.OpenAICompatProvider("gemini", "k", "m").complete([], [])
    assert res.tool_calls[0].extra == sig


def test_requests_send_a_custom_user_agent(monkeypatch):
    seen = {}
    class R:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return b"{}"
    def fake_urlopen(req, timeout=0):
        seen.update(req.headers)
        return R()
    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    llm._post("https://x", {}, {})
    assert seen.get("User-agent") == "freshcart-fixer/1.0"


# ---- waiting out free-tier limits, model discovery

def err429(body="", **kw):
    return LLMError("HTTP 429", status=429, body=body, **kw)


def test_retry_delay_parsing():
    assert llm.retry_delay(err429('{"details":[{"retryDelay": "34s"}]}')) == 34.0
    assert llm.retry_delay(err429("Rate limit reached. Please try again in 7.5s.")) == 7.5
    assert llm.retry_delay(err429("x", retry_after=12.0)) == 12.0
    assert llm.retry_delay(err429("nothing here")) is None


class Clock:
    def __init__(self): self.t, self.sleeps = 1000.0, []
    def now(self): return self.t
    def sleep(self, seconds): self.sleeps.append(seconds); self.t += seconds


def test_waits_out_a_short_rate_limit_instead_of_failing():
    clock = Clock()
    gemini = Fake("gemini", [err429('"retryDelay": "20s"'), "answer"])
    r = LLMRouter([gemini], sleep=clock.sleep, now=clock.now, notify=lambda m: None)
    result = r.complete([], [])
    assert result.text == "answer" and clock.sleeps == [21.0] and r.total_wait_s == 21.0


def test_daily_quota_is_not_waited_for():
    clock = Clock()
    gemini = Fake("gemini", [err429("Quota exceeded for metric ... PerDay ...")])
    r = LLMRouter([gemini], sleep=clock.sleep, now=clock.now, notify=lambda m: None)
    with pytest.raises(LLMError, match="All LLM providers failed"):
        r.complete([], [])
    assert clock.sleeps == []


def test_no_credit_is_permanent_for_the_run():
    claude = Fake("anthropic", [LLMError("x", status=400, body="Your credit balance is too low")])
    groq = Fake("groq", ["a", "b"])
    r = router(claude, groq)
    r.complete([], [])
    r.complete([], [])
    assert claude.calls == 1


def test_gives_up_when_waiting_would_take_too_long():
    clock = Clock()
    gemini = Fake("gemini", [err429('"retryDelay": "600s"')])
    r = LLMRouter([gemini], sleep=clock.sleep, now=clock.now, notify=lambda m: None)
    with pytest.raises(LLMError):
        r.complete([], [])


def test_groq_switches_to_an_available_model_on_404(monkeypatch):
    seen = []
    def fake_post(url, headers, payload, timeout=120):
        seen.append(payload["model"])
        if payload["model"] == "llama-3.3-70b-versatile":
            raise LLMError("HTTP 404", status=404, body='{"error":{"message":"The model `llama-3.3-70b-versatile` does not exist","code":"model_not_found"}}')
        return {"choices": [{"message": {"content": "hi"}}]}
    monkeypatch.setattr(llm, "_post", fake_post)
    monkeypatch.setattr(llm, "list_models", lambda provider, key: ["openai/gpt-oss-120b", "whisper-large-v3"])
    provider = llm.OpenAICompatProvider("groq", "k", "llama-3.3-70b-versatile")
    assert provider.complete([], []).text == "hi"
    assert seen == ["llama-3.3-70b-versatile", "openai/gpt-oss-120b"] and provider.model == "openai/gpt-oss-120b"


def test_request_too_large_skips_that_provider_for_the_rest_of_the_run():
    groq = Fake("groq", [LLMError("too large", status=413, body="Request too large for model")])
    gemini = Fake("gemini", ["a", "b", "c"])
    r = router(groq, gemini)
    for _ in range(3):
        r.complete([], [])
    assert groq.calls == 1
