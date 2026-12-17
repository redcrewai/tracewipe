import importlib
from collections.abc import Iterator
from types import ModuleType
from lxml import etree
from tracewipe import documents

SPACE = b" \t\r\n"
BEFORE_ROOT = SPACE + b"\xef\xbb\xbf\xfe\xff\x00"
CHUNK = 65536
MAX_DEPTH = 1000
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


def inspect(repo: ModuleType | None, data: bytes) -> documents.Inspection:
    module = _module(repo)
    tree = parse(data)
    text = etree.tostring(tree, encoding="UTF-8")
    result = documents.Inspection()
    for line in module.inspect_svg(text)[2]:
        target = (result.unchecked if line.startswith("svg decode note")
                  else result.findings)
        target.append(line)
    if b"data:image/svg" in text.lower():
        result.unchecked.append("SVG image embedded in the drawing")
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
    result.findings += [f"Comment: {_short(c.text)}"
                        for c in _comments(tree)]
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
    notes = []
    metadata = _metadata(tree)
    if metadata:
        _strip_metadata(tree)
        notes.append(f"removed {len(metadata)} metadata element(s)")
    for el, key, namespace in list(_attributes(tree)):
        value = el.attrib[key]
        if namespace in METADATA_NS:
            del el.attrib[key]
        elif (value.lstrip()[:5].lower() == "data:"
              and ";base64" in value.partition(",")[0].lower()):
            el.attrib[key] = "".join(value.split())
    etree.cleanup_namespaces(tree, keep_ns_prefixes=list({
        prefix for el in tree.iter(etree.Element)
        for prefix, uri in el.nsmap.items()
        if prefix and uri not in METADATA_NS}))
    if tree.docinfo.doctype:
        tree.docinfo.clear()
        notes.append("resolved entities and removed the DOCTYPE")
    cleaned, actions = module.clean_svg(
        etree.tostring(tree, encoding="UTF-8"))
    parse(cleaned)
    return cleaned, notes + [a for a in actions
                             if a != "no SVG metadata removed"]
