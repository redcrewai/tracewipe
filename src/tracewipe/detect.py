import argparse
import codecs
import functools
import hashlib
import importlib
import importlib.util
import io
import json
import os
import re
import struct
import sys
import tempfile
from collections.abc import Iterator
from math import erf, sqrt
from pathlib import Path
from types import ModuleType
from typing import Any, TextIO
import numpy as np
from PIL import ExifTags, Image, ImageCms, IptcImagePlugin
from tracewipe import __version__, containers
from tracewipe.worker import Worker

MAX_FRAME_PIXELS = 100_000_000
Image.MAX_IMAGE_PIXELS = MAX_FRAME_PIXELS

VENDOR_DIR = (Path(__file__).resolve().parent / "_vendor"
              / "watermarks_remover")
EXIF_ERRORS = (KeyError, ValueError, OSError, TypeError, struct.error)
HAS_IMWATERMARK = all(importlib.util.find_spec(m) is not None
                      for m in ("imwatermark", "cv2", "pywt"))
IMWATERMARK_HINT = ("skipped (optional decoder not installed, see "
                    "Optional components in Getting started)")
NO_DECODER_NOTE = ("Not run: the Stable Diffusion watermark check. Its "
                   "optional decoder is not installed.")
MIN_WATERMARK_PIXELS = 256 * 256
SD_V1_BITS = 136
SDXL_LENGTH = 48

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
    "DigImageGUID",
)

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
SDXL_BITS = [int(b) for b in
             bin(0b101100111110110010010000011110111011000110011110)[2:]]

AI_TEXT_KEYS = ("parameters", "prompt", "workflow", "sd-metadata",
                "invokeai_metadata", "dream", "generation_data",
                "negative_prompt", "comfy")
AI_TOOL_RE = re.compile(
    r"stable.?diffusion|sdxl|sd_xl|midjourney|dall.?e|firefly|imagen|"
    r"gemini|chatgpt|openai|flux|comfyui|automatic1111|invokeai|novelai|"
    r"leonardo|ideogram|runway|kling|grok|trainedAlgorithmicMedia|"
    r"compositeWithTrainedAlgorithmicMedia|sd\.?next|Negative prompt:|"
    r"Steps: \d+,[^\n]{0,200}?Sampler:", re.I)
EXIF_TEXT_TAGS = {0x9286, 0x9C9B, 0x9C9C, 0x9C9D, 0x9C9E, 0x9C9F}
TEXT_LIMIT = 2000
XMP_PACKET_RE = re.compile(rb"<(x:xmpmeta|rdf:RDF)")
UNSAFE_OUTPUT_RE = re.compile(
    "[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]")


def use_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


def printable(text: str) -> str:
    return UNSAFE_OUTPUT_RE.sub(
        lambda m: (f"\\x{ord(m[0]):02x}" if m[0] < "\u0100"
                   else f"\\u{ord(m[0]):04x}"), text)


def emit(text: str = "", file: TextIO | None = None) -> None:
    body = text.lstrip("\n")
    print("\n" * (len(text) - len(body)) + printable(body), file=file,
          flush=True)


def load_repo(repo_arg: str | None) -> tuple[ModuleType | None, str]:
    requested = repo_arg or os.environ.get("WATERMARKS_REMOVER_DIR")
    root = Path(requested) if requested else VENDOR_DIR
    for scripts in (root / "service" / "scripts", root):
        if (scripts / "image_meta.py").is_file():
            if str(scripts) not in sys.path:
                sys.path.insert(0, str(scripts))
            try:
                return importlib.import_module("image_meta"), str(scripts)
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
            return float(v)
        except ZeroDivisionError:
            return None
    s = str(v)
    return s if len(s) <= limit else s[:limit] + "\u2026"


def _gps_to_deg(vals: Any, ref: Any) -> float | None:
    try:
        d, m, s = (float(x) for x in vals)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    deg = d + m / 60 + s / 3600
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
    for k, v in exif.items():
        out[ExifTags.TAGS.get(k, f"0x{k:04x}")] = _exif_text(k, v)
    for ifd_id in (ExifTags.IFD.Exif, ExifTags.IFD.Interop):
        try:
            items = exif.get_ifd(ifd_id).items()
        except EXIF_ERRORS:
            continue
        for k, v in items:
            tag = ExifTags.TAGS.get(k, f"0x{k:04x}")
            out[tag] = ("<MakerNote present>" if tag == "MakerNote"
                        else _exif_text(k, v))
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
    for tag, label in SENSITIVE_EXIF.items():
        if out.get(tag) not in (None, "", " "):
            preview = " ".join(str(out[tag]).split())[:120]
            flags.append(f"EXIF {label}: {preview}")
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
    for k in ("DocumentID", "InstanceID", "OriginalDocumentID"):
        if k in found:
            flags.append(f"XMP {k} (tracks the file across edits): "
                         f"{found[k][0]}")
    if "DigImageGUID" in found:
        flags.append(f"XMP DigImageGUID (unique image or job ID the issuing "
                     f"service can trace): {found['DigImageGUID'][0]}")
    if "CreatorTool" in found:
        flags.append(f"XMP CreatorTool: {found['CreatorTool'][0]}")
    if "History" in found:
        flags.append("XMP edit history present")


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
            if str(k).lower() in PROMPT_KEYS:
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


def _invisible_watermark(arr: np.ndarray,
                         flags: list[str]) -> dict[str, Any] | str:
    if not HAS_IMWATERMARK:
        return IMWATERMARK_HINT
    if arr.shape[0] * arr.shape[1] < MIN_WATERMARK_PIXELS:
        return ("skipped (image smaller than 256 × 256 pixels, the "
                "decoder's minimum)")
    try:
        embed = _load_max_dct()
        bgr = arr[:, :, ::-1].copy()
        bits = embed(watermarks=[], wmLen=SD_V1_BITS).decode(bgr)
        msg = np.packbits(bits).tobytes()
        res: dict[str, Any] = {"sd_v1": msg.decode("latin1", "replace")}
        if msg.startswith(b"StableDiffusionV1") or b"SDV2" in msg[:4]:
            flags.append(f"Stable Diffusion invisible watermark decoded: "
                         f"{msg[:17]!r}")
        bits = list(embed(watermarks=[], wmLen=SDXL_LENGTH).decode(bgr))
        match = sum(int(a) == b
                    for a, b in zip(bits, SDXL_BITS, strict=False)) / 48
        res["sdxl_bit_match"] = round(match, 3)
        if match >= 0.9:
            flags.append(f"SDXL invisible watermark likely ({match:.0%} "
                         f"bit match)")
        return res
    except Exception as e:
        return f"error: {e}"


def _lsb_stats(arr: np.ndarray) -> dict[str, dict[str, float]]:
    chans: dict[str, dict[str, float]] = {}
    for ci, cname in enumerate("RGB"):
        c = arr[:, :, ci].ravel()
        hist = np.bincount(c, minlength=256).astype(float)
        even, odd = hist[0::2], hist[1::2]
        exp = (even + odd) / 2
        mask = exp > 5
        chi = float(np.sum((even[mask] - exp[mask]) ** 2 / exp[mask]))
        dof = int(mask.sum()) - 1
        if dof > 0:
            z = (((chi / dof) ** (1 / 3) - (1 - 2 / (9 * dof)))
                 / sqrt(2 / (9 * dof)))
            p_embed = 1 - 0.5 * (1 + erf(z / sqrt(2)))
        else:
            p_embed = 0.0
        chans[cname] = {"lsb_ones_ratio": round(float(np.mean(c & 1)), 4),
                        "chi2_embed_prob": round(p_embed, 3)}
    return chans


def pixel_analysis(img: Image.Image) -> tuple[dict[str, Any], list[str]]:
    out: dict[str, Any] = {}
    flags: list[str] = []
    arr = np.asarray(img.convert("RGB"))
    out["invisible_watermark"] = _invisible_watermark(arr, flags)
    out["lsb"] = _lsb_stats(arr)
    if (img.format != "JPEG" and all(
            v["chi2_embed_prob"] > 0.99 for v in out["lsb"].values())):
        out["lsb_note"] = ("LSB pairs are balanced, consistent with LSB "
                           "steganography (weak heuristic: "
                           "grainy/noisy photos trigger it too)")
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


def ai_hints(meta: dict[str, Any]) -> list[str]:
    hints = []
    for k, v in (meta.get("text_chunks") or {}).items():
        if str(k).lower() in AI_TEXT_KEYS or AI_TOOL_RE.search(str(v)):
            hints.append(f"AI generation data in '{k}' chunk")
    for src in ("exif", "xmp"):
        blob = json.dumps(meta.get(src) or {}, default=str)
        mm = AI_TOOL_RE.search(blob)
        if mm:
            hints.append(f"{src.upper()} names an AI generator/source: "
                         f"'{mm.group(0)}'")
    return hints


def _provenance(path: Path, data: bytes, repo: ModuleType,
                synthid_dir: str | None,
                use_tools: bool) -> dict[str, Any]:
    d = repo.inspect_image(path, synthid_dir=synthid_dir, data=data,
                           run_synthid=bool(synthid_dir),
                           include_exiftool=use_tools).to_dict()
    prov: dict[str, Any] = {
        "format": d["format"], "has_c2pa": d["has_c2pa"],
        "has_ai_metadata": d["has_ai_metadata"],
        "findings": [{"finding": f, "confidence": c}
                     for f, c in zip(d["findings"],
                                     d["findings_confidence"],
                                     strict=False)],
        "synthid": d["synthid"], "notes": d["notes"],
        "tools": {k: v.get("available") for k, v in d["tools"].items()},
    }
    et = d["tools"].get("exiftool") or {}
    if et.get("interesting_lines"):
        prov["exiftool_lines"] = et["interesting_lines"]
    return prov


def analyse(path: Path, repo: ModuleType | None, synthid_dir: str | None,
            use_tools: bool) -> dict[str, Any]:
    data = path.read_bytes()
    rep: dict[str, Any] = {"path": str(path), "bytes": len(data),
                           "file_sha256": hashlib.sha256(data).hexdigest()}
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
    rep["ai_hints"] = ai_hints(rep["metadata"])
    prov = rep["provenance"] or {}
    synth = prov.get("synthid") or {}
    ai_pixel = (any("invisible watermark" in x for x in flags)
                or bool(rep["ai_hints"]))
    rep["verdict"] = {
        "ai_provenance_marks": bool(
            prov.get("has_c2pa") or prov.get("has_ai_metadata")
            or synth.get("is_watermarked") or ai_pixel),
        "identifying_metadata": bool(flags),
    }
    return rep


def _print_provenance(p: dict[str, Any] | None) -> None:
    emit("\n[1] Provenance (watermarks-remover)")
    if p is None:
        emit("  skipped: watermarks-remover not loaded")
        return
    emit(f"  C2PA manifest: {_yes_no(p['has_c2pa'])}   "
         f"AI metadata: {_yes_no(p['has_ai_metadata'])}")
    for f in p["findings"]:
        emit(f"  - [{f['confidence']}] {f['finding']}")
    for line in p.get("exiftool_lines", [])[:15]:
        emit(f"    exiftool: {line}")
    s = p.get("synthid")
    if s and s.get("available"):
        emit(f"  SynthID confidence {s.get('confidence', 0):.3f} "
             f"(watermarked: {s.get('is_watermarked')})")
    else:
        emit("  SynthID: not scored (pass --synthid-dir to enable)")
    missing = [k for k, ok in p["tools"].items() if not ok]
    if missing:
        emit(f"  (optional tools not installed: {', '.join(missing)})")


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
    v = rep["verdict"]
    ai = "found" if v["ai_provenance_marks"] else "none found"
    ident = "found" if v["identifying_metadata"] else "none found"
    emit(f"\n  AI or provenance marks: {ai}")
    emit(f"  Identifying metadata:   {ident}")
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
    if px.get("lsb_note"):
        emit(f"  LSB (low confidence): {px['lsb_note']}")
    emit(f"\n[5] Identity  dHash {px['perceptual_hash']['dhash']}  "
         f"aHash {px['perceptual_hash']['ahash']}")
    emit("\n  (Use --json for the full EXIF, XMP, IPTC and ICC data.)")


def unchecked_layers(rep: dict[str, Any]) -> list[str]:
    unchecked = []
    if rep["provenance"] is None:
        unchecked.append("C2PA and AI provenance (watermarks-remover could "
                         "not be loaded)")
    decoder = rep["pixels"].get("invisible_watermark")
    if isinstance(decoder, str) and decoder.startswith("error: "):
        unchecked.append(f"Stable Diffusion watermark check failed "
                         f"({decoder.removeprefix('error: ')})")
    return unchecked


def main() -> int:
    use_utf8_stdout()
    ap = argparse.ArgumentParser(
        prog="tracewipe-detect",
        description="Detect metadata, provenance marks and fingerprints "
                    "in images.",
        epilog="Exit status: 0 means no AI or provenance marks were found, "
               "1 means marks were found, 2 means an input could not be "
               "inspected. Status 0 does not mean the image has no personal "
               "metadata. Check the report or the JSON 'verdict' field.")
    ap.add_argument("paths", nargs="+", type=Path,
                    help="image files to inspect")
    ap.add_argument("--json", action="store_true",
                    help="print the full report as JSON")
    ap.add_argument("--repo",
                    help="use a watermarks-remover installation instead of "
                         "the bundled copy")
    ap.add_argument("--synthid-dir",
                    help="reverse-SynthID installation for pixel SynthID "
                         "scoring")
    ap.add_argument("--no-tools", action="store_true",
                    help="do not run ExifTool")
    ap.add_argument("--version", action="version",
                    version=f"%(prog)s {__version__}")
    args = ap.parse_args()
    repo, info = load_repo(args.repo)
    if repo is None:
        emit(f"warning: {info}", file=sys.stderr)
        emit("(continuing without the provenance layer)", file=sys.stderr)
    reports: list[dict[str, Any]] = []
    marked = False
    failed = False
    process_worker = Worker(args.repo)
    for path in args.paths:
        if not path.is_file():
            emit(f"not a file: {path}", file=sys.stderr)
            failed = True
            continue
        try:
            with tempfile.TemporaryDirectory() as temp:
                rep = process_worker.ask(
                    "detect", Path(temp), path=str(path),
                    synthid_dir=args.synthid_dir, tools=not args.no_tools)
        except Exception as e:
            rep = {"path": str(path), "bytes": 0, "error": str(e)}
        reports.append(rep)
        failed |= "error" in rep
        marked |= bool(rep.get("verdict", {}).get("ai_provenance_marks"))
    process_worker.close()
    if args.json and reports:
        payload = reports if len(reports) > 1 else reports[0]
        print(json.dumps(payload, indent=2, default=str))
    else:
        for r in reports:
            print_report(r)
    if failed:
        return 2
    return 1 if marked else 0


if __name__ == "__main__":
    raise SystemExit(main())
