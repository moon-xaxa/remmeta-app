"""TA5: Randfälle Schlüssel/Zertifikate, SSH, PGP, Geodaten und Torrent. Selbst gebaute Dateien mit ausgedachten
Werten (RMCANARY); die Gegenproben mit openssl, ssh-keygen, gpg und keytool stehen in PLAN-ANZEIGE.md Abschnitt 30."""

from __future__ import annotations

import base64
import hashlib
import json
import struct

from asn1crypto import cms, core, pkcs12
from test_v6i import _cert_der, _pem

from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.special import geodata


def _vals(rep, group: str, name: str) -> list[str]:
    return [str(f.value) for f in rep.groups.get(group, []) if f.name == name]


def _s(b: bytes | str) -> bytes:
    b = b.encode() if isinstance(b, str) else b
    return struct.pack(">I", len(b)) + b


def _pgp_key() -> bytes:
    keybody = bytes([4]) + struct.pack(">I", 1_715_000_000) + bytes([22, 9]) + \
        bytes.fromhex("2b06010401da470f01") + struct.pack(">H", 263) + b"\x40" + b"\x33" * 32
    uid = b"RMCANARY Person <rmcanary@example.org>"
    return bytes([0xC0 | 6, len(keybody)]) + keybody + bytes([0xC0 | 13, len(uid)]) + uid


# --- Zertifikate, PKCS#12, PGP ----------------------------------------------------------------------------------

def test_pem_varianten_pkcs12_pgp(tmp_path):
    cert, _key = _cert_der()
    o = Options(engines=False)
    # Ausgabe von „openssl x509 -text“: langer Begleittext vor dem PEM-Block
    p = tmp_path / "person.crt"
    p.write_text("Certificate:\n" + "    Data:\n" * 45 + _pem("CERTIFICATE", cert))
    r = inspect_path(p, o)
    assert r.kind == "pem" and _vals(r, "Zertifikat", "Inhaber: E-Mail") == ["rmcanary@example.org"]
    # OpenSSL „TRUSTED CERTIFICATE“ mit Warnung davor: Vertrauen und Alias hinter dem Zertifikat
    oid = bytes.fromhex("06082b06010505070302")
    alias = "RMCANARY Alias".encode()
    aux = bytes([0x30, len(oid) + 4 + len(alias), 0x30, len(oid)]) + oid + bytes([0x0C, len(alias)]) + alias
    p = tmp_path / "trusted.pem"
    p.write_text("Ignoring certificate rejection error\n" + _pem("TRUSTED CERTIFICATE", cert + aux))
    r = inspect_path(p, o)
    assert r.kind == "pem"
    assert _vals(r, "Zertifikat", "Anzeigename (Alias)") == ["RMCANARY Alias"]
    assert _vals(r, "Zertifikat", "Vertraut für") == ["Client-Anmeldung"]
    # beschädigtes Base64 (z. B. aus einer Mail kopiert)
    lines = _pem("CERTIFICATE", cert).splitlines()
    lines[3] = lines[3][:10] + "!!@@" + lines[3][14:]
    p = tmp_path / "kaputt.pem"
    p.write_text("\n".join(lines) + "\n")
    r = inspect_path(p, o)
    assert _vals(r, "Schlüsseldatei", "Zertifikat: Base64-Text")[0].startswith("beschädigt")
    # PKCS#12 aus Java keytool: localKeyId „Time <ms>“ = Anlagezeit
    certbag = pkcs12.CertBag({"cert_id": "x509", "cert_value": core.ParsableOctetString(cert)})
    bag = pkcs12.SafeBag({"bag_id": "cert_bag", "bag_value": certbag,
                          "bag_attributes": [{"type": "local_key_id", "values": [b"Time 1715000000000"]}]})
    auth = pkcs12.AuthenticatedSafe([cms.ContentInfo({"content_type": "data",
                                                      "content": pkcs12.SafeContents([bag]).dump()})])
    pfx = pkcs12.Pfx({"version": "v3", "auth_safe": cms.ContentInfo({"content_type": "data", "content": auth.dump()})})
    p = tmp_path / "keystore.p12"
    p.write_bytes(pfx.dump())
    r = inspect_path(p, o)
    assert r.kind == "pkcs12"
    assert "Java: angelegt 06.05.2024" in _vals(r, "PKCS#12-Speicher", "Schlüssel-Kennung (localKeyId)")[0]
    assert _vals(r, "PKCS#12-Speicher", "Erstellt mit (Vermutung)") == ["Java keytool"]
    assert not any("zufällige Daten" in w for w in r.warnings)
    # PGP: verborgener Empfänger (--throw-keyids) und Passwort-Verschlüsselung (SKESK)
    pkesk = bytes([3]) + b"\x00" * 8 + bytes([1]) + b"\x00\x08\xff"
    skesk = bytes([4, 9, 3, 8]) + b"\x01" * 8 + bytes([0x60])
    seipd = bytes([1]) + b"\x55" * 40
    p = tmp_path / "nachricht.gpg"
    p.write_bytes(b"".join(bytes([0xC0 | t, len(b)]) + b for t, b in ((1, pkesk), (3, skesk), (18, seipd))))
    r = inspect_path(p, o)
    assert "verborgenen Empfänger" in _vals(r, "PGP-Schlüssel", "Verschlüsselt für")[0]
    assert _vals(r, "PGP-Schlüssel", "Mit Passwort verschlüsselt")[0].startswith("AES-256")
    # GnuPG-Schlüsselbund (pubring.kbx): Kopfblock + ein OpenPGP-Block
    key = _pgp_key()
    head = struct.pack(">IBBH4sIIIII", 32, 1, 1, 0, b"KBXf", 0, 1_715_000_000, 1_715_000_500, 0, 0)
    blob = struct.pack(">IBBHII", 16 + len(key), 2, 1, 0, 16, len(key)) + key
    p = tmp_path / "pubring.kbx"
    p.write_bytes(head + blob)
    r = inspect_path(p, o)
    assert r.kind == "pgp"
    assert _vals(r, "GnuPG-Schlüsselbund", "Einträge") == ["1 PGP-Schlüssel"]
    assert _vals(r, "PGP-Schlüssel", "Benutzer-ID") == ["RMCANARY Person <rmcanary@example.org>"]
    # Widerrufszertifikat von gpg: Text davor und „:-----BEGIN“
    hashed = bytes([5, 2]) + struct.pack(">I", 1_715_000_900)
    sig = bytes([4, 0x20, 22, 8]) + struct.pack(">H", len(hashed)) + hashed + b"\x00\x00" + b"\x00" * 10
    pkt = bytes([0xC0 | 2, len(sig)]) + sig
    p = tmp_path / "ABCD.rev"
    p.write_text("This is a revocation certificate for the OpenPGP key:\n\n:-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
                 "Comment: This is a revocation certificate\n\n" + base64.b64encode(pkt).decode()
                 + "\n:-----END PGP PUBLIC KEY BLOCK-----\n")
    r = inspect_path(p, o)
    assert r.kind == "pem"
    assert _vals(r, "PGP-Schlüssel", "Widerruf")[0].startswith("Widerruf des Schlüssels")


# --- SSH ------------------------------------------------------------------------------------------------------

def test_ssh_zertifikat_und_fido(tmp_path):
    pk = b"\x11" * 32
    plain = _s("ssh-ed25519") + _s(pk)
    ca = _s("ssh-ed25519") + _s(b"\x22" * 32)
    crit = _s("source-address") + _s(_s("10.0.0.0/8"))
    cert = _s("ssh-ed25519-cert-v01@openssh.com") + _s(b"\x00" * 32) + _s(pk) + struct.pack(">QI", 7, 1) + \
        _s("rmcanary-id") + _s(_s("rmcanary") + _s("root")) + struct.pack(">QQ", 1_715_000_000, 2 ** 64 - 1) + \
        _s(crit) + _s(_s("permit-pty") + _s(b"")) + _s(b"") + _s(ca) + _s(b"\x00" * 20)
    p = tmp_path / "id_ed25519-cert.pub"
    p.write_text(f"ssh-ed25519-cert-v01@openssh.com {base64.b64encode(cert).decode()} rmcanary@laptop\n")
    r = inspect_path(p, Options(engines=False))
    g = "SSH-Schlüssel"
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(plain).digest()).decode().rstrip("=")
    assert _vals(r, g, "Schlüssel 1") == [f"Ed25519, {fp}"]  # wie ssh-keygen -l: Schlüssel ohne Zertifikatsteil
    assert _vals(r, g, "Schlüssel 1: Kennung (Key ID)") == ["rmcanary-id"]
    assert _vals(r, g, "Schlüssel 1: Gültig für") == ["rmcanary, root"]
    assert _vals(r, g, "Schlüssel 1: Gültig")[0].endswith("bis unbegrenzt")
    assert _vals(r, g, "Schlüssel 1: Einschränkungen") == ["source-address=10.0.0.0/8"]
    assert _vals(r, g, "Art") == ["SSH-Zertifikat, 1 Schlüssel"]
    # FIDO-Schlüssel; Schlüsseltypen „…@openssh.com“ sind keine E-Mail-Adressen
    sk = _s("sk-ssh-ed25519@openssh.com") + _s(pk) + _s("ssh:")
    p = tmp_path / "authorized_keys"
    p.write_text(f"sk-ssh-ed25519@openssh.com {base64.b64encode(sk).decode()} rmcanary@yubikey\n")
    r = inspect_path(p, Options(engines=False))
    assert "Sicherheitsschlüssel (FIDO)" in _vals(r, g, "Schlüssel 1")[0]
    assert not _vals(r, "Lesbare Texte", "E-Mail-Adresse")


# --- Geodaten -------------------------------------------------------------------------------------------------

def test_geodaten_randfaelle(tmp_path, monkeypatch):
    o = Options(engines=False)
    pts = "".join(f'<trkpt lat="54.5" lon="{4.5 + i * 0.001:.3f}"><time>2026-05-03T07:{m:02d}:00Z</time></trkpt>'
                  for i, m in enumerate([0, 1, 2, 3, 30, 31, 32]))  # Pause von 27 Minuten
    gpx = ('<?xml version="1.0"?><gpx version="1.1" creator="RmTracker" xmlns="http://www.topografix.com/GPX/1/1" '
           'xmlns:gpxx="http://www.garmin.com/xmlschemas/GpxExtensions/v3"><wpt lat="54.5" lon="4.5"><name>Zuhause</name>'
           '<extensions><gpxx:WaypointExtension><gpxx:Address><gpxx:StreetAddress>Canaryweg 1</gpxx:StreetAddress>'
           '<gpxx:City>Canaryhausen</gpxx:City></gpxx:Address><gpxx:PhoneNumber>+49 0000 1234</gpxx:PhoneNumber>'
           f'</gpxx:WaypointExtension></extensions></wpt><trk><trkseg>{pts}</trkseg></trk></gpx>')
    p = tmp_path / "tour.gpx"
    p.write_text(gpx)
    r = inspect_path(p, o)
    assert _vals(r, "Geodaten: Orte", "Zuhause: Adresse") == ["Canaryweg 1, Canaryhausen"]
    assert _vals(r, "Geodaten: Orte", "Zuhause: Telefon") == ["+49 0000 1234"]
    assert _vals(r, "Geodaten: Strecken", "Track 1: Pausen") == ["1 (27:00 min)"]
    assert _vals(r, "Geodaten: Strecken", "Track 1: Tempo")[0].endswith("in Bewegung")
    # reine Geometrie mit Endung .json: GeoJSON, Endung passt, Koordinaten nicht als „Zusatzangabe“
    p = tmp_path / "linie.json"
    p.write_text(json.dumps({"type": "LineString", "coordinates": [[4.5, 54.5], [4.6, 54.6]]}))
    r = inspect_path(p, o)
    assert r.kind == "geojson" and not any("passt nicht" in w for w in r.warnings)
    assert not any(f.name.startswith("Zusatzangabe") for f in r.groups.get("Geodaten: weitere Angaben", []))
    # GeoJSON-Zeilen, TopoJSON (gerundet, Bögen als Abstände), uMap-Karte
    p = tmp_path / "orte.geojsonl"
    p.write_text("\n".join(json.dumps({"type": "Feature", "properties": {}, "geometry": {
        "type": "Point", "coordinates": [4.5, 54.5]}}) for _ in range(3)))
    r = inspect_path(p, o)
    assert _vals(r, "Geodaten", "Format") == ["GeoJSON-Zeilen (ein Objekt je Zeile)"]
    assert _vals(r, "Geodaten", "Objekte") == ["3 × Point"]
    topo = {"type": "Topology", "transform": {"scale": [0.001, 0.001], "translate": [4.0, 54.0]},
            "objects": {"x": {"type": "GeometryCollection", "geometries": [
                {"type": "Polygon", "arcs": [[0]]},
                {"type": "Point", "coordinates": [500, 500], "properties": {"name": "Haus"}}]}},
            "arcs": [[[0, 0], [100, 0], [0, 100], [-100, 0], [0, -100]]]}
    p = tmp_path / "gebiet.topojson"
    p.write_text(json.dumps(topo))
    r = inspect_path(p, o)
    assert _vals(r, "Geodaten", "Format") == ["TopoJSON"]
    assert _vals(r, "Geodaten", "Gebiet") == ["54.00000, 4.00000 bis 54.50000, 4.50000"]
    assert _vals(r, "Geodaten: Orte", "Haus") == ["54.500000, 4.500000"]
    umap = {"type": "umap", "uri": "https://umap.example.org/map/rmcanary_1", "properties": {"name": "RMCANARY Karte"},
            "geometry": {"type": "Point", "coordinates": [4.5, 54.5]},
            "layers": [{"type": "FeatureCollection", "features": []}]}
    p = tmp_path / "karte.umap"
    p.write_text(json.dumps(umap))
    r = inspect_path(p, o)
    assert _vals(r, "Geodaten", "Format") == ["uMap-Karte"]
    assert _vals(r, "Geodaten", "Name") == ["RMCANARY Karte"]
    assert _vals(r, "Geodaten: Orte", "Startansicht der Karte (Mitte)") == ["54.500000, 4.500000"]
    # sehr große Dateien: Hinweis statt stillem Weglassen; sehr viele Objekte: nur die ersten im Einzelnen
    monkeypatch.setattr(geodata, "MAX_GEO", 100)
    r = inspect_path(tmp_path / "tour.gpx", o)
    assert "nicht ausgewertet" in _vals(r, "Geodaten", "Hinweis")[0]
    assert _vals(r, "Geodaten", "Erstellt mit") == ["RmTracker"]
    monkeypatch.setattr(geodata, "MAX_GEO", 64 << 20)
    monkeypatch.setattr(geodata, "MAX_FEATURES", 2)
    r = inspect_path(tmp_path / "orte.geojsonl", o)
    assert _vals(r, "Geodaten", "Hinweis")[0].startswith("nur die ersten 2 Objekte")
    assert _vals(r, "Geodaten", "Objekte") == ["3 × Point"]


# --- Torrent --------------------------------------------------------------------------------------------------

def _be(x) -> bytes:
    if isinstance(x, int):
        return b"i%de" % x
    if isinstance(x, str):
        x = x.encode()
    if isinstance(x, bytes):
        return b"%d:%s" % (len(x), x)
    if isinstance(x, list):
        return b"l" + b"".join(_be(i) for i in x) + b"e"
    return b"d" + b"".join(_be(k) + _be(v) for k, v in sorted(x.items())) + b"e"


def test_torrent_passkey_im_pfad(tmp_path):
    t = {"announce": "https://tracker.example.org/announce/0123456789abcdef0123456789abcdef",
         "created by": "BitComet/2.04", "url-list": ["http://seed.example.org/datei.bin"],
         "info": {"name": "datei.bin", "length": 5, "piece length": 16384, "pieces": b"\x01" * 20,
                  "publisher": "RMCANARY Person"}}
    p = tmp_path / "datei.torrent"
    p.write_bytes(_be(t))
    r = inspect_path(p, Options(engines=False))
    tracker = r.field("Torrent", "Tracker")
    assert tracker.value == "https://tracker.example.org/announce/0123… (32 Zeichen)" and tracker.risk == RISK_WARN
    assert r.field("Torrent: weitere Angaben", "Herausgeber (publisher)").risk == RISK_WARN
    urls = _vals(r, "Lesbare Texte", "Internetadresse (URL)")
    assert "http://seed.example.org/datei.bin" in urls  # ohne bencode-Rest („…binee“)
    assert not any("0123456789abcdef0123" in u for u in urls)
