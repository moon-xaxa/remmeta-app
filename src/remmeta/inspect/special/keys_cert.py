"""X.509-Zertifikate, private und öffentliche Schlüssel, CSR, Sperrlisten, PKCS#7, PKCS#12, Java-Keystore
(Teil von ``keys.py``)."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import struct

from asn1crypto import cms, crl, csr, keys, pkcs12, x509

from .. import fmt
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_SECRET, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import add_child
from .keys_base import (_EKU, _KU, _POLICIES, G, G_CERT, MAX_CERTS, _hexid, _is_android_debug, _is_personal, _key_desc,
                        _name_rows, _State, _t, _ts)


# --- X.509-Zertifikat -----------------------------------------------------------------------------------------------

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
        r.unread(g, ["validity"])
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
        except (ValueError, KeyError, TypeError):  # nur für den Abgleich mit einem privaten Schlüssel
            pass
    try:
        r.add(g, "Signaturverfahren", f"{c.hash_algo.upper()} mit {c.signature_algo.upper().replace('_', '-')}")
    except (ValueError, KeyError, TypeError):  # asn1crypto kennt das Verfahren nicht (kein Schaden)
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
    broken: list[str] = []
    try:
        san = c.subject_alt_name_value
    except (ValueError, KeyError, TypeError):
        san = None
        broken.append("subjectAltName")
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
        broken.append("keyUsage")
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
        broken.append("certificatePolicies")
    try:
        for url in c.crl_distribution_points and [u for dp in c.crl_distribution_points for u in [dp.url] if u] or []:
            r.add(g, "Sperrliste (CRL)", url)
        for url in c.ocsp_urls:
            r.add(g, "OCSP-Server", url)
        for ad in c.authority_information_access_value or []:
            if ad["access_method"].native == "ca_issuers":
                r.add(g, "Aussteller-Zertifikat", str(ad["access_location"].native))
    except (ValueError, KeyError, TypeError):
        broken.append("cRLDistributionPoints/authorityInfoAccess")
    try:
        if c.key_identifier:
            r.add(g, "Schlüsselkennung", _hexid(c.key_identifier), cat=CAT_LINK_ID)
    except (ValueError, KeyError, TypeError):
        broken.append("subjectKeyIdentifier")
    r.unread(g, broken)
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
