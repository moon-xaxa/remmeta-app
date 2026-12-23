"""Testdateien für V5 (Apple-Formate, Programme, Quellcode). Nur ausgedachte Werte (Canary), nichts Echtes."""

from __future__ import annotations

import json
import plistlib
import py_compile
import struct
import zipfile
from pathlib import Path

USER = "maxcanary"


# --- Apple ---------------------------------------------------------------------------------------------------

def _ds_rec(name: str, code: bytes, typ: bytes, value: bytes) -> bytes:
    return struct.pack(">I", len(name)) + name.encode("utf-16-be") + code + typ + value


def ds_store(path: Path) -> Path:
    """Minimaler Finder-.DS_Store: B-Baum mit drei Einträgen plus Rest eines gelöschten Eintrags im freien Platz."""
    recs = [
        _ds_rec("Steuer_Canary_2025.pdf", b"Iloc", b"blob", struct.pack(">I", 16) + bytes(16)),
        _ds_rec("Urlaub", b"cmmt", b"ustr", struct.pack(">I", 13) + "Canary-Notiz!".encode("utf-16-be")),
        _ds_rec("Urlaub", b"modD", b"dutc", struct.pack(">Q", 3_900_000_000 * 65536)),
    ]
    node = struct.pack(">II", 0, len(recs)) + b"".join(recs)
    buf = bytearray(0x1000)
    buf[0:8] = b"\x00\x00\x00\x01Bud1"
    struct.pack_into(">III", buf, 8, 0x800, 0x800, 0x800)
    struct.pack_into(">I", buf, 0x44, 2)  # DSDB-Block: Wurzelknoten = Block 2
    buf[0x104:0x104 + len(node)] = node
    gone = _ds_rec("Geheim-Canary.docx", b"Iloc", b"blob", struct.pack(">I", 16) + bytes(16))
    buf[0x400:0x400 + len(gone)] = gone  # freier Platz: früher gelöschter Eintrag
    info = struct.pack(">II", 3, 0) + struct.pack(">3I", 0x800 | 11, 0x40 | 5, 0x100 | 8) + bytes(4 * 253)
    info += struct.pack(">I", 1) + b"\x04DSDB" + struct.pack(">I", 1)
    buf[0x804:0x804 + len(info)] = info
    path.write_bytes(bytes(buf))
    return path


def _bm_item(typ: int, data: bytes) -> bytes:
    pad = (-len(data)) % 4
    return struct.pack("<II", len(data), typ) + data + bytes(pad)


def bookmark(path: Path) -> Path:
    """macOS-Lesezeichen („book“) auf /Users/maxcanary/Documents/Vertrag-Canary.pdf auf Laufwerk „CanaryDisk“."""
    body = bytearray(b"\x00\x00\x00\x00")  # Platz für den Verweis aufs Inhaltsverzeichnis
    offs: dict[str, int] = {}

    def put(key: str, typ: int, data: bytes) -> int:
        offs[key] = len(body)
        body.extend(_bm_item(typ, data))
        return offs[key]

    parts = [put(f"p{i}", 0x0101, s.encode()) for i, s in
             enumerate(["Users", USER, "Documents", "Vertrag-Canary.pdf"])]
    put("path", 0x0601, b"".join(struct.pack("<I", o) for o in parts))
    put("vol", 0x0101, b"CanaryDisk")
    put("user", 0x0101, USER.encode())
    put("created", 0x0400, struct.pack(">d", 700_000_000.0))
    entries = [(0x1004, offs["path"]), (0x2010, offs["vol"]), (0xC011, offs["user"]), (0x1040, offs["created"])]
    toc = len(body)
    body.extend(struct.pack("<IIIII", 20 + 12 * len(entries), 0xFFFFFFFE, 1, 0, len(entries)))
    for k, o in entries:
        body.extend(struct.pack("<III", k, o, 0))
    struct.pack_into("<I", body, 0, toc)
    head = b"book" + struct.pack("<I", 0x30 + len(body)) + struct.pack("<I", 0x10040000) + struct.pack("<I", 0x30)
    path.write_bytes(head + bytes(0x30 - len(head)) + bytes(body))
    return path


def keyed_archive_plist(path: Path) -> Path:
    data = {"$archiver": "NSKeyedArchiver", "$version": 100000, "$top": {"root": plistlib.UID(1)},
            "$objects": ["$null", f"/Users/{USER}/Desktop/Notiz.txt", "canary@example.invalid", "harmlos"]}
    path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    return path


def mobileprovision(path: Path) -> Path:
    pl = {"Name": "Canary Dev Profile", "AppIDName": "CanaryApp", "TeamName": "Max Canary",
          "TeamIdentifier": ["CANARY1234"], "ProvisionedDevices": ["00008030-CANARY0000000001"]}
    path.write_bytes(b"\x30\x80\x06\x09" + plistlib.dumps(pl) + b"\x00\x00")
    return path


def _snappy_literal(data: bytes) -> bytes:
    out = bytearray()
    n = len(data)
    while True:  # Länge als varint
        c = n & 0x7F
        n >>= 7
        out.append(c | (0x80 if n else 0))
        if not n:
            break
    assert len(data) <= 256
    out += bytes([60 << 2, len(data) - 1]) if len(data) > 60 else bytes([(len(data) - 1) << 2])
    return bytes(out) + data


def iwork(path: Path) -> Path:
    text = f"eingefügt aus /Users/{USER}/Pictures/Canary.jpg von canary@example.invalid".encode()
    block = _snappy_literal(text)
    iwa = b"\x00" + len(block).to_bytes(3, "little") + block
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Index/Document.iwa", iwa)
        z.writestr("Metadata/DocumentIdentifier", "CANARY-DOC-0001")
        z.writestr("Metadata/BuildVersionHistory.plist", plistlib.dumps(["Pages-Canary-1", "Pages-Canary-2"]))
    return path


# --- Programme ------------------------------------------------------------------------------------------------

def macho(path: Path) -> Path:
    """64-Bit-Mach-O mit UUID, Bauversion, Debug-Pfaden (N_SO/N_OSO) und Code-Signatur mit Team-ID."""
    strtab = b"\x00" + f"/Users/{USER}/Projekt/".encode() + b"\x00" + \
        f"/Users/{USER}/Projekt/build/main.o".encode() + b"\x00"
    so = 1
    oso = strtab.index(b"\x00", so) + 1
    syms = struct.pack("<IBBHQ", so, 0x64, 0, 0, 0) + struct.pack("<IBBHQ", oso, 0x66, 0, 0, 0)
    ident, team = b"com.canary.app\x00", b"CANARY1234\x00"
    cd = bytearray(0x58)
    struct.pack_into(">III", cd, 0, 0xFADE0C02, 0x58 + len(ident) + len(team), 0x20400)
    struct.pack_into(">I", cd, 0x14, 0x58)
    struct.pack_into(">I", cd, 0x30, 0x58 + len(ident))
    cd += ident + team
    sig = struct.pack(">III", 0xFADE0CC0, 20 + len(cd), 1) + struct.pack(">II", 0, 20) + bytes(cd)
    cmds_size = 24 + 32 + 24 + 16
    data_off = 32 + cmds_size
    symoff = data_off
    stroff = symoff + len(syms)
    sigoff = stroff + len(strtab)
    cmds = struct.pack("<II", 0x1B, 24) + bytes.fromhex("C0FFEE00" * 4)
    cmds += struct.pack("<IIIIII", 0x32, 32, 1, 0x000E0000, 0x000E0000, 1) + struct.pack("<II", 3, 0x03E80000)
    cmds += struct.pack("<IIIIII", 0x02, 24, symoff, 2, stroff, len(strtab))
    cmds += struct.pack("<IIII", 0x1D, 16, sigoff, len(sig))
    head = struct.pack("<IiiIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 4, cmds_size, 0, 0)
    path.write_bytes(head + cmds + syms + strtab + sig)
    return path


def elf(path: Path) -> Path:
    """ELF64 ohne Segmente: .comment (Compiler) und .note.gnu.build-id."""
    comment = b"GCC: (Canary) 99.1\x00"
    desc = bytes.fromhex("c0ffee" * 6 + "00c0")
    note = struct.pack("<III", 4, len(desc), 3) + b"GNU\x00" + desc
    shstr = b"\x00.comment\x00.note.gnu.build-id\x00.shstrtab\x00"
    off_comment = 64
    off_note = off_comment + len(comment)
    off_note += (-off_note) % 4
    off_shstr = off_note + len(note)
    off_sh = off_shstr + len(shstr)
    off_sh += (-off_sh) % 8
    body = bytearray(off_sh)
    body[off_comment:off_comment + len(comment)] = comment
    body[off_note:off_note + len(note)] = note
    body[off_shstr:off_shstr + len(shstr)] = shstr

    def sh(name, typ, flags, off, size, align, entsize=0):
        return struct.pack("<IIQQQQIIQQ", name, typ, flags, 0, off, size, 0, 0, align, entsize)

    shdrs = sh(0, 0, 0, 0, 0, 0)
    shdrs += sh(shstr.index(b".comment"), 1, 0x30, off_comment, len(comment), 1, 1)
    shdrs += sh(shstr.index(b".note.gnu.build-id"), 7, 2, off_note, len(note), 4)
    shdrs += sh(shstr.index(b".shstrtab"), 3, 0, off_shstr, len(shstr), 1)
    ident = b"\x7fELF\x02\x01\x01" + bytes(9)
    hdr = ident + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 0, off_sh, 0, 64, 56, 0, 64, 4, 3)
    body[0:64] = hdr
    path.write_bytes(bytes(body) + shdrs)
    return path


def pyc(path: Path, tmp: Path) -> Path:
    src = tmp / "tool_src.py"
    src.write_text("print('canary')\n", encoding="utf-8")
    py_compile.compile(str(src), cfile=str(path), dfile=f"C:\\Users\\{USER}\\proj\\tool.py", doraise=True)
    return path


def java_class() -> bytes:
    def utf8(s: str) -> bytes:
        b = s.encode()
        return b"\x01" + struct.pack(">H", len(b)) + b

    pool = [utf8("Canary"), b"\x07" + struct.pack(">H", 1), utf8("java/lang/Object"), b"\x07" + struct.pack(">H", 3),
            utf8("SourceFile"), utf8("Canary.java"), utf8(f"C:\\Users\\{USER}\\src\\Canary.java")]
    out = b"\xca\xfe\xba\xbe" + struct.pack(">HHH", 0, 61, len(pool) + 1) + b"".join(pool)
    out += struct.pack(">HHHHHH", 0x21, 2, 4, 0, 0, 0)
    out += struct.pack(">HHIH", 1, 5, 2, 6)
    return out


def jar(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/MANIFEST.MF", f"Manifest-Version: 1.0\r\nBuilt-By: {USER}\r\nCreated-By: Maven Canary 3"
                                           "\r\nBuild-Jdk-Spec: 17\r\nMain-Class: de.canary.Main\r\n")
        z.writestr("META-INF/maven/de.canary/app/pom.properties", "#Created by Maven\n#Sat Dec 12 10:00:00 CET 2026\n"
                                                                  "version=1.0\n")
        z.writestr("de/canary/Canary.class", java_class())
    return path


def _leb(n: int) -> bytes:
    out = bytearray()
    while True:
        c = n & 0x7F
        n >>= 7
        out.append(c | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _wstr(s: str) -> bytes:
    return _leb(len(s.encode())) + s.encode()


def wasm(path: Path) -> Path:
    prod = _wstr("producers") + _leb(1) + _wstr("language") + _leb(1) + _wstr("Rust") + _wstr("1.99-canary")
    smap = _wstr("sourceMappingURL") + _wstr(f"file:///Users/{USER}/app/app.wasm.map")
    out = b"\x00asm\x01\x00\x00\x00"
    for sec in (prod, smap):
        out += b"\x00" + _leb(len(sec)) + sec
    path.write_bytes(out)
    return path


# --- Quellcode ----------------------------------------------------------------------------------------------

# Ausgedachte Schlüssel in den bekannten Formaten (keine echten Zugangsdaten)
FAKE_AWS = "AKIA" + "CANARY0123456789"
FAKE_GH = "ghp_" + "Canary0123456789abcdefghijABCDEFGHIJ"
FAKE_PW = "Canary-Pass-42"


def source_file(path: Path) -> Path:
    text = (
        "#!/usr/bin/env python3\n"
        f"# @author Max Canary <canary@example.invalid>\n"
        "# Copyright (c) 2026 Canary GmbH\n"
        "# SPDX-License-Identifier: MIT\n"
        "# Generated by CanaryGen 2.0\n"
        "import os\n"
        f'AWS_KEY = "{FAKE_AWS}"\n'
        f'GITHUB = "{FAKE_GH}"\n'
        f'password = "{FAKE_PW}"\n'
        'api_key = "your-api-key"\n'
        'secret = os.environ["SECRET"]\n'
        f'DB = "postgres://admin:{FAKE_PW}@db.canary.internal/app"\n'
        'SERVER = "10.20.30.40"\n'
        "# TODO(maxc): aufräumen\n"
        "def f():\r\n"
        "    return 1\r\n"
        "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    )
    path.write_bytes(text.encode("utf-8"))
    return path


def notebook(path: Path) -> Path:
    png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    nb = {"nbformat": 4, "nbformat_minor": 5,
          "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3 (canary)"},
                       "language_info": {"name": "python", "version": "3.99.0"},
                       "colab": {"name": "Canary.ipynb", "provenance": [{"file_id": "CANARYDRIVEID", "timestamp": 1}]}},
          "cells": [
              {"cell_type": "code", "execution_count": 3, "source": ["open('x')"], "metadata": {},
               "outputs": [{"output_type": "error", "ename": "FileNotFoundError", "evalue": "x",
                            "traceback": [f"File C:\\Users\\{USER}\\nb\\run.py, line 1"]}]},
              {"cell_type": "code", "execution_count": 1, "source": ["plot()"], "metadata": {},
               "outputs": [{"output_type": "display_data", "data": {"image/png": png, "text/plain": ["<Figure>"]},
                            "metadata": {}}]},
              {"cell_type": "markdown", "source": ["# Titel"], "metadata": {}}]}
    path.write_text(json.dumps(nb), encoding="utf-8")
    return path


def package_json(path: Path) -> Path:
    path.write_text(json.dumps({"name": "canary-app", "version": "1.0.0", "author": "Max Canary <c@example.invalid>",
                                "contributors": [{"name": "Erika Canary", "email": "e@example.invalid"}],
                                "publishConfig": {"registry": "https://npm.canary.internal/"}}), encoding="utf-8")
    return path


def pyproject(path: Path) -> Path:
    path.write_text('[project]\nname = "canary"\nversion = "0.1"\n'
                    'authors = [{name = "Max Canary", email = "c@example.invalid"}]\n', encoding="utf-8")
    return path


def source_map(path: Path) -> Path:
    path.write_text(json.dumps({"version": 3, "file": "app.min.js", "mappings": "AAAA",
                                "sources": [f"file:///C:/Users/{USER}/web/src/app.ts", "webpack:///./lib.ts"],
                                "sourcesContent": ["const geheim = 1;", ""]}), encoding="utf-8")
    return path
