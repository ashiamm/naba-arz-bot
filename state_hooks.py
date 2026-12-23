"""Preserve the daily digest marker across the legacy bot state serializers."""
import json
import os
import bot

_original_load = bot.load_seen
_original_save = bot.save_seen


def _read_marker():
    try:
        with open(bot.SEEN_FILE, encoding="utf-8") as file:
            state = json.load(file)
        return state.get("last_digest_date") if isinstance(state, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def load_seen():
    state = _original_load()
    marker = _read_marker()
    if marker:
        state["last_digest_date"] = marker
    return state


def save_seen(state):
    marker = state.get("last_digest_date") or _read_marker()
    _original_save(state)
    if marker:
        with open(bot.SEEN_FILE, encoding="utf-8") as file:
            saved = json.load(file)
        saved["last_digest_date"] = marker
        temporary = bot.SEEN_FILE + ".tmp"
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(saved, file, ensure_ascii=False, indent=2)
        os.replace(temporary, bot.SEEN_FILE)


bot.load_seen = load_seen
bot.save_seen = save_seen
