"""SSH-Schlüssel, -Zertifikate, known_hosts, authorized_keys, PuTTY-Schlüssel (Teil von ``keys.py``)."""

from __future__ import annotations

import base64
import binascii
import re
import struct

from .. import fmt
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_TEXT, CAT_TIME
from .keys_base import _USER_AT_HOST, G_SSH, MAX_LINES, _sha256_b64, _State, _ts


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
            if "-cert-v01@" in toks[idx]:
                r.add(G_SSH, f"{label}: Zertifikat", "nicht lesbar")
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
            st.r.add(G_SSH, "Öffentlicher Schlüssel", "nicht lesbar")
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
        r.unread(G_SSH, ["Kommentar"])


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
