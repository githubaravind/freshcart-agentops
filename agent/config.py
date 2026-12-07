"""Settings, read from the project's .env file and the environment."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_MODELS = {
    # Model names change often. Override any of them in .env with GEMINI_MODEL / GROQ_MODEL / ANTHROPIC_MODEL.
    "gemini": "gemini-2.5-flash",
    "groq": "llama-3.3-70b-versatile",  # if unavailable, the agent picks another tool-capable model your key can use
    "anthropic": "claude-sonnet-5-5",
}
KEY_VARS = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}


def load_env(path: Path | None = None) -> None:
    """Load KEY=VALUE lines from .env into os.environ (existing variables win)."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


@dataclass
class Settings:
    github_token: str = ""
    github_repo: str = ""
    provider_order: list[str] = field(default_factory=lambda: ["gemini", "groq", "anthropic"])
    keys: dict[str, str] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)
    label: str = "agent-fix"
    workspace: Path = ROOT / "agent-workspace"
    max_steps: int = 30
    otel_endpoint: str = ""  # OTLP/HTTP collector for the agent's own telemetry; empty = off (tests, CI)

    def secrets(self) -> list[str]:
        return [s for s in [self.github_token, *self.keys.values()] if s]


def _otel_endpoint() -> str:
    """Where the agent sends its own traces/metrics/logs. Default: the collector docker-compose publishes."""
    value = os.getenv("AGENT_OTEL_ENDPOINT", "http://localhost:4318").strip()
    return "" if value.lower() in ("", "off", "none", "false", "0") else value


def get_settings() -> Settings:
    load_env()
    order = [p.strip().lower() for p in os.getenv("LLM_PROVIDER_ORDER", "gemini,groq,anthropic").split(",") if p.strip()]
    return Settings(
        github_token=os.getenv("GITHUB_TOKEN", ""),
        github_repo=os.getenv("GITHUB_REPO", ""),
        provider_order=order,
        keys={p: os.getenv(var, "") for p, var in KEY_VARS.items()},
        models={p: os.getenv(f"{p.upper()}_MODEL", default) for p, default in DEFAULT_MODELS.items()},
        label=os.getenv("AGENT_LABEL", "agent-fix"),
        max_steps=int(os.getenv("AGENT_MAX_STEPS", "30")),
        otel_endpoint=_otel_endpoint(),
    )
