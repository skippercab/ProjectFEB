"""Find and name the section cues in a guide track.

MultiTracks guides are assembled from a fixed set of recorded words ("Verse 1", "Chorus",
"Build"...). Given a folder of those same words, each cue can be recognised by comparing
spectra, which is fast and works in the packaged app. Guides recorded in another voice fall back
to a local speech model when the caller supplies one.
"""

import gzip
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from loguru import logger

from .audio_io import read_wav, resample

RATE = 8000
HOP = 80
FRAME = 256
PREFIX_FRAMES = 50
SHIFTS = 25
MIN_SCORE = 0.75
SPARSE_BEATS = 64.0  # fewer than one cue per this many beats means the guide was not understood
SPEECH_RATE = 16000
PHRASE_GAP_BEATS = 2.2   # a word after this much silence opens a phrase; the count-in follows closer
MIN_COVERAGE = 0.5       # below this share of understood phrases the guide counts as unread

# Fingerprints (coarse spectra, not audio) of the cue voices heard in guides so far, including the MultiTracks
# recordings that are not in the cue word folder. "Chorus#3" is another recording of "Chorus".
WORD_FINGERPRINTS = Path(__file__).resolve().parent.parent / 'data' / 'guide_words.npz'

SECTION_WORDS = {
    'intro', 'verse', 'pre chorus', 'chorus', 'post chorus', 'bridge', 'turnaround', 'interlude',
    'instrumental', 'refrain', 'tag', 'outro', 'vamp', 'break', 'breakdown', 'ending', 'big ending',
    'rap', 'solo', 'acapella', 'exhortation', 'hits', 'worship freely', 'channel',
}
# Words that also describe how to play the section around them.
DIRECTION_WORDS = {'hits', 'break', 'breakdown', 'vamp'}


@dataclass
class Cue:
    beat: float      # quarter-note beats from the start of the guide file
    name: str        # e.g. "Verse 1"
    score: float = 1.0

    @property
    def family(self) -> str:
        return re.sub(r'\s*\d+$', '', self.name).strip().lower()


@dataclass
class GuideAnalysis:
    path: Path
    bpm: float
    duration_beats: float
    cues: List[Cue] = field(default_factory=list)
    detected_meter: Optional[str] = None
    coverage: float = 1.0     # share of spoken phrases that were understood


def _spectrogram(samples: np.ndarray) -> np.ndarray:
    count = max(1, (len(samples) - FRAME) // HOP)
    if len(samples) < FRAME + count * HOP:
        samples = np.pad(samples, (0, FRAME + count * HOP - len(samples)))
    frames = np.lib.stride_tricks.sliding_window_view(samples, FRAME)[::HOP][:count]
    power = np.abs(np.fft.rfft(frames * np.hanning(FRAME), axis=1)) ** 2
    freqs = np.fft.rfftfreq(FRAME, 1 / RATE)
    edges = np.exp(np.linspace(np.log(150), np.log(3800), 25))
    bands = [power[:, (freqs >= lo) & (freqs < hi)].sum(axis=1) for lo, hi in zip(edges, edges[1:])]
    return np.array(bands).T ** 0.25


def _unit(block: np.ndarray) -> np.ndarray:
    flat = block.ravel() - block.mean()
    return flat / (np.linalg.norm(flat) + 1e-9)


def _best_match(audio: np.ndarray, word: np.ndarray, frames: int) -> float:
    """Best correlation between a word and the audio over a small range of start offsets."""
    frames = min(frames, len(word), len(audio) - SHIFTS)
    if frames < 10:
        return 0.0
    target = _unit(word[:frames])
    return max(float(_unit(audio[i:i + frames]) @ target) for i in range(SHIFTS))


class GuideCueReader:
    """Reads section cues from guide WAVs using a folder of cue word samples."""

    def __init__(self, words_folder: Optional[Path], fingerprints: Optional[Path] = WORD_FINGERPRINTS):
        self.words: Dict[str, np.ndarray] = {}
        self.word_paths: Dict[str, Path] = {}
        self._read_words_folder(words_folder)
        try:
            if fingerprints:
                with np.load(fingerprints) as known:
                    for name in known:
                        self.words.setdefault(name, known[name].astype(np.float64))
        except (OSError, ValueError) as exc:
            logger.warning(f"Could not load the guide word fingerprints: {exc}")

    def _read_words_folder(self, words_folder: Optional[Path]) -> None:
        if words_folder is None or not words_folder.is_dir():
            logger.warning(f"Guide cue word folder not found: {words_folder}")
            return
        for path in sorted(words_folder.glob('*.wav')):
            if path.name.startswith('._') or ' - ' not in path.stem or path.stem.lower().startswith('chord'):
                continue
            name = path.stem.split(' - ', 1)[1].strip()
            try:
                samples, rate = read_wav(path, mono=True)
            except (OSError, ValueError) as exc:
                logger.warning(f"Skipping unreadable cue word '{path.name}': {exc}")
                continue
            samples = resample(samples[:, 0], rate, RATE)
            loud = np.flatnonzero(np.abs(samples) > 0.02)
            if len(loud):
                self.words[name] = _spectrogram(samples[loud[0]:loud[-1] + 1])
                self.word_paths[name.lower()] = path

    def word_file(self, name: str) -> Optional[Path]:
        return self.word_paths.get(name.lower())

    def _name_at(self, audio: np.ndarray) -> Optional[tuple]:
        spectrum = _spectrogram(audio)
        prefix = {name: _best_match(spectrum, word, PREFIX_FRAMES) for name, word in self.words.items()}
        name = max(prefix, key=prefix.get)
        if prefix[name] < MIN_SCORE:
            return None
        # Words sharing a beginning ("Verse 1" / "Verse 2", "Break" / "Breakdown") need the whole word.
        # A cue clipped by a count-in will not match any whole word, so the prefix winner stands.
        full = {n: _best_match(spectrum, self.words[n], 200) for n in prefix if prefix[n] >= prefix[name] - 0.12}
        strong = {n: s for n, s in full.items() if s >= 0.85}
        if strong:
            top = max(strong.values())
            name = max((n for n in strong if strong[n] >= top - 0.03), key=lambda n: len(self.words[n]))
            return name.split('#')[0], strong[name]
        return name.split('#')[0], prefix[name]

    def analyze(self, path: Path, bpm: float, transcribe: Optional[Callable[[np.ndarray], str]] = None,
                session: Optional[List[Tuple[float, str]]] = None, meter: Optional[str] = None) -> Optional[GuideAnalysis]:
        """Return named section cues snapped to the beat grid, or None if the guide was not understood.

        `transcribe` turns a few seconds of 16 kHz speech into text; it is only used when the cue
        words do not match this guide's voice. `session` holds the sections from the song's own Ableton
        session (see `session_sections`); they are used when the guide's timing confirms them.
        `meter` ('4/4' or '6/8') is what to assume when the guide's cues do not show it.
        """
        if bpm <= 0 or not (self.words or transcribe or session):
            return None
        samples, rate = read_wav(path, mono=True)
        audio = resample(samples[:, 0], rate, RATE)
        beat_seconds = 60.0 / bpm
        result = GuideAnalysis(path, bpm, len(audio) / RATE / beat_seconds)

        step = RATE // 100
        levels = np.sqrt((audio[:len(audio) // step * step].reshape(-1, step) ** 2).mean(axis=1))
        active = levels > max(levels.max() * 0.04, 1e-4)
        quiet_run = 6
        onsets, silent = [], quiet_run
        for index, is_active in enumerate(active):
            if is_active and silent >= 4:
                onsets.append(index / 100.0)
            silent = 0 if is_active else silent + 1

        candidates: Dict[float, float] = {}
        for onset in onsets:
            beat = round(onset / beat_seconds * 2) / 2
            if abs(onset / beat_seconds - beat) * beat_seconds <= 0.12:
                candidates.setdefault(float(beat), onset)

        found: List[Cue] = []
        phrases = understood = 0
        previous = None
        for beat, onset in candidates.items() if self.words else ():
            start = int(max(0.0, onset - 0.1) * RATE)
            match = self._name_at(audio[start:start + int(1.7 * RATE)])
            if previous is not None and onset - previous >= PHRASE_GAP_BEATS * beat_seconds:
                phrases += 1
                understood += match is not None
            previous = onset
            if match and re.sub(r'\s*\d+$', '', match[0]).lower() in SECTION_WORDS:
                found.append(Cue(beat, match[0], round(match[1], 3)))

        confirmed = cues_from_session(session, [onset / beat_seconds for onset in onsets], found) if session else None
        if confirmed:
            result.cues, bar = confirmed
            result.detected_meter = '6/8' if bar == 3 else '4/4'
            logger.info(f"Used {len(result.cues)} sections from the song's session for '{path.name}' "
                        f"(meter {result.detected_meter})")
            return result

        if len(found) * SPARSE_BEATS < result.duration_beats and transcribe is not None:
            logger.info(f"'{path.name}' uses a different voice; reading it with speech recognition")
            speech = resample(samples[:, 0], rate, SPEECH_RATE)
            found, previous = [], None
            for beat, onset in candidates.items():
                # Only the first word after a pause can name a section; the rest is the count-in.
                if previous is not None and onset - previous < 2.2 * beat_seconds:
                    previous = onset
                    continue
                previous = onset
                start = int(max(0.0, onset - 0.2) * SPEECH_RATE)
                name = section_from_text(transcribe(speech[start:start + 3 * SPEECH_RATE]))
                if name:
                    found.append(Cue(beat, name, 0.0))
            phrases = understood = 0
        result.coverage = understood / phrases if phrases else 1.0
        if len(found) < 2 or len(found) * SPARSE_BEATS < result.duration_beats or result.coverage < MIN_COVERAGE:
            logger.warning(f"Could not read the section cues in '{path.name}' ({len(found)} recognised)")
            return None

        result.detected_meter = detect_meter([cue.beat for cue in found])
        bar = 3.0 if (result.detected_meter or meter) == '6/8' else 4.0
        for cue in found:
            # A word spoken a hair late still belongs on its barline.
            barline = round(cue.beat / bar) * bar
            if abs(cue.beat - barline) <= 0.5:
                cue.beat = barline
            # "Interlude ... Breakdown" inside one bar is a direction, not a new section. But a direction called
            # just before the barline ("Hits", then "Chorus 2 3 4") must not hide the section that follows it.
            if result.cues and cue.beat - result.cues[-1].beat < bar:
                early = result.cues[-1]
                if early.beat % bar and not cue.beat % bar and early.family in DIRECTION_WORDS \
                        and cue.family not in DIRECTION_WORDS:
                    result.cues[-1] = cue
                continue
            result.cues.append(cue)
        logger.info(f"Matched {len(result.cues)} section cues in '{path.name}' (meter {result.detected_meter})")
        return result


def session_sections(folder: Path) -> List[Tuple[float, str]]:
    """The (beat, name) section locators of the Ableton session MultiTracks ships with a song, if there is one."""
    for path in sorted(folder.glob('*.als')):
        if path.name.startswith('._'):
            continue
        try:
            with gzip.open(path) as handle:
                root = ET.parse(handle).getroot()
            sections = sorted((float(locator.find('Time').get('Value')), locator.find('Name').get('Value').strip())
                              for locator in root.iter('Locator'))
        except (OSError, EOFError, ET.ParseError, AttributeError, TypeError, ValueError) as exc:
            logger.warning(f"Could not read the sections in '{path.name}': {exc}")
            continue
        sections = [(beat, name) for beat, name in sections if beat > 0 and name]
        if len(sections) >= 5:
            return sections
    return []


def cues_from_session(session: List[Tuple[float, str]], onsets: List[float],
                      heard: List[Cue]) -> Optional[Tuple[List[Cue], float]]:
    """Turn session sections into spoken cues; a guide calls each section one bar before it starts.

    Returns None unless the guide really speaks a bar before nearly every section, so a session for
    another arrangement or tempo is never used.
    """
    def spoken(beat: float) -> bool:
        return any(abs(onset - beat) < 0.35 for onset in onsets)

    share, bar = max((sum(spoken(beat - bar) for beat, _ in session) / len(session), bar) for bar in (3.0, 4.0))
    if share < 0.8:
        return None
    cues: List[Cue] = []
    for start, label in session:
        beat = start - bar
        name = ' '.join(label.replace('-', ' ').split())
        cue = Cue(beat, name)
        here = next((c for c in heard if abs(c.beat - beat) <= 0.5), None)
        if here is not None and cue.family != here.family and (here.score >= 0.95 or cue.family not in SECTION_WORDS):
            cue = Cue(beat, here.name, here.score)      # the guide clearly says something else
        elif cue.family not in SECTION_WORDS:
            continue
        elif not spoken(beat):                          # called a little early or late: follow the guide
            near = [c for c in heard if c.family == cue.family and abs(c.beat - beat) <= 2 * bar]
            if near:
                cue.beat = min(near, key=lambda c: abs(c.beat - beat)).beat
        if not cues or cue.beat > cues[-1].beat:
            cues.append(cue)
    return cues, bar


def section_from_text(text: str) -> Optional[str]:
    """Pull a section name such as 'Pre Chorus 2' from the start of a transcribed cue."""
    clean = re.sub(r'[^a-z0-9 ]+', ' ', (text or '').lower().replace('-', ' '))
    clean = re.sub(r'\b(pre|post)chorus\b', r'\1 chorus', clean)
    clean = re.sub(r'\bturn around\b', 'turnaround', re.sub(r'\bentro\b', 'intro', clean))
    for word, digit in (('one', '1'), ('two', '2'), ('three', '3'), ('four', '4')):
        clean = re.sub(rf'\b{word}\b', digit, clean)
    clean = ' '.join(clean.split())
    for section in sorted(SECTION_WORDS, key=len, reverse=True):
        match = re.match(rf'{section}\b(?: (\d)(?! \d))?', clean)
        if match:
            number = match.group(1) if section in {'verse', 'bridge', 'chorus', 'pre chorus'} else None
            return section.title() + (f' {number}' if number else '')
    return None


def detect_meter(beats: List[float]) -> Optional[str]:
    """Infer 4/4 or 6/8 from where the cues fall; None when the evidence is weak.

    Guides start on a barline and cues sit on barlines, so each beat is a multiple of 4 (4/4) or 3 (6/8).
    """
    if len(beats) < 6:
        return None

    def share(bar: int) -> float:
        return sum(1 for beat in beats if beat % bar == 0) / len(beats)

    threes, fours = share(3), share(4)
    if threes >= 0.85 and fours <= 0.8:
        return '6/8'
    if fours >= 0.85 and threes <= 0.8:
        return '4/4'
    return None
