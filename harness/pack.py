"""Pack library, memory, config, and vault notes into a local zip. Never uploaded."""

from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from typing import Any

from harness.config import xdg_config_path
from harness.library import SAFE_ID, library_dir, save_chat
from harness.memory import memory_path, remember
from harness.vault import SKIP_DIR

MAX_ZIP_BYTES = 40 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_MEMBERS = 2000
NOTE_SUFFIX = {".md", ".txt"}

README = (
    "Linux Traveller pack\n"
    "\n"
    "This zip is your data, not the app.\n"
    "On the other Linux box: copy the Traveller folder, start a local model server,\n"
    "then either click Unpack in the HUD or run:\n"
    "  python3 -m harness unpack this.zip\n"
    "  python3 -m harness init\n"
    "\n"
    "Unpack restores channels, memory, and vault notes on this machine.\n"
    "It will not overwrite an existing config.yaml (kept as config.from-pack.yaml).\n"
)


class PackError(ValueError):
    pass


def default_pack_path() -> Path:
    name = time.strftime("linux-traveller-%Y%m%d-%H%M.zip")
    return Path.home() / "Downloads" / name


def build_pack(workspace: str, dest: Path | None = None) -> Path:
    dest = dest or default_pack_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        lib = library_dir()
        if lib.is_dir():
            for path in lib.glob("*.json"):
                zf.write(path, f"library/{path.name}")
        mem = memory_path()
        if mem.is_file():
            zf.write(mem, "memory.json")
        cfg = xdg_config_path()
        if cfg.is_file():
            zf.write(cfg, "config.yaml")
        zf.writestr("README.txt", README)
        root = Path(workspace).expanduser().resolve()
        if root.is_dir():
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                if any(part in SKIP_DIR for part in path.parts):
                    continue
                if path.suffix.lower() not in NOTE_SUFFIX:
                    continue
                rel = path.relative_to(root)
                zf.write(path, f"vault/{rel.as_posix()}")
    return dest


def _safe_name(raw: str) -> str | None:
    name = (raw or "").replace("\\", "/").strip()
    if not name or name.endswith("/"):
        return None
    parts = [p for p in name.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        return None
    if parts[0].startswith("/"):
        return None
    return "/".join(parts)


def unpack_pack(src: Path, workspace: str) -> dict[str, Any]:
    src = Path(src).expanduser()
    if not src.is_file():
        raise PackError(f"no zip at {src}")
    size = src.stat().st_size
    if size > MAX_ZIP_BYTES:
        raise PackError(f"zip too large ({size} bytes)")
    if not zipfile.is_zipfile(src):
        raise PackError("not a zip file")

    summary: dict[str, Any] = {
        "ok": True,
        "chats": 0,
        "memory": 0,
        "vault": 0,
        "config": "",
        "skipped": 0,
        "errors": [],
    }
    vault_root = Path(workspace).expanduser().resolve()
    vault_root.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(src, "r") as zf:
        names = zf.namelist()
        if len(names) > MAX_MEMBERS:
            raise PackError("zip has too many files")
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = _safe_name(info.filename)
            if not name:
                summary["skipped"] += 1
                continue
            if info.file_size > MAX_FILE_BYTES:
                summary["skipped"] += 1
                summary["errors"].append(f"too large: {name}")
                continue
            try:
                raw = zf.read(info)
            except Exception as exc:  # noqa: BLE001
                summary["errors"].append(f"{name}: {exc}")
                continue
            try:
                _restore_member(name, raw, vault_root, summary)
            except Exception as exc:  # noqa: BLE001
                summary["errors"].append(f"{name}: {exc}")
    return summary


def _restore_member(name: str, raw: bytes, vault_root: Path, summary: dict[str, Any]) -> None:
    if name in {"README.txt", "README.md"}:
        return
    if name == "memory.json":
        summary["memory"] += _restore_memory(raw)
        return
    if name == "config.yaml":
        summary["config"] = _restore_config(raw)
        return
    if name.startswith("library/") and name.count("/") == 1:
        stem = Path(name).stem
        if not SAFE_ID.match(stem) or not name.endswith(".json"):
            summary["skipped"] += 1
            return
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            summary["skipped"] += 1
            return
        data["id"] = stem
        save_chat(stem, data)
        summary["chats"] += 1
        return
    if name.startswith("vault/"):
        rel = name[len("vault/") :]
        path = _vault_dest(vault_root, rel)
        if path is None:
            summary["skipped"] += 1
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        summary["vault"] += 1
        return
    summary["skipped"] += 1


def _vault_dest(root: Path, rel: str) -> Path | None:
    rel = _safe_name(rel) or ""
    if not rel:
        return None
    suffix = Path(rel).suffix.lower()
    if suffix not in NOTE_SUFFIX:
        return None
    if any(part in SKIP_DIR for part in Path(rel).parts):
        return None
    dest = (root / rel).resolve()
    try:
        dest.relative_to(root)
    except ValueError:
        return None
    return dest


def _restore_memory(raw: bytes) -> int:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 0
    facts = data.get("facts") if isinstance(data, dict) else None
    if not isinstance(facts, list):
        return 0
    added = 0
    for item in facts:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        kind = str(item.get("kind") or "note")
        source = str(item.get("source") or "pack")
        if remember(text, kind=kind, source=source):
            added += 1
    return added


def _restore_config(raw: bytes) -> str:
    dest = xdg_config_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        alt = dest.with_name("config.from-pack.yaml")
        alt.write_bytes(raw)
        return str(alt)
    dest.write_bytes(raw)
    return str(dest)
