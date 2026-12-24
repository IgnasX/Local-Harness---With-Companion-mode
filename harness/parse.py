"""Parse tool calls from native OpenAI payloads *or* messy local-model text.

Order: native tool_calls → line protocol → XML → fenced blocks → salvage.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    source: str = "unknown"
    call_id: str = ""

    def fingerprint(self) -> str:
        return f"{self.name}:{json.dumps(self.args, sort_keys=True, default=str)}"


_CALL_RE = re.compile(r"^call:\s*(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<rest>.*)$")
_KEY_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")
_XML_TOOL_RE = re.compile(
    r"<tool\s+name=['\"](?P<name>[^'\"]+)['\"]\s*>(?P<body>.*?)</tool>",
    re.DOTALL | re.IGNORECASE,
)
_XML_ARG_RE = re.compile(
    r"<(?P<k>[A-Za-z_][A-Za-z0-9_]*)>(?P<v>.*?)</(?P=k)>",
    re.DOTALL,
)
_FN_CALL_RE = re.compile(
    r"<function\s*=\s*(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*>(?P<body>.*?)(?:</function>|$)",
    re.DOTALL | re.IGNORECASE,
)
_FN_PARAM_RE = re.compile(
    r"<parameter\s*=\s*(?P<k>[A-Za-z_][A-Za-z0-9_]*)\s*>(?P<v>.*?)</parameter>",
    re.DOTALL | re.IGNORECASE,
)
_TOOL_CALL_OPEN = re.compile(r"<\|?tool_call\|?>", re.IGNORECASE)
_PARAM_OPEN_RE = re.compile(
    r"<parameter\s*=\s*([A-Za-z_][A-Za-z0-9_]*)\s*>",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(
    r"```(?P<name>read|write|edit|bash|glob|grep|ls|done)\s*\n(?P<body>.*?)```",
    re.DOTALL | re.IGNORECASE,
)


_JSON_ESC = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
}


def _json_unescape_prefix(raw: str) -> str:
    """Decode a JSON string body that may have been cut off mid-escape."""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\":
            if i + 1 >= n:
                break
            nxt = raw[i + 1]
            if nxt == "u" and i + 5 < n:
                hexpart = raw[i + 2 : i + 6]
                try:
                    out.append(chr(int(hexpart, 16)))
                    i += 6
                    continue
                except ValueError:
                    out.append(nxt)
                    i += 2
                    continue
            out.append(_JSON_ESC.get(nxt, nxt))
            i += 2
            continue
        if ch == '"':
            break
        out.append(ch)
        i += 1
    return "".join(out)


def salvage_tool_args(raw: str) -> dict[str, Any]:
    """Parse tool arguments, including truncated JSON from a short max_tokens cap."""
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
        return {"value": parsed}
    except json.JSONDecodeError:
        pass
    args: dict[str, Any] = {}
    path_m = re.search(r'"path"\s*:\s*"((?:\\.|[^"\\])*)"', text)
    if path_m:
        try:
            args["path"] = json.loads('"' + path_m.group(1) + '"')
        except json.JSONDecodeError:
            args["path"] = path_m.group(1)
    for key in ("content", "summary", "command", "find", "replace", "pattern"):
        marker = re.search(rf'"{key}"\s*:\s*"', text)
        if not marker:
            continue
        args[key] = _json_unescape_prefix(text[marker.end() :])
        if key in {"content", "find", "replace"}:
            args["_truncated"] = True
    if not args:
        args["_raw"] = text
    return args


def from_native(tool_calls: list[dict[str, Any]]) -> list[ToolCall]:
    out: list[ToolCall] = []
    for item in tool_calls:
        fn = item.get("function") or {}
        name = str(fn.get("name") or item.get("name") or "").strip()
        if not name:
            continue
        raw_args = fn.get("arguments", item.get("arguments", {}))
        args: dict[str, Any]
        if isinstance(raw_args, dict):
            args = raw_args
        else:
            args = salvage_tool_args(str(raw_args or ""))
        call_id = str(item.get("id") or "")
        out.append(ToolCall(name=name, args=args, source="native", call_id=call_id))
    return out


def _unquote(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        return val[1:-1]
    return val


def _parse_kv(rest: str) -> dict[str, str]:
    keys = list(_KEY_RE.finditer(rest))
    args: dict[str, str] = {}
    for i, match in enumerate(keys):
        start = match.end()
        end = keys[i + 1].start() if i + 1 < len(keys) else len(rest)
        args[match.group(1)] = _unquote(rest[start:end])
    return args


def from_line_protocol(text: str) -> list[ToolCall]:
    lines = text.replace("\r\n", "\n").split("\n")
    calls: list[ToolCall] = []
    i = 0
    while i < len(lines):
        match = _CALL_RE.match(lines[i].strip())
        if not match:
            i += 1
            continue
        name = match.group("name")
        rest = match.group("rest").strip()
        args = _parse_kv(rest)
        body_lines: list[str] = []
        i += 1
        while i < len(lines) and not _CALL_RE.match(lines[i].strip()):
            body_lines.append(lines[i])
            i += 1
        body = "\n".join(body_lines).strip("\n")
        if body:
            if name in {"write", "edit"}:
                args["content"] = body
                if name == "edit":
                    _split_edit(args, body)
            elif name == "bash" and "command" not in args:
                args["command"] = body.strip()
            elif name == "done" and "summary" not in args:
                args["summary"] = body.strip()
            elif name in {"read", "glob", "grep", "ls"} and "path" not in args and "pattern" not in args:
                args["path" if name != "grep" and name != "glob" else "pattern"] = body.strip()
            elif "content" not in args:
                args["content"] = body
        if name == "bash" and "command" not in args and rest and "=" not in rest:
            args["command"] = rest
        if name == "done" and "summary" not in args and rest and "=" not in rest:
            args["summary"] = rest
        if name == "read" and "path" not in args and rest and "=" not in rest:
            args["path"] = rest
        calls.append(ToolCall(name=name, args=args, source="line"))
    return calls


def _split_edit(args: dict[str, Any], body: str) -> None:
    find_m = re.search(r"(?im)^find:\s*\n?(.*?)(?=^replace:|\Z)", body, re.DOTALL)
    repl_m = re.search(r"(?im)^replace:\s*\n?(.*)\Z", body, re.DOTALL)
    if find_m:
        args["find"] = find_m.group(1).strip("\n")
    if repl_m:
        args["replace"] = repl_m.group(1).strip("\n")
    args.pop("content", None)


def _parse_fn_params(body: str) -> dict[str, str]:
    args: dict[str, str] = {}
    end = 0
    for match in _FN_PARAM_RE.finditer(body or ""):
        args[match.group("k")] = match.group("v").strip("\n")
        end = match.end()
    trail = _PARAM_OPEN_RE.search(body[end:] if body else "")
    if trail:
        args[trail.group(1)] = (body[end:][trail.end() :]).strip("\n")
    return args


def from_xml(text: str) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for match in _XML_TOOL_RE.finditer(text or ""):
        args = {m.group("k"): m.group("v").strip() for m in _XML_ARG_RE.finditer(match.group("body"))}
        calls.append(ToolCall(name=match.group("name"), args=args, source="xml"))
    for match in _FN_CALL_RE.finditer(text or ""):
        args = _parse_fn_params(match.group("body"))
        calls.append(ToolCall(name=match.group("name"), args=args, source="xml"))
    return calls


def _json_object(text: str) -> dict[str, Any] | None:
    s = (text or "").strip()
    brace = s.find("{")
    if brace < 0:
        return None
    s = s[brace:]
    try:
        parsed = json.loads(s)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    name_m = re.search(r'"name"\s*:\s*"([^"]+)"', s)
    if not name_m:
        return None
    arguments: dict[str, Any] = {}
    args_m = re.search(r'"(?:arguments|parameters)"\s*:\s*', s)
    if args_m:
        arguments = salvage_tool_args(s[args_m.end() :].strip())
    return {"name": name_m.group(1), "arguments": arguments}


def from_tool_call_tags(text: str) -> list[ToolCall]:
    """Qwen / Nemotron <tool_call>{...}</tool_call>, including truncated JSON."""
    calls: list[ToolCall] = []
    raw = text or ""
    idx = 0
    while True:
        match = _TOOL_CALL_OPEN.search(raw, idx)
        if not match:
            break
        body_start = match.end()
        close = re.search(r"</tool_call>", raw[body_start:], re.IGNORECASE)
        body = raw[body_start : body_start + close.start()] if close else raw[body_start:]
        idx = body_start + (close.end() if close else len(raw))
        payload = _json_object(body)
        if payload:
            name = str(payload.get("name") or payload.get("tool") or "").strip()
            arguments = payload.get("arguments") or payload.get("parameters") or {}
            if isinstance(arguments, str):
                arguments = salvage_tool_args(arguments)
            if not isinstance(arguments, dict):
                arguments = {}
            if name:
                calls.append(ToolCall(name=name, args=arguments, source="tool_call"))
            continue
        nested = from_xml(body)
        calls.extend(nested)
    return calls


def from_html_dump(text: str, path: str = "index.html") -> list[ToolCall]:
    raw = text or ""
    lower = raw.lower()
    start = lower.find("<!doctype")
    if start < 0:
        start = lower.find("<html")
    if start < 0:
        return []
    html = raw[start:].strip()
    if html.startswith("```"):
        html = html.split("\n", 1)[-1]
    if html.endswith("```"):
        html = html[: html.rfind("```")].rstrip()
    if len(html) < 40:
        return []
    return [ToolCall(name="write", args={"path": path, "content": html}, source="html")]


_SRC_FENCE_RE = re.compile(
    r"```(?P<lang>html|htm|css|js|javascript|json|py|python|txt|md)?[^\n]*\n(?P<body>.*?)```",
    re.DOTALL | re.IGNORECASE,
)
_LANG_FILE = {
    "html": "index.html",
    "htm": "index.html",
    "css": "styles.css",
    "js": "app.js",
    "javascript": "app.js",
    "json": "data.json",
    "py": "main.py",
    "python": "main.py",
    "md": "README.md",
    "txt": "notes.txt",
}


def from_fenced_source(text: str, default_path: str = "index.html") -> list[ToolCall]:
    calls: list[ToolCall] = []
    for match in _SRC_FENCE_RE.finditer(text or ""):
        lang = (match.group("lang") or "html").lower()
        body = match.group("body").strip("\n")
        if len(body.strip()) < 20:
            continue
        path = _LANG_FILE.get(lang, default_path)
        if lang in {"html", "htm"}:
            path = default_path
        calls.append(ToolCall(name="write", args={"path": path, "content": body}, source="fence-src"))
    return calls


def suggested_write_path(task: str) -> str:
    t = (task or "").lower()
    if re.search(r"\bnas\b", t):
        return "nas-dashboard.html"
    return "index.html"


def salvage_file_dump(text: str, path: str = "index.html") -> list[ToolCall]:
    found = from_html_dump(text, path)
    if found:
        return found
    return from_fenced_source(text, path)


def looks_like_source_dump(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    low = t.lower()
    if low.startswith("<!doctype") or low.startswith("<html") or "<html" in low[:800]:
        return True
    if low.startswith("```") or "<tool_call>" in low or low.startswith("call:"):
        return True
    return False


def from_fences(text: str) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for match in _FENCE_RE.finditer(text):
        name = match.group("name").lower()
        body = match.group("body").rstrip("\n")
        args: dict[str, Any] = {}
        if name == "bash":
            args["command"] = body.strip()
        elif name == "done":
            args["summary"] = body.strip()
        elif name == "read" or name == "ls":
            args["path"] = body.strip()
        elif name in {"glob", "grep"}:
            first, _, rest = body.partition("\n")
            if name == "glob":
                args["pattern"] = first.strip()
            else:
                args["pattern"] = first.strip()
                if rest.strip():
                    args["path"] = rest.strip()
        elif name == "write":
            first, _, rest = body.partition("\n")
            args["path"] = first.strip()
            args["content"] = rest
        elif name == "edit":
            first, _, rest = body.partition("\n")
            args["path"] = first.strip()
            _split_edit(args, rest)
        calls.append(ToolCall(name=name, args=args, source="fence"))
    return calls


_SALVAGE_BASH = re.compile(r"(?im)^(?:run|execute|command):\s*(.+)$")
_SALVAGE_PATH = re.compile(r"(?im)^(?:read|open|file):\s*(\S+)$")


def salvage(text: str) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for match in _SALVAGE_BASH.finditer(text):
        calls.append(ToolCall(name="bash", args={"command": match.group(1).strip()}, source="salvage"))
    for match in _SALVAGE_PATH.finditer(text):
        calls.append(ToolCall(name="read", args={"path": match.group(1).strip()}, source="salvage"))
    lower = text.lower()
    if not calls and "done" in lower and len(text) < 400:
        calls.append(ToolCall(name="done", args={"summary": text.strip()}, source="salvage"))
    return calls


def fill_write_content(calls: list[ToolCall], *blobs: str) -> list[ToolCall]:
    """If write() came with a path and no body, steal HTML/text from the rest of the reply."""
    text = "\n".join(str(b) for b in blobs if b)
    if not calls or not text.strip():
        return calls
    extras = parse(text)
    by_path: dict[str, str] = {}
    generic = ""
    for extra in extras:
        if extra.name != "write":
            continue
        body = str(extra.args.get("content") or "")
        if not body.strip():
            continue
        path = str(extra.args.get("path") or "")
        if path:
            by_path[path] = body
        if len(body) > len(generic):
            generic = body
    html = from_html_dump(text)
    if html:
        body = str(html[0].args.get("content") or "")
        if len(body) > len(generic):
            generic = body
    for call in calls:
        if call.name != "write":
            continue
        if str(call.args.get("content") or "").strip():
            continue
        path = str(call.args.get("path") or "")
        stolen = by_path.get(path) or generic
        if stolen:
            call.args["content"] = stolen
    return calls


def parse(content: str, native_tool_calls: list[dict[str, Any]] | None = None) -> list[ToolCall]:
    native = from_native(native_tool_calls or [])
    if native:
        return native
    text = content or ""
    for extractor in (from_line_protocol, from_tool_call_tags, from_xml):
        found = extractor(text)
        if found:
            return found
    fenced = from_fences(text)
    if fenced and _fences_are_primary(text):
        return fenced
    found = salvage(text)
    if found:
        return found
    found = from_html_dump(text)
    if found:
        return found
    return from_fenced_source(text)


def _fences_are_primary(text: str) -> bool:
    """Ignore ```bash``` (etc.) that appear inside a prose explanation."""
    leftover = _FENCE_RE.sub("", text or "").strip()
    return len(leftover) <= 80
