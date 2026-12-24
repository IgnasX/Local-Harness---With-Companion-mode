"""CLI: init, status, run, chat, eval."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from harness import __version__
from harness.config import DEFAULT_ENDPOINTS, PROVIDERS, Config, load, save, xdg_config_path
from harness.eval import load_cases, render_report, run_case
from harness.hardware import detect
from harness.loop import Agent
from harness.probe import best, lms_bin, pick_model, probe_all
from harness.transcript import start


def _print(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def cmd_init(args: argparse.Namespace) -> int:
    hw = detect()
    profile = args.profile or hw.profile
    _print(f"hardware: {hw.ram_gb:.1f} GB RAM, {hw.vram_gb:.1f} GB VRAM ({hw.gpu_name or 'none'}) → profile {profile}")
    results = probe_all()
    for r in results:
        state = "up" if r.ok else "down"
        models = f"  models={', '.join(r.models)}" if r.models else ""
        _print(f"  {r.provider:10} {r.endpoint:32} {state}{models}")
    hit = best(results, preferred=getattr(args, "provider", "") or "")
    path = Path(args.config).expanduser() if args.config else xdg_config_path()
    cfg = Config()
    if path.is_file():
        try:
            cfg = load(path)
        except Exception:
            cfg = Config()
    cfg = cfg.apply_profile(profile)
    if hit:
        cfg.endpoint = hit.endpoint
        cfg.provider = hit.provider
        keep = args.model or ""
        if not keep and cfg.model in (hit.models or []):
            keep = cfg.model
        cfg.model = pick_model(hit.models, keep)
        _print(f"using {cfg.provider} at {cfg.endpoint} model={cfg.model or '(none listed)'}")
    else:
        if args.model:
            cfg.model = args.model
        wanted = getattr(args, "provider", None)
        if wanted:
            cfg.provider = wanted
            cfg.endpoint = dict(DEFAULT_ENDPOINTS).get(wanted, cfg.endpoint)
        _print("no local server answered.")
        _print("start one, then re-run init:")
        _print("  LM Studio → Developer → Start server  (http://127.0.0.1:1234/v1)")
        _print("  lemonade-server                       (http://127.0.0.1:13305/api/v1)")
        _print("  ollama serve                          (http://127.0.0.1:11434/v1)")
        lms = lms_bin()
        if lms:
            _print(f"  lms CLI: {lms}")
    if args.workspace:
        cfg.workspace = args.workspace
    saved = save(cfg, path)
    _print(f"wrote {saved}")
    return 0 if hit else 1


def cmd_status(args: argparse.Namespace) -> int:
    hw = detect()
    cfg = load(Path(args.config) if args.config else None)
    _print(f"Linux Traveller {__version__}")
    _print(f"profile   {hw.profile}  (ram={hw.ram_gb:.1f}G vram={hw.vram_gb:.1f}G gpu={hw.gpu_name})")
    if cfg.profile != hw.profile:
        _print(f"note      config profile={cfg.profile}; this machine looks {hw.profile}. re-run `python3 -m harness init`")
    _print(f"config    endpoint={cfg.endpoint}")
    _print(f"          model={cfg.model or '(unset)'}  protocol={cfg.protocol}  max_steps={cfg.max_steps}")
    _print(f"          tools={', '.join(cfg.tools)}")
    _print(f"          workspace={Path(cfg.workspace).resolve()}")
    results = probe_all()
    live = [r for r in results if r.ok]
    if not live:
        _print("server    down  (no OpenAI-compatible endpoint on 1234/13305/11434/8080/8000)")
        return 1
    for r in live:
        _print(f"server    {r.provider} {r.endpoint}  models={r.models or ['(none)']}")
    return 0


def _agent(args: argparse.Namespace) -> Agent:
    cfg = load(Path(args.config) if getattr(args, "config", None) else None)
    if getattr(args, "model", None):
        cfg.model = args.model
    if getattr(args, "endpoint", None):
        cfg.endpoint = args.endpoint
    if getattr(args, "workspace", None):
        cfg.workspace = args.workspace
    if getattr(args, "profile", None):
        cfg = cfg.apply_profile(args.profile)
    if getattr(args, "allow_net", False):
        cfg.allow_net = True
    if getattr(args, "ask", False):
        cfg.ask_bash = True
    if not cfg.model:
        hit = best()
        if hit:
            cfg.endpoint = hit.endpoint
            cfg.provider = hit.provider
            cfg.model = pick_model(hit.models)
    if not cfg.model:
        raise SystemExit("no model set. run `python3 -m harness init` with a server up, or pass --model")
    tr = start(
        getattr(args, "task_text", "") or "chat",
        {
            "model": cfg.model,
            "endpoint": cfg.endpoint,
            "profile": cfg.profile,
            "workspace": str(Path(cfg.workspace).resolve()),
        },
    )
    _print(f"run {tr.run_id}  {cfg.profile}  {cfg.model}  {cfg.endpoint}")
    return Agent(cfg, printer=_print, transcript=tr)


def read_task(task_parts: list[str] | str, *, stdin=sys.stdin) -> str:
    """Never block on a TTY waiting for a task that was never typed."""
    if isinstance(task_parts, str):
        parts = [task_parts] if task_parts.strip() else []
    else:
        parts = [p for p in (task_parts or []) if p]
    if parts:
        return " ".join(parts).strip()
    if stdin is not None and not stdin.isatty():
        return (stdin.read() or "").strip()
    return ""


def cmd_run(args: argparse.Namespace) -> int:
    task = read_task(getattr(args, "task", None))
    if not task:
        _print('Nothing to do — pass a task, or use chat.')
        _print('  python3 -m harness run "create hello.txt containing hello"')
        _print("  python3 -m harness chat")
        return 2
    args.task_text = task
    agent = _agent(args)
    result = agent.run(task)
    if result.ok:
        _print(f"done: {result.summary}")
        return 0
    _print(f"failed: {result.error or result.summary}")
    return 1


def cmd_chat(args: argparse.Namespace) -> int:
    agent = _agent(args)
    _print("chat. empty line or Ctrl-D to quit.")
    while True:
        try:
            line = input("> ")
        except (EOFError, KeyboardInterrupt):
            _print("")
            return 0
        if not line.strip():
            return 0
        result = agent.run(line.strip())
        if result.ok:
            _print(result.summary)
        else:
            _print(result.error or result.summary or "stopped")
    return 0


def cmd_tui(args: argparse.Namespace) -> int:
    if not sys.stdout.isatty() or not sys.stdin.isatty():
        _print("Traveller TUI needs a real terminal. Try: python3 -m harness tui")
        return 2
    from harness.config import load
    from harness.tui import run_tui

    cfg = load(Path(args.config) if getattr(args, "config", None) else None)
    if getattr(args, "model", None):
        cfg.model = args.model
    if getattr(args, "endpoint", None):
        cfg.endpoint = args.endpoint
    if getattr(args, "workspace", None):
        cfg.workspace = args.workspace
    if getattr(args, "profile", None):
        cfg = cfg.apply_profile(args.profile)
    return run_tui(cfg)


def cmd_eval(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if not path.exists():
        _print(f"no such eval path: {path}")
        return 2
    cfg = load(Path(args.config) if args.config else None)
    if args.model:
        cfg.model = args.model
    if not cfg.model:
        hit = best()
        if hit:
            cfg.endpoint = hit.endpoint
            cfg.model = pick_model(hit.models)
    cases = load_cases(path)
    if not cases:
        _print("no cases found")
        return 2
    results = []
    root = Path(args.workspace).resolve() if args.workspace else Path.cwd() / ".eval-work"
    for i, case in enumerate(cases):
        ws = root / f"case-{i}-{case.get('name', 'x')}"
        _print(f"eval {case.get('name')} → {ws}")
        results.append(run_case(cfg, case, ws))
    report = render_report(results)
    _print(report.rstrip())
    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
    return 0 if all(r.ok for r in results) else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="harness",
        description="Linux Traveller — portable agent harness for local models (LM Studio, Lemonade, Ollama, llama.cpp, vLLM).",
    )
    p.add_argument("--version", action="version", version=f"Linux Traveller {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp: argparse.ArgumentParser, *, task: bool = False) -> None:
        sp.add_argument("--config", help="path to harness.yaml")
        sp.add_argument("--model", help="override model id")
        sp.add_argument("--endpoint", help="override API base, e.g. http://127.0.0.1:1234/v1")
        sp.add_argument("--workspace", help="file/bash sandbox root")
        sp.add_argument("--profile", choices=["tiny", "medium", "large"])
        sp.add_argument("--allow-net", action="store_true")
        sp.add_argument("--ask", action="store_true", help="confirm each bash call")
        if task:
            sp.add_argument("task", nargs="*", help="task text (quotes optional)")

    init = sub.add_parser("init", help="probe this machine and write config")
    init.add_argument("--config", help="where to write config (default: XDG)")
    init.add_argument("--model")
    init.add_argument("--workspace")
    init.add_argument("--profile", choices=["tiny", "medium", "large"])
    init.add_argument("--provider", choices=list(PROVIDERS), help="prefer this local server when several are up")
    init.set_defaults(func=cmd_init)

    st = sub.add_parser("status", help="hardware + server + config")
    st.add_argument("--config")
    st.set_defaults(func=cmd_status)

    run = sub.add_parser("run", help="one-shot task")
    common(run, task=True)
    run.set_defaults(func=cmd_run)

    chat = sub.add_parser("chat", help="interactive tasks (plain line mode)")
    common(chat)
    chat.set_defaults(func=cmd_chat)

    tui = sub.add_parser("tui", help="full-screen Traveller CLI (mouse HUD)")
    common(tui)
    tui.set_defaults(func=cmd_tui)

    ev = sub.add_parser("eval", help="run fixture tasks")
    ev.add_argument("path", nargs="?", default="evals")
    ev.add_argument("--config")
    ev.add_argument("--model")
    ev.add_argument("--workspace")
    ev.add_argument("--out", help="write report markdown")
    ev.set_defaults(func=cmd_eval)

    web = sub.add_parser("web", help="open a local browser chat UI")
    web.add_argument("--config")
    web.add_argument("--model")
    web.add_argument("--endpoint")
    web.add_argument("--workspace")
    web.add_argument("--profile", choices=["tiny", "medium", "large"])
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=None, help="HUD port (default 17411; hops if busy unless set)")
    web.add_argument("--open", action="store_true", help="open the local browser")
    web.set_defaults(func=_cmd_web)

    pk = sub.add_parser("pack", help="zip library, memory, config, and vault notes for a USB copy")
    pk.add_argument("dest", nargs="?", help="zip path (default: ~/Downloads/linux-traveller-....zip)")
    pk.add_argument("--config")
    pk.set_defaults(func=cmd_pack)

    un = sub.add_parser("unpack", help="restore a Traveller pack zip onto this machine")
    un.add_argument("src", help="path to linux-traveller-*.zip")
    un.add_argument("--config")
    un.set_defaults(func=cmd_unpack)

    return p


def cmd_pack(args: argparse.Namespace) -> int:
    from harness.config import load
    from harness.pack import build_pack

    cfg = load(Path(args.config) if getattr(args, "config", None) else None)
    dest = Path(args.dest).expanduser() if args.dest else None
    path = build_pack(str(cfg.workspace), dest)
    _print(str(path))
    return 0


def cmd_unpack(args: argparse.Namespace) -> int:
    from harness.config import load
    from harness.pack import PackError, unpack_pack

    cfg = load(Path(args.config) if getattr(args, "config", None) else None)
    src = Path(args.src).expanduser()
    try:
        summary = unpack_pack(src, str(cfg.workspace))
    except PackError as exc:
        raise SystemExit(str(exc)) from exc
    _print(
        "unpacked "
        f"chats={summary['chats']} memory={summary['memory']} "
        f"vault={summary['vault']} config={summary['config'] or '(none)'} "
        f"skipped={summary['skipped']}"
    )
    for err in summary.get("errors") or []:
        _print(f"  {err}")
    _print("run python3 -m harness init if this is a new machine")
    return 0 if not summary.get("errors") else 1


def _cmd_web(args: argparse.Namespace) -> int:
    from harness.web import cmd_web

    return cmd_web(args)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
