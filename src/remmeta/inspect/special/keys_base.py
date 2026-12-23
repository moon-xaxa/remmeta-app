"""Schlüssel und Zertifikate: Gruppen, Grenzen, gemeinsamer Zustand und kleine Hilfen (Teil von ``keys.py``)."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import re

from asn1crypto import x509

from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_PERSON, CAT_PLACE, CAT_SECRET

G = "Schlüsseldatei"
G_CERT = "Zertifikat"
G_SSH = "SSH-Schlüssel"
G_PGP = "PGP-Schlüssel"
MAX_FILE = 32 << 20
MAX_CERTS = 12
MAX_LINES = 40

KINDS = ("pem", "der", "pkcs12", "jks", "pgp", "ssh_keys", "ppk")

_PRIV_WARN = "Datei enthält einen privaten Schlüssel"
_PRIV_NOTE = "der geheime Teil wird nicht angezeigt; wer die Datei hat, kann sich als Inhaber ausgeben"


# --- Hilfen ---------------------------------------------------------------------------------------------------------

def _t(v) -> str:
    if isinstance(v, dt.datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=dt.UTC)
        return f"{v.astimezone(dt.UTC):%d.%m.%Y %H:%M:%S} UTC"
    return str(v)


def _ts(sec: int) -> str:
    try:
        return _t(dt.datetime.fromtimestamp(sec, dt.UTC))
    except (OverflowError, OSError, ValueError):
        return str(sec)


def _hexid(b: bytes) -> str:
    return ":".join(f"{x:02X}" for x in b)


def _sha256_b64(blob: bytes) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


_NAME_LABELS = {
    "common_name": "Name (CN)", "email_address": "E-Mail", "organization_name": "Organisation",
    "organizational_unit_name": "Abteilung", "locality_name": "Ort", "state_or_province_name": "Region",
    "country_name": "Land", "street_address": "Straße", "postal_code": "Postleitzahl", "given_name": "Vorname",
    "surname": "Nachname", "serial_number": "Seriennummer (Person/Gerät)", "title": "Titel", "pseudonym": "Pseudonym",
    "domain_component": "Domain-Teil", "user_id": "Benutzerkennung (UID)", "telephone_number": "Telefon",
    "organization_identifier": "Organisations-Kennung", "business_category": "Geschäftsart",
    "jurisdiction_country_name": "Land (Registrierung)", "name": "Name", "initials": "Initialen",
    "generation_qualifier": "Namenszusatz", "unique_identifier": "Kennung",
}
_PLACE_KEYS = {"locality_name", "state_or_province_name", "street_address", "postal_code"}
_PERSON_KEYS = {"common_name", "email_address", "given_name", "surname", "pseudonym", "user_id", "telephone_number",
                "name", "initials", "organizational_unit_name", "organization_name", "serial_number", "title"}
_HOSTNAME = re.compile(r"^(?:\*\.)?(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$|^localhost$", re.I)
_WIN_HOST = re.compile(r"\b(?:DESKTOP|LAPTOP|WIN|PC)-[A-Z0-9]{6,8}\b")
_USER_AT_HOST = re.compile(r"\b[\w.-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})*\b")

_EKU = {"server_auth": "Server (TLS)", "client_auth": "Anmeldung als Benutzer/Gerät (Client)",
        "code_signing": "Code-Signatur", "email_protection": "E-Mail (S/MIME)", "time_stamping": "Zeitstempel",
        "ocsp_signing": "OCSP-Antworten", "any_extended_key_usage": "beliebig",
        "microsoft_smart_card_logon": "Smartcard-Anmeldung (Windows)", "microsoft_efs": "Verschlüsseltes Dateisystem",
        "microsoft_document_signing": "Dokument-Signatur", "1.3.6.1.4.1.311.10.3.12": "Dokument-Signatur",
        "adobe_authentic_documents_trust": "PDF-Signatur (Adobe)", "ipsec_ike": "VPN (IPsec)",
        "apple_code_signing": "Code-Signatur (Apple)", "1.3.6.1.4.1.311.80.1": "Dokumentverschlüsselung"}
_KU = {"digital_signature": "Signatur", "non_repudiation": "Nichtabstreitbarkeit", "key_encipherment":
       "Schlüssel verschlüsseln", "data_encipherment": "Daten verschlüsseln", "key_agreement": "Schlüsselaustausch",
       "key_cert_sign": "Zertifikate ausstellen", "crl_sign": "Sperrlisten ausstellen"}
_POLICIES = {"2.23.140.1.2.1": "Domain geprüft (DV)", "2.23.140.1.2.2": "Organisation geprüft (OV)",
             "2.23.140.1.2.3": "Person geprüft (IV)", "2.23.140.1.1": "erweiterte Prüfung (EV)",
             "2.23.140.1.5.1.1": "S/MIME, Postfach geprüft", "2.23.140.1.5.4.1": "S/MIME, Person geprüft",
             "2.23.140.1.5.2.1": "S/MIME, Organisation geprüft", "2.23.140.1.5.3.1": "S/MIME, Sponsor geprüft",
             "2.23.140.1.4.1": "Code-Signatur", "2.5.29.32.0": "beliebig"}


def _key_desc(pk) -> str:
    """„RSA, 2048 Bit“ / „EC, secp256r1“ / „Ed25519“ für PublicKeyInfo oder PrivateKeyInfo."""
    try:
        algo = pk.algorithm
    except (ValueError, KeyError):
        return "unbekannt"
    try:
        if algo == "ec":
            curve = pk.curve[1]
            return f"EC (elliptische Kurve), {curve}"
        if algo in ("ed25519", "ed448", "x25519", "x448"):
            return algo.capitalize()
        return f"{algo.upper()}, {pk.bit_size} Bit"
    except (ValueError, KeyError, TypeError, AttributeError):
        return algo.upper()


def _looks_personal(value: str) -> bool:
    return bool(_WIN_HOST.search(value) or _USER_AT_HOST.search(value))


def _is_android_debug(cert: x509.Certificate) -> bool:
    try:
        nat = cert.subject.native
    except (ValueError, KeyError, TypeError):
        return False
    return nat.get("common_name") == "Android Debug" and nat.get("organization_name") == "Android"


def _is_personal(cert: x509.Certificate) -> bool:
    """Zertifikat einer Person/eines Geräts (nicht nur ein Servername, keine gewöhnliche CA)?"""
    try:
        nat = cert.subject.native
        if _is_android_debug(cert):
            return False  # von Android Studio/SDK automatisch erzeugt
        if any(k in nat for k in ("email_address", "given_name", "surname", "pseudonym")) or \
                any(_looks_personal(str(v)) for v in nat.values()):
            return True
        if cert.ca:
            return False
        cn = nat.get("common_name", "")
        cn = cn[-1] if isinstance(cn, list) else cn
        eku = cert.extended_key_usage_value.native if cert.extended_key_usage_value else []
    except (ValueError, KeyError, TypeError):
        return True
    only_server = eku and set(eku) <= {"server_auth", "client_auth"} and "client_auth" not in eku
    if _HOSTNAME.match(str(cn)) and (only_server or not eku):
        return False
    return True


def _name_rows(r: AnalyzerResult, group: str, prefix: str, name: x509.Name, personal: bool) -> None:
    try:
        nat = name.native
    except (ValueError, KeyError, TypeError):
        r.add(group, prefix, "nicht lesbar")
        return
    r.add(group, prefix, name.human_friendly[:500] or "(leer)", risk=RISK_WARN if personal else RISK_INFO,
          cat=CAT_PERSON if personal else "")
    if not personal:
        return
    for key, vals in nat.items():
        for v in vals if isinstance(vals, list) else [vals]:
            v = str(v)
            label = _NAME_LABELS.get(key, key)
            if key in _PLACE_KEYS:
                r.add(group, f"{prefix}: {label}", v, risk=RISK_WARN, cat=CAT_PLACE)
            elif key in _PERSON_KEYS:
                note = ""
                if _WIN_HOST.search(v):
                    note = "enthält einen Windows-Rechnernamen"
                elif key != "email_address" and _USER_AT_HOST.search(v):
                    note = "Benutzer@Rechner (so schreiben es z. B. mkcert und ssh-keygen hinein)"
                r.add(group, f"{prefix}: {label}", v, risk=RISK_WARN, cat=CAT_PERSON, note=note)
            elif key == "country_name":
                r.add(group, f"{prefix}: {label}", v, risk=RISK_INFO, cat=CAT_PLACE)


class _State:
    """Gemeinsamer Zustand einer Datei: Zähler für Zertifikate, private Schlüssel."""

    def __init__(self, f: FileInput, ctx: Context, r: AnalyzerResult):
        self.f, self.ctx, self.r = f, ctx, r
        self.certs = 0
        self.cert_keys: list[int] = []  # RSA-Moduli der Zertifikate (Abgleich mit privatem Schlüssel)
        self.key_moduli: list[int] = []  # RSA-Moduli der privaten Schlüssel
        self.contents: list[str] = []
        self.private = 0
        self.private_plain = 0
        self.children: list = []

    def note_private(self, desc: str, encrypted: bool, group: str = G, label: str = "Privater Schlüssel", *,
                     state: str = "") -> None:
        self.private += 1
        self.private_plain += not encrypted
        state = state or ("verschlüsselt (Passwort nötig)" if encrypted else "unverschlüsselt")
        self.r.add(group, label, f"{desc}, {state}", risk=RISK_WARN, cat=CAT_SECRET, note=_PRIV_NOTE)
