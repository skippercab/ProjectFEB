import gzip
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from projectfeb.core.config import AbletonConfig
from projectfeb.services.ableton_service import AbletonService
from projectfeb.services.pco_service import PCOArrangement, PCOSong


TEMPLATE = Path(__file__).resolve().parents[1] / "template" / "riderBaseTemplate.als"


@pytest.fixture
def service_and_tree(tmp_path):
    service = AbletonService(AbletonConfig(template_path=str(TEMPLATE), output_folder=str(tmp_path)))
    with gzip.open(TEMPLATE, "rb") as source:
        tree = ET.parse(source)
    service._extract_template_midi_clip(tree.getroot())
    return service, tree


def make_songs(meters):
    return [
        PCOSong(
            id=str(index),
            title=f"Song {index}",
            key_name="C",
            arrangement=PCOArrangement(id=str(index), sequence=[], bpm=120, meter=meter),
        )
        for index, meter in enumerate(meters, 1)
    ]


def track_named(liveset, name):
    return next(track for track in liveset.find("Tracks") if track.find("Name/EffectiveName").get("Value") == name)


def test_generated_cues_use_song_meter_and_bridge_routing(service_and_tree, tmp_path):
    service, tree = service_and_tree
    songs = make_songs(["4/4", "6/8", "4/4"])
    service._populate_setlist(tree, "Test", {}, songs, tmp_path / "test.als")
    liveset = tree.getroot().find("LiveSet")
    tracks = liveset.find("Tracks")
    loop_track = track_named(liveset, "LOOP COMS")
    cue_track = track_named(liveset, "MIDI CUES")
    assert list(tracks).index(cue_track) == list(tracks).index(loop_track) + 1

    routing = cue_track.find(".//MidiOutputRouting")
    assert routing.find("Target").get("Value") == "MidiOut/External.Dev:Network (SMC MIDI NETWORK BRIDGE)/10"
    assert routing.find("UpperDisplayString").get("Value") == "Network (SMC MIDI NETWORK BRIDGE)"
    assert routing.find("LowerDisplayString").get("Value") == "Ch. 11"
    assert loop_track.find(".//MidiOutputRouting/Target").get("Value") == "MidiOut/External.Dev:IAC Driver/10"

    locators = service._get_locators_map(liveset)
    clips = cue_track.findall(".//ArrangerAutomation/Events/MidiClip")
    assert len(clips) == len(songs)
    for index, (song, clip, offset, duration) in enumerate(zip(songs, clips, [8, 6, 8], [1, 0.5, 1])):
        start = locators[service._song_marker_key(index, song)] + offset
        assert float(clip.get("Time")) == start
        assert float(clip.find("CurrentStart").get("Value")) == start
        assert float(clip.find("CurrentEnd").get("Value")) == start + duration
        assert clip.find("Loop/LoopOn").get("Value") == "false"
        keys = clip.findall("Notes/KeyTracks/KeyTrack")
        assert len(keys) == 1
        assert int(keys[0].find("MidiKey").get("Value")) == 50 + index
        note_events = keys[0].findall("Notes/MidiNoteEvent")
        assert len(note_events) == 1
        note = note_events[0]
        assert float(note.get("Time")) == 0
        assert float(note.get("Duration")) == duration
        assert note.get("Velocity") == "127"
        assert note.get("OffVelocity") == "0"

    assert len(loop_track.findall(".//ArrangerAutomation/Events/MidiClip")) == 4
    first_locator = next(l for l in liveset.findall("Locators/Locators/Locator") if l.find("Name").get("Value").startswith("1)"))
    assert first_locator.find("Mapping/NoteOrController").get("Value") == "30"
    assert first_locator.find("Mapping/Channel").get("Value") == "10"
    click = track_named(liveset, "MIDI CLICK")
    assert click.find(".//ArrangerAutomation/Events/MidiClip").get("Time") == first_locator.find("Time").get("Value")


def test_cues_continue_after_eighth_song(service_and_tree):
    service, tree = service_and_tree
    liveset = tree.getroot().find("LiveSet")
    songs = make_songs(["4/4"] * 9)
    service._populate_existing_markers(liveset, {}, songs)
    service._add_midi_cue_track(liveset, songs)
    clips = track_named(liveset, "MIDI CUES").findall(".//ArrangerAutomation/Events/MidiClip")
    assert [int(clip.find("Notes/KeyTracks/KeyTrack/MidiKey").get("Value")) for clip in clips] == list(range(50, 59))


def test_cue_generation_rejects_missing_locators_and_note_overflow(service_and_tree):
    service, tree = service_and_tree
    liveset = tree.getroot().find("LiveSet")
    with pytest.raises(ValueError, match="no locator"):
        service._add_midi_cue_track(liveset, make_songs(["4/4"]))
    with pytest.raises(ValueError, match="at most 78 songs"):
        service._add_midi_cue_track(liveset, make_songs(["4/4"] * 79))
