# Linux Traveller

A portable agent loop for **local** OpenAI-compatible models.

Point it at LM Studio, Lemonade, Ollama, llama.cpp, or vLLM. It gives the model a workspace, a small tool set, a parser that tolerates messy output, and deny-first bash. Copy the folder to another machine, run `init`, keep working.

Designed to run on:

| Machine | Typical hardware | Profile |
|---|---|---|
| This laptop | 8 GB RAM, iGPU, 1–3B GGUF | `tiny` |
| Mid box | 16 GB+ RAM or 8 GB+ VRAM | `medium` |
| Main box | 32 GB VRAM, 64 GB DDR5 | `large` |

`init` measures RAM/VRAM and picks the profile. Override with `--profile` or `HARNESS_PROFILE`.

## Install

Needs Python 3.11+. No third-party packages.

```bash
cd local-harness
python3 -m harness status
```

Optional, if you want the `harness` command on PATH:

```bash
pip install -e .
```

## On each machine

1. Start a local server (LM Studio Developer server, Lemonade, `ollama serve`, llama.cpp, vLLM).
2. Load a model.
3. Probe and write config:

```bash
python3 -m harness init
python3 -m harness status
```

Config lives in `~/.config/local-harness/config.yaml` (per machine) and optionally `./harness.yaml` (travels with a project). Env vars win: `HARNESS_ENDPOINT`, `HARNESS_MODEL`, `HARNESS_WORKSPACE`, `HARNESS_PROFILE`.

## Use

```bash
python3 -m harness run "create hello.txt containing hello"
python3 -m harness chat         # plain line mode
python3 -m harness tui          # full-screen CLI (mouse HUD)
./bin/traveller-tui
python3 -m harness web          # browser UI at http://127.0.0.1:17411
python3 -m harness eval evals/
```

`web` is a local ChatGPT-style page. It talks only to the model server on this machine. Check **Agent (tools)** if you want file/bash actions from the same conversation.

## Obsidian

A Linux AppImage lives in `~/Applications/Obsidian-1.13.7.AppImage`. The bundled vault is `vault/` and ships a **Linux Traveller** plugin.

```bash
python3 -m harness web          # leave this running
./bin/obsidian-vault            # opens the vault
```

In Obsidian: click the CPU icon, or command palette → **Open Linux Traveller**. The open note is sent as context. Enable **Agent (edit vault)** to let the model write markdown in `vault/`. If community plugins are restricted on first launch, turn them on and enable **Linux Traveller**.

Useful flags:

```
--workspace DIR     sandbox root for files/bash (default: cwd)
--model ID          override the served model name
--endpoint URL      e.g. http://127.0.0.1:1234/v1
--profile tiny|medium|large
--allow-net         permit curl/wget/ssh in bash
--ask               confirm each bash call
```

Default local URLs:

- LM Studio `http://127.0.0.1:1234/v1`
- Lemonade `http://127.0.0.1:13305/api/v1`
- Ollama `http://127.0.0.1:11434/v1`
- llama.cpp `http://127.0.0.1:8080/v1`
- vLLM `http://127.0.0.1:8000/v1`

If several servers are up, `init` prefers LM Studio. Pin Lemonade with:

```bash
python3 -m harness init --provider lemonade
```

## What changes across profiles

| | tiny | medium | large |
|---|---|---|---|
| Tools | read, write, bash, done | + edit, glob, grep, ls | same as medium |
| Prompt | ~200 tokens, line protocol | mixed | native function calling |
| Steps | 8 | 16 | 32 |
| Completion | 512 tokens | 4096 | 8192 |

The parser always accepts native `tool_calls`, `call:` lines, XML `<tool>`, and fenced tool blocks. Small models that ignore JSON schemas still work.

Runs are logged as JSONL under `~/.local/share/local-harness/runs/`.

## Tests (no model required)

```bash
python3 -m unittest discover -s tests -v
```

Live evals need a server: `python3 -m harness eval evals/`.

## Moving it

Copy or git-clone `local-harness` onto the other machine. Do not copy `~/.config/local-harness/` unless you want the old endpoint. Run `init` there so profile, VRAM, and model id match that box.

To take **chats, memory, and vault notes** with you, click **Pack** in the HUD (or `python3 -m harness pack`). On the other box click **Unpack** or:

```bash
python3 -m harness unpack ~/Downloads/linux-traveller-….zip
python3 -m harness init
python3 -m harness web
```

Desktop launcher (double-click / app menu):

```bash
./bin/install-launcher
# or run directly:
./bin/traveller
```

`linux-traveller.desktop` in this folder also works in Nautilus after **Allow Launching**.
