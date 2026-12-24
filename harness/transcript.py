"""JSONL run logs under XDG data (or ./ .runs if HARNESS_RUNS is set)."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.config import xdg_data_dir


def runs_dir() -> Path:
    override = __import__("os").environ.get("HARNESS_RUNS")
    path = Path(override) if override else xdg_data_dir() / "runs"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Transcript:
    run_id: str
    path: Path

    def write(self, event: str, **fields: Any) -> None:
        row = {"ts": time.time(), "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")


def start(task: str, meta: dict[str, Any]) -> Transcript:
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    path = runs_dir() / f"{run_id}.jsonl"
    tr = Transcript(run_id=run_id, path=path)
    tr.write("start", task=task, **meta)
    return tr
