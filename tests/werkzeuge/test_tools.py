import re

import pytest

from remmeta.core import tools


def test_platform_tag():
    assert re.fullmatch(r"(windows|macos|linux)-(x64|arm64)", tools.platform_tag())


@pytest.mark.parametrize("name", tools.TOOL_NAMES)
def test_tool_found_in_vendor(name):
    cmd = tools.find(name)
    assert cmd.path.is_file()
    assert cmd.source in ("vendor", "PATH")


def test_version_is_the_same_everywhere():
    import tomllib
    from pathlib import Path

    import remmeta

    project = Path(__file__).resolve().parents[2]  # nicht PROJECT_ROOT: das gebaute Programm hat keine pyproject.toml
    data = tomllib.loads((project / "pyproject.toml").read_text("utf-8"))
    assert data["project"]["version"] == remmeta.__version__


def test_unknown_tool():
    with pytest.raises(KeyError):
        tools.find("gibtsnicht")


def test_versions_all_present():
    vers = tools.versions()
    missing = [k for k, v in vers.items() if v is None]
    assert not missing, f"Programme fehlen oder starten nicht: {missing}"
    assert re.fullmatch(r"\d+\.\d+", vers["exiftool"])
    assert vers["ffmpeg"].startswith("ffmpeg version")
    assert vers["siegfried"].startswith("siegfried")


def test_ffmpeg_is_not_gpl():
    # Spätere Veröffentlichung: nur LGPL-Build (PLAN.md Abschnitt 3)
    out = tools.run("ffmpeg", ["-hide_banner", "-version"]).stdout.decode()
    assert "--enable-gpl" not in out
    assert "--enable-nonfree" not in out


def test_built_program_ignores_path(tmp_path, monkeypatch):
    """Im gebauten Programm nie ein fremdes Programm aus dem PATH starten."""
    from remmeta.core import tools

    (tmp_path / "remmeta-build.json").write_text("{}", "utf-8")
    monkeypatch.setattr(tools, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(tools.shutil, "which", lambda name: str(tmp_path / name))
    tools.find.cache_clear()
    try:
        with pytest.raises(tools.ToolNotFoundError):
            tools.find("ffmpeg")
    finally:
        tools.find.cache_clear()
