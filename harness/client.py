"""OpenAI-compatible chat/completions client (stdlib only)."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterator


class ClientError(RuntimeError):
    pass


def _close_resp(resp: Any) -> None:
    fp = getattr(resp, "fp", None)
    raw = getattr(fp, "raw", None) if fp is not None else None
    sock = getattr(raw, "_sock", None) if raw is not None else None
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    try:
        resp.close()
    except OSError:
        pass


@dataclass
class ChatResult:
    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    finish_reason: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    thinking: str = ""


@dataclass
class StreamEvent:
    kind: str  # token | think | done | error
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    timings: dict[str, Any] = field(default_factory=dict)


_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"
_PARTIAL_OPEN = tuple(_THINK_OPEN[:i] for i in range(1, len(_THINK_OPEN)))
_PARTIAL_CLOSE = tuple(_THINK_CLOSE[:i] for i in range(1, len(_THINK_CLOSE)))


class ThinkFilter:
    """Split streamed text into visible tokens and <think>…</think> asides."""

    def __init__(self) -> None:
        self.in_think = False
        self.hold = ""

    def feed(self, chunk: str) -> tuple[str, str]:
        buf = self.hold + (chunk or "")
        self.hold = ""
        visible: list[str] = []
        thought: list[str] = []
        i = 0
        while i < len(buf):
            needle = _THINK_CLOSE if self.in_think else _THINK_OPEN
            hit = buf.find(needle, i)
            if hit == -1:
                rest = buf[i:]
                partials = _PARTIAL_CLOSE if self.in_think else _PARTIAL_OPEN
                hold_from = None
                for n in range(len(rest), 0, -1):
                    if rest[-n:] in partials:
                        hold_from = len(rest) - n
                        break
                body = rest if hold_from is None else rest[:hold_from]
                self.hold = "" if hold_from is None else rest[hold_from:]
                if body:
                    (thought if self.in_think else visible).append(body)
                break
            piece = buf[i:hit]
            if piece:
                (thought if self.in_think else visible).append(piece)
            i = hit + len(needle)
            self.in_think = not self.in_think
        return "".join(visible), "".join(thought)

    def flush(self) -> tuple[str, str]:
        leftover = self.hold
        self.hold = ""
        if not leftover:
            return "", ""
        if self.in_think:
            return "", leftover
        return leftover, ""


def parse_sse_data(line: str) -> dict[str, Any] | None:
    raw = line.strip()
    if not raw or raw.startswith(":") or not raw.startswith("data:"):
        return None
    data = raw[5:].strip()
    if not data or data == "[DONE]":
        return {"_done": True}
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def delta_tool_calls(payload: dict[str, Any]) -> list[dict[str, Any]]:
    choices = payload.get("choices") or []
    if not choices:
        return []
    delta = choices[0].get("delta") or {}
    raw = delta.get("tool_calls")
    return raw if isinstance(raw, list) else []


def merge_tool_deltas(acc: list[dict[str, Any]], deltas: list[dict[str, Any]]) -> None:
    """Fold streamed OpenAI tool_call fragments into complete calls."""
    for raw in deltas:
        if not isinstance(raw, dict):
            continue
        try:
            idx = int(raw.get("index", len(acc)))
        except (TypeError, ValueError):
            idx = len(acc)
        while len(acc) <= idx:
            acc.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        item = acc[idx]
        if raw.get("id"):
            item["id"] = str(raw["id"])
        if raw.get("type"):
            item["type"] = str(raw["type"])
        fn = raw.get("function")
        if not isinstance(fn, dict):
            continue
        dest = item.setdefault("function", {"name": "", "arguments": ""})
        if fn.get("name"):
            dest["name"] = str(dest.get("name") or "") + str(fn["name"])
        if fn.get("arguments"):
            dest["arguments"] = str(dest.get("arguments") or "") + str(fn["arguments"])


def delta_text(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") or []
    if not choices:
        return ""
    delta = choices[0].get("delta") or {}
    content = delta.get("content") or ""
    if isinstance(content, str):
        return content
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(item.get("text") or "")
        elif isinstance(item, str):
            parts.append(item)
    return "".join(parts)


def payload_usage(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    usage = payload.get("usage")
    return usage if isinstance(usage, dict) else {}


def payload_timings(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    timings = payload.get("timings")
    return timings if isinstance(timings, dict) else {}


def completion_stats(
    *,
    usage: dict[str, Any] | None = None,
    timings: dict[str, Any] | None = None,
    out_chars: int = 0,
    elapsed_s: float = 0.0,
) -> dict[str, Any]:
    """tok/s for a finished completion. Prefer llama.cpp timings, then usage, then char estimate."""
    tokens = 0
    tps = 0.0
    source = "est"
    if timings:
        pred_n = timings.get("predicted_n")
        if pred_n is None:
            pred_n = timings.get("n_predicted")
        pred_s = timings.get("predicted_per_second")
        pred_ms = timings.get("predicted_ms")
        try:
            if pred_n:
                tokens = int(pred_n)
                source = "timings"
            if pred_s:
                tps = float(pred_s)
                source = "timings"
            elif tokens and pred_ms and float(pred_ms) > 0:
                tps = tokens / (float(pred_ms) / 1000.0)
                source = "timings"
        except (TypeError, ValueError):
            pass
    if not tokens and usage:
        for key in ("completion_tokens", "output_tokens"):
            val = usage.get(key)
            if val:
                try:
                    tokens = int(val)
                    source = "usage"
                    break
                except (TypeError, ValueError):
                    continue
    if not tokens and out_chars > 0:
        tokens = max(1, (int(out_chars) + 3) // 4)
        source = "est"
    if tps <= 0 and elapsed_s > 0 and tokens:
        tps = tokens / elapsed_s
    return {
        "tokens": tokens,
        "tps": round(tps, 1),
        "elapsed_ms": int(max(elapsed_s, 0) * 1000),
        "source": source,
    }


def delta_reasoning(payload: dict[str, Any]) -> str:
    choices = payload.get("choices") or []
    if not choices:
        return ""
    choice = choices[0]
    for src in (choice.get("delta") or {}, choice.get("message") or {}):
        for key in ("reasoning_content", "reasoning", "thinking"):
            val = src.get(key)
            if isinstance(val, str) and val:
                return val
    return ""


class ChatClient:
    def __init__(self, endpoint: str, api_key: str = "local", timeout: float = 180.0):
        self.endpoint = endpoint.rstrip("/")
        self.api_key = api_key or "local"
        self.timeout = timeout
        self._lock = threading.Lock()
        self._live: list[Any] = []
        self._cancelled = False

    def cancel(self) -> None:
        """Drop in-flight HTTP so the local server can stop generating."""
        self._cancelled = True
        with self._lock:
            live = list(self._live)
            self._live.clear()
        for resp in live:
            _close_resp(resp)

    def _track(self, resp: Any) -> Any:
        with self._lock:
            self._live.append(resp)
        return resp

    def _untrack(self, resp: Any) -> None:
        with self._lock:
            if resp in self._live:
                self._live.remove(resp)
        _close_resp(resp)

    def _request(self, body: dict[str, Any]) -> urllib.request.Request:
        payload = json.dumps(body).encode("utf-8")
        url = f"{self.endpoint}/chat/completions"
        return urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
            },
        )

    def chat(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 512,
        tool_choice: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> ChatResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice
        if extra:
            body.update(extra)
        req = self._request(body)
        url = f"{self.endpoint}/chat/completions"
        resp = None
        try:
            resp = self._track(urllib.request.urlopen(req, timeout=self.timeout))
            raw_text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:2000]
            raise ClientError(f"HTTP {exc.code} from {url}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ClientError(
                f"Cannot reach {url} ({exc.reason}). Start LM Studio / Ollama / llama.cpp, then run `python3 -m harness init`."
            ) from exc
        except (OSError, http.client.IncompleteRead, ValueError) as exc:
            if self._cancelled:
                raise ClientError("stopped") from exc
            raise ClientError(f"Cannot read {url}: {exc}") from exc
        finally:
            if resp is not None:
                self._untrack(resp)
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ClientError(f"Non-JSON response from {url}: {raw_text[:400]!r}") from exc
        return _parse_chat(data)

    def stream(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        cancel: threading.Event | None = None,
        tools: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Iterator[StreamEvent]:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if tools:
            body["tools"] = tools
        if extra:
            body.update(extra)
        req = self._request(body)
        url = f"{self.endpoint}/chat/completions"
        resp = None
        try:
            resp = self._track(urllib.request.urlopen(req, timeout=self.timeout))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:2000]
            if exc.code == 400:
                # Some local servers reject stream=true; fall back.
                try:
                    result = self.chat(
                        model,
                        messages,
                        tools=tools,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                except ClientError as inner:
                    yield StreamEvent(kind="error", text=str(inner))
                    return
                if result.thinking:
                    yield StreamEvent(kind="think", text=result.thinking)
                if result.content:
                    yield StreamEvent(kind="token", text=result.content)
                yield StreamEvent(kind="done", tool_calls=result.tool_calls, usage=result.usage)
                return
            yield StreamEvent(kind="error", text=f"HTTP {exc.code} from {url}: {detail}")
            return
        except urllib.error.URLError as exc:
            yield StreamEvent(
                kind="error",
                text=f"Cannot reach {url} ({exc.reason}). Start the local model server.",
            )
            return

        def _stopped() -> bool:
            return self._cancelled or (cancel is not None and cancel.is_set())

        ctype = (resp.headers.get("Content-Type") or "").lower()
        try:
            if "text/event-stream" not in ctype and "json" in ctype:
                raw_text = resp.read().decode("utf-8", errors="replace")
                data = json.loads(raw_text)
                result = _parse_chat(data)
                if result.thinking:
                    yield StreamEvent(kind="think", text=result.thinking)
                if result.content:
                    yield StreamEvent(kind="token", text=result.content)
                yield StreamEvent(kind="done", tool_calls=result.tool_calls, usage=result.usage)
                return
            buf = b""
            usage: dict[str, Any] = {}
            timings: dict[str, Any] = {}
            tool_acc: list[dict[str, Any]] = []
            while True:
                if _stopped():
                    yield StreamEvent(kind="stopped")
                    return
                try:
                    chunk = resp.read(512)
                except (OSError, http.client.IncompleteRead, ValueError):
                    yield StreamEvent(kind="stopped" if _stopped() else "error", text="" if _stopped() else "stream dropped")
                    return
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    line = raw_line.decode("utf-8", errors="replace")
                    payload = parse_sse_data(line)
                    if payload is None:
                        continue
                    got_usage = payload_usage(payload)
                    if got_usage:
                        usage = got_usage
                    got_timings = payload_timings(payload)
                    if got_timings:
                        timings = got_timings
                    if payload.get("_done"):
                        yield StreamEvent(
                            kind="done",
                            tool_calls=tool_acc,
                            usage=usage,
                            timings=timings,
                        )
                        return
                    thought = delta_reasoning(payload)
                    if thought:
                        yield StreamEvent(kind="think", text=thought)
                    text = delta_text(payload)
                    if text:
                        yield StreamEvent(kind="token", text=text)
                    deltas = delta_tool_calls(payload)
                    if deltas:
                        merge_tool_deltas(tool_acc, deltas)
            yield StreamEvent(kind="done", tool_calls=tool_acc, usage=usage, timings=timings)
        finally:
            if resp is not None:
                self._untrack(resp)


def _parse_chat(data: dict[str, Any]) -> ChatResult:
    choices = data.get("choices") or []
    if not choices:
        raise ClientError(f"No choices in response: {data!r}"[:500])
    choice = choices[0]
    message = choice.get("message") or {}
    content = message.get("content") or ""
    if not isinstance(content, str):
        # Some servers return a list of content parts.
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text") or "")
            elif isinstance(item, str):
                parts.append(item)
        content = "".join(parts)
    tool_calls = message.get("tool_calls") or []
    if not isinstance(tool_calls, list):
        tool_calls = []
    thinking = ""
    for key in ("reasoning_content", "reasoning", "thinking"):
        val = message.get(key)
        if isinstance(val, str) and val.strip():
            thinking = val
            break
    filt = ThinkFilter()
    visible, tagged = filt.feed(content)
    tail_v, tail_t = filt.flush()
    content = (visible + tail_v).strip()
    thinking = (thinking + tagged + tail_t).strip()
    return ChatResult(
        content=content,
        tool_calls=tool_calls,
        raw=data,
        finish_reason=str(choice.get("finish_reason") or ""),
        usage=data.get("usage") or {},
        thinking=thinking,
    )
