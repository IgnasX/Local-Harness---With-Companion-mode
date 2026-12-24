"""Tiny YAML subset so the harness has zero required deps.

Supports the mappings we actually write: scalars, lists of strings, nested
dicts one level deep. If PyYAML is installed, config.py will use it via this
module's aliases.
"""

from __future__ import annotations

from typing import Any


def _try_pyyaml():
    try:
        import yaml as _yaml  # type: ignore

        return _yaml
    except ImportError:
        return None


_pyyaml = _try_pyyaml()


def safe_load(text: str) -> Any:
    if _pyyaml is not None:
        return _pyyaml.safe_load(text)
    return _simple_load(text)


def safe_dump(data: Any, sort_keys: bool = False, default_flow_style: bool = False) -> str:
    if _pyyaml is not None:
        return _pyyaml.safe_dump(
            data, sort_keys=sort_keys, default_flow_style=default_flow_style
        )
    return _simple_dump(data)


def _simple_load(text: str) -> Any:
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return {}
    return _parse_map(lines, 0)[0]


def _parse_map(lines: list[str], start: int, indent: int = 0) -> tuple[dict[str, Any], int]:
    result: dict[str, Any] = {}
    i = start
    while i < len(lines):
        line = lines[i]
        cur = len(line) - len(line.lstrip(" "))
        if cur < indent:
            break
        if cur > indent:
            raise ValueError(f"bad indent: {line!r}")
        stripped = line.strip()
        if stripped.startswith("- "):
            break
        if ":" not in stripped:
            raise ValueError(f"expected key: {line!r}")
        key, rest = stripped.split(":", 1)
        key = key.strip()
        rest = rest.strip()
        if rest:
            result[key] = _parse_scalar(rest)
            i += 1
            continue
        # Nested map or list
        if i + 1 < len(lines):
            nxt = lines[i + 1]
            nxt_indent = len(nxt) - len(nxt.lstrip(" "))
            if nxt.strip().startswith("- ") and nxt_indent > cur:
                values, i = _parse_list(lines, i + 1, nxt_indent)
                result[key] = values
                continue
            if nxt_indent > cur:
                nested, i = _parse_map(lines, i + 1, nxt_indent)
                result[key] = nested
                continue
        result[key] = {}
        i += 1
    return result, i


def _parse_list(lines: list[str], start: int, indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    i = start
    while i < len(lines):
        line = lines[i]
        cur = len(line) - len(line.lstrip(" "))
        if cur < indent:
            break
        stripped = line.strip()
        if not stripped.startswith("- "):
            break
        items.append(_parse_scalar(stripped[2:].strip()))
        i += 1
    return items, i


def _parse_scalar(raw: str) -> Any:
    if raw in {"true", "True", "yes"}:
        return True
    if raw in {"false", "False", "no"}:
        return False
    if raw in {"null", "None", "~"}:
        return None
    if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
        return raw[1:-1]
    try:
        if "." in raw:
            return float(raw)
        return int(raw)
    except ValueError:
        return raw


def _simple_dump(data: Any, indent: int = 0) -> str:
    if not isinstance(data, dict):
        raise TypeError("root must be a dict")
    parts: list[str] = []
    pad = "  " * indent
    for key, value in data.items():
        if isinstance(value, dict):
            parts.append(f"{pad}{key}:")
            nested = _simple_dump(value, indent + 1)
            if nested:
                parts.append(nested.rstrip("\n"))
        elif isinstance(value, list):
            parts.append(f"{pad}{key}:")
            for item in value:
                parts.append(f"{pad}  - {_fmt(item)}")
        else:
            parts.append(f"{pad}{key}: {_fmt(value)}")
    return "\n".join(parts) + "\n"


def _fmt(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, str):
        if value == "" or any(c in value for c in ":#\n") or value.strip() != value:
            return '"' + value.replace('"', '\\"') + '"'
        return value
    return str(value)
