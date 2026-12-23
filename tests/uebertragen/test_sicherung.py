"""Sicherung vor dem Übertragen (``core/backup.py``, PLAN-UEBERTRAGEN.md Abschnitt 19)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_aendern import jpeg

from remmeta.cli import main
from remmeta.core import backup, filetimes, settings
from remmeta.core.fsclean import alternate_streams
from remmeta.transfer import Change, apply_plan, edit_plan
from remmeta.ui.api import Api

OLD = 1_500_000_000 * filetimes.NS
WHEN = {"date": "2024-05-06 14:30"}


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("REMMETA_CONFIG_DIR", str(tmp_path / "cfg"))


def photo(folder: Path, name: str = "a.jpg") -> Path:
    folder.mkdir(exist_ok=True)
    p = jpeg(folder / name, "-EXIF:DateTimeOriginal=2020:01:01 10:00:00", "-EXIF:OffsetTimeOriginal=+01:00")
    filetimes.set_times(p, created=OLD if filetimes.can_set_created() else None, modified=OLD)
    return p


def names(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir()}


def _start(way: str, folder: Path):
    """Eine der vier Arten vorbereiten: (Ziel, Funktion zum Schreiben über die Oberfläche, Befehl der Kommandozeile)."""
    target, source = photo(folder), photo(folder.parent / "quelle", "q.jpg")
    if way == "datei":
        def run(api: Api, extra: dict) -> dict:
            plan = json.loads(api.transfer_plan(str(source), str(target), "alles"))
            rows = {r["key"]: {"selected": r["available"] and r["writable"]} for r in plan["rows"]}
            return json.loads(api.transfer_apply({"rows": rows} | extra))["result"]
        return target, run, ["transfer", str(source), str(target)]
    if way == "google":
        (folder / "a.jpg.json").write_text(json.dumps({"title": "a.jpg", "photoTakenTime": {"timestamp": "1700000000"}}), "utf-8")
        params, cmd = {"prefer": True}, ["takeout", str(folder), "--google-bevorzugen"]
    elif way == "viele":
        second = photo(folder, "b.jpg")
        params, cmd = {"source": str(source), "preset": "datum"}, ["transfer", str(source), str(target), str(second)]
    else:
        params, cmd = WHEN, ["edit", str(folder), "--datum", WHEN["date"]]

    def run(api: Api, extra: dict) -> dict:
        if way == "google":
            assert [f["name"] for f in api.batch_scan(str(folder))["files"]] == ["a.jpg"]
        return json.loads(api.batch_apply(way, str(target), params | extra))
    return target, run, cmd


@pytest.mark.parametrize("way", ["datei", "viele", "aendern", "google"])
def test_setting_on_and_off(tmp_path, config, monkeypatch, way):
    """An (auch ohne gespeicherte Einstellung), aus, und der Wert, der beim Start des Vorgangs galt."""
    monkeypatch.setattr("remmeta.core.filelock.RECENT_SECONDS", 0)
    target, run, _ = _start(way, tmp_path / "f")
    before, start = target.read_bytes(), names(target.parent)
    api, saved = Api(), target.with_name("a_remmeta-backup.jpg")
    res = run(api, {})
    assert res["backup"] == str(saved) and saved.read_bytes() == before != target.read_bytes()
    assert abs(filetimes.read(saved).modified - OLD) < 1000
    assert names(target.parent) == start | {saved.name}

    api.settings_set({"backup": "off"})
    assert Api().settings_set({})["backup"] == "off"  # gilt auch nach einem Neustart
    assert not run(Api(), {}).get("backup") and names(target.parent) == start | {saved.name}
    photo(target.parent)  # sonst hätte der Google-Export nichts mehr zu ändern
    assert run(Api(), {"backup": True})["backup"].endswith("a_remmeta-backup (2).jpg")  # galt beim Start des Vorgangs


@pytest.mark.parametrize("way", ["datei", "viele", "aendern", "google"])
def test_command_line(tmp_path, config, capsys, way):
    target, _, cmd = _start(way, tmp_path / "f")
    count = 2 if way == "viele" else 1
    saved = lambda: sum("_remmeta-backup" in n for n in names(target.parent))  # noqa: E731
    assert main([*cmd, "--probe"]) == 0 and "Vorher würde" in capsys.readouterr().out and not saved()
    assert main(cmd) == 0 and saved() == count
    assert f"Sicherung: {target.with_name('a_remmeta-backup.jpg')}" in capsys.readouterr().out
    assert main([*cmd, "--keine-sicherung"]) == 0 and saved() == count
    settings.save({"backup": "off"})
    capsys.readouterr()
    assert main(cmd) == 0 and saved() == count and "icherung" not in capsys.readouterr().out.replace("Frühere Sicherungen", "")
    if way == "google":  # alles schon eingetragen: nichts geändert, also bleibt auch keine Sicherung liegen
        assert main([*cmd, "--sicherung"]) == 0 and saved() == count
        photo(target.parent)
    assert main([*cmd, "--sicherung"]) == 0 and saved() == 2 * count
    assert settings.load()["backup"] == "off"


def test_copy_is_exact(tmp_path):
    p = photo(tmp_path)
    os.utime(p, ns=(OLD - 5 * filetimes.NS, OLD))
    if sys.platform == "win32":
        Path(f"{p}:Zone.Identifier").write_text("[ZoneTransfer]\nZoneId=3\n")
        filetimes.set_times(p, modified=OLD)
    else:
        p.chmod(0o640)
    was = filetimes.read(p)
    b = backup.create(p)
    now = filetimes.read(b)
    assert b.read_bytes() == p.read_bytes() and now.modified == was.modified
    if filetimes.can_set_created():
        assert abs(now.created - was.created) < 1000
    if sys.platform == "win32":
        assert alternate_streams(b) == alternate_streams(p) != []
    else:
        assert b.stat().st_mode == p.stat().st_mode


@pytest.mark.skipif(sys.platform != "win32", reason="Zugriffsrechte von Windows")
def test_private_file_stays_private(tmp_path):
    p = photo(tmp_path)
    acl = lambda f: subprocess.run(["icacls", str(f)], capture_output=True).stdout.replace(str(f).encode("oem"), b"").split()  # noqa: E731
    subprocess.run(["icacls", str(p), "/inheritance:r", "/grant", f"{os.environ['USERNAME']}:F"], check=True, capture_output=True)
    assert acl(backup.create(p)) == acl(p)


def test_never_overwrites(tmp_path):
    p = photo(tmp_path)
    mine = tmp_path / "a_remmeta-backup.jpg"
    mine.write_bytes(b"RMCANARY")
    assert [backup.create(p).name, backup.create(p).name] == ["a_remmeta-backup (2).jpg", "a_remmeta-backup (3).jpg"]
    assert mine.read_bytes() == b"RMCANARY"


@pytest.mark.parametrize("why", ["voll", "abbruch"])
def test_failed_backup_leaves_file_alone(tmp_path, monkeypatch, why):
    p = photo(tmp_path)
    before = p.read_bytes()
    if why == "voll":
        monkeypatch.setattr("shutil.disk_usage", lambda _: type("U", (), {"free": 10})())
    else:
        def broken(src, dst):
            dst.write_bytes(b"halb")
            raise OSError(28, "Kein Platz")
        monkeypatch.setattr(backup, "_copy", broken)
    res = apply_plan(edit_plan(p, Change(place=(47.1, 19.5, None))), recent_seconds=0, backup=True)
    assert res.errors == [f"Sicherung nicht angelegt: {'auf dem Datenträger ist nicht genug Platz' if why == 'voll' else 'Kein Platz'}. "
                          "Die Datei wurde nicht verändert."]
    assert res.failed and not res.ok and not res.backup and res.exit_code == 2
    assert p.read_bytes() == before and filetimes.read(p).modified == OLD and names(tmp_path) == {"a.jpg"}


def test_nothing_written_leaves_no_backup(tmp_path):
    p = tmp_path / "kaputt.jpg"
    p.write_bytes(b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00kaputt")
    res = apply_plan(edit_plan(p, Change(place=(47.1, 19.5, None), file_times=False)), recent_seconds=0, backup=True)
    assert not res.written and not res.backup and names(tmp_path) == {"kaputt.jpg"}


def test_second_run_ignores_backups(tmp_path):
    p, q = photo(tmp_path), photo(tmp_path, "b.jpg")
    b = backup.create(p)
    listed = lambda *paths: [Path(f["path"]).name for f in Api().batch_add([str(x) for x in paths])["files"]]  # noqa: E731
    assert listed(tmp_path) == listed(p, b, q) == ["a.jpg", "b.jpg"]
    assert listed(b) == [b.name]  # ausdrücklich gewählt, ohne das Original: gemeint
    p.unlink()
    assert listed(tmp_path) == ["b.jpg"]
