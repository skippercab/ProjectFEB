"""Helpers for the countdown buffer and the editable MIDI cue map."""

import json
import re
from pathlib import Path
from typing import Dict, Optional

from loguru import logger

COUNTDOWN_EXTENSIONS = {'.wav', '.aif', '.aiff', '.flac', '.mp3', '.m4a'}

DEFAULT_MIDI_CUE_MAP: Dict = {
    "control_channel": 11,
    "cue_channel": 12,
    "velocity": 1,
    "notes": {
        "song_1": 30, "song_2": 31, "song_3": 32, "song_4": 33,
        "pad": 34,
        "song_5": 35, "song_6": 36, "song_7": 37, "song_8": 38,
        "countdown": 29,
        "prev_playhead": 42, "solo_click_pad": 43, "next_playhead": 44,
        "play": 45, "stop": 46,
    },
}

_FLAT_EQUIVALENTS = {'C#': 'DB', 'D#': 'EB', 'F#': 'GB', 'G#': 'AB', 'A#': 'BB'}


def normalize_key_token(token: str) -> Optional[str]:
    """Turn a filename token like 'D', 'Db', 'C#' or 'Bflat' into 'D', 'DB', 'DB', 'BB'."""
    token = token.strip().upper().replace('♭', 'B').replace('♯', '#')
    token = re.sub(r'(FLAT)$', 'B', token)
    token = re.sub(r'(SHARP)$', '#', token)
    if not re.fullmatch(r'[A-G][#B]?', token):
        return None
    return _FLAT_EQUIVALENTS.get(token, token)


def find_countdown_file(folder: Optional[Path], key: Optional[str]) -> Optional[Path]:
    """Return the countdown audio file whose filename carries the given key.

    Filenames are split on non-alphanumerics (plus '#'), so 'D_2026_COUNTDOWN.wav' and
    'Countdown_D.wav' both match key D, and 'Countdown_D.wav' never matches key C. When
    several files match, ones containing 'countdown' and the newest year win.
    """
    target = normalize_key_token(key or '')
    if folder is None or target is None or not folder.is_dir():
        return None

    candidates = []
    for path in folder.iterdir():
        if path.name.startswith('.') or path.suffix.lower() not in COUNTDOWN_EXTENSIONS:
            continue
        tokens = [t for t in re.split(r'[^A-Za-z0-9#♭♯]+', path.stem) if t]
        if not any(normalize_key_token(t) == target for t in tokens):
            continue
        years = [int(t) for t in tokens if re.fullmatch(r'20\d{2}', t)]
        has_countdown = any(t.lower() == 'countdown' for t in tokens)
        candidates.append(((has_countdown, max(years, default=0), path.name), path))

    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def load_midi_cue_map(path: Optional[Path]) -> Dict:
    """Load the MIDI cue map, falling back to defaults for missing file or entries."""
    cue_map = {
        "control_channel": DEFAULT_MIDI_CUE_MAP["control_channel"],
        "cue_channel": DEFAULT_MIDI_CUE_MAP["cue_channel"],
        "velocity": DEFAULT_MIDI_CUE_MAP["velocity"],
        "notes": dict(DEFAULT_MIDI_CUE_MAP["notes"]),
    }
    if path is None or not path.exists():
        return cue_map

    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        logger.warning(f"Could not read MIDI cue map {path}: {exc}; using defaults")
        return cue_map

    cue_map["control_channel"] = int(data.get("control_channel", cue_map["control_channel"]))
    cue_map["cue_channel"] = int(data.get("cue_channel", cue_map["cue_channel"]))
    cue_map["velocity"] = int(data.get("velocity", cue_map["velocity"]))
    cue_map["notes"].update({k: int(v) for k, v in data.get("notes", {}).items()})

    used: Dict[int, str] = {}
    for name, note in cue_map["notes"].items():
        if note in used:
            logger.warning(f"MIDI cue map: '{name}' and '{used[note]}' share note {note}")
        used[note] = name
    return cue_map
