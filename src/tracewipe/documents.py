import codecs
import functools
import io
import posixpath
import re
import sys
import tempfile
import threading
import unicodedata
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree
from lxml import etree
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.errors import (DependencyError, FileNotDecryptedError,
                          LimitReachedError, PdfReadError, PyPdfError)
from pypdf.filters import (ASCII85Decode, ASCIIHexDecode, BrotliDecode,
                           FlateDecode, LZWDecode, RunLengthDecode)
from pypdf.generic import (ArrayObject, ByteStringObject, DictionaryObject,
                           IndirectObject, NameObject, StreamObject,
                           TextStringObject)
from tracewipe import clean_image, containers, detect

MAX_ZIP_ENTRIES = 10_000
MAX_ZIP_BYTES = 512 * 1024 * 1024
MAX_XML_ITEMS = 10_000_000
MAX_DOCUMENT_PIXELS = 2_000_000_000
MAX_PDF_BYTES = 512 * 1024 * 1024
MAX_STREAM_BYTES = 75_000_000
OFFICE_ERRORS = (zipfile.BadZipFile, zlib.error, LookupError,
                 NotImplementedError)
PDF_ERRORS = (PyPdfError, RecursionError, LookupError, TypeError,
              AttributeError, NotImplementedError)
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
ANONYMOUS = {"Author", "A", "", "None"}
NUMBERED_AUTHOR_RE = re.compile(r"Author \d+")
THREAD_AUTHOR_RE = re.compile(r"tc=\{[0-9A-F-]{36}\}", re.I)

LINE_BREAKS = {"\u2028", "\u2029", "\u0085"}
HANGUL_FILLERS = {"\u115f", "\u1160", "\u3164", "\uffa0"}
MONGOLIAN_SELECTORS = {"\u180b", "\u180c", "\u180d", "\u180f"}
EMOJI_EXTRA = {0x00A9, 0x00AE, 0x203C, 0x2049, 0x3030, 0x303D, 0x3297,
               0x3299}
KEYCAP_BASES = set("#*0123456789")
OPERATORS_WITH_VARIANTS = set(
    "\u2205\u2229\u222a\u2268\u2269\u2272\u2273\u228a\u228b\u2293\u2294\u2295"
    "\u2297\u229c\u22da\u22db\u2a3c\u2a3d\u2a9d\u2a9e\u2aac\u2aad\u2acb\u2acc")
IDEOGRAPH_SELECTOR_RE = re.compile(
    "[\u3400-\u9fff\U00020000-\U0003ffff]"
    "[\ufe00-\ufe0f\U000e0100-\U000e01ef]")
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
    "\u03a7": "X", "\u03a5": "Y", "\u03bf": "o",
}
VIRAMA = 9
HATAF_POINTS = {"\u05b1", "\u05b2", "\u05b3"}
METEG = "\u05bd"
MONGOLIAN_VOWEL_SEPARATOR = "\u180e"
SEPARATED_VOWELS = {"\u1820", "\u1821"}
ARABIC_DIGIT_RE = re.compile("[\u0660-\u0669\u06f0-\u06f9]")
HOLAM_AFTER_VAV = ("\u05d5", "\u200c", "\u05b9")
SCRIPTS_WITHOUT_JOINERS = (
    "CJK", "IDEOGRAPHIC", "HIRAGANA", "KATAKANA", "HALFWIDTH", "FULLWIDTH",
    "HANGUL", "BOPOMOFO", "YI ", "TANGUT", "NUSHU", "HEBREW", "THAI", "LAO",
    "GEORGIAN", "ARMENIAN", "ETHIOPIC", "CHEROKEE", "LATIN", "GREEK",
    "CYRILLIC", "MODIFIER", "MATHEMATICAL", "TIBETAN", "RUNIC", "COPTIC",
    "LISU", "CANADIAN")
VISIBLE_FORMAT = {
    "\u0600", "\u0601", "\u0602", "\u0603", "\u0604", "\u0605", "\u06dd",
    "\u070f", "\u0890", "\u0891", "\u08e2", "\U000110bd", "\U000110cd"}
HTML_START_RE = re.compile(
    r"\s*(?:<\?xml[^>]*>\s*)?(?>(?:<!--(?>.*?-->)\s*)*)"
    r"<(?:!doctype\s+)?html\b",
    re.I | re.S)
HTML_UNCHECKED = ("HTML metadata, comments, scripts and embedded images "
                  "(only the characters of the file were checked)")
UNKNOWN_ENCODING = ("Text in an unknown encoding (the copy is unchanged). "
                    "Save the file as UTF-8 and clean it again")
TEXT_BOMS = ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
             (codecs.BOM_UTF16_BE, "utf-16-be"))
ISO_2022_RE = re.compile(r"\x1b(?:\$[@AB()]|\(I)")
CONTROLS_RE = re.compile(r"[\x00-\x1f]")
BINARY_RE = re.compile(r"[^\t\n\r\x20-\U0010ffff]")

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
NS_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
NS_RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
FOLDER_PATH = ("{http://schemas.microsoft.com/office/spreadsheetml/2010/11/"
               "ac}absPath")
REMOVED_RELS = {"/attachedTemplate": "Attached template",
                "/mailMergeSource": "Mail merge source",
                "/mailMergeHeaderSource": "Mail merge source",
                "/recipientData": "Mail merge recipient list",
                "/changesInfo": "Co-authoring history",
                "/revisionInfo": "Co-authoring history",
                "/printerSettings": "Printer settings"}
BIBLIOGRAPHY_ROOTS = {
    "{http://schemas.openxmlformats.org/officeDocument/2006/bibliography}"
    "Sources",
    "{http://purl.oclc.org/ooxml/officeDocument/bibliography}Sources"}
BIBLIOGRAPHY_ATTRS = {"SelectedStyle", "StyleName", "Version"}
NS_P = {"http://schemas.openxmlformats.org/presentationml/2006/main",
        "http://purl.oclc.org/ooxml/presentationml/main"}
MS_WORD = "{http://schemas.microsoft.com/office/word/"
DOCUMENT_IDS = {
    f"{MS_WORD}2010/wordml}}docId": f"{MS_WORD}2010/wordml}}val",
    f"{MS_WORD}2012/wordml}}docId": f"{MS_WORD}2012/wordml}}val",
    "{http://schemas.microsoft.com/office/spreadsheetml/2014/revision}"
    "revisionPtr": "documentId"}
USER_ATTRS = {("scenario", "user"): "Scenario author",
              ("permStart", "ed"): "Editing permission"}
PROTECTION_ELEMENTS = {"writeProtection", "fileSharing", "modifyVerifier"}
PROTECTION_ATTRS = {
    "recommended", "readOnlyRecommended", "userName", "reservationPassword",
    "cryptProviderType", "cryptAlgorithmClass", "cryptAlgorithmType",
    "cryptAlgorithmSid", "cryptSpinCount", "cryptProvider", "algIdExt",
    "algIdExtSource", "cryptProviderTypeExt", "cryptProviderTypeExtSource",
    "hash", "salt", "algorithmName", "hashValue", "saltValue", "spinCount",
    "saltData", "hashData", "spinValue"}
KNOWN_NS_RE = re.compile(
    r"http://(?:schemas\.openxmlformats\.org|purl\.oclc\.org/ooxml"
    r"|schemas\.microsoft\.com|www\.w3\.org|purl\.org/dc)/"
    r"|urn:schemas-microsoft-com:")
VIEW_NAME_RE = re.compile(r"View \d+")
WORKBOOK_LINK = "externallinkpath"
FILE_LINK_RELS = ("/oleObject", "/package")
LINK_FIELD_RE = re.compile(r"\s*LINK\s", re.I)
PROPERTY_BINDING_RE = re.compile(
    r"/metadata/core-properties|/extended-?properties"
    r"|6C3C8BC8-F283-45AE-878A-BAB7291924A1"
    r"|6668398D-A668-4E3E-A5EB-62B293D839F1", re.I)
FIELD_ELEMENTS = {"instrText", "fldSimple"}
REPORTED_LINKS = {"Relationship", "connection", "dbPr", "fldSimple"}
REMOVED_WORD = {"rsids", "rsid", "attachedTemplate", "docVars",
                "mailMerge", "printerSettings"}
PIVOT_ATTRS = {"refreshedBy", "refreshedDate", "refreshedDateIso"}
DESCRIBED_ELEMENTS = {"docPr", "cNvPr", "shape", "imagedata", "rect",
                      "roundrect", "oval", "line", "polyline", "curve",
                      "arc", "image", "group"}
DESCRIPTION_ATTRS = {"descr", "title", "name", "alt"}
LOCAL_PATH = (r"(?:(?<![a-z])file:[\\/]|(?<![a-z])[a-z]:[\\/]"
              r"|\\\\[^\\\s]|(?<![\w.:/])/(?:[a-z]/)?(?:users|home|volumes)/)")
LOCAL_PATH_RE = re.compile(LOCAL_PATH, re.I)
WEB_TARGET_RE = re.compile(r"[a-z][a-z0-9+.-]+:|#|www\.|$", re.I)
FORMULA_ELEMENTS = {"f", "v", "definedName", "FmlaMacro", "FmlaLink",
                    "FmlaRange", "FmlaPict", "FmlaGroup", "FmlaTxbx"}
FORMULA_NS = NS_SS | {"urn:schemas-microsoft-com:office:excel"}
CHART_NS_RE = re.compile(r".*/drawingml/(?:2006/)?chart")
PIVOT_DATA = ("Stored pivot table data (retained; can hold source rows that "
              "are no longer visible)")
FILE_ACTIONS = {"/Launch", "/GoToR"}
PATH_IN_TEXT_RE = re.compile(LOCAL_PATH + r"(?:.*\.\w{1,5}\b|.*)", re.I)
THUMBNAIL_REL = "/metadata/thumbnail"
THUMBNAIL_PREFIX = "docprops/thumbnail."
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
OOXML = "application/vnd.openxmlformats-officedocument."
MS_OFFICE = "application/vnd.ms-"
OFFICE_MAIN_TYPES = {
    f"{prefix}.main+xml".lower(): extension for prefix, extension in (
        (f"{OOXML}wordprocessingml.document", ".docx"),
        (f"{OOXML}wordprocessingml.template", ".dotx"),
        (f"{MS_OFFICE}word.document.macroEnabled", ".docm"),
        (f"{MS_OFFICE}word.template.macroEnabledTemplate", ".dotm"),
        (f"{OOXML}spreadsheetml.sheet", ".xlsx"),
        (f"{OOXML}spreadsheetml.template", ".xltx"),
        (f"{MS_OFFICE}excel.sheet.macroEnabled", ".xlsm"),
        (f"{MS_OFFICE}excel.template.macroEnabled", ".xltm"),
        (f"{MS_OFFICE}excel.addin.macroEnabled", ".xlam"),
        (f"{OOXML}presentationml.presentation", ".pptx"),
        (f"{OOXML}presentationml.template", ".potx"),
        (f"{OOXML}presentationml.slideshow", ".ppsx"),
        (f"{MS_OFFICE}powerpoint.presentation.macroEnabled", ".pptm"),
        (f"{MS_OFFICE}powerpoint.template.macroEnabled", ".potm"),
        (f"{MS_OFFICE}powerpoint.slideshow.macroEnabled", ".ppsm"),
        (f"{MS_OFFICE}powerpoint.addin.macroEnabled", ".ppam"))}
OFFICE_FAMILIES = {
    "Word document": (".docx", (".doc", ".dot")),
    "Excel workbook": (".xlsx", (".xls", ".xlt", ".xla")),
    "PowerPoint presentation": (".pptx", (".ppt", ".pot", ".pps", ".ppa"))}
REBUILD_FAILED = "could not rebuild embedded image"
LABEL_PREFIX = "MSIP_Label_"
LABEL_PART = "docmetadata/labelinfo.xml"
SIGNATURE_DIR = "_xmlsignatures/"
SIGNATURE_NOTE = ("digital signatures were removed, so the cleaned "
                  "copy is not signed")
PARSE_FAILED = "could not parse"
APP_FIELDS = {"Company", "Manager", "Template", "TotalTime", "Application",
              "AppVersion", "HyperlinkBase", "HeadingPairs",
              "TitlesOfParts"}
APP_IDENTITIES = {"Company", "Manager", "Template", "HyperlinkBase"}
DEFAULT_TEMPLATES = {"normal", "normal.dot", "normal.dotm"}
CORE_TECHNICAL = {"language", "revision", "version", "contentStatus",
                  "created", "modified", "lastPrinted"}
TEXT_VARIANTS = {"lpwstr", "lpstr", "bstr"}
APP_STATISTICS = {"Pages", "Words", "Characters", "PresentationFormat",
                  "Lines", "Paragraphs", "Slides", "Notes", "HiddenSlides",
                  "MMClips", "ScaleCrop", "LinksUpToDate",
                  "CharactersWithSpaces", "SharedDoc",
                  "HyperlinksChanged", "DigSig", "DocSecurity"}
IDENTITY_ATTRS = {"author": "Author", "initials": "A", "userId": "",
                  "providerId": "None", "userName": "Author"}
PERSON_ELEMENTS = {"person", "author", "cmAuthor", "userInfo", "chgData"}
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
COUNTED_RECORDS = ("page thumbnail", "layer creator record",
                   "layer user record", "annotation ID")
CATALOG_KEYS = {
    "/Type", "/Version", "/Extensions", "/Pages", "/PageLabels", "/Names",
    "/Dests", "/ViewerPreferences", "/PageLayout", "/PageMode", "/Outlines",
    "/Threads", "/OpenAction", "/AA", "/URI", "/AcroForm", "/Metadata",
    "/StructTreeRoot", "/MarkInfo", "/Lang", "/SpiderInfo",
    "/OutputIntents", "/PieceInfo", "/OCProperties", "/Perms", "/Legal",
    "/Requirements", "/Collection", "/NeedsRendering", "/DSS", "/AF",
    "/DPartRoot"}
DEFAULT_COLORS = {"/DefaultGray", "/DefaultRGB", "/DefaultCMYK"}
PAGE_KEYS = {
    "/Type", "/Parent", "/LastModified", "/Resources", "/MediaBox",
    "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox", "/BoxColorInfo",
    "/Contents", "/Rotate", "/Group", "/Thumb", "/B", "/Dur", "/Trans",
    "/Annots", "/AA", "/Metadata", "/PieceInfo", "/StructParents", "/ID",
    "/PZ", "/SeparationInfo", "/Tabs", "/TemplateInstantiated",
    "/PresSteps", "/UserUnit", "/VP", "/AF", "/OutputIntents", "/DPart"}
FILTER_NAMES = {
    "/AHx": "/ASCIIHexDecode", "/A85": "/ASCII85Decode",
    "/LZW": "/LZWDecode", "/Fl": "/FlateDecode", "/RL": "/RunLengthDecode",
    "/CCF": "/CCITTFaxDecode", "/DCT": "/DCTDecode"}
KNOWN_FILTERS = {*FILTER_NAMES.values(), "/JPXDecode", "/Crypt"}
COLOR_TEXT_KEYS = ("/Info", "/OutputCondition", "/OutputConditionIdentifier")
COLOR_NAME_RE = re.compile(
    r"(?:sRGB(?: IEC61966-2[.-]1)?|Adobe RGB \(1998\)|Custom"
    r"|(?:Coated |Uncoated )?FOGRA ?\d+L?|CGATS ?TR ?\d+)?", re.I)
MAX_CONTENT_TOKENS = 2_000_000
MAX_CONTENT_BYTES = 256 * 1024 * 1024
CONTENT_TOKEN_RE = re.compile(
    rb"\\.|[()%]|(?<![^\s\x00()<>\[\]{}])(?:BI|ID)"
    rb"(?![^\s\x00()<>\[\]{}/%])", re.S)
LINE_RE = re.compile(rb"[^\r\n]*")
LATE_COMMENT_RE = re.compile(
    rb"[\s\x00]%([\x20-\x7e]{4,}+)((?=[\r\n]|\Z))?")
PRIVATE_KEYS = ("/PieceInfo", "/LastModified", "/Metadata", "/SpiderInfo",
                "/CreatorInfo")
CONTENT_KEYS = {"/Contents", "/RC"}
INLINE_IMAGE_RE = re.compile(
    rb"(?<![^\s\x00()<>\[\]{}])BI(?=[\s\x00/])"
    rb"|/DCT(?:Decode)?(?=[\s\x00/\]>])"
    rb"|(?<=[\s\x00\]>])ID(?=[\s\x00])|[\x01-\x08]")
MAX_INLINE_GAP = 500
CUSTOM_KEY_RE = re.compile(r"/[A-Za-z][A-Za-z0-9]*[_:.].+")
TRAILER_ROOTS = ("/Root", "/Info", "/Encrypt")
SIG_TYPES = {"/Sig", "/DocTimeStamp"}
SIG_KEYS = {"/Name", "/Reason", "/Location", "/ContactInfo"}
SIG_ROOT_KEYS = ("/Perms", "/DSS")
WEB_CAPTURE_TREES = ("/URLS", "/IDS")
WEB_CAPTURE_KEYS = ("/ID", "/PZ")
XMP_SNIFF_LIMIT = 4 * 1024 * 1024
XMP_MARKERS = ("<x:xmpmeta", "<?xpacket", "<rdf:RDF")
XMP_KEY_RE = re.compile(r"\b\w+:(" + "|".join(detect.XMP_KEYS) + r")\b")
XMP_ID_RE = re.compile(r"(?:uuid|xmp\.did|xmp\.iid):[0-9A-Za-z-]+")
XMP_TOOL_RE = re.compile(
    r"CreatorTool(?:>|=\s*[\"'])\s*([^<\"']+)")
XMP_LI_RE = re.compile(r"<rdf:li[^<>]*>([^<]+)</rdf:li>")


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


def _is_ignorable(ch: str) -> bool:
    cp = ord(ch)
    return (ch in HANGUL_FILLERS
            or cp in (0x034F, 0x17B4, 0x17B5, 0x2065)
            or 0xFFF0 <= cp <= 0xFFF8 or 0xE0000 <= cp <= 0xE0FFF)


def _is_joined_letter(ch: str) -> bool:
    return (bool(ch) and ord(ch) >= 0x0590 and not _is_ignorable(ch)
            and not _is_vs(ch)
            and unicodedata.category(ch)[0] in "LM")


def _skipped_ahead(ch: str) -> bool:
    if (ch in "\t\n\r" or ch in LINE_BREAKS or ch in ("\u200c", "\u200d")
            or ch in VISIBLE_FORMAT):
        return False
    return (unicodedata.category(ch) in ("Cf", "Cc") or _is_vs(ch)
            or ch in MONGOLIAN_SELECTORS or _is_ignorable(ch))


def _next_kept(text: str) -> list[str]:
    ahead = [""] * len(text)
    following = ""
    for k in range(len(text) - 1, -1, -1):
        ahead[k] = following
        if not _skipped_ahead(text[k]):
            following = text[k]
    return ahead


def _joins_next(ch: str) -> bool:
    try:
        unicodedata.lookup(f"{unicodedata.name(ch, '')} INITIAL FORM")
    except KeyError:
        return False
    return True


def _keeps_joiner(ch: str, prev: str, nxt: str) -> bool:
    if prev and nxt and (prev == "\ufe0f" or _is_emoji(prev)):
        return ch == "\u200d" and _is_emoji(nxt)
    if ch == "\u200d" and prev and unicodedata.combining(prev) == VIRAMA:
        return True
    if (prev in HATAF_POINTS and nxt == METEG
            or (prev, ch, nxt) == HOLAM_AFTER_VAV):
        return True
    if (ch == "\u200d" and nxt != "\u200c" and prev
            and _joins_next(prev)):
        return True
    if (ch == "\u200c" and ARABIC_DIGIT_RE.match(prev)
            and unicodedata.name(nxt or " ", "").startswith(
                "ARABIC LETTER")):
        return True
    return (_is_joined_letter(prev) and _is_joined_letter(nxt)
            and not any(unicodedata.name(c, "").startswith(
                SCRIPTS_WITHOUT_JOINERS) for c in (prev, nxt)))


def _classify(ch: str, prev: str, nxt: str,
              homoglyph: bool) -> tuple[str, str]:
    cp = ord(ch)
    if homoglyph:
        return "replaced", CONFUSABLES[ch]
    if ch in "\t\n\r" or ch in VISIBLE_FORMAT:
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
        if prev and not _is_vs(prev) and (
                _is_cjk(prev)
                or (_is_emoji(prev) and ch in ("\ufe0e", "\ufe0f"))
                or (prev in OPERATORS_WITH_VARIANTS and ch == "\ufe00")):
            return "keep", ch
        return "removed", ""
    if 0xE0100 <= cp <= 0xE01EF:
        if prev and not _is_vs(prev) and _is_cjk(prev):
            return "keep", ch
        return "removed", ""
    if ch in MONGOLIAN_SELECTORS and "\u1820" <= prev <= "\u18aa":
        return "keep", ch
    if (ch == MONGOLIAN_VOWEL_SEPARATOR and nxt in SEPARATED_VOWELS
            and ("\u1820" <= prev <= "\u18aa"
                 or prev in MONGOLIAN_SELECTORS)):
        return "keep", ch
    if (cat in ("Cf", "Cc") or ch in MONGOLIAN_SELECTORS
            or _is_ignorable(ch)):
        return "removed", ""
    return "keep", ch


def _homoglyph_positions(text: str) -> set[int]:
    hits: set[int] = set()
    for m in re.finditer(r"[^\W\d_]+", text):
        word = m.group(0)
        if not any(c.isascii() for c in word) or any(
                c not in CONFUSABLES and unicodedata.name(c, "").startswith(
                    ("CYRILLIC", "GREEK")) for c in word):
            continue
        hits.update(m.start() + i for i, c in enumerate(word)
                    if c in CONFUSABLES)
    return hits


SUBDIVISION_FLAGS = {
    "\U0001F3F4" + "".join(chr(0xE0000 + ord(c)) for c in name)
    + "\U000E007F" for name in ("gbeng", "gbsct", "gbwls")}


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
            flag = text[i:i + 7]
            if flag in SUBDIVISION_FLAGS:
                out.append(flag)
                origin.extend(range(i, i + 7))
                buf.append(flag)
                i += 7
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


def unchecked_text(text: str, suffix: str) -> list[str]:
    unchecked = []
    if suffix in (".html", ".htm") or HTML_START_RE.match(text):
        unchecked.append(HTML_UNCHECKED)
    if count := len(IDEOGRAPH_SELECTOR_RE.findall(text)):
        unchecked.append(
            f"{_count(count, 'variation selector')} after Chinese characters "
            f"(retained; can choose the form of a character or hide data)")
    return unchecked


@dataclass
class Inspection:
    findings: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    values: set[str] = field(default_factory=set)


@dataclass
class ContentScan:
    streams: list[StreamObject] = field(default_factory=list)
    comments: dict[int, tuple[StreamObject, bytes, set[tuple[int, int]]]] = (
        field(default_factory=dict))
    retained: list[bytes] = field(default_factory=list)
    unread: int = 0
    inline_jpegs: int = 0


def _is_other_encoding(text: str) -> bool:
    halves = [half for half in (text[::2], text[1::2]) if half]
    return (ISO_2022_RE.search(text) is not None
            or (BINARY_RE.search(text) is not None
                and any(2 * len(CONTROLS_RE.findall(half)) >= len(half)
                        for half in halves)))


def decode_text(data: bytes) -> tuple[str | None, bytes, str]:
    bom, codec = next((known for known in TEXT_BOMS
                       if data.startswith(known[0])), (b"", "utf-8"))
    try:
        text = data[len(bom):].decode(codec)
    except UnicodeDecodeError:
        return None, bom, codec
    if not bom and _is_other_encoding(text):
        return None, bom, codec
    return text, bom, codec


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


class _LimitedBuilder(ElementTree.TreeBuilder):
    def __init__(self, notes: list[str]) -> None:
        super().__init__()
        self.items = 0
        self.notes = notes

    def _count(self, items: int) -> None:
        self.items += items
        if self.items > MAX_XML_ITEMS:
            raise ValueError(f"Office file has an XML part with too many "
                             f"elements and attributes (limit "
                             f"{MAX_XML_ITEMS:,})")

    def start(self, tag: str,
              attrs: dict[str, str]) -> ElementTree.Element:
        self._count(1 + len(attrs))
        return super().start(tag, attrs)

    def comment(self, text: str) -> None:
        self._count(1)
        self.notes.append(text)

    def pi(self, target: str, text: str | None = None) -> None:
        self._count(1)
        self.notes.append(f"{target} {text or ''}")


def _parse_xml(data: bytes,
               notes: list[str] | None = None) -> ElementTree.Element:
    target = _LimitedBuilder([] if notes is None else notes)
    return ElementTree.fromstring(data, ElementTree.XMLParser(target=target))


def _part_name(name: str) -> str:
    return unquote(name).replace("\\", "/").lower()


def _open_office(data: bytes) -> zipfile.ZipFile:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, NotImplementedError) as e:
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


@_reported_as("damaged Office file", OFFICE_ERRORS)
def office_extension(data: bytes, label: str, suffix: str) -> str:
    for ctype in _content_types(_open_office(data)).values():
        if ctype in OFFICE_MAIN_TYPES:
            return OFFICE_MAIN_TYPES[ctype]
    default, family = OFFICE_FAMILIES.get(label, (suffix or ".docx", ""))
    return suffix if family and suffix.startswith(family) else default


def _rel_target(target: str) -> str:
    return posixpath.normpath(_part_name(target).lstrip("/"))


def _package_rels(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    rels_name = next((n for n in zf.namelist()
                      if _part_name(n) == "_rels/.rels"), None)
    if rels_name is None:
        return []
    try:
        rels = _parse_xml(zf.read(rels_name))
    except ElementTree.ParseError:
        return []
    return [(rel.get("Type", ""), _rel_target(rel.get("Target", "")))
            for rel in rels]


def _package_roles(zf: zipfile.ZipFile) -> dict[str, str]:
    roles = dict(DEFAULT_ROLES)
    for rtype, target in _package_rels(zf):
        for suffix, role in REL_ROLES.items():
            if rtype.endswith(suffix) and target not in ("", "."):
                roles[target] = role
    return roles


def _content_types(zf: zipfile.ZipFile) -> dict[str, str]:
    try:
        root = _parse_xml(zf.read("[Content_Types].xml"))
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
            overrides[_part_name(el.get("PartName", "")).lstrip("/")] = ctype
    return {name: overrides.get(_part_name(name))
            or defaults.get(PurePosixPath(name).suffix[1:].lower(), "")
            for name in zf.namelist()}


def _is_image(data: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(data),
                        formats=containers.IMAGE_FORMATS) as im:
            fmt = (im.format or "").lower()
    except (OSError, ValueError, SyntaxError, EOFError,
            Image.DecompressionBombError):
        return False
    return fmt in clean_image.EXT or fmt == "mpo"


def _part_kind(name: str, role: str | None, ctype: str,
               data: bytes) -> str:
    lower = _part_name(name)
    suffix = PurePosixPath(lower).suffix
    if role or ctype in TYPE_ROLES:
        return role or TYPE_ROLES[ctype]
    if suffix in IMAGE_EXT or ctype in IMAGE_TYPES or _is_image(data):
        return "image"
    if suffix in OTHER_MEDIA_EXT or ctype.startswith("image/"):
        return "other-image"
    if (lower.endswith((".xml", ".rels", ".vml")) or ctype in XML_TYPES
            or ctype.endswith("+xml")):
        return "xml"
    if "/embeddings/" in lower:
        return "embedding"
    if lower.endswith("vbaproject.bin"):
        return "macros"
    return "binary"


def _thumbnails(zf: zipfile.ZipFile, ctypes: dict[str, str]) -> set[str]:
    linked = {target for rtype, target in _package_rels(zf)
              if rtype.endswith(THUMBNAIL_REL)}
    return {_part_name(name) for name in zf.namelist()
            if (_part_name(name) in linked
                or _part_name(name).startswith(THUMBNAIL_PREFIX))
            and _part_kind(name, None, ctypes.get(name, ""),
                           zf.read(name)) in ("image", "other-image")}


def _linked_parts(zf: zipfile.ZipFile, rel_type: str) -> set[str]:
    parts: set[str] = set()
    for name in zf.namelist():
        if not _part_name(name).endswith(".rels"):
            continue
        try:
            rels = _parse_xml(zf.read(name))
        except ElementTree.ParseError:
            continue
        folder = posixpath.dirname(posixpath.dirname(name))
        for rel in rels:
            if (rel.get("Type", "").endswith(rel_type)
                    and rel.get("TargetMode") != "External"):
                target = _part_name(rel.get("Target", ""))
                path = (target if target.startswith("/")
                        else posixpath.join(_part_name(folder), target))
                parts.add(posixpath.normpath(path).lstrip("/"))
    return parts


def _recipient_lists(zf: zipfile.ZipFile) -> set[str]:
    linked = _linked_parts(zf, "/recipientData")
    found: set[str] = set()
    for name in zf.namelist():
        if _part_name(name) in linked:
            try:
                ns, local = _split(_parse_xml(zf.read(name)).tag)
            except ElementTree.ParseError:
                continue
            if local == "recipients" and ns in NS_W:
                found.add(_part_name(name))
    return found


def _is_custom_data(name: str, kind: str, linked: set[str]) -> bool:
    lower = _part_name(name)
    return kind == "xml" and (lower in linked or (
        lower.startswith("customxml/item") and "props" not in lower))


def _is_empty_bibliography(data: bytes) -> bool:
    try:
        root = _xml_tree(data)[0].getroot()
    except etree.XMLSyntaxError:
        return False
    return (root.tag in BIBLIOGRAPHY_ROOTS and len(root) == 0
            and not (root.text or "").strip()
            and root.getprevious() is None and root.getnext() is None
            and set(root.attrib) <= BIBLIOGRAPHY_ATTRS
            and not any(map(LOCAL_PATH_RE.search, root.attrib.values())))


def _printer_parts(zf: zipfile.ZipFile) -> set[str]:
    return {part for part in _linked_parts(zf, "/printerSettings")
            if part.endswith(".bin") and "vbaproject" not in part}


def _is_pivot_attr(ns: str | None, local: str, attr: str) -> bool:
    return (local == "pivotCacheDefinition" and ns in NS_SS
            and attr in PIVOT_ATTRS)


def _user_label(ns: str | None, local: str, attr: str) -> str | None:
    if ns not in NS_SS | NS_W:
        return None
    return USER_ATTRS.get((local, attr))


def _removed_value(ns: str | None, local: str, attr: str) -> str | None:
    if (local, attr) == ("definedName", "comment") and ns in NS_SS:
        return "Defined name comment"
    if (local in PROTECTION_ELEMENTS and ns in NS_W | NS_SS | NS_P
            and attr not in PROTECTION_ATTRS):
        return "Write protection value"
    return None


def _is_unknown(ns: str | None, owner: str | None = None) -> bool:
    if ns is None:
        return owner in NS_W
    return KNOWN_NS_RE.match(ns) is None


def _is_view(ns: str | None, local: str) -> bool:
    return local == "customWorkbookView" and ns in NS_SS


def _is_description(local: str, attr: str) -> bool:
    return local in DESCRIBED_ELEMENTS and attr in DESCRIPTION_ATTRS


def _is_identity(el_local: str, attr_local: str) -> bool:
    return attr_local in IDENTITY_ATTRS or (
        el_local in PERSON_ELEMENTS and attr_local in PERSON_NAME_ATTRS)


def _removed_rel(tag: str, rel_type: str) -> str | None:
    if tag != f"{{{NS_RELS}}}Relationship":
        return None
    return next((label for suffix, label in REMOVED_RELS.items()
                 if rel_type.endswith(suffix)), None)


def _is_local(target: str) -> bool:
    return (target.lower().startswith("file:")
            or LOCAL_PATH_RE.match(unquote(target)) is not None)


def _without_path(value: str, attr: str) -> str:
    if not LOCAL_PATH_RE.search(value):
        return value
    kept = " ".join(PATH_IN_TEXT_RE.sub(" ", value).split())
    return kept or ("Picture" if attr == "name" else "")


def _short(text: str) -> str:
    return " ".join(text.split())[:120]


def _inspect_links(el: ElementTree.Element, ns: str | None, local: str,
                   result: Inspection) -> None:
    target = el.get("Target", "")
    label = _removed_rel(el.tag, el.get("Type", ""))
    link = ""
    if label:
        result.findings.append(f"{label}: {target}")
        if target.lower() not in DEFAULT_TEMPLATES:
            result.values.add(target)
    elif el.tag == f"{{{NS_RELS}}}Relationship" and _is_local(target):
        link = target
    elif (el.tag == f"{{{NS_RELS}}}Relationship"
            and WORKBOOK_LINK in el.get("Type", "").lower()):
        result.findings.append(f"Link to another workbook: {target} "
                               f"(retained; can hold values copied from it)")
    elif (el.tag == f"{{{NS_RELS}}}Relationship"
            and el.get("TargetMode") == "External"
            and not WEB_TARGET_RE.match(target)):
        link = target
    elif (el.tag == f"{{{NS_RELS}}}Relationship"
            and el.get("TargetMode") == "External"
            and el.get("Type", "").endswith(FILE_LINK_RELS)):
        result.findings.append(f"Link to another file: {target} "
                               f"(retained; can hold values copied from it)")
    elif local in ("instrText", "fldSimple") and ns in NS_W:
        code = el.get(f"{{{ns}}}instr") or el.text or ""
        if LOCAL_PATH_RE.search(code):
            link = _short(code)
        elif LINK_FIELD_RE.match(code):
            result.findings.append(
                f"Link to another file: {_short(code)} (retained; can hold "
                f"values copied from it)")
    elif local == "connection" and ns in NS_SS:
        path = el.get("sourceFile") or el.get("odcFile")
        name = el.get("name") or el.get("id", "")
        result.findings.append(f"Data connection {name}"
                               f"{f': {path}' if path else ''} (retained)")
    if link:
        result.findings.append(f"Link to a local file: {link} (retained)")


def _inspect_settings(el: ElementTree.Element, ns: str | None, local: str,
                      result: Inspection) -> None:
    if el.tag == FOLDER_PATH and el.get("url"):
        result.findings.append(f"Workbook folder path: {el.get('url')}")
        result.values.add(el.get("url"))
    if el.tag in DOCUMENT_IDS:
        value = el.get(DOCUMENT_IDS[el.tag], "")
        result.findings.append(f"Document ID: {value}")
        result.values.add(value)
    if _is_view(ns, local) and not VIEW_NAME_RE.fullmatch(
            el.get("name", "")):
        result.findings.append(f"Custom view: {el.get('name', '')}")
        result.values.add(el.get("name", ""))
    if local == "tag" and ns in NS_P:
        result.findings.append(f"Presentation tag {el.get('name', '')}: "
                               f"{_short(el.get('val', ''))} (retained)")
    if ns not in NS_W:
        return
    if local == "docVar":
        result.findings.append(f"Document variable "
                               f"{el.get(f'{{{ns}}}name', '')}: "
                               f"{_short(el.get(f'{{{ns}}}val', ''))}")
    elif local == "mailMerge":
        used = [child.get(f"{{{ns}}}val", "") for child in el
                if _split(child.tag)[1] in ("connectString", "query")]
        detail = f": {_listing([_short(v) for v in used])}" if used else ""
        result.findings.append(f"Mail merge settings{detail}")
        result.values |= set(used)


def _inspect_props(role: str, root: ElementTree.Element,
                   result: Inspection) -> None:
    for child in root:
        _, local = _split(child.tag)
        value = " ".join(" ".join(child.itertext()).split())
        if role == "core" and value:
            result.findings.append(f"Document property {local}: "
                                   f"{value[:120]}")
            if local not in CORE_TECHNICAL:
                result.values.add(value)
        elif (role == "app" and local not in APP_STATISTICS
                and local != "HeadingPairs" and value):
            result.findings.append(f"Application property {local}: "
                                   f"{value[:120]}")
            if (local in APP_IDENTITIES
                    and value.lower() not in DEFAULT_TEMPLATES):
                result.values.add(value)
        elif role == "custom":
            name = child.get("name", "")
            if name.startswith(LABEL_PREFIX):
                result.findings.append(f"Sensitivity label property {name} "
                                       f"(retained)")
                continue
            result.findings.append(f"Custom property: {name}")
            if name != "ContentTypeId" and any(
                    _split(el.tag)[1] in TEXT_VARIANTS for el in child):
                result.values.add(value)


def _shown_paths(root: ElementTree.Element) -> set[str]:
    paragraphs: list[tuple[list[str], list[str]]] = [([], [])]
    stack = [(root, paragraphs[0])]
    while stack:
        el, paragraph = stack.pop()
        ns, local = _split(el.tag) if isinstance(el.tag, str) else (None, "")
        if ns in NS_W:
            if local == "p":
                paragraph = ([], [])
                paragraphs.append(paragraph)
            elif local in FIELD_ELEMENTS:
                paragraph[0].append((el.text or "")
                                    + el.get(f"{{{ns}}}instr", ""))
            elif local == "t":
                paragraph[1].append(el.text or "")
        stack.extend((child, paragraph) for child in reversed(el))
    texts = ["".join(text) for fields, text in paragraphs[1:]
             if "FILENAME" in "".join(fields).upper()]
    return {_short(text) for text in texts if LOCAL_PATH_RE.search(text)}


def _inspect_xml(name: str, part: bytes, role: str, result: Inspection,
                 counts: Counter[str],
                 people: set[tuple[str, str]]) -> None:
    notes: list[str] = []
    try:
        root = _parse_xml(part, notes)
    except ElementTree.ParseError:
        result.unchecked.append(f"XML part {name} could not be parsed")
        return
    if notes:
        listed = _listing([_short(n) or "(empty)" for n in notes])
        result.findings.append(f"Hidden XML notes in {name}: {listed}")
    if role in ("core", "app", "custom"):
        _inspect_props(role, root, result)
        return
    controls: list[str] = []
    paths: set[str] = set()
    unknown: set[str] = set()
    has_fields = False
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        ns, local = _split(el.tag)
        text = (el.text or "").strip()
        _inspect_links(el, ns, local, result)
        _inspect_settings(el, ns, local, result)
        if ns is not None and _is_unknown(ns):
            unknown.add(local)
        if (local in FORMULA_ELEMENTS and LOCAL_PATH_RE.search(text)
                and (ns in FORMULA_NS or CHART_NS_RE.fullmatch(ns or ""))):
            paths.add(_short(text))
        has_fields |= local in FIELD_ELEMENTS
        if (local in ("pivotCacheRecords", "sharedItems") and ns in NS_SS
                and len(el) and PIVOT_DATA not in result.findings):
            result.findings.append(PIVOT_DATA)
        if local in ("alias", "tag") and ns in NS_W:
            controls.append(_short(el.get(f"{{{ns}}}val", "")))
        if local in ("rsids", "rsid") and ns in NS_W:
            counts["rsid"] += 1
        if (local == "author" and ns in NS_SS and text not in ANONYMOUS
                and not NUMBERED_AUTHOR_RE.fullmatch(text)
                and not THREAD_AUTHOR_RE.fullmatch(text)):
            people.add((IDENTITY_LABELS["author"], text))
        for key, value in el.attrib.items():
            ans, alocal = _split(key)
            if _is_unknown(ans, ns):
                unknown.add(alocal)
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
            elif _is_pivot_attr(ns, local, alocal):
                if alocal == "refreshedBy":
                    people.add(("Pivot table refreshed by", value))
                else:
                    counts["revision dates"] += 1
            elif user := _user_label(ns, local, alocal):
                people.add((user, value))
            elif removed := _removed_value(ns, local, alocal):
                result.findings.append(f"{removed}: {_short(value)}")
            elif LOCAL_PATH_RE.search(value):
                if _is_description(local, alocal):
                    result.findings.append(f"File path in a picture "
                                           f"description: {_short(value)}")
                elif local not in REPORTED_LINKS:
                    result.findings.append(f"File path in {name}: "
                                           f"{_short(value)} (retained)")
    if has_fields:
        paths |= _shown_paths(root)
    if paths:
        result.findings.append(f"File path in {name}: "
                               f"{_listing(sorted(paths))} (retained)")
    if controls:
        result.findings.append(f"Content control names in {name}: "
                               f"{_listing(controls)} (retained)")
    if unknown:
        result.findings.append(f"Unknown data in {name}: "
                               f"{_listing(sorted(unknown))} (retained)")


class PixelBudget:
    def __init__(self) -> None:
        self.left = MAX_DOCUMENT_PIXELS

    def spend(self, im: Image.Image, frames: int) -> None:
        pixels = im.size[0] * im.size[1] * frames
        if pixels > self.left:
            raise ValueError(f"the images of the file have too many pixels "
                             f"in total (limit {MAX_DOCUMENT_PIXELS:,})")
        self.left -= pixels


def _decodes(data: bytes, budget: PixelBudget) -> bool:
    try:
        with Image.open(io.BytesIO(data),
                        formats=containers.IMAGE_FORMATS) as im:
            animated = (im.format or "").lower() in ("gif", "webp")
            frames = getattr(im, "n_frames", 1) if animated else 1
            clean_image.check_limits(im, frames)
            budget.spend(im, frames)
            for frame in range(frames):
                im.seek(frame)
                im.load()
    except (OSError, ValueError, SyntaxError, EOFError,
            Image.DecompressionBombError):
        return False
    return True


def _inspect_image(name: str, part: bytes, result: Inspection,
                   budget: PixelBudget) -> None:
    found = containers.residuals(part)
    if found is None:
        result.unchecked.append(f"Embedded image {name} (structure not "
                                f"recognized; not verified)")
        return
    if found:
        result.findings.append(f"Embedded image {name}: "
                               f"{_listing(found)}")
    if not _decodes(part, budget):
        result.unchecked.append(f"Embedded image {name} (could not be "
                                f"decoded within the size limits; not "
                                f"verified)")


@_reported_as("damaged Office file", OFFICE_ERRORS)
def inspect_office(data: bytes) -> Inspection:
    zf = _open_office(data)
    roles = _package_roles(zf)
    ctypes = _content_types(zf)
    linked = _linked_parts(zf, "/customXml")
    thumbnails = _thumbnails(zf, ctypes)
    recipients = _recipient_lists(zf)
    connected = _linked_parts(zf, "")
    printers = _printer_parts(zf)
    result = Inspection()
    counts: Counter[str] = Counter()
    people: set[tuple[str, str]] = set()
    budget = PixelBudget()
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename
        lower = _part_name(name)
        if lower.startswith(SIGNATURE_DIR):
            result.findings.append(f"Digital signature part {name}")
            continue
        if lower in thumbnails:
            result.findings.append(f"Preview thumbnail {name} (picture of "
                                   f"the document)")
            continue
        if lower in recipients:
            result.findings.append(f"Mail merge recipient list {name}")
            continue
        if lower in printers:
            continue
        if (lower not in connected and lower != "[content_types].xml"
                and not lower.endswith(".rels")):
            result.findings.append(f"Part {name} is not linked to the "
                                   f"document (retained)")
        part = zf.read(info)
        kind = _part_kind(name, roles.get(lower), ctypes.get(name, ""), part)
        custom_data = _is_custom_data(name, kind, linked)
        if kind in ("xml", "core", "app", "custom"):
            if not custom_data:
                _inspect_xml(name, part, kind, result, counts, people)
        elif kind == "image":
            _inspect_image(name, part, result, budget)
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
                and "printersettings" not in lower):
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
        if custom_data and not _is_empty_bibliography(part):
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


def rebuild_image_bytes(data: bytes, budget: PixelBudget) -> bytes:
    with Image.open(io.BytesIO(data),
                    formats=containers.IMAGE_FORMATS) as im:
        fmt = (im.format or "").lower()
        budget.spend(im, getattr(im, "n_frames", 1)
                     if fmt in ("gif", "webp") else 1)
    fmt = "jpeg" if fmt == "mpo" else fmt
    if fmt not in clean_image.EXT:
        return data
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / ("in" + clean_image.EXT[fmt])
        dst = Path(td) / ("out" + clean_image.EXT[fmt])
        src.write_bytes(data)
        clean_image.rebuild(src, dst, fmt, 95)
        return dst.read_bytes()


def lossless_jpeg(data: bytes, rotated: bool = False) -> bytes | None:
    stripped = containers.strip_jpeg(data)
    if stripped is None:
        return None
    try:
        with Image.open(io.BytesIO(data),
                        formats=containers.IMAGE_FORMATS) as im:
            orientation = im.getexif().get(0x0112, 1)
    except (OSError, ValueError, SyntaxError, EOFError,
            Image.DecompressionBombError):
        return None
    return stripped if rotated or orientation in (0, 1) else None


def _xml_tree(data: bytes) -> tuple[etree._ElementTree, bool]:
    parser = etree.XMLParser(resolve_entities="internal", no_network=True,
                             huge_tree=False)
    tree = etree.fromstring(data, parser).getroottree()
    if (not tree.docinfo.doctype
            or next(tree.iter(etree.Entity), None) is not None):
        return tree, False
    tree.docinfo.clear()
    return tree, True


def _shows_property(el: etree._Element) -> bool:
    return any(PROPERTY_BINDING_RE.search(value)
               for key, value in el.attrib.items()
               if _split(key)[1] in ("prefixMappings", "storeItemID"))


def _is_removable(el: etree._Element, role: str) -> bool:
    ns, local = _split(el.tag)
    return ((local in REMOVED_WORD and ns in NS_W)
            or (local == "dataBinding" and _shows_property(el))
            or (role == "app" and (local in APP_FIELDS or (
                local not in APP_STATISTICS
                and el.getparent() is el.getroottree().getroot())))
            or el.tag == FOLDER_PATH or el.tag in DOCUMENT_IDS
            or _removed_rel(el.tag, el.get("Type", "")) is not None)


def _strip_notes(root: etree._Element) -> bool:
    kinds = (etree.Comment, etree.ProcessingInstruction)
    inside = next(root.iter(*kinds), None) is not None
    if inside:
        etree.strip_elements(root, *kinds, with_tail=False)
    return (inside or root.getprevious() is not None
            or root.getnext() is not None)


def _serialize(tree: etree._ElementTree) -> bytes:
    return etree.tostring(tree if tree.docinfo.doctype else tree.getroot(),
                          xml_declaration=True, encoding="UTF-8",
                          standalone=tree.docinfo.standalone)


def _remove(el: etree._Element) -> None:
    parent = el.getparent()
    parent.remove(el)
    wrapper = parent.getparent()
    # len() counts every child, which is slow for each removed element
    if (parent.tag == f"{{{NS_MC}}}Choice"
            and next(iter(parent), None) is None
            and wrapper is not None and wrapper[0] is wrapper[-1]
            and wrapper.getparent() is not None):
        wrapper.getparent().remove(wrapper)


def _clean_note_prefix(note: etree._Element, tag: str,
                       authors: dict[str, int], lengths: set[int]) -> bool:
    first = next(note.iter(tag), None)
    text = "" if first is None else first.text or ""
    names = [text[:end] for end, ch in enumerate(text)
             if ch == ":" and end in lengths and text[:end] in authors]
    if not names:
        return False
    name = min(names, key=authors.__getitem__)
    first.text = "Author" + text[len(name):]
    return True


def _clean_xml(data: bytes, role: str) -> bytes:
    tree, changed = _xml_tree(data)
    root = tree.getroot()
    changed |= _strip_notes(root)
    drop = []
    authors: dict[str, int] = {}
    lengths: set[int] = set()
    views = people = 0
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        ns, local = _split(el.tag)
        if el is not root and _is_removable(el, role):
            drop.append(el)
            continue
        if local == "author" and ns in NS_SS and len(el) == 0:
            author = (el.text or "").strip()
            if author not in ANONYMOUS:
                authors.setdefault(author, len(authors))
                lengths.add(len(author))
            if author and not THREAD_AUTHOR_RE.fullmatch(author):
                people += 1
                new = "Author" if people == 1 else f"Author {people}"
                changed |= el.text != new
                el.text = new
        if local == "comment" and ns in NS_SS:
            changed |= _clean_note_prefix(el, f"{{{ns}}}t", authors,
                                          lengths)
        if _is_view(ns, local):
            views += 1
            changed |= el.get("name") != f"View {views}"
            el.set("name", f"View {views}")
        if (local == "scenario" and ns in NS_SS and el.get("user")
                and el.get("user") in el.get("comment", "")):
            del el.attrib["comment"]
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
                    or alocal == "dateUtc"
                    or _is_pivot_attr(ns, local, alocal)
                    or (local == "pageSetup" and alocal == "id"
                        and ns in NS_SS)
                    or _user_label(ns, local, alocal)
                    or _removed_value(ns, local, alocal)):
                del el.attrib[key]
                changed = True
                continue
            elif _is_description(local, alocal):
                new = _without_path(el.attrib[key], alocal)
            else:
                continue
            if el.attrib[key] != new:
                el.attrib[key] = new
                changed = True
    for el in drop:
        _remove(el)
        changed = True
    return _serialize(tree) if changed else data


def _clean_custom(data: bytes) -> bytes:
    try:
        root = _xml_tree(data)[0].getroot()
    except etree.XMLSyntaxError:
        return CUSTOM_EMPTY
    _strip_notes(root)
    others = [el for el in root if not isinstance(el.tag, str)
              or not el.get("name", "").startswith(LABEL_PREFIX)]
    if len(others) == len(root):
        return CUSTOM_EMPTY
    for el in others:
        root.remove(el)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8",
                          standalone=True)


def _drop_part_refs(data: bytes, dropped: set[str]) -> bytes:
    try:
        root = _xml_tree(data)[0].getroot()
    except etree.XMLSyntaxError:
        return data
    drop = []
    for el in root:
        if isinstance(el.tag, str):
            target = _rel_target(el.get("Target") or el.get("PartName", ""))
            if target.startswith(SIGNATURE_DIR) or target in dropped:
                drop.append(el)
    if not drop:
        return data
    for el in drop:
        root.remove(el)
    tree = root.getroottree()
    return etree.tostring(tree, xml_declaration=True, encoding="UTF-8",
                          standalone=tree.docinfo.standalone)


def _clean_part(name: str, kind: str, data: bytes, linked: set[str],
                notes: list[str], budget: PixelBudget) -> bytes:
    if _is_custom_data(name, kind, linked) or _part_name(name) == LABEL_PART:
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
        stripped = lossless_jpeg(data, rotated=True)
        if stripped is not None:
            return stripped
        try:
            return rebuild_image_bytes(data, budget)
        except (OSError, ValueError, SyntaxError, EOFError,
                Image.DecompressionBombError) as e:
            notes.append(f"{REBUILD_FAILED} {name}: {e}")
    return data


@_reported_as("damaged Office file", OFFICE_ERRORS)
def clean_office(data: bytes) -> tuple[bytes, list[str]]:
    zf = _open_office(data)
    roles = _package_roles(zf)
    ctypes = _content_types(zf)
    linked = _linked_parts(zf, "/customXml")
    dropped = (_thumbnails(zf, ctypes) | _recipient_lists(zf)
               | _linked_parts(zf, "/changesInfo")
               | _linked_parts(zf, "/revisionInfo") | _printer_parts(zf))
    notes: list[str] = []
    signed = False
    budget = PixelBudget()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename
            lower = _part_name(name)
            if lower.startswith(SIGNATURE_DIR):
                signed = True
                continue
            if lower in dropped:
                continue
            data = zf.read(info)
            kind = _part_kind(name, roles.get(lower), ctypes.get(name, ""),
                              data)
            part = _clean_part(name, kind, data, linked, notes,
                               budget)
            if lower in ("_rels/.rels", "[content_types].xml"):
                part = _drop_part_refs(part, dropped)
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
        kind = _part_kind(info.filename, roles.get(_part_name(info.filename)),
                          ctypes.get(info.filename, ""), part)
        root = None
        if kind in ("xml", "core", "app", "custom"):
            try:
                root = _parse_xml(part)
            except ElementTree.ParseError:
                root = None
        if root is not None:
            hay = {v.strip() for el in root.iter()
                   for v in el.attrib.values()}
            if kind != "xml":
                hay |= {(el.text or "").strip() for el in root.iter()}
            hits = targets & hay
            ns, local = _split(root.tag)
            if local == "comments" and ns in NS_SS:
                notes = "\n".join("".join(el.itertext())
                                  for el in root.iter(f"{{{ns}}}text"))
                hits |= {v for v in targets if v in notes}
        else:
            hits = {v for v in targets if v.encode("utf-8") in part
                    or v.encode("utf-16-le") in part}
        found += [f"Identity value '{v}' still present in {info.filename}"
                  for v in sorted(hits)]
    return found


_pdf_budget = threading.local()


def _metered(decode: Callable[..., bytes]) -> Callable[..., bytes]:
    @functools.wraps(decode)
    def metered(*args: Any, **kwargs: Any) -> bytes:
        left = getattr(_pdf_budget, "left", None)
        if left is None:
            return decode(*args, **kwargs)
        if left <= 0:
            raise LimitReachedError("PDF expands to an unsafe size")
        used = MAX_STREAM_BYTES
        try:
            out = decode(*args, **kwargs)
            used = len(out)
        except Exception as e:
            if not isinstance(e, LimitReachedError):
                used = 0
            raise
        finally:
            _pdf_budget.left = left - used
        return out
    return metered


for _filter in (ASCII85Decode, ASCIIHexDecode, BrotliDecode, FlateDecode,
                LZWDecode, RunLengthDecode):
    _filter.decode = staticmethod(_metered(_filter.decode))


def _within_pdf_budget(func: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(func)
    def limited(*args: Any) -> Any:
        _pdf_budget.left = MAX_PDF_BYTES
        problem = None
        try:
            result = func(*args)
        except Exception as e:
            problem = e
        spent = _pdf_budget.left <= 0
        _pdf_budget.left = None
        if spent:
            raise ValueError("PDF expands to an unsafe size") from problem
        if problem is not None:
            raise problem
        return result
    return limited


def _pdf_reader(data: bytes) -> PdfReader:
    try:
        reader = PdfReader(io.BytesIO(data))
        encrypted = reader.is_encrypted
        _ = len(reader.pages)
    except FileNotDecryptedError as e:
        raise ValueError("password-protected PDFs are not supported") from e
    except DependencyError as e:
        raise ValueError("encrypted PDFs are not supported") from e
    except (PdfReadError, ValueError, KeyError, TypeError) as e:
        raise ValueError(f"damaged or unsupported PDF: {e}") from e
    if encrypted:
        raise ValueError("PDFs with restrictions, for example on printing "
                         "or copying, are not supported")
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


def _walk(root: Any, skip: tuple[str, ...] = ()
          ) -> Iterator[DictionaryObject]:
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
            stack.extend(v for k, v in obj.items() if k not in skip)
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
        names = [str(_resolved(f)) for f in filt]
    else:
        names = [str(filt)]
    return [FILTER_NAMES.get(name, name) for name in names]


def _jpeg_data(obj: Any) -> bytes | None:
    filters = _filters(obj)
    if filters == ["/DCTDecode"]:
        return StreamObject.get_data(obj)
    if not filters or filters[-1] != "/DCTDecode" or (
            "/DCTDecode" in filters[:-1]):
        return None
    # pypdf does not decode the short names
    obj[NameObject("/Filter")] = ArrayObject(map(NameObject, filters))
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


def _review_state(obj: DictionaryObject) -> str | None:
    return str(_value(obj, "/State", "")) if "/StateModel" in obj else None


def _tree_pages(pdf: PdfReader | PdfWriter) -> set[int]:
    return {page.indirect_reference.idnum for page in pdf.pages
            if page.indirect_reference is not None}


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
    for part in text.split("<dc:creator>")[1:]:
        block, closed, _ = part.partition("</dc:creator>")
        if closed:
            values |= {v.strip() for v in XMP_LI_RE.findall(block)
                       if v.strip()}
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


def _is_captured_kind(obj: DictionaryObject) -> bool:
    return (_value(obj, "/Type") in ("/Page", "/Template")
            or _value(obj, "/Subtype") == "/Image")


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
    if "/JS" in obj:
        result.unchecked.append(f"JavaScript (object {idnum}) not inspected")
    if "/XFA" in obj:
        result.unchecked.append(f"XFA form data (object {idnum}) not "
                                f"inspected")
    if "/SpiderInfo" in obj or (_is_captured_kind(obj) and any(
            key in obj for key in WEB_CAPTURE_KEYS)):
        result.findings.append("Web capture information")
    counts["page thumbnail"] += (_value(obj, "/Type") == "/Page"
                                 and "/Thumb" in obj)
    counts["layer creator record"] += "/CreatorInfo" in obj
    counts["layer user record"] += "/User" in _layer_usage(obj)
    if "/OutputConditionIdentifier" in obj or str(
            _value(obj, "/S")).startswith("/GTS_"):
        texts = [str(_value(obj, key, "")).strip() for key in COLOR_TEXT_KEYS]
        named = [t for t in texts if not COLOR_NAME_RE.fullmatch(t)]
        if named:
            result.findings.append(f"Color profile text (object {idnum}): "
                                   f"{_short('; '.join(named))} (retained)")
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
    state = _review_state(obj)
    if state is not None and ("/RC" in obj or str(
            _value(obj, "/Contents", state)) != state):
        result.findings.append(f"Review status text: "
                               f"{_short(str(_value(obj, '/Contents', '')))}")
    if _value(obj, "/AFRelationship") == "/C2PA_Manifest":
        result.findings.append("C2PA manifest (retained)")
    if target := _file_target(obj):
        result.findings.append(f"Link to a local file: {_short(target)} "
                               f"(retained)")
    if _is_annot(obj):
        counts["annotation dates"] += sum(k in obj for k in ANNOT_DATES)
        counts["annotation ID"] += "/NM" in obj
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
    elif _value(obj, "/Subtype") == "/Image" and (
            unknown := [f for f in filters if f not in KNOWN_FILTERS]):
        result.unchecked.append(f"Embedded image (object {idnum}, filter "
                                f"{_short(' '.join(unknown))}) not inspected")


def _file_target(obj: DictionaryObject) -> str:
    if _value(obj, "/S") not in FILE_ACTIONS:
        return ""
    target = _value(obj, "/F")
    if target is None:
        target = _value(obj, "/Win")
    if isinstance(target, DictionaryObject):
        target = _value(target, "/UF") or _value(target, "/F")
    text = str(target or "")
    return "" if WEB_TARGET_RE.match(text) or LOCAL_PATH_RE.search(
        text) else text


def _layer_usage(obj: DictionaryObject) -> DictionaryObject:
    usage = (_value(obj, "/Usage") if _value(obj, "/Type") == "/OCG"
             else None)
    return usage if isinstance(usage, DictionaryObject) else (
        DictionaryObject())


def _content_groups(root: DictionaryObject) -> Iterator[list[StreamObject]]:
    seen: set[tuple[int, ...]] = set()
    for obj in _walk(root):
        groups: list[list[Any]] = []
        if _value(obj, "/Type") == "/Page":
            contents = _value(obj, "/Contents")
            groups = [list(contents) if isinstance(contents, ArrayObject)
                      else [contents]]
        elif (_value(obj, "/Subtype") == "/Form"
                or _value(obj, "/PatternType") == 1):
            groups = [[obj]]
        elif _value(obj, "/Subtype") == "/Type3":
            glyphs = _value(obj, "/CharProcs")
            if isinstance(glyphs, DictionaryObject):
                groups = [[glyph] for glyph in glyphs.values()]
        for group in groups:
            streams = [part for part in map(_resolved, group)
                       if isinstance(part, StreamObject)]
            key = tuple(map(id, streams))
            if streams and key not in seen:
                seen.add(key)
                yield streams


def _content_data(stream: StreamObject) -> bytes | None:
    try:
        return stream.get_data()
    except (PdfReadError, LimitReachedError, ValueError, TypeError,
            NotImplementedError):
        return None


def _group_data(streams: list[StreamObject]) -> list[bytes] | None:
    parts: list[bytes] = []
    size = 0
    for stream in streams:
        data = _content_data(stream)
        size += 0 if data is None else len(data)
        if data is None or size > MAX_CONTENT_BYTES:
            return None
        parts.append(data)
    return parts


def _find_comments(data: bytes) -> tuple[list[tuple[int, int]], bytes] | None:
    comments: list[tuple[int, int]] = []
    if b"%" not in data:
        return comments, b""
    pos = depth = opened = 0
    for _ in range(MAX_CONTENT_TOKENS):
        token = CONTENT_TOKEN_RE.search(data, pos)
        if token is None:
            return comments, data[opened:] if depth else b""
        pos = token.end()
        if token[0] == b"(":
            opened = opened if depth else pos
            depth += 1
        elif token[0] == b")":
            depth = max(0, depth - 1)
        elif depth or token[0].startswith(b"\\"):
            continue
        elif token[0] == b"%":
            pos = LINE_RE.match(data, pos).end()
            comments.append((token.start(), pos))
        else:
            return comments, data[pos:]
    return None


def _late_comments(data: bytes) -> list[bytes]:
    return [m[1] for m in LATE_COMMENT_RE.finditer(data)
            if m[2] is not None]


def _count_inline_jpegs(data: bytes) -> int:
    found = 0
    begin = jpeg = -sys.maxsize
    for token in INLINE_IMAGE_RE.finditer(data):
        if token[0] == b"BI":
            begin = token.end()
        elif token[0].startswith(b"/"):
            if token.start() - begin <= MAX_INLINE_GAP:
                jpeg = token.end()
        elif token[0] != b"ID":
            begin = jpeg = -sys.maxsize
        elif token.start() - jpeg <= MAX_INLINE_GAP:
            found += 1
            begin = jpeg = -sys.maxsize
    return found


def _scan_content(root: DictionaryObject) -> ContentScan:
    result = ContentScan()
    skipped: set[int] = set()
    for streams in _content_groups(root):
        parts = _group_data(streams)
        data = None if parts is None else b"\n".join(parts)
        found = None if data is None else _find_comments(data)
        if found is None:
            result.unread += 1
            skipped.update(map(id, streams))
            result.streams += streams
            continue
        result.retained += _late_comments(found[1])
        if b"/DCT" in data:
            result.inline_jpegs += _count_inline_jpegs(data)
        spans = iter([*found[0], (sys.maxsize, sys.maxsize)])
        begin, end = next(spans)
        start = 0
        for stream, part in zip(streams, parts, strict=True):
            own: set[tuple[int, int]] = set()
            while begin < start + len(part):
                own.add((begin - start, end - start))
                begin, end = next(spans)
            start += len(part) + 1
            before = result.comments.get(id(stream))
            if before is not None:
                result.retained += [part[a + 1:b]
                                    for a, b in before[2] - own]
                own &= before[2]
            result.comments[id(stream)] = (stream, part, own)
    for key in skipped:
        result.comments.pop(key, None)
    return result


def _inspect_content(root: DictionaryObject, result: Inspection) -> None:
    scan = _scan_content(root)
    removable = [_short(data[a + 1:b].decode("latin1"))
                 for _, data, spans in scan.comments.values()
                 for a, b in sorted(spans)]
    retained = [_short(c.decode("latin1")) for c in scan.retained]
    if removable:
        result.findings.append(f"{_count(len(removable), 'comment')} in page "
                               f"content: {_listing(removable)}")
    if retained:
        result.findings.append(f"{_count(len(retained), 'comment')} in page "
                               f"content that may be picture or text data: "
                               f"{_listing(retained)} (retained)")
    if scan.inline_jpegs:
        result.unchecked.append(f"{_count(scan.inline_jpegs, 'JPEG image')} "
                                f"inside page code (not inspected)")
    if scan.unread:
        result.unchecked.append(f"{_count(scan.unread, 'page content item')} "
                                f"could not be decoded or parsed")


def _clean_content(root: DictionaryObject) -> None:
    for stream, data, spans in _scan_content(root).comments.values():
        if not spans:
            continue
        kept: list[bytes] = []
        start = 0
        for begin, end in sorted(spans):
            kept.append(data[start:begin])
            start = end
        kept.append(data[start:])
        stream.pop("/DecodeParms", None)
        stream.pop("/DL", None)
        stream[NameObject("/Filter")] = NameObject("/FlateDecode")
        StreamObject.set_data(stream, zlib.compress(b"".join(kept)))


def _inspect_custom_keys(root: DictionaryObject, result: Inspection) -> None:
    result.findings += [f"Custom data {key} on the document (retained)"
                        for key in root if key not in CATALOG_KEYS
                        and not (key in DEFAULT_COLORS and isinstance(
                            _value(root, key), ArrayObject))]
    pages = Counter(key for obj in _walk(root)
                    if _value(obj, "/Type") == "/Page"
                    for key in obj if key not in PAGE_KEYS)
    result.findings += [f"Custom data {key} on {_count(n, 'page')} (retained)"
                        for key, n in sorted(pages.items())]
    for obj in _walk(root, PRIVATE_KEYS):
        if obj is root or _value(obj, "/Type") == "/Page":
            continue
        for key, raw in obj.items():
            value = _resolved(raw)
            if (isinstance(value, (TextStringObject, ByteStringObject))
                    and CUSTOM_KEY_RE.fullmatch(key)):
                result.findings.append(f"Custom data {key}: "
                                       f"{_short(str(value))} (retained)")


def _has_attachments(root: DictionaryObject) -> bool:
    return any("/EF" in obj or _value(obj, "/Type") == "/EmbeddedFile"
               for obj in _walk(root))


def _noun(n: int, word: str) -> str:
    return word if n == 1 else f"{word}s"


def _count(n: int, word: str) -> str:
    return f"{n} {_noun(n, word)}"


@_reported_as("damaged or unsupported PDF", PDF_ERRORS)
@_within_pdf_budget
def inspect_pdf(data: bytes) -> Inspection:
    reader = _pdf_reader(data)
    result = Inspection()
    counts: Counter[str] = Counter()
    objects = list(_pdf_objects(reader))
    xmp_targets = _metadata_targets(objects)
    for ref, obj in objects:
        for item in _nested(obj):
            _inspect_pdf_object(ref, item, result, counts, xmp_targets)
        result.findings += [
            f"File path in object {ref[0]}: {_short(s)} (retained)"
            for s in _pdf_text(obj) if isinstance(s, TextStringObject)
            and " ".join(s.split()).isprintable()
            and LOCAL_PATH_RE.search(s)]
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
    pages = _tree_pages(reader)
    deleted = sum(ref in reachable and ref[0] not in pages
                  and isinstance(obj, DictionaryObject)
                  and _value(obj, "/Type") == "/Page"
                  for ref, obj in objects)
    if deleted:
        result.findings.append(f"{_count(deleted, 'deleted page')} still "
                               f"stored in the file")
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
        if isinstance(first, TextStringObject):
            raw = first.get_original_bytes()
        else:
            raw = (bytes(first) if isinstance(first, bytes)
                   else str(first).encode("utf-8", "replace"))
        result.findings.append(f"File identifier /ID: {raw.hex()[:32]}")
    for key, count in sorted(counts.items()):
        if key.startswith("author:"):
            result.findings.append(f"Annotation author: {key[7:]} "
                                   f"({count})")
    if counts["annotation dates"]:
        result.findings.append(f"{counts['annotation dates']} annotation "
                               f"dates")
    result.findings += [_count(counts[key], key) for key in COUNTED_RECORDS
                        if counts[key]]
    if counts["last modified"]:
        result.findings.append(f"{_count(counts['last modified'], 'object')}"
                               f" with a last-modified timestamp")
    if counts["metadata references"]:
        result.findings.append(
            f"{_count(counts['metadata references'], 'object')} "
            f"referencing XMP metadata")
    names = _value(reader.root_object, "/Names")
    if isinstance(names, DictionaryObject) and any(
            key in names for key in WEB_CAPTURE_TREES):
        result.findings.append("Web capture sources")
    if "/DSS" in reader.root_object:
        result.findings.append("Document security store (signature "
                               "certificates)")
    _inspect_custom_keys(reader.root_object, result)
    _inspect_content(reader.root_object, result)
    if _has_attachments(reader.root_object):
        result.unchecked.append("Embedded file attachments (not inspected)")
    return result


@_reported_as("damaged or unsupported PDF", PDF_ERRORS)
@_within_pdf_budget
def clean_pdf(data: bytes) -> tuple[bytes, list[str]]:
    reader = _pdf_reader(data)
    writer = PdfWriter(clone_from=reader)
    writer.metadata = None
    writer.xmp_metadata = None
    writer._file_identifiers = None
    notes: list[str] = []
    root = writer.root_object
    removed = [root.pop(key, None) for key in SIG_ROOT_KEYS]
    signed = any(item is not None for item in removed)
    names = _value(root, "/Names")
    if isinstance(names, DictionaryObject):
        for key in WEB_CAPTURE_TREES:
            names.pop(key, None)
    pages = _tree_pages(writer)
    for index, obj in enumerate(writer._objects):
        if (isinstance(obj, DictionaryObject) and index + 1 not in pages
                and _value(obj, "/Type") == "/Page"):
            obj.clear()
    for obj in _walk(root):
        if _value(obj, "/FT") == "/Sig" and "/V" in obj:
            obj.pop("/V")
            for part in (obj, *_value(obj, "/Kids", ())):
                _resolved(part).pop("/AP", None)
            signed = True
        for key in PRIVATE_KEYS:
            obj.pop(key, None)
        if _is_info_dict(obj):
            for key in INFO_KEYS & set(obj.keys()):
                if isinstance(_value(obj, key),
                              (TextStringObject, ByteStringObject)):
                    obj.pop(key)
            obj.pop("/MetaData", None)
        if _value(obj, "/Type") == "/Page":
            obj.pop("/Thumb", None)
        if _is_captured_kind(obj):
            for key in WEB_CAPTURE_KEYS:
                obj.pop(key, None)
        _layer_usage(obj).pop("/User", None)
        if _is_markup_annot(obj) and "/T" in obj:
            obj[NameObject("/T")] = TextStringObject("Author")
        state = _review_state(obj)
        if state is not None:
            obj.pop("/RC", None)
            obj[NameObject("/Contents")] = TextStringObject(state)
        if _is_annot(obj):
            for key in (*ANNOT_DATES, "/NM"):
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
    _clean_content(root)
    _drop_unreachable(writer)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue(), notes


def _pdf_text(obj: Any) -> Iterator[TextStringObject | ByteStringObject]:
    stack = [obj]
    while stack:
        item = stack.pop()
        if isinstance(item, (TextStringObject, ByteStringObject)):
            yield item
        elif isinstance(item, DictionaryObject):
            stack.extend(v for k, v in item.items() if k not in CONTENT_KEYS)
        elif isinstance(item, ArrayObject):
            stack.extend(item)


@_reported_as("damaged or unsupported PDF", PDF_ERRORS)
@_within_pdf_budget
def pdf_value_residuals(data: bytes, values: set[str]) -> list[str]:
    targets = _targets(values)
    if not targets:
        return []
    reader = _pdf_reader(data)
    objects = list(_pdf_objects(reader))
    xmp_targets = _metadata_targets(objects)
    found = []
    for ref, obj in objects:
        hits = targets & {str(s).strip() for s in _pdf_text(obj)}
        if _is_xmp_stream(ref, obj, xmp_targets):
            text = _stream_text(obj)
            hits |= {v for v in targets if v in text}
        found += [f"Identity value '{v}' still present in object {ref[0]}"
                  for v in sorted(hits)]
    return found
