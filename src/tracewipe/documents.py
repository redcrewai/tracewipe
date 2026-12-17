import codecs
import functools
import io
import posixpath
import re
import tempfile
import unicodedata
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from xml.etree import ElementTree
from lxml import etree
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.errors import LimitReachedError, PdfReadError, PyPdfError
from pypdf.generic import (ArrayObject, ByteStringObject, DictionaryObject,
                           IndirectObject, NameObject, StreamObject,
                           TextStringObject)
from tracewipe import clean_image, containers, detect

MAX_ZIP_ENTRIES = 10_000
MAX_ZIP_BYTES = 512 * 1024 * 1024
OFFICE_ERRORS = (zipfile.BadZipFile, zlib.error, LookupError)
PDF_ERRORS = (PyPdfError, RecursionError, KeyError, TypeError)
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
ANONYMOUS = {"Author", "A", "", "None"}

LINE_BREAKS = {"\u2028", "\u2029", "\u0085"}
HANGUL_FILLERS = {"\u115f", "\u1160", "\u3164", "\uffa0"}
EMOJI_EXTRA = {0x00A9, 0x00AE, 0x203C, 0x2049, 0x3030, 0x303D, 0x3297,
               0x3299}
KEYCAP_BASES = set("#*0123456789")
CONFUSABLES = {
    "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p",
    "\u0441": "c", "\u0443": "y", "\u0445": "x", "\u0456": "i",
    "\u0458": "j", "\u0455": "s", "\u0501": "d", "\u051b": "q",
    "\u051d": "w", "\u0410": "A", "\u0412": "B", "\u0415": "E",
    "\u041a": "K", "\u041c": "M", "\u041d": "H", "\u041e": "O",
    "\u0420": "P", "\u0421": "C", "\u0422": "T", "\u0425": "X",
    "\u04ae": "Y", "\u0406": "I", "\u0408": "J", "\u0405": "S",
    "\u0391": "A", "\u0392": "B", "\u0395": "E", "\u0396": "Z",
    "\u0397": "H", "\u0399": "I", "\u039a": "K", "\u039c": "M",
    "\u039d": "N", "\u039f": "O", "\u03a1": "P", "\u03a4": "T",
    "\u03a7": "X", "\u03a5": "Y", "\u03bf": "o", "\u03bd": "v",
}

CORE_EMPTY = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
    b'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/'
    b'package/2006/metadata/core-properties" '
    b'xmlns:dc="http://purl.org/dc/elements/1.1/" '
    b'xmlns:dcterms="http://purl.org/dc/terms/" '
    b'xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
    b'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"/>'
)
CUSTOM_EMPTY = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
    b'<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/'
    b'2006/custom-properties" xmlns:vt="http://schemas.openxmlformats.org/'
    b'officeDocument/2006/docPropsVTypes"/>'
)
NS_W = {"http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "http://purl.oclc.org/ooxml/wordprocessingml/main"}
NS_SS = {"http://schemas.openxmlformats.org/spreadsheetml/2006/main",
         "http://purl.oclc.org/ooxml/spreadsheetml/main"}
DEFAULT_ROLES = {"docprops/core.xml": "core", "docprops/app.xml": "app",
                 "docprops/custom.xml": "custom"}
REL_ROLES = {"/metadata/core-properties": "core",
             "/extended-properties": "app", "/custom-properties": "custom",
             "/extendedProperties": "app", "/customProperties": "custom"}
TYPE_ROLES = {
    "application/vnd.openxmlformats-package.core-properties+xml": "core",
    "application/vnd.openxmlformats-officedocument.extended-properties+xml":
        "app",
    "application/vnd.openxmlformats-officedocument.custom-properties+xml":
        "custom",
}
REBUILD_FAILED = "could not rebuild embedded image"
LABEL_PREFIX = "MSIP_Label_"
LABEL_PART = "docmetadata/labelinfo.xml"
SIGNATURE_DIR = "_xmlsignatures/"
SIGNATURE_NOTE = ("digital signatures were removed, so the cleaned "
                  "copy is not signed")
PARSE_FAILED = "could not parse"
APP_FIELDS = {"Company", "Manager", "Template", "TotalTime", "Application",
              "AppVersion", "HyperlinkBase"}
IDENTITY_ATTRS = {"author": "Author", "initials": "A", "userId": "",
                  "providerId": "None", "userName": "Author"}
PERSON_ELEMENTS = {"person", "author", "cmAuthor", "userInfo"}
IDENTITY_LABELS = {"author": "Comment or revision author",
                   "name": "Comment or revision author",
                   "displayName": "Comment or revision author",
                   "userName": "Comment or revision author",
                   "initials": "Author initials", "userId": "Account ID",
                   "providerId": "Account provider"}
REVISION_TIME_ELEMENTS = {"header", "userInfo"}
REVISION_TIME = "1980-01-01T00:00:00Z"
PERSON_NAME_ATTRS = {"name": "Author", "displayName": "Author"}
COMMENT_ELEMENTS = {"threadedComment", "cm"}
COMMENT_DATE_ATTRS = {"dT", "dt", "created"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".jpe", ".gif", ".bmp", ".tif",
             ".tiff", ".webp"}
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/bmp",
               "image/tiff", "image/webp"}
XML_TYPES = {"application/xml", "text/xml"}
OTHER_MEDIA_EXT = {".emf", ".wmf", ".svg", ".wdp", ".jxr", ".hdp", ".heic",
                   ".heif", ".avif", ".ico", ".pict", ".pct", ".eps",
                   ".emz", ".wmz"}
MIN_VALUE_LENGTH = 3
LISTED_ITEMS = 4
NON_MARKUP_ANNOTS = {"/Widget", "/Link"}
INFO_KEYS = {"/Author", "/Creator", "/Producer", "/CreationDate",
             "/ModDate", "/Title", "/Subject", "/Keywords", "/Trapped"}
INFO_IDENTITY_KEYS = {"/Author", "/Creator", "/Producer"}
ANNOT_DATES = ("/M", "/CreationDate")
CONTENT_KEYS = {"/Contents", "/RC"}
TRAILER_ROOTS = ("/Root", "/Info", "/Encrypt")
SIG_TYPES = {"/Sig", "/DocTimeStamp"}
SIG_KEYS = {"/Name", "/Reason", "/Location", "/ContactInfo"}
SIG_ROOT_KEYS = ("/Perms", "/DSS")
XMP_SNIFF_LIMIT = 4 * 1024 * 1024
XMP_MARKERS = ("<x:xmpmeta", "<?xpacket", "<rdf:RDF")
XMP_KEY_RE = re.compile(r"\b\w+:(" + "|".join(detect.XMP_KEYS) + r")\b")
XMP_ID_RE = re.compile(r"(?:uuid|xmp\.did|xmp\.iid):[0-9A-Za-z-]+")
XMP_TOOL_RE = re.compile(
    r"CreatorTool(?:>|=\s*[\"'])\s*([^<\"']+)")
XMP_CREATOR_RE = re.compile(r"<dc:creator>(.*?)</dc:creator>", re.S)
XMP_LI_RE = re.compile(r"<rdf:li[^>]*>([^<]+)</rdf:li>")


def _is_emoji(ch: str) -> bool:
    cp = ord(ch)
    cat = unicodedata.category(ch)
    return (0x1F000 <= cp <= 0x1FAFF or cat == "So"
            or (0x2000 <= cp <= 0x2BFF and cat.startswith("S"))
            or cp in EMOJI_EXTRA)


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return 0x3400 <= cp <= 0x9FFF or 0x20000 <= cp <= 0x3FFFF


def _is_vs(ch: str) -> bool:
    cp = ord(ch)
    return 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF


def _is_joined_letter(ch: str) -> bool:
    return (bool(ch) and ord(ch) >= 0x0590 and ch not in HANGUL_FILLERS
            and ord(ch) != 0x034F and not _is_vs(ch)
            and unicodedata.category(ch)[0] in "LM")


def _skipped_ahead(ch: str) -> bool:
    if ch in "\t\n\r" or ch in LINE_BREAKS or ch in ("\u200c", "\u200d"):
        return False
    return (unicodedata.category(ch) in ("Cf", "Cc") or _is_vs(ch)
            or ch in HANGUL_FILLERS or ord(ch) == 0x034F)


def _next_kept(text: str) -> list[str]:
    ahead = [""] * len(text)
    following = ""
    for k in range(len(text) - 1, -1, -1):
        ahead[k] = following
        if not _skipped_ahead(text[k]):
            following = text[k]
    return ahead


def _keeps_joiner(ch: str, prev: str, nxt: str) -> bool:
    if prev and nxt and (prev == "\ufe0f" or _is_emoji(prev)):
        return ch == "\u200d" and _is_emoji(nxt)
    return _is_joined_letter(prev) and _is_joined_letter(nxt)


def _classify(ch: str, prev: str, nxt: str,
              homoglyph: bool) -> tuple[str, str]:
    cp = ord(ch)
    if homoglyph:
        return "replaced", CONFUSABLES[ch]
    if ch in "\t\n\r":
        return "keep", ch
    if ch in LINE_BREAKS:
        return "replaced", "\n"
    cat = unicodedata.category(ch)
    if cat == "Zs" and ch != " ":
        return "replaced", " "
    if ch in ("\u200c", "\u200d"):
        if _keeps_joiner(ch, prev, nxt):
            return "keep", ch
        return "removed", ""
    if 0xFE00 <= cp <= 0xFE0F:
        if ch == "\ufe0f" and prev in KEYCAP_BASES and nxt == "⃣":
            return "keep", ch
        if prev and not _is_vs(prev) and (_is_emoji(prev) or _is_cjk(prev)):
            return "keep", ch
        return "removed", ""
    if 0xE0100 <= cp <= 0xE01EF:
        if prev and not _is_vs(prev) and _is_cjk(prev):
            return "keep", ch
        return "removed", ""
    if cat in ("Cf", "Cc") or ch in HANGUL_FILLERS or cp == 0x034F:
        return "removed", ""
    return "keep", ch


def _homoglyph_positions(text: str) -> set[int]:
    hits: set[int] = set()
    for m in re.finditer(r"[^\W\d_]+", text):
        word = m.group(0)
        if not any(c.isascii() for c in word):
            continue
        hits.update(m.start() + i for i, c in enumerate(word)
                    if c in CONFUSABLES)
    return hits


def _char_name(ch: str) -> str:
    return unicodedata.name(ch, "") or f"CONTROL U+{ord(ch):04X}"


def _scan(text: str, homoglyphs: set[int]
          ) -> tuple[str, list[dict[str, str]], list[int]]:
    out: list[str] = []
    origin: list[int] = []
    segments: list[dict[str, str]] = []
    buf: list[str] = []
    ahead = _next_kept(text)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "\U0001F3F4":
            j = i + 1
            while j < n and 0xE0020 <= ord(text[j]) <= 0xE007E:
                j += 1
            if j < n and text[j] == "\U000E007F" and 2 <= j - i - 1 <= 6:
                out.append(text[i:j + 1])
                origin.extend(range(i, j + 1))
                buf.append(text[i:j + 1])
                i = j + 1
                continue
        prev = out[-1][-1] if out and out[-1] else ""
        action, repl = _classify(ch, prev, ahead[i], i in homoglyphs)
        if action == "keep":
            out.append(ch)
            origin.append(i)
            buf.append(ch)
        else:
            if buf:
                segments.append({"text": "".join(buf)})
                buf = []
            segments.append({"code": f"U+{ord(ch):04X}",
                             "name": _char_name(ch), "action": action,
                             "char": ch, "to": repl})
            if repl:
                out.append(repl)
                origin.extend([i] * len(repl))
        i += 1
    if buf:
        segments.append({"text": "".join(buf)})
    return "".join(out), segments, origin


def scan_text(text: str) -> tuple[str, list[dict[str, str]]]:
    visible, _, origin = _scan(text, set())
    homoglyphs = {origin[p] for p in _homoglyph_positions(visible)}
    cleaned, segments, _ = _scan(text, homoglyphs)
    return cleaned, segments


def text_findings(segments: list[dict[str, str]]) -> list[str]:
    counts = Counter((s["name"], s["code"], s["action"])
                     for s in segments if "code" in s)
    lines = []
    for (name, code, action), count in counts.most_common():
        if action == "removed":
            verb = "hidden character"
        elif name.startswith(("CYRILLIC", "GREEK")):
            verb = "look-alike"
        else:
            verb = "non-standard character"
        lines.append(f"{count} \u00d7 {verb} {name} ({code})")
    return lines


@dataclass
class Inspection:
    findings: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    values: set[str] = field(default_factory=set)


def decode_text(data: bytes) -> tuple[str, str]:
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", "replace"), "UTF-8 with BOM"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace"), "UTF-16"
    try:
        return data.decode("utf-8"), "UTF-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace"), "Windows-1252"


def _split(tag: str) -> tuple[str | None, str]:
    if tag.startswith("{"):
        ns, _, local = tag[1:].partition("}")
        return ns, local
    return None, tag


def _listing(items: list[str]) -> str:
    shown = "; ".join(items[:LISTED_ITEMS])
    extra = len(items) - LISTED_ITEMS
    return f"{shown} (+{extra} more)" if extra > 0 else shown


def _reported_as(problem: str, errors: tuple[type[Exception], ...]
                 ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def wrap(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        def checked(*args: Any) -> Any:
            try:
                return func(*args)
            except errors as e:
                raise ValueError(f"{problem}: {e}") from e
        return checked
    return wrap


def _open_office(data: bytes) -> zipfile.ZipFile:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ValueError("damaged Office file (invalid ZIP)") from e
    infos = zf.infolist()
    if (len(infos) > MAX_ZIP_ENTRIES
            or sum(i.file_size for i in infos) > MAX_ZIP_BYTES):
        raise ValueError("Office file expands to an unsafe size")
    if "[Content_Types].xml" not in zf.namelist():
        raise ValueError("ZIP archive is not an Office document")
    if any(i.flag_bits & 0x1 for i in infos):
        raise ValueError("encrypted ZIP entries are not supported")
    return zf


def office_label(data: bytes) -> str:
    names = _open_office(data).namelist()
    for prefix, label in (("word/", "Word document"),
                          ("xl/", "Excel workbook"),
                          ("ppt/", "PowerPoint presentation")):
        if any(n.startswith(prefix) for n in names):
            return label
    return "Office document"


def _package_roles(zf: zipfile.ZipFile) -> dict[str, str]:
    roles = dict(DEFAULT_ROLES)
    rels_name = next((n for n in zf.namelist()
                      if n.lower() == "_rels/.rels"), None)
    if rels_name is None:
        return roles
    try:
        rels = ElementTree.fromstring(zf.read(rels_name))
    except ElementTree.ParseError:
        return roles
    for rel in rels:
        rtype = rel.get("Type", "")
        target = posixpath.normpath(rel.get("Target", "").lstrip("/"))
        for suffix, role in REL_ROLES.items():
            if rtype.endswith(suffix) and target not in ("", "."):
                roles[target.lower()] = role
    return roles


def _content_types(zf: zipfile.ZipFile) -> dict[str, str]:
    try:
        root = ElementTree.fromstring(zf.read("[Content_Types].xml"))
    except ElementTree.ParseError:
        return {}
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for el in root:
        _, local = _split(el.tag)
        ctype = el.get("ContentType", "").lower()
        if local == "Default":
            defaults[el.get("Extension", "").lower()] = ctype
        elif local == "Override":
            overrides[el.get("PartName", "").lstrip("/").lower()] = ctype
    return {name: overrides.get(name.lower())
            or defaults.get(PurePosixPath(name).suffix[1:].lower(), "")
            for name in zf.namelist()}


def _is_image(data: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = (im.format or "").lower()
    except (OSError, ValueError, SyntaxError, EOFError,
            Image.DecompressionBombError):
        return False
    return fmt in clean_image.EXT or fmt == "mpo"


def _part_kind(name: str, role: str | None, ctype: str,
               data: bytes) -> str:
    lower = name.lower()
    suffix = PurePosixPath(lower).suffix
    if role or ctype in TYPE_ROLES:
        return role or TYPE_ROLES[ctype]
    if suffix in IMAGE_EXT or ctype in IMAGE_TYPES or _is_image(data):
        return "image"
    if suffix in OTHER_MEDIA_EXT or ctype.startswith("image/"):
        return "other-image"
    if (lower.endswith((".xml", ".rels")) or ctype in XML_TYPES
            or ctype.endswith("+xml")):
        return "xml"
    if "/embeddings/" in lower:
        return "embedding"
    if lower.endswith("vbaproject.bin"):
        return "macros"
    return "binary"


def _custom_data_parts(zf: zipfile.ZipFile) -> set[str]:
    parts: set[str] = set()
    for name in zf.namelist():
        if not name.lower().endswith(".rels"):
            continue
        try:
            rels = ElementTree.fromstring(zf.read(name))
        except ElementTree.ParseError:
            continue
        folder = posixpath.dirname(posixpath.dirname(name))
        for rel in rels:
            if (rel.get("Type", "").endswith("/customXml")
                    and rel.get("TargetMode") != "External"):
                target = rel.get("Target", "")
                path = (target if target.startswith("/")
                        else posixpath.join(folder, target))
                parts.add(posixpath.normpath(path).lstrip("/").lower())
    return parts


def _is_custom_data(name: str, kind: str, linked: set[str]) -> bool:
    lower = name.lower()
    return kind == "xml" and (lower in linked or (
        lower.startswith("customxml/item") and "props" not in lower))


def _is_identity(el_local: str, attr_local: str) -> bool:
    return attr_local in IDENTITY_ATTRS or (
        el_local in PERSON_ELEMENTS and attr_local in PERSON_NAME_ATTRS)


def _inspect_props(role: str, root: ElementTree.Element,
                   result: Inspection) -> None:
    for child in root:
        _, local = _split(child.tag)
        value = " ".join("".join(child.itertext()).split())
        if role == "core" and value:
            result.findings.append(f"Document property {local}: "
                                   f"{value[:120]}")
            result.values.add(value)
        elif role == "app" and local in APP_FIELDS and value:
            result.findings.append(f"Application property {local}: "
                                   f"{value[:120]}")
            result.values.add(value)
        elif role == "custom":
            name = child.get("name", "")
            if name.startswith(LABEL_PREFIX):
                result.findings.append(f"Sensitivity label property {name} "
                                       f"(retained)")
                continue
            result.findings.append(f"Custom property: {name}")
            result.values |= {v for v in (name, value) if v}


def _inspect_xml(name: str, part: bytes, role: str, result: Inspection,
                 counts: Counter[str],
                 people: set[tuple[str, str]]) -> None:
    try:
        root = ElementTree.fromstring(part)
    except ElementTree.ParseError:
        result.unchecked.append(f"XML part {name} could not be parsed")
        return
    if role in ("core", "app", "custom"):
        _inspect_props(role, root, result)
        return
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        ns, local = _split(el.tag)
        text = (el.text or "").strip()
        if local == "rsids" and ns in NS_W:
            counts["rsid"] += 1
        if local == "author" and ns in NS_SS and text not in ANONYMOUS:
            people.add((IDENTITY_LABELS["author"], text))
        for key, value in el.attrib.items():
            ans, alocal = _split(key)
            if _is_identity(local, alocal):
                label = IDENTITY_LABELS.get(alocal)
                if label and value not in ANONYMOUS:
                    people.add((label, value))
            elif alocal.startswith("rsid") and ans in NS_W:
                counts["rsid"] += 1
            elif (alocal == "date" and ans in NS_W) or alocal == "dateUtc":
                counts["revision dates"] += 1
            elif (alocal == "dateTime" and local in REVISION_TIME_ELEMENTS
                    and value != REVISION_TIME):
                counts["revision dates"] += 1
            elif alocal in COMMENT_DATE_ATTRS and local in COMMENT_ELEMENTS:
                counts["comment dates"] += 1


def _decodes(data: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(data)) as im:
            animated = (im.format or "").lower() in ("gif", "webp")
            frames = getattr(im, "n_frames", 1) if animated else 1
            clean_image.check_limits(im, frames)
            for frame in range(frames):
                im.seek(frame)
                im.load()
    except (OSError, ValueError, SyntaxError, EOFError,
            Image.DecompressionBombError):
        return False
    return True


def _inspect_image(name: str, part: bytes, result: Inspection) -> None:
    found = containers.residuals(part)
    if found is None:
        result.unchecked.append(f"Embedded image {name} (structure not "
                                f"recognized; not verified)")
        return
    if found:
        result.findings.append(f"Embedded image {name}: "
                               f"{_listing(found)}")
    if not _decodes(part):
        result.unchecked.append(f"Embedded image {name} (could not be "
                                f"decoded within the size limits; not "
                                f"verified)")


@_reported_as("damaged Office file", OFFICE_ERRORS)
def inspect_office(data: bytes) -> Inspection:
    zf = _open_office(data)
    roles = _package_roles(zf)
    ctypes = _content_types(zf)
    linked = _custom_data_parts(zf)
    result = Inspection()
    counts: Counter[str] = Counter()
    people: set[tuple[str, str]] = set()
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename
        lower = name.lower()
        if lower.startswith(SIGNATURE_DIR):
            result.findings.append(f"Digital signature part {name}")
            continue
        part = zf.read(info)
        kind = _part_kind(name, roles.get(lower), ctypes.get(name, ""), part)
        custom_data = _is_custom_data(name, kind, linked)
        if kind in ("xml", "core", "app", "custom"):
            if not custom_data:
                _inspect_xml(name, part, kind, result, counts, people)
        elif kind == "image":
            _inspect_image(name, part, result)
        elif kind == "other-image":
            fmt = PurePosixPath(name).suffix[1:].upper()
            result.unchecked.append(f"Embedded {fmt} image {name} (format "
                                    f"not supported; not cleaned)")
        elif kind == "embedding":
            result.unchecked.append(f"Embedded object {name} (not "
                                    f"inspected)")
        elif kind == "macros":
            result.unchecked.append(f"Macro project {name} (not inspected)")
        elif (kind == "binary" and name != "[Content_Types].xml"
                and "printersettings" not in name.lower()):
            result.unchecked.append(f"Unrecognized part {name} (not "
                                    f"inspected)")
        if lower == LABEL_PART:
            result.findings.append(f"Sensitivity label part {name} "
                                   f"(retained; names the label and the "
                                   f"organization)")
        if "printersettings" in lower:
            result.findings.append(f"Printer settings part {name} "
                                   f"(retained; may hold printer or user "
                                   f"names)")
        if custom_data:
            result.findings.append(f"Custom XML data part {name} "
                                   f"(retained)")
    if counts["rsid"]:
        result.findings.append(f"{counts['rsid']} Word revision-session "
                               f"IDs (rsid)")
    if counts["revision dates"]:
        result.findings.append(f"{counts['revision dates']} revision and "
                               f"comment dates")
    if counts["comment dates"]:
        result.findings.append(f"{counts['comment dates']} comment dates "
                               f"(retained)")
    result.findings += [f"{label}: {value}"
                        for label, value in sorted(people)]
    result.values |= {value for _, value in people}
    stamps = [i.date_time for i in zf.infolist()
              if i.date_time != ZIP_EPOCH]
    if stamps:
        y, mo, d, h, mi, _ = max(stamps)
        result.findings.append(f"ZIP entry timestamps (latest "
                               f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d})")
    if zf.comment:
        result.findings.append("ZIP archive comment")
    return result


def rebuild_image_bytes(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as im:
        fmt = (im.format or "").lower()
    fmt = "jpeg" if fmt == "mpo" else fmt
    if fmt not in clean_image.EXT:
        return data
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / ("in" + clean_image.EXT[fmt])
        dst = Path(td) / ("out" + clean_image.EXT[fmt])
        src.write_bytes(data)
        clean_image.rebuild(src, dst, fmt, 95)
        return dst.read_bytes()


def lossless_jpeg(data: bytes) -> bytes | None:
    stripped = containers.strip_jpeg(data)
    if stripped is None:
        return None
    try:
        with Image.open(io.BytesIO(data)) as im:
            orientation = im.getexif().get(0x0112, 1)
    except (OSError, ValueError, SyntaxError, EOFError,
            Image.DecompressionBombError):
        return None
    return stripped if orientation in (0, 1) else None


def _clean_xml(data: bytes, role: str) -> bytes:
    parser = etree.XMLParser(resolve_entities=False, no_network=True,
                             huge_tree=False)
    root = etree.fromstring(data, parser)
    tree = root.getroottree()
    changed = False
    drop = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        ns, local = _split(el.tag)
        if ((local == "rsids" and ns in NS_W)
                or (role == "app" and local in APP_FIELDS)):
            drop.append(el)
            continue
        if (local == "author" and ns in NS_SS and len(el) == 0
                and (el.text or "").strip() not in ANONYMOUS):
            el.text = "Author"
            changed = True
        for key in list(el.attrib):
            ans, alocal = _split(key)
            if alocal in IDENTITY_ATTRS:
                new = IDENTITY_ATTRS[alocal]
            elif local in PERSON_ELEMENTS and alocal in PERSON_NAME_ATTRS:
                new = PERSON_NAME_ATTRS[alocal]
            elif alocal == "dateTime" and local in REVISION_TIME_ELEMENTS:
                new = REVISION_TIME
            elif ((alocal.startswith("rsid") and ans in NS_W)
                    or (alocal == "date" and ans in NS_W)
                    or alocal == "dateUtc"):
                del el.attrib[key]
                changed = True
                continue
            else:
                continue
            if el.attrib[key] != new:
                el.attrib[key] = new
                changed = True
    for el in drop:
        el.getparent().remove(el)
        changed = True
    if not changed:
        return data
    return etree.tostring(tree, xml_declaration=True, encoding="UTF-8",
                          standalone=tree.docinfo.standalone)


def _clean_custom(data: bytes) -> bytes:
    parser = etree.XMLParser(resolve_entities=False, no_network=True,
                             huge_tree=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        return CUSTOM_EMPTY
    others = [el for el in root if not isinstance(el.tag, str)
              or not el.get("name", "").startswith(LABEL_PREFIX)]
    if len(others) == len(root):
        return CUSTOM_EMPTY
    for el in others:
        root.remove(el)
    return etree.tostring(root.getroottree(), xml_declaration=True,
                          encoding="UTF-8", standalone=True)


def _drop_signature_refs(data: bytes) -> bytes:
    parser = etree.XMLParser(resolve_entities=False, no_network=True,
                             huge_tree=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        return data
    drop = [el for el in root if isinstance(el.tag, str) and any(
        el.get(key, "").lstrip("/").lower().startswith(SIGNATURE_DIR)
        for key in ("Target", "PartName"))]
    if not drop:
        return data
    for el in drop:
        root.remove(el)
    tree = root.getroottree()
    return etree.tostring(tree, xml_declaration=True, encoding="UTF-8",
                          standalone=tree.docinfo.standalone)


def _clean_part(name: str, kind: str, data: bytes, linked: set[str],
                notes: list[str]) -> bytes:
    if _is_custom_data(name, kind, linked) or name.lower() == LABEL_PART:
        return data
    if kind == "core":
        return CORE_EMPTY
    if kind == "custom":
        return _clean_custom(data)
    if kind in ("xml", "app"):
        try:
            return _clean_xml(data, kind)
        except etree.XMLSyntaxError as e:
            notes.append(f"{PARSE_FAILED} {name}: {e}")
            return data
    if kind == "image":
        stripped = lossless_jpeg(data)
        if stripped is not None:
            return stripped
        try:
            return rebuild_image_bytes(data)
        except (OSError, ValueError, SyntaxError, EOFError,
                Image.DecompressionBombError) as e:
            notes.append(f"{REBUILD_FAILED} {name}: {e}")
    return data


@_reported_as("damaged Office file", OFFICE_ERRORS)
def clean_office(data: bytes) -> tuple[bytes, list[str]]:
    zf = _open_office(data)
    roles = _package_roles(zf)
    ctypes = _content_types(zf)
    linked = _custom_data_parts(zf)
    notes: list[str] = []
    signed = False
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename
            lower = name.lower()
            if lower.startswith(SIGNATURE_DIR):
                signed = True
                continue
            data = zf.read(info)
            kind = _part_kind(name, roles.get(lower), ctypes.get(name, ""),
                              data)
            part = _clean_part(name, kind, data, linked, notes)
            if lower in ("_rels/.rels", "[content_types].xml"):
                part = _drop_signature_refs(part)
            entry = zipfile.ZipInfo(info.filename, ZIP_EPOCH)
            entry.compress_type = zipfile.ZIP_DEFLATED
            dst.writestr(entry, part)
    if signed:
        notes.append(SIGNATURE_NOTE)
    return out.getvalue(), notes


def _targets(values: set[str]) -> set[str]:
    return {v for v in values if len(v) >= MIN_VALUE_LENGTH
            and v not in ANONYMOUS}


@_reported_as("damaged Office file", OFFICE_ERRORS)
def office_value_residuals(data: bytes, values: set[str]) -> list[str]:
    targets = _targets(values)
    if not targets:
        return []
    zf = _open_office(data)
    roles = _package_roles(zf)
    ctypes = _content_types(zf)
    found = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        part = zf.read(info)
        kind = _part_kind(info.filename, roles.get(info.filename.lower()),
                          ctypes.get(info.filename, ""), part)
        root = None
        if kind in ("xml", "core", "app", "custom"):
            try:
                root = ElementTree.fromstring(part)
            except ElementTree.ParseError:
                root = None
        if root is not None:
            hay = {v.strip() for el in root.iter()
                   for v in el.attrib.values()}
            if kind != "xml":
                hay |= {(el.text or "").strip() for el in root.iter()}
            hits = targets & hay
        else:
            hits = {v for v in targets if v.encode("utf-8") in part
                    or v.encode("utf-16-le") in part}
        found += [f"Identity value '{v}' still present in {info.filename}"
                  for v in sorted(hits)]
    return found


def _pdf_reader(data: bytes) -> PdfReader:
    try:
        reader = PdfReader(io.BytesIO(data))
        encrypted = reader.is_encrypted
        _ = len(reader.pages)
    except (PdfReadError, ValueError, KeyError, TypeError) as e:
        raise ValueError(f"damaged or unsupported PDF: {e}") from e
    if encrypted:
        raise ValueError("password-protected PDFs are not supported")
    return reader


def _pdf_objects(reader: PdfReader
                 ) -> Iterator[tuple[tuple[int, int], Any]]:
    refs = {(idnum, gen) for gen, table in reader.xref.items()
            for idnum in table}
    refs |= {(idnum, 0) for idnum in reader.xref_objStm}
    for idnum, gen in sorted(refs):
        try:
            obj = reader.get_object(IndirectObject(idnum, gen, reader))
        except (PdfReadError, ValueError, KeyError, TypeError,
                AttributeError):
            continue
        if obj is not None:
            yield (idnum, gen), obj


def _walk(root: Any) -> Iterator[DictionaryObject]:
    seen: set[tuple[int, int]] = set()
    stack = [root]
    while stack:
        obj = stack.pop()
        if isinstance(obj, IndirectObject):
            key = (obj.idnum, obj.generation)
            if key in seen:
                continue
            seen.add(key)
            obj = obj.get_object()
        if isinstance(obj, DictionaryObject):
            yield obj
            stack.extend(obj.values())
        elif isinstance(obj, ArrayObject):
            stack.extend(obj)


def _nested(root: Any) -> Iterator[DictionaryObject]:
    stack = [root]
    while stack:
        obj = stack.pop()
        if isinstance(obj, DictionaryObject):
            yield obj
            stack.extend(obj.values())
        elif isinstance(obj, ArrayObject):
            stack.extend(obj)


def _reachable(roots: list[Any]) -> set[tuple[int, int]]:
    seen: set[tuple[int, int]] = set()
    stack = list(roots)
    while stack:
        obj = stack.pop()
        if isinstance(obj, IndirectObject):
            key = (obj.idnum, obj.generation)
            if key in seen:
                continue
            seen.add(key)
            obj = obj.get_object()
        if isinstance(obj, DictionaryObject):
            stack.extend(obj.values())
        elif isinstance(obj, ArrayObject):
            stack.extend(obj)
    return seen


def _drop_unreachable(writer: PdfWriter) -> None:
    keep = {idnum for idnum, _ in
            _reachable([writer.root_object.indirect_reference])}
    for index, obj in enumerate(writer._objects):
        if obj is not None and index + 1 not in keep:
            writer._objects[index] = None


def _resolved(value: Any) -> Any:
    return value.get_object() if isinstance(value, IndirectObject) else value


def _value(obj: DictionaryObject, key: str, default: Any = None) -> Any:
    return _resolved(obj.get(key, default))


def _is_structural(obj: Any) -> bool:
    return isinstance(obj, DictionaryObject) and (
        _value(obj, "/Type") in ("/ObjStm", "/XRef") or "/Linearized" in obj)


def _filters(obj: DictionaryObject) -> list[str]:
    filt = _value(obj, "/Filter")
    if filt is None:
        return []
    if isinstance(filt, ArrayObject):
        return [str(_resolved(f)) for f in filt]
    return [str(filt)]


def _jpeg_data(obj: Any) -> bytes | None:
    filters = _filters(obj)
    if filters == ["/DCTDecode"]:
        return StreamObject.get_data(obj)
    if not filters or filters[-1] != "/DCTDecode" or (
            "/DCTDecode" in filters[:-1]):
        return None
    try:
        return obj.get_data()
    except Exception:
        return None


def _set_plain_jpeg(obj: Any, jpeg: bytes) -> None:
    parms = _value(obj, "/DecodeParms")
    if isinstance(parms, ArrayObject):
        last = parms[-1].get_object() if parms else None
        if isinstance(last, DictionaryObject):
            obj[NameObject("/DecodeParms")] = last
        else:
            obj.pop("/DecodeParms", None)
    obj[NameObject("/Filter")] = NameObject("/DCTDecode")
    obj.pop("/DL", None)
    StreamObject.set_data(obj, jpeg)


def _is_annot(obj: DictionaryObject) -> bool:
    return _value(obj, "/Type") == "/Annot" or "/Rect" in obj


def _is_markup_annot(obj: DictionaryObject) -> bool:
    subtype = _value(obj, "/Subtype")
    if subtype is None:
        return _value(obj, "/Type") == "/Annot"
    return _is_annot(obj) and subtype not in NON_MARKUP_ANNOTS


def _is_info_dict(obj: DictionaryObject) -> bool:
    keys = set(obj.keys())
    return ("/Type" not in keys and "/Parent" not in keys
            and "/Rect" not in keys and bool(keys & INFO_IDENTITY_KEYS))


def _info_items(obj: DictionaryObject, keys: set[str]) -> list[str]:
    return [f"{k[1:]}: {' '.join(str(obj[k]).split())[:80]}"
            for k in sorted(keys) if str(obj[k]).strip()]


def _stream_text(obj: Any) -> str:
    try:
        raw = obj.get_data()
    except (PdfReadError, LimitReachedError, ValueError, TypeError,
            NotImplementedError):
        raw = StreamObject.get_data(obj)
    return raw.decode("utf-8", "replace")


def _xmp_values(text: str) -> set[str]:
    values = set(XMP_ID_RE.findall(text))
    values |= {v.strip() for v in XMP_TOOL_RE.findall(text) if v.strip()}
    for block in XMP_CREATOR_RE.findall(text):
        values |= {v.strip() for v in XMP_LI_RE.findall(block) if v.strip()}
    return values


def _metadata_targets(objects: list[tuple[tuple[int, int], Any]]
                      ) -> set[tuple[int, int]]:
    refs = set()
    for _, obj in objects:
        if isinstance(obj, DictionaryObject):
            ref = obj.raw_get("/Metadata") if "/Metadata" in obj else None
            if isinstance(ref, IndirectObject):
                refs.add((ref.idnum, ref.generation))
    return refs


def _is_xmp_stream(ref: tuple[int, int], obj: Any,
                   targets: set[tuple[int, int]]) -> bool:
    if not isinstance(obj, StreamObject):
        return False
    if (_value(obj, "/Type") == "/Metadata"
            or _value(obj, "/Subtype") == "/XML" or ref in targets):
        return True
    if _value(obj, "/Subtype") == "/Image":
        return False
    if len(StreamObject.get_data(obj)) > XMP_SNIFF_LIMIT:
        return False
    sample = _stream_text(obj)
    return any(marker in sample for marker in XMP_MARKERS)


def _inspect_pdf_object(ref: tuple[int, int], obj: Any, result: Inspection,
                        counts: Counter[str],
                        xmp_targets: set[tuple[int, int]]) -> None:
    idnum = ref[0]
    if _is_xmp_stream(ref, obj, xmp_targets):
        text = _stream_text(obj)
        keys = sorted(set(XMP_KEY_RE.findall(text)))
        detail = f": {', '.join(keys)}" if keys else ""
        result.findings.append(f"XMP metadata stream (object {idnum})"
                               f"{detail}")
        result.values |= _xmp_values(text)
    elif "/Metadata" in obj:
        counts["metadata references"] += 1
    if "/PieceInfo" in obj:
        result.findings.append(f"Application private data (/PieceInfo) in "
                               f"object {idnum}")
    if "/LastModified" in obj:
        counts["last modified"] += 1
    if _is_info_dict(obj):
        items = _info_items(obj, INFO_KEYS & set(obj.keys()))
        if items:
            result.findings.append(f"Document information (object {idnum})"
                                   f": {'; '.join(items)}")
        result.values |= {str(obj[k]).strip()
                          for k in INFO_IDENTITY_KEYS & set(obj.keys())}
    if (_value(obj, "/Type") in SIG_TYPES
            or ("/ByteRange" in obj and "/Contents" in obj)):
        items = _info_items(obj, SIG_KEYS & set(obj.keys()))
        detail = f": {'; '.join(items)}" if items else ""
        result.findings.append(f"Digital signature (object {idnum})"
                               f"{detail}")
        result.values |= {str(obj[k]).strip()
                          for k in SIG_KEYS & set(obj.keys())}
    if _is_markup_annot(obj):
        author = str(_value(obj, "/T", "")).strip()
        if author and author not in ANONYMOUS:
            result.values.add(author)
            counts[f"author:{author}"] += 1
    if _is_annot(obj):
        counts["annotation dates"] += sum(k in obj for k in ANNOT_DATES)
    filters =_filters(obj) if isinstance(obj, StreamObject) else []
    if "/JPXDecode" in filters:
        result.unchecked.append(f"Embedded JPEG 2000 image (object {idnum}) "
                                f"not inspected")
    elif "/DCTDecode" in filters:
        jpeg = _jpeg_data(obj)
        found = None if jpeg is None else containers.jpeg_residuals(jpeg)
        if found is None:
            chain = " ".join(filters)
            result.unchecked.append(f"Embedded JPEG (object {idnum}, filters "
                                    f"{chain}) could not be decoded")
        elif found:
            result.findings.append(f"Embedded JPEG (object {idnum}): "
                                   f"{_listing(found)}")


def _has_attachments(root: DictionaryObject) -> bool:
    return any("/EF" in obj or _value(obj, "/Type") == "/EmbeddedFile"
               for obj in _walk(root))


def _noun(n: int, word: str) -> str:
    return word if n == 1 else f"{word}s"


def _count(n: int, word: str) -> str:
    return f"{n} {_noun(n, word)}"


@_reported_as("damaged or unsupported PDF", PDF_ERRORS)
def inspect_pdf(data: bytes) -> Inspection:
    reader = _pdf_reader(data)
    result = Inspection()
    counts: Counter[str] = Counter()
    objects = list(_pdf_objects(reader))
    xmp_targets = _metadata_targets(objects)
    for ref, obj in objects:
        for item in _nested(obj):
            _inspect_pdf_object(ref, item, result, counts, xmp_targets)
    info = reader.trailer["/Info"] if "/Info" in reader.trailer else None
    if isinstance(info, DictionaryObject):
        keys = set(info.keys())
        items = _info_items(info, keys - INFO_KEYS if _is_info_dict(info)
                            else keys)
        if items:
            result.findings.append(f"Document information: "
                                   f"{'; '.join(items)}")
        result.values |= {str(info[k]).strip() for k in keys - INFO_KEYS}
    roots =[reader.trailer.raw_get(key) for key in TRAILER_ROOTS
             if key in reader.trailer]
    reachable = _reachable(roots)
    orphans = [ref[0] for ref, obj in objects
               if ref not in reachable and not _is_structural(obj)]
    if orphans:
        listed = ", ".join(str(i) for i in orphans[:LISTED_ITEMS])
        more = f" and {len(orphans) - LISTED_ITEMS} more" if (
            len(orphans) > LISTED_ITEMS) else ""
        result.findings.append(f"{_count(len(orphans), 'unreferenced object')}"
                               f" that can hold removed data "
                               f"({_noun(len(orphans), 'object')} {listed}"
                               f"{more})")
    ids = _value(reader.trailer, "/ID")
    if ids:
        first = _resolved(ids[0])
        raw = (bytes(first) if isinstance(first, bytes)
               else first.get_original_bytes())
        result.findings.append(f"File identifier /ID: {raw.hex()[:32]}")
    for key, count in sorted(counts.items()):
        if key.startswith("author:"):
            result.findings.append(f"Annotation author: {key[7:]} "
                                   f"({count})")
    if counts["annotation dates"]:
        result.findings.append(f"{counts['annotation dates']} annotation "
                               f"dates")
    if counts["last modified"]:
        result.findings.append(f"{_count(counts['last modified'], 'object')}"
                               f" with a last-modified timestamp")
    if counts["metadata references"]:
        result.findings.append(
            f"{_count(counts['metadata references'], 'object')} "
            f"referencing XMP metadata")
    if "/DSS" in reader.root_object:
        result.findings.append("Document security store (signature "
                               "certificates)")
    if _has_attachments(reader.root_object):
        result.unchecked.append("Embedded file attachments (not inspected)")
    return result


@_reported_as("damaged or unsupported PDF", PDF_ERRORS)
def clean_pdf(data: bytes) -> tuple[bytes, list[str]]:
    reader = _pdf_reader(data)
    writer = PdfWriter(clone_from=reader)
    writer.metadata = None
    writer.xmp_metadata = None
    writer._ID = None
    notes: list[str] = []
    root = writer.root_object
    removed = [root.pop(key, None) for key in SIG_ROOT_KEYS]
    signed = any(item is not None for item in removed)
    for obj in _walk(root):
        if _value(obj, "/FT") == "/Sig" and "/V" in obj:
            obj.pop("/V")
            signed = True
        obj.pop("/PieceInfo", None)
        obj.pop("/LastModified", None)
        obj.pop("/Metadata", None)
        if _is_markup_annot(obj) and "/T" in obj:
            obj[NameObject("/T")] = TextStringObject("Author")
        if _is_annot(obj):
            for key in ANNOT_DATES:
                obj.pop(key, None)
        if (isinstance(obj, StreamObject)
                and "/DCTDecode" in _filters(obj)):
            jpeg = _jpeg_data(obj)
            stripped = None if jpeg is None else containers.strip_jpeg(jpeg)
            if stripped is None:
                notes.append("an embedded JPEG could not be decoded or "
                             "parsed and was left unchanged")
            elif stripped != jpeg:
                _set_plain_jpeg(obj, stripped)
    if signed:
        form = _resolved(root.get("/AcroForm"))
        if isinstance(form, DictionaryObject):
            form.pop("/SigFlags", None)
        notes.append(SIGNATURE_NOTE)
    _drop_unreachable(writer)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue(), notes


def _pdf_strings(obj: Any) -> Iterator[str]:
    stack = [obj]
    while stack:
        item = stack.pop()
        if isinstance(item, (TextStringObject, ByteStringObject)):
            yield str(item)
        elif isinstance(item, DictionaryObject):
            stack.extend(v for k, v in item.items() if k not in CONTENT_KEYS)
        elif isinstance(item, ArrayObject):
            stack.extend(item)


@_reported_as("damaged or unsupported PDF", PDF_ERRORS)
def pdf_value_residuals(data: bytes, values: set[str]) -> list[str]:
    targets = _targets(values)
    if not targets:
        return []
    reader = _pdf_reader(data)
    objects = list(_pdf_objects(reader))
    xmp_targets = _metadata_targets(objects)
    found = []
    for ref, obj in objects:
        hits = targets & {s.strip() for s in _pdf_strings(obj)}
        if _is_xmp_stream(ref, obj, xmp_targets):
            text = _stream_text(obj)
            hits |= {v for v in targets if v in text}
        found += [f"Identity value '{v}' still present in object {ref[0]}"
                  for v in sorted(hits)]
    return found
