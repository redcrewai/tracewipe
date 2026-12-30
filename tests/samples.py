import io
import json
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any
import numpy as np
from PIL import Image, PngImagePlugin
from PIL.TiffImagePlugin import AppendingTiffWriter, ImageFileDirectory_v2
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, DictionaryObject, IndirectObject,
                           NameObject, NumberObject, StreamObject,
                           TextStringObject)

C2PA_UUID = bytes.fromhex("00110010800000aa00389b71")
AI_SOURCE = ("http://cv.iptc.org/newscodes/digitalsourcetype/"
             "trainedAlgorithmicMedia")

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W15_NS = "http://schemas.microsoft.com/office/word/2012/wordml"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
CP_NS = ("http://schemas.openxmlformats.org/package/2006/metadata/"
         "core-properties")
APP_NS = ("http://schemas.openxmlformats.org/officeDocument/2006/"
          "extended-properties")
CUSTOM_NS = ("http://schemas.openxmlformats.org/officeDocument/2006/"
             "custom-properties")
VT_NS = ("http://schemas.openxmlformats.org/officeDocument/2006/"
         "docPropsVTypes")
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_REL = ("http://schemas.openxmlformats.org/officeDocument/2006/"
           "relationships")
OFFICE_SECRETS = ["Jane Doe", "jdoe", "Acme Corp", "TrackingId",
                  "PRIVATE_XML_AUTHOR_123", "S::jane@example.com",
                  "OWNER_SECRET_42", "00A1B2C3", "2024-01-01T10:00:00Z"]
PDF_SECRETS = ["Jane Doe", "uuid:1234", "PRIVATE_PIECE",
               "PRIVATE_ANNOT_AUTHOR", "ORPHAN_AUTHOR",
               "D:20240101120000Z", "PRIVATE_TRAILING_PAYLOAD"]


def jpeg_with_exif(progressive: bool = False) -> bytes:
    img = Image.new("RGB", (16, 16), (200, 40, 40))
    exif = Image.Exif()
    exif[0x010F] = "Canon"
    exif[0x0110] = "EOS 5D"
    exif[0x0131] = "Photoshop"
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif.tobytes(), comment=b"secret",
             progressive=progressive)
    return buf.getvalue()


def jpeg_with_gps() -> bytes:
    exif = Image.Exif()
    exif.get_ifd(0x8825).update({
        1: "S", 2: (33.0, 51.0, 36.0), 3: "W", 4: (70.0, 30.0, 0.0)})
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, "JPEG", exif=exif.tobytes())
    return buf.getvalue()


def jpeg_with_iptc() -> bytes:
    records = b"".join(
        b"\x1c\x02" + bytes([number]) + struct.pack(">H", len(value)) + value
        for number, value in ((80, b"Jane Doe"), (90, b"Utrecht"),
                              (25, b"first"), (25, b"second")))
    records += b"\x00" * (len(records) % 2)
    payload = (b"Photoshop 3.0\x008BIM\x04\x04\x00\x00"
               + struct.pack(">I", len(records)) + records)
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, "JPEG")
    data = buf.getvalue()
    return (data[:2] + b"\xff\xed" + struct.pack(">H", len(payload) + 2)
            + payload + data[2:])


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _jumbf(kind: bytes, label: str, *children: bytes) -> bytes:
    desc = kind + C2PA_UUID + b"\x03" + label.encode() + b"\x00"
    return _box(b"jumb", _box(b"jumd", desc) + b"".join(children))


def broken_c2pa_stores() -> list[bytes]:
    store = c2pa_store()
    inner = _jumbf(b"c2ma", "urn:c2pa:0")
    return [store[:32], store[:-20], _jumbf(b"c2pa", "c2pa"),
            _jumbf(b"c2pa", "c2pa", inner[:-4]),
            _jumbf(b"c2pa", "c2pa", inner, b"\x00" * 8),
            _jumbf(b"c2pa", "c2pa", _box(b"json", b"{}"))]


def c2pa_store(source: str = AI_SOURCE) -> bytes:
    actions = {"actions": [{"action": "c2pa.created",
                            "digitalSourceType": source}]}
    return _jumbf(
        b"c2pa", "c2pa",
        _jumbf(b"c2ma", "urn:c2pa:00000000-0000-4000-8000-000000000000",
               _jumbf(b"c2as", "c2pa.assertions",
                      _jumbf(b"json", "c2pa.actions.v2",
                             _box(b"json", json.dumps(actions).encode())))))


def ai_c2pa_jpeg(source: str = AI_SOURCE) -> bytes:
    payload = b"JP" + struct.pack(">HI", 1, 1) + c2pa_store(source)
    segment = b"\xff\xeb" + struct.pack(">H", len(payload) + 2) + payload
    img = Image.linear_gradient("L").resize((96, 64)).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    data = buf.getvalue()
    return data[:2] + segment + data[2:]


def ai_sample(folder: Path) -> Path:
    path = folder / "ai.jpg"
    path.write_bytes(ai_c2pa_jpeg())
    return path


def png_with_prompt() -> bytes:
    info = PngImagePlugin.PngInfo()
    info.add_text("parameters", "a cat, Steps: 20, Sampler: Euler")
    buf = io.BytesIO()
    Image.new("RGBA", (20, 10), (0, 0, 255, 128)).save(buf, "PNG",
                                                       pnginfo=info)
    return buf.getvalue()


def png_with_private_text() -> bytes:
    info = PngImagePlugin.PngInfo()
    info.add_text("PrivateOwner", "OWNER_SECRET_42")
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(buf, "PNG", pnginfo=info)
    return buf.getvalue()


def jpeg_with_xmp(attributes: str) -> bytes:
    xmp = (f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://'
           f'www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
           f'{attributes}/></rdf:RDF></x:xmpmeta>')
    return jpeg_with_segment(
        0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + xmp.encode())


def _content_types(emf: bool) -> str:
    emf_default = ('<Default Extension="emf" ContentType="image/x-emf"/>'
                   if emf else "")
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types">'
        '<Default Extension="rels" ContentType="application/vnd.'
        'openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        f'<Default Extension="jpeg" ContentType="image/jpeg"/>{emf_default}'
        '<Override PartName="/word/document.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.wordprocessingml.document.main'
        '+xml"/>'
        '<Override PartName="/word/comments.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/'
        'vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        '<Override PartName="/docProps/custom.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.custom-properties+xml"/>'
        '</Types>')


def make_docx(emf: bool = False) -> bytes:
    parts = {
        "[Content_Types].xml": _content_types(emf),
        "_rels/.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{REL_NS}">'
            f'<Relationship Id="rId1" Type="{DOC_REL}/officeDocument" '
            f'Target="word/document.xml"/>'
            f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.'
            f'org/package/2006/relationships/metadata/core-properties" '
            f'Target="docProps/core.xml"/>'
            f'<Relationship Id="rId3" Type="{DOC_REL}/extended-properties" '
            f'Target="docProps/app.xml"/>'
            f'<Relationship Id="rId4" Type="{DOC_REL}/custom-properties" '
            f'Target="docProps/custom.xml"/></Relationships>'),
        "word/_rels/document.xml.rels": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{REL_NS}">'
            f'<Relationship Id="rId1" Type="{DOC_REL}/comments" '
            f'Target="comments.xml"/>'
            f'<Relationship Id="rId2" Type="{DOC_REL}/image" '
            f'Target="media/image1.png"/>'
            f'<Relationship Id="rId3" Type="{DOC_REL}/image" '
            f'Target="media/image2.jpeg"/>'
            f'<Relationship Id="rId4" Type="{DOC_REL}/image" '
            f'Target="media/image3.emf"/>'
            f'<Relationship Id="rId5" Type="{DOC_REL}/settings" '
            f'Target="settings.xml"/>'
            f'<Relationship Id="rId6" Type="http://schemas.microsoft.com/'
            f'office/2011/relationships/people" Target="people.xml"/>'
            f'</Relationships>'),
        "docProps/core.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<cp:coreProperties xmlns:cp="{CP_NS}" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/" '
            f'xmlns:dcterms="http://purl.org/dc/terms/" '
            f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:creator>Jane Doe</dc:creator>'
            f'<cp:lastModifiedBy>jdoe</cp:lastModifiedBy>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">'
            f'2024-01-01T10:00:00Z</dcterms:created></cp:coreProperties>'),
        "docProps/app.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Properties xmlns="{APP_NS}" xmlns:vt="{VT_NS}">'
            f'<Company>Acme Corp</Company><Pages>1</Pages>'
            f'<TotalTime>42</TotalTime></Properties>'),
        "docProps/custom.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Properties xmlns="{CUSTOM_NS}" xmlns:vt="{VT_NS}">'
            f'<property fmtid="{{D5CDD505-2E9C-101B-9397-08002B2CF9AE}}" '
            f'pid="2" name="TrackingId"><vt:lpwstr>abc</vt:lpwstr>'
            f'</property></Properties>'),
        "word/document.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:document xmlns:w="{W_NS}" xmlns:w15="{W15_NS}" '
            f'xmlns:mc="{MC_NS}" mc:Ignorable="w15"><w:body>'
            f'<w:p w:rsidR="00A1B2C3" w:rsidRDefault="00D4E5F6">'
            f'<w:ins w:id="1" w:author="Jane Doe" '
            f'w:date="2024-01-01T10:00:00Z"><w:r><w:t>Hello world</w:t>'
            f'</w:r></w:ins></w:p></w:body></w:document>'),
        "word/comments.xml": (
            f"<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
            f"<x:comments xmlns:x='{W_NS}'><x:comment x:id='0' "
            f"x:author='PRIVATE_XML_AUTHOR_123' x:initials='PXA' "
            f"x:date='2024-01-01T10:00:00Z'><x:p><x:r><x:t>Note</x:t>"
            f"</x:r></x:p></x:comment></x:comments>"),
        "word/people.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w15:people xmlns:w15="{W15_NS}"><w15:person '
            f'w15:author="Jane Doe"><w15:presenceInfo w15:providerId="AD" '
            f'w15:userId="S::jane@example.com"/></w15:person></w15:people>'),
        "word/settings.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:settings xmlns:w="{W_NS}"><w:rsids>'
            f'<w:rsidRoot w:val="00A1B2C3"/></w:rsids></w:settings>'),
        "word/media/image1.png": png_with_private_text(),
        "word/media/image2.jpeg": jpeg_with_exif(),
    }
    if emf:
        parts["word/media/image3.emf"] = b"\x01\x00\x00\x00EMF-PLACEHOLDER"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            info = zipfile.ZipInfo(name, (2024, 5, 6, 7, 8, 10))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    return buf.getvalue()


def _jpeg_xobject(data: bytes) -> StreamObject:
    image = StreamObject()
    image.set_data(data)
    image.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Image"),
        NameObject("/Width"): NumberObject(16),
        NameObject("/Height"): NumberObject(16),
        NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
        NameObject("/BitsPerComponent"): NumberObject(8),
        NameObject("/Filter"): NameObject("/DCTDecode"),
    })
    return image


def make_pdf() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(100, 100)
    image = writer._add_object(_jpeg_xobject(
        jpeg_with_exif() + b"PRIVATE_TRAILING_PAYLOAD"))
    form = StreamObject()
    form.set_data(b"q /Im0 Do Q")
    form.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Form"),
        NameObject("/BBox"): ArrayObject([NumberObject(0)] * 4),
        NameObject("/Resources"): DictionaryObject({
            NameObject("/XObject"): DictionaryObject(
                {NameObject("/Im0"): image})}),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject(
            {NameObject("/Fm0"): writer._add_object(form)})})
    page[NameObject("/PieceInfo")] = DictionaryObject(
        {NameObject("/App"): TextStringObject("PRIVATE_PIECE")})
    annot = DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"),
        NameObject("/Subtype"): NameObject("/Text"),
        NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4),
        NameObject("/T"): TextStringObject("PRIVATE_ANNOT_AUTHOR"),
        NameObject("/M"): TextStringObject("D:20240101120000Z"),
        NameObject("/Contents"): TextStringObject("Comment text"),
    })
    widget = DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"),
        NameObject("/Subtype"): NameObject("/Widget"),
        NameObject("/FT"): NameObject("/Tx"),
        NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4),
        NameObject("/T"): TextStringObject("FieldName"),
    })
    page[NameObject("/Annots")] = ArrayObject(
        [writer._add_object(annot), writer._add_object(widget)])
    writer._add_object(DictionaryObject({
        NameObject("/Author"): TextStringObject("ORPHAN_AUTHOR"),
        NameObject("/Producer"): TextStringObject("Orphan Producer")}))
    writer.add_metadata({"/Author": "Jane Doe", "/Creator": "Word"})
    writer.xmp_metadata = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description '
        b'xmpMM:DocumentID="uuid:1234"/></rdf:RDF></x:xmpmeta>')
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    chunks: list[str] = []
    ids = {i for table in reader.xref.values() for i in table}
    ids |= set(reader.xref_objStm)
    stack: list[Any] = []
    for idnum in ids:
        try:
            stack.append(reader.get_object(idnum))
        except Exception:
            continue
    seen: set[int] = set()
    while stack:
        obj = stack.pop()
        if isinstance(obj, IndirectObject):
            obj = obj.get_object()
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, StreamObject):
            raw = StreamObject.get_data(obj)
            chunks.append(raw.decode("latin1"))
            try:
                chunks.append(obj.get_data().decode("latin1"))
            except Exception:
                pass
        if isinstance(obj, DictionaryObject):
            stack.extend(obj.values())
        elif isinstance(obj, ArrayObject):
            stack.extend(obj)
        elif isinstance(obj, str):
            chunks.append(str(obj))
    return "\n".join(chunks)


def zip_members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def webp_with_frame_data(extra: bytes) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(
        buf, "WEBP", save_all=True,
        append_images=[Image.new("RGB", (32, 32), "blue")])
    data = buf.getvalue()
    start = data.index(b"ANMF")
    size = int.from_bytes(data[start + 4:start + 8], "little")
    end = start + 8 + size
    frame = struct.pack("<I", size + len(extra)) + data[start + 8:end]
    data = data[:start + 4] + frame + extra + data[end + (size & 1):]
    return data[:4] + struct.pack("<I", len(data) - 8) + data[8:]


def jpeg_with_segment(marker: int, payload: bytes) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(buf, "JPEG")
    data = buf.getvalue()
    return (data[:2] + bytes([0xFF, marker])
            + struct.pack(">H", len(payload) + 2) + payload + data[2:])


def jpeg_with_split_c2pa(store: bytes, size: int) -> bytes:
    parts = [store[i:i + size] for i in range(8, len(store), size)]
    segments = b""
    for number, part in enumerate(parts, 1):
        payload = b"JP" + struct.pack(">HI", 1, number) + store[:8] + part
        segments += (b"\xff\xeb" + struct.pack(">H", len(payload) + 2)
                     + payload)
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(buf, "JPEG")
    data = buf.getvalue()
    return data[:2] + segments + data[2:]


def tiff_with_c2pa_on_last_page(store: bytes) -> bytes:
    buf = io.BytesIO()
    with AppendingTiffWriter(buf, True) as writer:
        for page in range(3):
            info = ImageFileDirectory_v2()
            if page == 2:
                info.tagtype[52545] = 7
                info[52545] = store
            Image.new("RGB", (32, 32), "red").save(writer, "TIFF",
                                                   tiffinfo=info)
            writer.newFrame()
        return buf.getvalue()


def image_with_c2pa_field(fmt: str, store: bytes) -> bytes:
    if fmt == "JPEG":
        return jpeg_with_segment(0xEB, b"JP" + struct.pack(">HI", 1, 1)
                                 + store)
    buf = io.BytesIO()
    options: dict[str, Any] = {}
    if fmt == "TIFF":
        info = ImageFileDirectory_v2()
        info.tagtype[52545] = 7
        info[52545] = store
        options["tiffinfo"] = info
    Image.new("RGB", (32, 32), "red").save(buf, fmt, **options)
    data = buf.getvalue()
    if fmt == "PNG":
        chunk = b"caBX" + store
        return (data[:33] + struct.pack(">I", len(store)) + chunk
                + struct.pack(">I", zlib.crc32(chunk)) + data[33:])
    if fmt == "WEBP":
        data += (b"C2PA" + struct.pack("<I", len(store)) + store
                 + bytes(len(store) & 1))
        return data[:4] + struct.pack("<I", len(data) - 8) + data[8:]
    if fmt == "GIF":
        blocks = b"".join(
            bytes([len(store[i:i + 255])]) + store[i:i + 255]
            for i in range(0, len(store), 255))
        return (data[:-1] + b"\x21\xff\x0bC2PA_GIF\x01\x00\x00" + blocks
                + b"\x00\x3b")
    return data

def stealth_png(mark: bytes) -> bytes:
    bits = np.unpackbits(np.frombuffer(
        mark + (32).to_bytes(4, "big") + b"cat!", np.uint8))
    pixels = np.full((40, 30, 4), 254, np.uint8)
    if mark in (b"stealth_pnginfo", b"stealth_pngcomp"):
        plane = pixels[..., 3].T.reshape(-1).copy()
        plane[:len(bits)] |= bits
        pixels[..., 3] = plane.reshape(30, 40).T
    else:
        plane = pixels[..., :3].transpose(1, 0, 2).reshape(-1).copy()
        plane[:len(bits)] |= bits
        pixels[..., :3] = plane.reshape(30, 40, 3).transpose(1, 0, 2)
        pixels = pixels[..., :3]
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, "PNG")
    return buf.getvalue()
