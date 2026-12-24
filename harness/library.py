"""Long-term chat archive on disk (XDG data, not the browser)."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from harness.config import xdg_data_dir

SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def library_dir() -> Path:
    override = os.environ.get("HARNESS_LIBRARY")
    path = Path(override) if override else xdg_data_dir() / "library"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path(chat_id: str) -> Path:
    if not SAFE_ID.match(chat_id or ""):
        raise ValueError("bad chat id")
    return library_dir() / f"{chat_id}.json"


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        bits = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                bits.append(str(part.get("text") or ""))
        return "\n".join(bits).strip()
    return ""


def _preview(messages: list[Any]) -> str:
    for msg in reversed(messages or []):
        if not isinstance(msg, dict):
            continue
        text = _message_text(msg.get("content")).replace("\n", " ")
        if text:
            return text[:140]
        atts = msg.get("attachments") or []
        if atts:
            names = ", ".join(str(a.get("name") or "file") for a in atts if isinstance(a, dict))
            return f"attached {names}"[:140]
    return ""


def _title(chat: dict[str, Any]) -> str:
    named = str(chat.get("title") or "").strip()
    if named:
        return named
    for msg in chat.get("messages") or []:
        if isinstance(msg, dict) and msg.get("role") == "user":
            text = _message_text(msg.get("content"))
            if text:
                return text[:42]
    return "New chat"


def normalize(chat: dict[str, Any], chat_id: str | None = None) -> dict[str, Any]:
    now = int(time.time() * 1000)
    messages = chat.get("messages") if isinstance(chat.get("messages"), list) else []
    clean_msgs = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role not in {"user", "assistant"}:
            continue
        if isinstance(content, list):
            kept = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and part.get("text"):
                    kept.append({"type": "text", "text": str(part.get("text"))})
                elif part.get("type") == "image_url":
                    url = ""
                    raw = part.get("image_url")
                    if isinstance(raw, dict):
                        url = str(raw.get("url") or "")
                    if url.startswith("data:image/"):
                        kept.append(part)
            content = kept if kept else ""
        elif not isinstance(content, str):
            content = ""
        atts = msg.get("attachments") if isinstance(msg.get("attachments"), list) else []
        thinking = str(msg.get("thinking") or "") if role == "assistant" else ""
        steps = msg.get("steps") if role == "assistant" else None
        has_trace = bool(thinking.strip()) or (isinstance(steps, list) and any(str(s).strip() for s in steps))
        if not content and not atts and not has_trace:
            continue
        item: dict[str, Any] = {"role": role, "content": content}
        if atts:
            item["attachments"] = atts
        if msg.get("error"):
            item["error"] = True
        if role == "assistant":
            model = "".join(ch for ch in str(msg.get("model") or "") if ch.isprintable()).strip()[:200]
            if model:
                item["model"] = model
            if thinking.strip():
                item["thinking"] = thinking.strip()[:8000]
            if isinstance(steps, list):
                clean_steps = [str(s).strip()[:400] for s in steps if str(s).strip()][:80]
                if clean_steps:
                    item["steps"] = clean_steps
            speed = msg.get("speed")
            if isinstance(speed, dict):
                clean_speed: dict[str, Any] = {}
                try:
                    tps = float(speed.get("tps") or 0)
                except (TypeError, ValueError):
                    tps = 0.0
                try:
                    tokens = int(speed.get("tokens") or 0)
                except (TypeError, ValueError):
                    tokens = 0
                try:
                    elapsed_ms = int(speed.get("elapsed_ms") or 0)
                except (TypeError, ValueError):
                    elapsed_ms = 0
                if tps > 0:
                    clean_speed["tps"] = round(tps, 1)
                if tokens > 0:
                    clean_speed["tokens"] = tokens
                if elapsed_ms > 0:
                    clean_speed["elapsed_ms"] = elapsed_ms
                src = str(speed.get("source") or "")
                if src in {"timings", "usage", "est"}:
                    clean_speed["source"] = src
                if clean_speed.get("tps"):
                    item["speed"] = clean_speed
        try:
            ts = int(msg.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        if ts > 0:
            item["ts"] = ts
        clean_msgs.append(item)
    cid = str(chat.get("id") or chat_id or "").strip()
    if not SAFE_ID.match(cid):
        raise ValueError("bad chat id")
    out = {
        "id": cid,
        "title": str(chat.get("title") or "").strip(),
        "created": int(chat.get("created") or now),
        "updated": int(chat.get("updated") or now),
        "messages": clean_msgs,
    }
    if chat.get("renamed"):
        out["renamed"] = True
    return out


def summary(chat: dict[str, Any]) -> dict[str, Any]:
    messages = chat.get("messages") or []
    return {
        "id": chat.get("id"),
        "title": _title(chat),
        "created": chat.get("created"),
        "updated": chat.get("updated"),
        "count": len(messages),
        "preview": _preview(messages),
    }


def list_chats() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in library_dir().glob("*.json"):
        try:
            chat = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(chat, dict):
                rows.append(summary(normalize(chat, path.stem)))
        except (OSError, json.JSONDecodeError, ValueError):
            continue
    rows.sort(key=lambda r: int(r.get("updated") or 0), reverse=True)
    return rows


def get_chat(chat_id: str) -> dict[str, Any] | None:
    path = _path(chat_id)
    if not path.is_file():
        return None
    try:
        chat = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(chat, dict):
        return None
    return normalize(chat, chat_id)


def save_chat(chat_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    chat = normalize(payload, chat_id)
    chat["updated"] = int(time.time() * 1000)
    if not chat.get("created"):
        chat["created"] = chat["updated"]
    path = _path(chat["id"])
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(chat, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return chat


def rename_chat(chat_id: str, title: str) -> dict[str, Any] | None:
    chat = get_chat(chat_id)
    if chat is None:
        return None
    chat["title"] = str(title or "").strip()[:80]
    return save_chat(chat_id, chat)


def delete_chat(chat_id: str) -> bool:
    path = _path(chat_id)
    if not path.is_file():
        return False
    path.unlink()
    return True
