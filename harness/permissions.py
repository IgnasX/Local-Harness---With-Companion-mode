"""Deny-first workspace and bash policy."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path

NET_BINS = re.compile(
    r"(^|[;&|]\s*)(curl|wget|nc|ncat|netcat|ssh|scp|sftp|ftp|telnet|nmap)\b",
    re.IGNORECASE,
)
DANGEROUS = re.compile(
    r"("
    r"\brm\s+(?:-[^\s]+\s+)*(?:/|~|/home|/etc|/usr|/var|/boot)(?:\s|/|$)"
    r"|\bmkfs\b"
    r"|\bdd\b.*\bof=/dev"
    r"|\bshutdown\b|\breboot\b"
    r"|\bsudo\b"
    r"|\bchmod\s+777\b"
    r"|:\(\)\s*\{"
    r")",
    re.IGNORECASE,
)


class PermissionError_(RuntimeError):
    pass


def resolve_in_workspace(workspace: Path, raw: str) -> Path:
    if not raw or not str(raw).strip():
        raise PermissionError_("empty path")
    raw = str(raw).strip()
    workspace = workspace.resolve()
    if raw.startswith("~"):
        expanded = os.path.expanduser(raw)
        path = Path(expanded)
        if path.is_absolute() and expanded != raw:
            try:
                path.resolve().relative_to(workspace)
            except ValueError as exc:
                raise PermissionError_(
                    f"path escapes workspace: {raw}. Stay under {workspace}. "
                    "If the file is not in this workspace, call done and say so."
                ) from exc
        else:
            # Literal "~" folder name, or expanduser left it relative.
            path = workspace / raw.lstrip("/")
    else:
        path = Path(raw)
        if not path.is_absolute():
            path = workspace / path
    path = path.resolve()
    try:
        path.relative_to(workspace)
    except ValueError as exc:
        raise PermissionError_(
            f"path escapes workspace: {raw}. Stay under {workspace}. "
            "If the file is not in this workspace, call done and say so."
        ) from exc
    return path


_SPLIT_OPS = re.compile(r"(?:&&|\|\||[;|\n])")
_REDIR = re.compile(r"""(?:^|[\s])\d?(?:>>?|<<?)\s*(?P<t>'[^']*'|"[^"]*"|\S+)""")
_WORD = re.compile(r"""'(?:[^']*)'|"(?:[^"]*)"|[^\s;|&<>]+""")
_BIN_PREFIXES = ("/bin/", "/usr/bin/", "/usr/local/bin/", "/sbin/", "/usr/sbin/")
_BIN_EXACT = {"/bin/sh", "/bin/bash", "/usr/bin/env", "/bin/true", "/bin/false"}
_DEV_OK = {
    "/dev/null",
    "/dev/stdin",
    "/dev/stdout",
    "/dev/stderr",
    "/dev/zero",
    "/dev/urandom",
    "/dev/tty",
}


def _unwrap_token(tok: str) -> str:
    tok = tok.strip()
    if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in {'"', "'"}:
        return tok[1:-1]
    return tok


def _looks_fs_path(tok: str) -> bool:
    return tok.startswith("/") or tok.startswith("~") or tok == ".." or tok.startswith("../")


def _is_allowed_bin(tok: str) -> bool:
    return tok in _BIN_EXACT or tok.startswith(_BIN_PREFIXES)


def _is_allowed_dev(tok: str) -> bool:
    base = tok.rstrip("/")
    return base in _DEV_OK or base.startswith("/dev/fd/")


def bash_head(command: str) -> str:
    """First real argv of a shell command (skips VAR=value prefixes)."""
    cmd = command.strip()
    if not cmd:
        return ""
    segment = _SPLIT_OPS.split(cmd, maxsplit=1)[0]
    segment = _REDIR.sub(" ", segment)
    words = [_unwrap_token(m.group(0)) for m in _WORD.finditer(segment)]
    i = 0
    while i < len(words) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i]):
        i += 1
    if i >= len(words):
        return ""
    head = words[i]
    if "/" in head:
        head = head.rsplit("/", 1)[-1]
    return head.lower()


def iter_bash_fs_paths(command: str) -> list[str]:
    """Absolute, home, or parent path operands in a shell command."""
    paths: list[str] = []
    for match in _REDIR.finditer(command):
        target = _unwrap_token(match.group("t"))
        if _looks_fs_path(target):
            paths.append(target)
    body = _REDIR.sub(" ", command)
    for segment in _SPLIT_OPS.split(body):
        words = [_unwrap_token(m.group(0)) for m in _WORD.finditer(segment)]
        i = 0
        while i < len(words) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i]):
            i += 1
        if i >= len(words):
            continue
        argv0 = words[i]
        if _looks_fs_path(argv0) and not _is_allowed_bin(argv0):
            paths.append(argv0)
        for word in words[i + 1 :]:
            if word.startswith("-") and "=" in word:
                rhs = _unwrap_token(word.split("=", 1)[1])
                if _looks_fs_path(rhs):
                    paths.append(rhs)
                continue
            if word.startswith("-"):
                continue
            if _looks_fs_path(word):
                paths.append(word)
    return paths


def check_bash(
    command: str,
    *,
    allow_net: bool,
    workspace: Path | None = None,
) -> None:
    cmd = command.strip()
    if not cmd:
        raise PermissionError_("empty command")
    if DANGEROUS.search(cmd):
        raise PermissionError_(f"blocked dangerous command: {cmd[:120]}")
    if not allow_net and NET_BINS.search(cmd):
        raise PermissionError_(
            f"network commands blocked (pass --allow-net to enable): {cmd[:120]}"
        )
    if workspace is None:
        return
    ws = Path(workspace).resolve()
    for raw in iter_bash_fs_paths(cmd):
        if _is_allowed_dev(raw):
            continue
        try:
            resolve_in_workspace(ws, raw)
        except PermissionError_ as exc:
            raise PermissionError_(
                f"bash path escapes workspace: {raw}. cwd is {ws}. "
                "If the file is not in this workspace, call done and say so."
            ) from exc


def confirm_bash(
    command: str,
    enabled: bool,
    asker: Callable[[str], bool] | None = None,
) -> bool:
    if not enabled:
        return True
    if asker is not None:
        try:
            return bool(asker(command))
        except Exception:
            return False
    try:
        answer = input(f"run bash? {command}\n[y/N] ").strip().lower()
    except EOFError:
        return False
    return answer in {"y", "yes"}


_BASH_ENV_KEEP = {
    "PATH",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    "TZ",
    "TMPDIR",
    "TEMP",
    "TMP",
}


def env_for_bash(workspace: Path) -> dict[str, str]:
    """Minimal env: no API keys, and HOME is the workspace so `~` cannot escape."""
    env = {k: v for k, v in os.environ.items() if k in _BASH_ENV_KEEP}
    if "PATH" not in env:
        env["PATH"] = "/usr/bin:/bin"
    env["PWD"] = str(workspace)
    env["HOME"] = str(workspace)
    return env
