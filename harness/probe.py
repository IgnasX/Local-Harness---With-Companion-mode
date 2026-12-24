"""Discover a local OpenAI-compatible server and its models."""

from __future__ import annotations

import json
import os
import shutil
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from harness.config import DEFAULT_ENDPOINTS


@dataclass
class ProbeResult:
    ok: bool
    provider: str
    endpoint: str
    models: list[str] = field(default_factory=list)
    error: str = ""

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "provider": self.provider,
            "endpoint": self.endpoint,
            "models": self.models,
            "error": self.error,
        }


def _get_json(url: str, timeout: float = 2.0) -> dict | list | None:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _model_ids(payload: dict | list | None) -> list[str]:
    if payload is None:
        return []
    if isinstance(payload, list):
        items = payload
    else:
        items = payload.get("data") or payload.get("models") or []
    ids: list[str] = []
    for item in items:
        if isinstance(item, str):
            ids.append(item)
        elif isinstance(item, dict):
            name = item.get("id") or item.get("name") or item.get("model")
            if name:
                ids.append(str(name))
    return ids


def probe_endpoint(provider: str, endpoint: str, timeout: float = 2.0) -> ProbeResult:
    base = endpoint.rstrip("/")
    payload = _get_json(f"{base}/models", timeout=timeout)
    if payload is None:
        return ProbeResult(ok=False, provider=provider, endpoint=endpoint, error="unreachable")
    models = _model_ids(payload)
    return ProbeResult(ok=True, provider=provider, endpoint=endpoint, models=models)


def extra_endpoints() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    env = os.environ.get("HARNESS_ENDPOINT") or os.environ.get("OPENAI_BASE_URL")
    if env:
        found.append(("env", env.rstrip("/")))
    lemon = os.environ.get("LEMONADE_API_BASE")
    if lemon:
        found.append(("lemonade", lemon.rstrip("/")))
    return found


def lms_bin() -> Path | None:
    which = shutil.which("lms")
    if which:
        return Path(which)
    candidate = Path.home() / ".lmstudio" / "bin" / "lms"
    if candidate.is_file():
        return candidate
    return None


def probe_all(timeout: float = 2.0) -> list[ProbeResult]:
    seen: set[str] = set()
    pairs: list[tuple[str, str]] = []
    for provider, endpoint in extra_endpoints() + list(DEFAULT_ENDPOINTS):
        key = endpoint.rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        pairs.append((provider, key))
    if not pairs:
        return []
    with ThreadPoolExecutor(max_workers=len(pairs)) as pool:
        futs = [pool.submit(probe_endpoint, provider, endpoint, timeout) for provider, endpoint in pairs]
        return [fut.result() for fut in futs]


def best(results: list[ProbeResult] | None = None, preferred: str = "") -> ProbeResult | None:
    results = results if results is not None else probe_all()
    live = [r for r in results if r.ok]
    if preferred:
        for r in live:
            if r.provider == preferred:
                return r
        return None
    if not live:
        return None
    # Prefer a server that already has a model loaded.
    with_models = [r for r in live if r.models]
    pool = with_models or live
    order = {"lmstudio": 0, "bionic": 1, "lemonade": 2, "ollama": 3, "vllm": 4, "llamacpp": 5, "env": 6}
    pool.sort(key=lambda r: order.get(r.provider, 9))
    return pool[0]


def pick_model(models: list[str], preferred: str = "") -> str:
    if preferred:
        return preferred
    if not models:
        return preferred
    # Skip embedding models when an instruct/chat model is present.
    chat = [m for m in models if "embed" not in m.lower()]
    return (chat or models)[0]
