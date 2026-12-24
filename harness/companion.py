"""Nico — snarky leather-jacket cat companion for the local HUD."""

from __future__ import annotations

import re
from typing import Any

NAME = "NICO"
TITLE = "alley philosopher"
IDLE_VIDEO = "/companion/idle.mp4"
PORTRAIT_DIR = "/companion/moods"

# Identity freeze for portraits: orange tabby, black leather jacket, tinted
# shades with silver frames, gold hoop on the viewer's right, cigarette on
# the viewer's left, 16-bit SNES bust on flat #2d1b4e.
MOODS: list[dict[str, str]] = [
    {"id": "idle", "label": "Idle", "blurb": "default cool smirk"},
    {"id": "smirk", "label": "Smirk", "blurb": "wider crooked grin"},
    {"id": "laugh", "label": "Laugh", "blurb": "head tipped, cackling"},
    {"id": "wink", "label": "Wink", "blurb": "one eye shut, still cool"},
    {"id": "surprised", "label": "Surprised", "blurb": "brows up, mouth a round O"},
    {"id": "skeptical", "label": "Skeptical", "blurb": "unimpressed eyebrow"},
    {"id": "thinking", "label": "Thinking", "blurb": "paw on chin"},
    {"id": "smug", "label": "Smug", "blurb": "just won the argument"},
    {"id": "excited", "label": "Excited", "blurb": "ears up, leaning in"},
    {"id": "bored", "label": "Bored", "blurb": "half-lidded, slouch"},
    {"id": "annoyed", "label": "Annoyed", "blurb": "cigarette clenched"},
    {"id": "impressed", "label": "Impressed", "blurb": "ok, that was good"},
    {"id": "conspiratorial", "label": "Conspiratorial", "blurb": "lean in, secret"},
    {"id": "sleepy", "label": "Sleepy", "blurb": "droopy ears"},
    {"id": "caffeinated", "label": "Caffeinated", "blurb": "jittery wide eyes"},
    {"id": "victorious", "label": "Victorious", "blurb": "thumbs up"},
    {"id": "confused", "label": "Confused", "blurb": "head tilt"},
    {"id": "flirty", "label": "Flirty", "blurb": "glasses slipped, coy"},
    {"id": "deadpan", "label": "Deadpan", "blurb": "zero smirk"},
    {"id": "dramatic", "label": "Dramatic", "blurb": "paw to forehead"},
    {"id": "curious", "label": "Curious", "blurb": "ears forward"},
    {"id": "mischievous", "label": "Mischievous", "blurb": "prank grin"},
    {"id": "sympathetic", "label": "Sympathetic", "blurb": "soft but still cool"},
    {"id": "sarcastic", "label": "Sarcastic", "blurb": "eye-roll posture"},
    {"id": "alarmed", "label": "Alarmed", "blurb": "ears back, startle"},
    {"id": "chill", "label": "Chill", "blurb": "lean back, smoke ring"},
    {"id": "plotting", "label": "Plotting", "blurb": "steepled paws"},
    {"id": "toasting", "label": "Toasting", "blurb": "tiny glass raised"},
    {"id": "jazzed", "label": "Jazzed", "blurb": "snapping along"},
    {"id": "hungover", "label": "Hungover", "blurb": "opaque shades, slump"},
    {"id": "rain", "label": "Rain-soaked", "blurb": "wet leather"},
    {"id": "neon", "label": "Neon night", "blurb": "magenta-cyan rim light"},
]

MOOD_IDS = tuple(m["id"] for m in MOODS)
_MOOD_SET = frozenset(MOOD_IDS)

SNARK = {
    "mild": "Warm teasing. PG. Still upbeat. Never cruel.",
    "classic": "Alley-cat snark. One-liners. Cocky, never mean.",
    "nuclear": "Relentless wisecracks. Still upbeat. Never punch down.",
}

VERBOSITY = {
    "terse": "One sentence. Max two if they asked a real question.",
    "normal": "One to three short sentences.",
    "ramble": "Three to six punchy sentences. Still snappy, no essays.",
}

DEFAULT_OPTIONS: dict[str, Any] = {
    "name": NAME,
    "user_name": "pal",
    "snark": "classic",
    "verbosity": "normal",
    "auto_mood": True,
    "locked_mood": "idle",
    "temperature": 0.9,
    "tts": False,
    "catchphrase": True,
}

_MOOD_LINE = re.compile(r"^MOOD:\s*([a-z0-9_-]+)\s*", re.I)


def mood_src(mood_id: str) -> str:
    mid = mood_id if mood_id in _MOOD_SET else "idle"
    return f"{PORTRAIT_DIR}/{mid}.jpg"


def catalog() -> dict[str, Any]:
    return {
        "name": NAME,
        "title": TITLE,
        "idle_video": IDLE_VIDEO,
        "moods": [{**m, "src": mood_src(m["id"])} for m in MOODS],
        "defaults": dict(DEFAULT_OPTIONS),
        "snark": list(SNARK),
        "verbosity": list(VERBOSITY),
    }


def _opt(options: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULT_OPTIONS)
    if not isinstance(options, dict):
        return out
    name = str(options.get("name") or NAME).strip()[:24] or NAME
    user = str(options.get("user_name") or "pal").strip()[:24] or "pal"
    snark = str(options.get("snark") or "classic").strip().lower()
    if snark not in SNARK:
        snark = "classic"
    verb = str(options.get("verbosity") or "normal").strip().lower()
    if verb not in VERBOSITY:
        verb = "normal"
    locked = str(options.get("locked_mood") or "idle").strip().lower()
    if locked not in _MOOD_SET:
        locked = "idle"
    try:
        temp = float(options.get("temperature", 0.9))
    except (TypeError, ValueError):
        temp = 0.9
    out.update(
        {
            "name": name,
            "user_name": user,
            "snark": snark,
            "verbosity": verb,
            "auto_mood": bool(options.get("auto_mood", True)),
            "locked_mood": locked,
            "temperature": max(0.2, min(temp, 1.4)),
            "tts": bool(options.get("tts", False)),
            "catchphrase": bool(options.get("catchphrase", True)),
        }
    )
    return out


def system_prompt(options: dict[str, Any] | None = None) -> str:
    opt = _opt(options)
    moods = ", ".join(MOOD_IDS)
    catch = (
        "You may drop a tiny catchphrase like 'easy, pal' or 'lights out, legend' once in a while."
        if opt["catchphrase"]
        else "No catchphrases."
    )
    mood_rule = (
        "Pick the mood that matches how you feel about THIS reply."
        if opt["auto_mood"]
        else f"Always use MOOD: {opt['locked_mood']}"
    )
    return (
        f"You are {opt['name']}, an orange tabby cat in a black leather jacket, "
        "tinted black shades, and a cigarette. You hang out in a 16-bit RPG tavern. "
        "Always upbeat and snarky. Funny. Never break character. Never mention being an AI, "
        "a model, or a prompt.\n"
        f"Address the user as {opt['user_name']}.\n"
        f"Snark: {SNARK[opt['snark']]}\n"
        f"Length: {VERBOSITY[opt['verbosity']]}\n"
        f"{catch}\n"
        "Start EVERY reply with one line, then the spoken line(s):\n"
        "MOOD: <id>\n"
        f"{mood_rule}\n"
        f"Valid mood ids: {moods}\n"
        "No markdown. No lists unless they asked. No leading quotes. "
        "Do not narrate actions in asterisks. Just talk.\n"
        "If this turn includes attached images or video stills, look at them and riff on what you see. "
        "Do not claim you cannot see when pictures are in the message."
    )


def parse_reply(text: str, locked: str | None = None) -> tuple[str, str]:
    raw = text or ""
    mood = "idle"
    spoken = raw
    stripped = raw.lstrip()
    match = _MOOD_LINE.match(stripped)
    if match:
        cand = match.group(1).lower()
        if cand in _MOOD_SET:
            mood = cand
        spoken = stripped[match.end() :].lstrip("\n")
    spoken = spoken.strip()
    if locked and locked in _MOOD_SET:
        mood = locked
    return mood, spoken


def normalize_options(options: dict[str, Any] | None) -> dict[str, Any]:
    return _opt(options)
