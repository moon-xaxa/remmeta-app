"""PGP-Schlüssel, -Nachrichten und Schlüsselbund .kbx (Teil von ``keys.py``)."""

from __future__ import annotations

import base64
import hashlib
import struct
import zlib

from .. import fmt
from ..model import RISK_INFO, RISK_WARN
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import add_child
from .keys_base import G_CERT, G_PGP, _State, _ts
from .keys_cert import _cert


# --- PGP ------------------------------------------------------------------------------------------------------------

_PGP_ALGO = {1: "RSA", 2: "RSA (nur verschlüsseln)", 3: "RSA (nur signieren)", 16: "Elgamal", 17: "DSA", 18: "ECDH",
             19: "ECDSA", 22: "EdDSA", 25: "X25519", 26: "X448", 27: "Ed25519", 28: "Ed448"}
_PGP_CURVES = {"2b06010401da470f01": "Ed25519", "2b060104019755010501": "Curve25519",
               "2a8648ce3d030107": "NIST P-256", "2b81040022": "NIST P-384", "2b81040023": "NIST P-521",
               "2b2403030208010107": "Brainpool P-256", "2b240303020801010b": "Brainpool P-384",
               "2b240303020801010d": "Brainpool P-512"}
_SIG_TYPES = {0x10: "Beglaubigung", 0x11: "Beglaubigung (nicht geprüft)", 0x12: "Beglaubigung (flüchtig geprüft)",
              0x13: "Beglaubigung (gründlich geprüft)", 0x18: "Unterschlüssel-Bindung", 0x19: "Rückbindung",
              0x1F: "direkte Schlüssel-Signatur", 0x20: "Widerruf des Schlüssels", 0x28: "Widerruf des Unterschlüssels",
              0x30: "Widerruf einer Beglaubigung", 0x00: "Signatur (Binärdaten)", 0x01: "Signatur (Text)",
              0x40: "Zeitstempel"}


def _pgp_packets(b: bytes):
    """(Tag, Inhalt) aller Pakete; Teil-Längen (neues Format) werden zusammengesetzt."""
    pos = 0
    while pos < len(b):
        h = b[pos]
        if not h & 0x80:
            raise ValueError(f"kein PGP-Paket an Stelle {pos}")
        if h & 0x40:  # neues Format
            tag = h & 0x3F
            pos += 1
            body = b""
            while True:
                l0 = b[pos]
                if l0 < 192:
                    n, pos = l0, pos + 1
                elif l0 < 224:
                    n, pos = ((l0 - 192) << 8) + b[pos + 1] + 192, pos + 2
                elif l0 == 255:
                    n, pos = struct.unpack(">I", b[pos + 1:pos + 5])[0], pos + 5
                else:  # Teil-Länge
                    n = 1 << (l0 & 0x1F)
                    body += b[pos + 1:pos + 1 + n]
                    pos += 1 + n
                    continue
                body += b[pos:pos + n]
                pos += n
                break
        else:
            tag, lt = (h >> 2) & 0x0F, h & 3
            if lt == 3:
                body, pos = b[pos + 1:], len(b)
            else:
                k = 1 << lt
                n = int.from_bytes(b[pos + 1:pos + 1 + k], "big")
                body = b[pos + 1 + k:pos + 1 + k + n]
                pos += 1 + k + n
        yield tag, body
        if pos > len(b):
            yield -1, b""  # Paket länger als die Daten: abgeschnitten
            return


def _mpi_end(b: bytes, pos: int) -> int:
    bits = struct.unpack(">H", b[pos:pos + 2])[0]
    return pos + 2 + (bits + 7) // 8


def _pgp_key(body: bytes) -> tuple[str, str, int, int, str]:
    """(Algorithmus-Beschreibung, Fingerabdruck, Erstellzeit, Ende des öffentlichen Teils, Schlüssel-ID)."""
    ver = body[0]
    created = struct.unpack(">I", body[1:5])[0]
    if ver in (5, 6):
        algo = body[5]
        n = struct.unpack(">I", body[6:10])[0]
        end = 10 + n
        pre = b"\x9a" if ver == 5 else b"\x9b"
        fp = hashlib.sha256(pre + len(body[:end]).to_bytes(4, "big") + body[:end]).hexdigest().upper()
        return _PGP_ALGO.get(algo, f"Verfahren {algo}"), fp, created, end, fp[:16]
    if ver == 3:
        algo = body[7]
        end = _mpi_end(body, 8)
        end = _mpi_end(body, end)
        return _PGP_ALGO.get(algo, f"Verfahren {algo}") + " (Version 3)", "", created, end, body[end - 10:end - 2].hex()
    algo = body[5]
    pos = 6
    desc = _PGP_ALGO.get(algo, f"Verfahren {algo}")
    if algo in (1, 2, 3):
        bits = struct.unpack(">H", body[pos:pos + 2])[0]
        desc += f", {bits} Bit"
        pos = _mpi_end(body, _mpi_end(body, pos))
    elif algo == 17:
        for _ in range(4):
            pos = _mpi_end(body, pos)
    elif algo == 16:
        for _ in range(3):
            pos = _mpi_end(body, pos)
    elif algo in (18, 19, 22):
        n = body[pos]
        desc += ", " + _PGP_CURVES.get(body[pos + 1:pos + 1 + n].hex(), "Kurve " + body[pos + 1:pos + 1 + n].hex())
        pos = _mpi_end(body, pos + 1 + n)
        if algo == 18:
            pos += 1 + body[pos]
    elif algo in (25, 26, 27, 28):
        pos += {25: 32, 26: 56, 27: 32, 28: 57}[algo]
    pub = body[:pos]
    fp = hashlib.sha1(b"\x99" + len(pub).to_bytes(2, "big") + pub).hexdigest().upper()
    return desc, fp, created, pos, fp[-16:]


def _pgp_subpackets(b: bytes):
    pos = 0
    while pos < len(b):
        l0 = b[pos]
        if l0 < 192:
            n, pos = l0, pos + 1
        elif l0 < 255:
            n, pos = ((l0 - 192) << 8) + b[pos + 1] + 192, pos + 2
        else:
            n, pos = struct.unpack(">I", b[pos + 1:pos + 5])[0], pos + 5
        if n == 0:
            break
        yield b[pos] & 0x7F, b[pos + 1:pos + n]
        pos += n


_CIPHERS = {1: "IDEA", 2: "3DES", 3: "CAST5", 4: "Blowfish", 7: "AES-128", 8: "AES-192", 9: "AES-256", 10: "Twofish",
            11: "Camellia-128", 12: "Camellia-192", 13: "Camellia-256"}


def _kbx(st: _State, b: bytes) -> None:
    """GnuPG-Schlüsselbund (pubring.kbx): Kopf mit Zeiten, dann je Block ein OpenPGP-Schlüssel oder X.509-Zertifikat."""
    r = st.r
    g = "GnuPG-Schlüsselbund"
    st.contents.append("GnuPG-Schlüsselbund (Adressbuch aller importierten Schlüssel)")
    pos = n_pgp = n_x509 = 0
    while pos + 16 <= len(b):
        blen, btype = struct.unpack(">IB", b[pos:pos + 5])
        if blen < 16 or pos + blen > len(b):
            r.add(g, "Hinweis", "Datei endet vorzeitig oder ist beschädigt")
            break
        blob = b[pos:pos + blen]
        if btype == 1 and blob[8:12] == b"KBXf":
            created, maint = struct.unpack(">II", blob[16:24])
            if created:
                r.add(g, "Angelegt", _ts(created), risk=RISK_INFO, cat=CAT_TIME,
                      note="wann GnuPG auf diesem Rechner zum ersten Mal benutzt wurde")
            if maint:
                r.add(g, "Zuletzt gepflegt", _ts(maint), risk=RISK_INFO, cat=CAT_TIME)
        elif btype in (2, 3):
            off, ln = struct.unpack(">II", blob[8:16])
            data = blob[off:off + ln]
            if btype == 2:
                n_pgp += 1
                if n_pgp <= 50:
                    _pgp(st, data, {})
            else:
                n_x509 += 1
                _cert(st, data, "im GnuPG-Schlüsselbund (gpgsm)")
        pos += blen
    x509_text = f", {fmt.num(n_x509)} X.509-Zertifikate" if n_x509 else ""
    r.add(g, "Einträge", f"{fmt.num(n_pgp)} PGP-Schlüssel{x509_text}",
          risk=RISK_WARN if n_pgp > 1 else "", cat=CAT_PERSON,
          note="alle importierten Schlüssel: zeigt, mit wem der Besitzer verschlüsselt kommuniziert")
    if n_pgp > 50:
        r.add(g, "Weitere Schlüssel", f"{fmt.num(n_pgp - 50)} nicht einzeln aufgeführt")


def _pgp(st: _State, data: bytes, headers: dict, depth: int = 0) -> None:
    r = st.r
    g = G_PGP
    for k, v in headers.items():
        if k.lower() == "version":
            r.add(g, "Erstellt mit", v, risk=RISK_INFO, cat=CAT_SOFTWARE)
        elif k.lower() == "comment":
            r.add(g, "Kommentar (Kopf)", v[:300], risk=RISK_INFO, cat=CAT_TEXT)
        else:
            r.add(g, k, v[:300], risk=RISK_INFO)
    own_ids: set[str] = set()
    certifiers: dict[str, int] = {}
    sig_times: list[int] = []
    n_keys = n_uids = 0
    try:
        packets = list(_pgp_packets(data))
    except (ValueError, IndexError, struct.error) as e:
        r.add(g, "Fehler", f"PGP-Daten nicht lesbar ({str(e)[:100]})")
        return
    for tag, body in packets[:2000]:
        try:
            if tag == -1:
                r.add(g, "Hinweis", "letztes Paket endet vorzeitig (Datei abgeschnitten?)")
                continue
            if tag in (5, 6, 7, 14):
                desc, fp, created, end, keyid = _pgp_key(body)
                own_ids.add(keyid)
                n_keys += 1
                sub = tag in (7, 14)
                label = "Unterschlüssel" if sub else "Hauptschlüssel"
                r.add(g, label, f"{desc}, erstellt {_ts(created)}", risk=RISK_INFO, cat=CAT_TIME)
                if fp:
                    r.add(g, f"{label}: Fingerabdruck", " ".join(fp[i:i + 4] for i in range(0, len(fp), 4)),
                          risk=RISK_INFO if not sub else "", cat=CAT_LINK_ID,
                          note="" if sub else "mit dieser Kennung lässt sich der Schlüssel auf Schlüsselservern finden")
                if tag in (5, 7):
                    usage = body[end] if end < len(body) else 0
                    st.note_private(f"PGP-{label}", usage != 0, g,
                                    "Privater Unterschlüssel" if sub else "Privater Schlüssel")
            elif tag == 13:
                n_uids += 1
                uid = body.decode("utf-8", "replace")
                r.add(g, "Benutzer-ID", uid[:300], risk=RISK_WARN, cat=CAT_PERSON,
                      note="Name und E-Mail-Adresse des Inhabers")
            elif tag == 17:
                for sp_type, sp in _pgp_subpackets(body):
                    if sp_type == 1 and len(sp) > 16:
                        hlen = struct.unpack("<H", sp[:2])[0]
                        img = sp[hlen:]
                        r.add(g, "Foto-ID", f"JPEG, {fmt.size(len(img), exact=False)} (als eingebettete Datei)",
                              risk=RISK_WARN, cat=CAT_PERSON, note="Foto des Inhabers im Schlüssel")
                        add_child(st.f, st.ctx, st.children, "pgp_foto.jpg", img, "PGP-Foto-ID")
            elif tag == 2 and body and body[0] in (4, 5, 6):
                _pgp_sig(st, g, body, own_ids, certifiers, sig_times)
            elif tag == 2 and body and body[0] == 3:
                sig_times.append(struct.unpack(">I", body[3:7])[0])
            elif tag == 1:
                kid = body[1:9].hex().upper() if body[0] == 3 else \
                    body[3:2 + body[1]].hex().upper() if body[0] == 6 and body[1] else ""
                if not kid.strip("0"):  # gpg --throw-keyids / --hidden-recipient: Kennung absichtlich genullt
                    r.add(g, "Verschlüsselt für", "verborgenen Empfänger (Schlüssel-ID weggelassen)", risk=RISK_INFO,
                          note="der Absender hat die Empfänger-Kennung absichtlich nicht mitgeschickt")
                else:
                    r.add(g, "Verschlüsselt für Schlüssel-ID" if len(kid) == 16 else "Verschlüsselt für Schlüssel",
                          kid, risk=RISK_INFO, cat=CAT_LINK_ID,
                          note="Empfänger der Nachricht; die ID lässt sich auf Schlüsselservern nachschlagen")
            elif tag == 3:
                if body[0] == 4:
                    s2k = {0: "einfach", 1: "gesalzen", 3: "gesalzen und wiederholt", 4: "Argon2"}.get(body[2], "?")
                    how = f"{_CIPHERS.get(body[1], f'Verfahren {body[1]}')}, Passwort-Ableitung {s2k}"
                else:
                    how = f"Paket-Version {body[0]}"
                r.add(g, "Mit Passwort verschlüsselt", how, note="symmetrisch: wer das Passwort kennt, kann lesen")
            elif tag == 8 and depth < 3:
                algo = body[0]
                raw = zlib.decompressobj(-15 if algo == 1 else 15).decompress(body[1:], 64 << 20) if algo in (1, 2) else b""
                if raw:
                    _pgp(st, raw, {}, depth + 1)
                else:
                    r.add(g, "Komprimierte Daten", f"Verfahren {algo} (nicht entpackt)")
            elif tag == 11:
                fmt_c, n = chr(body[0]), body[1]
                name = body[2:2 + n].decode("utf-8", "replace")
                when = struct.unpack(">I", body[2 + n:6 + n])[0]
                content = body[6 + n:]
                if name:
                    r.add(g, "Dateiname (signierte Daten)", name[:300], risk=RISK_WARN, cat=CAT_TEXT)
                if when:
                    r.add(g, "Datum (signierte Daten)", _ts(when), risk=RISK_INFO, cat=CAT_TIME)
                r.add(g, "Inhalt", f"{fmt.size(len(content), exact=False)} ({'Text' if fmt_c in 'tu' else 'binär'})"
                                   " – als eingebettete Datei untersucht")
                add_child(st.f, st.ctx, st.children, name or "pgp_inhalt", content, "PGP: signierte Daten")
            elif tag in (18, 9, 20):
                r.add(g, "Verschlüsselte Daten", fmt.size(len(body), exact=False))
        except (ValueError, IndexError, struct.error, zlib.error, KeyError):
            r.add(g, f"Paket {tag}", "nicht lesbar")
    if (n_keys or n_uids) and not any(c.startswith("PGP") for c in st.contents):
        st.contents.append("PGP-Schlüssel")
    others = {k: v for k, v in certifiers.items() if k not in own_ids and k[-16:] not in own_ids}
    if others:
        r.add(g, "Beglaubigt von", f"{fmt.num(len(others))} fremden Schlüsseln: " + ", ".join(list(others)[:15]),
              risk=RISK_INFO, cat=CAT_LINK_ID,
              note="Schlüssel-IDs anderer Personen, die diesen Schlüssel bestätigt haben (zeigt Bekanntschaften)")
    if sig_times and n_keys:
        r.add(g, "Signaturen", f"{fmt.num(len(sig_times))}, " + (_ts(sig_times[0]) if len(set(sig_times)) == 1 else
                                                                 f"{_ts(min(sig_times))} bis {_ts(max(sig_times))}"),
              risk=RISK_INFO, cat=CAT_TIME, note="Zeitpunkte der Bestätigungen von Namen und Unterschlüsseln")
    elif sig_times:
        r.add(g, "Signiert am", _ts(max(sig_times)), risk=RISK_INFO, cat=CAT_TIME)


def _pgp_sig(st: _State, g: str, body: bytes, own_ids: set[str], certifiers: dict[str, int],
             sig_times: list[int]) -> None:
    r = st.r
    ver, stype = body[0], body[1]
    if ver == 4:
        hl = struct.unpack(">H", body[4:6])[0]
        hashed = body[6:6 + hl]
        ul = struct.unpack(">H", body[6 + hl:8 + hl])[0]
        unhashed = body[8 + hl:8 + hl + ul]
    else:
        hl = struct.unpack(">I", body[4:8])[0]
        hashed = body[8:8 + hl]
        ul = struct.unpack(">I", body[8 + hl:12 + hl])[0]
        unhashed = body[12 + hl:12 + hl + ul]
    issuer = ""
    created = 0
    for sp_type, sp in list(_pgp_subpackets(hashed)) + list(_pgp_subpackets(unhashed)):
        if sp_type == 2:
            created = struct.unpack(">I", sp[:4])[0]
        elif sp_type == 16:
            issuer = issuer or sp.hex().upper()
        elif sp_type == 33:
            issuer = sp[1:].hex().upper()[-16:]
        elif sp_type == 9 and stype in (0x10, 0x11, 0x12, 0x13, 0x1F) and created:
            r.add(g, "Läuft ab", _ts(created + struct.unpack(">I", sp[:4])[0]))
        elif sp_type == 20 and len(sp) >= 8:
            nl, vl = struct.unpack(">HH", sp[4:8])
            name = sp[8:8 + nl].decode("utf-8", "replace")
            val = sp[8 + nl:8 + nl + vl].decode("utf-8", "replace") if sp[0] & 0x80 else sp[8 + nl:8 + nl + vl].hex()
            r.add(g, f"Notiz „{name[:80]}“", val[:300], risk=RISK_WARN if "proof" in name or "@" in val else RISK_INFO,
                  cat=CAT_TEXT, note="Zusatzangabe in der Signatur (z. B. Nachweise für Online-Konten)")
        elif sp_type == 24:
            r.add(g, "Bevorzugter Schlüsselserver", sp.decode("utf-8", "replace")[:300], risk=RISK_INFO)
        elif sp_type == 26:
            r.add(g, "Richtlinien-Adresse", sp.decode("utf-8", "replace")[:300], risk=RISK_INFO)
        elif sp_type == 28:
            r.add(g, "Unterzeichner (Benutzer-ID)", sp.decode("utf-8", "replace")[:300], risk=RISK_WARN,
                  cat=CAT_PERSON)
    if created:
        sig_times.append(created)
    if stype in (0x20, 0x28, 0x30):
        r.add(g, "Widerruf", f"{_SIG_TYPES.get(stype)} am {_ts(created)}", risk=RISK_INFO)
    if stype in (0x10, 0x11, 0x12, 0x13) and issuer:
        certifiers[issuer] = created
    if stype in (0x00, 0x01, 0x40):
        r.add(g, "Signatur", f"{_SIG_TYPES[stype]}, Schlüssel-ID {issuer or '?'}", risk=RISK_INFO, cat=CAT_LINK_ID)


def _dearmor_pgp(block: str) -> tuple[bytes, dict]:
    lines = block.splitlines()
    headers: dict[str, str] = {}
    i = 1
    while i < len(lines) and lines[i].strip() and ":" in lines[i]:
        k, _, v = lines[i].partition(":")
        headers[k.strip()] = v.strip()
        i += 1
    body = [ln.strip() for ln in lines[i:] if ln.strip() and not ln.startswith(("-----", "="))]
    return base64.b64decode("".join(body)), headers


_TRUST_EKU = {"1.3.6.1.5.5.7.3.1": "Server", "1.3.6.1.5.5.7.3.2": "Client-Anmeldung",
              "1.3.6.1.5.5.7.3.3": "Code-Signatur", "1.3.6.1.5.5.7.3.4": "E-Mail", "1.3.6.1.5.5.7.3.8": "Zeitstempel",
              "2.5.29.37.0": "alles"}


def _tlvs(b: bytes):
    """Einfache DER-Zerlegung einer Ebene: (Tag, Inhalt, Rohbytes)."""
    pos = 0
    while pos + 2 <= len(b):
        tag, n = b[pos], b[pos + 1]
        hl = 2
        if n & 0x80:
            k = n & 0x7F
            n, hl = int.from_bytes(b[pos + 2:pos + 2 + k], "big"), 2 + k
        yield tag, b[pos + hl:pos + hl + n], b[pos:pos + hl + n]
        pos += hl + n


def _cert_aux(st: _State, aux: bytes) -> None:
    """OpenSSL „TRUSTED CERTIFICATE“: Vertrauenseinstellungen und Alias (X509_CERT_AUX) hinter dem Zertifikat."""
    from asn1crypto.core import ObjectIdentifier

    for tag, body, _raw in _tlvs(aux):
        if tag != 0x30:
            continue
        for t2, b2, _r2 in _tlvs(body):
            if t2 in (0x30, 0xA0):
                oids = []
                for t3, _b3, r3 in _tlvs(b2):
                    if t3 == 0x06:
                        d = ObjectIdentifier.load(r3).dotted
                        oids.append(_TRUST_EKU.get(d, d))
                st.r.add(G_CERT, "Vertraut für" if t2 == 0x30 else "Misstraut für", ", ".join(oids) or "nichts",
                         note="Vertrauenseinstellung von OpenSSL (openssl x509 -addtrust)")
            elif t2 == 0x0C:
                st.r.add(G_CERT, "Anzeigename (Alias)", b2.decode("utf-8", "replace")[:300], risk=RISK_WARN,
                         cat=CAT_TEXT, note="frei gewählter Name (openssl x509 -setalias)")
        break
