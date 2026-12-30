import argparse
import codecs
import functools
import hashlib
import importlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import struct
import sys
import tempfile
import warnings
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple
import numpy as np
from PIL import ExifTags, Image, ImageCms, IptcImagePlugin
from tracewipe import containers, terminal
from tracewipe.terminal import emit, use_utf8_stdout
from tracewipe.worker import Worker

MAX_FRAME_PIXELS = 100_000_000
Image.MAX_IMAGE_PIXELS = MAX_FRAME_PIXELS
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)

VENDOR_DIR = (Path(__file__).resolve().parent / "_vendor"
              / "watermarks_remover")
EXIF_ERRORS = (KeyError, ValueError, OSError, TypeError, struct.error)
HAS_IMWATERMARK = all(importlib.util.find_spec(m) is not None
                      for m in ("imwatermark", "cv2", "pywt"))
IMWATERMARK_HINT = ("skipped (optional decoder not installed, see "
                    "Optional components in Getting started)")
NO_DECODER_NOTE = ("Not run: the Stable Diffusion watermark check. Its "
                   "optional decoder is not installed.")
NOTHING_FOUND = re.compile(r"^no |\bhas no metadata\b")
SYNTHID_OFF = "not scored (pass --synthid-dir to enable)"
SYNTHID_FAILED = ("could not be scored. Check --synthid-dir and --repo, or "
                  "see --json for the reason")
SYNTHID_ERROR = "SynthID scorer inconclusive: "
MIN_WATERMARK_PIXELS = 256 * 256
MAX_LATER_PIXELS = 100_000_000
LATER_MATCH = 0.9

SENSITIVE_EXIF = {
    "BodySerialNumber": "camera serial number",
    "CameraSerialNumber": "camera serial number",
    "SerialNumber": "serial number",
    "LensSerialNumber": "lens serial number",
    "ImageUniqueID": "unique image ID",
    "CameraOwnerName": "owner name",
    "Artist": "artist / author",
    "Copyright": "copyright holder",
    "HostComputer": "host computer name",
    "Software": "software",
    "Make": "camera make",
    "Model": "camera model",
    "LensModel": "lens model",
    "DateTimeOriginal": "capture time",
    "DateTime": "modification time",
    "OffsetTimeOriginal": "timezone offset",
    "XPAuthor": "author (Windows)",
    "XPComment": "comment (Windows)",
    "XPTitle": "title (Windows)",
    "XPSubject": "subject (Windows)",
    "XPKeywords": "keywords (Windows)",
    "UserComment": "user comment",
    "ImageDescription": "description",
}

XMP_KEYS = (
    "DocumentID", "InstanceID", "OriginalDocumentID", "DerivedFrom",
    "CreatorTool", "creator", "rights", "digitalSourceType",
    "DigitalSourceType", "History", "Credit", "Source", "Owner",
    "SerialNumber", "LensSerialNumber", "ImageUniqueID", "GPSLatitude",
    "GPSLongitude", "Headline", "description", "title", "subject",
    "CreateDate", "ModifyDate", "MetadataDate", "Label", "Rating",
    "DigImageGUID", "OwnerName", "CameraOwnerName", "BodySerialNumber",
    "AISystemUsed", "AISystemVersionUsed", "AIPromptInformation",
    "AIPromptWriterName", "Software",
)
XMP_LABELS = {
    "creator": "creator", "rights": "copyright", "Credit": "credit",
    "Source": "source", "Owner": "owner", "OwnerName": "owner",
    "CameraOwnerName": "owner", "SerialNumber": "camera serial number",
    "BodySerialNumber": "camera serial number",
    "LensSerialNumber": "lens serial number",
    "ImageUniqueID": "unique image ID", "Headline": "headline",
    "description": "description", "title": "title", "subject": "subject",
}
XMP_AI_FIELDS = ("AISystemUsed", "AISystemVersionUsed",
                 "AIPromptInformation", "AIPromptWriterName")

IPTC_NAMES = {
    (1, 90): "CodedCharacterSet", (2, 5): "ObjectName",
    (2, 25): "Keywords", (2, 40): "SpecialInstructions",
    (2, 55): "DateCreated", (2, 60): "TimeCreated", (2, 80): "By-line",
    (2, 85): "By-lineTitle", (2, 90): "City", (2, 95): "Province",
    (2, 101): "Country", (2, 103): "TransmissionReference",
    (2, 105): "Headline", (2, 110): "Credit", (2, 115): "Source",
    (2, 116): "CopyrightNotice", (2, 120): "Caption", (2, 122): "Writer",
}

INFO_SKIP = {
    "icc_profile", "exif", "XML:com.adobe.xmp", "transparency", "dpi",
    "gamma", "interlace", "jfif", "jfif_version", "jfif_unit",
    "jfif_density", "progressive", "progression", "duration", "loop",
    "background", "adobe", "adobe_transform", "srgb", "chromaticity",
    "aspect",
}
PROMPT_KEYS = {
    "parameters", "prompt", "workflow", "sd-metadata", "invokeai_metadata",
    "dream", "generation_data", "comment", "description", "author",
    "software",
}
JPEG_MARKERS = {
    0xE0: "APP0", 0xE1: "APP1", 0xE2: "APP2", 0xEB: "APP11",
    0xED: "APP13", 0xEE: "APP14", 0xFE: "COM", 0xDB: "DQT", 0xC4: "DHT",
    0xDA: "SOS",
}
PNG_STANDARD = {
    "IHDR", "PLTE", "IDAT", "IEND", "tRNS", "gAMA", "cHRM", "sRGB", "iCCP",
    "pHYs", "sBIT", "bKGD", "hIST", "sPLT", "tIME", "tEXt", "zTXt", "iTXt",
    "eXIf", "acTL", "fcTL", "fdAT", "cICP",
}
IJG_LUMA = np.array([
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99,
], dtype=float)


class PixelMark(NamedTuple):
    name: str
    key: str
    bits: list[int]
    needed: float


def _text_bits(text: bytes) -> list[int]:
    return np.unpackbits(np.frombuffer(text, np.uint8)).tolist()


SD_V1_BITS = _text_bits(b"StableDiffusionV1")
SD_V2_BITS = _text_bits(b"SDV2")
SDXL_BITS = [int(b) for b in
             bin(0b101100111110110010010000011110111011000110011110)[2:]]
FLUX_BITS = [int(b) for b in
             bin(0b001010101111111010000111100111001111010100101110)[2:]]
PIXEL_MARKS = (
    PixelMark("Stable Diffusion", "sd_v1_bit_match", SD_V1_BITS, 0.75),
    PixelMark("Stable Diffusion 2", "sd_v2_bit_match", SD_V2_BITS, 1),
    PixelMark("SDXL", "sdxl_bit_match", SDXL_BITS, 0.85),
    PixelMark("FLUX", "flux_bit_match", FLUX_BITS, 0.85))

AI_TEXT_KEYS = {"sd-metadata", "invokeai_metadata", "negative_prompt"}
AI_SETTINGS_KEYS = {"parameters", "prompt", "workflow", "dream",
                    "generation_data", "comfy"}
AI_SETTINGS_RE = re.compile(
    r"\"class_type\"\s*:|\"last_node_id\"\s*:|"
    r"\b(?:negative[ _]?prompt|cfg[ _]?scale)\"?\s*:|"
    r"\"sampler(?:_?name)?\"\s*:|"
    r"-s ?\d+\b[^\n]{0,200}? -C ?\d", re.I)
AI_NAMES = (r"\b(?:firefly|imagen|gemini|flux|leonardo|ideogram|runway|"
            r"kling|grok|claude)\b")
AI_PRODUCTS = (
    r"(?:stable.?diffusion|sdxl|sd_xl|midjourney|chatgpt|openai|comfyui|"
    r"\bdall[^a-z0-9]{0,2}e(?:\b|[ _-]?\d)|adobe firefly|leonardo[. ]ai\b|"
    r"automatic1111|invokeai|novelai|sd\.?next)")
AI_CAPTION_RE = re.compile(
    r"trainedAlgorithmicMedia|compositeWithTrainedAlgorithmicMedia|"
    r"compositeSynthetic|Negative prompt:|"
    r"Steps: \d+,[^\n]{0,200}?Sampler:|generated (?:by|with) ai\b|"
    r"(?:(?:created|made|edited) (?:with|using)|"
    r"generated (?:by|with|using)) (?:(?:google |adobe )?" + AI_NAMES
    + r"|google ai\b)|(?:created|made|edited|generated) "
    r"(?:by|with|using) " + AI_PRODUCTS
    + r"|\A\s*" + AI_PRODUCTS + r"(?:[ v]*[\d.]+)?\s*\Z", re.I)
AI_TOOL_RE = re.compile(AI_CAPTION_RE.pattern + "|" + AI_PRODUCTS, re.I)
AI_FIELD_RE = re.compile(AI_TOOL_RE.pattern + "|" + AI_NAMES, re.I)
AI_FIELDS = {"software", "processingsoftware", "creatortool", "creator_tool"}
AI_TEXT_FIELDS = {"software", "creator"}
CAPTION_FIELDS = {
    "caption", "comment", "description", "headline", "imagedescription",
    "keywords", "objectname", "photoshop", "subject", "title",
    "usercomment", "xpcomment", "xpkeywords", "xpsubject", "xptitle"}
PRODUCT_HITS_RE = re.compile(r"AI generator \((.*)\)")
PLAIN_PATH_RE = re.compile(r"[\w .:/\\~+-]+")
C2PA_TAG = 52545
C2PA_UUID = bytes.fromhex("00110010800000aa00389b71")
C2PA_TYPE = b"c2pa" + C2PA_UUID
C2PA_MANIFESTS = {kind + C2PA_UUID
                  for kind in (b"c2ma", b"c2um", b"c2cm", b"c2md")}
C2PA_FINDING_RE = re.compile(
    r"c2pa|jumb|contentcredentials|contentauth", re.I)
AI_EVIDENCE_RE = re.compile(
    r"trainedAlgorithmicMedia|compositeSynthetic|aigc|ai generat"
    r"|generated by ai|openai|anthropic|synthid", re.I)
COMFY_RE = re.compile(r"\s*(?:prompt|workflow):\s*\{")
STEALTH_ALPHA = (b"stealth_pnginfo", b"stealth_pngcomp")
STEALTH_MARKS = (*STEALTH_ALPHA, b"stealth_rgbinfo", b"stealth_rgbcomp")
C2PATOOL_FOUND = "c2patool reports"
BATCH_SKIPPED = ("was not run, because the path of the temporary folder has "
                 "special characters")
BYTE_SCAN = "byte-scan C2PA markers: "
HITS_RE = re.compile(r"((?:JPEG|WebP|PNG|GIF|TIFF tag|BMP trailing) ?"
                     r"[\w ]*: )(?!not fully)(.*?)(; AI generator .*)?")
C2PA_HITS = {"c2pa", "contentcredentials", "contentauth"}
WEAK_HITS = {"claude", "openai", "anthropic", "synthid", "generated by",
             "jumb", "c2ma", "cai:", "digitalsourcetype",
             "http://ns.adobe.com/xmp/instanceid/"}
EXIF_TEXT_TAGS = {0x9286, 0x9C9B, 0x9C9C, 0x9C9D, 0x9C9E, 0x9C9F}
TEXT_LIMIT = 2000
XMP_PACKET_RE = re.compile(rb"<(x:xmpmeta|rdf:RDF)")


def _is_blocked(program: str | None) -> bool:
    return (os.name == "nt" and program is not None
            and program.lower().endswith((".bat", ".cmd"))
            and not PLAIN_PATH_RE.fullmatch(tempfile.gettempdir()))


def _find_tool(name: str) -> str | None:
    program = shutil.which(name)
    return None if _is_blocked(program) else program


def load_repo(repo_arg: str | None) -> tuple[ModuleType | None, str]:
    requested = repo_arg or os.environ.get("WATERMARKS_REMOVER_DIR")
    root = Path(requested) if requested else VENDOR_DIR
    for scripts in (root / "service" / "scripts", root):
        if (scripts / "image_meta.py").is_file():
            if str(scripts) not in sys.path:
                sys.path.insert(0, str(scripts))
            try:
                repo = importlib.import_module("image_meta")
                vars(repo)["which"] = _find_tool
                return repo, str(scripts)
            except Exception as e:
                return None, (f"failed to import watermarks-remover from "
                              f"{scripts}: {e}")
    return None, f"no watermarks-remover image_meta.py found under {root}"


def _clean(v: Any, limit: int = 300) -> Any:
    if isinstance(v, bytes):
        if len(v) > 64:
            return f"<{len(v)} bytes>"
        try:
            enc = "utf-16-le" if v[1:2] == b"\x00" else "utf-8"
            s = v.decode(enc).rstrip("\x00")
            if s.isprintable():
                return s
        except UnicodeDecodeError:
            pass
        return v.hex()
    if isinstance(v, tuple):
        return [_clean(x, limit) for x in v]
    if hasattr(v, "numerator") and hasattr(v, "denominator"):
        try:
            number = float(v)
        except ZeroDivisionError:
            return None
        return number if math.isfinite(number) else None
    s = str(v)
    return s if len(s) <= limit else s[:limit] + "\u2026"


def _gps_to_deg(vals: Any, ref: Any) -> float | None:
    try:
        d, m, s = (float(x) for x in vals)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    deg = d + m / 60 + s / 3600
    if not math.isfinite(deg):
        return None
    return -deg if ref in ("S", "W") else deg


def _utf16(body: bytes) -> str:
    if body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return body.decode("utf-16", "replace")
    big = body[0::2].count(0) > body[1::2].count(0)
    return body.decode("utf-16-be" if big else "utf-16-le", "replace")


def _exif_text(tag: int, v: Any) -> Any:
    if tag not in EXIF_TEXT_TAGS or not isinstance(v, bytes):
        return _clean(v)
    if tag != 0x9286:
        text = _utf16(v)
    elif v.startswith(b"UNICODE"):
        text = _utf16(v[8:])
    elif v.startswith(b"JIS"):
        text = v[8:].decode("shift_jis", "replace")
    elif v.startswith((b"ASCII", b"\x00" * 8)):
        text = v[8:].decode("utf-8", "replace")
    else:
        text = v.decode("utf-8", "replace")
    return _clean(text.rstrip("\x00").strip(), TEXT_LIMIT)


def _exif_section(img: Image.Image, meta: dict[str, Any],
                  flags: list[str]) -> None:
    exif = img.getexif()
    if not exif:
        return
    out: dict[str, Any] = {}
    texts: dict[str, str] = {}
    for k, v in exif.items():
        tag = ExifTags.TAGS.get(k, f"0x{k:04x}")
        out[tag] = _exif_text(k, v)
        if isinstance(v, str):
            texts[tag] = v
    for ifd_id in (ExifTags.IFD.Exif, ExifTags.IFD.Interop):
        try:
            items = exif.get_ifd(ifd_id).items()
        except EXIF_ERRORS:
            continue
        for k, v in items:
            tag = ExifTags.TAGS.get(k, f"0x{k:04x}")
            out[tag] = ("<MakerNote present>" if tag == "MakerNote"
                        else _exif_text(k, v))
            if isinstance(v, str) and tag != "InteropIndex":
                texts[tag] = v
    try:
        gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    except EXIF_ERRORS:
        gps = {}
    if gps:
        g: dict[Any, Any] = {ExifTags.GPSTAGS.get(k, k): _clean(v)
                             for k, v in gps.items()}
        lat = _gps_to_deg(gps.get(2), gps.get(1)) if 2 in gps else None
        lon = _gps_to_deg(gps.get(4), gps.get(3)) if 4 in gps else None
        if lat is not None and lon is not None:
            g["decoded"] = {
                "lat": round(lat, 6), "lon": round(lon, 6),
                "map": f"https://maps.google.com/?q={lat:.6f},{lon:.6f}"}
            flags.append(f"GPS location embedded: {lat:.5f}, {lon:.5f}")
        meta["gps"] = g
    if (ExifTags.IFD.GPSInfo in exif and set(gps) != {0}
            and "decoded" not in meta.get("gps", {})):
        flags.append("EXIF GPS data without a readable position")
    for tag, label in SENSITIVE_EXIF.items():
        if out.get(tag) not in (None, "", " "):
            preview = " ".join(str(out[tag]).split())[:120]
            flags.append(f"EXIF {label}: {preview}")
    flags += [f"EXIF {tag}: {' '.join(v.split())[:120]}"
              for tag, v in texts.items()
              if v.strip() and tag not in SENSITIVE_EXIF]
    if "MakerNote" in out:
        flags.append("EXIF MakerNote present (vendor block; often holds "
                     "serials/internal IDs)")
    meta["exif"] = out


def _xmp_packets(data: bytes) -> Iterator[bytes]:
    missing: set[bytes] = set()
    pos = 0
    while m := XMP_PACKET_RE.search(data, pos):
        close = b"</" + m[1] + b">"
        end = -1 if close in missing else data.find(close, m.end())
        if end < 0:
            missing.add(close)
            pos = m.end()
            continue
        pos = end + len(close)
        yield data[m.start():pos]


def _xmp_values(xmp: str, key: str) -> Iterator[str]:
    item = re.compile(
        rf"""\b\w+:{key}\s*=\s*(?:"([^"]*)"|'([^']*)')"""
        rf"|<\w+:{key}(?:\s[^<>]*[^<>/])?>")
    close = re.compile(rf"</\w+:{key}>")
    closed = True
    pos = 0
    while m := item.search(xmp, pos):
        pos = m.end()
        if m.lastindex:
            yield m[m.lastindex]
        elif closed:
            end = close.search(xmp, pos)
            closed = end is not None
            if end is not None:
                yield xmp[pos:end.start()]
                pos = end.end()


def _xmp_section(img: Image.Image, data: bytes, meta: dict[str, Any],
                 flags: list[str]) -> None:
    packets = list(_xmp_packets(data))
    if packets:
        xmp = b"\n".join(packets).decode("utf-8", "replace")
    elif "XML:com.adobe.xmp" in img.info:
        xmp = str(img.info["XML:com.adobe.xmp"])
    else:
        return
    found: dict[str, list[str]] = {}
    for key in XMP_KEYS:
        for val in _xmp_values(xmp, key):
            val = re.sub(r"<[^<>]+>", " ", val)
            val = re.sub(r"\s+", " ", val).strip()
            if val:
                found.setdefault(key, []).append(val[:200])
    meta["xmp"] = {"size": len(xmp), "fields": found}
    if statement := AI_CAPTION_RE.search(xmp):
        meta["xmp"]["ai_statement"] = statement[0]
    before = len(flags)
    for k in ("DocumentID", "InstanceID", "OriginalDocumentID"):
        if k in found:
            flags.append(f"XMP {k} (tracks the file across edits): "
                         f"{found[k][0]}")
    if "DigImageGUID" in found:
        flags.append(f"XMP DigImageGUID (unique image or job ID the issuing "
                     f"service can trace): {found['DigImageGUID'][0]}")
    place = [found[k][0] for k in ("GPSLatitude", "GPSLongitude")
             if k in found]
    if place:
        flags.append(f"XMP GPS location: {' '.join(place)}")
    flags += [f"XMP {label}: {found[k][0]}"
              for k, label in XMP_LABELS.items() if k in found]
    if "CreatorTool" in found:
        flags.append(f"XMP CreatorTool: {found['CreatorTool'][0]}")
    if "History" in found:
        flags.append("XMP edit history present")
    if len(flags) == before:
        flags.append(f"XMP metadata present ({len(xmp):,} characters)")


def _iptc_section(img: Image.Image, meta: dict[str, Any],
                  flags: list[str]) -> None:
    try:
        iptc = IptcImagePlugin.getiptcinfo(img)
    except EXIF_ERRORS + (SyntaxError, IndexError):
        return
    if not iptc:
        return
    out: dict[str, Any] = {}
    for k, v in iptc.items():
        name = IPTC_NAMES.get(k, f"{k[0]}:{k[1]}")
        out[name] = ([_clean(x) for x in v] if isinstance(v, list)
                     else _clean(v))
    meta["iptc"] = out
    for n in ("By-line", "CopyrightNotice", "Credit", "Source", "City",
              "Country"):
        if n in out:
            flags.append(f"IPTC {n}: {out[n]}")


def extract_metadata(img: Image.Image,
                     data: bytes) -> tuple[dict[str, Any], list[str]]:
    meta: dict[str, Any] = {}
    flags: list[str] = []
    _exif_section(img, meta, flags)
    if img.format == "JPEG":
        app1 = data.find(b"Exif\x00\x00")
        if app1 != -1 and data.find(b"\xff\xd8\xff", app1,
                                    app1 + 65536) != -1:
            flags.append("embedded EXIF thumbnail (may show the pre-edit "
                         "image)")
            meta["exif_thumbnail"] = True
    _xmp_section(img, data, meta, flags)
    _iptc_section(img, meta, flags)
    icc = img.info.get("icc_profile")
    if icc:
        try:
            prof = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            desc = ImageCms.getProfileDescription(prof).strip()
        except (OSError, ImageCms.PyCMSError):
            desc = None
        meta["icc_profile"] = {
            "bytes": len(icc), "description": desc,
            "sha256": hashlib.sha256(icc).hexdigest()[:16]}
    text = {k: _clean(v, 2000) for k, v in img.info.items()
            if k not in INFO_SKIP}
    if text:
        meta["text_chunks"] = text
        for k in text:
            if str(k).lower() in PROMPT_KEYS or (
                    img.format == "PNG" and isinstance(text[k], str)):
                flags.append(f"text chunk '{k}': {str(text[k])[:120]}")
    if img.format == "JPEG" and b"Photoshop 3.0\x00" in data:
        meta["photoshop_irb"] = True
        flags.append("Photoshop IRB (APP13) block present")
    return meta, flags


def _jpeg_segments(data: bytes) -> tuple[list[dict[str, Any]], int]:
    segs: list[dict[str, Any]] = []
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xD9:
            break
        (length,) = struct.unpack(">H", data[i + 2:i + 4])
        payload = data[i + 4:i + 2 + length]
        name = JPEG_MARKERS.get(marker, f"0xFF{marker:02X}")
        is_app = 0xE0 <= marker <= 0xEF
        if is_app and name.startswith("0x"):
            name = f"APP{marker - 0xE0}"
        ident = (payload[:16].split(b"\x00")[0].decode("latin1", "replace")
                 if is_app else "")
        segs.append({"marker": name, "offset": i, "length": length,
                     "id": ident})
        i += 2 + length
        if marker == 0xDA:
            stop = containers.scan_end(data, i)
            if stop is None:
                break
            i = stop
    eoi = data.rfind(b"\xff\xd9")
    return segs, (eoi + 2 if eoi != -1 else n)


def _png_chunks(data: bytes) -> tuple[list[dict[str, Any]], int]:
    chunks: list[dict[str, Any]] = []
    i, n = 8, len(data)
    while i + 8 <= n:
        (length,) = struct.unpack(">I", data[i:i + 4])
        ctype = data[i + 4:i + 8].decode("latin1", "replace")
        chunks.append({"type": ctype, "offset": i, "length": length})
        i += 12 + length
        if ctype == "IEND":
            return chunks, i
    return chunks, n


def _quantization(q: dict[int, Any]) -> dict[str, Any]:
    blob = b"".join(np.array(t, dtype=">u2").tobytes()
                    for _, t in sorted(q.items()))
    luma = np.array(q.get(0, []), dtype=float)
    quality = None
    if luma.size == 64:
        scale = float(np.mean(luma / IJG_LUMA)) * 100
        quality = round(100 - scale / 2) if scale <= 100 else round(
            5000 / scale)
        quality = max(1, min(100, quality))
    return {"tables": len(q),
            "fingerprint": hashlib.sha256(blob).hexdigest()[:16],
            "estimated_quality": quality}


def analyse_structure(img: Image.Image,
                      data: bytes) -> tuple[dict[str, Any], list[str]]:
    out: dict[str, Any] = {}
    flags: list[str] = []
    end = len(data)
    if img.format == "JPEG":
        segs, end = _jpeg_segments(data)
        parsed = containers.parse_jpeg(data)
        if parsed is not None:
            end = parsed[1]
        out["segments"] = [
            f"{s['marker']}{'(' + s['id'] + ')' if s['id'] else ''}:"
            f"{s['length']}" for s in segs]
        for s in segs:
            if (s["marker"].startswith("APP") and s["marker"]
                    not in ("APP0", "APP1", "APP2", "APP14")):
                flags.append(f"JPEG {s['marker']} segment '{s['id']}' "
                             f"({s['length']} B)")
        q = getattr(img, "quantization", None)
        if q:
            out["quantization"] = _quantization(q)
    elif img.format == "PNG":
        chunks, end = _png_chunks(data)
        out["chunks"] = [f"{c['type']}:{c['length']}" for c in chunks]
        for c in chunks:
            if c["type"] not in PNG_STANDARD:
                flags.append(f"non-standard PNG chunk '{c['type']}' "
                             f"({c['length']} B)")
            if c["type"] == "tIME":
                flags.append("PNG tIME chunk (last-modified timestamp)")
    trailing = len(data) - end
    if trailing > 0 and img.format in ("JPEG", "PNG"):
        tail = data[end:end + 64]
        if tail.startswith(b"PK"):
            kind = "zip archive"
        elif tail[:2] in (b"\xff\xd8", b"\x89P"):
            kind = "another image"
        else:
            kind = "unknown data"
        out["trailing_bytes"] = trailing
        flags.append(f"{trailing} bytes appended after end-of-image "
                     f"({kind}), possible hidden payload")
    return out, flags


@functools.cache
def _load_max_dct() -> Any:
    spec = importlib.util.find_spec("imwatermark")
    if spec is None or not spec.submodule_search_locations:
        raise ImportError("imwatermark is not installed")
    path = Path(spec.submodule_search_locations[0]) / "maxDct.py"
    module_spec = importlib.util.spec_from_file_location(
        "tracewipe_imwatermark_maxdct", path)
    if module_spec is None or module_spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module.EmbedMaxDct


def _read_mark(blocks: np.ndarray, length: int) -> np.ndarray:
    return np.array([blocks[i::length].mean() * 255 > 127
                     for i in range(length)])


def _invisible_watermark(arr: np.ndarray, flags: list[str],
                         least: float = 0) -> dict[str, Any] | str:
    if not HAS_IMWATERMARK:
        return IMWATERMARK_HINT
    blocks = (arr.shape[0] // 8) * (arr.shape[1] // 8)
    if (arr.shape[0] * arr.shape[1] < MIN_WATERMARK_PIXELS
            or blocks < len(SD_V1_BITS)):
        return ("skipped (image smaller than 256 × 256 pixels, the "
                "decoder's minimum)")
    try:
        decoder = _load_max_dct()(watermarks=[], wmLen=blocks)
        read = decoder.decode(arr[:, :, ::-1].copy())
        text = np.packbits(_read_mark(read, len(SD_V1_BITS))).tobytes()
        res: dict[str, Any] = {"sd_v1": text.decode("latin1", "replace")}
        for mark in PIXEL_MARKS:
            match = float(np.mean(
                _read_mark(read, len(mark.bits)) == mark.bits))
            res[mark.key] = round(match, 3)
            if match >= max(mark.needed, least):
                how = ("decoded" if match == 1
                       else f"likely ({match:.0%} bit match)")
                flags.append(f"{mark.name} invisible watermark {how}")
        return res
    except Exception as e:
        return f"error: {e}"


def is_pixel_mark(line: str) -> bool:
    return line.startswith(tuple(f"{mark.name} invisible watermark "
                                 for mark in PIXEL_MARKS))


def eight_bit(img: Image.Image) -> Image.Image:
    if not img.mode.startswith("I;16"):
        return img
    values = np.asarray(img).astype(np.uint32)
    return Image.fromarray(((values * 255 + 32767) // 65535)
                           .astype(np.uint8))


def pixel_analysis(img: Image.Image) -> tuple[dict[str, Any], list[str]]:
    img = eight_bit(img)
    out: dict[str, Any] = {}
    flags: list[str] = []
    arr = np.asarray(img.convert("RGB"))
    out["invisible_watermark"] = _invisible_watermark(arr, flags)
    gray = img.convert("L")
    g = np.asarray(gray.resize((9, 8), Image.Resampling.LANCZOS),
                   dtype=float)
    dhash = "".join("1" if b else "0" for b in (g[:, 1:] > g[:, :-1]).ravel())
    a = np.asarray(gray.resize((8, 8), Image.Resampling.LANCZOS),
                   dtype=float)
    ahash = "".join("1" if b else "0" for b in (a > a.mean()).ravel())
    out["perceptual_hash"] = {"dhash": f"{int(dhash, 2):016x}",
                              "ahash": f"{int(ahash, 2):016x}"}
    out["pixel_sha256"] = hashlib.sha256(arr.tobytes()).hexdigest()
    return out, flags


def stealth_mark(img: Image.Image) -> bytes:
    if img.mode not in ("RGB", "RGBA"):
        return b""
    width, height = img.size
    length = len(STEALTH_MARKS[0])
    columns = min(width, -(-length * 8 // height))
    lowest = np.asarray(img.crop((0, 0, columns, height))) & 1
    planes = [lowest[..., :3].transpose(1, 0, 2)]
    if img.mode == "RGBA":
        planes.append(lowest[..., 3].T)
    return next((text for plane in planes
                 if (text := np.packbits(plane.ravel()[:length * 8])
                     .tobytes()) in STEALTH_MARKS), b"")


def _names_ai(name: str, value: Any,
              fields: set[str]) -> re.Match[str] | None:
    lower = name.lower()
    pattern = (AI_FIELD_RE if lower in fields
               else AI_CAPTION_RE if lower in CAPTION_FIELDS
               else AI_TOOL_RE)
    values = value if isinstance(value, list) else [value]
    return pattern.search("\n".join(map(str, values)))


def ai_hints(meta: dict[str, Any],
             full: dict[Any, Any] | None = None) -> list[str]:
    hints = []
    for k, v in (meta.get("text_chunks") or {}).items():
        key = str(k).lower()
        if full and isinstance(full.get(k), str):
            v = full[k]
        if (key in AI_TEXT_KEYS or _names_ai(key, v, AI_TEXT_FIELDS)
                or (key in AI_SETTINGS_KEYS
                    and AI_SETTINGS_RE.search(str(v)))):
            hints.append(f"AI generation data in '{k}' chunk")
    sources = {"EXIF": meta.get("exif") or {},
               "XMP": (meta.get("xmp") or {}).get("fields", {}),
               "IPTC": meta.get("iptc") or {}}
    for src, values in sources.items():
        matches = (_names_ai(str(k), v, AI_FIELDS)
                   for k, v in values.items())
        mm = next(filter(None, matches), None)
        name = (mm.group(0) if mm else src == "XMP"
                and (meta.get("xmp") or {}).get("ai_statement"))
        if name:
            hints.append(f"{src} names an AI generator/source: '{name}'")
    hints += [f"AI generation data in EXIF {k}"
              for k, v in sources["EXIF"].items()
              if COMFY_RE.match(str(v)) or AI_SETTINGS_RE.search(str(v))]
    hints += [f"XMP {k}: {sources['XMP'][k][0]}"
              for k in XMP_AI_FIELDS if k in sources["XMP"]]
    return hints


def _box_end(data: bytes, start: int, limit: int) -> int:
    size = int.from_bytes(data[start:start + 4], "big")
    return start + size if 8 <= size <= limit - start else 0


def _superbox(data: bytes, start: int, end: int) -> tuple[bytes, int]:
    body = _box_end(data, start + 8, end)
    if (data[start + 4:start + 8] != b"jumb" or body < start + 33
            or data[start + 12:start + 16] != b"jumd"):
        return b"", 0
    return data[start + 16:start + 32], body


def _is_c2pa_store(data: bytes) -> bool:
    end = _box_end(data, 0, len(data))
    kind, start = _superbox(data, 0, end)
    if kind != C2PA_TYPE:
        return False
    found = False
    while start < end:
        stop = _box_end(data, start, end)
        if not stop:
            return False
        found |= _superbox(data, start, stop)[0] in C2PA_MANIFESTS
        start = stop
    return found


def _jpeg_c2pa(data: bytes) -> list[bytes]:
    boxes: list[list[bytes]] = []
    latest: dict[bytes, list[bytes]] = {}
    for s in _jpeg_segments(data)[0]:
        part = data[s["offset"] + 4:s["offset"] + 2 + s["length"]]
        if s["marker"] != "APP11" or not part.startswith(b"JP"):
            continue
        box = latest.get(part[2:4])
        if box and int.from_bytes(part[4:8], "big") > len(box):
            box.append(part[16:])
        else:
            latest[part[2:4]] = [part[8:]]
            boxes.append(latest[part[2:4]])
    return [b"".join(box) for box in boxes]


def _tiff_c2pa(data: bytes) -> Iterator[bytes]:
    try:
        with Image.open(io.BytesIO(data),
                        formats=containers.IMAGE_FORMATS) as img:
            for page in range(getattr(img, "n_frames", 1)):
                img.seek(page)
                store = getattr(img, "tag_v2", {}).get(C2PA_TAG)
                if isinstance(store, bytes):
                    yield store
    except (OSError, ValueError, SyntaxError, EOFError, TypeError,
            Image.DecompressionBombError):
        return


def _c2pa_stores(data: bytes, fmt: str) -> list[bytes]:
    found: Iterable[bytes] = ()
    if fmt == "jpeg":
        found = _jpeg_c2pa(data)
    elif fmt == "tiff":
        found = _tiff_c2pa(data)
    elif fmt == "png":
        found = (data[c["offset"] + 8:c["offset"] + 8 + c["length"]]
                 for c in _png_chunks(data)[0] if c["type"] == "caBX")
    elif fmt == "webp":
        found = [containers.webp_c2pa(data)]
    elif fmt == "gif":
        found = [containers.gif_c2pa(data)]
    return [store for store in found if _is_c2pa_store(store)]


def _whole_products(finding: str, data: bytes) -> str:
    match = PRODUCT_HITS_RE.search(finding)
    if match is None:
        return finding
    try:
        with Image.open(io.BytesIO(data),
                        formats=containers.IMAGE_FORMATS) as img:
            img.load()
            text = "\n".join(v for v in img.info.values()
                             if isinstance(v, str))
    except (OSError, ValueError, SyntaxError, EOFError, TypeError,
            Image.DecompressionBombError):
        return finding
    kept = [hit for hit in match[1].split(", ")
            if re.search(rf"\b(?i:{re.escape(hit.partition('=')[2])})"
                         r"(?![a-z]{2})", text)]
    before = finding[:match.start()]
    return (f"{before}AI generator ({', '.join(kept)})" if kept
            else before.removesuffix("; "))


@contextmanager
def _plain_path(path: Path) -> Iterator[Path]:
    if os.name != "nt" or PLAIN_PATH_RE.fullmatch(str(path)):
        yield path
        return
    suffix = path.suffix if path.suffix[1:].isalnum() else ""
    with tempfile.TemporaryDirectory() as temp:
        yield Path(shutil.copyfile(path, Path(temp) / f"image{suffix}"))


def _evidence(finding: str, manifest: bool) -> tuple[str | None, bool]:
    if finding.startswith("JPEG APP11 segment"):
        return (finding, True) if manifest else (None, False)
    if finding.startswith(BYTE_SCAN):
        hits = finding.removeprefix(BYTE_SCAN).split(", ")
        kept = manifest or any(h.startswith("content") for h in hits)
        return (finding, manifest) if kept else (None, False)
    match = HITS_RE.fullmatch(finding)
    if match is None:
        mentions = bool(C2PA_FINDING_RE.search(finding))
        return finding, mentions and (
            manifest or finding.startswith(C2PATOOL_FOUND))
    names = match[2].split(", ") if match[2] else []
    if not manifest:
        names = [n for n in names if n.lower() not in WEAK_HITS]
    product = match[3] or ""
    if not names and not product:
        return None, False
    if not names:
        product = product.removeprefix("; ")
    counts = manifest or bool(product) or any(
        n.lower() not in C2PA_HITS for n in names)
    return match[1] + ", ".join(names) + product, counts


def _synthid_result(synth: dict[str, Any] | None) -> dict[str, Any]:
    if not synth or not synth.get("available"):
        return {"available": False, "error": "the scorer gave no result",
                **(synth or {})}
    marked, score = synth.get("is_watermarked"), synth.get("confidence")
    valid_score = score is None or (type(score) in (int, float)
                                    and 0 <= score <= 1)
    if (synth["available"] is not True or not valid_score
            or not isinstance(marked, bool | None)
            or (marked is None and score is None)):
        return {"available": False,
                "error": "the scorer gave a malformed result"}
    return synth | {"is_watermarked": (score >= 0.5 if marked is None
                                       else marked)}


def _provenance(path: Path, data: bytes, repo: ModuleType,
                synthid_dir: str | None,
                use_tools: bool) -> dict[str, Any]:
    with _plain_path(path) as plain:
        d = repo.inspect_image(plain, synthid_dir=synthid_dir, data=data,
                               run_synthid=bool(synthid_dir),
                               include_exiftool=use_tools).to_dict()
    synth = _synthid_result(d["synthid"]) if synthid_dir else None
    marked = bool(synth and synth.get("is_watermarked"))
    findings = []
    has_marks = False
    stores = _c2pa_stores(data, d["format"])
    manifest = bool(stores)
    has_ai = any(AI_EVIDENCE_RE.search(store.decode("latin-1"))
                 for store in stores)
    has_c2pa = manifest
    for found, confidence in zip(d["findings"], d["findings_confidence"],
                                 strict=False):
        if found.startswith("SynthID"):
            if marked or found.startswith(SYNTHID_ERROR):
                findings.append({"finding": found, "confidence": confidence})
            continue
        kept, counts = _evidence(_whole_products(found, data), manifest)
        if kept is None:
            continue
        if not counts and C2PA_FINDING_RE.search(kept):
            confidence = "informational"
        findings.append({"finding": kept, "confidence": confidence})
        has_marks |= counts
        has_ai |= counts and bool(AI_EVIDENCE_RE.search(kept))
        has_c2pa |= kept.startswith(C2PATOOL_FOUND)
    prov: dict[str, Any] = {
        "format": d["format"], "has_c2pa": has_c2pa,
        "has_ai_metadata": d["has_ai_metadata"] and has_ai,
        "has_provenance_marks": d["has_ai_metadata"] and has_marks,
        "findings": findings, "synthid": synth, "notes": d["notes"],
        "tools": {k: v.get("available") for k, v in d["tools"].items()},
    }
    et = d["tools"].get("exiftool") or {}
    if et.get("interesting_lines"):
        prov["exiftool_lines"] = et["interesting_lines"]
    ct = d["tools"].get("c2patool") or {}
    if (ct.get("available") and not ct.get("ok", True)
            and d["format"] != "bmp"):
        prov["c2patool_error"] = ct.get("error") or "no usable answer"
    tools = ("c2patool", "exiftool") if use_tools else ("c2patool",)
    if blocked := [t for t in tools if _is_blocked(shutil.which(t))]:
        prov["blocked_tools"] = blocked
    return prov


def _later_metadata(img: Image.Image,
                    frames: int) -> tuple[list[str], list[str]]:
    flags: list[str] = []
    hints: list[str] = []
    for index in range(1, frames):
        meta: dict[str, Any] = {}
        found: list[str] = []
        img.seek(index)
        _exif_section(img, meta, found)
        flags += [f"{f} (page {index + 1})" for f in found]
        hints += [f"{h} (page {index + 1})" for h in ai_hints(meta)]
    return flags, hints


def _later_watermarks(img: Image.Image, frames: int,
                      pixels: dict[str, Any]) -> list[str]:
    flags: list[str] = []
    checked, left = 1, MAX_LATER_PIXELS
    for index in range(1, frames):
        try:
            img.seek(index)
            left -= max(img.size[0] * img.size[1], MIN_WATERMARK_PIXELS)
            if left < 0:
                break
            result = _invisible_watermark(
                np.asarray(eight_bit(img).convert("RGB")), flags,
                LATER_MATCH)
        except (OSError, ValueError, SyntaxError, EOFError, TypeError,
                Image.DecompressionBombError):
            break
        if isinstance(result, str) and result.startswith("error: "):
            pixels["invisible_watermark"] = result
            break
        checked += 1
        if flags:
            break
    if not flags:
        pixels["watermark_frames_checked"] = checked
    return [f"{f} (frame {checked})" for f in flags]


def analyse(path: Path, repo: ModuleType | None, synthid_dir: str | None,
            use_tools: bool) -> dict[str, Any]:
    data = path.read_bytes()
    rep: dict[str, Any] = {"path": str(path), "bytes": len(data),
                           "file_sha256": hashlib.sha256(data).hexdigest()}
    try:
        containers.check_pages(data)
    except ValueError as e:
        return rep | {"provenance": None, "error": str(e)}
    rep["provenance"] = (_provenance(path, data, repo, synthid_dir,
                                     use_tools) if repo else None)
    try:
        img = Image.open(io.BytesIO(data),
                         formats=containers.IMAGE_FORMATS)
        pixels = img.size[0] * img.size[1]
        if pixels > MAX_FRAME_PIXELS:
            raise ValueError(f"image is too large ({pixels:,} pixels; "
                             f"limit {MAX_FRAME_PIXELS:,})")
        img.load()
        frames = getattr(img, "n_frames", 1)
    except Image.UnidentifiedImageError:
        rep["error"] = ("not a supported image. Use tracewipe-scan for "
                        "documents and text.")
        return rep
    except (OSError, ValueError, SyntaxError, EOFError, TypeError,
            Image.DecompressionBombError) as e:
        rep["error"] = f"cannot decode image: {e}"
        return rep
    rep["image"] = {"format": img.format, "mode": img.mode,
                    "size": list(img.size),
                    "frames": frames}
    rep["metadata"], meta_flags = extract_metadata(img, data)
    rep["structure"], struct_flags = analyse_structure(img, data)
    rep["pixels"], pixel_flags = pixel_analysis(img)
    flags = meta_flags + struct_flags + pixel_flags
    rep["privacy_flags"] = flags
    rep["ai_hints"] = ai_hints(rep["metadata"], img.info)
    if mark := stealth_mark(img):
        rep["ai_hints"].append(f"AI prompt hidden in the lowest bits of the "
                               f"pixels ({mark.decode()})")
    decoded = isinstance(rep["pixels"]["invisible_watermark"], dict)
    pages = img.format == "TIFF"
    if (frames > 1 and HAS_IMWATERMARK and (decoded or pages)
            and not any("invisible watermark" in f for f in pixel_flags)):
        flags += _later_watermarks(img, frames, rep["pixels"])
    if frames > 1 and pages:
        later_flags, later_hints = _later_metadata(img, frames)
        flags += later_flags
        rep["ai_hints"] += later_hints
    prov = rep["provenance"] or {}
    if prov and rep["ai_hints"]:
        prov["has_ai_metadata"] = True
    synth = prov.get("synthid") or {}
    ai_pixel = (any("invisible watermark" in x for x in flags)
                or bool(rep["ai_hints"]))
    rep["verdict"] = {
        "ai_provenance_marks": bool(
            prov.get("has_c2pa") or prov.get("has_provenance_marks")
            or synth.get("is_watermarked") or ai_pixel),
        "identifying_metadata": bool(flags),
    }
    rep["unchecked"] = unchecked_layers(rep)
    return rep


def provenance_findings(p: dict[str, Any]) -> list[tuple[str, str]]:
    return [(f["confidence"], f["finding"]) for f in p["findings"]
            if not f["finding"].startswith(SYNTHID_ERROR)]


def verdicts(rep: dict[str, Any]) -> tuple[str, str]:
    v = rep["verdict"]
    ai = ("found" if v["ai_provenance_marks"]
          else "not fully checked" if unchecked_layers(rep)
          else "none found")
    return ai, "found" if v["identifying_metadata"] else "none found"


def _print_provenance(p: dict[str, Any] | None) -> None:
    emit("\n[1] Provenance (watermarks-remover)")
    if p is None:
        emit("  skipped: watermarks-remover not loaded")
        return
    emit(f"  C2PA manifest: {_yes_no(p['has_c2pa'])}   "
         f"AI metadata: {_yes_no(p['has_ai_metadata'])}")
    for confidence, finding in provenance_findings(p):
        emit(f"  - [{confidence}] {finding}")
    for line in p.get("exiftool_lines", [])[:15]:
        emit(f"    exiftool: {line}")
    s = p.get("synthid")
    if s and s.get("available"):
        emit(f"  {_synthid_line(s)}")
    else:
        emit(f"  SynthID: {SYNTHID_FAILED if s else SYNTHID_OFF}")
    missing = [k for k, ok in p["tools"].items() if not ok]
    if missing:
        emit(f"  (optional tools not installed: {', '.join(missing)})")


def _synthid_line(synth: dict[str, Any]) -> str:
    marked, score = synth["is_watermarked"], synth.get("confidence")
    if score is None:
        return f"SynthID watermarked: {marked}"
    return f"SynthID confidence {score:.3f} (watermarked: {marked})"


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


def print_report(rep: dict[str, Any]) -> None:
    emit("\u2550" * 72)
    emit(f"{rep['path']}  ({rep['bytes']:,} bytes)")
    if "error" in rep:
        emit(f"  error: {rep['error']}")
        return
    im = rep["image"]
    frames = f", {im['frames']} frames" if im["frames"] > 1 else ""
    emit(f"  {im['format']} {im['mode']} "
         f"{im['size'][0]}\u00d7{im['size'][1]}{frames}")
    emit(f"  SHA-256 {rep['file_sha256']}")
    ai, ident = verdicts(rep)
    emit(f"\n  AI or provenance marks: {ai}")
    emit(f"  Identifying metadata:   {ident}")
    for line in unchecked_layers(rep):
        emit(f"  not checked: {line}")
    _print_provenance(rep["provenance"])
    for h in rep.get("ai_hints", []):
        emit(f"  - [extra] {h}")
    emit("\n[2-4] Metadata, structure and pixel findings")
    for f in rep["privacy_flags"]:
        emit(f"  - {f}")
    if not rep["privacy_flags"]:
        emit("  none")
    s = rep["structure"]
    if "quantization" in s:
        qq = s["quantization"]
        emit(f"\n  JPEG encoder fingerprint {qq['fingerprint']}  "
             f"estimated quality {qq['estimated_quality']}")
    if "segments" in s:
        emit(f"  segments: {' '.join(s['segments'])}")
    if "chunks" in s:
        emit(f"  chunks:   {' '.join(s['chunks'])}")
    px = rep["pixels"]
    if isinstance(px.get("invisible_watermark"), str):
        emit(f"  invisible-watermark: {px['invisible_watermark']}")
    emit(f"\n[5] Identity  dHash {px['perceptual_hash']['dhash']}  "
         f"aHash {px['perceptual_hash']['ahash']}")
    emit("\n  (Use --json for the full EXIF, XMP, IPTC and ICC data.)")


def _not_run(rep: dict[str, Any]) -> list[str]:
    p = rep["provenance"]
    lines = []
    if p is not None:
        if not p.get("synthid"):
            lines.append(f"SynthID: {SYNTHID_OFF}")
        lines += [f"{tool}: not installed or turned off"
                  for tool, ok in p["tools"].items() if not ok]
    decoder = rep["pixels"].get("invisible_watermark")
    if isinstance(decoder, str) and not decoder.startswith("error: "):
        lines.append(f"Stable Diffusion watermark: {decoder}")
    return lines


def _provenance_facts(rep: dict[str, Any]) -> list[str]:
    p = rep["provenance"] or {"findings": []}
    lines = ["C2PA manifest"] if p.get("has_c2pa") else []
    lines += [f"[{confidence}] {finding}"
              for confidence, finding in provenance_findings(p)
              if not NOTHING_FOUND.search(finding)]
    lines += [f"exiftool: {x}" for x in p.get("exiftool_lines", [])[:15]]
    synth = p.get("synthid")
    if synth and synth.get("available"):
        lines.append(_synthid_line(synth))
    return lines + rep["ai_hints"]


def _structure_facts(rep: dict[str, Any]) -> list[str]:
    s = rep["structure"]
    lines = []
    if "quantization" in s:
        qq = s["quantization"]
        lines.append(f"JPEG encoder fingerprint {qq['fingerprint']}, "
                     f"estimated quality {qq['estimated_quality']}")
    for key in ("segments", "chunks"):
        if key in s:
            lines.append(f"{key}: {' '.join(s[key])}")
    return lines


def show_report(screen: terminal.Screen, rep: dict[str, Any]) -> None:
    if "error" in rep:
        screen.results([terminal.Row("error", rep["path"], "",
                                     [rep["error"]])])
        screen.line()
        return
    ai, ident = verdicts(rep)
    state = ("findings" if "found" in (ai, ident)
             else "partial" if unchecked_layers(rep) else "none")
    im = rep["image"]
    frames = f", {im['frames']} frames" if im["frames"] > 1 else ""
    screen.results([terminal.Row(
        state, rep["path"],
        f"{im['format']} {im['mode']}, {im['size'][0]} \u00d7 "
        f"{im['size'][1]}{frames}, {rep['bytes']:,} B")])
    screen.line()
    hashes = rep["pixels"]["perceptual_hash"]
    none = ["nothing found"]
    screen.facts([
        ("AI or provenance marks", [ai]),
        ("Identifying metadata", [ident]),
        ("Provenance", _provenance_facts(rep) or (
            [ai] if rep["provenance"] is None else none)),
        ("Metadata and pixels", rep["privacy_flags"] or none),
        ("Structure", _structure_facts(rep)),
        ("Identity", [f"SHA-256 {rep['file_sha256']}",
                      f"dHash {hashes['dhash']}  aHash {hashes['ahash']}"]),
        ("Not checked", unchecked_layers(rep)),
        ("Not run", _not_run(rep))])
    screen.line()


def unchecked_layers(rep: dict[str, Any]) -> list[str]:
    unchecked = []
    if rep["provenance"] is None:
        unchecked.append("C2PA and AI provenance (watermarks-remover could "
                         "not be loaded)")
    elif "c2patool_error" in rep["provenance"]:
        unchecked.append(f"C2PA check with c2patool "
                         f"({rep['provenance']['c2patool_error']})")
    unchecked += [f"{tool} {BATCH_SKIPPED}" for tool in
                  (rep["provenance"] or {}).get("blocked_tools", [])]
    synth = (rep["provenance"] or {}).get("synthid")
    if synth and not synth["available"]:
        unchecked.append(f"SynthID {SYNTHID_FAILED}")
    decoder = rep["pixels"].get("invisible_watermark")
    if isinstance(decoder, str) and decoder.startswith("error: "):
        unchecked.append(f"Stable Diffusion watermark check failed "
                         f"({decoder.removeprefix('error: ')})")
    frames = rep["image"]["frames"]
    checked = rep["pixels"].get("watermark_frames_checked", frames)
    if checked < frames and not (isinstance(decoder, str)
                                 and decoder.startswith("error: ")):
        unchecked.append(f"Stable Diffusion watermark check covered "
                         f"{checked:,} of {frames:,} frames")
    return unchecked


def options() -> argparse.Namespace:
    ap = terminal.Parser(
        prog="tracewipe-detect",
        description="Detect metadata, provenance marks and fingerprints "
                    "in images.",
        epilog="Exit code: 0 means no AI or provenance marks were found, "
               "1 means marks were found, 2 means an input could not be "
               "fully inspected. Code 0 does not mean the image has no "
               "personal metadata. Check the report or the JSON 'verdict' "
               "field.")
    ap.add_argument("paths", nargs="+", type=Path, metavar="IMAGE",
                    help="image files to inspect")
    ap.add_argument("--json", action="store_true",
                    help="print the full report as JSON")
    ap.add_argument("--synthid-dir", metavar="PATH",
                    help="reverse-SynthID installation for pixel SynthID "
                         "scoring, also needs --repo")
    ap.add_argument("--no-tools", action="store_true",
                    help="do not run ExifTool")
    ap.add_common()
    return ap.parse_args()


def inspect_one(path: Path, args: argparse.Namespace,
                process_worker: Worker) -> dict[str, Any]:
    if not path.is_file():
        return {"path": str(path), "bytes": 0, "error": "not a file"}
    try:
        with tempfile.TemporaryDirectory() as temp:
            return process_worker.ask(
                "detect", Path(temp), path=str(path),
                synthid_dir=args.synthid_dir, tools=not args.no_tools)
    except Exception as e:
        return {"path": str(path), "bytes": 0, "error": str(e)}


def inspect_all(args: argparse.Namespace, process_worker: Worker,
                screen: terminal.Screen | None) -> list[dict[str, Any]]:
    if screen is None:
        return [inspect_one(p, args, process_worker) for p in args.paths]
    reports = []
    with screen.progress("Inspecting", len(args.paths)) as step:
        for path in args.paths:
            step(path.name)
            reports.append(inspect_one(path, args, process_worker))
    return reports


@terminal.interruptible
def main() -> int:
    use_utf8_stdout()
    args = options()
    repo, info = load_repo(args.repo)
    if repo is None:
        terminal.warn(f"{info}. Continuing without the C2PA and AI "
                      f"provenance checks.")
    screen = None if args.json else terminal.open_screen()
    if screen:
        screen.title("detect")
    process_worker = Worker(args.repo)
    try:
        reports = inspect_all(args, process_worker, screen)
    finally:
        process_worker.close()
    if args.json:
        payload = reports if len(reports) > 1 else reports[0]
        print(json.dumps(payload, indent=2, default=str))
    for rep in [] if args.json else reports:
        if rep.get("error") == "not a file":
            terminal.fail(f"not a file: {rep['path']}")
        elif screen:
            show_report(screen, rep)
        else:
            print_report(rep)
    if any("error" in r or unchecked_layers(r) for r in reports):
        return 2
    return int(any(r["verdict"]["ai_provenance_marks"] for r in reports))


if __name__ == "__main__":
    raise SystemExit(main())
