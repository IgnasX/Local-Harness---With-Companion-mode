"""Local vault notes: keyword RAG and chat export. Never leaves the machine."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from harness.memory import _score, _tokens

SKIP_DIR = {".obsidian", ".git", "__pycache__", "node_modules", "inbox"}


def vault_root(workspace: str) -> Path:
    return Path(workspace).expanduser().resolve()


def iter_notes(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    out: list[Path] = []
    for path in root.rglob("*.md"):
        if any(part in SKIP_DIR for part in path.parts):
            continue
        out.append(path)
    return out[:400]


def search_vault(workspace: str, query: str, limit: int = 4) -> list[dict[str, Any]]:
    toks = _tokens(query)
    if not toks:
        return []
    root = vault_root(workspace)
    hits: list[tuple[int, dict[str, Any]]] = []
    for path in iter_notes(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = str(path.relative_to(root))
        score = _score(toks, rel) * 2 + _score(toks, text[:8000])
        if score <= 0:
            continue
        snippet = ""
        for line in text.splitlines():
            if _score(toks, line):
                snippet = line.strip()[:180]
                break
        if not snippet:
            snippet = text.replace("\n", " ").strip()[:180]
        hits.append((score, {"path": rel, "snippet": snippet, "score": score}))
    hits.sort(key=lambda pair: pair[0], reverse=True)
    return [row for _, row in hits[:limit]]


def vault_context(workspace: str, query: str, profile: str = "tiny") -> str:
    n = 2 if profile == "tiny" else 4 if profile == "medium" else 6
    hits = search_vault(workspace, query, limit=n)
    if not hits:
        return ""
    lines = ["Notes from the local vault (this machine only):"]
    for hit in hits:
        lines.append(f"- [{hit['path']}] {hit['snippet']}")
    return "\n".join(lines)


def _safe_name(title: str) -> str:
    name = re.sub(r"[^\w\s-]+", "", title or "channel").strip()
    name = re.sub(r"\s+", "-", name)[:60] or "channel"
    return name


def export_chat(workspace: str, chat: dict[str, Any]) -> Path:
    root = vault_root(workspace)
    dest_dir = root / "chats"
    dest_dir.mkdir(parents=True, exist_ok=True)
    title = str(chat.get("title") or "channel").strip() or "channel"
    stamp = time.strftime("%Y%m%d-%H%M")
    path = dest_dir / f"{stamp}-{_safe_name(title)}.md"
    lines = [f"# {title}", "", f"*exported {time.strftime('%Y-%m-%d %H:%M')} from Linux Traveller*", ""]
    for msg in chat.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = "You" if msg.get("role") == "user" else "Traveller"
        content = msg.get("content")
        if isinstance(content, list):
            text = "\n".join(
                str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"
            )
        else:
            text = str(content or "")
        atts = msg.get("attachments") or []
        if atts:
            names = ", ".join(str(a.get("name") or "file") for a in atts if isinstance(a, dict))
            text = (text + "\n\n" if text else "") + f"_attached: {names}_"
        if not text.strip():
            continue
        lines.append(f"## {role}")
        lines.append("")
        lines.append(text.strip())
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
