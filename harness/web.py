"""Local browser chat for the same OpenAI-compatible endpoint."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
import re
from urllib.parse import urlparse
from urllib.request import urlopen

from harness.client import ChatClient, ClientError, ThinkFilter, completion_stats
from harness.config import CONTEXT_TOKENS, DEFAULT_WEB_PORT, Config, load
from datetime import datetime

from harness.hardware import detect, specs
from harness.loop import Agent
from harness.runtime import (
    RuntimeError_,
    apply_backend,
    chat_models,
    inventory,
    list_backends,
    loaded_llm,
    eject_all,
    select_model,
)

STATIC = Path(__file__).resolve().parent / "static"
_LIB_ONE = re.compile(r"^/api/library/([A-Za-z0-9_-]{1,80})$")
_LIB_RENAME = re.compile(r"^/api/library/([A-Za-z0-9_-]{1,80})/rename$")
_MEM_ONE = re.compile(r"^/api/memory/([A-Za-z0-9_-]{1,32})$")
_BASH_LOCK = threading.Lock()
_BASH_PENDING: dict[str, dict[str, Any]] = {}
_BACKENDS_CACHE: dict[str, Any] = {"t": 0.0, "v": None}
_GEN_LOCK = threading.Lock()
_GENERATIONS: dict[str, dict[str, Any]] = {}


def invalidate_backends() -> None:
    _BACKENDS_CACHE["t"] = 0.0
    _BACKENDS_CACHE["v"] = None


def stop_generation(gen_id: str) -> bool:
    """Cancel an in-flight chat/agent run and close the model HTTP stream."""
    gid = (gen_id or "").strip()
    with _GEN_LOCK:
        item = _GENERATIONS.get(gid)
    if item is None:
        return False
    event = item.get("cancel")
    if isinstance(event, threading.Event):
        event.set()
    client = item.get("client")
    cancel_fn = getattr(client, "cancel", None)
    if callable(cancel_fn):
        cancel_fn()
    return True


def backends_snapshot(cfg: Config) -> list[dict[str, Any]]:
    now = time.time()
    cached = _BACKENDS_CACHE.get("v")
    if cached is not None and now - float(_BACKENDS_CACHE.get("t") or 0) < 4:
        return cached
    rows = list_backends(cfg)
    _BACKENDS_CACHE["t"] = now
    _BACKENDS_CACHE["v"] = rows
    return rows


_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def friendly_error(text: str) -> str:
    """Keep HUD errors short; llama.cpp dumps the whole broken JSON blob."""
    msg = (text or "").strip() or "error"
    lower = msg.lower()
    if "parse tool call arguments" in lower or "tool call arguments as json" in lower:
        return (
            "Agent uplink failed: the model stuffed a large file into a JSON tool call "
            "and the local server could not parse it. Traveller will retry with "
            "line-protocol writes. If this keeps happening, raise max_tokens in "
            "~/.config/local-harness/config.yaml."
        )
    if len(msg) > 700:
        return msg[:700] + "\n…(truncated error)"
    return msg


def cors_origin(origin: str | None) -> str | None:
    """Allow the local HUD and Obsidian; reject other websites talking to the agent."""
    if not origin:
        return None
    parsed = urlparse(origin)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or parsed.netloc or "").lower()
    if scheme in {"app", "capacitor"}:
        blob = origin.lower()
        if "obsidian" in blob or host in _LOCAL_HOSTS or not host:
            return origin
        return None
    if scheme in {"http", "https"} and host in _LOCAL_HOSTS:
        return origin
    return None


def _library_id(path: str) -> str | None:
    match = _LIB_ONE.match(path)
    return match.group(1) if match else None


def _library_rename(path: str) -> str | None:
    match = _LIB_RENAME.match(path)
    return match.group(1) if match else None

CHAT_SYSTEM = {
    "tiny": "You are a helpful assistant running locally on this machine. Keep answers short unless asked for more.",
    "medium": "You are a helpful assistant running locally on this machine. Be clear and direct.",
    "large": "You are a helpful assistant running locally on this machine. Be thorough when it helps, concise when it doesn't.",
}


def note_context(body: dict[str, Any]) -> str:
    note = body.get("note")
    if not isinstance(note, dict):
        return ""
    path = str(note.get("path") or "untitled.md")
    content = str(note.get("content") or "")
    if not content.strip():
        return f"The user has Obsidian note `{path}` open (empty)."
    clipped = content if len(content) <= 8000 else content[:8000] + "\n…[truncated]"
    return f"The user has this Obsidian note open (`{path}`):\n\n{clipped}"


def _plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        bits = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                bits.append(str(part.get("text") or ""))
        return "\n".join(bits)
    return ""


def _parts_from_attachments(attachments: list[Any]) -> list[dict[str, Any]]:
    from harness.attach import openai_parts

    return openai_parts(attachments)


def chat_messages(
    cfg: Config,
    history: list[dict[str, Any]],
    extra_system: str = "",
    attachments: list[Any] | None = None,
    system_override: str = "",
) -> list[dict[str, Any]]:
    system = system_override or CHAT_SYSTEM.get(cfg.profile, CHAT_SYSTEM["medium"])
    if extra_system:
        system = system + "\n\n" + extra_system
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    user_indexes = [i for i, m in enumerate(history) if m.get("role") == "user"]
    last_user = user_indexes[-1] if user_indexes else -1
    for i, msg in enumerate(history):
        role = msg.get("role")
        if role not in {"user", "assistant"}:
            continue
        content = msg.get("content")
        if i == last_user and attachments:
            text = _plain_text(content).strip()
            parts: list[dict[str, Any]] = []
            if text:
                parts.append({"type": "text", "text": text})
            parts.extend(_parts_from_attachments(attachments))
            if parts:
                out.append({"role": "user", "content": parts if len(parts) > 1 or parts[0]["type"] != "text" else parts[0]["text"]})
            continue
        if isinstance(content, list) and content:
            # Older turns: keep text, drop bulky images from history.
            texts = [p.get("text") for p in content if isinstance(p, dict) and p.get("type") == "text"]
            blob = "\n".join(t for t in texts if t).strip()
            names = msg.get("attachments") or []
            if names and not blob:
                blob = "(see attached files)"
            if blob:
                out.append({"role": role, "content": blob})
        elif isinstance(content, str) and content.strip():
            out.append({"role": role, "content": content})
    return out


class Handler(SimpleHTTPRequestHandler):
    cfg: Config

    def __init__(self, *args, cfg: Config, **kwargs):
        self.cfg = cfg
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys_stdout = __import__("sys").stdout
        sys_stdout.write("%s - %s\n" % (self.address_string(), fmt % args))
        sys_stdout.flush()

    def end_headers(self) -> None:
        allowed = cors_origin(self.headers.get("Origin"))
        if allowed:
            self.send_header("Access-Control-Allow-Origin", allowed)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
        super().end_headers()

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.end_headers()

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self._send(code, raw, "application/json; charset=utf-8")

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in {"/", "/index.html"}:
            html = (STATIC / "index.html").read_bytes()
            self._send(200, html, "text/html; charset=utf-8")
            return
        if path in {"/companion", "/companion/"}:
            html = (STATIC / "companion" / "index.html").read_bytes()
            self._send(200, html, "text/html; charset=utf-8")
            return
        if path == "/api/companion":
            from harness.companion import catalog

            self._json(200, catalog())
            return
        if path == "/api/status":
            self._json(200, status_payload(self.cfg))
            return
        if path == "/api/library":
            from harness.library import list_chats

            self._json(200, {"chats": list_chats()})
            return
        if path == "/api/memory":
            from harness.memory import list_facts

            facts = list_facts()
            self._json(200, {"facts": facts, "count": len(facts)})
            return
        if path == "/api/pack":
            from harness.pack import build_pack

            dest = build_pack(str(self.cfg.workspace))
            blob = dest.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{dest.name}"')
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)
            return
        chat_id = _library_id(path)
        if chat_id:
            from harness.library import get_chat

            chat = get_chat(chat_id)
            if chat is None:
                self._json(404, {"error": "not found"})
                return
            self._json(200, chat)
            return
        super().do_GET()

    def _read_json(self) -> dict[str, Any] | None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self._json(400, {"error": "invalid json"})
            return None
        if not isinstance(body, dict):
            self._json(400, {"error": "invalid json"})
            return None
        return body

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        body = self._read_json()
        if body is None:
            return
        if path == "/api/chat":
            self._chat(body)
            return
        if path == "/api/chat/stop":
            gid = str(body.get("id") or body.get("gen_id") or "")
            ok = stop_generation(gid)
            self._json(200 if ok else 404, {"ok": ok})
            return
        if path == "/api/models/select":
            self._select(body)
            return
        if path == "/api/backends/select":
            self._select_backend(body)
            return
        if path == "/api/models/eject":
            self._eject(body)
            return
        if path == "/api/attach":
            self._attach(body)
            return
        if path == "/api/memory":
            from harness.memory import remember

            fact = remember(str(body.get("text") or ""), kind="note", source="manual")
            if fact is None:
                self._json(400, {"error": "empty memory"})
                return
            self._json(200, fact)
            return
        if path == "/api/vault/export":
            from harness.vault import export_chat

            try:
                path_out = export_chat(str(self.cfg.workspace), body)
            except OSError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, {"ok": True, "path": str(path_out)})
            return
        if path == "/api/pack/unpack":
            self._unpack(body)
            return
        if path == "/api/bash/decide":
            self._bash_decide(body)
            return
        if path == "/api/settings":
            steps = body.get("max_steps")
            if steps is not None:
                try:
                    n = int(steps)
                except (TypeError, ValueError):
                    self._json(400, {"error": "bad max_steps"})
                    return
                self.cfg.max_steps = max(4, min(n, 64))
            try:
                from harness.config import save

                save(self.cfg)
            except OSError:
                pass
            self._json(200, {"max_steps": self.cfg.max_steps})
            return
        if path == "/api/speak":
            import shutil
            import subprocess

            text = str(body.get("text") or "").strip()
            if not text:
                self._json(400, {"error": "empty"})
                return
            say = shutil.which("spd-say") or shutil.which("espeak-ng") or shutil.which("espeak")
            if not say:
                self._json(501, {"error": "no local TTS (spd-say/espeak)"})
                return
            subprocess.Popen(
                [say, text[:2000]],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._json(200, {"ok": True})
            return
        if path == "/api/memory/search":
            from harness.memory import retrieve_facts, search_chats

            q = str(body.get("q") or "")
            self._json(
                200,
                {
                    "facts": retrieve_facts(q, limit=12),
                    "chats": search_chats(q, exclude_id=str(body.get("exclude") or ""), limit=8),
                },
            )
            return
        rename = _library_rename(path)
        if rename:
            from harness.library import rename_chat

            try:
                chat = rename_chat(rename, str(body.get("title") or ""))
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
                return
            if chat is None:
                self._json(404, {"error": "not found"})
                return
            self._json(200, chat)
            return
        self._json(404, {"error": "not found"})

    def do_PUT(self) -> None:
        path = urlparse(self.path).path
        body = self._read_json()
        if body is None:
            return
        chat_id = _library_id(path)
        if not chat_id:
            self._json(404, {"error": "not found"})
            return
        from harness.library import save_chat

        try:
            chat = save_chat(chat_id, body)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(200, chat)

    def do_DELETE(self) -> None:
        path = urlparse(self.path).path
        mem = _MEM_ONE.match(path)
        if mem:
            from harness.memory import forget

            ok = forget(mem.group(1))
            self._json(200 if ok else 404, {"ok": ok})
            return
        chat_id = _library_id(path)
        if not chat_id:
            self._json(404, {"error": "not found"})
            return
        from harness.library import delete_chat

        try:
            ok = delete_chat(chat_id)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(200 if ok else 404, {"ok": ok})

    def _persist_cfg(self) -> None:
        try:
            from harness.config import save

            save(self.cfg)
        except OSError:
            pass

    def _select_backend(self, body: dict[str, Any]) -> None:
        try:
            apply_backend(
                self.cfg,
                provider=str(body.get("provider") or ""),
                endpoint=str(body.get("endpoint") or ""),
            )
        except RuntimeError_ as exc:
            self._json(400, {"error": str(exc)})
            return
        invalidate_backends()
        catalog = chat_models(inventory(self.cfg))
        current = loaded_llm(catalog)
        if current:
            self.cfg.model = current
        self._persist_cfg()
        self._json(
            200,
            {
                "ok": True,
                "provider": self.cfg.provider,
                "endpoint": self.cfg.endpoint,
                "model": current,
                "mounted": bool(current),
                "models": [m.as_dict() for m in catalog],
            },
        )

    def _select(self, body: dict[str, Any]) -> None:
        provider = str(body.get("provider") or "").strip()
        endpoint = str(body.get("endpoint") or "").strip()
        if provider or endpoint:
            try:
                apply_backend(self.cfg, provider=provider, endpoint=endpoint)
            except RuntimeError_ as exc:
                self._json(400, {"error": str(exc)})
                return
        model = str(body.get("model") or "").strip()
        if not model:
            self._select_backend(body)
            return
        try:
            result = select_model(self.cfg, model)
        except RuntimeError_ as exc:
            self._json(400, {"error": str(exc)})
            return
        self.cfg.model = result["model"]
        invalidate_backends()
        self._persist_cfg()
        result["provider"] = self.cfg.provider
        result["endpoint"] = self.cfg.endpoint
        self._json(200, result)

    def _attach(self, body: dict[str, Any]) -> None:
        from harness.attach import AttachError, process_upload

        try:
            result = process_upload(
                str(body.get("name") or "file"),
                str(body.get("mime") or ""),
                str(body.get("data") or ""),
            )
        except AttachError as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(200, result)

    def _unpack(self, body: dict[str, Any]) -> None:
        import base64
        import tempfile

        from harness.pack import PackError, unpack_pack

        raw = str(body.get("data") or "")
        if "," in raw and raw.strip().startswith("data:"):
            raw = raw.split(",", 1)[1]
        if not raw.strip():
            self._json(400, {"error": "zip required"})
            return
        try:
            blob = base64.b64decode(raw, validate=False)
        except Exception:
            self._json(400, {"error": "invalid zip data"})
            return
        if len(blob) > 40 * 1024 * 1024:
            self._json(400, {"error": "zip too large"})
            return
        try:
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "pack.zip"
                path.write_bytes(blob)
                summary = unpack_pack(path, str(self.cfg.workspace))
        except PackError as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(200, summary)

    def _bash_decide(self, body: dict[str, Any]) -> None:
        req_id = str(body.get("id") or "").strip()
        if not req_id:
            self._json(400, {"error": "id required"})
            return
        with _BASH_LOCK:
            item = _BASH_PENDING.get(req_id)
            if item is None:
                self._json(404, {"error": "no pending bash"})
                return
            item["allow"] = bool(body.get("allow"))
            event = item.get("event")
        if isinstance(event, threading.Event):
            event.set()
        self._json(200, {"ok": True})

    def _eject(self, body: dict[str, Any]) -> None:
        try:
            result = eject_all(self.cfg)
        except RuntimeError_ as exc:
            self._json(400, {"error": str(exc)})
            return
        invalidate_backends()
        self._json(200, result)

    def _chat(self, body: dict[str, Any]) -> None:
        cfg = self.cfg
        provider = str(body.get("provider") or "").strip()
        endpoint = str(body.get("endpoint") or "").strip()
        if provider or endpoint:
            try:
                apply_backend(cfg, provider=provider, endpoint=endpoint)
            except RuntimeError_ as exc:
                self._json(400, {"error": str(exc)})
                return
        model = str(body.get("model") or cfg.model)
        if not model:
            self._json(400, {"error": "no model configured. run harness init with a server up."})
            return
        history = body.get("messages") or []
        if not isinstance(history, list) or not history:
            self._json(400, {"error": "messages required"})
            return
        companion_mode = bool(body.get("companion"))
        agent_mode = bool(body.get("agent")) and not companion_mode
        companion_opt: dict[str, Any] = {}
        if companion_mode:
            from harness.companion import normalize_options

            raw_opt = body.get("options")
            companion_opt = normalize_options(raw_opt if isinstance(raw_opt, dict) else {})
            temperature = float(body.get("temperature", companion_opt["temperature"]))
        else:
            temperature = float(body.get("temperature", 0.7 if not agent_mode else cfg.temperature))
        max_tokens = int(body.get("max_tokens", max(cfg.max_tokens, 2048)))
        gen_id = str(body.get("gen_id") or uuid.uuid4().hex[:12])
        cancel = threading.Event()
        client = ChatClient(cfg.endpoint, cfg.api_key)
        with _GEN_LOCK:
            _GENERATIONS[gen_id] = {"cancel": cancel, "client": client}

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def emit(event: dict[str, Any]) -> None:
            payload = f"data: {json.dumps(event, default=str)}\n\n".encode("utf-8")
            self.wfile.write(payload)
            self.wfile.flush()

        try:
            emit({"type": "gen", "id": gen_id})
            emit({"type": "status", "text": "thinking…"})
            extra = "" if companion_mode else note_context(body)
            system_override = ""
            if companion_mode:
                from harness.companion import system_prompt

                system_override = system_prompt(companion_opt)
                emit({"type": "status", "text": "lighting a smoke…"})
            last_user = ""
            for msg in reversed(history):
                if msg.get("role") == "user":
                    last_user = _plain_text(msg.get("content"))
                    break
            chat_id = str(body.get("chat_id") or "")
            attachments = body.get("attachments") if isinstance(body.get("attachments"), list) else []
            staged: list[str] = []
            if attachments:
                from harness.attach import attachment_brief, stage_attachments

                try:
                    staged = stage_attachments(Path(cfg.workspace), attachments)
                except OSError:
                    staged = []
                brief = attachment_brief(attachments, staged)
                if brief:
                    extra = f"{brief}\n\n{extra}" if extra else brief
                emit({"type": "status", "text": "using attached file(s)"})
            if last_user.strip() and not attachments and not companion_mode:
                from harness.memory import learn_from_text, memory_context

                learn_from_text(last_user, source=chat_id)
                mem = memory_context(last_user, exclude_chat=chat_id, profile=cfg.profile)
                if mem:
                    extra = f"{mem}\n\n{extra}" if extra else mem
                    emit({"type": "status", "text": "recalled memory"})
                from harness.vault import vault_context

                vault = vault_context(str(cfg.workspace), last_user, profile=cfg.profile)
                if vault:
                    extra = f"{extra}\n\n{vault}" if extra else vault
                    emit({"type": "status", "text": "searched vault"})
            emit({"type": "status", "text": "checking mount…"})
            current = loaded_llm(inventory(cfg), cfg.model)
            if model and model != current:
                emit({"type": "status", "text": f"eject {current or 'none'} · mount {model}"})
                result = select_model(cfg, model)
                cfg.model = result["model"]
                model = cfg.model
            emit({"type": "model", "model": model})
            emit({"type": "status", "text": f"waiting on {model}…"})
            if agent_mode:
                _stream_agent(
                    cfg,
                    model,
                    history,
                    emit,
                    extra=extra,
                    ask_bash=True,
                    client=client,
                    cancel=cancel,
                    attachments=attachments,
                )
            else:
                _stream_chat(
                    cfg,
                    model,
                    history,
                    temperature,
                    max_tokens,
                    emit,
                    extra=extra,
                    attachments=attachments,
                    client=client,
                    cancel=cancel,
                    system_override=system_override,
                )
        except BrokenPipeError:
            cancel.set()
            client.cancel()
            return
        except Exception as exc:  # noqa: BLE001 — surface to the browser
            try:
                emit({"type": "error", "text": friendly_error(str(exc))})
            except BrokenPipeError:
                return
        finally:
            with _GEN_LOCK:
                _GENERATIONS.pop(gen_id, None)
            client.cancel()


def _stream_chat(
    cfg: Config,
    model: str,
    history: list[dict[str, Any]],
    temperature: float,
    max_tokens: int,
    emit,
    extra: str = "",
    attachments: list[Any] | None = None,
    client: ChatClient | None = None,
    cancel: threading.Event | None = None,
    system_override: str = "",
) -> None:
    client = client or ChatClient(cfg.endpoint, cfg.api_key)
    messages = chat_messages(
        cfg,
        history,
        extra_system=extra,
        attachments=attachments,
        system_override=system_override,
    )
    filt = ThinkFilter()
    t0 = time.perf_counter()
    out_chars = 0
    usage: dict[str, Any] = {}
    timings: dict[str, Any] = {}
    for event in client.stream(
        model, messages, temperature=temperature, max_tokens=max_tokens, cancel=cancel
    ):
        if event.kind == "stopped":
            emit({"type": "stopped"})
            return
        if event.kind == "think":
            if event.text:
                out_chars += len(event.text)
                emit({"type": "think", "text": event.text})
        elif event.kind == "token":
            visible, thought = filt.feed(event.text or "")
            if thought:
                out_chars += len(thought)
                emit({"type": "think", "text": thought})
            if visible:
                out_chars += len(visible)
                emit({"type": "token", "text": visible})
        elif event.kind == "error":
            emit({"type": "error", "text": friendly_error(event.text or "error")})
        elif event.kind == "done":
            visible, thought = filt.flush()
            if thought:
                out_chars += len(thought)
                emit({"type": "think", "text": thought})
            if visible:
                out_chars += len(visible)
                emit({"type": "token", "text": visible})
            if event.usage:
                usage = event.usage
            if event.timings:
                timings = event.timings
            stats = completion_stats(
                usage=usage,
                timings=timings,
                out_chars=out_chars,
                elapsed_s=time.perf_counter() - t0,
            )
            capped = bool(stats.get("tokens") and int(stats["tokens"]) >= max_tokens)
            emit({"type": "done", **stats, "capped": capped, "max_tokens": max_tokens})


def _stream_agent(
    cfg: Config,
    model: str,
    history: list[dict[str, Any]],
    emit,
    extra: str = "",
    ask_bash: bool = False,
    client: ChatClient | None = None,
    cancel: threading.Event | None = None,
    attachments: list[Any] | None = None,
) -> None:
    cfg = Config(**{**cfg.to_dict(), "model": model, "ask_bash": ask_bash})
    last = ""
    for msg in reversed(history):
        if msg.get("role") == "user":
            last = _plain_text(msg.get("content"))
            break
    if not last.strip() and not attachments:
        emit({"type": "error", "text": "empty user message"})
        return
    if not last.strip():
        last = "Look at the attached file(s) and answer."

    prior = [m for m in history[:-1] if m.get("role") in {"user", "assistant"}]
    if prior:
        bits = [f"{m.get('role')}: {m.get('content')}" for m in prior[-8:]]
        task = "Conversation so far:\n" + "\n".join(bits) + "\n\nCurrent request:\n" + last
    else:
        task = last
    if extra:
        task = extra + "\n\n" + task

    def printer(line: str) -> None:
        emit({"type": "status", "text": line})

    def bash_asker(command: str) -> bool:
        req_id = uuid.uuid4().hex[:12]
        event = threading.Event()
        with _BASH_LOCK:
            _BASH_PENDING[req_id] = {"event": event, "allow": False}
        emit({"type": "ask_bash", "id": req_id, "command": command})
        while not event.wait(0.4):
            if cancel is not None and cancel.is_set():
                with _BASH_LOCK:
                    _BASH_PENDING.pop(req_id, None)
                return False
        with _BASH_LOCK:
            item = _BASH_PENDING.pop(req_id, None)
        if item is None:
            return False
        return bool(item.get("allow"))

    t0 = time.perf_counter()
    try:
        result = Agent(
            cfg,
            client=client,
            printer=printer,
            bash_asker=bash_asker if ask_bash else None,
            cancel=cancel,
            live=emit,
        ).run(task, attachments=attachments)
    except ClientError as exc:
        if cancel is not None and cancel.is_set() or str(exc) == "stopped":
            emit({"type": "stopped"})
            return
        emit({"type": "error", "text": friendly_error(str(exc))})
        return
    elapsed = time.perf_counter() - t0
    if cancel is not None and cancel.is_set():
        emit({"type": "stopped"})
        return
    if result.ok:
        if result.emit_summary and result.summary:
            from harness.parse import looks_like_source_dump

            if not looks_like_source_dump(result.summary):
                emit({"type": "token", "text": result.summary})
        stats = completion_stats(out_chars=len(result.summary or ""), elapsed_s=elapsed)
        emit({"type": "done", **stats})
    else:
        if result.error == "stopped":
            emit({"type": "stopped"})
            return
        emit({"type": "error", "text": friendly_error(result.error or result.summary or "agent stopped")})


def status_payload(cfg: Config) -> dict[str, Any]:
    hw = detect()
    backends = backends_snapshot(cfg)
    current_backend = next((b for b in backends if b.get("provider") == cfg.provider), None)
    if current_backend is None:
        current_backend = next((b for b in backends if b.get("endpoint") == cfg.endpoint), None)
    if current_backend:
        chats_dicts = list(current_backend.get("catalog") or [])
        current = str(current_backend.get("model") or "")
        reachable = True
    else:
        raw = inventory(cfg)
        chats_dicts = [m.as_dict() for m in chat_models(raw)]
        current = loaded_llm(raw)
        reachable = bool(chats_dicts) or bool(current)
    if current and current != cfg.model:
        cfg.model = current
    now = datetime.now().astimezone()
    return {
        "ok": reachable or bool(backends),
        "clock": {
            "iso": now.isoformat(timespec="seconds"),
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M:%S"),
            "tz": now.tzname() or "",
            "epoch_ms": int(now.timestamp() * 1000),
        },
        "provider": cfg.provider,
        "endpoint": cfg.endpoint,
        "model": current,
        "mounted": bool(current),
        "profile": cfg.profile,
        "hardware": hw.as_dict(),
        "specs": specs(),
        "models": [m.get("id") for m in chats_dicts if isinstance(m, dict)],
        "catalog": chats_dicts,
        "backends": backends,
        "workspace": str(Path(cfg.workspace).expanduser().resolve()),
        "max_steps": cfg.max_steps,
        "allow_net": False,
        "context_tokens": CONTEXT_TOKENS.get(cfg.profile, 4096),
    }


def listeners_on_port(port: int) -> list[tuple[int, str]]:
    """Best-effort (pid, cmdline) for whatever is already bound to `port`."""
    hexport = f"{int(port):04X}"
    inodes: set[str] = set()
    for path in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10 or parts[3] != "0A":
                continue
            if parts[1].split(":")[-1].upper() == hexport:
                inodes.add(parts[9])
    if not inodes:
        return []
    found: list[tuple[int, str]] = []
    proc = Path("/proc")
    try:
        pids = list(proc.iterdir())
    except OSError:
        return []
    for pid_dir in pids:
        if not pid_dir.name.isdigit():
            continue
        try:
            for link in (pid_dir / "fd").iterdir():
                try:
                    tgt = os.readlink(link)
                except OSError:
                    continue
                if tgt.startswith("socket:[") and tgt[8:-1] in inodes:
                    raw = (pid_dir / "cmdline").read_bytes().replace(b"\x00", b" ")
                    cmd = raw.decode("utf-8", errors="replace").strip() or f"pid {pid_dir.name}"
                    found.append((int(pid_dir.name), cmd[:160]))
                    break
        except OSError:
            continue
    return found


def process_state(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()[2]
    except (OSError, IndexError):
        return ""


def is_our_hud(cmd: str) -> bool:
    low = (cmd or "").lower()
    return "harness web" in low or "harness.web" in low


def hud_answers(port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
    """True only if the HUD speaks HTTP, not merely if something accepts TCP."""
    try:
        with urlopen(f"http://{host}:{port}/", timeout=timeout) as resp:
            return 200 <= int(getattr(resp, "status", 200) or 200) < 500
    except Exception:
        return False


def reclaim_stopped_hud(port: int) -> list[int]:
    """Kill our HUD on `port` when it cannot answer HTTP (Ctrl-Z or a wedged listener)."""
    holders = [(pid, cmd) for pid, cmd in listeners_on_port(port) if is_our_hud(cmd)]
    if not holders:
        return []
    if hud_answers(port):
        return []
    killed: list[int] = []
    for pid, _cmd in holders:
        try:
            os.kill(pid, 9)
            killed.append(pid)
        except OSError:
            continue
    if killed:
        time.sleep(0.25)
    return killed


def bind_in_use_message(host: str, port: int, holders: list[tuple[int, str]] | None = None) -> str:
    holders = holders if holders is not None else listeners_on_port(port)
    lines = [f"port {port} is already in use on {host}."]
    if holders:
        for pid, cmd in holders:
            lines.append(f"  pid {pid}: {cmd}")
        pids = " ".join(str(pid) for pid, _ in holders)
        lines.append(f"stop it with: kill {pids}")
        lines.append("then re-run: python3 -m harness web")
    lines.append(f"or pick another port: python3 -m harness web --port {port + 1}")
    return "\n".join(lines)


def resolve_web_port(args, cfg: Config) -> tuple[int, bool]:
    """Return (port, fixed). Explicit --port never hops; default/env/config may."""
    explicit = getattr(args, "port", None)
    if explicit is not None:
        return int(explicit), True
    env = os.environ.get("HARNESS_WEB_PORT")
    if env:
        return int(env), False
    return int(cfg.web_port or DEFAULT_WEB_PORT), False


def serve(
    cfg: Config,
    host: str = "127.0.0.1",
    port: int | None = None,
    *,
    port_fixed: bool = False,
    open_browser: bool = False,
) -> None:
    if not STATIC.is_dir():
        raise SystemExit(f"missing UI files at {STATIC}")
    port = int(port or cfg.web_port or DEFAULT_WEB_PORT)
    handler = partial(Handler, cfg=cfg)
    httpd = None
    bound = port
    last_err: OSError | None = None
    span = 1 if port_fixed else 16
    for n in range(span):
        candidate = port + n
        reclaimed = reclaim_stopped_hud(candidate)
        if reclaimed:
            pids = ", ".join(str(p) for p in reclaimed)
            print(f"cleared stopped HUD ({pids}) on port {candidate}", flush=True)
        try:
            httpd = ThreadingHTTPServer((host, candidate), handler)
            bound = candidate
            break
        except OSError as exc:
            last_err = exc
            if getattr(exc, "errno", None) != 98:
                raise
            if port_fixed:
                raise SystemExit(bind_in_use_message(host, candidate)) from exc
    if httpd is None:
        raise SystemExit(bind_in_use_message(host, port)) from last_err
    if bound != port:
        print(f"port {port} busy; hopped to {bound}", flush=True)
        print(f"open  http://{host}:{bound}", flush=True)
    url = f"http://{host}:{bound}"
    print(f"Linux Traveller  {url}", flush=True)
    print(f"model {cfg.model or '(unset)'}  {cfg.endpoint}  profile={cfg.profile}", flush=True)
    print("Ctrl-C to stop.", flush=True)
    if open_browser:
        import webbrowser

        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    finally:
        httpd.server_close()


def cmd_web(args) -> int:
    cfg = load(Path(args.config) if getattr(args, "config", None) else None)
    if getattr(args, "model", None):
        cfg.model = args.model
    if getattr(args, "endpoint", None):
        cfg.endpoint = args.endpoint
    if getattr(args, "workspace", None):
        cfg.workspace = args.workspace
    if getattr(args, "profile", None):
        cfg = cfg.apply_profile(args.profile)
    host = getattr(args, "host", None) or "127.0.0.1"
    port, port_fixed = resolve_web_port(args, cfg)
    # Probe once so the UI has a model even if init wasn't re-run.
    if not cfg.model:
        from harness.probe import best, pick_model

        hit = best()
        if hit:
            cfg.endpoint = hit.endpoint
            cfg.model = pick_model(hit.models)
    serve(
        cfg,
        host=host,
        port=port,
        port_fixed=port_fixed,
        open_browser=bool(getattr(args, "open", False)),
    )
    return 0
