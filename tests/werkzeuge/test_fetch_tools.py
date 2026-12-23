import hashlib
import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("fetch_tools", ROOT / "scripts" / "fetch_tools.py")
ft = importlib.util.module_from_spec(_spec)
sys.modules["fetch_tools"] = ft  # dataclasses braucht das Modul in sys.modules
_spec.loader.exec_module(ft)


@pytest.mark.parametrize("member", ["top/../../boese.txt", "/abs/boese.txt", "C:/boese.txt", "top/../x"])
def test_unsafe_paths_rejected(tmp_path, member):
    with pytest.raises(ValueError, match="Unsicherer Pfad"):
        # bei "top/../x" bleibt nach strip_top ".." übrig
        ft._safe_target(tmp_path, member, strip_top=not member.startswith(("/", "C:")))


def test_strip_top(tmp_path):
    assert ft._safe_target(tmp_path, "pkg-1.0/bin/x.exe", strip_top=True) == (tmp_path / "bin" / "x.exe").resolve()
    assert ft._safe_target(tmp_path, "pkg-1.0/", strip_top=True) is None


def _make_zip(path: Path) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("pkg-1.0/bin/tool(-k).exe", b"programm")
        zf.writestr("pkg-1.0/doc/riesig.html", b"doku")
        zf.writestr("pkg-1.0/LICENSE.txt", b"lizenz")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tool(url: str, sha: str) -> "ft.Tool":
    dl = ft.Download(url=url, sha256=sha, rename={"bin/tool(-k).exe": "bin/tool.exe"},
                     keep=("bin/*", "LICENSE.txt"))
    return ft.Tool(name="demo", version="1.0", license="Test", downloads={"testplat": dl})


def test_install_checks_sha_and_filters(tmp_path, monkeypatch):
    monkeypatch.setattr(ft, "VENDOR", tmp_path / "vendor")
    monkeypatch.setattr(ft, "ROOT", tmp_path)
    archive = tmp_path / "pkg.zip"
    sha = _make_zip(archive)

    with pytest.raises(RuntimeError, match="SHA256 stimmt nicht"):
        ft.install(_tool(archive.as_uri(), "0" * 64), "testplat")
    assert not (tmp_path / "vendor" / "testplat" / "demo").exists()

    msg = ft.install(_tool(archive.as_uri(), sha), "testplat")
    assert "installiert" in msg
    dest = tmp_path / "vendor" / "testplat" / "demo"
    assert (dest / "bin" / "tool.exe").read_bytes() == b"programm"
    assert (dest / "LICENSE.txt").exists()
    assert not (dest / "doc").exists()
    assert json.loads((dest / ".remmeta-tool.json").read_text("utf-8"))["sha256"] == sha

    assert "schon vorhanden" in ft.install(_tool(archive.as_uri(), sha), "testplat")


def test_platform_without_download_is_skipped():
    tool = ft.Tool(name="demo", version="1", license="x", downloads={})
    assert "übersprungen" in ft.install(tool, "irgendwas")


def test_all_pins_have_sha256():
    for tool in ft.TOOLS:
        for plat, dl in tool.downloads.items():
            assert len(dl.sha256) == 64 and int(dl.sha256, 16) >= 0, (tool.name, plat)
            assert dl.url.startswith("https://"), (tool.name, plat)
