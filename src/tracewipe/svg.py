import base64
import binascii
import importlib
import itertools
import re
import sys
from collections.abc import Iterator
from types import ModuleType
from urllib.parse import unquote_to_bytes
from lxml import etree
from PIL import Image
from tracewipe import containers, documents

SPACE = b" \t\r\n"
BEFORE_ROOT = SPACE + b"\xef\xbb\xbf\xfe\xff\x00"
CHUNK = 65536
MAX_DEPTH = 1000
MAX_OUTSIDE = 10_000
SHOWN_NAMES = 12
SVG_NS = "http://www.w3.org/2000/svg"
METADATA_NS = {"http://www.w3.org/1999/02/22-rdf-syntax-ns#",
               "http://purl.org/dc/elements/1.1/",
               "http://purl.org/dc/terms/",
               "http://creativecommons.org/ns#",
               "http://web.resource.org/cc/",
               "http://c2pa.org/manifest",
               "adobe:ns:meta/"}
METADATA_TAGS = ("{}metadata", f"{{{SVG_NS}}}metadata",
                 *(f"{{{uri}}}*" for uri in METADATA_NS))
CONTENT_NS = {None, SVG_NS, "http://www.w3.org/1999/xlink",
              "http://www.w3.org/XML/1998/namespace",
              "http://www.w3.org/1999/xhtml",
              "http://www.w3.org/1998/Math/MathML"}
DATA_URI = r"data:[^,'\"()<>]{0,200};base64,"
DATA_URI_RE = re.compile(DATA_URI.encode() + rb"([A-Za-z0-9+/=%\s]+)", re.I)
IMAGE_URI_RE = re.compile(rb"data:image/(?!svg)", re.I)
DATA_TEXT_RE = re.compile(DATA_URI + r"[A-Za-z0-9+/=%\s]+", re.I)
CSS_TOKEN_RE = re.compile(
    r"\"(?:\\.|[^\"\\])*+\\?(?:\"|\Z)"
    r"|'(?:\\.|[^'\\])*+\\?(?:'|\Z)"
    r"|url\((?!\s*[\"'])(?:\\.|[^)\\])*+\\?(?:\)|\Z)"
    r"|/\*(.*?)(?:\*/|\Z)", re.I | re.S)
CSS_ESCAPE_RE = re.compile(
    r"\\(?:([0-9a-f]{1,6})(?:\r\n|[ \t\r\n\f])?|\r\n|[\r\n\f]|(.))", re.I)
CSS_ADDRESS_RE = re.compile(r"(url\(|[\"'])(.*?)([)\"'])?", re.I | re.S)
ADDRESS_BREAKS = str.maketrans("", "", "\t\n\r")
ADDRESS_ENDS = "".join(map(chr, range(33)))
IMAGE_ADDRESS_RE = re.compile(r"data:image/(?!svg)", re.I)
UNREAD_SIGNATURES = (b"\0\0\1\0", b"\xff\x0a", b"II+\0", b"MM\0+",
                     b"\0\0\0\x0cjP  ")
SVG_ADDRESS = "data:image/svg"
MEDIA_TYPE_RE = re.compile(r"[\w.+-]+/[\w.+-]+", re.A)
BASE64_MARK_RE = re.compile(r"; *base64\s*\Z", re.I)
DOCTYPES = tuple("<!DOCTYPE".encode(encoding) for encoding in (
    "ascii", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"))


class _RootName:
    name = ""

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        self.name = self.name or etree.QName(tag).localname

    def close(self) -> str:
        return self.name


def _parser(data: bytes, target: _RootName | None = None) -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities="internal", no_network=True, load_dtd=False,
        strip_cdata=False, target=target,
        huge_tree=not any(mark in data for mark in DOCTYPES))


def is_svg(data: bytes) -> bool:
    if not data.lstrip(BEFORE_ROOT).startswith(b"<"):
        return False
    data = data.lstrip(SPACE)
    root = _RootName()
    parser = _parser(data, root)
    try:
        for start in range(0, len(data), CHUNK):
            parser.feed(data[start:start + CHUNK])
            if root.name:
                break
    except etree.XMLSyntaxError:
        pass
    return root.name == "svg"


def parse(data: bytes) -> etree._ElementTree:
    data = data.lstrip(SPACE)
    try:
        tree = etree.fromstring(data, _parser(data)).getroottree()
    except etree.XMLSyntaxError as e:
        raise ValueError(f"not a valid SVG: {e}") from e
    if etree.QName(tree.getroot()).localname != "svg":
        raise ValueError("not a valid SVG: the root element is not <svg>")
    root = tree.getroot()
    outside = itertools.chain(root.itersiblings(preceding=True),
                              root.itersiblings())
    if next(itertools.islice(outside, MAX_OUTSIDE, None), None) is not None:
        raise ValueError(f"SVG has too many comments and processing "
                         f"instructions outside the drawing (limit "
                         f"{MAX_OUTSIDE:,})")
    depth = 0
    for event, _ in etree.iterwalk(tree, events=("start", "end")):
        depth += 1 if event == "start" else -1
        if depth > MAX_DEPTH:
            raise ValueError(f"SVG elements are nested too deeply (more "
                             f"than {MAX_DEPTH:,} levels)")
    return tree


def is_valid(data: bytes) -> bool:
    try:
        parse(data)
    except ValueError:
        return False
    return True


def _module(repo: ModuleType | None) -> ModuleType:
    if repo is None:
        raise ValueError("SVG files need watermarks-remover, which could "
                         "not be loaded")
    try:
        return importlib.import_module("container_meta")
    except ImportError as e:
        raise ValueError(f"SVG support could not be loaded from "
                         f"watermarks-remover: {e}") from e


def _metadata(tree: etree._ElementTree) -> list[etree._Element]:
    found: list[etree._Element] = []
    inside: set[etree._Element] = set()
    for el in tree.getroot().iterdescendants(etree.Element):
        name = etree.QName(el)
        if el.getparent() in inside:
            inside.add(el)
        elif (name.namespace in METADATA_NS
              or (name.localname == "metadata"
                  and name.namespace in (None, SVG_NS))):
            inside.add(el)
            found.append(el)
    return found


def _attributes(tree: etree._ElementTree
                ) -> Iterator[tuple[etree._Element, str, str | None]]:
    for el in tree.iter(etree.Element):
        for key in el.attrib:
            yield el, key, etree.QName(key).namespace


def _label(el: etree._Element, tag: str) -> str:
    name = etree.QName(tag)
    prefix = next((p for p, uri in el.nsmap.items()
                   if p and uri == name.namespace), None)
    return f"{prefix}:{name.localname}" if prefix else name.localname


def _short(text: str) -> str:
    return " ".join(text.split())[:80]


def _strip_metadata(tree: etree._ElementTree) -> None:
    etree.strip_elements(tree, *METADATA_TAGS, with_tail=False)


def _comments(tree: etree._ElementTree) -> Iterator[etree._Comment]:
    root = tree.getroot()
    yield from root.itersiblings(etree.Comment, preceding=True)
    yield from root.iter(etree.Comment)
    yield from root.itersiblings(etree.Comment)


def _instructions(tree: etree._ElementTree
                  ) -> Iterator[etree._ProcessingInstruction]:
    root = tree.getroot()
    for pi in root.itersiblings(etree.PI, preceding=True):
        if pi.target != "xml-stylesheet":
            yield pi
    yield from root.iter(etree.PI)
    yield from root.itersiblings(etree.PI)


def _strip_instructions(tree: etree._ElementTree) -> int:
    root = tree.getroot()
    found = list(_instructions(tree))
    for pi in found:
        if pi.getparent() is None:
            pi.tail = None
            root.append(pi)
    etree.strip_elements(root, etree.PI, with_tail=False)
    return len(found)


def _styles(tree: etree._ElementTree) -> Iterator[etree._Element]:
    for el in tree.iter(etree.Element):
        if etree.QName(el).localname == "style" and el.text:
            yield el


def _style_comments(css: str) -> list[str]:
    return [m[1] for m in CSS_TOKEN_RE.finditer(css) if m[1]]


def _decode(encoded: bytes) -> bytes | None:
    raw = b"".join(unquote_to_bytes(encoded).split()).rstrip(b"=")
    try:
        return base64.b64decode(raw + b"=" * (-len(raw) % 4))
    except binascii.Error:
        return None


def _css_text(css: str) -> str:
    def character(match: re.Match[str]) -> str:
        if match[1] is None:
            return match[2] or ""
        code = int(match[1], 16)
        return (chr(code) if code < 0xD800 or 0xDFFF < code <= sys.maxunicode
                else "\ufffd")

    return CSS_ESCAPE_RE.sub(character, css)


def _looks_like_image(data: bytes) -> bool:
    if data.startswith(b"BM"):  # also the start of ordinary words
        return data[15:18] == b"\0\0\0"
    return (data.startswith(containers.SIGNATURES + UNREAD_SIGNATURES)
            or data[:2] == b"\0\0" and data[4:8] == b"ftyp")


def _is_plain(address: str) -> bool:
    return (DATA_TEXT_RE.fullmatch(address) is not None
            and not any(c in address for c in "\t\n\r"))


def _plain_address(address: str) -> str | None:
    """The usual form of a data: address that browsers show as an image."""
    head, _, body = address.translate(ADDRESS_BREAKS).strip(
        ADDRESS_ENDS).partition(",")
    if head[:5].lower() != "data:":
        return None
    image = unquote_to_bytes(body.partition("#")[0])
    if BASE64_MARK_RE.search(head):
        raw = b"".join(image.split()).rstrip(b"=")
        try:
            image = base64.b64decode(raw + b"=" * (-len(raw) % 4),
                                     validate=True)
        except binascii.Error:
            return None
    if not _looks_like_image(image):
        return None
    media_type = MEDIA_TYPE_RE.match(head, 5)
    return (f"data:{media_type[0] if media_type else ''};base64,"
            f"{base64.b64encode(image).decode()}")


def _plain_token(match: re.Match[str]) -> str:
    if match[1] is not None:
        return match[0]
    start, address, end = CSS_ADDRESS_RE.fullmatch(match[0]).groups("")
    if _is_plain(address.strip()):
        return match[0]
    plain = _plain_address(_css_text(address))
    return match[0] if plain is None else start + plain + end


def _plain_text(text: str, css: bool) -> tuple[str, int]:
    """The text with usual image addresses, and how many stay unread."""
    if "data:" not in text.lower() and not any(
            c in text for c in "\\\t\n\r"):
        return text, 0
    if css:
        text = CSS_TOKEN_RE.sub(_plain_token, text)
        shown = _css_text(text)
    else:
        if not _is_plain(text):
            text = _plain_address(text) or text
        shown = text
    shown = shown.translate(ADDRESS_BREAKS)
    images = len(IMAGE_ADDRESS_RE.findall(shown)) + (
        SVG_ADDRESS in shown.lower() and SVG_ADDRESS not in text.lower())
    read = sum(IMAGE_ADDRESS_RE.match(m[0]) is not None
               for m in DATA_TEXT_RE.finditer(text))
    return text, max(0, images - read)


def _read_addresses(tree: etree._ElementTree) -> int:
    unread = 0
    for el, key, _ in _attributes(tree):
        value = el.attrib[key]
        plain, left = _plain_text(
            value, key == "style" or "url(" in value.lower())
        unread += left
        if plain != value:
            el.attrib[key] = plain
    for el in _styles(tree):
        plain, left = _plain_text(el.text, True)
        unread += left
        if plain != el.text:
            el.text = plain
    return unread


def _check_embedded(text: bytes, result: documents.Inspection) -> None:
    for match in DATA_URI_RE.finditer(text):
        image = _decode(match[1])
        left = containers.residuals(image) if image else None
        if left:
            result.findings.append(f"Embedded image: "
                                   f"{', '.join(left)[:200]}")
        elif left is None and (IMAGE_URI_RE.match(match[0]) or (
                image and _looks_like_image(image))):
            result.unchecked.append("Embedded image (structure not "
                                    "recognized)")


def _clean_embedded(text: bytes, notes: list[str]) -> bytes:
    budget = documents.PixelBudget()

    def rebuilt(match: re.Match[bytes]) -> bytes:
        image = _decode(match[1])
        if not image or not containers.residuals(image):
            return match[0]
        try:
            new = (documents.lossless_jpeg(image)
                   or documents.rebuild_image_bytes(image, budget))
        except (OSError, ValueError, SyntaxError, EOFError,
                Image.DecompressionBombError) as e:
            notes.append(f"{documents.REBUILD_FAILED}: {e}")
            return match[0]
        prefix = match[0][:match.start(1) - match.start()]
        return prefix + base64.b64encode(new)

    return DATA_URI_RE.sub(rebuilt, text)


def _local_paths(tree: etree._ElementTree) -> Iterator[str]:
    texts = [pi.text or "" for pi in
             tree.getroot().itersiblings(etree.PI, preceding=True)]
    for el in tree.iter(etree.Element):
        texts += [el.text or "", el.tail or ""]
        texts += [value for key, value in el.attrib.items()
                  if etree.QName(key).namespace in CONTENT_NS]
    for text in texts:
        text = DATA_TEXT_RE.sub("", text)
        found = documents.LOCAL_PATH_RE.search(text)
        if found:
            yield _short(text[found.start():found.start() + 200])


def inspect(repo: ModuleType | None, data: bytes) -> documents.Inspection:
    module = _module(repo)
    tree = parse(data)
    unread = _read_addresses(tree)
    text = etree.tostring(tree, encoding="UTF-8")
    result = documents.Inspection()
    if unread:
        result.unchecked.append("Embedded image (address not recognized)")
    for line in module.inspect_svg(text)[2]:
        target = (result.unchecked if line.startswith("svg decode note")
                  else result.findings)
        target.append(line)
    if b"data:image/svg" in text.lower():
        result.unchecked.append("SVG image embedded in the drawing")
    _check_embedded(text, result)
    if source := tree.getroot().get("content"):
        result.findings.append(
            f"Embedded source of the drawing ({len(source):,} characters, "
            f"retained; can hold other pages and hidden parts)")
    metadata = _metadata(tree)
    for el in metadata:
        result.findings.append(f"Metadata element: {_label(el, el.tag)}")
        result.findings += [
            f"Metadata value {_label(sub, sub.tag)}: {_short(sub.text)}"
            for sub in el.iter(etree.Element) if (sub.text or "").strip()]
    _strip_metadata(tree)
    custom = {_label(el, el.tag) for el in tree.iter(etree.Element)
              if etree.QName(el).namespace not in CONTENT_NS}
    for el, key, namespace in _attributes(tree):
        if namespace in METADATA_NS:
            result.findings.append(f"Metadata attribute {_label(el, key)}: "
                                   f"{_short(el.attrib[key])}")
        elif namespace not in CONTENT_NS:
            custom.add(_label(el, key))
        elif key.startswith("data-"):
            custom.add(key)
    result.findings += [f"Comment: {_short(c.text)}"
                        for c in _comments(tree)]
    result.findings += [f"Style comment: {_short(comment)}"
                        for el in _styles(tree)
                        for comment in _style_comments(el.text)]
    result.findings += [f"Processing instruction {pi.target}: "
                        f"{_short(pi.text or '')}"
                        for pi in _instructions(tree)]
    result.findings += [f"File path: {path}" for path in _local_paths(tree)]
    if custom:
        names = sorted(custom)
        more = len(names) - SHOWN_NAMES
        result.findings.append(
            "Editor or custom data: " + ", ".join(names[:SHOWN_NAMES])
            + (f" and {more} more" if more > 0 else ""))
    return result


def clean(repo: ModuleType | None, data: bytes) -> tuple[bytes, list[str]]:
    module = _module(repo)
    tree = parse(data)
    _read_addresses(tree)
    notes = []
    metadata = _metadata(tree)
    if metadata:
        _strip_metadata(tree)
        notes.append(f"removed {len(metadata)} metadata element(s)")
    for el in _styles(tree):
        if comments := _style_comments(el.text):
            el.text = CSS_TOKEN_RE.sub(
                lambda m: m[0] if m[1] is None else "/**/", el.text)
            notes.append(f"removed {len(comments)} style comment(s)")
    if count := _strip_instructions(tree):
        notes.append(f"removed {count} processing instruction(s)")
    for el, key, namespace in list(_attributes(tree)):
        value = el.attrib[key]
        if namespace in METADATA_NS:
            del el.attrib[key]
        elif (value.lstrip()[:5].lower() == "data:"
              and ";base64" in value.partition(",")[0].lower()):
            el.attrib[key] = "".join(value.split())
    etree.cleanup_namespaces(tree, keep_ns_prefixes=list({
        prefix for _, (prefix, uri) in etree.iterwalk(
            tree, events=("start-ns",))
        if prefix and uri not in METADATA_NS}))
    if tree.docinfo.doctype:
        tree.docinfo.clear()
        notes.append("resolved entities and removed the DOCTYPE")
    cleaned, actions = module.clean_svg(
        etree.tostring(tree, encoding="UTF-8"))
    cleaned = _clean_embedded(cleaned, notes)
    parse(cleaned)
    return cleaned, notes + [a for a in actions
                             if a != "no SVG metadata removed"]
