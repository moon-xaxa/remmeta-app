"""V6i: Zertifikate/Schlüssel und 3D/CAD. Nur ausgedachte Testdaten (RMCANARY)."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import struct

import pytest
from asn1crypto import keys, x509

import fixtures_v6i as F
from remmeta.core.detect import detect
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN

G = "Schlüsseldatei"
G3 = "3D/CAD-Datei"
GP = "3D/CAD: Dateiverweise"


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def _all_text(report) -> str:
    return "\n".join(f"{f.name}={f.value}" for c in report.walk() for fs in c.groups.values() for f in fs)


def _cert_der() -> tuple[bytes, bytes]:
    """Selbst ausgestelltes Zertifikat (Signatur nur Füllbytes, wird nicht geprüft) und passender RSA-Schlüssel."""
    n = (1 << 2047) + 12345  # kein echter Schlüssel; es geht nur um Aufbau und Abgleich
    pub = keys.PublicKeyInfo({"algorithm": {"algorithm": "rsa"},
                              "public_key": keys.RSAPublicKey({"modulus": n, "public_exponent": 65537})})
    name = x509.Name.build({"common_name": "RMCANARY Person", "email_address": "rmcanary@example.org",
                            "organizational_unit_name": "rmcanary@DESKTOP-AB12CDE", "locality_name": "Canaryhausen",
                            "country_name": "DE"})
    tbs = x509.TbsCertificate({
        "version": "v3", "serial_number": 0xC0FFEE, "signature": {"algorithm": "sha256_rsa"},
        "issuer": name, "subject": name,
        "validity": {"not_before": x509.Time({"utc_time": dt.datetime(2024, 5, 6, 7, 8, 9, tzinfo=dt.UTC)}),
                     "not_after": x509.Time({"utc_time": dt.datetime(2025, 5, 6, 7, 8, 9, tzinfo=dt.UTC)})},
        "subject_public_key_info": pub,
        "extensions": [{"extn_id": "extended_key_usage", "extn_value": ["client_auth", "email_protection"]},
                       {"extn_id": "subject_alt_name",
                        "extn_value": [x509.GeneralName({"rfc822_name": "rmcanary@example.org"})]}]})
    cert = x509.Certificate({"tbs_certificate": tbs, "signature_algorithm": {"algorithm": "sha256_rsa"},
                             "signature_value": b"\x00" * 256})
    priv = keys.PrivateKeyInfo({
        "version": 0, "private_key_algorithm": {"algorithm": "rsa"},
        "private_key": keys.RSAPrivateKey({"version": 0, "modulus": n, "public_exponent": 65537,
                                           "private_exponent": 3, "prime1": 5, "prime2": 7, "exponent1": 1,
                                           "exponent2": 1, "coefficient": 1})})
    return cert.dump(), priv.dump()


def _pem(kind: str, der: bytes) -> str:
    b64 = base64.b64encode(der).decode()
    return f"-----BEGIN {kind}-----\n" + "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64)) + \
        f"\n-----END {kind}-----\n"


def test_certificate_and_key(tmp_path):
    cert, priv = _cert_der()
    p = tmp_path / "ich.pem"
    p.write_text(_pem("PRIVATE KEY", priv) + _pem("CERTIFICATE", cert))
    before = p.read_bytes()
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "pem"
    assert _vals(r, "Zertifikat", "Inhaber: E-Mail") == ["rmcanary@example.org"]
    assert r.field("Zertifikat", "Inhaber: Abteilung").note.startswith("enthält einen Windows-Rechnernamen")
    assert _vals(r, "Zertifikat", "Inhaber: Ort") == ["Canaryhausen"]
    assert _vals(r, "Zertifikat", "Gültig ab") == ["06.05.2024 07:08:09 UTC"]
    assert _vals(r, "Zertifikat", "Seriennummer") == ["C0FFEE"]
    assert "E-Mail (S/MIME)" in _vals(r, "Zertifikat", "Verwendung")[0]
    assert _vals(r, G, "Privater Schlüssel") == ["RSA, 2048 Bit, unverschlüsselt"]
    assert r.field(G, "Passt zum Zertifikat").risk == RISK_WARN
    assert any("privaten Schlüssel (unverschlüsselt)" in w for w in r.warnings)
    # der geheime Teil steht nirgends im Bericht
    assert base64.b64encode(priv)[100:140].decode() not in _all_text(r)
    assert p.read_bytes() == before
    # dasselbe Zertifikat binär (DER, .cer)
    d = tmp_path / "ich.cer"
    d.write_bytes(cert)
    rd = inspect_path(d, Options(engines=False))
    assert rd.kind == "der" and _vals(rd, "Zertifikat", "Seriennummer") == ["C0FFEE"]


def test_ssh_keys(tmp_path):
    blob = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + b"\x11" * 32
    b64 = base64.b64encode(blob).decode()
    pub = tmp_path / "id_ed25519.pub"
    pub.write_text(f"ssh-ed25519 {b64} rmcanary@canary-laptop\n")
    r = inspect_path(pub, Options(engines=False))
    assert r.kind == "ssh_keys"
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    assert _vals(r, "SSH-Schlüssel", "Schlüssel 1") == [f"Ed25519, {fp}"]
    assert r.field("SSH-Schlüssel", "Schlüssel 1: Kommentar").risk == RISK_WARN
    kh = tmp_path / "known_hosts"
    kh.write_text(f"server.example.org,203.0.113.5 ssh-ed25519 {b64}\n|1|abc=|def= ssh-ed25519 {b64}\n")
    rk = inspect_path(kh, Options(engines=False))
    assert _vals(rk, "SSH-Schlüssel", "Schlüssel 1: Server") == ["server.example.org,203.0.113.5"]
    assert _vals(rk, "SSH-Schlüssel", "Server") == ["2, davon 1 verschleiert"]
    # OpenSSH-Privatschlüssel ohne Passwort: Kommentar lesbar, geheimer Teil nicht angezeigt
    def s(b: bytes) -> bytes:
        return struct.pack(">I", len(b)) + b
    priv = struct.pack(">II", 7, 7) + s(b"ssh-ed25519") + s(b"\x11" * 32) + s(b"\x22" * 64) + \
        s(b"rmcanary@canary-laptop") + b"\x01\x02\x03"
    body = b"openssh-key-v1\x00" + s(b"none") + s(b"none") + s(b"") + struct.pack(">I", 1) + s(blob) + s(priv)
    k = tmp_path / "id_ed25519"
    k.write_text(_pem("OPENSSH PRIVATE KEY", body))
    rp = inspect_path(k, Options(engines=False))
    assert _vals(rp, "SSH-Schlüssel", "Privater Schlüssel") == ["OpenSSH, Ed25519, unverschlüsselt"]
    assert _vals(rp, "SSH-Schlüssel", "Kommentar") == ["rmcanary@canary-laptop"]
    assert ("22" * 16) not in _all_text(rp)


def test_pgp_public_key(tmp_path):
    # Version-4-Schlüssel (Ed25519) mit Benutzer-ID und einer Beglaubigung durch einen fremden Schlüssel
    keybody = bytes([4]) + struct.pack(">I", 1_715_000_000) + bytes([22, 9]) + \
        bytes.fromhex("2b06010401da470f01") + struct.pack(">H", 263) + b"\x40" + b"\x33" * 32
    uid = b"RMCANARY Person <rmcanary@example.org>"
    hashed = bytes([5, 2]) + struct.pack(">I", 1_715_000_100)
    unhashed = bytes([9, 16]) + bytes.fromhex("AABBCCDDEEFF0011")
    sig = bytes([4, 0x10, 22, 8]) + struct.pack(">H", len(hashed)) + hashed + struct.pack(">H", len(unhashed)) + \
        unhashed + b"\x00\x00" + b"\x00" * 10
    data = b""
    for tag, body in ((6, keybody), (13, uid), (2, sig)):
        data += bytes([0xC0 | tag, len(body)]) + body
    p = tmp_path / "schluessel.gpg"
    p.write_bytes(data)
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "pgp"
    assert _vals(r, "PGP-Schlüssel", "Benutzer-ID") == [uid.decode()]
    fp = hashlib.sha1(b"\x99" + len(keybody).to_bytes(2, "big") + keybody).hexdigest().upper()
    assert _vals(r, "PGP-Schlüssel", "Hauptschlüssel: Fingerabdruck")[0].replace(" ", "") == fp
    assert "AABBCCDDEEFF0011" in _vals(r, "PGP-Schlüssel", "Beglaubigt von")[0]
    armored = tmp_path / "schluessel.asc"
    armored.write_text("-----BEGIN PGP PUBLIC KEY BLOCK-----\nComment: RMCANARY Kommentar\n\n"
                       + base64.b64encode(data).decode() + "\n=abcd\n-----END PGP PUBLIC KEY BLOCK-----\n")
    ra = inspect_path(armored, Options(engines=False))
    assert _vals(ra, "PGP-Schlüssel", "Benutzer-ID") == [uid.decode()]
    assert _vals(ra, "PGP-Schlüssel", "Kommentar (Kopf)") == ["RMCANARY Kommentar"]


@pytest.mark.parametrize("name, data, kind", [
    ("teil.stl", F.stl_binary(), "stl"), ("szene.glb", F.glb(), "glb"), ("stuhl.fbx", F.fbx_binary(), "fbx"),
    ("szene.blend", F.blend(), "blend"), ("plan.dxf", F.dxf().encode(), "dxf"),
    ("halter.step", F.step().encode(), "step"),
    ("vase.3mf", F.threemf(), "3mf"), ("sofa.dae", F.dae().encode(), "dae"), ("scan.ply", F.ply(), "ply"),
])
def test_detect_3d(tmp_path, name, data, kind):
    p = tmp_path / name
    p.write_bytes(data)
    assert detect(p).kind == kind


def test_3d_paths_and_creator(tmp_path):
    obj, mtl = F.obj_and_mtl()
    (tmp_path / "haus.obj").write_text(obj)
    (tmp_path / "haus.mtl").write_text(mtl)
    r = inspect_path(tmp_path / "haus.obj", Options(engines=False))
    assert r.kind == "obj3d"
    assert _vals(r, GP, "Textur (map_Kd)") == [F.USERPATH + "\\tapete.jpg"]
    assert "RMCANARY_USER" in _vals(r, GP, "Benutzername aus Pfad")

    p = tmp_path / "stuhl.fbx"
    p.write_bytes(F.fbx_binary())
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, G3, "Erstellt am") == ["06.05.2024 07:08:09"]
    assert _vals(r, G3, "Metadaten: Author") == ["RMCANARY_AUTHOR"]
    assert _vals(r, GP, "Gespeichert unter") == [F.USERPATH + "\\RMCANARY.fbx"]
    assert any(c.kind == "png" for c in r.children)

    p = tmp_path / "szene.blend"
    p.write_bytes(F.blend())
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, G3, "Erstellt mit") == ["Blender 3.6"]
    assert _vals(r, G3, "Gespeichert unter") == [F.USERPATH + "\\RMCANARY_szene.blend"]
    assert _vals(r, GP, "Verknüpfte .blend-Datei") == ["//bibliothek/moebel.blend"]
    assert any(c.name == "blend_vorschau.png" for c in r.children)

    p = tmp_path / "plan.dxf"
    p.write_text(F.dxf())
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, G3, "Zuletzt gespeichert von") == ["RMCANARY_USER"]
    assert _vals(r, G3, "Zeitzone") == ["UTC+02:00"]
    assert _vals(r, G3, "Gesamte Bearbeitungszeit") == ["1:30:00 h"]

    p = tmp_path / "halter.step"
    p.write_text(F.step())
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, G3, "Autor") == ["RMCANARY_AUTHOR"]
    assert _vals(r, G3, "Erstellt mit") == ["SolidWorks 2023"]
    assert _vals(r, G3, "Dateiname beim Export") == ["C:\\Users\\RMCANARY_USER\\halter.step"]

    p = tmp_path / "vase.3mf"
    p.write_bytes(F.threemf())
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, G3, "DesignerUserId") == ["1234567890"]
    assert "ZIP-Archiv" in r.groups


def test_gltf_and_broken(tmp_path):
    p = tmp_path / "szene.gltf"
    p.write_text(F.gltf_text())
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "gltf"
    assert _vals(r, G3, "Erstellt mit") == ["Khronos glTF Blender I/O v3.6.27"]
    assert _vals(r, G3, "Zusatzangabe (asset): author") == ["RMCANARY_SKETCHFAB"]
    assert any(c.kind == "png" for c in r.children)  # Bild aus data:-Adresse
    # abgeschnittene Dateien: keine Ausnahme, nur Hinweis
    for name, data in (("kaputt.fbx", F.fbx_binary()[:200]), ("kaputt.blend", F.blend()[:300]),
                       ("kaputt.glb", F.glb()[:40])):
        q = tmp_path / name
        q.write_bytes(data)
        rq = inspect_path(q, Options(engines=False))
        assert not [e for e in rq.errors if "3D/CAD" in e]
