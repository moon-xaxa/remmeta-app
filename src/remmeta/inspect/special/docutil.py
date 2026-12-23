"""Gemeinsame Helfer für Dokument-Analysen (PDF, Office, OpenDocument, RTF).

- XML sicher lesen (keine Entities, kein Netz, keine DTD, Größenlimit)
- Pfade mit Benutzernamen und Internetadressen in Texten finden
- Namen aus Zertifikaten (Signaturen) lesen, ohne Kryptografie-Bibliothek
- eingebettete Daten als Kind-Datei ablegen (mit Limits)
"""

from __future__ import annotations

import re
import urllib.parse
import zipfile

from lxml import etree

from ..base import ZIP_ERRORS, Context, FileInput
from ..model import RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_PATH, CAT_PERSON

MAX_XML = 64 * 1024 * 1024  # größere XML-Teile werden nicht geparst

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False,
                          remove_comments=False, recover=True)


class PartsZip(zipfile.ZipFile):
    """ZIP-Dokument, das mitschreibt, welche Teile sich nicht lesen ließen (``broken``) oder zu groß sind (``big``)."""

    def __init__(self, path):
        self.broken: list[str] = []
        self.big: list[str] = []
        super().__init__(path)

    def part(self, name: str, limit: int) -> bytes:
        """Ganzer Teil; leer, wenn er fehlt, beschädigt oder größer als ``limit`` ist."""
        try:
            zi = self.getinfo(name)
        except KeyError:
            return b""
        if zi.file_size > limit:
            self.big.append(name)
            return b""
        if zi.flag_bits & 1:
            return b""  # verschlüsselt: melden die Leser selbst
        try:
            return self.read(zi)
        except ZIP_ERRORS:
            self.broken.append(name)
            return b""

    def report(self, r: AnalyzerResult, group: str) -> None:
        r.unread(group, self.broken)
        r.unread(group, self.big, too_big=True)


def parse_xml(data: bytes):
    """Wurzelelement oder None. Unsichere Konstrukte (Entities, externe DTDs) werden nie aufgelöst."""
    if not data or len(data) > MAX_XML:
        return None
    try:
        root = etree.fromstring(data, _PARSER)
    except (etree.XMLSyntaxError, ValueError):
        return None
    return root


def local(tag) -> str:
    """Name ohne Namensraum („{ns}author“ → „author“)."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def attr(el, name: str) -> str | None:
    """Attribut nach lokalem Namen (Namensraum egal)."""
    for k, v in el.attrib.items():
        if local(k) == name:
            return v
    return None


def text_of(el, limit: int = 4000) -> str:
    """Gesamter Text eines Elements, Leerraum zusammengefasst."""
    s = " ".join(t.strip() for t in el.itertext() if t and t.strip())
    return s[:limit]


# Absolute Pfade auf einem Rechner (Windows, Netzlaufwerk, macOS/Linux-Benutzerordner) und file:-Adressen
PATH_RE = re.compile(
    r"(?<![\w./:%-])(?:file:/{2,3}(?:[A-Za-z]:|[\w.-]+)?[\\/]?[^\"'<>|\r\n\t]*|"
    r"(?:[A-Za-z]:[\\/]|\\\\[\w.$-]+\\)[^\"'<>|\r\n\t]{2,}|"
    r"/(?:Users|home|Volumes|mnt|media)/[^\"'<>|\r\n\t]{2,})")
URL_RE = re.compile(r"https?://[^\s\"'<>)\]}]+", re.I)
EMAIL_RE = re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})*\.[A-Za-z]{2,24}")
_AFTER_FILE = re.compile(r"^(.*?[\\/][^\\/\s]+\.[A-Za-z0-9]{1,8})[\s,;]")
_USER_DIR = re.compile(r"(?:[A-Za-z]:[\\/](?:Users|Benutzer|Dokumente und Einstellungen|Documents and Settings)"
                       r"[\\/]|/(?:Users|home)/)([^\\/]+)", re.I)


def find_paths(text: str, limit: int = 50) -> list[str]:
    out: list[str] = []
    for m in PATH_RE.finditer(text):
        p = urllib.parse.unquote(m.group(0)).strip()
        cut = _AFTER_FILE.match(p)  # Leerzeichen sind in Pfaden erlaubt; nach einem Dateinamen beginnt aber Text
        if cut:
            p = cut.group(1)
        p = p.rstrip(".,;)")
        if len(p) > 3 and p not in out:
            out.append(p[:500])
            if len(out) >= limit:
                break
    return out


def user_of_path(path: str) -> str | None:
    """Benutzername aus „C:\\Users\\<name>\\…“ bzw. „/Users/<name>/…“ (sonst None)."""
    m = _USER_DIR.search(re.sub(r"file:/+", "/", path, flags=re.I))
    if not m:
        return None
    name = m.group(1)
    return None if name.lower() in ("public", "default", "all users", "öffentlich", "shared") else name


def add_path(r: AnalyzerResult, group: str, label: str, path: str, note: str = "") -> None:
    """Pfad vom Rechner des Erstellers melden; ein Benutzername darin zusätzlich als Name (einmal je Gruppe)."""
    r.add(group, label, path, risk=RISK_WARN, cat=CAT_PATH, note=note)
    user = user_of_path(path)
    if user and not any(f.name == "Benutzername aus Pfad" and f.value == user for f in r.groups.get(group, [])):
        r.add(group, "Benutzername aus Pfad", user, risk=RISK_WARN, cat=CAT_PERSON,
              note="Name des Benutzerkontos auf dem Rechner, auf dem die Datei bearbeitet wurde")


def norm_path(path: str) -> str:
    """Vergleichsform eines Pfads (file:-Adresse, Schrägstriche, Prozent-Kodierung, Groß/klein egal)."""
    p = urllib.parse.unquote(path.strip())
    p = re.sub(r"^file:/*", "", p, flags=re.I)
    return p.replace("/", "\\").strip("\\").lower()


def is_local_target(target: str) -> bool:
    """Verweist das Ziel einer Beziehung/eines Links auf eine Datei auf einem Rechner (statt Internet)?"""
    t = target.strip().lower()
    return t.startswith(("file:", "\\\\")) or bool(re.match(r"[a-z]:[\\/]", t)) or t.startswith(("/users/", "/home/"))


# --- Zertifikate (DER) -------------------------------------------------------------------------------------------

_OIDS = {
    b"\x55\x04\x03": "CN", b"\x55\x04\x0a": "O", b"\x55\x04\x0b": "OU", b"\x55\x04\x06": "C", b"\x55\x04\x07": "L",
    b"\x55\x04\x08": "ST", b"\x55\x04\x05": "Seriennummer", b"\x2a\x86\x48\x86\xf7\x0d\x01\x09\x01": "E-Mail",
    b"\x55\x04\x2a": "Vorname", b"\x55\x04\x04": "Nachname",
}
_STRING_TAGS = {0x0C: "utf-8", 0x13: "ascii", 0x14: "latin-1", 0x16: "ascii", 0x1E: "utf-16-be", 0x1A: "ascii"}


_ATTR_LABEL = {"common_name": "CN", "organization_name": "O", "organizational_unit_name": "OU", "country_name": "C",
               "locality_name": "L", "state_or_province_name": "ST", "serial_number": "Seriennummer",
               "email_address": "E-Mail", "given_name": "Vorname", "surname": "Nachname"}


def signer_names(der: bytes, limit: int = 12) -> list[str]:
    """Namensbestandteile nur der unterzeichnenden Zertifikate einer PKCS#7/CMS-Signatur (ohne CA-Kette).

    Fällt auf ``cert_names`` zurück, wenn sich die Signatur nicht zerlegen lässt."""
    try:
        from asn1crypto import cms

        ci = cms.ContentInfo.load(der)
        sd = ci["content"]
        if ci["content_type"].native != "signed_data":
            return cert_names(der, limit)
        certs = [c.chosen for c in sd["certificates"] or [] if c.name == "certificate"]
        want: set = set()
        for si in sd["signer_infos"]:
            sid = si["sid"]
            if sid.name == "issuer_and_serial_number":
                want.add((sid.chosen["issuer"].dump(), sid.chosen["serial_number"].native))
            else:
                want.add(sid.chosen.native)
        pick = [c for c in certs if (c.issuer.dump(), c.serial_number) in want or c.key_identifier in want] or \
            [c for c in certs if not c.ca] or certs
        out: list[str] = []
        for c in pick:
            for rdn in c.subject.chosen:
                for atv in rdn:
                    label = _ATTR_LABEL.get(atv["type"].native)
                    if label:
                        out.append(f"{label}={atv['value'].native}")
        return list(dict.fromkeys(out))[:limit] if out else cert_names(der, limit)
    except (ValueError, KeyError, TypeError, AttributeError):
        return cert_names(der, limit)


def cert_names(der: bytes, limit: int = 12) -> list[str]:
    """Namensbestandteile aller Zertifikate in einer PKCS#7-Signatur (CN, O, E-Mail …), in Fundreihenfolge.

    Einfache Suche nach den Kennungen (OIDs) mit folgendem Text; genügt zum Anzeigen, prüft nichts.
    """
    found: list[tuple[int, str]] = []
    for oid, label in _OIDS.items():
        pat = b"\x06" + bytes([len(oid)]) + oid
        pos = 0
        while len(found) < 400:
            i = der.find(pat, pos)
            if i < 0:
                break
            pos = i + len(pat)
            if pos + 2 > len(der) or der[pos] not in _STRING_TAGS:
                continue
            n = der[pos + 1]
            start = pos + 2
            if n & 0x80:  # lange Längenangabe
                k = n & 0x7F
                if k > 2:
                    continue
                n = int.from_bytes(der[start:start + k], "big")
                start += k
            raw = der[start:start + n]
            try:
                val = raw.decode(_STRING_TAGS[der[pos]])
            except UnicodeDecodeError:
                continue
            if val:
                found.append((i, f"{label}={val}"))
    return list(dict.fromkeys(item for _, item in sorted(found)))[:limit]


# --- Kind-Dateien ------------------------------------------------------------------------------------------------

def add_child(f: FileInput, ctx: Context, children: list[EmbeddedItem], name: str, data: bytes, origin: str,
              note: str = "") -> bool:
    """Daten als eingebettete Datei ablegen (rekursive Analyse). False, wenn Limits das verhindern."""
    lim = ctx.options.limits
    if not (ctx.options.recurse and f.depth < lim.max_depth):
        return False
    if len(children) >= lim.max_children or len(data) > lim.max_child_size or \
            ctx.extracted_total + len(data) > lim.max_total_extracted:
        return False
    dst = ctx.new_temp_path(name)
    dst.write_bytes(data)
    ctx.extracted_total += len(data)
    children.append(EmbeddedItem(name, origin, len(data), path=dst, note=note))
    return True
