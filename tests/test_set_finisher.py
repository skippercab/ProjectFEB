"""Offline tests for guide cue reading and the finished weekend layout, using generated audio."""

import collections
import gzip
import struct
import wave
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from projectfeb.core.config import AbletonConfig, MultitracksConfig, PlanningCenterConfig, default_output_buses
from projectfeb.services import ableton_service as ableton_module
from projectfeb.services.ableton_service import AbletonService
from projectfeb.services.audio_io import read_wav, resample
from projectfeb.services import guide_cues
from projectfeb.services.guide_cues import GuideCueReader, detect_meter, section_from_text, session_sections
from projectfeb.services.loudness import StemSlice, measure
from projectfeb.services.multitracks_service import AudioStem, MultitracksService, StemMatch
from projectfeb.services.pco_service import PCOArrangement, PCOSong, PlanningCenterService, describe_sections
from projectfeb.services.set_finisher import is_live_part

TEMPLATE = Path(__file__).resolve().parents[1] / "template" / "riderBaseTemplate.als"
RATE = 16000
WORDS = ["Intro", "Verse 1", "Verse 2", "Chorus", "Bridge", "Ending", "Vamp", "Softly"]


def write_wav(path, samples, width=2, rate=RATE):
    path.parent.mkdir(parents=True, exist_ok=True)
    scale = np.clip(samples, -1, 1) * (2 ** (8 * width - 1) - 1)
    raw = scale.astype("<i4").view(np.uint8).reshape(-1, 4)[:, :width].tobytes()
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(width)
        handle.setframerate(rate)
        handle.writeframes(raw)


def spoken(word):
    """A repeatable 'voice' for a word: a unique sequence of tone clusters."""
    rng = np.random.default_rng(sum(ord(c) * (i + 7) for i, c in enumerate(word)))
    t = np.arange(int(0.08 * RATE)) / RATE
    parts = [sum(np.sin(2 * np.pi * f * t) for f in rng.uniform(200, 3500, 3)) / 6 for _ in range(8)]
    return np.concatenate(parts)


def guide_audio(cues, beats, bpm):
    audio = np.zeros(int(beats * 60 / bpm * RATE))
    for beat, word in cues:
        start = int(beat * 60 / bpm * RATE)
        audio[start:start + len(spoken(word))] = spoken(word)
    return audio


CUES_44 = [(4, "Intro"), (20, "Verse 1"), (52, "Chorus"), (84, "Verse 2"), (116, "Chorus"),
           (148, "Chorus"), (180, "Bridge"), (212, "Chorus"), (244, "Chorus"), (276, "Ending")]
CUES_68 = [(27, "Verse 1"), (51, "Chorus"), (99, "Verse 2"), (123, "Chorus"), (171, "Bridge"),
           (195, "Chorus"), (243, "Ending")]


@pytest.fixture
def folders(tmp_path):
    for word in WORDS:
        write_wav(tmp_path / "words" / f"English Female - {word}.wav", spoken(word))
    for number, key in ((4, "C"), (6, "D"), (11, "G")):
        write_wav(tmp_path / "pads" / f"{number:02d} - Key of {key} Pads.wav", np.full(8000 * 1500, 0.01), rate=8000)
    write_wav(tmp_path / "countdown" / "C_2026_COUNTDOWN.wav", np.full(8000 * 303, 0.01), rate=8000)
    return tmp_path


def make_service(folders, **overrides):
    settings = dict(template_path=str(TEMPLATE), output_folder=str(folders / "out"),
                    countdown_folder=str(folders / "countdown"), pads_folder=str(folders / "pads"),
                    guide_words_folder=str(folders / "words"))
    service = AbletonService(AbletonConfig(**{**settings, **overrides}))
    service._get_guide_transcription_model = lambda: None
    service._prompt_for_song_source_key = lambda *args, **kwargs: None  # never open a window from a test
    return service


def make_set(folders, specs):
    """specs: (key, meter told by Planning Center, cues, starts a new block)"""
    songs, matches = [], {}
    for index, (key, meter, cues, after_break) in enumerate(specs, 1):
        title, bpm = f"Song {index}", 120
        beats = cues[-1][0] + 40
        folder = folders / "stems" / title
        write_wav(folder / "Guide.wav", guide_audio(cues, beats, bpm), width=3 if index % 2 else 2)
        stems = [AudioStem(folder / "Guide.wav", "Guide.wav", "guide", title)]
        tone = np.sin(np.arange(int(beats * 60 / bpm * RATE)) * 2 * np.pi * 440 / RATE)
        for name, kind, level in (("Drums", "perc", .3), ("Loop", "perc", .04 * index), ("EG 1", "strings", .1),
                                  ("Piano", "keys", .1), ("Keys 1", "keys", .1), ("BGVS", "vocals", .1)):
            write_wav(folder / f"{name}.wav", tone * level)
            stems.append(AudioStem(folder / f"{name}.wav", f"{name}.wav", kind, title))
        matches[title] = StemMatch(title, stems, 1.0)
        songs.append(PCOSong(id=str(index), title=title, key_name=key, after_break=after_break,
                             arrangement=PCOArrangement(str(index), ["Intro", "Verse", "Chorus"], bpm, meter)))
    return songs, matches


def generate(service, songs, matches):
    path = service.generate_setlist("Test", datetime(2027, 1, 10), matches, songs)
    with gzip.open(path) as handle:
        return ET.parse(handle).getroot().find("LiveSet")


def value(elem, path):
    return elem.find(path).get("Value")


def named(liveset, name):
    return [t for t in liveset.find("Tracks") if value(t, "Name/EffectiveName") == name]


def clips(track, tag="AudioClip"):
    return sorted(track.iter(tag), key=lambda c: float(c.get("Time")))


def locators(liveset):
    return sorted((float(value(l, "Time")), value(l, "Name")) for l in liveset.findall("Locators/Locators/Locator"))


def assert_sound(liveset):
    """Things Live rejects or plays wrongly: duplicate ids, overlaps, clips past the end of a file."""
    ids = [e.get("Id") for e in liveset.iter() if e.tag in ("AutomationTarget", "Pointee")
           or e.tag.endswith("ModulationTarget") or e.tag.startswith("ControllerTargets.")]
    assert not [i for i, n in collections.Counter(ids).items() if n > 1]
    assert max(map(int, ids)) < int(value(liveset, "NextPointeeId"))
    for track in liveset.find("Tracks"):
        for tag in ("AudioClip", "MidiClip"):
            end = -1.0
            for clip in clips(track, tag):
                start, stop = float(value(clip, "CurrentStart")), float(value(clip, "CurrentEnd"))
                assert float(clip.get("Time")) == start and end <= start < stop, value(track, "Name/EffectiveName")
                end = stop
                if tag == "AudioClip" and value(clip, "IsWarped") == "false":
                    seconds = int(value(clip, "SampleRef/DefaultDuration")) / int(value(clip, "SampleRef/DefaultSampleRate"))
                    assert float(value(clip, "Loop/LoopEnd")) <= seconds + 0.02


FOUR = [("C", "4/4", CUES_44, False), ("C", "4/4", CUES_44, False), ("G", "4/4", CUES_44, True), ("D", "4/4", CUES_68, False)]


def test_four_song_set_is_ready_to_play(folders):
    songs, matches = make_set(folders, FOUR)
    service = make_service(folders)
    liveset = generate(service, songs, matches)
    assert_sound(liveset)

    s1, s2 = 598.0, 598.0 + 276 + 16                    # 303 s at 120 BPM, less the two-bar count-in
    end2 = s2 + 276 + 8 + 60                            # ending + 2 bars, then 15 bars of vamp
    pad = end2 + 232
    s3 = pad + 256
    s4 = s3 + 292
    assert locators(liveset) == [
        (0, "Countdown"), (s1, "1) Song 1 (C)"), (s2, "2) Song 2 (C)"), (s2 + 288 + 20, "LOOP"),
        (pad, "PAD"), (pad + 128, "LOOP"), (s3, "3) Song 3 (G)"), (s4, "4) Song 4 (D)"), (s4 + 252 + 15, "LOOP")]

    markers = [(float(c.get("Time")), value(c, "Name")) for c in clips(named(liveset, "Markers")[0], "MidiClip")]
    assert [(m[0] - s1, m[1]) for m in markers[:4]] == [(0, "Intro"), (20, "Verse 1"), (52, "Chorus"), (84, "Verse 2")]
    assert all(float(value(c, "Loop/LoopEnd")) < 60 for c in clips(named(liveset, "Markers")[0], "MidiClip"))
    assert (s4 + 27, "Verse 1") in markers

    # Planning Center said 4/4; the guide counts 6/8.
    assert songs[3].arrangement.meter == "6/8"
    assert any("6/8" in note for note in service.finish_notes)


def test_loops_keep_playable_stems_but_never_vocals(folders):
    songs, matches = make_set(folders, FOUR)
    liveset = generate(make_service(folders), songs, matches)
    for song, looped in (("Song 1", False), ("Song 2", True), ("Song 3", False), ("Song 4", True)):
        for stem, live in (("Loop", False), ("EG 1", False), ("Keys 1", False), ("BGVS", False), ("Drums", True), ("Piano", True)):
            parts = clips(named(liveset, f"{song} - {stem}")[0])
            expected = 2 if looped and not live and stem != "BGVS" else 1
            assert len(parts) == expected, (song, stem)
            assert {value(c, "Disabled") for c in parts} == {"true" if live else "false"}


def test_loop_note_fires_just_before_the_repeat(folders):
    songs, matches = make_set(folders, FOUR)
    liveset = generate(make_service(folders), songs, matches)
    loops = [beat for beat, name in locators(liveset) if name == "LOOP"]
    fired = [float(c.get("Time")) + 60 - float(value(c, "Loop/StartRelative"))
             for c in clips(named(liveset, "LOOP COMS")[0], "MidiClip")]
    assert [f - l for f, l in zip(fired, loops)] == [30.5, 52.5, 22.5]


@pytest.mark.parametrize("finish", [True, False])
def test_view_opens_ready_to_read(folders, finish):
    songs, matches = make_set(folders, FOUR[:2])
    liveset = generate(make_service(folders, finish_sets=finish), songs, matches)
    assert_sound(liveset)
    assert value(liveset, "AutomationMode") == "false"
    for track in liveset.find("Tracks"):
        assert value(track, "TrackUnfolded") == "true", value(track, "Name/EffectiveName")
        height = "51" if track.tag == "GroupTrack" else "34" if value(track, "Name/EffectiveName") == "PAD TRACK" else "17"
        assert {lane.get("Value") for lane in track.iter("LaneHeight")} == {height}
    end = max(float(value(c, "CurrentEnd")) for tag in ("AudioClip", "MidiClip") for c in liveset.iter(tag))
    shown = float(value(liveset, "SequencerNavigator/BeatTimeHelper/CurrentZoom")) * 1142
    assert end < shown < end * 1.05
    assert value(named(liveset, "LOOP COMS")[0], "DeviceChain/MidiOutputRouting/Target") == "MidiOut/External.Dev:IAC Driver/10"
    # Every click sound the set refers to travels with it.
    sounds = {f.get("Value") for f in liveset.iter("Path") if f.get("Value").endswith(".aif")}
    assert any("PERCUSSION" in s for s in sounds) and all(Path(s).exists() for s in sounds)


def test_solo_mapping_only_on_click_and_pads(folders):
    songs, matches = make_set(folders, FOUR)
    liveset = generate(make_service(folders), songs, matches)
    mapped = [value(t, "Name/EffectiveName") for t in liveset.find("Tracks")
              if t.find("DeviceChain/Mixer/HeadKeyMidi") is not None
              and (value(t, "DeviceChain/Mixer/HeadKeyMidi/PersistentKeyString")
                   or value(t, "DeviceChain/Mixer/HeadKeyMidi/NoteOrController") != "-1")]
    assert sorted(mapped) == ["MIDI CLICK", "PADS"]


def test_buses_match_between_songs(folders):
    songs, matches = make_set(folders, FOUR)
    liveset = generate(make_service(folders), songs, matches)
    tracks = {t.get("Id"): t for t in liveset.find("Tracks")}
    levels = []
    for index in range(1, 5):
        track = named(liveset, f"Song {index} - Loop")[0]
        fader = float(value(tracks[value(track, "TrackGroupId")], "DeviceChain/Mixer/Volume/Manual"))
        levels.append(20 * np.log10(0.04 * index * fader))
    assert max(levels) - min(levels) <= 0.51


def test_keys_are_matched_whatever_the_bus_is_called(folders):
    for name in ("Keys", "Keys/Synth", "Pianos"):
        buses = default_output_buses()
        next(b for b in buses if "keys" in b["tags"])["name"] = name
        songs, matches = make_set(folders, FOUR)
        liveset = generate(make_service(folders, output_buses=buses), songs, matches)
        tracks = {t.get("Id"): t for t in liveset.find("Tracks")}
        group = tracks[value(named(liveset, "Song 1 - Keys 1")[0], "TrackGroupId")]
        assert float(value(group, "DeviceChain/Mixer/Volume/Manual")) != 1.0


@pytest.mark.parametrize("breaks", [[False], [False, False, True], [False, False, True, False, False, True],
                                    [False, True, False, False, True, False, False], [False, True, True, True]])
def test_other_set_sizes(folders, breaks):
    songs, matches = make_set(folders, [("CGD"[i % 3], "4/4", CUES_44, b) for i, b in enumerate(breaks)])
    liveset = generate(make_service(folders), songs, matches)
    assert_sound(liveset)
    names = [name for _, name in locators(liveset)]
    assert names.count("PAD") == sum(breaks)
    assert names.count("LOOP") == 2 * sum(breaks) + 1
    assert [n[:2] for n in names if n[1] == ")"] == [f"{i})" for i in range(1, len(breaks) + 1)]


def test_unreadable_guide_and_missing_folders_still_produce_a_set(folders):
    songs, matches = make_set(folders, FOUR)
    service = make_service(folders, guide_words_folder=str(folders / "none"), pads_folder=str(folders / "none"),
                           countdown_folder=str(folders / "none"))
    liveset = generate(service, songs, matches)
    assert_sound(liveset)
    assert any("could not read the guide" in note for note in service.finish_notes)
    assert any("no pad found" in note for note in service.finish_notes)


def test_failure_keeps_the_plain_layout(folders, monkeypatch):
    songs, matches = make_set(folders, FOUR)
    plain = locators(generate(make_service(folders, finish_sets=False), songs, matches))
    monkeypatch.setattr(ableton_module.SetFinisher, "_balance", lambda self: 1 / 0)
    service = make_service(folders)
    assert locators(generate(service, songs, matches)) == plain
    assert "plain layout" in service.finish_notes[-1]


def test_other_voice_uses_speech_recognition(folders):
    write_wav(folders / "guide.wav", guide_audio([(b, f"other {w}") for b, w in CUES_44], 316, 120))
    said = iter([w for _, w in CUES_44])
    analysis = GuideCueReader(folders / "words").analyze(folders / "guide.wav", 120, lambda audio: next(said))
    assert [(c.beat, c.name) for c in analysis.cues] == [(float(b), w) for b, w in CUES_44]
    assert GuideCueReader(folders / "words").analyze(folders / "guide.wav", 120) is None


def test_late_cue_snaps_to_the_barline(folders):
    late = CUES_44[:-1] + [(276.5, "Ending")]
    write_wav(folders / "guide.wav", guide_audio(late, 316, 120))
    assert GuideCueReader(folders / "words").analyze(folders / "guide.wav", 120).cues[-1].beat == 276


def test_names_from_speech():
    assert section_from_text("Prechorus two") == "Pre Chorus 2"
    assert section_from_text("Verse 1, 2, 3, 4") == "Verse"
    assert section_from_text("Entro. Two. Three.") == "Intro"
    assert section_from_text("Three, four") is None


def test_meter_from_cue_spacing():
    assert detect_meter([b for b, _ in CUES_68]) == "6/8"
    assert detect_meter([b for b, _ in CUES_44]) == "4/4"
    assert detect_meter([0, 12, 24, 36, 48, 60]) is None


def test_24_bit_audio_and_loudness(tmp_path):
    tone = 0.1 * np.sin(np.arange(48000 * 4) * 2 * np.pi * 1000 / 48000)
    write_wav(tmp_path / "a.wav", tone, width=3, rate=48000)
    samples, rate = read_wav(tmp_path / "a.wav")
    assert rate == 48000 and np.allclose(samples[:, 0], tone, atol=1e-5)
    # A mono file plays on both sides: -20 dBFS peak at 1 kHz is -20 LUFS in stereo.
    assert measure([StemSlice(tmp_path / "a.wav", 0, 4)]).lufs == pytest.approx(-20.0, abs=0.15)
    assert len(resample(samples[:, 0], 48000, 8000)) == 32000
    frames = struct.pack("<i", 1000 * 256)[1:] * 10
    assert AbletonService._calculate_rms(frames + b"\0", 3) == 1000


@pytest.mark.parametrize("label,live", [("Drums", True), ("BASS", True), ("Synth Bass", False), ("AG 2", True),
                                        ("AG 3", False), ("PIANO MAIN", True), ("KY PIANO LOW", False),
                                        ("KEYS (Mute these)", True), ("LEAD VOX", True), ("BGVS", False),
                                        ("Loop", False), ("PERC", False), ("Drums (Live)", True), ("Live Drums", True),
                                        ("Aux Drums (Live)", False), ("Perc (Live)", False)])
def test_live_parts(label, live):
    assert is_live_part(label) is live


@pytest.mark.parametrize("name,kind", [("KY LEAD 2 - Only My God Can", "keys"), ("LV FX - Song", "vocals"),
                                       ("VX HARM - Song", "vocals"), ("ARP - Bless The Lord", "keys"),
                                       ("GTR LEAD - Sky", "strings")])
def test_stem_abbreviations(name, kind):
    assert MultitracksService(MultitracksConfig())._detect_stem_type(name) == kind


def test_plan_marks_songs_after_a_break(monkeypatch):
    def item(kind, length, song=None):
        return {"id": "x", "attributes": {"item_type": kind, "length": length},
                "relationships": {"song": {"data": {"id": song} if song else None}}}

    class Response:
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: {"data": [
            item("item", 300), item("song", 300, "a"), item("header", 0), item("item", 0), item("song", 300, "b"),
            item("item", 1800), item("song", 300, "c")]})

    service = PlanningCenterService(PlanningCenterConfig())
    monkeypatch.setattr(service.session, "get", lambda url: Response)
    monkeypatch.setattr(service, "_get_song_details", lambda song_id: PCOSong(id=song_id, title=song_id))
    assert [s.after_break for s in service._get_songs_from_plan("1")] == [False, False, True]


# Real orders of service: (type, length, title); a lone letter is a song.
SUNDAY = ["a", "b", ("header", 0, "Welcome"), ("item", 120, "Greeting"), ("item", 1800, "Message"), "c", "d", ("item", 120, "Closing")]
FIRST_WEDNESDAY = [("item", 0, "***REHEARSAL TRACKS***"), "a", ("item", 300, "Pastoral Greeting"), "b", "c", "d",
                   ("item", 0, "Goodness of God Tag"), ("item", 30, "Pastoral Transition"), ("item", 1200, "Message"), "e", "f", "g"]
SISTERHOOD = [("item", 0, "Opening - Host"), "a", "b", "c", ("item", 0, "Message - Speaker"), "d", ("item", 0, "Close Out - Host")]
TAG_AND_NOTE = ["a", ("item", 0, "I Speak Jesus Tag"), "b", ("item", 0, "Note: Message files"), ("header", 0, "Message"), "c"]


@pytest.mark.parametrize("order,sections", [(SUNDAY, [2, 2]), (FIRST_WEDNESDAY, [1, 3, 3]), (SISTERHOOD, [3, 1]),
                                            (["a", "b", ("item", 60, "Talk"), "c", "d", "e", "f", ("item", 0, "Prayer"), "g", "h"], [2, 4, 2]),
                                            (TAG_AND_NOTE, [3])])
def test_sections_follow_the_order_of_service(monkeypatch, order, sections):
    items = [{"id": "x", "attributes": {"item_type": "song", "length": 300, "title": i},
              "relationships": {"song": {"data": {"id": i}}}} if isinstance(i, str) else
             {"id": "x", "attributes": dict(zip(("item_type", "length", "title"), i)), "relationships": {}} for i in order]

    class Response:
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: {"data": items})

    service = PlanningCenterService(PlanningCenterConfig())
    asked = []
    monkeypatch.setattr(service.session, "get", lambda url: asked.append(url) or Response)
    monkeypatch.setattr(service, "_get_song_details", lambda song_id: PCOSong(id=song_id, title=song_id))
    songs = service._get_songs_from_plan("1")
    counts = []
    for song in songs:
        if not counts or song.after_break:
            counts.append(0)
        counts[-1] += 1
    assert counts == sections
    assert "per_page=100" in asked[0]
    assert describe_sections(songs)[0] == f"Sections: {' + '.join(map(str, sections))} songs"


def test_four_songs_without_a_speaking_moment_stay_together(folders):
    songs, matches = make_set(folders, [(key, meter, cues, False) for key, meter, cues, _ in FOUR])
    service = make_service(folders)
    names = [name for _, name in locators(generate(service, songs, matches))]
    assert "PAD" not in names and names.count("LOOP") == 1
    assert any("no speaking moment" in note for note in service.finish_notes)


def test_version_after_the_key_is_not_part_of_the_title(tmp_path):
    for folder in ("I Speak Jesus (Eb) [74] - Live", "The Blood (A) [74] - NCH", "The Blood (G) [74]",
                   "Give Me Jesus (G) [71] - Bethel", "Give Me Jesus, Slow Response (F) [73] - UPPERROOM"):
        write_wav(tmp_path / folder / f"Piano - {folder}.wav", np.zeros(100))
    service = MultitracksService(MultitracksConfig(stems_folder=str(tmp_path)))
    wanted = {"I Speak Jesus": "I Speak Jesus (Eb) [74] - Live", "I Speak Jesus (Live)": "I Speak Jesus (Eb) [74] - Live",
              "The Blood": "The Blood (G) [74]", "The Blood - NCH": "The Blood (A) [74] - NCH",
              "Give Me Jesus": "Give Me Jesus (G) [71] - Bethel",
              "Give Me Jesus, Slow Response": "Give Me Jesus, Slow Response (F) [73] - UPPERROOM"}
    found = service.find_stems_for_songs(list(wanted))
    assert {title: {s.path.parent.name for s in match.stems} for title, match in found.items()} == {
        title: {folder} for title, folder in wanted.items()}


def test_song_title_never_decides_a_stem_group(tmp_path):
    for folder, stem in (("Christ Be Magnified (Ab) [72]", "Baritone"), ("I Speak Jesus (Eb) [74] - Live", "Lap Steel"),
                         ("I Speak Jesus (Eb) [74] - Live", "Piano")):
        write_wav(tmp_path / folder / f"{stem} - {folder}.wav", np.zeros(100))
    service = MultitracksService(MultitracksConfig(stems_folder=str(tmp_path)))
    types = {s.filename.split(" - ")[0]: s.stem_type for s in service._discover_all_stems()}
    assert types == {"Baritone": "unknown", "Lap Steel": "unknown", "Piano": "keys"}  # unknown: Rider asks once


def test_direction_before_the_barline_does_not_hide_the_section(folders):
    write_wav(folders / "words" / "English Female - Tag.wav", spoken("Tag"))
    write_wav(folders / "words" / "English Female - Hits.wav", spoken("Hits"))
    cues = CUES_44[:6] + [(180, "Tag"), (186, "Hits"), (188, "Chorus"), (228, "Tag"), (250, "Bridge"), (252, "Hits"), (276, "Ending")]
    path = folders / "Guide.wav"
    write_wav(path, guide_audio(cues, 300, 102))
    read = GuideCueReader(folders / "words").analyze(path, 102)
    assert [(c.beat, c.name) for c in read.cues][6:] == [(180, "Tag"), (188, "Chorus"), (228, "Tag"),
                                                         (250, "Bridge"), (276, "Ending")]


@pytest.mark.parametrize("finish", [True, False])
def test_stem_tempo_beats_planning_center(folders, finish):
    songs, matches = make_set(folders, FOUR[:2])
    for stem in matches["Song 1"].stems:
        stem.folder = "/Stems/Song 1 (Db) [120] - SW"
    songs[0].arrangement.bpm = 98
    songs[1].arrangement.bpm = 120
    service = make_service(folders, finish_sets=finish)
    liveset = generate(service, songs, matches)
    assert_sound(liveset)
    tempos = {e.get("Value") for e in liveset.find("MasterTrack").iter("FloatEvent")}
    assert "120.0" in tempos and "98.0" not in tempos
    assert any("98 BPM" in note and "Rider used 120" in note for note in service.finish_notes)
    assert not any(note.startswith("Song 2") and "BPM" in note for note in service.finish_notes)


def test_pad_restarts_when_its_file_is_too_short(folders):
    for pad in (folders / "pads").glob("*.wav"):
        write_wav(pad, np.full(8000 * 250, 0.01), rate=8000)
    songs, matches = make_set(folders, [("C", "4/4", CUES_44, False)] * 3)
    liveset = generate(make_service(folders), songs, matches)
    assert_sound(liveset)
    pads = sorted((c for t in named(liveset, "PAD TRACK") for c in clips(t)), key=lambda c: float(c.get("Time")))
    starts = [beat for beat, name in locators(liveset) if name[1] == ")"]
    assert len(pads) == 3
    for clip, start in zip(pads, starts):                 # nothing falls silent before the next song
        assert float(clip.get("Time")) <= start
        assert float(value(clip, "CurrentEnd")) >= start + 276


def test_bridge_is_looped_when_the_guide_never_calls_a_chorus(folders):
    cues = [(4, "Intro"), (20, "Verse 1"), (84, "Verse 2"), (148, "Bridge"), (212, "Verse 1"), (276, "Ending")]
    songs, matches = make_set(folders, [("C", "4/4", cues, False)])
    service = make_service(folders)
    liveset = generate(service, songs, matches)
    assert_sound(liveset)
    assert [name for _, name in locators(liveset)].count("LOOP") == 1
    assert len(clips(named(liveset, "Song 1 - Loop")[0])) == 2
    assert any("uses the bridge" in note for note in service.finish_notes)


@pytest.mark.parametrize("place", ["MultiTracks", ""])
@pytest.mark.parametrize("ending", ["", " - Live"])
def test_live_version_does_not_turn_stems_into_percussion(tmp_path, place, ending):
    folder = "I Got Saved (Db) [82] - Live"
    kinds = {"Guide": "guide", "Click Track": "guide", "Drums (Live)": "perc", "Keys (Live)": "keys", "Bass (Live)": "bass",
             "EG 1": "strings", "AG Group": "strings", "Choir 1": "vocals", "Synth Pad": "keys", "Organ": "keys"}
    for name in kinds:
        write_wav(tmp_path / folder / place / f"{name} - I Got Saved (Db) [82]{ending}.wav", np.zeros(100))
    service = MultitracksService(MultitracksConfig(stems_folder=str(tmp_path)))
    stems = service.find_stems_for_songs(["I Got Saved"])["I Got Saved"].stems
    assert {s.filename.split(" - ")[0]: s.stem_type for s in stems} == kinds


def write_session(path, sections):
    rows = "".join(f'<Locator><Time Value="{beat}"/><Name Value="{name}"/></Locator>' for beat, name in sections)
    path.write_bytes(gzip.compress(f"<Ableton><LiveSet>{rows}</LiveSet></Ableton>".encode()))


SESSION = [(-0.0, "Count Off"), (8, "Intro"), (24, "Verse 1"), (56, "Chorus"), (64, "Post-Chorus 1"), (72, "Refrain"),
           (104, "Bridge 1"), (136, "Chorus"), (144, "Post-Chorus 1"), (152, "Refrain"), (184, "Ending"), (200, " ")]


def test_song_session_names_the_sections_the_guide_voice_hides(folders):
    # The guide speaks at the right moments, but only two words match the cue samples.
    cues = [(beat - 4, name if name in ("Intro", "Ending") else f"odd {i}") for i, (beat, name) in enumerate(SESSION[1:-1])]
    songs, matches = make_set(folders, [("C", "4/4", cues, False)])
    write_session(folders / "stems" / "Song 1" / "Song 1.als", SESSION)
    service = make_service(folders)
    liveset = generate(service, songs, matches)
    assert_sound(liveset)
    start = next(beat for beat, name in locators(liveset) if name.startswith("1)"))
    markers = [(float(c.get("Time")) - start, value(c, "Name")) for c in clips(named(liveset, "Markers")[0], "MidiClip")]
    assert [(20, "Verse 1"), (52, "Chorus"), (60, "Post Chorus 1"), (68, "Refrain")] == markers[1:5]
    assert [name for _, name in locators(liveset)].count("LOOP") == 1      # chorus, post chorus and refrain together
    assert len(clips(named(liveset, "Song 1 - Loop")[0])) == 3             # the song, then eight bars twice


def test_session_for_another_arrangement_is_ignored(folders):
    songs, matches = make_set(folders, [("C", "4/4", CUES_44, False)])
    write_session(folders / "stems" / "Song 1" / "Song 1.als", [(b + 1.5, n) for b, n in SESSION])
    liveset = generate(make_service(folders), songs, matches)
    assert (52, "Chorus") in [(float(c.get("Time")) - next(b for b, n in locators(liveset) if n[0] == "1"), value(c, "Name"))
                              for c in clips(named(liveset, "Markers")[0], "MidiClip")]


def test_unreadable_session_is_skipped(tmp_path):
    (tmp_path / "Song.als").write_bytes(b"not a session")
    assert session_sections(tmp_path) == []


def test_guide_is_read_from_audio_alone_with_the_shipped_fingerprints(tmp_path):
    known = GuideCueReader(None)                          # no cue word folder on this Mac
    assert {"Verse 1", "Chorus", "Chorus 1"} <= set(known.words)
    assert any(name.startswith("Chorus#") for name in known.words) and any(name.startswith("Refrain#") for name in known.words)
    # Words of the other cue voices, including one MultiTracks never says.
    assert any(name.startswith("Channel#") for name in known.words)
    assert guide_cues.section_from_text("Channel 2 3 4") == "Channel"


def test_another_recording_of_a_word_is_the_same_section(tmp_path):
    words = {"Intro": "Intro", "Verse 1": "Verse 1", "Chorus": "Chorus", "Chorus#1": "other take", "Ending": "Ending"}
    np.savez(tmp_path / "words.npz", **{n: guide_cues._spectrogram(resample(spoken(v), RATE, guide_cues.RATE)) for n, v in words.items()})
    reader = GuideCueReader(None, tmp_path / "words.npz")
    cues = [(3, "Intro"), (15, "Verse 1"), (39, "Chorus"), (63, "Verse 1"), (87, "other take"), (111, "Ending")]
    write_wav(tmp_path / "Guide.wav", guide_audio(cues, 130, 120))
    analysis = reader.analyze(tmp_path / "Guide.wav", 120)
    assert [(c.beat, c.name) for c in analysis.cues] == [(b, n.replace("other take", "Chorus")) for b, n in cues]
    assert analysis.coverage == 1.0

    # Mostly unknown words: say so rather than show a few wrong markers.
    write_wav(tmp_path / "Odd.wav", guide_audio([(b, n if b in (3, 63) else f"odd {b}") for b, n in cues], 126, 120))
    assert reader.analyze(tmp_path / "Odd.wav", 120) is None
