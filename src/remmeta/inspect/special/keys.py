"""Zertifikate und Schlüssel: X.509 (PEM/DER), CSR, Sperrlisten, PKCS#7/CMS, PKCS#12, Java-Keystore, SSH, PGP.

Zertifikate und Schlüssel verraten oft mehr als gedacht: **Name, E-Mail-Adresse, Firma und Ort** im Inhaber,
der Rechnername in selbst erstellten Zertifikaten (z. B. mkcert: „benutzer@RECHNER“), bei SSH-Schlüsseln der
**Kommentar „benutzer@rechner“**, bei `known_hosts` die **Server, mit denen der Rechner verbunden war**, bei PGP
Namen, E-Mail-Adressen, Foto und wer den Schlüssel beglaubigt hat.

**Private Schlüssel werden nie angezeigt**, nur gemeldet („vorhanden“, Art, Größe, verschlüsselt ja/nein).
ASN.1 über asn1crypto (MIT, reines Python, prüft keine Signaturen); SSH- und PGP-Formate mit eigenem kleinen Leser.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import re
import struct
import zlib

from asn1crypto import cms, crl, csr, keys, pem, pkcs12, x509

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_PLACE, CAT_SECRET, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import add_child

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


# --- X.509-Zertifikat -----------------------------------------------------------------------------------------------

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


def _cert(st: _State, der: bytes, origin: str = "") -> None:
    st.certs += 1
    if st.certs > MAX_CERTS:
        return
    r = st.r
    try:
        c = x509.Certificate.load(der)
        c.native  # noqa: B018 – erzwingt vollständiges Lesen (Fehler hier statt verstreut)
    except (ValueError, TypeError, KeyError) as e:
        r.add(G, f"Zertifikat {st.certs}", f"nicht lesbar ({str(e)[:100]})")
        return
    g = G_CERT if st.certs == 1 else f"{G_CERT} {st.certs}"
    if origin:
        r.add(g, "Fundort", origin)
    personal = _is_personal(c)
    _name_rows(r, g, "Inhaber", c.subject, personal)
    self_signed = c.self_signed in ("yes", "maybe") and c.subject == c.issuer
    if self_signed:
        r.add(g, "Aussteller", "selbst ausgestellt (gleich dem Inhaber)", risk=RISK_INFO if personal else "",
              note="selbst erstellt, nicht von einer Zertifizierungsstelle bestätigt" if personal else
              "Stammzertifikat einer Zertifizierungsstelle" if c.ca else "")
    else:
        r.add(g, "Aussteller", c.issuer.human_friendly[:500], risk=RISK_INFO)
    tbs = c["tbs_certificate"]
    try:
        nb, na = tbs["validity"]["not_before"].native, tbs["validity"]["not_after"].native
        r.add(g, "Gültig ab", _t(nb), risk=RISK_INFO, cat=CAT_TIME,
              note="meist der Zeitpunkt der Ausstellung" if personal else "")
        now = dt.datetime.now(dt.UTC)
        state = "abgelaufen" if na < now else f"noch {fmt.num((na - now).days)} Tage"
        r.add(g, "Gültig bis", f"{_t(na)} ({state}; Laufzeit {fmt.num((na - nb).days)} Tage)")
    except (ValueError, TypeError, KeyError):
        pass
    if personal:
        r.add(g, "Art", "persönliches Zertifikat bzw. Gerätezertifikat" + (" (zugleich CA)" if c.ca else ""),
              risk=RISK_WARN, cat=CAT_PERSON, note="gehört zu einer Person oder einem Gerät, nicht zu einer Website")
    elif _is_android_debug(c):
        r.add(g, "Art", "Android-Debug-Zertifikat (automatisch erzeugt)")
    elif c.ca:
        r.add(g, "Art", "Zertifizierungsstelle (CA)" + (f", Pfadlänge {c.max_path_length}"
                                                       if c.max_path_length is not None else ""))
    else:
        r.add(g, "Art", "Server-Zertifikat")
    pk = c.public_key
    r.add(g, "Schlüssel", _key_desc(pk))
    if pk.algorithm == "rsa":
        try:
            st.cert_keys.append(pk["public_key"].parsed["modulus"].native)
        except (ValueError, KeyError, TypeError):
            pass
    try:
        r.add(g, "Signaturverfahren", f"{c.hash_algo.upper()} mit {c.signature_algo.upper().replace('_', '-')}")
    except (ValueError, KeyError, TypeError):
        pass
    r.add(g, "Seriennummer", f"{c.serial_number:X}", risk=RISK_INFO, cat=CAT_LINK_ID,
          note="eindeutig beim Aussteller; damit lässt sich das Zertifikat nachschlagen")
    _extensions(r, g, c, personal)
    r.add(g, "Fingerabdruck (SHA-256)", c.sha256_fingerprint.replace(" ", ":"), risk=RISK_INFO, cat=CAT_LINK_ID)
    r.add(g, "Fingerabdruck (SHA-1)", c.sha1_fingerprint.replace(" ", ":"))
    try:
        org = str(c.issuer.native.get("organization_name", "")) + " " + str(c.subject.native.get("organization_name",
                                                                                               ""))
    except (ValueError, TypeError):
        org = ""
    if "mkcert" in org:
        r.add(g, "Erstellt mit", "mkcert (Entwicklungs-Zertifikat)", risk=RISK_INFO, cat=CAT_SOFTWARE,
              note="mkcert schreibt Benutzername und Rechnername in die Abteilung (OU)")


def _extensions(r: AnalyzerResult, g: str, c: x509.Certificate, personal: bool) -> None:
    try:
        san = c.subject_alt_name_value
    except (ValueError, KeyError, TypeError):
        san = None
    if san is not None:
        for gn in san:
            kind, val = gn.name, gn.native
            if kind == "rfc822_name":
                r.add(g, "Weitere Namen: E-Mail", str(val), risk=RISK_WARN, cat=CAT_PERSON)
            elif kind == "dns_name":
                r.add(g, "Weitere Namen: Domain", str(val), risk=RISK_INFO if personal else "")
            elif kind == "ip_address":
                r.add(g, "Weitere Namen: IP-Adresse", str(val), risk=RISK_INFO)
            elif kind == "uniform_resource_identifier":
                r.add(g, "Weitere Namen: Adresse", str(val), risk=RISK_INFO)
            else:
                r.add(g, f"Weitere Namen: {kind}", str(val)[:300], risk=RISK_INFO if personal else "")
    try:
        ku = c.key_usage_value.native if c.key_usage_value else None
        eku = c.extended_key_usage_value.native if c.extended_key_usage_value else None
    except (ValueError, KeyError, TypeError):
        ku = eku = None
    if eku:
        r.add(g, "Verwendung", ", ".join(_EKU.get(x, x) for x in eku))
    if ku:
        r.add(g, "Schlüsselnutzung", ", ".join(_KU.get(x, x) for x in sorted(ku)))
    try:
        pol = c.certificate_policies_value
        if pol is not None:
            names = [_POLICIES.get(p["policy_identifier"].dotted, p["policy_identifier"].dotted) for p in pol]
            r.add(g, "Richtlinien", ", ".join(names[:8]))
    except (ValueError, KeyError, TypeError):
        pass
    try:
        for url in c.crl_distribution_points and [u for dp in c.crl_distribution_points for u in [dp.url] if u] or []:
            r.add(g, "Sperrliste (CRL)", url)
        for url in c.ocsp_urls:
            r.add(g, "OCSP-Server", url)
        for ad in c.authority_information_access_value or []:
            if ad["access_method"].native == "ca_issuers":
                r.add(g, "Aussteller-Zertifikat", str(ad["access_location"].native))
    except (ValueError, KeyError, TypeError):
        pass
    try:
        if c.key_identifier:
            r.add(g, "Schlüsselkennung", _hexid(c.key_identifier), cat=CAT_LINK_ID)
    except (ValueError, KeyError, TypeError):
        pass
    try:
        exts = {e["extn_id"].dotted for e in c["tbs_certificate"]["extensions"]}
    except (ValueError, KeyError, TypeError):
        exts = set()
    if "1.3.6.1.4.1.11129.2.4.2" in exts:
        r.add(g, "Öffentlich protokolliert", "ja (Certificate Transparency)", risk=RISK_INFO,
              note="Namen im Zertifikat stehen in öffentlichen Protokollen und sind z. B. über crt.sh auffindbar")


# --- Schlüssel, CSR, CRL, PKCS#7, PKCS#12 ---------------------------------------------------------------------------

def _private_key(st: _State, kind: str, der: bytes, headers: dict) -> None:
    if kind == "ENCRYPTED PRIVATE KEY":
        try:
            _encrypted_pkcs8(st, keys.EncryptedPrivateKeyInfo.load(der), G)
        except (ValueError, KeyError, TypeError):
            st.note_private("Typ erst nach Entschlüsseln erkennbar", True)
        return
    if headers.get("Proc-Type", "").endswith("ENCRYPTED"):
        how = headers.get("DEK-Info", "").split(",")[0]
        st.note_private(f"{kind.split()[0]}, altes OpenSSL-Format, Inhalt mit {how or '?'}", True)
        return
    desc, modulus = "", None
    try:
        if kind == "RSA PRIVATE KEY":
            k = keys.RSAPrivateKey.load(der)
            modulus = k["modulus"].native
            desc = f"RSA, {modulus.bit_length()} Bit"
        elif kind == "EC PRIVATE KEY":
            k = keys.ECPrivateKey.load(der)
            params = k["parameters"]
            desc = "EC (elliptische Kurve)" + (f", {params.chosen.native}" if params.name == "named" else "")
        elif kind == "DSA PRIVATE KEY":
            desc = "DSA"
        else:
            k = keys.PrivateKeyInfo.load(der)
            desc = _key_desc(k)
            if k.algorithm == "rsa":
                modulus = k["private_key"].parsed["modulus"].native
    except (ValueError, KeyError, TypeError):
        desc = desc or "nicht lesbar"
    st.note_private(desc, False)
    if modulus is not None:
        st.key_moduli.append(modulus)


def _encrypted_pkcs8(st: _State, info, group: str) -> None:
    """Verschlüsselter Schlüssel (PKCS#8): Verfahren nennen; mit leerem Passwort lesbar → wie unverschlüsselt."""
    try:
        alg = info["encryption_algorithm"]
        how = alg["algorithm"].native
        if how == "pbes2":
            how = f"PBES2 ({alg.kdf}, {fmt.num(alg.kdf_iterations)} Durchläufe, {alg.encryption_cipher.upper()}" \
                  f"-{alg.key_length * 8})"
        plain = _pbes2_empty(alg, info["encrypted_data"].native or b"")
    except (ValueError, KeyError, TypeError):
        how, plain = "?", None
    if plain is not None:
        try:
            desc = _key_desc(keys.PrivateKeyInfo.load(plain))
        except (ValueError, KeyError, TypeError):
            desc = "nicht lesbar"
        st.note_private(desc, False, group, state="mit leerem Passwort verschlüsselt, also offen lesbar")
        return
    st.note_private(f"Typ erst nach Entschlüsseln erkennbar; {how}", True, group)


def _public_key(st: _State, kind: str, der: bytes) -> None:
    try:
        if kind == "RSA PUBLIC KEY":
            k = keys.RSAPublicKey.load(der)
            desc = f"RSA, {k['modulus'].native.bit_length()} Bit"
        else:
            k = keys.PublicKeyInfo.load(der)
            desc = _key_desc(k)
    except (ValueError, KeyError, TypeError):
        desc = "nicht lesbar"
    st.r.add(G, "Öffentlicher Schlüssel", desc)
    st.r.add(G, "Fingerabdruck (SHA-256)", hashlib.sha256(der).hexdigest(), cat=CAT_LINK_ID)


def _csr(st: _State, der: bytes) -> None:
    r = st.r
    try:
        req = csr.CertificationRequest.load(der)
        info = req["certification_request_info"]
        info.native  # noqa: B018
    except (ValueError, KeyError, TypeError) as e:
        r.add(G, "Zertifikatsanfrage", f"nicht lesbar ({str(e)[:100]})")
        return
    g = "Zertifikatsanfrage (CSR)"
    _name_rows(r, g, "Antragsteller", info["subject"], True)
    r.add(g, "Schlüssel", _key_desc(info["subject_pk_info"]))
    for attr in info["attributes"]:
        t = attr["type"].native
        if t == "challenge_password":
            r.add(g, "Kennwort zum Widerrufen", "vorhanden (nicht angezeigt)", risk=RISK_WARN, cat=CAT_SECRET,
                  note="„challengePassword“ steht im Klartext in der Anfrage")
        elif t == "extension_request":
            for exts in attr["values"]:
                for e in exts:
                    if e["extn_id"].native == "subject_alt_name":
                        for gn in e["extn_value"].parsed:
                            r.add(g, "Weitere Namen", str(gn.native), risk=RISK_WARN
                                  if gn.name == "rfc822_name" else RISK_INFO,
                                  cat=CAT_PERSON if gn.name == "rfc822_name" else "")
        else:
            r.add(g, f"Attribut {t}", str(attr["values"].native)[:300], risk=RISK_INFO)
    r.add(g, "Fingerabdruck (SHA-256)", hashlib.sha256(der).hexdigest(), cat=CAT_LINK_ID)


def _crl(st: _State, der: bytes) -> None:
    r = st.r
    try:
        cl = crl.CertificateList.load(der)
        tbs = cl["tbs_cert_list"]
        r.add("Sperrliste (CRL)", "Aussteller", cl.issuer.human_friendly[:500], risk=RISK_INFO)
        r.add("Sperrliste (CRL)", "Erstellt", _t(tbs["this_update"].native), cat=CAT_TIME)
        if tbs["next_update"].native:
            r.add("Sperrliste (CRL)", "Nächste Ausgabe", _t(tbs["next_update"].native))
        revoked = list(tbs["revoked_certificates"])
        r.add("Sperrliste (CRL)", "Gesperrte Zertifikate", fmt.num(len(revoked)))
        dates = sorted(x["revocation_date"].native for x in revoked[:100_000])
        if dates:
            r.add("Sperrliste (CRL)", "Sperrungen", f"{_t(dates[0])} bis {_t(dates[-1])}")
        if cl.crl_number_value is not None:
            r.add("Sperrliste (CRL)", "Nummer", str(cl.crl_number_value.native))
    except (ValueError, KeyError, TypeError) as e:
        r.add(G, "Sperrliste", f"nicht lesbar ({str(e)[:100]})")


def _cms(st: _State, der: bytes) -> None:
    r = st.r
    try:
        ci = cms.ContentInfo.load(der)
        ctype = ci["content_type"].native
        content = ci["content"]
    except (ValueError, KeyError, TypeError) as e:
        r.add(G, "PKCS#7/CMS", f"nicht lesbar ({str(e)[:100]})")
        return
    g = "Signatur (PKCS#7/CMS)"
    if ctype == "signed_data":
        sd = content
        certs = [c.chosen.dump() for c in sd["certificates"] or [] if c.name == "certificate"]
        signers = list(sd["signer_infos"])
        enc = sd["encap_content_info"]["content"]
        r.add(g, "Art", "Signatur" if signers else "Zertifikatsliste (ohne Signatur)")
        r.add(g, "Enthält", ("1 Zertifikat, " if len(certs) == 1 else f"{fmt.num(len(certs))} Zertifikate, ") +
              f"{fmt.num(len(signers))} Unterzeichner")
        for i, si in enumerate(signers[:5], 1):
            p = f"Unterzeichner {i}" if len(signers) > 1 else "Unterzeichner"
            sid = si["sid"]
            if sid.name == "issuer_and_serial_number":
                own = next((c for c in map(x509.Certificate.load, certs)
                            if c.serial_number == sid.chosen["serial_number"].native
                            and c.issuer.dump() == sid.chosen["issuer"].dump()), None)
                if own is not None:
                    r.add(g, p, own.subject.human_friendly[:300], risk=RISK_WARN if _is_personal(own) else RISK_INFO,
                          cat=CAT_PERSON, note="Inhaber des Zertifikats, mit dem signiert wurde")
                r.add(g, f"{p}: Zertifikat" if own is not None else p,
                      f"Nr. {sid.chosen['serial_number'].native:X} von {sid.chosen['issuer'].human_friendly[:300]}",
                      risk=RISK_INFO)
            try:
                r.add(g, f"{p}: Verfahren", si["digest_algorithm"]["algorithm"].native.upper())
            except (ValueError, KeyError, TypeError):
                pass
            for a in si["signed_attrs"] or []:
                t = a["type"].native
                if t == "signing_time":
                    r.add(g, f"{p}: Signiert am", _t(a["values"][0].native), risk=RISK_INFO, cat=CAT_TIME,
                          note="Uhrzeit des Rechners beim Signieren")
                elif t == "message_digest":
                    continue
                elif t not in ("content_type", "smime_capabilities", "cms_algorithm_protection"):
                    r.add(g, f"{p}: {t}", str(a["values"].native)[:200])
            for a in si["unsigned_attrs"] or []:
                if a["type"].native == "signature_time_stamp_token":
                    r.add(g, f"{p}: Zeitstempel", "von einem Zeitstempeldienst bestätigt", risk=RISK_INFO)
        if enc.native:
            data = enc.native if isinstance(enc.native, bytes) else enc.contents
            r.add(g, "Signierter Inhalt", fmt.size(len(data)) + " (als eingebettete Datei untersucht)")
            add_child(st.f, st.ctx, st.children, "signierter_inhalt", data, "PKCS#7: signierter Inhalt")
        else:
            r.add(g, "Signierter Inhalt", "nicht enthalten (getrennte Signatur)" if signers else "keiner")
        for der_c in certs:
            _cert(st, der_c, "in der PKCS#7-Datei")
    elif ctype == "enveloped_data":
        r.add(g, "Art", "verschlüsselte Nachricht (S/MIME)")
        for ri in content["recipient_infos"]:
            if ri.name == "ktri" and ri.chosen["rid"].name == "issuer_and_serial_number":
                ias = ri.chosen["rid"].chosen
                r.add(g, "Verschlüsselt für", f"Zertifikat Nr. {ias['serial_number'].native:X} von "
                                             f"{ias['issuer'].human_friendly[:300]}", risk=RISK_INFO,
                      note="Empfänger: mit dem Aussteller und der Nummer lässt sich das Zertifikat zuordnen")
            else:
                r.add(g, "Verschlüsselt für", ri.name)
        try:
            alg = content["encrypted_content_info"]["content_encryption_algorithm"]["algorithm"].native
            r.add(g, "Verfahren", alg)
        except (ValueError, KeyError, TypeError):
            pass
    else:
        r.add(g, "Art", str(ctype))


def _pbes2_empty(alg, data: bytes) -> bytes | None:
    """PBES2/PBKDF2/AES mit leerem Passwort entschlüsseln (z. B. von „openssl pkcs12 -passout pass:“)."""
    try:
        if alg["algorithm"].native != "pbes2" or alg.kdf != "pbkdf2" or alg.encryption_cipher != "aes":
            return None
        from Cryptodome.Cipher import AES  # bringt py7zr schon mit

        key = hashlib.pbkdf2_hmac(alg.kdf_hmac, b"", alg.kdf_salt, alg.kdf_iterations, alg.key_length)
        out = AES.new(key, AES.MODE_CBC, alg.encryption_iv).decrypt(data)
        pad = out[-1]
        if not 1 <= pad <= 16 or out[-pad:] != bytes([pad]) * pad:
            return None
        return out[:-pad]
    except (ValueError, KeyError, TypeError, ImportError):
        return None


def _p12(st: _State, der: bytes) -> None:
    r = st.r
    g = "PKCS#12-Speicher"
    try:
        pfx = pkcs12.Pfx.load(der)
        safes = pfx.authenticated_safe
    except (ValueError, KeyError, TypeError) as e:
        r.add(g, "Fehler", f"nicht lesbar ({str(e)[:100]})")
        return
    mac = pfx["mac_data"]
    mac_alg, mac_iter = "", 0
    if mac.native:
        mac_alg, mac_iter = mac["mac"]["digest_algorithm"]["algorithm"].native, mac["iterations"].native
        r.add(g, "Prüfsumme (MAC)", f"{mac_alg.upper()}, {fmt.num(mac_iter)} Durchläufe",
              note="Verfahren und Durchläufe hängen vom erzeugenden Programm ab")
    else:
        r.add(g, "Prüfsumme (MAC)", "keine")
    opened = 0
    algs: list[str] = []
    for i, ci in enumerate(safes, 1):
        ctype = ci["content_type"].native
        raw = None
        if ctype == "data":
            raw = ci["content"].native
            r.add(g, f"Teil {i}", "unverschlüsselt")
        elif ctype == "encrypted_data":
            try:
                eci = ci["content"]["encrypted_content_info"]
                alg = eci["content_encryption_algorithm"]
                name = alg["algorithm"].native
                algs.append(name)
                if name == "pbes2":
                    name = f"PBES2 ({alg.kdf}, {fmt.num(alg.kdf_iterations)} Durchläufe, " \
                           f"{alg.encryption_cipher.upper()})"
                raw = _pbes2_empty(alg, eci["encrypted_content"].native or b"")
            except (ValueError, KeyError, TypeError) as e:
                r.add(g, "Fehler", f"Teil {i}: Verschlüsselungsangaben nicht lesbar ({str(e)[:80]})")
                continue
            if raw is not None:
                opened += 1
                r.add(g, f"Teil {i}", f"verschlüsselt mit {name}, aber **leeres Passwort**".replace("**", ""),
                      risk=RISK_WARN, cat=CAT_SECRET, note="lässt sich ohne Passwort öffnen")
            else:
                r.add(g, f"Teil {i}", f"verschlüsselt ({name}); Inhalt nur mit Passwort lesbar")
        else:
            r.add(g, f"Teil {i}", str(ctype))
        if raw is None:
            continue
        try:
            bags = pkcs12.SafeContents.load(raw)
            bags.native  # noqa: B018
        except (ValueError, KeyError, TypeError):
            r.add(g, f"Teil {i}: Inhalt", "nicht lesbar")
            continue
        for bag in bags:
            _p12_bag(st, g, bag)
    if opened:
        st.r.warnings.append("PKCS#12-Datei mit leerem Passwort")
    # Erzeugendes Programm an Prüfsumme, Durchläufen und Verfahren (Vorgaben der Programme)
    guess = ""
    if any(x.name.startswith("Schlüssel-Kennung") and "Java" in x.value for x in r.groups.get(g, [])):
        guess = "Java keytool"
    elif mac_alg == "sha256" and mac_iter == 10000 and "pbes2" in algs:
        guess = "Java keytool (ab Java 11)"
    elif mac_alg == "sha256" and mac_iter == 2048 and set(algs) <= {"pbes2"}:
        guess = "OpenSSL 3 (Vorgabe)"
    elif mac_alg == "sha1" and mac_iter == 2048 and "pkcs12_sha1_rc2_40" in algs:
        guess = "OpenSSL 1.x bzw. OpenSSL 3 mit -legacy"
    elif mac_alg == "sha1" and mac_iter == 2000 and set(algs) <= {"pkcs12_sha1_tripledes_3key"}:
        guess = "Windows (Zertifikat-Export)"
    if guess:
        r.add(g, "Erstellt mit (Vermutung)", guess, risk=RISK_INFO, cat=CAT_SOFTWARE,
              note="aus Prüfsumme, Durchläufen und Verschlüsselung (Vorgaben der Programme)")


def _p12_bag(st: _State, g: str, bag) -> None:
    r = st.r
    bid = bag["bag_id"].native
    for a in bag["bag_attributes"]:
        t = a["type"].native
        vals = a["values"].native
        if t == "friendly_name":
            for v in vals:
                if any(x.name == "Anzeigename (Alias)" and x.value == str(v)[:300] for x in r.groups.get(g, [])):
                    continue
                r.add(g, "Anzeigename (Alias)", str(v)[:300], risk=RISK_WARN, cat=CAT_TEXT,
                      note="frei gewählter Name des Eintrags, oft Name der Person")
        elif t == "local_key_id":
            for v in vals:
                if any(x.name.startswith("Schlüssel-Kennung") for x in r.groups.get(g, [])):
                    continue
                if isinstance(v, bytes) and re.fullmatch(rb"Time \d{10,14}", v):  # Java: Anlagezeit in ms
                    r.add(g, "Schlüssel-Kennung (localKeyId)", f"„{v.decode()}“ (Java: angelegt "
                          f"{_ts(int(v[5:]) // 1000)})", risk=RISK_INFO, cat=CAT_TIME,
                          note="Java keytool schreibt die Anlagezeit des Eintrags als Kennung")
                    continue
                r.add(g, "Schlüssel-Kennung (localKeyId)", v.hex() if isinstance(v, bytes) else str(v),
                      cat=CAT_LINK_ID)
        elif a["type"].dotted == "1.3.6.1.4.1.311.17.1":
            for v in vals:
                r.add(g, "Windows-Kryptoanbieter", v if isinstance(v, str) else repr(v)[:200], risk=RISK_INFO,
                      cat=CAT_SOFTWARE, note="Export aus der Windows-Zertifikatsverwaltung")
        elif a["type"].dotted == "1.3.6.1.4.1.311.17.2":
            r.add(g, "Windows-Schlüsselspeicher", "Computer (nicht Benutzer)", risk=RISK_INFO)
        else:
            r.add(g, f"Attribut {t}", str(vals)[:200], risk=RISK_INFO)
    if bid == "cert_bag":
        val = bag["bag_value"]
        if val["cert_id"].native == "x509":
            _cert(st, bytes(val["cert_value"].contents), "im PKCS#12-Speicher")
    elif bid == "pkcs8_shrouded_key_bag":
        _encrypted_pkcs8(st, bag["bag_value"], g)
    elif bid == "key_bag":
        st.note_private(_key_desc(bag["bag_value"]), False, g)
    else:
        r.add(g, "Eintrag", str(bid))


# --- Java-Keystore ----------------------------------------------------------------------------------------------------

def _jks(st: _State, b: bytes) -> None:
    r = st.r
    g = "Java-Schlüsselspeicher"
    magic, version, count = struct.unpack(">III", b[:12])
    r.add(g, "Format", ("JKS" if magic == 0xFEEDFEED else "JCEKS") + f", Version {version}")
    r.add(g, "Einträge", fmt.num(count))
    pos = 12

    def utf() -> str:
        nonlocal pos
        (n,) = struct.unpack(">H", b[pos:pos + 2])
        s = b[pos + 2:pos + 2 + n].decode("utf-8", "replace")
        pos += 2 + n
        return s

    def u32() -> int:
        nonlocal pos
        (n,) = struct.unpack(">I", b[pos:pos + 4])
        pos += 4
        return n

    for _ in range(min(count, 200)):
        tag = u32()
        alias = utf()
        (ms,) = struct.unpack(">q", b[pos:pos + 8])
        pos += 8
        when = _ts(ms // 1000) if ms > 0 else "?"
        if tag == 1:
            klen = u32()
            pos += klen
            chain = u32()
            r.add(g, f"Eintrag „{alias}“", f"privater Schlüssel mit {chain} Zertifikat(en), angelegt {when}",
                  risk=RISK_WARN, cat=CAT_TEXT)
            if alias == "androiddebugkey":
                r.add(g, "Hinweis", "Android-Debug-Schlüssel (debug.keystore): beim ersten App-Build automatisch "
                      "angelegt; die Anlagezeit zeigt, wann die Entwicklungsumgebung eingerichtet wurde",
                      risk=RISK_INFO)
            st.note_private("Java-eigenes Verfahren", True, g)
            for _c in range(min(chain, 20)):
                if version == 2:
                    utf()
                n = u32()
                _cert(st, b[pos:pos + n], f"Java-Keystore, Eintrag „{alias}“")
                pos += n
        elif tag == 2:
            if version == 2:
                utf()
            n = u32()
            r.add(g, f"Eintrag „{alias}“", f"vertrauenswürdiges Zertifikat, angelegt {when}", risk=RISK_INFO,
                  cat=CAT_TEXT)
            _cert(st, b[pos:pos + n], f"Java-Keystore, Eintrag „{alias}“")
            pos += n
        else:
            r.add(g, f"Eintrag „{alias}“", f"geheimer Schlüssel (JCEKS), angelegt {when}", risk=RISK_WARN,
                  cat=CAT_SECRET)
            break  # serialisiertes Java-Objekt: Länge unbekannt


# --- SSH ------------------------------------------------------------------------------------------------------------

_SSH_TYPES = re.compile(r"^(?:ssh-(?:rsa|dss|ed25519|ed448)|ecdsa-sha2-nistp\d+|sk-(?:ssh-ed25519|ecdsa-sha2-nistp256)"
                        r"@openssh\.com|(?:sk-)?(?:ssh-(?:rsa|ed25519|dss)|ecdsa-sha2-nistp\d+)"
                        r"-cert-v01@openssh\.com)$")
# Zahl der Felder des öffentlichen Schlüssels nach dem Typ (für SSH-Zertifikate, PROTOCOL.certkeys)
_SSH_KEY_FIELDS = {"ssh-rsa": 2, "ssh-dss": 4, "ssh-ed25519": 1, "sk-ssh-ed25519@openssh.com": 2,
                   "sk-ecdsa-sha2-nistp256@openssh.com": 3}


def _sshstr(b: bytes, pos: int) -> tuple[bytes, int]:
    (n,) = struct.unpack(">I", b[pos:pos + 4])
    if pos + 4 + n > len(b):
        raise ValueError("SSH-Feld zu lang")
    return b[pos + 4:pos + 4 + n], pos + 4 + n


def _ssh_desc(blob: bytes) -> str:
    try:
        typ, pos = _sshstr(blob, 0)
        t = typ.decode()
        if t == "ssh-rsa":
            _e, pos = _sshstr(blob, pos)
            n, _ = _sshstr(blob, pos)
            return f"RSA, {int.from_bytes(n, 'big').bit_length()} Bit"
        if t.startswith("ecdsa-sha2-"):
            return f"ECDSA, {t.split('-')[-1]}"
        if t.startswith("sk-"):  # FIDO-Sicherheitsschlüssel (YubiKey o. Ä.); „application“ meist „ssh:“
            n = _SSH_KEY_FIELDS.get(t, 0)
            for _ in range(n - 1):
                _x, pos = _sshstr(blob, pos)
            app = _sshstr(blob, pos)[0].decode("utf-8", "replace") if n else ""
            base = "Ed25519" if "ed25519" in t else "ECDSA, nistp256"
            return f"{base} auf Sicherheitsschlüssel (FIDO)" + (f", Anwendung {app}" if app and app != "ssh:" else "")
        return {"ssh-ed25519": "Ed25519", "ssh-dss": "DSA"}.get(t, t)
    except (ValueError, struct.error, UnicodeDecodeError):
        return "nicht lesbar"


def _ssh_cert(blob: bytes) -> dict | None:
    """OpenSSH-Zertifikat (…-cert-v01@openssh.com): Schlüssel, Kennung, erlaubte Namen, Gültigkeit, CA."""
    try:
        typ, pos = _sshstr(blob, 0)
        t = typ.decode()
        base = t.replace("-cert-v01@openssh.com", "") + ("@openssh.com" if t.startswith("sk-") else "")
        _nonce, pos = _sshstr(blob, pos)
        start = pos
        for _ in range(_SSH_KEY_FIELDS.get(base, 2 if base.startswith("ecdsa-") else 0)):
            _x, pos = _sshstr(blob, pos)
        plain = struct.pack(">I", len(base)) + base.encode() + blob[start:pos]
        serial, ctype = struct.unpack(">QI", blob[pos:pos + 12])
        key_id, pos = _sshstr(blob, pos + 12)
        raw_p, pos = _sshstr(blob, pos)
        principals, i = [], 0
        while i < len(raw_p):
            v, i = _sshstr(raw_p, i)
            principals.append(v.decode("utf-8", "replace"))
        after, before = struct.unpack(">QQ", blob[pos:pos + 16])
        pos += 16
        crit, pos = _sshstr(blob, pos)
        ext, pos = _sshstr(blob, pos)
        _res, pos = _sshstr(blob, pos)
        ca, pos = _sshstr(blob, pos)

        def names(b: bytes) -> list[str]:
            out, j = [], 0
            while j < len(b):
                k, j = _sshstr(b, j)
                v, j = _sshstr(b, j)
                val = _sshstr(v, 0)[0].decode("utf-8", "replace") if len(v) >= 4 else ""
                out.append(k.decode("utf-8", "replace") + (f"={val}" if val else ""))
            return out
        return {"plain": plain, "serial": serial, "type": {1: "Benutzer-Zertifikat", 2: "Server-Zertifikat"}.get(
            ctype, f"Typ {ctype}"), "key_id": key_id.decode("utf-8", "replace"), "principals": principals,
            "after": after, "before": before, "critical": names(crit), "extensions": names(ext), "ca": ca}
    except (ValueError, struct.error, UnicodeDecodeError):
        return None


def _ssh_cert_rows(r: AnalyzerResult, label: str, c: dict) -> None:
    def when(v: int) -> str:
        return "unbegrenzt" if v >= 2 ** 63 else _ts(v) if v else "von Anfang an"
    r.add(G_SSH, f"{label}: Zertifikat", c["type"], risk=RISK_INFO,
          note="von einer SSH-Zertifizierungsstelle (CA) unterschriebener Schlüssel")
    if c["key_id"]:
        r.add(G_SSH, f"{label}: Kennung (Key ID)", c["key_id"][:300], risk=RISK_WARN, cat=CAT_PERSON,
              note="frei vergebene Kennung, oft Name oder E-Mail-Adresse; steht in den Server-Protokollen")
    r.add(G_SSH, f"{label}: Gültig für", ", ".join(c["principals"])[:500] or "alle Namen",
          risk=RISK_WARN if c["principals"] else "", cat=CAT_PERSON,
          note="Benutzer- bzw. Servernamen, für die das Zertifikat gilt")
    r.add(G_SSH, f"{label}: Gültig", f"{when(c['after'])} bis {when(c['before'])}", risk=RISK_INFO, cat=CAT_TIME,
          note="Beginn ≈ Ausstellung")
    r.add(G_SSH, f"{label}: Seriennummer", str(c["serial"]))
    r.add(G_SSH, f"{label}: Ausgestellt von (CA)", f"{_ssh_desc(c['ca'])}, {_sha256_b64(c['ca'])}", risk=RISK_INFO,
          cat=CAT_LINK_ID)
    if c["critical"]:
        r.add(G_SSH, f"{label}: Einschränkungen", ", ".join(c["critical"])[:500], risk=RISK_INFO,
              note="source-address nennt erlaubte Adressen, force-command einen festen Befehl")
    if c["extensions"]:
        r.add(G_SSH, f"{label}: Erlaubt", ", ".join(c["extensions"])[:500])


def _ssh_comment(r: AnalyzerResult, g: str, label: str, comment: str) -> None:
    if not comment:
        return
    at = _USER_AT_HOST.fullmatch(comment.strip())
    r.add(g, label, comment[:300], risk=RISK_WARN, cat=CAT_PERSON,
          note="Benutzername@Rechnername beim Erstellen (Vorgabe von ssh-keygen)" if at else
          "frei gewählter Kommentar zum Schlüssel")
    m = re.fullmatch(r"(?:rsa|dsa|ecdsa|ed25519|eddsa)-key-(\d{4})(\d{2})(\d{2})", comment.strip())
    if m:
        r.add(g, "Erstellt am (aus dem Kommentar)", f"{m.group(3)}.{m.group(2)}.{m.group(1)}", risk=RISK_INFO,
              cat=CAT_TIME, note="PuTTYgen schreibt das Erstelldatum als Kommentar")


def _ssh_lines(st: _State, text: str) -> None:
    r = st.r
    keys_n = hosts_n = hashed = bad = 0
    kinds: set[str] = set()
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        toks = s.split()
        idx = next((i for i, t in enumerate(toks[:6]) if _SSH_TYPES.match(t)), None)
        if idx is None or idx + 1 >= len(toks):
            continue
        try:
            blob = base64.b64decode(toks[idx + 1], validate=True)
        except (binascii.Error, ValueError):
            bad += 1
            continue
        keys_n += 1
        if keys_n > MAX_LINES:
            continue
        before, comment = toks[:idx], " ".join(toks[idx + 2:])
        label = f"Schlüssel {keys_n}"
        cert = _ssh_cert(blob) if "-cert-v01@" in toks[idx] else None
        if cert:
            kinds.add("cert")
            r.add(G_SSH, label, f"{_ssh_desc(cert['plain'])}, {_sha256_b64(cert['plain'])}", cat=CAT_LINK_ID)
            _ssh_cert_rows(r, label, cert)
        else:
            r.add(G_SSH, label, f"{_ssh_desc(blob)}, {_sha256_b64(blob)}", cat=CAT_LINK_ID)
        if before:
            pre = " ".join(before)
            if pre.startswith("@"):  # @cert-authority / @revoked in known_hosts
                r.add(G_SSH, f"{label}: Markierung", before[0])
                pre = " ".join(before[1:])
            options = ("no-pty", "restrict", "no-port-forwarding", "cert-authority")
            if not pre.startswith("|1|") and ("=" in pre or pre.split(",")[0] in options):
                kinds.add("authorized_keys")
                r.add(G_SSH, f"{label}: Optionen", pre[:500], risk=RISK_INFO,
                      note="Einschränkungen für die Anmeldung; from=… nennt erlaubte Adressen")
            else:
                kinds.add("known_hosts")
                hosts_n += 1
                if pre.startswith("|1|"):
                    hashed += 1
                    r.add(G_SSH, f"{label}: Server", "verschleiert (gehasht)")
                else:
                    r.add(G_SSH, f"{label}: Server", pre[:500], risk=RISK_WARN, cat=CAT_TEXT,
                          note="Server, mit dem dieser Rechner per SSH verbunden war")
        else:
            kinds.add("pub")
        _ssh_comment(r, G_SSH, f"{label}: Kommentar", comment)
    if bad:
        r.add(G_SSH, "Hinweis", f"{bad} Zeile(n) mit beschädigtem Schlüssel (abgeschnitten?)")
    if not keys_n:
        return
    what = ("Liste bekannter Server (known_hosts)" if "known_hosts" in kinds else
            "erlaubte Schlüssel (authorized_keys)" if "authorized_keys" in kinds else
            "SSH-Zertifikat" if "cert" in kinds and keys_n == 1 else
            "öffentlicher SSH-Schlüssel" if keys_n == 1 else "öffentliche SSH-Schlüssel")
    st.contents.append(what)
    r.add(G_SSH, "Art", f"{what}, {fmt.num(keys_n)} Schlüssel")
    if keys_n > MAX_LINES:
        r.add(G_SSH, "Weitere Schlüssel", fmt.num(keys_n - MAX_LINES))
    if hosts_n:
        r.add(G_SSH, "Server", f"{fmt.num(hosts_n)}" + (f", davon {fmt.num(hashed)} verschleiert" if hashed else ""),
              risk=RISK_WARN if hosts_n > hashed else RISK_INFO, cat=CAT_TEXT)


def _ssh2_pub(st: _State, text: str) -> None:
    """RFC 4716 („---- BEGIN SSH2 PUBLIC KEY ----“), z. B. von PuTTYgen oder ssh-keygen -e."""
    for m in re.finditer(r"---- BEGIN SSH2 PUBLIC KEY ----\s*(.*?)---- END SSH2 PUBLIC KEY ----", text, re.S):
        body = m.group(1).replace("\\\r\n", "").replace("\\\n", "")
        headers, b64 = {}, []
        for line in body.splitlines():
            if ":" in line and not b64:
                k, _, v = line.partition(":")
                headers[k.strip().lower()] = v.strip().strip('"')
            elif line.strip():
                b64.append(line.strip())
        try:
            blob = base64.b64decode("".join(b64))
        except (binascii.Error, ValueError):
            continue
        st.contents.append("öffentlicher SSH-Schlüssel (RFC 4716)")
        st.r.add(G_SSH, "Öffentlicher Schlüssel", f"{_ssh_desc(blob)}, {_sha256_b64(blob)}", cat=CAT_LINK_ID)
        _ssh_comment(st.r, G_SSH, "Kommentar", headers.get("comment", ""))
        for k, v in headers.items():
            if k != "comment":
                st.r.add(G_SSH, k, v[:300], risk=RISK_INFO)


_SSH_PRIV_FIELDS = {"ssh-ed25519": 2, "ssh-rsa": 6, "ssh-dss": 5, "sk-ssh-ed25519@openssh.com": 5,
                    "sk-ecdsa-sha2-nistp256@openssh.com": 6}


def _openssh_private(st: _State, der: bytes) -> None:
    """openssh-key-v1: der öffentliche Teil und Verschlüsselung stehen offen, bei „none“ auch der Kommentar."""
    r = st.r
    if not der.startswith(b"openssh-key-v1\x00"):
        st.note_private("OpenSSH, nicht lesbar", False, G_SSH)
        return
    try:
        pos = 15
        cipher, pos = _sshstr(der, pos)
        kdf, pos = _sshstr(der, pos)
        kdfopts, pos = _sshstr(der, pos)
        (n,) = struct.unpack(">I", der[pos:pos + 4])
        pos += 4
        pubs = []
        for _ in range(min(n, 8)):
            blob, pos = _sshstr(der, pos)
            pubs.append(blob)
        priv, pos = _sshstr(der, pos)
    except (ValueError, struct.error) as e:
        r.add(G_SSH, "Privater Schlüssel", f"nicht lesbar ({e})")
        return
    enc = cipher != b"none"
    for blob in pubs:
        st.note_private(f"OpenSSH, {_ssh_desc(blob)}", enc, G_SSH)
        r.add(G_SSH, "Öffentlicher Teil", _sha256_b64(blob), cat=CAT_LINK_ID,
              note="gleicher Fingerabdruck wie auf den Servern, bei denen der Schlüssel hinterlegt ist")
    if enc:
        rounds = struct.unpack(">I", kdfopts[-4:])[0] if len(kdfopts) >= 4 else 0
        r.add(G_SSH, "Verschlüsselung", f"{cipher.decode(errors='replace')}, {kdf.decode(errors='replace')}"
                                        + (f", {rounds} Runden" if rounds else ""))
        return
    try:  # Kommentar: nach den Schlüsselfeldern des ersten Schlüssels
        p = 8
        typ, p = _sshstr(priv, p)
        t = typ.decode()
        fields = _SSH_PRIV_FIELDS.get(t, 3 if t.startswith("ecdsa-sha2-") else 0)
        if not fields:
            return
        for _ in range(fields):
            _, p = _sshstr(priv, p)
        comment, _ = _sshstr(priv, p)
        _ssh_comment(r, G_SSH, "Kommentar", comment.decode("utf-8", "replace"))
    except (ValueError, struct.error, UnicodeDecodeError):
        pass


def _ppk(st: _State, text: str) -> None:
    """PuTTY-Schlüsseldatei (.ppk): Kopfzeilen im Klartext, auch bei verschlüsseltem Schlüssel."""
    r = st.r
    head = dict(re.findall(r"^([\w-]+):\s*(.*)$", text[:20000], re.M))
    first = text.split("\n", 1)[0]
    m = re.match(r"PuTTY-User-Key-File-(\d+):\s*(\S+)", first)
    st.contents.append("PuTTY-Schlüssel (.ppk)")
    r.add(G_SSH, "Format", f"PuTTY-Schlüsseldatei, Version {m.group(1) if m else '?'}")
    enc = head.get("Encryption", "none").strip()
    blob = b""
    pub = re.search(r"^Public-Lines:\s*(\d+)\r?\n((?:.*\r?\n){1,200})", text, re.M)
    if pub:
        lines = pub.group(2).splitlines()[:int(pub.group(1))]
        try:
            blob = base64.b64decode("".join(lines))
        except (binascii.Error, ValueError):
            blob = b""
    st.note_private(f"PuTTY, {_ssh_desc(blob) if blob else (m.group(2) if m else '?')}", enc != "none", G_SSH)
    if blob:
        r.add(G_SSH, "Öffentlicher Teil", _sha256_b64(blob), cat=CAT_LINK_ID)
    _ssh_comment(r, G_SSH, "Kommentar", head.get("Comment", "").strip())
    if enc != "none":
        r.add(G_SSH, "Verschlüsselung", enc + (f", {head['Key-Derivation']}" if "Key-Derivation" in head else ""))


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


# --- Analyzer -------------------------------------------------------------------------------------------------------

_PEM_BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----.*?-----END \1-----", re.S)
_DESC = {"CERTIFICATE": "Zertifikat", "TRUSTED CERTIFICATE": "Zertifikat (OpenSSL, vertrauenswürdig)",
         "X509 CRL": "Sperrliste", "CERTIFICATE REQUEST": "Zertifikatsanfrage",
         "NEW CERTIFICATE REQUEST": "Zertifikatsanfrage", "PUBLIC KEY": "öffentlicher Schlüssel",
         "RSA PUBLIC KEY": "öffentlicher RSA-Schlüssel", "PKCS7": "PKCS#7", "CMS": "CMS",
         "PKCS #7 SIGNED DATA": "PKCS#7",
         "PGP PUBLIC KEY BLOCK": "PGP-Schlüssel (öffentlich)", "PGP PRIVATE KEY BLOCK": "PGP-Schlüssel (privat)",
         "PGP SIGNATURE": "PGP-Signatur", "PGP MESSAGE": "PGP-Nachricht",
         "OPENSSH PRIVATE KEY": "privater SSH-Schlüssel",
         "DH PARAMETERS": "Diffie-Hellman-Parameter", "EC PARAMETERS": "EC-Parameter",
         "PRIVATE KEY": "privater Schlüssel", "RSA PRIVATE KEY": "privater RSA-Schlüssel",
         "EC PRIVATE KEY": "privater EC-Schlüssel", "DSA PRIVATE KEY": "privater DSA-Schlüssel",
         "ENCRYPTED PRIVATE KEY": "privater Schlüssel (verschlüsselt)", "SSH2 PUBLIC KEY": "öffentlicher SSH-Schlüssel"}


class KeyDetails:
    name = "Zertifikate und Schlüssel"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in KINDS and 0 < f.size <= MAX_FILE

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        st = _State(f, ctx, r)
        b = bytes(f.data)
        k = f.kind.kind
        if k == "pem":
            self._pem(st, b)
        elif k == "der":
            self._der(st, b)
        elif k == "pkcs12":
            st.contents.append("PKCS#12-Speicher (Zertifikate und Schlüssel)")
            _p12(st, b)
        elif k == "jks":
            st.contents.append("Java-Schlüsselspeicher")
            try:
                _jks(st, b)
            except (struct.error, IndexError, ValueError):
                r.add("Java-Schlüsselspeicher", "Fehler", "Datei endet vorzeitig oder ist beschädigt")
        elif k == "pgp" and b[8:12] == b"KBXf":
            _kbx(st, b)
        elif k == "pgp":
            _pgp(st, b, {})
        elif k == "ssh_keys":
            _ssh_lines(st, b.decode("utf-8", "replace"))
        elif k == "ppk":
            _ppk(st, b.decode("utf-8", "replace"))
        r.children = st.children
        if st.contents:
            r.groups.setdefault(G, []).insert(0, _field("Inhalt", ", ".join(dict.fromkeys(st.contents))))
        if st.certs > MAX_CERTS:
            r.add(G, "Weitere Zertifikate", fmt.num(st.certs - MAX_CERTS))
        if set(st.key_moduli) & set(st.cert_keys):
            r.add(G, "Passt zum Zertifikat", "ja: privater Schlüssel und Zertifikat gehören zusammen", risk=RISK_WARN,
                  cat=CAT_SECRET, note="damit kann jemand im Namen des Inhabers signieren bzw. sich anmelden")
        if st.private:
            r.warnings.append(_PRIV_WARN + (" (unverschlüsselt)" if st.private_plain else " (verschlüsselt)"))
        if any(str(x.value).startswith("nicht lesbar") for fs in r.groups.values() for x in fs):
            r.warnings.append("Teile der Schlüsseldatei nicht lesbar (beschädigt oder abgeschnitten?)")
        return r

    def _pem(self, st: _State, b: bytes) -> None:
        text = b.decode("utf-8", "replace")
        if re.search(r"^:-----BEGIN PGP", text, re.M):  # gpg-Widerrufszertifikat: Doppelpunkt gegen Versehen
            st.r.add(G, "Hinweis", "Widerrufszertifikat von GnuPG (vor dem Einspielen den Doppelpunkt entfernen)",
                     risk=RISK_INFO)
            text = re.sub(r"^:(-----(?:BEGIN|END) PGP)", r"\1", text, flags=re.M)
        blocks = list(_PEM_BLOCK.finditer(text))
        if "---- BEGIN SSH2 PUBLIC KEY ----" in text:
            _ssh2_pub(st, text)
        for m in blocks[:100]:
            kind = m.group(1)
            st.contents.append(_DESC.get(kind, kind.lower()))
            body = "\n".join(ln for ln in m.group(0).splitlines()[1:-1] if ":" not in ln)
            if re.search(r"[^A-Za-z0-9+/=\s]", body):
                st.r.add(G, f"{_DESC.get(kind, kind.title())}: Base64-Text", "beschädigt (ungültige Zeichen); Inhalt "
                         "nur teilweise lesbar", note="z. B. beim Kopieren aus einer E-Mail oder Webseite verändert")
            if kind.startswith("PGP "):
                try:
                    data, headers = _dearmor_pgp(m.group(0))
                except (binascii.Error, ValueError):
                    st.r.add(G, kind, "nicht lesbar")
                    continue
                _pgp(st, data, headers)
                continue
            try:
                _type, headers, der = pem.unarmor(m.group(0).encode())
            except (ValueError, TypeError, binascii.Error):
                st.r.add(G, kind, "nicht lesbar")
                continue
            headers = dict(headers)
            self._block(st, kind, der, headers)
        if len(blocks) > 100:
            st.r.add(G, "Weitere Blöcke", fmt.num(len(blocks) - 100))
        # „BEGIN PGP SIGNED MESSAGE“ (Klartext-Signatur) hat keine eigene END-Zeile
        if text.count("-----BEGIN ") - text.count("-----BEGIN PGP SIGNED MESSAGE") > text.count("-----END ") or \
                text.count("---- BEGIN SSH2") > text.count("---- END SSH2"):
            st.r.add(G, "Hinweis", "PEM-Block ohne END-Zeile: Datei abgeschnitten?")
        if not blocks and "SSH2 PUBLIC KEY" not in text:
            _ssh_lines(st, text)
        # Text außerhalb der Blöcke (z. B. „Bag Attributes“ und „subject=“ von openssl pkcs12 -info)
        outside = _PEM_BLOCK.sub("", text).strip()
        for m in re.finditer(r"^\s*(friendlyName|localKeyID|subject|issuer)\s*[:=]\s*(.+)$", outside, re.M):
            label = {"friendlyName": "Anzeigename (Alias)", "localKeyID": "Schlüssel-Kennung (localKeyId)",
                     "subject": "Inhaber (Begleittext)", "issuer": "Aussteller (Begleittext)"}[m.group(1)]
            st.r.add(G, label, m.group(2).strip()[:300], risk=RISK_WARN if m.group(1) in ("friendlyName", "subject")
                     else RISK_INFO, cat=CAT_TEXT)

    def _block(self, st: _State, kind: str, der: bytes, headers: dict) -> None:
        if kind in ("CERTIFICATE", "X509 CERTIFICATE"):
            _cert(st, der)
        elif kind == "TRUSTED CERTIFICATE":
            try:
                n = x509.Certificate.load(der).dump()
                _cert(st, n)
                _cert_aux(st, der[len(n):])
            except (ValueError, TypeError):
                _cert(st, der)
        elif kind.endswith("PRIVATE KEY") and kind != "OPENSSH PRIVATE KEY":
            _private_key(st, kind, der, headers)
        elif kind == "OPENSSH PRIVATE KEY":
            _openssh_private(st, der)
        elif kind in ("PUBLIC KEY", "RSA PUBLIC KEY"):
            _public_key(st, kind, der)
        elif kind in ("CERTIFICATE REQUEST", "NEW CERTIFICATE REQUEST"):
            _csr(st, der)
        elif kind == "X509 CRL":
            _crl(st, der)
        elif kind in ("PKCS7", "CMS", "PKCS #7 SIGNED DATA"):
            _cms(st, der)
        elif kind == "EC PARAMETERS":
            try:
                params = keys.ECDomainParameters.load(der)
                st.r.add(G, "EC-Parameter", params.chosen.native if params.name == "named" else "eigene Kurve")
            except (ValueError, KeyError, TypeError):
                pass
        elif kind == "DH PARAMETERS":
            try:
                st.r.add(G, "Diffie-Hellman-Parameter", f"{keys.DHParameters.load(der)['p'].native.bit_length()} Bit")
            except (ValueError, KeyError, TypeError):
                pass
        else:
            st.r.add(G, kind.title(), fmt.size(len(der)))

    def _der(self, st: _State, b: bytes) -> None:
        """Binäre ASN.1-Datei: Art am Aufbau erkennen (Zertifikat, CSR, CRL, PKCS#7, Schlüssel)."""
        for kind, loader in (("CERTIFICATE", x509.Certificate), ("CERTIFICATE REQUEST", csr.CertificationRequest),
                             ("X509 CRL", crl.CertificateList), ("PKCS7", cms.ContentInfo),
                             ("PRIVATE KEY", keys.PrivateKeyInfo), ("ENCRYPTED PRIVATE KEY",
                                                                    keys.EncryptedPrivateKeyInfo),
                             ("PUBLIC KEY", keys.PublicKeyInfo), ("RSA PRIVATE KEY", keys.RSAPrivateKey)):
            try:
                obj = loader.load(b, strict=True)
                obj.native  # noqa: B018
            except (ValueError, TypeError, KeyError):
                continue
            if kind == "PKCS7" and obj["content_type"].native not in ("signed_data", "enveloped_data", "data"):
                continue
            st.contents.append(_DESC.get(kind, "privater Schlüssel" if "PRIVATE" in kind else kind.lower()))
            self._block(st, kind, b, {})
            return
        st.r.add(G, "Aufbau", "ASN.1, Art nicht erkannt")


def _field(name: str, value: str):
    from ..model import Field

    return Field(name, value)
