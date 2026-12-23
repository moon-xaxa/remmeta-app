"""KI-Kennzeichen und Herkunftsnachweise: C2PA/Content Credentials, IPTC-Quellenart, Stable-Diffusion-Parameter,
ComfyUI-/InvokeAI-/NovelAI-Daten, bekannte KI-Programme in Software-/Credit-Feldern.
"""

from __future__ import annotations

import json
import re
import struct
import zlib

from .. import formats
from ...core.exiftool import ExifToolError
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_PATH, CAT_PERSON, CAT_PROMPT, CAT_SOFTWARE, CAT_TEXT
from . import Tags

GROUP_AI = "KI-Kennzeichen"
GROUP_C2PA = "C2PA (Content Credentials)"
NOTE_PROMPT = "Text, aus dem die KI das Bild erzeugt hat: zeigt, was gewünscht war"
MAX_JSON = 8 * 1024 * 1024

# IPTC Digital Source Type (https://cv.iptc.org/newscodes/digitalsourcetype/)
SOURCE_TYPES = {
    "trainedalgorithmicmedia": ("mit KI erzeugt", True),
    "compositewithtrainedalgorithmicmedia": ("mit KI bearbeitet oder zusammengesetzt", True),
    "algorithmicallyenhanced": ("algorithmisch verbessert", True),
    "algorithmicmedia": ("algorithmisch erzeugt (ohne Trainingsdaten)", True),
    "compositesynthetic": ("Montage mit synthetischen Teilen", True),
    "digitalcapture": ("Aufnahme einer Kamera", False), "digitalcreation": ("digital erstellt", False),
    "negativefilm": ("Scan eines Negativs", False), "positivefilm": ("Scan eines Dias", False),
    "print": ("Scan eines Abzugs", False), "minorhumanedits": ("leicht bearbeitet", False),
    "compositecapture": ("Montage aus Aufnahmen", False), "screencapture": ("Bildschirmfoto", False),
    "virtualrecording": ("Aufnahme einer virtuellen Umgebung", False), "composite": ("Montage", False),
    "datadrivenmedia": ("aus Daten erzeugt", False), "humanedits": ("bearbeitet", False),
}
# (Muster, Name, nur in Software-Feldern?) – Allerweltswörter zählen nur dort, nicht in Beschreibungen
_GENERATORS = [
    (r"midjourney", "Midjourney", False), (r"dall[-·‧ ]?e\b|openai", "OpenAI (DALL·E/ChatGPT)", False),
    (r"stable[ -]?diffusion|stability ?ai|\bsdxl\b", "Stable Diffusion", False), (r"novelai", "NovelAI", False),
    (r"adobe firefly|\bfirefly\b", "Adobe Firefly", False), (r"made with google ai", "Google (Imagen/Gemini)", False),
    (r"bing image creator|microsoft designer|responsible[_ ]ai", "Microsoft (Bing/Designer)", False),
    (r"imagined with ai", "Meta AI", False), (r"leonardo\.ai", "Leonardo.Ai", False), (r"ideogram", "Ideogram", False),
    (r"comfyui", "ComfyUI", False), (r"automatic1111|stable-diffusion-webui", "Stable Diffusion WebUI", False),
    (r"invokeai", "InvokeAI", False), (r"fooocus", "Fooocus", False),
    (r"\bimagen\b|\bgemini\b", "Google (Imagen/Gemini)", True), (r"\bmeta ai\b", "Meta AI", True),
    (r"\bgrok\b|\bxai\b", "Grok (xAI)", True), (r"\bflux(\.\d|\b)", "FLUX", True), (r"\bforge\b", "Stable Diffusion WebUI Forge", True),
    (r"\brunway\b", "Runway", True), (r"\bsora\b", "OpenAI Sora", True), (r"\bkling\b", "Kling", True),
    (r"\bveo\b", "Google Veo", True),
]
_GEN_RE = [(re.compile(p, re.I), n, strict) for p, n, strict in _GENERATORS]
_SOFTWARE_FIELDS = {"Software", "CreatorTool", "Credit", "Encoder", "Producer", "HistorySoftwareAgent", "Make",
                    "Model", "Claim_generator", "Claim_Generator_InfoName", "ActionsSoftwareAgentName",
                    "ActionsSoftwareAgent"}
_GEN_FIELDS = tuple(_SOFTWARE_FIELDS) + ("Description", "ImageDescription", "Caption-Abstract", "Comment",
                                         "UserComment", "XPComment", "Title", "Artist", "Source")


def _text(v) -> str:
    return ", ".join(map(str, v)) if isinstance(v, list) else str(v)


def source_type(value) -> tuple[str, bool] | None:
    s = re.sub(r"[^a-z]", "", _text(value).lower())
    for key in sorted(SOURCE_TYPES, key=len, reverse=True):
        if s.endswith(key) or key in s:
            return SOURCE_TYPES[key]
    return None


# --- Stable Diffusion WebUI (AUTOMATIC1111, Forge, SD.Next): „parameters“ ------------------------------------------

def parse_a1111(text: str) -> tuple[str, str, list[tuple[str, str]]]:
    """(Prompt, negativer Prompt, Einstellungen) aus dem „parameters“-Text."""
    lines = text.strip().split("\n")
    settings_i = next((i for i in range(len(lines) - 1, -1, -1) if re.match(r"\s*Steps:\s*\d", lines[i])), None)
    settings: list[tuple[str, str]] = []
    body = lines if settings_i is None else lines[:settings_i]
    if settings_i is not None:
        for m in re.finditer(r'\s*([\w \-/]+):\s*("(?:\\.|[^"])*"|[^,]*)(?:,|$)', lines[settings_i]):
            settings.append((m.group(1).strip(), m.group(2).strip().strip('"')))
        settings += [("Weitere Angabe", ln) for ln in lines[settings_i + 1:] if ln.strip()]
    joined = "\n".join(body)
    prompt, _, neg = joined.partition("Negative prompt:")
    return prompt.strip(), neg.strip(), settings


# --- ComfyUI: „prompt“ (API-Graph) und „workflow“ (Editor-Graph) --------------------------------------------------

def parse_comfy(prompt_json: str) -> dict[str, list[str]]:
    try:
        graph = json.loads(prompt_json)
    except (json.JSONDecodeError, RecursionError):
        return {}
    if not isinstance(graph, dict):
        return {}
    out: dict[str, list[str]] = {"Knoten": [], "Modelle": [], "Prompts": [], "Seeds": [], "Sampler": [],
                                 "Eingabebilder": []}
    for node in graph.values():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type", ""))
        inputs = node.get("inputs", {}) if isinstance(node.get("inputs"), dict) else {}
        out["Knoten"].append(ct)
        for k, v in inputs.items():
            if not isinstance(v, (str, int, float)):
                continue
            if k in ("ckpt_name", "unet_name", "lora_name", "vae_name", "clip_name", "model_name", "control_net_name"):
                out["Modelle"].append(str(v))
            elif k in ("text", "text_g", "text_l", "prompt", "positive", "negative") and isinstance(v, str) and v.strip():
                out["Prompts"].append(v.strip())
            elif k in ("seed", "noise_seed"):
                out["Seeds"].append(str(v))
            elif k in ("sampler_name", "scheduler"):
                out["Sampler"].append(str(v))
            elif k in ("image", "video", "audio") and isinstance(v, str) and "." in v:
                out["Eingabebilder"].append(v)
    return out


def _png_texts_full(b, size: int) -> list[tuple[str, str]]:
    """Alle PNG-Text-Chunks vollständig (die Struktur-Ansicht kürzt auf 4000 Zeichen)."""
    out: list[tuple[str, str]] = []
    if bytes(b[:8]) != formats.PNG_SIG:
        return out
    pos = 8
    while pos + 12 <= size and len(out) < 200:
        length = struct.unpack_from(">I", b, pos)[0]
        ctype = bytes(b[pos + 4:pos + 8])
        if length > size - pos - 12:
            break
        if ctype in (b"tEXt", b"zTXt", b"iTXt"):
            raw = bytes(b[pos + 8:pos + 8 + min(length, MAX_JSON)])
            key, _, rest = raw.partition(b"\x00")
            try:
                if ctype == b"tEXt":
                    val = rest.decode("latin-1")
                elif ctype == b"zTXt":
                    val = zlib.decompressobj().decompress(rest[1:], MAX_JSON).decode("latin-1")
                else:
                    comp = rest[0]
                    _lang, _, rest2 = rest[2:].partition(b"\x00")
                    _tr, _, txt = rest2.partition(b"\x00")
                    val = (zlib.decompressobj().decompress(txt, MAX_JSON) if comp else txt).decode("utf-8", "replace")
                out.append((key.decode("latin-1"), val))
            except (zlib.error, IndexError):
                pass
        if ctype == b"IEND":
            break
        pos += 12 + length
    return out


def _der_names(blob: bytes) -> list[str]:
    """Organisation/Name aus einem DER-Zertifikat (sucht die OIDs 2.5.4.10/2.5.4.3 und den folgenden String)."""
    names: list[str] = []
    for oid in (b"\x06\x03\x55\x04\x0a", b"\x06\x03\x55\x04\x03"):
        i = 0
        while (i := blob.find(oid, i)) >= 0 and len(names) < 8:
            p = i + len(oid)
            if p + 2 <= len(blob) and blob[p] in (0x0C, 0x13, 0x14, 0x16, 0x1E):
                n = blob[p + 1]
                if n < 0x80:
                    raw = blob[p + 2:p + 2 + n]
                    s = raw.decode("utf-16-be" if blob[p] == 0x1E else "utf-8", "replace")
                    if s and s not in names:
                        names.append(s)
            i = p
    return names


class AiMarkers:
    name = "KI-Kennzeichen"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.family in ("image", "raw", "video", "audio") and f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        t = Tags(f.exif)
        found: list[str] = []  # Kurzbeschreibungen für die Warnung

        self._c2pa(f, ctx, t, r, found)

        st = t.with_group("DigitalSourceType", "ActionsDigitalSourceType")
        if st:
            res = source_type(st[1])
            label = res[0] if res else _text(st[1])
            r.add(GROUP_AI, "Quellenart (IPTC)", f"{label} ({_text(st[1])})", key=f"{st[0]}:DigitalSourceType",
                  risk=RISK_INFO, note="vom Programm gesetzte Angabe, wie das Bild entstanden ist")
            if res and res[1]:
                found.append(f"Quellenart „{res[0]}“")

        if f.kind.kind == "png":
            self._png(f, r, found)
        uc = t.get("UserComment") if f.kind.kind != "png" else None
        if uc and re.search(r"Steps:\s*\d+.*Sampler:", str(uc), re.S):
            self._a1111(str(uc), r, found)

        seen: set[str] = set()
        for name in _GEN_FIELDS:
            for group, value in t.by_tag.get(name, []):
                for rx, gen, strict in _GEN_RE:
                    if strict and name not in _SOFTWARE_FIELDS:
                        continue
                    if gen not in seen and rx.search(_text(value)):
                        seen.add(gen)
                        r.add(GROUP_AI, "Hinweis auf KI-Programm", gen, key=f"{group}:{name}", risk=RISK_INFO,
                              note=f"gefunden in {name}: „{_text(value)[:80]}“")
        if seen and not found:
            found.append("Name eines KI-Programms (" + ", ".join(sorted(seen)) + ")")
        if found:
            r.warnings.append("KI-Kennzeichen: " + "; ".join(dict.fromkeys(found)))
        return r

    # --- C2PA ---------------------------------------------------------------------------------------------------
    def _c2pa(self, f: FileInput, ctx: Context, t: Tags, r: AnalyzerResult, found: list[str]) -> None:
        if not any(g in ("JUMBF", "CBOR") for g in t.groups()) and not self._c2pa_marker(f):
            return
        g = GROUP_C2PA
        r.add(g, "Vorhanden", "ja – Herkunfts- und Bearbeitungsnachweis (signiert)", risk=RISK_INFO,
              note="hält fest, mit welchem Programm/Gerät das Bild erstellt und wie es bearbeitet wurde")
        gen = t.get("Claim_generator") or t.get("Claim_Generator_InfoName")
        if gen:
            r.add(g, "Erstellt mit", _text(gen), key="CBOR:Claim_generator", risk=RISK_INFO)
        actions = []
        for _grp, v in t.by_tag.get("ActionsAction", []):
            actions += v if isinstance(v, list) else [v]
        if actions:
            nice = {"c2pa.created": "erstellt", "c2pa.opened": "geöffnet", "c2pa.edited": "bearbeitet",
                    "c2pa.color_adjustments": "Farben angepasst", "c2pa.cropped": "zugeschnitten",
                    "c2pa.resized": "Größe geändert", "c2pa.placed": "Inhalt eingefügt", "c2pa.converted": "umgewandelt",
                    "c2pa.filtered": "Filter angewendet", "c2pa.drawing": "gezeichnet", "c2pa.published": "veröffentlicht",
                    "c2pa.transcoded": "neu kodiert", "c2pa.repackaged": "neu verpackt", "c2pa.removed": "Inhalt entfernt"}
            r.add(g, "Schritte", ", ".join(nice.get(str(a), str(a)) for a in dict.fromkeys(actions)), key="CBOR:ActionsAction")
        agent = t.get("ActionsSoftwareAgentName", "ActionsSoftwareAgent")
        if agent:
            r.add(g, "Programm der Schritte", _text(agent), risk=RISK_INFO)
        titles = [str(v) for _grp, v in t.by_tag.get("Title", []) if _grp == "CBOR" and str(v) != f.display_name]
        if titles:
            r.add(g, "Ausgangsdateien", ", ".join(dict.fromkeys(titles)), risk=RISK_WARN, cat=CAT_PATH,
                  note="Namen der Dateien, aus denen dieses Bild zusammengesetzt wurde", key="CBOR:Title")
        for tag, label in (("AuthorName", "Autor"), ("AuthorIdentifier", "Autor-Kennung"), ("CreatorName", "Urheber")):
            v = t.get(tag)
            if v:
                r.add(g, label, _text(v), key=f"JSON:{tag}", risk=RISK_WARN, cat=CAT_PERSON)
        try:
            signer = self._signer(f, ctx)
        except ExifToolError as e:
            signer = []
            r.add(g, "Signiert von", f"nicht feststellbar ({e})"[:300])
        if signer:
            r.add(g, "Signiert von", ", ".join(signer), risk=RISK_INFO,
                  note="aus dem Zertifikat; meist der Hersteller des Programms oder Geräts")
        r.warnings.append("Herkunftsnachweis (C2PA) eingebettet" + (f": erstellt mit {_text(gen)}" if gen else ""))

    @staticmethod
    def _c2pa_marker(f: FileInput) -> bool:
        p = f.parsed
        return bool(p and any("C2PA" in blk.info for blk in p.blocks))

    @staticmethod
    def _signer(f: FileInput, ctx: Context) -> list[str]:
        if ctx.exiftool is None:
            return []
        outdir = ctx.new_temp_path("c2pa")
        outdir.mkdir()
        ctx.exiftool.execute("-b", "-W", str(outdir / "%t%-c.bin"), "-CBOR:Item0", "-CBOR:Item1*",
                             str(f.path.absolute()))
        names: list[str] = []
        for p in sorted(outdir.iterdir()):
            for n in _der_names(p.read_bytes()[:256 * 1024]):
                if n not in names:
                    names.append(n)
        return names[:4]

    # --- PNG-Texte (Stable Diffusion, ComfyUI, InvokeAI, NovelAI …) ---------------------------------------------
    def _png(self, f: FileInput, r: AnalyzerResult, found: list[str]) -> None:
        texts = dict(_png_texts_full(f.data, f.size))
        if "parameters" in texts:
            self._a1111(texts["parameters"], r, found)
        if "prompt" in texts or "workflow" in texts:
            info = parse_comfy(texts.get("prompt", "{}"))
            r.add(GROUP_AI, "Erzeugt mit", "ComfyUI (Arbeitsablauf eingebettet)", risk=RISK_INFO,
                  note="der komplette Arbeitsablauf lässt sich aus dem Bild wiederherstellen")
            nodes = info.get("Knoten", [])
            if nodes:
                r.add(GROUP_AI, "Knoten", f"{len(nodes)}: " + ", ".join(dict.fromkeys(nodes)))
            for label, key, risk, cat, note in (
                    ("Modelle", "Modelle", RISK_INFO, CAT_SOFTWARE, ""),
                    ("Prompt", "Prompts", RISK_WARN, CAT_PROMPT, NOTE_PROMPT),
                    ("Seed", "Seeds", "", "", ""), ("Sampler", "Sampler", "", "", ""),
                    ("Eingabedateien", "Eingabebilder", RISK_WARN, CAT_TEXT,
                     "Dateinamen der Bilder, die in den Arbeitsablauf geladen wurden")):
                vals = list(dict.fromkeys(info.get(key, [])))
                if vals:
                    r.add(GROUP_AI, label, " | ".join(vals), risk=risk, cat=cat, note=note)
            found.append("mit ComfyUI erzeugt (Arbeitsablauf und Prompt eingebettet)")
        if "invokeai_metadata" in texts or "sd-metadata" in texts or "Dream" in texts:
            raw = texts.get("invokeai_metadata") or texts.get("sd-metadata") or texts.get("Dream", "")
            r.add(GROUP_AI, "Erzeugt mit", "InvokeAI", risk=RISK_INFO)
            try:
                meta = json.loads(raw) if raw.strip().startswith("{") else {"positive_prompt": raw}
            except json.JSONDecodeError:
                meta = {}
            if isinstance(meta, dict):
                img = meta.get("image") if isinstance(meta.get("image"), dict) else {}
                prompt = meta.get("positive_prompt") or img.get("prompt")
                if isinstance(prompt, list):
                    prompt = " ".join(str(p.get("prompt", p)) if isinstance(p, dict) else str(p) for p in prompt)
                if prompt:
                    r.add(GROUP_AI, "Prompt", str(prompt), risk=RISK_WARN, cat=CAT_PROMPT, note=NOTE_PROMPT)
                if meta.get("negative_prompt"):
                    r.add(GROUP_AI, "Negativer Prompt", str(meta["negative_prompt"]), risk=RISK_WARN, cat=CAT_PROMPT, note=NOTE_PROMPT)
                model = meta.get("model")
                if isinstance(model, dict):
                    model = model.get("model_name") or model.get("name")
                for label, v in (("Modell", model), ("Seed", meta.get("seed", img.get("seed"))),
                                 ("Schritte", meta.get("steps", img.get("steps")))):
                    if v not in (None, ""):
                        r.add(GROUP_AI, label, str(v))
            found.append("mit InvokeAI erzeugt")
        sw = texts.get("Software", "")
        if "novelai" in sw.lower() or "NovelAI" in texts.get("Source", ""):
            r.add(GROUP_AI, "Erzeugt mit", f"NovelAI ({texts.get('Source', sw)})", risk=RISK_INFO)
            if texts.get("Description"):
                r.add(GROUP_AI, "Prompt", texts["Description"], risk=RISK_WARN, cat=CAT_PROMPT, note=NOTE_PROMPT)
            try:
                meta = json.loads(texts.get("Comment", "{}"))
            except json.JSONDecodeError:
                meta = {}
            if isinstance(meta, dict):
                for label, k in (("Negativer Prompt", "uc"), ("Seed", "seed"), ("Schritte", "steps"),
                                 ("Sampler", "sampler"), ("Prompt-Stärke", "scale")):
                    if meta.get(k) not in (None, ""):
                        r.add(GROUP_AI, label, str(meta[k]),
                              risk=RISK_WARN if k == "uc" else "", cat=CAT_PROMPT if k == "uc" else "",
                              note=NOTE_PROMPT if k == "uc" else "")
            found.append("mit NovelAI erzeugt")
        for key in ("sui_image_params", "fooocus_scheme", "generation_data"):
            if key in texts:
                r.add(GROUP_AI, f"Daten „{key}“", texts[key][:4000], risk=RISK_WARN, cat=CAT_PROMPT, note=NOTE_PROMPT)
                found.append(f"Erzeugungsdaten „{key}“")

    @staticmethod
    def _a1111(text: str, r: AnalyzerResult, found: list[str]) -> None:
        prompt, neg, settings = parse_a1111(text)
        r.add(GROUP_AI, "Erzeugt mit", "Stable Diffusion (WebUI: AUTOMATIC1111, Forge o. Ä.)", risk=RISK_INFO,
              note="Prompt und alle Einstellungen sind im Bild gespeichert")
        if prompt:
            r.add(GROUP_AI, "Prompt", prompt, risk=RISK_WARN, cat=CAT_PROMPT, note=NOTE_PROMPT)
        if neg:
            r.add(GROUP_AI, "Negativer Prompt", neg, risk=RISK_WARN, cat=CAT_PROMPT, note=NOTE_PROMPT)
        names = {"Steps": "Schritte", "Sampler": "Sampler", "CFG scale": "Prompt-Stärke (CFG)", "Seed": "Seed",
                 "Size": "Größe", "Model": "Modell", "Model hash": "Modell-Prüfsumme", "Version": "Programmversion",
                 "Denoising strength": "Entrauschen", "Clip skip": "Clip skip", "Lora hashes": "LoRA-Prüfsummen",
                 "Schedule type": "Zeitplan", "VAE": "VAE", "VAE hash": "VAE-Prüfsumme"}
        for k, v in settings:
            r.add(GROUP_AI, names.get(k, k), v, key=f"parameters:{k}",
                  risk=RISK_INFO if k in ("Model", "Version") else "")
        found.append("mit Stable Diffusion erzeugt (Prompt und Einstellungen eingebettet)")
