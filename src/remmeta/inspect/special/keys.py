"""Zertifikate und Schlüssel: X.509 (PEM/DER), CSR, Sperrlisten, PKCS#7/CMS, PKCS#12, Java-Keystore, SSH, PGP.

Zertifikate und Schlüssel verraten oft mehr als gedacht: **Name, E-Mail-Adresse, Firma und Ort** im Inhaber,
der Rechnername in selbst erstellten Zertifikaten (z. B. mkcert: „benutzer@RECHNER“), bei SSH-Schlüsseln der
**Kommentar „benutzer@rechner“**, bei `known_hosts` die **Server, mit denen der Rechner verbunden war**, bei PGP
Namen, E-Mail-Adressen, Foto und wer den Schlüssel beglaubigt hat.

**Private Schlüssel werden nie angezeigt**, nur gemeldet („vorhanden“, Art, Größe, verschlüsselt ja/nein).
ASN.1 über asn1crypto (MIT, reines Python, prüft keine Signaturen); SSH- und PGP-Formate mit eigenem kleinen Leser.
"""

from __future__ import annotations

import binascii
import re
import struct

from asn1crypto import cms, crl, csr, keys, pem, x509

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_SECRET, CAT_TEXT
from .keys_base import _PRIV_WARN, G, KINDS, MAX_CERTS, MAX_FILE, _State
from .keys_cert import _cert, _cms, _crl, _csr, _jks, _p12, _private_key, _public_key
from .keys_pgp import _cert_aux, _dearmor_pgp, _kbx, _pgp
from .keys_ssh import _openssh_private, _ppk, _ssh2_pub, _ssh_lines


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
                st.r.add(G, "EC-Parameter", "nicht lesbar")
        elif kind == "DH PARAMETERS":
            try:
                st.r.add(G, "Diffie-Hellman-Parameter", f"{keys.DHParameters.load(der)['p'].native.bit_length()} Bit")
            except (ValueError, KeyError, TypeError):
                st.r.add(G, "Diffie-Hellman-Parameter", "nicht lesbar")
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
