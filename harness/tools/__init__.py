"""Tool implementations + OpenAI function schemas."""

from __future__ import annotations

import glob as globmod
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from harness.parse import ToolCall
from harness.permissions import (
    PermissionError_,
    check_bash,
    confirm_bash,
    env_for_bash,
    resolve_in_workspace,
)

Handler = Callable[[ToolCall, Path, dict[str, Any]], str]


def openai_tools(names: list[str]) -> list[dict[str, Any]]:
    return [SCHEMA[n] for n in names if n in SCHEMA]


SCHEMA: dict[str, dict[str, Any]] = {
    "read": {
        "type": "function",
        "function": {
            "name": "read",
            "description": "Read a text file under the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    "write": {
        "type": "function",
        "function": {
            "name": "write",
            "description": "Create or overwrite a text file under the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    "edit": {
        "type": "function",
        "function": {
            "name": "edit",
            "description": "Replace an exact substring in a file. find must match once.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "find": {"type": "string"},
                    "replace": {"type": "string"},
                },
                "required": ["path", "find", "replace"],
            },
        },
    },
    "bash": {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Run a shell command in the workspace directory.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    "glob": {
        "type": "function",
        "function": {
            "name": "glob",
            "description": "List files matching a glob pattern under the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"pattern": {"type": "string"}},
                "required": ["pattern"],
            },
        },
    },
    "grep": {
        "type": "function",
        "function": {
            "name": "grep",
            "description": "Search file contents with a regex. Optional path glob.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                },
                "required": ["pattern"],
            },
        },
    },
    "ls": {
        "type": "function",
        "function": {
            "name": "ls",
            "description": "List a directory under the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
            },
        },
    },
    "done": {
        "type": "function",
        "function": {
            "name": "done",
            "description": "Finish the task and report a short summary.",
            "parameters": {
                "type": "object",
                "properties": {"summary": {"type": "string"}},
                "required": ["summary"],
            },
        },
    },
}


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... truncated ({len(text)} chars)"


def tool_read(call: ToolCall, workspace: Path, opts: dict[str, Any]) -> str:
    path = resolve_in_workspace(workspace, str(call.args.get("path", "")))
    if not path.is_file():
        return f"ERROR: not a file: {path}"
    data = path.read_text(encoding="utf-8", errors="replace")
    return _truncate(data, int(opts.get("tool_output_chars", 8000)))


def tool_write(call: ToolCall, workspace: Path, opts: dict[str, Any]) -> str:
    args = dict(call.args)
    if args.get("content") is None and args.get("_raw"):
        from harness.parse import salvage_tool_args

        recovered = salvage_tool_args(str(args["_raw"]))
        if recovered.get("path") and not args.get("path"):
            args["path"] = recovered["path"]
        if recovered.get("content") is not None:
            args["content"] = recovered["content"]
        if recovered.get("_truncated"):
            args["_truncated"] = True
    path_raw = str(args.get("path") or "")
    if not path_raw.strip():
        return "ERROR: write needs path"
    content = args.get("content")
    if content is None or not str(content).strip():
        return (
            "ERROR: write needs the file body, not an empty file. "
            "Reply with line protocol:\n"
            "call: write path=FILE\n"
            "...full contents..."
        )
    path = resolve_in_workspace(workspace, path_raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(content), encoding="utf-8")
    note = ""
    if args.get("_truncated"):
        note = " (truncated JSON — file is incomplete; append the rest with edit)"
    return f"wrote {path} ({len(str(content))} chars){note}"


def tool_edit(call: ToolCall, workspace: Path, opts: dict[str, Any]) -> str:
    path = resolve_in_workspace(workspace, str(call.args.get("path", "")))
    find = str(call.args.get("find") or "")
    repl = str(call.args.get("replace") or "")
    if not find:
        return "ERROR: edit needs find"
    if not path.is_file():
        return f"ERROR: not a file: {path}"
    text = path.read_text(encoding="utf-8", errors="replace")
    count = text.count(find)
    if count == 0:
        return "ERROR: find string not found"
    if count > 1:
        return f"ERROR: find string matched {count} times; make it unique"
    path.write_text(text.replace(find, repl, 1), encoding="utf-8")
    return f"edited {path}"


def tool_bash(call: ToolCall, workspace: Path, opts: dict[str, Any]) -> str:
    command = str(call.args.get("command") or call.args.get("content") or "").strip()
    try:
        check_bash(command, allow_net=bool(opts.get("allow_net")), workspace=workspace)
    except PermissionError_ as exc:
        return f"ERROR: {exc}"
    if not confirm_bash(command, bool(opts.get("ask_bash")), opts.get("bash_asker")):
        return "ERROR: bash declined"
    timeout = int(opts.get("bash_timeout_s", 30))
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env_for_bash(workspace),
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: timed out after {timeout}s"
    out = (proc.stdout or "") + (proc.stderr or "")
    return _truncate(
        f"exit {proc.returncode}\n{out}".rstrip(),
        int(opts.get("tool_output_chars", 8000)),
    )


def tool_glob(call: ToolCall, workspace: Path, opts: dict[str, Any]) -> str:
    pattern = str(call.args.get("pattern") or call.args.get("path") or "")
    if not pattern:
        return "ERROR: glob needs pattern"
    matches = sorted(globmod.glob(pattern, root_dir=str(workspace), recursive=True))
    if not matches:
        return "(no matches)"
    return _truncate("\n".join(matches[:200]), int(opts.get("tool_output_chars", 8000)))


def tool_grep(call: ToolCall, workspace: Path, opts: dict[str, Any]) -> str:
    pattern = str(call.args.get("pattern") or "")
    rel = str(call.args.get("path") or ".")
    if not pattern:
        return "ERROR: grep needs pattern"
    try:
        rx = re.compile(pattern)
    except re.error as exc:
        return f"ERROR: bad regex: {exc}"
    root = resolve_in_workspace(workspace, rel)
    hits: list[str] = []
    files: list[Path]
    if root.is_file():
        files = [root]
    else:
        files = [p for p in root.rglob("*") if p.is_file()][:400]
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                rel_path = path.relative_to(workspace)
                hits.append(f"{rel_path}:{i}:{line}")
                if len(hits) >= 80:
                    return _truncate("\n".join(hits), int(opts.get("tool_output_chars", 8000)))
    return "\n".join(hits) if hits else "(no matches)"


def tool_ls(call: ToolCall, workspace: Path, opts: dict[str, Any]) -> str:
    rel = str(call.args.get("path") or ".")
    path = resolve_in_workspace(workspace, rel)
    if not path.is_dir():
        return f"ERROR: not a directory: {path}"
    names = sorted(os.listdir(path))
    return "\n".join(names) if names else "(empty)"


def tool_done(call: ToolCall, workspace: Path, opts: dict[str, Any]) -> str:
    return str(call.args.get("summary") or call.args.get("content") or "done")


HANDLERS: dict[str, Handler] = {
    "read": tool_read,
    "write": tool_write,
    "edit": tool_edit,
    "bash": tool_bash,
    "glob": tool_glob,
    "grep": tool_grep,
    "ls": tool_ls,
    "done": tool_done,
}


def dispatch(call: ToolCall, workspace: Path, opts: dict[str, Any], allowed: list[str]) -> str:
    name = call.name
    # Common aliases local models invent.
    aliases = {
        "read_file": "read",
        "write_file": "write",
        "edit_file": "edit",
        "shell": "bash",
        "run": "bash",
        "list": "ls",
        "finish": "done",
        "complete": "done",
    }
    name = aliases.get(name, name)
    call.name = name
    if name not in allowed:
        return f"ERROR: tool {name!r} is not enabled on this profile. Use one of: {', '.join(allowed)}"
    handler = HANDLERS.get(name)
    if handler is None:
        return f"ERROR: unknown tool {name!r}"
    try:
        return handler(call, workspace, opts)
    except PermissionError_ as exc:
        return f"ERROR: {exc}"
    except OSError as exc:
        return f"ERROR: {exc}"
