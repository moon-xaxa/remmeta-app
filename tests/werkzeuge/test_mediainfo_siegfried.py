import pytest

from remmeta.core import mediainfo, siegfried, tools


@pytest.fixture
def canary_flac(tmp_path):
    out = tmp_path / "ton äöü.flac"
    proc = tools.run(
        "ffmpeg",
        ["-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-metadata", "artist=RMCANARY_ARTIST", "-y", out],
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return out


def test_mediainfo_reads_tags(canary_flac):
    data = mediainfo.read(canary_flac)
    general = next(t for t in data["tracks"] if t["track_type"] == "General")
    audio = next(t for t in data["tracks"] if t["track_type"] == "Audio")
    assert general["performer"] == "RMCANARY_ARTIST"
    assert audio["format"] == "FLAC"


def test_mediainfo_missing_file(tmp_path):
    with pytest.raises(mediainfo.MediaInfoError):
        mediainfo.read(tmp_path / "fehlt.mp4")


def test_siegfried_png(canary_png):
    res = siegfried.identify(canary_png)
    assert res["filename"].endswith(canary_png.name)
    match = res["matches"][0]
    assert match["id"].startswith("fmt/")
    assert "Portable Network Graphics" in match["format"]


def test_siegfried_flac(canary_flac):
    match = siegfried.identify(canary_flac)["matches"][0]
    assert "FLAC" in match["format"] or match["mime"] == "audio/flac"


def test_siegfried_missing_file(tmp_path):
    with pytest.raises(siegfried.SiegfriedError):
        siegfried.identify(tmp_path / "fehlt.bin")
