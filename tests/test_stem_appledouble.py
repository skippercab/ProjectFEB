import zipfile
from datetime import datetime
from unittest.mock import patch

import pytest

from projectfeb.core.config import AbletonConfig, MultitracksConfig
from projectfeb.services.ableton_service import AbletonService, GenerationCancelledError
from projectfeb.services.multitracks_service import MultitracksService


@pytest.mark.parametrize("subfolder", ["", "MultiTracks", "Samples", "Samples/Imported"])
def test_appledouble_files_do_not_count_as_stems(tmp_path, subfolder):
    song = tmp_path / "Praise You Anywhere"
    folder = song / subfolder
    folder.mkdir(parents=True)
    for filename in ["Guide.wav", "._Guide.wav", "Drums.wav", "._Drums.wav"]:
        (folder / filename).write_bytes(b"test")
    service = MultitracksService(MultitracksConfig(stems_folder=str(tmp_path)))

    match = service.find_stems_for_songs(["Praise You Anywhere"])["Praise You Anywhere"]

    assert {stem.filename for stem in match.stems} == {"Guide.wav", "Drums.wav"}
    assert {stem.stem_type for stem in match.stems} == {"guide", "perc"}


def test_appledouble_only_does_not_block_fallback(tmp_path):
    song = tmp_path / "Praise You Anywhere"
    (song / "MultiTracks").mkdir(parents=True)
    (song / "MultiTracks" / "._Guide.wav").write_bytes(b"metadata")
    (song / "Guide.wav").write_bytes(b"audio")
    service = MultitracksService(MultitracksConfig(stems_folder=str(tmp_path)))

    match = service.find_stems_for_songs(["Praise You Anywhere"])["Praise You Anywhere"]

    assert [stem.filename for stem in match.stems] == ["Guide.wav"]


def test_appledouble_in_zip_is_not_a_stem(tmp_path, monkeypatch):
    with zipfile.ZipFile(tmp_path / "Praise You Anywhere.zip", "w") as archive:
        archive.writestr("Praise You Anywhere/MultiTracks/Guide.wav", b"audio")
        archive.writestr("Praise You Anywhere/MultiTracks/._Guide.wav", b"metadata")
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    monkeypatch.setattr("projectfeb.services.multitracks_service.tempfile.mkdtemp", lambda **kwargs: str(extracted))
    service = MultitracksService(MultitracksConfig(stems_folder=str(tmp_path)))
    match = service.find_stems_for_songs(["Praise You Anywhere"])["Praise You Anywhere"]
    assert [stem.filename for stem in match.stems] == ["Guide.wav"]


def test_generation_errors_propagate_but_cancellation_does_not(tmp_path):
    template = tmp_path / "template.als"
    template.touch()
    service = AbletonService(AbletonConfig(template_path=str(template), output_folder=str(tmp_path)))
    with patch.object(service, "_load_template", side_effect=OSError("SSD unavailable")):
        with pytest.raises(OSError, match="SSD unavailable"):
            service.generate_setlist("Service", datetime(2026, 11, 22), {})
    with patch.object(service, "_load_template", side_effect=GenerationCancelledError("Cancelled")):
        assert service.generate_setlist("Service", datetime(2026, 11, 22), {}) is None
