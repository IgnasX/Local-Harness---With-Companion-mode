"""Run fixture tasks and score them."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness import yaml
from harness.config import Config
from harness.loop import Agent, RunResult


@dataclass
class CaseResult:
    name: str
    ok: bool
    run: RunResult | None
    checks: dict[str, bool] = field(default_factory=dict)
    error: str = ""


def load_cases(path: Path) -> list[dict[str, Any]]:
    if path.is_dir():
        files = sorted(path.glob("*.yaml")) + sorted(path.glob("*.yml"))
        cases: list[dict[str, Any]] = []
        for f in files:
            cases.extend(load_cases(f))
        return cases
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and "cases" in data:
        return list(data["cases"])
    if isinstance(data, dict):
        return [data]
    raise ValueError(f"unrecognized eval file: {path}")


def _check_files(workspace: Path, expected: dict[str, str]) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for rel, body in expected.items():
        path = workspace / rel
        key = f"file:{rel}"
        if not path.is_file():
            out[key] = False
            continue
        got = path.read_text(encoding="utf-8", errors="replace")
        out[key] = body.strip() in got or got.strip() == body.strip()
    return out


def run_case(cfg: Config, case: dict[str, Any], workspace: Path, agent: Agent | None = None) -> CaseResult:
    name = str(case.get("name") or "unnamed")
    prompt = str(case.get("prompt") or "")
    if not prompt:
        return CaseResult(name=name, ok=False, run=None, error="missing prompt")
    workspace.mkdir(parents=True, exist_ok=True)
    setup = case.get("setup") or {}
    for rel, body in (setup.get("files") or {}).items():
        p = workspace / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(body), encoding="utf-8")

    case_cfg = Config(**{**cfg.to_dict(), "workspace": str(workspace)})
    runner = agent or Agent(case_cfg)
    runner.workspace = workspace
    runner.cfg = case_cfg
    result = runner.run(prompt)

    expect = case.get("expect") or {}
    checks: dict[str, bool] = {}
    if expect.get("done", True):
        checks["done"] = result.ok
    if "summary_contains" in expect:
        needle = str(expect["summary_contains"]).lower()
        checks["summary"] = needle in (result.summary or "").lower()
    if "files" in expect:
        checks.update(_check_files(workspace, expect["files"]))
    if "min_steps" in expect:
        checks["min_steps"] = len(result.steps) >= int(expect["min_steps"])

    ok = result.ok and all(checks.values()) if checks else result.ok
    return CaseResult(name=name, ok=ok, run=result, checks=checks, error=result.error)


def render_report(results: list[CaseResult]) -> str:
    lines = ["# harness eval", ""]
    passed = sum(1 for r in results if r.ok)
    lines.append(f"{passed}/{len(results)} passed")
    lines.append("")
    for r in results:
        mark = "PASS" if r.ok else "FAIL"
        lines.append(f"- {mark}  {r.name}")
        for k, v in r.checks.items():
            lines.append(f"    {k}: {'ok' if v else 'miss'}")
        if r.error:
            lines.append(f"    error: {r.error}")
    return "\n".join(lines) + "\n"
