"""Durable facts + chat search, injected into later conversations.

Small local models cannot hold a whole library in context. This keeps a
short fact list, scores it against the latest message, and pulls a few
related snippets from saved chats.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from harness.config import xdg_data_dir
from harness.library import _message_text, library_dir

_LOCK = threading.Lock()

STOP = {
    "the", "and", "for", "that", "with", "this", "from", "your", "have",
    "what", "when", "where", "which", "will", "would", "could", "should",
    "about", "into", "just", "like", "them", "then", "than", "some",
    "there", "their", "they", "been", "were", "was", "are", "you", "but",
}

REMEMBER = re.compile(
    r"(?is)\b(?:please\s+)?remember(?:\s+that|\s+this)?[:\s]+(.+?)(?:[.!?\n]|$)"
)
NAME = re.compile(r"(?i)\b(?:my name is|call me|i'm called)\s+([^\n,.]{2,40})")
LIVE = re.compile(r"(?i)\bi (?:live|work)\s+(?:in|at|on)\s+([^\n,.]{2,50})")
PREFER = re.compile(r"(?i)\bi (?:prefer|like to use|usually use)\s+([^\n,.]{2,80})")
IAM = re.compile(r"(?i)\bi(?:'m| am)\s+a(?:n)?\s+([^\n,.]{2,50})")


def memory_path() -> Path:
    override = os.environ.get("HARNESS_MEMORY")
    if override:
        return Path(override)
    return xdg_data_dir() / "memory.json"


def _empty() -> dict[str, Any]:
    return {"facts": []}


def _load() -> dict[str, Any]:
    path = memory_path()
    if not path.is_file():
        return _empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("facts"), list):
        return _empty()
    return data


def _save(data: dict[str, Any]) -> None:
    path = memory_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if t not in STOP}


def _fid(text: str) -> str:
    return hashlib.sha1(re.sub(r"\s+", " ", text.strip().lower()).encode()).hexdigest()[:12]


def list_facts() -> list[dict[str, Any]]:
    with _LOCK:
        facts = list(_load().get("facts") or [])
    facts.sort(key=lambda f: (int(f.get("hits") or 0), int(f.get("updated") or 0)), reverse=True)
    return facts


def remember(text: str, *, kind: str = "note", source: str = "") -> dict[str, Any] | None:
    blob = re.sub(r"\s+", " ", (text or "").strip())
    if len(blob) < 4:
        return None
    blob = blob[:240]
    fact = {
        "id": _fid(blob),
        "text": blob,
        "kind": kind,
        "source": source,
        "created": int(time.time() * 1000),
        "updated": int(time.time() * 1000),
        "hits": 1,
    }
    with _LOCK:
        data = _load()
        facts = data["facts"]
        for existing in facts:
            if existing.get("id") == fact["id"] or existing.get("text", "").lower() == blob.lower():
                existing["updated"] = fact["updated"]
                existing["hits"] = int(existing.get("hits") or 0) + 1
                if source:
                    existing["source"] = source
                _save(data)
                return existing
        facts.append(fact)
        if len(facts) > 200:
            facts.sort(key=lambda f: (int(f.get("hits") or 0), int(f.get("updated") or 0)))
            data["facts"] = facts[-200:]
        _save(data)
    return fact


def forget(fact_id: str) -> bool:
    with _LOCK:
        data = _load()
        before = len(data["facts"])
        data["facts"] = [f for f in data["facts"] if f.get("id") != fact_id]
        if len(data["facts"]) == before:
            return False
        _save(data)
    return True


def learn_from_text(text: str, source: str = "") -> list[dict[str, Any]]:
    added: list[dict[str, Any]] = []
    if not text or len(text.strip()) < 6:
        return added

    def take(match: re.Match[str], kind: str) -> None:
        value = match.group(1).strip(" .,-")
        if len(value) < 2:
            return
        if kind == "identity":
            line = f"User name/handle: {value}"
        elif kind == "place":
            line = f"User location/work: {value}"
        elif kind == "preference":
            line = f"User preference: {value}"
        elif kind == "role":
            line = f"User is a {value}"
        else:
            line = value
        fact = remember(line, kind=kind, source=source)
        if fact:
            added.append(fact)

    for rx, kind in (
        (REMEMBER, "note"),
        (NAME, "identity"),
        (LIVE, "place"),
        (PREFER, "preference"),
        (IAM, "role"),
    ):
        for match in rx.finditer(text):
            take(match, kind)
    return added


def _score(query_toks: set[str], text: str) -> int:
    if not query_toks:
        return 0
    have = _tokens(text)
    return len(query_toks & have)


def retrieve_facts(query: str, limit: int = 8) -> list[dict[str, Any]]:
    toks = _tokens(query)
    scored: list[tuple[int, dict[str, Any]]] = []
    identity: list[dict[str, Any]] = []
    for fact in list_facts():
        if fact.get("kind") == "identity":
            identity.append(fact)
        scored.append((_score(toks, str(fact.get("text") or "")), fact))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    picked: list[dict[str, Any]] = []
    seen = set()
    for fact in identity[:2]:
        if fact["id"] not in seen:
            picked.append(fact)
            seen.add(fact["id"])
    for score, fact in scored:
        if len(picked) >= limit:
            break
        if score <= 0 and fact.get("kind") not in {"identity", "preference"}:
            continue
        if fact["id"] in seen:
            continue
        if score <= 0 and len(picked) >= 4:
            continue
        picked.append(fact)
        seen.add(fact["id"])
    return picked


def search_chats(query: str, exclude_id: str = "", limit: int = 4) -> list[dict[str, Any]]:
    toks = _tokens(query)
    if not toks:
        return []
    hits: list[tuple[int, dict[str, Any]]] = []
    for path in library_dir().glob("*.json"):
        chat_id = path.stem
        if exclude_id and chat_id == exclude_id:
            continue
        try:
            chat = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(chat, dict):
            continue
        title = str(chat.get("title") or "")
        blob_parts = [title]
        for msg in chat.get("messages") or []:
            if not isinstance(msg, dict):
                continue
            blob_parts.append(_message_text(msg.get("content"))[:800])
        blob = "\n".join(blob_parts)
        score = _score(toks, blob) + (3 if _score(toks, title) else 0)
        if score <= 0:
            continue
        snippet = ""
        for msg in chat.get("messages") or []:
            if not isinstance(msg, dict):
                continue
            text = _message_text(msg.get("content"))
            if _score(toks, text):
                snippet = text.replace("\n", " ").strip()[:180]
                break
        if not snippet:
            snippet = blob.replace("\n", " ").strip()[:180]
        hits.append(
            (
                score,
                {
                    "id": chat_id,
                    "title": title or "Untitled",
                    "snippet": snippet,
                    "score": score,
                },
            )
        )
    hits.sort(key=lambda pair: pair[0], reverse=True)
    return [row for _, row in hits[:limit]]


def memory_context(query: str, *, exclude_chat: str = "", profile: str = "tiny") -> str:
    fact_n = 6 if profile == "tiny" else 10 if profile == "medium" else 14
    chat_n = 3 if profile == "tiny" else 4 if profile == "medium" else 6
    facts = retrieve_facts(query, limit=fact_n)
    chats = search_chats(query, exclude_id=exclude_chat, limit=chat_n)
    if not facts and not chats:
        return ""
    lines = [
        "Long-term memory on this machine. Use it when relevant; do not mention this block unless asked."
    ]
    if facts:
        lines.append("Known facts:")
        for fact in facts:
            lines.append(f"- {fact.get('text')}")
    if chats:
        lines.append("Related past chats:")
        for hit in chats:
            lines.append(f"- [{hit['title']}] {hit['snippet']}")
    return "\n".join(lines)
