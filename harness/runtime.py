"""Detect downloaded models and actually load/unload them.

LM Studio: native REST `/api/v1/models/{load,unload}`, then `lms` CLI.
Lemonade: `/api/v1/models` + `/api/v1/health`, load/unload via `/api/v1/{load,unload}`.
Ollama: `/api/tags` + `/api/ps`, unload with keep_alive=0.
llama.cpp / vLLM: one process, one model — reported as such.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from typing import Any

from harness.config import Config
from harness.probe import lms_bin

_SWITCH_LOCK = threading.Lock()


class RuntimeError_(RuntimeError):
    pass


@dataclass
class ModelInfo:
    id: str
    label: str
    type: str = "llm"
    loaded: bool = False
    instance_id: str = ""
    size_bytes: int = 0
    vision: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "type": self.type,
            "loaded": self.loaded,
            "instance_id": self.instance_id,
            "size_bytes": self.size_bytes,
            "vision": self.vision,
        }


_INV_CACHE: dict[str, tuple[float, list["ModelInfo"]]] = {}
_INV_TTL = 2.5


def invalidate_inventory() -> None:
    _INV_CACHE.clear()


def native_root(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    return base.rstrip("/")


def lemonade_root(endpoint: str) -> str:
    """Host root for Lemonade (`…/api/v1` or `…/v1` → `http://127.0.0.1:13305`)."""
    base = (endpoint or "").rstrip("/")
    for suffix in ("/api/v1", "/v1"):
        if base.endswith(suffix):
            return base[: -len(suffix)].rstrip("/")
    return native_root(base)


def is_lemonade(cfg: Config | None = None, *, endpoint: str = "", provider: str = "") -> bool:
    prov = (provider or (cfg.provider if cfg else "") or "").lower()
    ep = endpoint or (cfg.endpoint if cfg else "") or ""
    return prov == "lemonade" or ":13305" in ep


def _request_json(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    api_key: str = "local",
    timeout: float = 8.0,
) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            code = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, _maybe_json(raw)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError_(f"cannot reach {url}: {exc}") from exc
    return code, _maybe_json(raw)


def _maybe_json(raw: str) -> Any:
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"raw": raw[:500]}


def parse_v1_models(payload: Any) -> list[ModelInfo]:
    items = []
    if isinstance(payload, dict):
        items = payload.get("models") or payload.get("data") or []
    elif isinstance(payload, list):
        items = payload
    out: list[ModelInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("key") or item.get("id") or "").strip()
        if not mid:
            continue
        kind = str(item.get("type") or "llm").lower()
        if kind in {"embeddings", "embedding"}:
            kind = "embedding"
        instances = item.get("loaded_instances") or []
        loaded = bool(instances) or str(item.get("state") or "").lower() == "loaded"
        inst = ""
        if instances and isinstance(instances[0], dict):
            inst = str(instances[0].get("id") or mid)
        elif loaded:
            inst = mid
        caps = item.get("capabilities")
        if not isinstance(caps, dict):
            caps = {}
        low = mid.lower()
        vision = bool(caps.get("vision")) or kind in {"vlm"} or any(
            tag in low for tag in ("gemma-3", "llava", "qwen2-vl", "qwen-vl", "pixtral", "internvl")
        )
        out.append(
            ModelInfo(
                id=mid,
                label=str(item.get("display_name") or item.get("displayName") or mid),
                type=kind,
                loaded=loaded,
                instance_id=inst,
                size_bytes=int(item.get("size_bytes") or item.get("sizeBytes") or 0),
                vision=vision,
            )
        )
    return out


def _lms_json(args: list[str], timeout: float = 20.0) -> Any:
    binary = lms_bin()
    if binary is None:
        raise RuntimeError_("lms CLI not found")
    try:
        proc = subprocess.run(
            [str(binary), *args, "--json"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError_(f"lms failed: {exc}") from exc
    if proc.returncode != 0:
        raise RuntimeError_(proc.stderr.strip() or proc.stdout.strip() or "lms failed")
    return json.loads(proc.stdout or "[]")


def inventory_lmstudio(endpoint: str, api_key: str = "local") -> list[ModelInfo]:
    root = native_root(endpoint)
    try:
        code, payload = _request_json(f"{root}/api/v1/models", api_key=api_key, timeout=4.0)
        if code == 200:
            models = parse_v1_models(payload)
            if models:
                return models
        code, payload = _request_json(f"{root}/api/v0/models", api_key=api_key, timeout=4.0)
        if code == 200:
            models = parse_v1_models(payload)
            if models:
                return models
    except RuntimeError_:
        pass
    try:
        listed = _lms_json(["ls"])
        running = _lms_json(["ps"])
    except RuntimeError_:
        return []
    loaded_ids = set()
    if isinstance(running, list):
        for item in running:
            if isinstance(item, dict):
                loaded_ids.add(str(item.get("identifier") or item.get("modelKey") or ""))
    out: list[ModelInfo] = []
    rows = listed if isinstance(listed, list) else []
    for item in rows:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("modelKey") or item.get("indexedModelIdentifier") or "")
        if not mid:
            continue
        kind = str(item.get("type") or "llm")
        low = mid.lower()
        vision = bool(item.get("vision")) or any(
            tag in low for tag in ("gemma-3", "llava", "qwen2-vl", "qwen-vl", "pixtral", "internvl")
        )
        out.append(
            ModelInfo(
                id=mid,
                label=str(item.get("displayName") or mid),
                type="embedding" if kind == "embedding" else kind,
                loaded=mid in loaded_ids,
                instance_id=mid if mid in loaded_ids else "",
                size_bytes=int(item.get("sizeBytes") or 0),
                vision=vision,
            )
        )
    return out


_LEMONADE_NON_CHAT = {
    "embedding",
    "embeddings",
    "image",
    "tts",
    "transcription",
    "reranking",
    "classification",
    "audio",
}


def lemonade_loaded_ids(health: Any) -> set[str]:
    ids: set[str] = set()
    if not isinstance(health, dict):
        return ids
    one = health.get("model_loaded")
    if isinstance(one, str) and one.strip():
        ids.add(one.strip())
    for item in health.get("all_models_loaded") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("model_name") or item.get("id")
        if not name:
            continue
        status = str(item.get("status") or "").lower()
        if item.get("loaded") is False:
            continue
        if status in {"error", "failed", "unloaded"}:
            continue
        ids.add(str(name))
    return ids


def parse_lemonade_models(payload: Any, loaded_ids: set[str] | None = None) -> list[ModelInfo]:
    loaded_ids = loaded_ids or set()
    items: list[Any] = []
    if isinstance(payload, dict):
        items = payload.get("data") or payload.get("models") or []
    elif isinstance(payload, list):
        items = payload
    out: list[ModelInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or item.get("model") or "").strip()
        if not mid:
            continue
        labels = [str(x).lower() for x in (item.get("labels") or [])]
        kind = str(item.get("type") or "").lower()
        if not kind:
            kind = next((tag for tag in _LEMONADE_NON_CHAT if tag in labels), "llm")
        if kind in {"embeddings"}:
            kind = "embedding"
        vision = "vision" in labels or bool(item.get("vision"))
        raw_size = item.get("size") or item.get("size_bytes") or 0
        try:
            size_f = float(raw_size)
        except (TypeError, ValueError):
            size_f = 0.0
        # Catalog `size` is GiB (e.g. 22.1); a huge integer is already bytes.
        size_bytes = int(size_f) if size_f >= 10_000 else int(size_f * 1024**3)
        out.append(
            ModelInfo(
                id=mid,
                label=str(item.get("display_name") or item.get("name") or mid),
                type=kind,
                loaded=mid in loaded_ids or str(item.get("state") or "").lower() == "loaded",
                instance_id=mid if mid in loaded_ids else "",
                size_bytes=size_bytes,
                vision=vision,
            )
        )
    return out


def inventory_lemonade(endpoint: str, api_key: str = "lemonade") -> list[ModelInfo]:
    root = lemonade_root(endpoint)
    payload: Any = {}
    try:
        code, payload = _request_json(f"{root}/api/v1/models", api_key=api_key, timeout=4.0)
        if code != 200:
            code, payload = _request_json(f"{root}/v1/models", api_key=api_key, timeout=4.0)
        if code != 200:
            return []
    except RuntimeError_:
        return []
    loaded: set[str] = set()
    try:
        hcode, health = _request_json(f"{root}/api/v1/health", api_key=api_key, timeout=4.0)
        if hcode == 200:
            loaded = lemonade_loaded_ids(health)
    except RuntimeError_:
        pass
    return parse_lemonade_models(payload, loaded)


def inventory_ollama(endpoint: str) -> list[ModelInfo]:
    root = native_root(endpoint)
    try:
        _, tags = _request_json(f"{root}/api/tags", timeout=4.0)
        _, ps = _request_json(f"{root}/api/ps", timeout=4.0)
    except RuntimeError_:
        return []
    loaded = set()
    for item in (ps or {}).get("models") or []:
        name = item.get("name") or item.get("model")
        if name:
            loaded.add(str(name))
    out: list[ModelInfo] = []
    for item in (tags or {}).get("models") or []:
        name = str(item.get("name") or "")
        if not name:
            continue
        out.append(
            ModelInfo(
                id=name,
                label=name,
                type="llm",
                loaded=name in loaded,
                instance_id=name if name in loaded else "",
                size_bytes=int(item.get("size") or 0),
            )
        )
    return out


def inventory(cfg: Config) -> list[ModelInfo]:
    key = f"{(cfg.provider or '').lower()}|{cfg.endpoint}"
    now = time.time()
    hit = _INV_CACHE.get(key)
    if hit and now - hit[0] < _INV_TTL:
        return hit[1]
    models = _inventory(cfg)
    _INV_CACHE[key] = (now, models)
    return models


def _inventory(cfg: Config) -> list[ModelInfo]:
    provider = (cfg.provider or "").lower()
    if provider in {"ollama"} or ":11434" in cfg.endpoint:
        models = inventory_ollama(cfg.endpoint)
        if models:
            return models
    if is_lemonade(cfg):
        models = inventory_lemonade(cfg.endpoint, cfg.api_key)
        if models:
            return models
    models = inventory_lmstudio(cfg.endpoint, cfg.api_key)
    if models:
        return models
    # Last resort: OpenAI /v1/models (downloaded-or-served, no loaded flag).
    from harness.probe import probe_endpoint

    hit = probe_endpoint(provider or "openai", cfg.endpoint, timeout=1.5)
    return [
        ModelInfo(id=m, label=m, type="embedding" if "embed" in m.lower() else "llm")
        for m in hit.models
    ]


def apply_backend(cfg: Config, *, provider: str = "", endpoint: str = "") -> Config:
    """Point this config at one live OpenAI-compatible server."""
    from harness.config import DEFAULT_ENDPOINTS

    provider = (provider or "").strip().lower()
    endpoint = (endpoint or "").strip()
    if provider and not endpoint:
        endpoint = dict(DEFAULT_ENDPOINTS).get(provider, "")
        if not endpoint:
            raise RuntimeError_(f"unknown backend {provider!r}")
    if not endpoint:
        raise RuntimeError_("backend endpoint required")
    if not provider:
        if ":13305" in endpoint:
            provider = "lemonade"
        elif ":11434" in endpoint:
            provider = "ollama"
        elif ":8080" in endpoint:
            provider = "llamacpp"
        elif ":8000" in endpoint:
            provider = "vllm"
        elif ":1234" in endpoint:
            provider = "lmstudio"
        elif ":1235" in endpoint:
            provider = "bionic"
        else:
            provider = "openai"
    cfg.provider = provider
    cfg.endpoint = endpoint
    if provider == "lemonade" and cfg.api_key in {"", "local"}:
        cfg.api_key = "lemonade"
    elif provider and provider != "lemonade" and cfg.api_key == "lemonade":
        cfg.api_key = "local"
    return cfg


def list_backends(cfg: Config, timeout: float = 0.45) -> list[dict[str, Any]]:
    """Live local servers and the models each one currently has."""
    from harness.probe import probe_all

    out: list[dict[str, Any]] = []
    for hit in probe_all(timeout=timeout):
        if not hit.ok:
            continue
        sub = replace(cfg, endpoint=hit.endpoint, provider=hit.provider)
        if hit.provider == "lemonade" and sub.api_key in {"", "local"}:
            sub = replace(sub, api_key="lemonade")
        catalog = chat_models(inventory(sub))
        current = loaded_llm(catalog)
        out.append(
            {
                "provider": hit.provider,
                "endpoint": hit.endpoint,
                "ok": True,
                "model": current,
                "mounted": bool(current),
                "models": [m.id for m in catalog],
                "catalog": [m.as_dict() for m in catalog],
            }
        )
    return out


def chat_models(models: list[ModelInfo]) -> list[ModelInfo]:
    return [m for m in models if m.type not in {"embedding", "embeddings"}]


def loaded_llm(models: list[ModelInfo], fallback: str = "") -> str:
    for m in chat_models(models):
        if m.loaded:
            return m.id
    return fallback


def _unload_lmstudio(endpoint: str, instance_id: str, api_key: str) -> None:
    root = native_root(endpoint)
    try:
        code, payload = _request_json(
            f"{root}/api/v1/models/unload",
            method="POST",
            body={"instance_id": instance_id},
            api_key=api_key,
            timeout=60.0,
        )
        if code < 300:
            return
        if code == 404:
            return
        raise RuntimeError_(str(payload))
    except RuntimeError_:
        binary = lms_bin()
        if binary is None:
            raise
        subprocess.run(
            [str(binary), "unload", instance_id],
            check=False,
            timeout=60,
            capture_output=True,
            text=True,
        )


def _load_lmstudio(endpoint: str, model_id: str, api_key: str) -> None:
    root = native_root(endpoint)
    try:
        code, payload = _request_json(
            f"{root}/api/v1/models/load",
            method="POST",
            body={"model": model_id},
            api_key=api_key,
            timeout=300.0,
        )
        if code < 300:
            return
        raise RuntimeError_(f"load failed ({code}): {payload}")
    except RuntimeError_ as exc:
        binary = lms_bin()
        if binary is None:
            raise
        proc = subprocess.run(
            [str(binary), "load", model_id, "-y"],
            check=False,
            timeout=300,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError_(proc.stderr.strip() or proc.stdout.strip() or str(exc)) from exc


def _unload_ollama(endpoint: str, model_id: str) -> None:
    root = native_root(endpoint)
    _request_json(
        f"{root}/api/generate",
        method="POST",
        body={"model": model_id, "keep_alive": 0},
        timeout=30.0,
    )


def _lemonade_post(endpoint: str, path: str, model_id: str, api_key: str, timeout: float) -> None:
    root = lemonade_root(endpoint)
    last: Any = None
    for body in ({"model_name": model_id}, {"model": model_id}):
        code, payload = _request_json(
            f"{root}{path}",
            method="POST",
            body=body,
            api_key=api_key or "lemonade",
            timeout=timeout,
        )
        last = payload
        if code < 300:
            return
        if code == 404:
            break
    raise RuntimeError_(f"lemonade {path} failed: {last}")


def _load_lemonade(endpoint: str, model_id: str, api_key: str) -> None:
    _lemonade_post(endpoint, "/api/v1/load", model_id, api_key, 300.0)


def _unload_lemonade(endpoint: str, model_id: str, api_key: str) -> None:
    if not model_id:
        return
    _lemonade_post(endpoint, "/api/v1/unload", model_id, api_key, 120.0)


def select_model(cfg: Config, model_id: str) -> dict[str, Any]:
    """Eject other LLMs, mount `model_id`, return inventory snapshot."""
    with _SWITCH_LOCK:
        return _select_model(cfg, model_id)


def _select_model(cfg: Config, model_id: str) -> dict[str, Any]:
    model_id = (model_id or "").strip()
    if not model_id:
        raise RuntimeError_("no model id")
    models = inventory(cfg)
    known = chat_models(models)
    if known and model_id not in {m.id for m in known}:
        raise RuntimeError_(f"unknown model {model_id!r}. available: {', '.join(m.id for m in known)}")

    provider = (cfg.provider or "").lower()
    ollama = provider == "ollama" or ":11434" in cfg.endpoint
    lemonade = is_lemonade(cfg)
    already = next((m for m in models if m.id == model_id and m.loaded), None)
    if already:
        return {"ok": True, "model": model_id, "action": "already-loaded", "models": [m.as_dict() for m in models]}

    others = [m for m in chat_models(models) if m.loaded and m.id != model_id]
    for other in others:
        ident = other.instance_id or other.id
        if ollama:
            _unload_ollama(cfg.endpoint, ident)
        elif lemonade:
            _unload_lemonade(cfg.endpoint, ident, cfg.api_key)
        else:
            _unload_lmstudio(cfg.endpoint, ident, cfg.api_key)

    if ollama:
        # Ollama loads on first chat; poke a 0-token generate to mount now.
        root = native_root(cfg.endpoint)
        _request_json(
            f"{root}/api/generate",
            method="POST",
            body={"model": model_id, "prompt": "", "keep_alive": "30m"},
            timeout=300.0,
        )
    elif lemonade:
        _load_lemonade(cfg.endpoint, model_id, cfg.api_key)
    else:
        _load_lmstudio(cfg.endpoint, model_id, cfg.api_key)

    invalidate_inventory()
    models = inventory(cfg)
    loaded = loaded_llm(models, model_id)
    return {
        "ok": True,
        "model": loaded or model_id,
        "action": "switched",
        "ejected": [m.id for m in others],
        "models": [m.as_dict() for m in models],
    }


def eject_all(cfg: Config) -> dict[str, Any]:
    """Unload every mounted model so RAM is empty."""
    with _SWITCH_LOCK:
        return _eject_all(cfg)


def _eject_all(cfg: Config) -> dict[str, Any]:
    models = inventory(cfg)
    loaded = [m for m in models if m.loaded]
    provider = (cfg.provider or "").lower()
    ollama = provider == "ollama" or ":11434" in cfg.endpoint
    lemonade = is_lemonade(cfg)
    ejected = []
    for item in loaded:
        ident = item.instance_id or item.id
        if ollama:
            _unload_ollama(cfg.endpoint, ident)
        elif lemonade:
            _unload_lemonade(cfg.endpoint, ident, cfg.api_key)
        else:
            _unload_lmstudio(cfg.endpoint, ident, cfg.api_key)
        ejected.append(item.id)
    if not ollama and not lemonade:
        binary = lms_bin()
        if binary is not None:
            subprocess.run(
                [str(binary), "unload", "--all"],
                check=False,
                timeout=60,
                capture_output=True,
                text=True,
            )
    invalidate_inventory()
    models = inventory(cfg)
    still = [m.id for m in models if m.loaded]
    return {
        "ok": not still,
        "action": "ejected",
        "ejected": ejected,
        "model": "",
        "models": [m.as_dict() for m in models],
    }
