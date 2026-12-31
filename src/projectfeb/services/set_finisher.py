"""Turn Rider's raw layout into a playable weekend set.

Works on the finished Rider LiveSet: closes the gaps between songs, puts section markers on the
guide's spoken cues, builds the playbehind loop after the last song of each worship block, lays
the key pads, deactivates parts that are played live, and levels each bus between songs.

Positions are quarter-note beats. Unwarped clips store their loop points in seconds.
"""

import copy
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from loguru import logger

from .cue_support import normalize_key_token
from .guide_cues import Cue, GuideAnalysis, GuideCueReader
from .loudness import StemSlice, measure
from .multitracks_service import AudioStem

VAMP_BARS = 15            # length of the playbehind section, counted from the "Vamp" cue
LOOP_BARS = 8             # length of the part that repeats
LOOP_ENTRY_BARS = 5       # bars after the vamp's chorus cue where the LOOP locator sits
VAMP_GAIN = 0.65
GAP_BEATS = 232.0         # vamp end to the PAD locator
PAD_PHRASE_BEATS = 128    # PAD to LOOP, and LOOP to the next song
JUMP_LEAD_BEATS = 1.5     # LOOP COMS note fires this long before the loop repeats
LOOP_NOTE_BEAT = 60.0     # where the template's LOOP COMS clip holds its note
MARKER_LOOP_BEATS = 16    # must stay below LOOP_NOTE_BEAT or marker clips would fire that note
MAX_FADER = 1.99526231    # +6 dB, Live's limit
MIN_CHANGE_DB, MAX_CHANGE_DB = -12.0, 6.0
PEAK_CEILING_DB = -1.0

LIVE_PARTS = [
    r'(drums?|drum kit|kit)',
    r'(electric )?bass( guitar| gtr| di)?',
    r'(main )?piano( main)?',
    r'(ag|acoustic|acoustic guitar|acoustic gtr)( [12])?',
    r'(lead|ld) (vox|vocals?)( \d)?',
    r'lv( .*)?',
    r'vx dub',
    r'.*\bmute\b.*',
]
VOCAL_WORDS = re.compile(r'\b(vox|vx|lv|vocals?|bgvs?|choir|tenor|alto|soprano|crowd)\b')

SECTION_COLORS = {
    'verse': 63, 'pre chorus': 64, 'chorus': 56, 'post chorus': 57, 'bridge': 68, 'tag': 65,
    'turnaround': 66, 'interlude': 66, 'instrumental': 66, 'breakdown': 66, 'break': 66, 'hits': 66,
    'ending': 69, 'big ending': 69, 'outro': 69,
}


def get(elem: ET.Element, path: str) -> Optional[str]:
    child = elem.find(path)
    return child.get('Value') if child is not None else None


def put(elem: ET.Element, path: str, value) -> None:
    child = elem.find(path)
    if child is not None:
        child.set('Value', fmt(value))


def fmt(value) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float):
        return str(int(value)) if value == int(value) else repr(value)
    return str(value)


def is_live_part(label: str) -> bool:
    # "Drums (Live)" is the same part as "Drums".
    text = ' '.join(word for word in re.sub(r'[^a-z0-9]+', ' ', label.lower()).split() if word != 'live')
    return any(re.fullmatch(pattern, text) for pattern in LIVE_PARTS)


@dataclass
class Vamp:
    start: float                       # beats from song start, on the "Vamp" cue
    chorus: float                      # where the replayed chorus begins
    segments: List[Tuple[float, float, float]]   # (position, source start, source end)
    loop_start: float
    loop_beats: float
    cue_source: float                  # the chorus cue inside the guide
    end: float
    family: str = 'chorus'             # the section it repeats


@dataclass
class SongPlan:
    title: str
    key: Optional[str]
    bpm: float
    bar: float
    old_start: float
    length: float                      # to the next song, or to the end of the vamp
    analysis: Optional[GuideAnalysis] = None
    ending: Optional[float] = None
    vamp: Optional[Vamp] = None
    block: int = 0
    start: float = 0.0
    planned_seconds: float = 0.0

    @property
    def body_end(self) -> float:
        return self.vamp.chorus + self.bar if self.vamp else self.length


@dataclass
class Layout:
    songs: List[SongPlan]
    pads: List[float] = field(default_factory=list)   # PAD position before each block after the first
    phrases: List[float] = field(default_factory=list)


# What to loop when a guide never calls a chorus, best first.
LOOP_FAMILIES = ('chorus', 'refrain', 'post chorus', 'tag', 'bridge')


def plan_vamp(analysis: GuideAnalysis, ending: float, bar: float) -> Optional[Vamp]:
    """Choose a chorus, or the nearest thing to one, to loop behind the end of a song."""
    vamp = _plan_vamp(analysis, ending, bar, 'chorus')
    if vamp is None or vamp.loop_beats < LOOP_BARS * bar:
        # A short chorus runs on into its post chorus or refrain; loop them together.
        longer = _plan_vamp(analysis, ending, bar, 'chorus', ('post chorus', 'refrain'))
        if longer and (vamp is None or longer.loop_beats > vamp.loop_beats):
            vamp = longer
    options = (_plan_vamp(analysis, ending, bar, family) for family in LOOP_FAMILIES[1:])
    return vamp or next((option for option in options if option), None)


def _plan_vamp(analysis: GuideAnalysis, ending: float, bar: float, family: str,
               through: Tuple[str, ...] = ()) -> Optional[Vamp]:
    start = ending + 2 * bar
    chorus = start + bar
    cues = analysis.cues
    runs: List[Tuple[float, float]] = []
    index = 0
    while index < len(cues):
        if cues[index].family != family:
            index += 1
            continue
        stop = index
        while stop < len(cues) and cues[stop].family in (family, *through):
            stop += 1
        runs.append((cues[index].beat, cues[stop].beat if stop < len(cues) else ending))
        index = stop
    if not runs:
        return None

    played = (VAMP_BARS - 1) * bar
    full = [run for run in runs if run[1] - run[0] >= played]
    end = start + VAMP_BARS * bar
    if full:
        # The second full chorus has the whole band in without the final chorus's extra parts.
        source = full[min(1, len(full) - 1)][0]
        segments = [(chorus, source, source + played)]
        loop_beats = LOOP_BARS * bar
    else:
        source, stop = max(runs, key=lambda run: run[1] - run[0])
        bars = int((stop - source) // bar)
        loop_bars = 8 if bars >= 8 else 4 if bars >= 4 else 0
        if not loop_bars:
            return None
        loop_beats = loop_bars * bar
        segments, position = [], chorus
        while position < end:
            size = min(loop_beats, end - position)
            segments.append((position, source, source + size))
            position += size
    return Vamp(start, chorus, segments, chorus + LOOP_ENTRY_BARS * bar, loop_beats, source, end, family)


def marker_sections(analysis: GuideAnalysis, end: float) -> List[Tuple[float, float, str]]:
    """Contiguous (start, end, name) sections; the first one always starts with the song."""
    cues = [cue for cue in analysis.cues if cue.beat < end]
    opening = [cue for cue in cues if cue.beat <= 8]
    sections = [Cue(0.0, opening[0].name if opening else 'Intro')] + [c for c in cues if c.beat > 8]
    verses = [cue for cue in sections if cue.family == 'verse']
    if len(verses) > 1 and not any(re.search(r'\d', cue.name) for cue in verses):
        names = {id(cue): f'Verse {number}' for number, cue in enumerate(verses, 1)}
    else:
        names = {}
    stops = [cue.beat for cue in sections[1:]] + [end]
    return [(cue.beat, stop, names.get(id(cue), cue.name)) for cue, stop in zip(sections, stops)]


class SetFinisher:
    def __init__(self, service, liveset: ET.Element, plan_songs: List, stem_matches: Dict, als_path: Path,
                 reader: GuideCueReader, analyses: List[Optional[GuideAnalysis]]):
        self.service = service
        self.liveset = liveset
        self.tracks = liveset.find('Tracks')
        self.als_path = als_path
        self.reader = reader
        self.plan_songs = plan_songs
        self.stem_matches = stem_matches
        self.analyses = analyses
        self.notes: List[str] = []
        self.stems: Dict[str, AudioStem] = {
            str(stem.path): stem for match in stem_matches.values() for stem in match.stems}
        self.groups = {track.get('Id'): track for track in self.tracks}

    # -- helpers -----------------------------------------------------------------------------

    def _named(self, name: str, tag: str) -> List[ET.Element]:
        return [t for t in self.tracks.findall(tag) if get(t, 'Name/EffectiveName') == name]

    @staticmethod
    def _events(track: ET.Element) -> Optional[ET.Element]:
        if track.tag == 'AudioTrack':
            return track.find('.//MainSequencer/Sample/ArrangerAutomation/Events')
        return track.find('.//MainSequencer/ClipTimeable/ArrangerAutomation/Events')

    def _clips(self, track: ET.Element) -> List[ET.Element]:
        events = self._events(track)
        clips = [c for c in events if c.tag in ('AudioClip', 'MidiClip')] if events is not None else []
        return sorted(clips, key=lambda clip: float(clip.get('Time')))

    def _replace_clips(self, track: ET.Element, clips: List[ET.Element]) -> None:
        events = self._events(track)
        for clip in self._clips(track):
            events.remove(clip)
        for index, clip in enumerate(sorted(clips, key=lambda clip: float(clip.get('Time')))):
            clip.set('Id', str(index))
            events.append(clip)

    @staticmethod
    def _place(template: ET.Element, start: float, end: float) -> ET.Element:
        clip = copy.deepcopy(template)
        clip.set('Time', fmt(float(start)))
        put(clip, 'CurrentStart', float(start))
        put(clip, 'CurrentEnd', float(end))
        return clip

    def _audio(self, template: ET.Element, song: SongPlan, at: float, source: float, stop: float,
               fade_in: float = None, fade_out: float = None, gain: float = 1.0) -> Optional[ET.Element]:
        """Copy part of a song's clip; `at`, `source` and `stop` are beats from the song's start."""
        warped = get(template, 'IsWarped') == 'true'
        unit = 1.0 if warped else 60.0 / song.bpm
        stop = min(stop, float(get(template, 'Loop/LoopEnd')) / unit)
        if stop - source < 0.25:
            return None
        clip = self._place(template, song.start + at, song.start + at + stop - source)
        put(clip, 'Loop/LoopStart', source * unit)
        put(clip, 'Loop/LoopEnd', stop * unit)
        put(clip, 'Loop/StartRelative', 0)
        put(clip, 'Loop/LoopOn', False)
        for side, length in (('In', fade_in), ('Out', fade_out)):
            if length is not None:
                put(clip, f'Fades/Fade{side}Length', float(min(length, (stop - source) / 2)))
                put(clip, f'Fades/IsDefaultFade{side}', False)
        if gain != 1.0:
            put(clip, 'SampleVolume', gain * float(get(clip, 'SampleVolume')))
        return clip

    def _new_audio(self, path: Path, start: float, seconds: float, bpm: float, beats: float) -> ET.Element:
        """An unwarped clip from a file that is not one of the song's stems."""
        stem = AudioStem(path=path, filename=path.name, stem_type='pad', song_title='')
        clip = self.service._create_audio_clip_element(stem, start, bpm, self.als_path)
        available = float(get(clip, 'Loop/LoopEnd'))
        if seconds > available:
            low, high = 0.0, beats              # the tempo can change under the clip
            for _ in range(50):
                middle = (low + high) / 2
                low, high = (middle, high) if self._seconds(start, start + middle) <= available else (low, middle)
            beats, seconds = low, self._seconds(start, start + low)
        put(clip, 'IsWarped', False)
        put(clip, 'Name', path.stem)
        put(clip, 'CurrentEnd', float(start + beats))
        put(clip, 'Loop/LoopStart', 0)
        put(clip, 'Loop/LoopEnd', float(seconds))
        put(clip, 'Loop/LoopOn', False)
        return clip

    # -- planning ----------------------------------------------------------------------------

    def plan(self) -> Layout:
        locators = self.service._get_locators_map(self.liveset)
        starts = [locators[self.service._song_marker_key(i, s)] for i, s in enumerate(self.plan_songs)]
        songs: List[SongPlan] = []
        for index, (song, old_start, analysis) in enumerate(zip(self.plan_songs, starts, self.analyses)):
            meter = song.arrangement.meter if song.arrangement else None
            bar = 3.0 if self.service._is_six_eight_meter(meter) else 4.0
            bpm = self.service._resolve_song_bpm(song)
            stems = self.stem_matches[song.title].stems if song.title in self.stem_matches else []
            plan = SongPlan(song.title, song.key_name, bpm, bar, old_start, 0.0, analysis)
            plan.planned_seconds = float(getattr(song.arrangement, 'length', 0) or 0)
            if analysis and analysis.coverage < 0.85:
                self.notes.append(f"{song.title}: Rider understood only {analysis.coverage:.0%} of the guide's cues. "
                                  "Check its markers.")
            endings = [c.beat for c in analysis.cues if c.family in ('ending', 'big ending')] if analysis else []
            if endings:
                plan.ending = endings[-1]
                plan.length = plan.ending + 4 * bar
            else:
                seconds = [self.service._get_wav_metadata(s.path)[2] for s in stems if s.path.suffix.lower() == '.wav']
                if seconds:
                    plan.length = math.ceil(max(seconds) * bpm / 60.0 / bar - 0.01) * bar
                else:
                    plan.length = 96 * bar
                    self.notes.append(f"{song.title}: no stems found, left a 96-bar space.")
                if stems and analysis is None:
                    self.notes.append(f"{song.title}: Rider could not read the guide's section cues, so its "
                                      "markers are estimates and the song keeps its full length.")
            songs.append(plan)

        breaks = [i for i, song in enumerate(self.plan_songs) if i and getattr(song, 'after_break', False)]
        if not breaks and len(songs) > 1:
            self.notes.append("Planning Center shows no speaking moment between the songs, so they run as one "
                              "section with one loop at the end.")
        for index, plan in enumerate(songs):
            plan.block = sum(1 for b in breaks if b <= index)
            last_in_block = index == len(songs) - 1 or index + 1 in breaks
            if last_in_block and plan.analysis:
                plan.vamp = plan_vamp(plan.analysis, plan.ending if plan.ending is not None
                                      else plan.length - 2 * plan.bar, plan.bar)
                if plan.vamp:
                    plan.length = plan.vamp.end
                    if plan.vamp.family != 'chorus':
                        self.notes.append(f"{plan.title}: the guide never calls a chorus Rider could loop, so the "
                                          f"playbehind uses the {plan.vamp.family}. Check that it fits.")
            if last_in_block and not plan.vamp and self.stem_matches.get(plan.title):
                self.notes.append(f"{plan.title}: no section Rider could loop, so there is no playbehind after it.")

        layout = Layout(songs)
        layout.pads = []
        position = self._first_song_start(songs[0])
        for index, plan in enumerate(songs):
            if index and plan.block != songs[index - 1].block:
                previous = songs[index - 1]
                bars = math.ceil((position + GAP_BEATS - previous.start) / previous.bar - 1e-6)
                pad = previous.start + bars * previous.bar
                phrase = math.floor(PAD_PHRASE_BEATS / plan.bar) * plan.bar
                layout.pads.append(pad)
                layout.phrases.append(phrase)
                position = pad + 2 * phrase
            plan.start = position
            position += plan.length
            actual = (plan.vamp.start if plan.vamp else plan.length) * 60.0 / plan.bpm
            if plan.planned_seconds and actual > plan.planned_seconds + 30:
                self.notes.append(f"{plan.title}: runs {clock(actual)} but Planning Center says "
                                  f"{clock(plan.planned_seconds)}. Cut sections by hand if it should be shorter.")
        return layout

    def _first_song_start(self, song: SongPlan) -> float:
        """Start song 1 so its two-bar count-in finishes as the countdown runs out."""
        tracks = self._named('Countdown', 'AudioTrack')
        clips = self._clips(tracks[0]) if tracks else []
        if not clips:
            return song.old_start
        return float(math.floor((float(get(clips[0], 'CurrentEnd')) - 2 * song.bar) / 2) * 2)

    # -- building ----------------------------------------------------------------------------

    def run(self) -> List[str]:
        layout = self.plan()
        self.layout = layout
        self._move_song_stems()
        self._build_guide()
        self._build_markers()
        self._build_midi()
        self._build_locators()
        self._move_master_automation()
        self._build_pads()
        self._balance()
        put(self.liveset, 'Transport/LoopOn', False)
        put(self.liveset, 'Transport/LoopStart', layout.songs[0].start)
        put(self.liveset, 'Transport/CurrentTime', 0)
        return self.notes

    def _song_at(self, old_beat: float) -> Optional[SongPlan]:
        return next((s for s in self.layout.songs if abs(s.old_start - old_beat) < 1e-6), None)

    def _song_containing(self, old_beat: float) -> Optional[SongPlan]:
        before = [s for s in self.layout.songs if s.old_start <= old_beat + 1e-6]
        return max(before, key=lambda s: s.old_start) if before else None

    def _bus_name(self, track: ET.Element) -> str:
        group = self.groups.get(get(track, 'TrackGroupId'))
        return get(group, 'Name/EffectiveName') if group is not None else ''

    def _move_song_stems(self) -> None:
        self.bus_slices: Dict[Tuple[str, str, int], List[StemSlice]] = {}
        self.bus_kinds: Dict[str, Counter] = {}
        muted, looped = [], 0
        skip = {'Guide', 'Countdown', 'PAD TRACK'}
        for track in self.tracks.findall('AudioTrack'):
            if get(track, 'Name/EffectiveName') in skip:
                continue
            clips = self._clips(track)
            song = self._song_at(float(clips[0].get('Time'))) if len(clips) == 1 else None
            if song is None:
                continue
            source = clips[0]
            path = get(source, 'SampleRef/FileRef/Path')
            stem = self.stems.get(path)
            label = self.service._audio_stem_sort_label(stem) if stem else get(track, 'Name/EffectiveName')
            bus = self._bus_name(track)
            live = is_live_part(label)
            vocal = bus.lower() == 'vocals' or (stem is not None and stem.stem_type == 'vocals') or bool(
                VOCAL_WORDS.search(re.sub(r'[^a-z0-9]+', ' ', label.lower())))
            built = [self._audio(source, song, 0, 0, song.body_end, fade_out=song.bar)]
            if song.vamp and not live and not vocal:
                for position, start, stop in song.vamp.segments:
                    if position == song.vamp.chorus:      # stems come back a bar after the cue
                        position, start = position + song.bar, start + song.bar
                    built.append(self._audio(source, song, position, start, stop, fade_in=0.5, gain=VAMP_GAIN))
                looped += 1
            built = [clip for clip in built if clip is not None]
            if live:
                muted.append(label)
                for clip in built:
                    put(clip, 'Disabled', True)
            elif built and stem is not None and bus:
                key = (bus, song.title, self.layout.songs.index(song))
                seconds = (float(get(built[0], 'CurrentEnd')) - song.start) * 60.0 / song.bpm
                self.bus_kinds.setdefault(bus, Counter())[stem.stem_type] += 1
                self.bus_slices.setdefault(key, []).append(
                    StemSlice(stem.path, 0.0, seconds, float(get(built[0], 'SampleVolume'))))
            self._replace_clips(track, built)
        logger.info(f"Deactivated live parts: {muted}; {looped} stems play behind the loops")

    def _build_guide(self) -> None:
        self.guide_clips: Dict[int, List[ET.Element]] = {}
        tracks = self._named('Guide', 'AudioTrack')
        if not tracks:
            return
        built: List[ET.Element] = []
        for source in self._clips(tracks[0]):
            song = self._song_at(float(source.get('Time')))
            if song is None:
                continue
            vamp = song.vamp
            spoken = song.ending + 2 * song.bar if song.ending is not None else song.length
            clips = [self._audio(source, song, 0, 0, vamp.start if vamp else spoken)]
            if vamp:
                clips += self._vamp_guide(source, song, vamp)
                for word, offset in (('Vamp', 0.0), ('Softly', song.bar / 2)):
                    path = self.reader.word_file(word)
                    if path is None:
                        continue
                    beats = song.bar / 2
                    built.append(self._new_audio(path, song.start + vamp.start + offset,
                                                 beats * 60.0 / song.bpm, song.bpm, beats))
            clips = [clip for clip in clips if clip is not None]
            self.guide_clips[self.layout.songs.index(song)] = clips
            built += clips
        self._replace_clips(tracks[0], built)

    def _vamp_guide(self, source: ET.Element, song: SongPlan, vamp: Vamp) -> List[Optional[ET.Element]]:
        """Replay the chorus guide, adding a chorus cue at the repeat when the guide has none."""
        clips = []
        cue_beats = [cue.beat for cue in song.analysis.cues if cue.family == vamp.family]
        repeat = vamp.cue_source + vamp.loop_beats
        for position, start, stop in vamp.segments:
            has_cue = any(abs(beat - repeat) < 0.75 for beat in cue_beats)
            if start < repeat < stop and not has_cue:
                bar = song.bar
                clips.append(self._audio(source, song, position, start, repeat))
                clips.append(self._audio(source, song, position + repeat - start, vamp.cue_source, vamp.cue_source + bar))
                clips.append(self._audio(source, song, position + repeat - start + bar, repeat + bar, stop))
            else:
                clips.append(self._audio(source, song, position, start, stop))
        return clips

    def _build_markers(self) -> None:
        tracks = self._named('Markers', 'MidiTrack')
        if not tracks:
            return
        existing = self._clips(tracks[0])
        template = existing[0] if existing else self.service.template_midi_clip
        if template is None:
            return
        built = []
        for song in self.layout.songs:
            end = song.vamp.start if song.vamp else song.length
            if song.analysis:
                sections = marker_sections(song.analysis, end)
            else:
                sections = []
                for clip in existing:
                    start = float(clip.get('Time'))
                    if self._song_containing(start) is song:
                        start -= song.old_start
                        stop = min(end, float(get(clip, 'CurrentEnd')) - song.old_start)
                        if stop > start:
                            sections.append((start, stop, get(clip, 'Name')))
            for start, stop, name in sections:
                clip = self._place(template, song.start + start, song.start + stop)
                family = re.sub(r'\s*\d+$', '', name).strip().lower()
                put(clip, 'Name', name)
                put(clip, 'Color', SECTION_COLORS.get(family, 58))
                put(clip, 'Loop/StartRelative', 0)
                for tag in ('LoopEnd', 'OutMarker', 'HiddenLoopEnd'):
                    put(clip, f'Loop/{tag}', MARKER_LOOP_BEATS)
                built.append(clip)
        self._replace_clips(tracks[0], built)

    def _build_midi(self) -> None:
        songs = self.layout.songs
        for track in self._named('MIDI CUES', 'MidiTrack'):
            moved = []
            for clip in self._clips(track):
                start = float(clip.get('Time'))
                song = self._song_containing(start)
                shift = song.start - song.old_start if song else 0.0
                moved.append(self._place(clip, start + shift, float(get(clip, 'CurrentEnd')) + shift))
            self._replace_clips(track, moved)

        for track in self._named('MIDI CLICK', 'MidiTrack'):
            built = []
            for clip in self._clips(track):
                song = self._song_at(float(clip.get('Time')))
                if song is None:
                    continue
                lead_in = song.bar if song is songs[0] else 0.0
                stop = song.ending + song.bar if song.ending is not None else (
                    song.vamp.start if song.vamp else song.length)
                built.append(self._place(clip, song.start - lead_in, song.start + stop))
                if song.vamp:
                    built.append(self._place(clip, song.start + song.vamp.start, song.start + song.vamp.end))
            self._replace_clips(track, built)

        tracks = self._named('LOOP COMS', 'MidiTrack')
        clips = self._clips(tracks[0]) if tracks else []
        if not clips:
            return
        template, built = clips[0], []

        def loop_clip(start: float, end: float, note_at: float) -> None:
            clip = self._place(template, start, end)
            put(clip, 'Loop/StartRelative', float(LOOP_NOTE_BEAT - (note_at - start)))
            built.append(clip)

        self.loops: List[float] = []
        for song in songs:
            if song.vamp:
                start = song.start + song.vamp.loop_start
                loop_clip(start, start + song.vamp.loop_beats + 2, start + song.vamp.loop_beats - JUMP_LEAD_BEATS)
                self.loops.append(start)
        for pad, phrase in zip(self.layout.pads, self.layout.phrases):
            start = pad + phrase
            loop_beats = min(phrase, 54.0)
            loop_clip(start, start + min(phrase, 64.0), start + loop_beats - JUMP_LEAD_BEATS)
            self.loops.append(start)
        self._replace_clips(tracks[0], built)

    def _build_locators(self) -> None:
        parent = self.liveset.find('Locators/Locators')
        prototypes: Dict[str, ET.Element] = {}
        for locator in list(parent):
            name = get(locator, 'Name') or ''
            number = re.match(r'(\d+)\)', name)
            if number and int(number.group(1)) <= len(self.layout.songs):
                put(locator, 'Time', self.layout.songs[int(number.group(1)) - 1].start)
            elif name in ('PAD', 'LOOP') or number or name.startswith('6/8'):
                prototypes.setdefault(name, locator)
                parent.remove(locator)
        next_id = max((int(l.get('Id')) for l in parent), default=-1) + 1
        wanted = [('LOOP', beat) for beat in getattr(self, 'loops', [])] + [('PAD', b) for b in self.layout.pads]
        for index, (name, beat) in enumerate(wanted):
            if name not in prototypes:
                self.service._add_locator(self.liveset, name, beat)
                continue
            locator = copy.deepcopy(prototypes[name])
            locator.set('Id', str(next_id + index))
            put(locator, 'Time', beat)
            mapping = locator.find('Mapping')
            if mapping is not None and name == 'PAD' and beat != self.layout.pads[0]:
                locator.remove(mapping)
            parent.append(locator)

    def _tempo_position(self, song: SongPlan) -> float:
        """Tempo and meter change at the PAD when a song opens a later block."""
        index = self.layout.songs.index(song)
        if index and song.block != self.layout.songs[index - 1].block:
            return self.layout.pads[song.block - 1]
        return song.start

    def _move_master_automation(self) -> None:
        master = self.liveset.find('MasterTrack')
        for events in master.iterfind('.//AutomationEnvelope/Automation/Events') if master is not None else ():
            for event in events:
                beat = float(event.get('Time', '0'))
                song = self._song_at(beat) if beat >= 0 else None
                if song is not None:
                    event.set('Time', fmt(self._tempo_position(song)))

    def _seconds(self, start: float, end: float) -> float:
        points = [(self._tempo_position(song), song.bpm) for song in self.layout.songs]
        points[0] = (-math.inf, points[0][1])
        total = 0.0
        for index, (beat, bpm) in enumerate(points):
            stop = points[index + 1][0] if index + 1 < len(points) else math.inf
            total += max(0.0, min(end, stop) - max(start, beat)) * 60.0 / bpm
        return total

    # -- pads and levels ---------------------------------------------------------------------

    def _pad_file(self, key: Optional[str]) -> Optional[Path]:
        folder = Path(self.service.config.pads_folder).expanduser() if self.service.config.pads_folder else None
        target = normalize_key_token(re.sub(r'm(in(or)?)?$', '', (key or '').strip()))
        if folder is None or target is None or not folder.is_dir():
            return None
        for path in sorted(folder.iterdir()):
            match = re.search(r'key of ([a-g][b#]?)\b', path.stem, re.IGNORECASE)
            if (match and not path.name.startswith('.') and path.suffix.lower() in {'.mp3', '.wav', '.aif', '.aiff', '.m4a'}
                    and normalize_key_token(match.group(1)) == target):
                return path
        return None

    def _build_pads(self) -> None:
        tracks = self._named('PAD TRACK', 'AudioTrack')
        if not tracks:
            return
        songs = self.layout.songs
        spans: List[dict] = []
        for index, song in enumerate(songs):
            path = self._pad_file(song.key)
            if path is None:
                self.notes.append(f"{song.title}: no pad found for key {song.key or 'unknown'}.")
            opens = index == 0 or song.block != songs[index - 1].block
            closes = index == len(songs) - 1 or songs[index + 1].block != song.block
            end = song.start + song.length
            if index == len(songs) - 1:
                tail, fade_out = end + 8, 6.0
            elif closes:
                tail, fade_out = end + 42, 16.0
            else:
                tail, fade_out = end + 3.5, 9.6
            if not opens and spans and spans[-1]['path'] == path and path is not None and (
                    self._seconds(spans[-1]['start'], tail) <= self.service._get_wav_metadata(path)[2]):
                spans[-1].update(end=tail, fade_out=fade_out)
                continue
            if index == 0:
                start, fade_in = song.start - 8, 6.66
            elif opens:
                start, fade_in = self.layout.pads[song.block - 1], 105.0
            else:
                start, fade_in = song.start, 4.9
            spans.append(dict(path=path, start=start, end=tail, fade_in=fade_in, fade_out=fade_out))

        placed: Dict[int, List[ET.Element]] = {}
        for number, span in enumerate(s for s in spans if s['path'] is not None):
            seconds = self._seconds(span['start'], span['end'])
            clip = self._new_audio(span['path'], span['start'], seconds, songs[0].bpm, span['end'] - span['start'])
            put(clip, 'Color', 69)
            for side in ('in', 'out'):
                put(clip, f'Fades/Fade{side.title()}Length', float(span[f'fade_{side}']))
                put(clip, f'Fades/IsDefaultFade{side.title()}', False)
            order = [(number + offset) % len(tracks) for offset in range(len(tracks))]
            slot = next((i for i in order if all(
                float(get(other, 'CurrentEnd')) <= span['start'] for other in placed.get(i, []))), None)
            if slot is None:
                self.notes.append(f"Not enough PAD TRACKs for {span['path'].stem}.")
                continue
            placed.setdefault(slot, []).append(clip)
        for index, track in enumerate(tracks):
            if index in placed:
                self._replace_clips(track, placed[index])
            elif placed:
                self.tracks.remove(track)

    def _balance(self) -> None:
        targets = self.service.config.loudness_targets or {}
        per_bus: Dict[str, List[Tuple[int, List[StemSlice]]]] = {}
        for (bus, _, index), slices in self.bus_slices.items():
            per_bus.setdefault(bus, []).append((index, slices))
        for bus, entries in per_bus.items():
            kind = self.bus_kinds[bus].most_common(1)[0][0]
            if kind not in targets or len(entries) < 2:
                continue
            for index, slices in entries:
                gain = self._gain_for(bus, self.layout.songs[index].title, slices, float(targets[kind]))
                fader = self._bus_group(bus, index)
                if gain is None or fader is None:
                    continue
                fader.set('Value', fmt(min(MAX_FADER, float(fader.get('Value')) * gain)))
        if 'guide' in targets and len(self.guide_clips) > 1:
            for index, clips in self.guide_clips.items():
                if not clips:
                    continue
                song = self.layout.songs[index]
                seconds = float(get(clips[0], 'Loop/LoopEnd'))
                path = Path(get(clips[0], 'SampleRef/FileRef/Path'))
                gain = self._gain_for('Guide', song.title, [StemSlice(path, 0.0, seconds)], float(targets['guide']))
                for clip in clips if gain else ():
                    put(clip, 'SampleVolume', float(get(clip, 'SampleVolume')) * gain)

    def _gain_for(self, bus: str, title: str, slices: List[StemSlice], target: float) -> Optional[float]:
        try:
            level = measure(slices)
        except (OSError, ValueError) as exc:
            self.notes.append(f"{title}: could not measure the {bus} level ({exc}); left as is.")
            return None
        if level is None:
            return None
        wanted = target - level.lufs
        change = max(MIN_CHANGE_DB, min(MAX_CHANGE_DB, wanted, max(0.0, PEAK_CEILING_DB - level.peak_db)))
        change = round(change * 2) / 2
        logger.info(f"Level {bus} / {title}: {level.lufs:.1f} LUFS, {change:+.1f} dB")
        if abs(wanted - change) > 1.5:
            side = 'below' if wanted > change else 'above'
            self.notes.append(f"{title}: {bus} is still {abs(wanted - change):.0f} dB {side} the other songs "
                              "after Rider's largest adjustment.")
        return 10 ** (change / 20)

    def _bus_group(self, bus: str, index: int) -> Optional[ET.Element]:
        """The fader of a song's sub-group."""
        for track in self.tracks.findall('AudioTrack'):
            clips = self._clips(track)
            if self._bus_name(track) == bus and clips and float(clips[0].get('Time')) == self.layout.songs[index].start:
                return self.groups[get(track, 'TrackGroupId')].find('DeviceChain/Mixer/Volume/Manual')
        return None


def clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"
