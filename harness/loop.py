"""Agent loop: model → parse → tool → observe → repeat."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable
from threading import Event
from typing import Any

from harness.client import ChatClient, ChatResult, ClientError
from harness.config import Config
from harness.parse import (
    ToolCall,
    fill_write_content,
    looks_like_source_dump,
    parse,
    salvage_file_dump,
    suggested_write_path,
)
from harness.permissions import bash_head
from harness.prompts import repair_prompt, system_prompt
from harness.tools import dispatch, openai_tools
from harness.transcript import Transcript

Printer = Callable[[str], None]
LiveFn = Callable[[dict[str, Any]], None]

_TOOL_JSON_FAIL = (
    "parse tool call arguments",
    "Failed to parse tool call",
    "tool call arguments as JSON",
    "json.exception.parse_error",
)


def _native_tools_rejected(exc: Exception) -> bool:
    msg = str(exc)
    if "HTTP 400" in msg:
        return True
    return any(hint in msg for hint in _TOOL_JSON_FAIL)

# Stop on the 3rd consecutive identical key. Two python/test runs are validation, not a loop.
_REPEAT_LIMIT = 2
# Cumulative tool results that tried to leave the workspace.
_ESCAPE_LIMIT = 3
# Consecutive ls/read/grep/bash-cat steps with no write/edit/done.
_INSPECT_LIMIT = 4
_INSPECT_NUDGE_AT = 2
_INSPECT_TOOLS = {"ls", "glob", "grep", "read"}
_INSPECT_BASH = {
    "ls",
    "cat",
    "find",
    "head",
    "tail",
    "pwd",
    "wc",
    "file",
    "stat",
    "tree",
    "echo",
    "printf",
}


@dataclass
class Step:
    n: int
    content: str
    calls: list[ToolCall]
    results: list[tuple[ToolCall, str]]
    repaired: bool = False


@dataclass
class RunResult:
    ok: bool
    summary: str
    steps: list[Step] = field(default_factory=list)
    error: str = ""
    run_id: str = ""
    emit_summary: bool = True


def _compact(messages: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    total = sum(len(str(m.get("content", ""))) for m in messages)
    if total <= limit or len(messages) < 6:
        return messages
    head = messages[:2]
    tail = messages[-4:]
    middle = messages[2:-4]
    blob = []
    for msg in middle:
        role = msg.get("role")
        content = str(msg.get("content") or "")[:200]
        blob.append(f"{role}: {content}")
    summary = {
        "role": "system",
        "content": "Earlier steps (compacted):\n" + "\n".join(blob)[: limit // 4],
    }
    return head + [summary] + tail


def _send_native_tools(cfg: Config) -> bool:
    return cfg.protocol in {"native", "auto"}


def _path_tail(raw: str) -> str:
    p = str(raw).strip().replace("\\", "/").rstrip("/")
    if p.startswith("~/"):
        p = p[2:]
    elif p.startswith("~"):
        p = p[1:].lstrip("/")
    p = p.lower()
    return p.rsplit("/", 1)[-1] if p else ""


def _repeat_key(call: ToolCall) -> str:
    """Inspect wander collapses (ls /a == ls /b). python/node keep the full command."""
    if call.name == "bash":
        cmd = str(call.args.get("command") or "").strip()
        head = bash_head(cmd)
        if head in _INSPECT_BASH:
            return f"bash:{head}"
        return f"bash:{head}:{cmd}"
    if call.name in {"read", "ls"}:
        return f"{call.name}:{_path_tail(str(call.args.get('path') or ''))}"
    if call.name == "glob":
        return f"glob:{_path_tail(str(call.args.get('pattern') or call.args.get('path') or ''))}"
    if call.name == "grep":
        pattern = str(call.args.get("pattern") or "")
        return f"grep:{pattern}:{_path_tail(str(call.args.get('path') or ''))}"
    return call.fingerprint()


def _empty_writes_only(calls: list[ToolCall]) -> bool:
    writes = [c for c in calls if c.name == "write"]
    if not writes:
        return False
    return all(not str(c.args.get("content") or "").strip() for c in writes)


def _inspect_only(calls: list[ToolCall]) -> bool:
    if not calls:
        return False
    for call in calls:
        if call.name in {"write", "edit", "done"}:
            return False
        if call.name in _INSPECT_TOOLS:
            continue
        if call.name == "bash" and bash_head(str(call.args.get("command") or "")) in _INSPECT_BASH:
            continue
        return False
    return True


def _escape_hits(results: list[tuple[ToolCall, str]]) -> int:
    return sum(1 for _call, out in results if "escapes workspace" in out)


_FILE_TASK_RE = re.compile(
    r"\b(make|create|build|write|website|html|nas|apps?|pages?|sites?)\b|web site",
    re.IGNORECASE,
)


def _task_wants_files(task: str) -> bool:
    return bool(_FILE_TASK_RE.search(task or ""))


def _looks_like_deliverable(text: str) -> bool:
    t = (text or "").lower()
    return "<html" in t or "<!doctype" in t or "```" in (text or "")


def _looks_like_reply(text: str, task: str = "") -> bool:
    """Prose that should stand as the answer, not be repaired into a tool call."""
    t = (text or "").strip()
    if _task_wants_files(task):
        return False
    if looks_like_source_dump(t) or "```" in t:
        return True
    return len(t) >= 120


def _progress_nudge(task: str) -> str:
    return (
        "Stop inspecting. You already looked around. The user asked:\n"
        f"{(task or '')[:400]}\n"
        "Create the files now using line protocol (NOT JSON):\n"
        "call: write path=relative/file.html\n"
        "...entire file body...\n"
        "call: done summary=Created the files\n"
        "Do not ls, glob, grep, or read unless a write failed."
    )


def _inspect_summary() -> str:
    return (
        "Stopped: too many look-around steps and no files written. "
        "Ask again and say to write the files without exploring."
    )


def _reply_without_tools(content: str, steps: list[Step]) -> RunResult:
    text = (content or "").strip()
    return RunResult(ok=True, summary=text, steps=steps, emit_summary=True)


def _outside_summary(workspace: Path) -> str:
    return (
        f"Those paths are outside the workspace ({workspace}). "
        "Agent can only read that folder. Turn Agent uplink off for questions, "
        "or restart with --workspace pointing at the project."
    )


def _brief_call(call: ToolCall) -> str:
    """Status line without dumping a whole file into the HUD timeline."""
    if call.name in {"write", "edit"}:
        path = str(call.args.get("path") or "")
        body = str(call.args.get("content") or call.args.get("replace") or "")
        return f"{call.name} {path} ({len(body)} chars)"
    if call.name == "bash":
        cmd = str(call.args.get("command") or "")
        return f"bash {cmd[:160]}"
    path = str(call.args.get("path") or call.args.get("pattern") or "")
    extra = f" {path}" if path else ""
    return f"{call.name}{extra}"


def _live_file_event(call: ToolCall) -> dict[str, Any] | None:
    if call.name == "write":
        return {
            "type": "file",
            "action": "wrote",
            "path": str(call.args.get("path") or ""),
            "content": str(call.args.get("content") or ""),
        }
    if call.name == "edit":
        return {
            "type": "file",
            "action": "edited",
            "path": str(call.args.get("path") or ""),
            "content": str(call.args.get("replace") or ""),
        }
    return None


def _tool_call_payload(call: ToolCall, index: int, native: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    tid = call.call_id
    if not tid and index < len(native):
        tid = str(native[index].get("id") or "")
    if not tid:
        tid = f"call_{index}"
    if index < len(native):
        item = dict(native[index])
        item.setdefault("id", tid)
        item.setdefault("type", "function")
        return tid, item
    return tid, {
        "id": tid,
        "type": "function",
        "function": {
            "name": call.name,
            "arguments": json.dumps(call.args, default=str),
        },
    }


def _observe(
    *,
    cfg: Config,
    result: ChatResult,
    calls: list[ToolCall],
    results: list[tuple[ToolCall, str]],
) -> list[dict[str, Any]]:
    """Append assistant + tool observations in the protocol the model is using."""
    native = result.tool_calls if isinstance(result.tool_calls, list) else []
    use_tool_role = bool(native) or _send_native_tools(cfg)
    if use_tool_role:
        tool_calls = []
        ids: list[str] = []
        for i, call in enumerate(calls):
            tid, payload = _tool_call_payload(call, i, native)
            ids.append(tid)
            tool_calls.append(payload)
        assistant: dict[str, Any] = {
            "role": "assistant",
            "content": result.content or "",
            "tool_calls": tool_calls,
        }
        out: list[dict[str, Any]] = [assistant]
        for (call, output), tid in zip(results, ids):
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": tid,
                    "name": call.name,
                    "content": output,
                }
            )
        return out
    blob = "\n".join(f"{call.name} -> {output}" for call, output in results)
    return [
        {"role": "assistant", "content": result.content or ""},
        {"role": "user", "content": "Tool results:\n" + blob},
    ]


class Agent:
    def __init__(
        self,
        cfg: Config,
        client: ChatClient | None = None,
        printer: Printer | None = None,
        transcript: Transcript | None = None,
        bash_asker: Callable[[str], bool] | None = None,
        cancel: Event | None = None,
        live: LiveFn | None = None,
    ):
        self.cfg = cfg
        self.client = client or ChatClient(cfg.endpoint, cfg.api_key)
        self.printer = printer or (lambda _s: None)
        self.transcript = transcript
        self.bash_asker = bash_asker
        self.cancel = cancel
        self.live = live
        self.workspace = Path(cfg.workspace).expanduser().resolve()
        self._text_tools = False
        self._no_think = False

    def _emit_live(self, event: dict[str, Any]) -> None:
        if self.live is None:
            return
        try:
            self.live(event)
        except Exception:
            return

    def _stopped(self) -> bool:
        return bool(self.cancel is not None and self.cancel.is_set())

    def _log(self, event: str, **fields: Any) -> None:
        if self.transcript is not None:
            self.transcript.write(event, **fields)

    def _extra(self) -> dict[str, Any] | None:
        if not self._no_think:
            return None
        return {"chat_template_kwargs": {"enable_thinking": False}}

    def _chat(self, messages: list[dict[str, Any]]) -> ChatResult:
        use_native = _send_native_tools(self.cfg) and not self._text_tools
        tools = openai_tools(self.cfg.tools) if use_native else None
        extra = self._extra()
        try:
            return self._chat_once(messages, tools, extra)
        except ClientError as exc:
            if extra and "HTTP 400" in str(exc):
                self._no_think = False
                extra = None
                try:
                    return self._chat_once(messages, tools, None)
                except ClientError as inner:
                    exc = inner
            # llama.cpp / Lemonade: no tools field, or a huge write() JSON that
            # does not parse. Switch this run to line protocol and retry.
            if tools and _native_tools_rejected(exc):
                self._text_tools = True
                self.printer("server rejected native tool JSON; falling back to line protocol")
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Native JSON tool calls failed to parse (usually a large write). "
                            "Reply with ONLY line-protocol tool calls, no JSON. For files:\n"
                            "call: write path=relative/file\n"
                            "...entire file body...\n"
                        ),
                    }
                )
                try:
                    return self._chat_once(messages, None, self._extra())
                except ClientError as inner:
                    if self._extra() and "HTTP 400" in str(inner):
                        return self._chat_once(messages, None, None)
                    raise
            raise

    def _chat_once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        extra: dict[str, Any] | None,
    ) -> ChatResult:
        if self.live is not None and hasattr(self.client, "stream"):
            return self._chat_stream(messages, tools, extra)
        return self.client.chat(
            self.cfg.model,
            messages,
            tools=tools or None,
            temperature=self.cfg.temperature,
            max_tokens=self.cfg.max_tokens,
            extra=extra,
        )

    def _chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        extra: dict[str, Any] | None = None,
    ) -> ChatResult:
        from harness.client import ThinkFilter

        content_bits: list[str] = []
        think_bits: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        filt = ThinkFilter()
        usage: dict[str, Any] = {}
        for event in self.client.stream(
            self.cfg.model,
            messages,
            temperature=self.cfg.temperature,
            max_tokens=self.cfg.max_tokens,
            cancel=self.cancel,
            tools=tools or None,
            extra=extra,
        ):
            if event.kind == "stopped":
                raise ClientError("stopped")
            if event.kind == "error":
                raise ClientError(event.text or "stream error")
            if event.kind == "think" and event.text:
                think_bits.append(event.text)
                self._emit_live({"type": "think", "text": event.text})
            elif event.kind == "token" and event.text:
                visible, thought = filt.feed(event.text)
                if thought:
                    think_bits.append(thought)
                    self._emit_live({"type": "think", "text": thought})
                if visible:
                    content_bits.append(visible)
            elif event.kind == "done":
                visible, thought = filt.flush()
                if thought:
                    think_bits.append(thought)
                    self._emit_live({"type": "think", "text": thought})
                if visible:
                    content_bits.append(visible)
                if event.tool_calls:
                    tool_calls = event.tool_calls
                if event.usage:
                    usage = event.usage
        return ChatResult(
            content="".join(content_bits),
            tool_calls=tool_calls,
            thinking="".join(think_bits),
            usage=usage,
        )

    def run(self, task: str, attachments: list[Any] | None = None) -> RunResult:
        self.workspace.mkdir(parents=True, exist_ok=True)
        user_content: Any = task
        if attachments:
            from harness.attach import openai_parts

            parts: list[dict[str, Any]] = [{"type": "text", "text": task}]
            parts.extend(openai_parts(attachments))
            if len(parts) > 1:
                user_content = parts
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt(self.cfg, str(self.workspace))},
            {"role": "user", "content": user_content},
        ]
        steps: list[Step] = []
        last_fp = ""
        repeats = 0
        repairs_used = 0
        escape_hits = 0
        inspect_streak = 0
        nudged = False

        for n in range(1, self.cfg.max_steps + 1):
            if self._stopped():
                return RunResult(ok=False, summary="", steps=steps, error="stopped")
            messages = _compact(messages, self.cfg.compact_after_chars)
            self.printer(f"step {n}/{self.cfg.max_steps}: waiting on {self.cfg.model}…")
            try:
                result = self._chat(messages)
            except ClientError as exc:
                if self._stopped() or str(exc) == "stopped":
                    return RunResult(ok=False, summary="", steps=steps, error="stopped")
                return RunResult(ok=False, summary="", steps=steps, error=str(exc))

            thinking = str(getattr(result, "thinking", "") or "")
            calls = parse(result.content, result.tool_calls)
            if not calls and thinking:
                calls = parse(thinking)
            if calls:
                fill_write_content(calls, result.content, thinking)
                want = suggested_write_path(task)
                if want != "index.html":
                    for call in calls:
                        if call.source in {"html", "fence-src"} and str(call.args.get("path") or "index.html") == "index.html":
                            call.args["path"] = want
            repaired = False
            if not calls:
                blob = (result.content or thinking or "").strip()
                dump = salvage_file_dump(blob, suggested_write_path(task))
                if dump:
                    calls = dump
                    fill_write_content(calls, blob)
            if not calls:
                blob = (result.content or thinking or "").strip()
                if _looks_like_reply(blob, task):
                    self.printer("no tool call; using model text as the reply")
                    return _reply_without_tools(blob, steps)
                repair_limit = 3 if _task_wants_files(task) else 2
                if repairs_used >= repair_limit:
                    if blob and not _task_wants_files(task) and not looks_like_source_dump(blob):
                        self.printer("no tool call; using model text as the reply")
                        return _reply_without_tools(blob, steps)
                    self.printer("(empty model output)")
                    return RunResult(
                        ok=False,
                        summary="",
                        steps=steps,
                        error="model did not produce a tool call",
                    )
                repairs_used += 1
                repaired = True
                self._text_tools = True
                if not blob:
                    self._no_think = True
                hint = repair_prompt()
                if self._no_think:
                    hint = "/no_think\nDo not output <think>. Start with a tool call.\n" + hint
                messages.append({"role": "assistant", "content": result.content or thinking or ""})
                messages.append({"role": "user", "content": hint})
                self._log("repair", step=n, content=result.content)
                why = "empty — disabling thinking" if not blob else "unparseable output"
                self.printer(f"step {n}: repair ({why})")
                continue

            fp = "|".join(_repeat_key(c) for c in calls)
            inspect_repeat = False
            if fp == last_fp:
                repeats += 1
                if repeats >= _REPEAT_LIMIT:
                    if _inspect_only(calls) or _empty_writes_only(calls):
                        # ls/glob/read loops, or write with no body: keep going.
                        inspect_repeat = True
                    else:
                        return RunResult(
                            ok=False,
                            summary=_outside_summary(self.workspace),
                            steps=steps,
                            error="stopped: repeating the same tool call",
                        )
            else:
                repeats = 0
                last_fp = fp

            opts = {
                "allow_net": self.cfg.allow_net,
                "ask_bash": self.cfg.ask_bash,
                "bash_timeout_s": self.cfg.bash_timeout_s,
                "tool_output_chars": self.cfg.tool_output_chars,
                "bash_asker": self.bash_asker,
            }
            results: list[tuple[ToolCall, str]] = []
            done_summary = ""
            for call in calls:
                self.printer(f"step {n}: {_brief_call(call)}")
                output = dispatch(call, self.workspace, opts, self.cfg.tools)
                results.append((call, output))
                self._log("tool", step=n, name=call.name, args=call.args, output=output[:8000])
                if not output.startswith("ERROR:"):
                    file_ev = _live_file_event(call)
                    if file_ev:
                        self._emit_live(file_ev)
                if call.name == "done" and not output.startswith("ERROR:"):
                    done_summary = output

            step = Step(n=n, content=result.content, calls=calls, results=results, repaired=repaired)
            steps.append(step)

            messages.extend(_observe(cfg=self.cfg, result=result, calls=calls, results=results))

            hollow = [
                call
                for call, out in results
                if call.name == "write" and str(out).startswith("ERROR: write needs")
            ]
            if hollow:
                path = str(hollow[0].args.get("path") or "index.html")
                self._text_tools = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"write {path} was empty (0 chars). Send the FULL file with line protocol, no JSON:\n"
                            f"call: write path={path}\n"
                            "<!DOCTYPE html>\n...entire page...\n"
                        ),
                    }
                )
                self.printer(f"step {n}: write {path} was empty — asking for the file body")

            if done_summary:
                self._log("done", summary=done_summary)
                return RunResult(ok=True, summary=done_summary, steps=steps)

            if (
                calls
                and all(c.source in {"html", "fence-src"} for c in calls)
                and results
                and all(not str(out).startswith("ERROR:") for _c, out in results)
            ):
                names = [str(c.args.get("path") or "") for c in calls if c.args.get("path")]
                summary = "Wrote " + ", ".join(names) if names else "Wrote files"
                self._log("done", summary=summary)
                return RunResult(ok=True, summary=summary, steps=steps)

            n_esc = _escape_hits(results)
            if n_esc:
                escape_hits += n_esc
                if escape_hits >= _ESCAPE_LIMIT:
                    summary = _outside_summary(self.workspace)
                    self._log("done", summary=summary)
                    return RunResult(
                        ok=False,
                        summary=summary,
                        steps=steps,
                        error="stopped: path outside workspace",
                    )

            inspect_streak = inspect_streak + 1 if _inspect_only(calls) else 0
            nudge_at = 1 if _task_wants_files(task) else _INSPECT_NUDGE_AT
            if (
                not nudged
                and _inspect_only(calls)
                and (inspect_repeat or inspect_streak >= nudge_at)
            ):
                nudged = True
                self._text_tools = True
                messages.append({"role": "user", "content": _progress_nudge(task)})
                self.printer("nudge: write the files (tools still allowed)")
            if inspect_streak >= _INSPECT_LIMIT:
                summary = _inspect_summary()
                self._log("done", summary=summary)
                return RunResult(
                    ok=False,
                    summary=summary,
                    steps=steps,
                    error="stopped: still inspecting, no progress",
                )

        return RunResult(
            ok=False,
            summary="",
            steps=steps,
            error=f"hit max_steps={self.cfg.max_steps}",
        )
