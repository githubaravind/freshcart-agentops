"""LLM router: free-tier models first, Claude as the safety net.

Every provider speaks the same internal message format (OpenAI-style chat
messages with tool calls), so a conversation can move from Gemini to Groq to
Claude in the middle of a run if a provider hits its free-tier limit.
Standard library only.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

from . import telemetry as otel

ENDPOINTS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "anthropic": "https://api.anthropic.com/v1/messages",
}


class LLMError(Exception):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False,
                 retry_after: float | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.body = body or message


def retry_delay(err: LLMError) -> float | None:
    """Seconds the provider asked us to wait (header, or text like 'retryDelay: 34s' / 'try again in 7.5s')."""
    if err.retry_after is not None:
        return err.retry_after
    match = re.search(r"retryDelay\W+(\d+(?:\.\d+)?)s", err.body) or \
        re.search(r"(?:retry|try again) in (\d+(?:\.\d+)?)\s*s", err.body, re.I)
    return float(match.group(1)) if match else None


def is_daily_quota(err: LLMError) -> bool:
    return "PerDay" in err.body or "per day" in err.body.lower()


def is_no_credit(err: LLMError) -> bool:
    return "credit balance" in err.body.lower()


def error_type(err: LLMError) -> str:
    """Short label for dashboards: the HTTP status ('429', '413', '403' ...) or 'network' / 'error'."""
    if err.status:
        return str(err.status)
    return "network" if "network error" in str(err) else "error"


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    extra: dict | None = None  # provider extras that must be echoed back (Gemini "thought signature")


@dataclass
class LLMResult:
    text: str
    tool_calls: list[ToolCall]
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    finish_reason: str = ""
    failures: list[dict] = field(default_factory=list)  # providers that failed before this one answered


def _post(url: str, headers: dict, payload: dict, timeout: int = 120) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "freshcart-fixer/1.0", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", "replace")[:4000]
        try:
            header = float(err.headers.get("retry-after", ""))
        except (TypeError, ValueError):
            header = None
        raise LLMError(f"HTTP {err.code}: {body[:500]}", status=err.code, retryable=err.code >= 500,
                       retry_after=header, body=body) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as err:
        raise LLMError(f"network error: {err}", retryable=True) from None


def _get(url: str, headers: dict, timeout: int = 30) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "freshcart-fixer/1.0", **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as err:
        raise LLMError(f"HTTP {err.code}: {err.read().decode('utf-8', 'replace')[:300]}", status=err.code) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as err:
        raise LLMError(f"network error: {err}", retryable=True) from None


MODELS_URLS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/models",
    "groq": "https://api.groq.com/openai/v1/models",
    "anthropic": "https://api.anthropic.com/v1/models",
}
# Tool-calling models worth trying, best first. Used only when the configured model is not available.
PREFERRED_MODELS = {
    "groq": ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "openai/gpt-oss-20b",
             "meta-llama/llama-4-scout-17b-16e-instruct", "moonshotai/kimi-k2-instruct", "qwen/qwen3-32b",
             "llama-3.1-8b-instant"],
    "gemini": ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"],
}


def list_models(provider: str, api_key: str) -> list[str]:
    """Model ids this API key can use."""
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"} if provider == "anthropic" \
        else {"Authorization": f"Bearer {api_key}"}
    data = _get(MODELS_URLS[provider], headers)
    return sorted(m["id"].removeprefix("models/") for m in data.get("data", []))


def _safe_json(text: str | None) -> dict:
    try:
        value = json.loads(text or "{}")
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}


def _clean_id(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", value)


# --------------------------------------------------------------------------- providers

class OpenAICompatProvider:
    """Gemini and Groq both expose an OpenAI-compatible chat-completions API."""

    def __init__(self, name: str, api_key: str, model: str):
        self.name, self.api_key, self.model = name, api_key, model

    def _prepare(self, messages: list[dict]) -> list[dict]:
        """Gemini needs a thought signature on every tool call in the history; others reject unknown fields."""
        prepared = []
        for m in messages:
            if m.get("tool_calls"):
                m = {**m, "tool_calls": [dict(tc) for tc in m["tool_calls"]]}
                for tc in m["tool_calls"]:
                    if self.name == "gemini":
                        # calls made by another provider have no signature: Google documents this value for that case
                        tc.setdefault("extra_content", {"google": {"thought_signature": "skip_thought_signature_validator"}})
                    else:
                        tc.pop("extra_content", None)
            prepared.append(m)
        return prepared

    def complete(self, messages: list[dict], tools: list[dict]) -> LLMResult:
        try:
            return self._complete(messages, tools)
        except LLMError as err:
            if err.status == 404 and "model" in err.body.lower() and self._switch_model():
                return self._complete(messages, tools)
            raise

    def _switch_model(self) -> bool:
        """The configured model is gone or not allowed for this key: pick another one the key can use."""
        try:
            available = set(list_models(self.name, self.api_key))
        except LLMError:
            return False
        for candidate in PREFERRED_MODELS.get(self.name, []):
            if candidate in available and candidate != self.model:
                print(f"  note: model '{self.model}' is not available for your {self.name} key; using '{candidate}' instead "
                      f"(set {self.name.upper()}_MODEL in .env to make this permanent)")
                otel.log("WARN", f"{self.name}: model '{self.model}' unavailable, switched to '{candidate}'",
                         {"gen_ai.system": self.name, "gen_ai.request.model": candidate})
                self.model = candidate
                return True
        return False

    def _complete(self, messages: list[dict], tools: list[dict]) -> LLMResult:
        payload = {
            "model": self.model,
            "messages": self._prepare(messages),
            "tools": [{"type": "function", "function": t} for t in tools],
            "tool_choice": "auto",
            "temperature": 0,
        }
        started = time.time()
        data = _post(ENDPOINTS[self.name], {"Authorization": f"Bearer {self.api_key}"}, payload)
        try:
            choice = data["choices"][0]
            message = choice["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMError(f"unexpected response shape: {str(data)[:200]}") from None
        calls = [
            ToolCall(
                id=_clean_id(tc.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                name=tc["function"]["name"],
                arguments=_safe_json(tc["function"].get("arguments")),
                extra=tc.get("extra_content"),
            )
            for tc in (message.get("tool_calls") or [])
        ]
        usage = data.get("usage") or {}
        return LLMResult(
            text=message.get("content") or "",
            tool_calls=calls,
            provider=self.name,
            model=self.model,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            latency_s=time.time() - started,
            finish_reason=choice.get("finish_reason") or "",
        )


def to_anthropic(messages: list[dict]) -> tuple[str, list[dict]]:
    """Convert internal (OpenAI-style) messages to Anthropic's system + messages."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    out: list[dict] = []
    for m in messages:
        role = m["role"]
        if role == "system":
            continue
        if role == "user":
            out.append({"role": "user", "content": m["content"]})
        elif role == "assistant":
            blocks: list[dict] = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                blocks.append({
                    "type": "tool_use",
                    "id": _clean_id(tc["id"]),
                    "name": tc["function"]["name"],
                    "input": _safe_json(tc["function"].get("arguments")),
                })
            out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no content)"}]})
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": _clean_id(m["tool_call_id"]), "content": m["content"]}
            last = out[-1] if out else None
            if last and last["role"] == "user" and isinstance(last["content"], list) \
                    and last["content"] and last["content"][0].get("type") == "tool_result":
                last["content"].append(block)  # parallel tool results go in one user turn
            else:
                out.append({"role": "user", "content": [block]})
    return system, out


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, model: str):
        self.api_key, self.model = api_key, model

    def complete(self, messages: list[dict], tools: list[dict]) -> LLMResult:
        system, converted = to_anthropic(messages)
        payload = {
            "model": self.model,
            "max_tokens": 4096,
            "temperature": 0,
            "system": system,
            "messages": converted,
            "tools": [
                {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                for t in tools
            ],
        }
        started = time.time()
        data = _post(
            ENDPOINTS["anthropic"],
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            payload,
        )
        text, calls = [], []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                calls.append(ToolCall(_clean_id(block["id"]), block["name"], block.get("input") or {}))
        usage = data.get("usage") or {}
        return LLMResult(
            text="\n".join(text),
            tool_calls=calls,
            provider=self.name,
            model=self.model,
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            latency_s=time.time() - started,
            finish_reason=data.get("stop_reason") or "",
        )


# --------------------------------------------------------------------------- router

class LLMRouter:
    """Tries providers in order; falls back when one is down, rate-limited or rejects the request.

    If every provider is rate-limited for a short time (free tiers allow only a few requests a minute),
    it waits for the earliest one to recover instead of failing the whole run.
    """

    MAX_WAIT_PER_CALL = 240  # seconds
    DEFAULT_RATE_LIMIT_WAIT = 30

    def __init__(self, providers: list, sleep=time.sleep, now=time.time, notify=print):
        self.providers = providers
        self._sleep, self._now, self.notify = sleep, now, notify
        self._cooldown: dict[str, tuple[float, bool]] = {}  # provider -> (until, short_and_worth_waiting_for)
        self.calls: list[LLMResult] = []  # every successful call, for run records and Step 4 metrics
        self.total_wait_s = 0.0

    @classmethod
    def from_settings(cls, settings) -> "LLMRouter":
        providers = []
        for name in settings.provider_order:
            key = settings.keys.get(name, "")
            if not key:
                continue
            model = settings.models[name]
            providers.append(AnthropicProvider(key, model) if name == "anthropic"
                             else OpenAICompatProvider(name, key, model))
        return cls(providers)

    def describe(self) -> str:
        return " -> ".join(f"{p.name}({p.model})" for p in self.providers) or "(no providers configured)"

    def _set_cooldown(self, name: str, err: LLMError) -> None:
        if err.status in (401, 403, 413) or is_no_credit(err):
            # bad key / no credit / conversation too big for this provider's limit (it only grows): not this run
            self._cooldown[name] = (self._now() + 3600, False)
        elif err.status == 429:
            if is_daily_quota(err):
                self._cooldown[name] = (self._now() + 3600, False)  # daily quota: waiting won't help
            else:
                wait = retry_delay(err) or self.DEFAULT_RATE_LIMIT_WAIT
                self._cooldown[name] = (self._now() + wait, True)

    def _attempt(self, provider, messages: list[dict], tools: list[dict], attempt: int) -> LLMResult:
        """One call to one provider, recorded as a trace span plus GenAI metrics (success or failure)."""
        base = {"gen_ai.system": provider.name, "gen_ai.request.model": provider.model}
        started = time.time()
        with otel.span(f"chat {provider.model}",
                       {**base, "gen_ai.operation.name": "chat", "agent.llm.attempt": attempt}, otel.CLIENT) as span:
            try:
                result = provider.complete(messages, tools)
            except LLMError as err:
                kind = error_type(err)
                span.update({"error.type": kind, "http.response.status_code": err.status})
                span.fail(f"{provider.name}: {' '.join(str(err).split())[:200]}")
                otel.observe("gen_ai.client.operation.duration", time.time() - started,
                             {**base, "gen_ai.operation.name": "chat", "error.type": kind}, unit="s",
                             description="Duration of LLM calls (failed calls carry error.type)")
                otel.log("WARN", f"LLM call to {provider.name}/{provider.model} failed: {' '.join(str(err).split())[:300]}",
                         {**base, "error.type": kind})
                raise
            attrs = {"gen_ai.system": result.provider, "gen_ai.request.model": result.model}
            span.update({**attrs, "gen_ai.usage.input_tokens": result.input_tokens,
                         "gen_ai.usage.output_tokens": result.output_tokens,
                         "gen_ai.response.finish_reasons": result.finish_reason,
                         "agent.llm.tool_calls": len(result.tool_calls)})
            otel.observe("gen_ai.client.operation.duration", result.latency_s or (time.time() - started),
                         {**attrs, "gen_ai.operation.name": "chat"}, unit="s",
                         description="Duration of LLM calls (failed calls carry error.type)")
            for kind, tokens in (("input", result.input_tokens), ("output", result.output_tokens)):
                otel.count("agent.llm.tokens", tokens, {**attrs, "gen_ai.token.type": kind},
                           description="Tokens sent to / received from the LLM")
            return result

    def complete(self, messages: list[dict], tools: list[dict]) -> LLMResult:
        if not self.providers:
            raise LLMError("No LLM API keys configured. Add GEMINI_API_KEY (free) to .env.")
        failures: list[dict] = []
        waited = 0.0
        while True:
            for provider in self.providers:
                if self._cooldown.get(provider.name, (0, False))[0] > self._now():
                    continue
                for attempt in (1, 2):
                    try:
                        result = self._attempt(provider, messages, tools, attempt)
                        result.failures = failures
                        self.calls.append(result)
                        for failed in failures:
                            otel.count("agent.llm.fallbacks", 1,
                                       {"failed.provider": failed["provider"], "answered.provider": result.provider,
                                        "error.type": failed["error_type"]},
                                       description="Times another provider had to answer after one failed")
                        return result
                    except LLMError as err:
                        if err.retryable and err.status != 429 and attempt == 1:
                            self._sleep(2)
                            continue
                        failures.append({"provider": provider.name, "model": provider.model,
                                         "status": err.status, "error": str(err)[:600], "error_type": error_type(err)})
                        self._set_cooldown(provider.name, err)
                        break
            # every provider failed or is cooling down: wait for the soonest short rate limit, if any
            now = self._now()
            short = [until - now for until, waitable in self._cooldown.values() if waitable and until > now]
            if short and waited + min(short) <= self.MAX_WAIT_PER_CALL:
                pause = min(short) + 1
                self.notify(f"  all providers are rate-limited; waiting {pause:.0f}s (free-tier limit) ...")
                with otel.span("rate_limit_wait", {"agent.wait.seconds": round(pause, 1)}):
                    self._sleep(pause)
                otel.count("agent.rate_limit.wait", pause, unit="s",
                           description="Seconds spent waiting because every provider was rate-limited")
                otel.log("INFO", f"all providers rate-limited; waited {pause:.0f}s", {"agent.wait.seconds": round(pause, 1)})
                waited += pause
                self.total_wait_s += pause
                continue
            summary = "\n".join(f"  - {f['provider']}: {' '.join(f['error'].split())[:300]}" for f in failures)
            raise LLMError(f"All LLM providers failed:\n{summary}")
