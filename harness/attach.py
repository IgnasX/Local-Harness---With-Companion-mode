"""Prepare images and PDFs for local vision / text models."""

from __future__ import annotations

import base64
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

MAX_FILES = 6
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_PDF_PAGES = 4
MAX_PDF_CHARS = 12000
MAX_VIDEO_BYTES = 40 * 1024 * 1024
MAX_VIDEO_FRAMES = 8
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v", ".ogv"}

IMAGE_MAGIC = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"RIFF", "image/webp"),
)


class AttachError(ValueError):
    pass


def sniff_image(raw: bytes) -> str | None:
    for magic, mime in IMAGE_MAGIC:
        if raw.startswith(magic):
            if mime == "image/webp" and raw[8:12] != b"WEBP":
                return None
            return mime
    return None


def sniff_video(raw: bytes) -> str | None:
    if len(raw) >= 12 and raw[4:8] == b"ftyp":
        brand = raw[8:12]
        if brand.startswith(b"qt"):
            return "video/quicktime"
        return "video/mp4"
    if raw.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if raw.startswith(b"RIFF") and len(raw) >= 12 and raw[8:12] == b"AVI ":
        return "video/x-msvideo"
    return None


def _b64(data: str) -> bytes:
    try:
        return base64.b64decode(data, validate=False)
    except Exception as exc:
        raise AttachError("invalid base64") from exc


def process_image(name: str, raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_IMAGE_BYTES:
        raise AttachError(f"{name}: image larger than 8 MB")
    mime = sniff_image(raw)
    if not mime:
        raise AttachError(f"{name}: not a JPEG, PNG, GIF, or WebP image")
    return {
        "name": name,
        "kind": "image",
        "text": "",
        "images": [{"mime": mime, "data": base64.b64encode(raw).decode("ascii")}],
    }


def process_pdf(name: str, raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_PDF_BYTES:
        raise AttachError(f"{name}: PDF larger than 25 MB")
    if not raw.startswith(b"%PDF"):
        raise AttachError(f"{name}: not a PDF")
    text = ""
    images: list[dict[str, str]] = []
    with tempfile.TemporaryDirectory(prefix="lt-pdf-") as tmp:
        root = Path(tmp)
        pdf = root / "in.pdf"
        pdf.write_bytes(raw)
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            try:
                out = subprocess.check_output(
                    [pdftotext, "-layout", "-f", "1", "-l", "8", str(pdf), "-"],
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
                text = out.decode("utf-8", errors="replace").strip()[:MAX_PDF_CHARS]
            except (OSError, subprocess.SubprocessError):
                text = ""
        pdftoppm = shutil.which("pdftoppm")
        if pdftoppm:
            try:
                subprocess.run(
                    [
                        pdftoppm,
                        "-jpeg",
                        "-r",
                        "110",
                        "-f",
                        "1",
                        "-l",
                        str(MAX_PDF_PAGES),
                        str(pdf),
                        str(root / "page"),
                    ],
                    check=True,
                    timeout=45,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                for page in sorted(root.glob("page*.jpg")):
                    blob = page.read_bytes()
                    images.append(
                        {"mime": "image/jpeg", "data": base64.b64encode(blob).decode("ascii")}
                    )
            except (OSError, subprocess.SubprocessError):
                pass
    if not text and not images:
        raise AttachError(
            f"{name}: could not read PDF. Install poppler-utils (pdftotext/pdftoppm)."
        )
    return {"name": name, "kind": "pdf", "text": text, "images": images}


def _video_duration(path: Path) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    try:
        out = subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        return float((out.decode("utf-8", errors="replace") or "0").strip() or 0)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0.0


def process_video(name: str, raw: bytes) -> dict[str, Any]:
    """Pull stills so a vision model can see a clip. Local APIs take images, not mp4."""
    if len(raw) > MAX_VIDEO_BYTES:
        raise AttachError(f"{name}: video larger than 40 MB")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AttachError(f"{name}: video needs ffmpeg on PATH to pull frames for a vision model")
    images: list[dict[str, str]] = []
    duration = 0.0
    with tempfile.TemporaryDirectory(prefix="lt-vid-") as tmp:
        root = Path(tmp)
        src = root / "in.bin"
        src.write_bytes(raw)
        duration = _video_duration(src)
        n = 1 if duration <= 0 else min(MAX_VIDEO_FRAMES, max(2, int(duration) + 1))
        stamps = [0.0] if n == 1 else [duration * (i + 0.5) / n for i in range(n)]
        for i, stamp in enumerate(stamps):
            dest = root / f"frame{i:02d}.jpg"
            try:
                subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-ss",
                        f"{max(stamp, 0):.3f}",
                        "-i",
                        str(src),
                        "-frames:v",
                        "1",
                        "-q:v",
                        "5",
                        "-vf",
                        "scale='min(768,iw)':-2",
                        str(dest),
                    ],
                    check=True,
                    timeout=45,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if dest.is_file() and dest.stat().st_size:
                blob = dest.read_bytes()
                images.append(
                    {"mime": "image/jpeg", "data": base64.b64encode(blob).decode("ascii")}
                )
    if not images:
        raise AttachError(f"{name}: could not pull frames from video (ffmpeg failed)")
    secs = f"{duration:.1f}s" if duration else "clip"
    text = (
        f"Attached video `{name}` ({secs}, {len(images)} stills in time order). "
        "Look across the frames and say what happens."
    )
    return {"name": name, "kind": "video", "text": text, "images": images}


INBOX = "inbox"


def _safe_file_name(name: str, mime: str = "") -> str:
    raw = Path(name or "file").name
    stem = re.sub(r"[^\w.\-]+", "_", raw).strip("._") or "file"
    stem = stem[:80]
    if "." not in stem:
        ext = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/gif": ".gif",
            "image/webp": ".webp",
            "application/pdf": ".pdf",
            "video/mp4": ".mp4",
            "video/webm": ".webm",
            "video/quicktime": ".mov",
        }.get((mime or "").lower(), "")
        stem += ext
    return stem


def stage_attachments(workspace: Path, attachments: list[Any]) -> list[str]:
    """Write this-turn attachments into workspace/inbox/ so tools can read them."""
    if not attachments:
        return []
    root = Path(workspace).expanduser().resolve() / INBOX
    root.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    for i, att in enumerate(attachments):
        if not isinstance(att, dict):
            continue
        name = _safe_file_name(str(att.get("name") or f"file-{i}"), str(att.get("mime") or ""))
        dest = root / name
        if att.get("kind") == "video" and dest.suffix.lower() in VIDEO_EXTS:
            dest = dest.with_name(dest.stem + "-frame.jpg")
        if dest.exists():
            dest = root / f"{dest.stem}-{i}{dest.suffix}"
        written = False
        for img in att.get("images") or []:
            if not isinstance(img, dict):
                continue
            data = str(img.get("data") or "")
            if not data:
                continue
            try:
                dest.write_bytes(base64.b64decode(data, validate=False))
            except Exception:
                continue
            written = True
            break
        if not written:
            text = att.get("text")
            if text:
                if dest.suffix.lower() not in {".txt", ".md"}:
                    dest = dest.with_suffix(".txt")
                dest.write_text(str(text), encoding="utf-8")
                written = True
        if written:
            saved.append(f"{INBOX}/{dest.name}")
    return saved


def openai_parts(attachments: list[Any]) -> list[dict[str, Any]]:
    """Vision/text parts for the last user message."""
    parts: list[dict[str, Any]] = []
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        name = str(att.get("name") or "file")
        text = str(att.get("text") or "").strip()
        kind = str(att.get("kind") or "")
        if text:
            blob = text if kind == "video" else f"Attached file `{name}`:\n{text}"
            parts.append({"type": "text", "text": blob})
        elif kind == "pdf":
            parts.append({"type": "text", "text": f"Attached PDF `{name}` (no extractable text)."})
        elif kind == "video":
            n = len(att.get("images") or [])
            parts.append(
                {"type": "text", "text": f"Attached video `{name}` ({n} stills in time order)."}
            )
        for img in att.get("images") or []:
            if not isinstance(img, dict):
                continue
            data = str(img.get("data") or "")
            mime = str(img.get("mime") or "image/jpeg")
            if data:
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{data}"},
                    }
                )
    return parts


def attachment_brief(attachments: list[Any], staged: list[str] | None = None) -> str:
    """Tell the model the files are in this turn — do not hunt the vault."""
    if not attachments:
        return ""
    names = []
    kinds = []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        names.append(str(att.get("name") or "file"))
        kind = str(att.get("kind") or "")
        if kind == "video":
            kinds.append("video")
        elif att.get("images"):
            kinds.append("image")
        elif kind == "pdf" or att.get("text"):
            kinds.append("document")
    if not names:
        return ""
    lines = [
        "The user attached file(s) in THIS chat turn. They are not vault notes.",
        "Do not glob, grep, or ls the workspace looking for a screenshot.",
        "Look at the attached image, video stills, or document in this message.",
        "Files: " + ", ".join(names) + f" ({', '.join(kinds) or 'file'}).",
    ]
    if staged:
        lines.append("Also saved under the workspace at: " + ", ".join(staged))
        lines.append("Only read those paths if you need the bytes; do not search elsewhere.")
    return "\n".join(lines)


def process_upload(name: str, mime: str, data_b64: str) -> dict[str, Any]:
    raw = _b64(data_b64)
    if not raw:
        raise AttachError(f"{name}: empty file")
    lowered = (name or "").lower()
    kind = (mime or "").lower()
    if kind == "application/pdf" or lowered.endswith(".pdf") or raw.startswith(b"%PDF"):
        return process_pdf(name or "file.pdf", raw)
    if kind.startswith("image/") or sniff_image(raw):
        return process_image(name or "image", raw)
    if kind.startswith("video/") or sniff_video(raw) or Path(lowered).suffix in VIDEO_EXTS:
        return process_video(name or "clip.mp4", raw)
    raise AttachError(f"{name}: attach JPEG, PNG, GIF, WebP, PDF, or a video (mp4/webm/mov)")
