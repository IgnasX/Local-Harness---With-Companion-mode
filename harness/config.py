"""Portable config: repo file, XDG, then env.

The same checkout should work on a 8 GB laptop and a 32 GB VRAM box.
`harness init` rewrites detected endpoint/model/profile per machine;
paths inside the repo stay relative.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from harness import yaml
from harness.hardware import ProfileName

APP_NAME = "local-harness"

DEFAULT_ENDPOINTS = [
    ("lmstudio", "http://127.0.0.1:1234/v1"),
    ("bionic", "http://127.0.0.1:1235/v1"),
    ("lemonade", "http://127.0.0.1:13305/api/v1"),
    ("ollama", "http://127.0.0.1:11434/v1"),
    ("llamacpp", "http://127.0.0.1:8080/v1"),
    ("vllm", "http://127.0.0.1:8000/v1"),
]

PROVIDERS = tuple(name for name, _url in DEFAULT_ENDPOINTS)

# Quiet high port: not Gradio 7860, LM Studio 1234, Lemonade 13305, Ollama 11434.
DEFAULT_WEB_PORT = 17411

CONTEXT_TOKENS: dict[ProfileName, int] = {
    "tiny": 4096,
    "medium": 8192,
    "large": 131072,
}

PROFILE_DEFAULTS: dict[ProfileName, dict[str, Any]] = {
    "tiny": {
        "max_steps": 8,
        "max_tokens": 1024,
        "temperature": 0.2,
        "tools": ["read", "write", "bash", "done"],
        "protocol": "line",
        "compact_after_chars": 8000,
    },
    "medium": {
        "max_steps": 16,
        "max_tokens": 8192,
        "temperature": 0.2,
        "tools": ["read", "write", "edit", "bash", "glob", "grep", "ls", "done"],
        "protocol": "auto",
        "compact_after_chars": 48000,
    },
    "large": {
        "max_steps": 32,
        "max_tokens": 65536,
        "temperature": 0.2,
        "tools": ["read", "write", "edit", "bash", "glob", "grep", "ls", "done"],
        "protocol": "native",
        "compact_after_chars": 120000,
    },
}


@dataclass
class Config:
    endpoint: str = "http://127.0.0.1:1234/v1"
    api_key: str = "local"
    model: str = ""
    provider: str = "lmstudio"
    profile: ProfileName = "tiny"
    workspace: str = "."
    max_steps: int = 8
    max_tokens: int = 1024
    temperature: float = 0.2
    tools: list[str] = field(default_factory=lambda: list(PROFILE_DEFAULTS["tiny"]["tools"]))
    protocol: str = "auto"
    compact_after_chars: int = 8000
    allow_net: bool = False
    ask_bash: bool = False
    bash_timeout_s: int = 30
    tool_output_chars: int = 48000
    web_port: int = DEFAULT_WEB_PORT

    def apply_profile(self, profile: ProfileName) -> Config:
        defaults = dict(PROFILE_DEFAULTS[profile])
        defaults["tools"] = list(defaults["tools"])
        return replace(self, profile=profile, **defaults)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["workspace"] = self.workspace
        return data


def xdg_config_path() -> Path:
    root = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    return Path(root) / APP_NAME / "config.yaml"


def xdg_data_dir() -> Path:
    root = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))
    path = Path(root) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def repo_config_path(start: Path | None = None) -> Path | None:
    cur = (start or Path.cwd()).resolve()
    for parent in [cur, *cur.parents]:
        candidate = parent / "harness.yaml"
        if candidate.is_file():
            return candidate
    return None


def _load_yaml(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a mapping")
    return data


def _merge(base: Config, raw: dict[str, Any]) -> Config:
    fields = {f.name for f in Config.__dataclass_fields__.values()}
    kwargs = {k: v for k, v in raw.items() if k in fields}
    return replace(base, **kwargs)


def load(config_path: Path | None = None) -> Config:
    cfg = Config()
    repo: Path | None = None
    if config_path is not None:
        cfg = _merge(cfg, _load_yaml(config_path))
        repo = config_path
    else:
        # XDG (per machine) then repo-local (travels with a project).
        xdg = xdg_config_path()
        if xdg.is_file():
            cfg = _merge(cfg, _load_yaml(xdg))
        repo = repo_config_path()
        if repo is not None:
            cfg = _merge(cfg, _load_yaml(repo))

    env_map = {
        "HARNESS_ENDPOINT": "endpoint",
        "HARNESS_MODEL": "model",
        "HARNESS_API_KEY": "api_key",
        "HARNESS_WORKSPACE": "workspace",
        "HARNESS_PROFILE": "profile",
        "HARNESS_WEB_PORT": "web_port",
    }
    updates: dict[str, Any] = {}
    for env, field_name in env_map.items():
        val = os.environ.get(env)
        if val:
            updates[field_name] = int(val) if field_name == "web_port" else val
    if updates:
        cfg = replace(cfg, **updates)

    # Fill tool/step defaults if the user only set profile.
    defaults = PROFILE_DEFAULTS.get(cfg.profile, PROFILE_DEFAULTS["tiny"])
    if not cfg.tools:
        cfg = replace(cfg, tools=list(defaults["tools"]))
    ws = Path(cfg.workspace).expanduser()
    if not ws.is_absolute():
        base = repo.parent if repo is not None else Path.cwd()
        cfg = replace(cfg, workspace=str((base / ws).resolve()))
    else:
        cfg = replace(cfg, workspace=str(ws.resolve()))
    return cfg


def save(cfg: Config, path: Path | None = None) -> Path:
    path = path or xdg_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_dump_yaml(cfg.to_dict()), encoding="utf-8")
    return path


def _dump_yaml(data: dict[str, Any]) -> str:
    # Keep a readable, stable order without requiring PyYAML representers.
    try:
        return yaml.safe_dump(data, sort_keys=False, default_flow_style=False)
    except Exception:
        # Fallback if PyYAML is missing — see yaml.py shim.
        raise
