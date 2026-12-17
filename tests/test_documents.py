import base64
import io
import random
import zipfile
import zlib
from pathlib import PurePosixPath
from typing import Any
import pytest
from PIL import Image, PngImagePlugin
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, ByteStringObject, DictionaryObject,
                           NameObject, NumberObject, StreamObject,
                           TextStringObject)
from tracewipe import documents
from samples import (OFFICE_SECRETS, PDF_SECRETS, W15_NS, W_NS,
                     jpeg_with_exif, make_docx, make_pdf, pdf_text,
                     png_with_private_text, zip_members)


def test_text_removes_hidden_characters() -> None:
    cleaned, segments = documents.scan_text(
        "Hel\u200blo\u00a0wor\u2060ld\u202e!\u00ad")
    assert cleaned == "Hello world!"
    names = {s["name"] for s in segments if "code" in s}
    assert "ZERO WIDTH SPACE" in names
    assert "RIGHT-TO-LEFT OVERRIDE" in names


def test_text_repairs_lookalikes_only_in_latin_words() -> None:
    cleaned, _ = documents.scan_text("p\u0430ypal \u043f\u0440\u0438")
    assert cleaned == "paypal \u043f\u0440\u0438"


@pytest.mark.parametrize("text, expected", [
    ("p\u200b\u0430", "pa"),
    ("p\u00ad\u0430\u2060yp\u200b\u0430l", "paypal"),
    ("\u043f\u200b\u0440\u0438", "\u043f\u0440\u0438"),
])
def test_text_lookalikes_repaired_after_hidden_characters_removed(
        text: str, expected: str) -> None:
    cleaned, segments = documents.scan_text(text)
    assert cleaned == expected
    again, rescan = documents.scan_text(cleaned)
    assert again == cleaned
    assert documents.text_findings(rescan) == []
    replaced = [s for s in segments if s.get("action") == "replaced"]
    assert len(replaced) == text.count("\u0430")


def test_text_keeps_legitimate_emoji_and_scripts() -> None:
    family = "\U0001F468\u200d\U0001F469\u200d\U0001F467"
    heart = "\u2764\ufe0f"
    flag = "\U0001F3F4\U000E0067\U000E0062\U000E0073\U000E0063" \
           "\U000E0074\U000E007F"
    persian = "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"
    text = f"{family} {heart} {flag} {persian}"
    cleaned, segments = documents.scan_text(text)
    assert cleaned == text
    assert not [s for s in segments if "code" in s]


def test_text_removes_emoji_smuggling_and_tags() -> None:
    hidden = "".join(chr(0xE0100 + i) for i in range(12))
    tags = "".join(chr(0xE0000 + ord(c)) for c in "hi")
    cleaned, _ = documents.scan_text(f"\U0001F600{hidden} ok{tags}")
    assert cleaned == "\U0001F600 ok"


def test_text_cleaning_is_idempotent() -> None:
    cleaned, _ = documents.scan_text(
        "a\u200b\u200db \U0001F600\ufe0f\u200b\ufe0f x\u2028y")
    again, segments = documents.scan_text(cleaned)
    assert again == cleaned
    assert documents.text_findings(segments) == []


def test_decode_text_variants() -> None:
    assert documents.decode_text(b"\xef\xbb\xbfhi") == ("hi",
                                                        "UTF-8 with BOM")
    assert documents.decode_text("hi".encode("utf-16"))[0] == "hi"
    assert documents.decode_text(b"caf\xe9") == ("caf\u00e9",
                                                 "Windows-1252")


def test_office_package_cleaned_by_independent_check() -> None:
    data = make_docx()
    before = documents.inspect_office(data)
    joined = " | ".join(before.findings)
    for needle in ("Jane Doe", "Acme Corp", "TrackingId", "rsid",
                   "PRIVATE_XML_AUTHOR_123", "image1.png", "image2.jpeg",
                   "Account ID", "ZIP entry timestamps"):
        assert needle in joined
    cleaned, notes = documents.clean_office(data)
    assert notes == []
    members = zip_members(cleaned)
    blob = b"".join(members.values())
    assert [s for s in OFFICE_SECRETS if s.encode("utf-8") in blob] == []
    assert b"Hello world" in members["word/document.xml"]
    assert documents.inspect_office(cleaned).findings == []
    assert documents.office_value_residuals(cleaned, before.values) == []
    with zipfile.ZipFile(io.BytesIO(cleaned)) as zf:
        assert zf.testzip() is None
        assert zf.namelist()[0] == "[Content_Types].xml"
        assert all(i.date_time == documents.ZIP_EPOCH
                   for i in zf.infolist())


def test_office_xml_keeps_prefixes_and_namespaces() -> None:
    members = zip_members(documents.clean_office(make_docx())[0])
    comments = members["word/comments.xml"]
    assert b"<x:comments" in comments
    assert f'xmlns:x="{W_NS}"'.encode() in comments
    assert b'x:author="Author"' in comments
    document = members["word/document.xml"]
    assert b'mc:Ignorable="w15"' in document
    assert b"xmlns:w15=" in document


def test_office_rebuilds_images_without_detector_hits() -> None:
    members = zip_members(documents.clean_office(make_docx())[0])
    image = members["word/media/image1.png"]
    assert b"OWNER_SECRET_42" not in image
    with Image.open(io.BytesIO(image)) as img:
        assert img.size == (8, 8)
        assert img.convert("RGB").getpixel((0, 0)) == (1, 2, 3)
    with Image.open(io.BytesIO(members["word/media/image2.jpeg"])) as img:
        assert not img.getexif()


def office_with_media(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(name, data)
    return buf.getvalue()


def test_office_jpeg_stripped_without_reencoding() -> None:
    pixels = random.Random(23).randbytes(32 * 32 * 3)
    buf = io.BytesIO()
    Image.frombytes("RGB", (32, 32), pixels).save(buf, "JPEG", quality=80)
    original = buf.getvalue()
    tracker = b"PRIVATE_TRACKING_ID"
    app4 = b"\xff\xe4" + (len(tracker) + 2).to_bytes(2, "big") + tracker
    marked = original[:2] + app4 + original[2:] + b"PRIVATE_TAIL"
    data = office_with_media("word/media/image1.jpeg", marked)
    cleaned, notes = documents.clean_office(data)
    assert notes == []
    media = zip_members(cleaned)["word/media/image1.jpeg"]
    assert tracker not in media
    assert b"PRIVATE_TAIL" not in media
    with (Image.open(io.BytesIO(original)) as before,
          Image.open(io.BytesIO(media)) as after):
        assert after.tobytes() == before.tobytes()


def test_office_rotated_jpeg_is_rebuilt_upright() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    Image.new("RGB", (16, 8), (200, 40, 40)).save(buf, "JPEG",
                                                  exif=exif.tobytes())
    data = office_with_media("word/media/image1.jpeg", buf.getvalue())
    media = zip_members(documents.clean_office(data)[0])[
        "word/media/image1.jpeg"]
    with Image.open(io.BytesIO(media)) as img:
        assert img.size == (8, 16)
        assert not img.getexif()


def rename_part(data: bytes, old: str, new: str,
                content_type: str | None) -> bytes:
    override = (f'<Override PartName="/{new}" ContentType="{content_type}"/>'
                if content_type else "")
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, \
            zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in src.namelist():
            part = src.read(name)
            if name == "[Content_Types].xml":
                part = part.replace(b"</Types>",
                                    override.encode() + b"</Types>")
            elif name.endswith(".rels"):
                part = part.replace(PurePosixPath(old).name.encode(),
                                    PurePosixPath(new).name.encode())
            dst.writestr(new if name == old else name, part)
    return buf.getvalue()


@pytest.mark.parametrize("new, content_type", [
    ("word/media/image1.bin", "image/png"),
    ("word/media/image1.dat", None),
    ("word/media/image1", None),
])
def test_office_renamed_image_part_is_cleaned(new: str,
                                              content_type: str | None
                                              ) -> None:
    data = rename_part(make_docx(), "word/media/image1.png", new,
                       content_type)
    before = documents.inspect_office(data)
    assert any(new in f for f in before.findings)
    cleaned, _ = documents.clean_office(data)
    assert b"OWNER_SECRET_42" not in zip_members(cleaned)[new]
    after = documents.inspect_office(cleaned)
    assert after.findings == []
    assert after.unchecked == []


def test_office_renamed_xml_part_is_cleaned() -> None:
    new = "word/comments.bin"
    data = rename_part(make_docx(), "word/comments.xml", new,
                       "application/vnd.openxmlformats-officedocument."
                       "wordprocessingml.comments+xml")
    before = documents.inspect_office(data)
    assert any("PRIVATE_XML_AUTHOR_123" in f for f in before.findings)
    cleaned, _ = documents.clean_office(data)
    assert b"PRIVATE_XML_AUTHOR_123" not in zip_members(cleaned)[new]
    assert documents.inspect_office(cleaned).findings == []


SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:dc="http://purl.org/'
       b'dc/elements/1.1/"><metadata><dc:creator>SVG_CREATOR_SECRET'
       b'</dc:creator></metadata></svg>')


@pytest.mark.parametrize("name, ctype", [
    ("word/media/image1.svg", "image/svg+xml"),
    ("word/media/image1.xml", "image/svg+xml"),
    ("word/media/image1.bin", "image/svg+xml"),
    ("word/media/image1.svg", None),
])
def test_office_svg_is_reported_unchecked(name: str,
                                          ctype: str | None) -> None:
    override = (f'<Override PartName="/{name}" ContentType="{ctype}"/>'
                if ctype else "")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml",
                    '<Types xmlns="http://schemas.openxmlformats.org/'
                    f'package/2006/content-types">{override}</Types>')
        zf.writestr(name, SVG)
    after = documents.inspect_office(
        documents.clean_office(buf.getvalue())[0])
    assert any(name in u and "not cleaned" in u for u in after.unchecked)


DAMAGED_SECRET = b"DAMAGED_SECRET_77"


def damaged_images() -> dict[str, bytes]:
    exif = Image.Exif()
    exif[0x013B] = DAMAGED_SECRET.decode()
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, "JPEG", exif=exif.tobytes())
    jpeg = buf.getvalue()
    info = PngImagePlugin.PngInfo()
    info.add_text("Author", DAMAGED_SECRET.decode())
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, "PNG", pnginfo=info)
    png = buf.getvalue()
    idat = png.find(b"IDAT") - 4
    secret = DAMAGED_SECRET.decode()
    rgb = Image.new("RGB", (16, 16), "red")
    bmp = bytearray(save_image(rgb, "BMP"))
    bmp[-60:-60 + len(DAMAGED_SECRET)] = DAMAGED_SECRET
    return {
        "image1.jpeg": jpeg[:jpeg.find(b"\xff\xc0")],
        "image2.jpeg": jpeg[:-40],
        "image3.jpeg": jpeg[:-2],
        "image4.png": png[:idat],
        "image5.png": png[:29] + b"\x00" * 4 + png[33:],
        "image6.png": png[:idat + 8] + b"\x00" * 12 + png[idat + 20:],
        "image7.bmp": bytes(bmp[:-22]),
        "image8.gif": save_image(rgb.convert("P"), "GIF",
                                 comment=DAMAGED_SECRET)[:-10],
        "image9.tif": save_image(rgb, "TIFF", tiffinfo={305: secret})[:-100],
        "image10.webp": save_image(rgb, "WEBP",
                                   exif=exif.tobytes())[:-20],
    }


def save_image(img: Image.Image, fmt: str, **kwargs: Any) -> bytes:
    buf = io.BytesIO()
    img.save(buf, fmt, **kwargs)
    return buf.getvalue()


@pytest.mark.parametrize("name", sorted(damaged_images()))
def test_office_damaged_image_is_cleaned_or_reported(name: str) -> None:
    part = f"word/media/{name}"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(part, damaged_images()[name])
    cleaned, _ = documents.clean_office(buf.getvalue())
    if DAMAGED_SECRET in zip_members(cleaned)[part]:
        after = documents.inspect_office(cleaned)
        assert any(part in line for line in after.findings + after.unchecked)


def test_office_unrecognised_part_is_reported_unchecked() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/blob.bin", b"\x00\x01opaque-data")
    after = documents.inspect_office(
        documents.clean_office(buf.getvalue())[0])
    assert "Unrecognized part word/blob.bin (not inspected)" in after.unchecked


def test_office_reports_unsupported_media_as_unchecked() -> None:
    data = make_docx(emf=True)
    cleaned, _ = documents.clean_office(data)
    after = documents.inspect_office(cleaned)
    assert after.findings == []
    assert any("image3.emf" in u for u in after.unchecked)


def test_office_detects_identity_under_any_prefix() -> None:
    part = (f"<p:comments xmlns:p='{W_NS}'><p:comment p:author='Z_PERSON'"
            f"/></p:comments>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/comments.xml", part)
    found = documents.inspect_office(buf.getvalue())
    assert "Comment or revision author: Z_PERSON" in found.findings
    cleaned, _ = documents.clean_office(buf.getvalue())
    assert b"Z_PERSON" not in zip_members(cleaned)["word/comments.xml"]


def test_office_rejects_non_office_zip() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.txt", "x")
    try:
        documents.inspect_office(buf.getvalue())
    except ValueError as e:
        assert "not an Office document" in str(e)
    else:
        raise AssertionError("expected ValueError")


def test_pdf_cleaned_by_independent_check() -> None:
    data = make_pdf()
    before = documents.inspect_pdf(data)
    joined = " | ".join(before.findings)
    for needle in ("Jane Doe", "ORPHAN_AUTHOR", "PieceInfo", "XMP metadata",
                   "PRIVATE_ANNOT_AUTHOR", "annotation dates",
                   "after the end of the JPEG"):
        assert needle in joined
    cleaned, notes = documents.clean_pdf(data)
    assert notes == []
    text = pdf_text(cleaned)
    assert [s for s in PDF_SECRETS if s in text] == []
    assert documents.inspect_pdf(cleaned).findings == []
    assert documents.pdf_value_residuals(cleaned, before.values) == []


def test_pdf_keeps_content_and_form_fields() -> None:
    cleaned, _ = documents.clean_pdf(make_pdf())
    reader = PdfReader(io.BytesIO(cleaned))
    assert len(reader.pages) == 1
    assert reader.metadata is None
    assert "/ID" not in reader.trailer
    annots = [a.get_object() for a in reader.pages[0]["/Annots"]]
    note = next(a for a in annots if a["/Subtype"] == "/Text")
    field = next(a for a in annots if a["/Subtype"] == "/Widget")
    assert note["/T"] == "Author"
    assert note["/Contents"] == "Comment text"
    assert "/M" not in note
    assert field["/T"] == "FieldName"
    form = reader.pages[0]["/Resources"]["/XObject"]["/Fm0"].get_object()
    image = form["/Resources"]["/XObject"]["/Im0"].get_object()
    with Image.open(io.BytesIO(image.get_data())) as img:
        img.load()
        assert img.size == (16, 16)


def _pdf_with(build: Any) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(50, 50)
    build(writer, page)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _stream(data: bytes, **entries: Any) -> StreamObject:
    obj = StreamObject()
    obj.set_data(data)
    obj.update({NameObject(k): v for k, v in entries.items()})
    return obj


def _nested_chain(writer: PdfWriter, page: Any) -> None:
    secret = writer._add_object(_stream(b"PRIVATE_NESTED_OWNER_123"))
    middle = writer._add_object(DictionaryObject(
        {NameObject("/Data"): secret}))
    page[NameObject("/PieceInfo")] = writer._add_object(DictionaryObject(
        {NameObject("/Private"): middle}))


def _orphan_cycle(writer: PdfWriter, page: Any) -> None:
    first = DictionaryObject(
        {NameObject("/Note"): TextStringObject("PRIVATE_CYCLE_A")})
    second = DictionaryObject(
        {NameObject("/Note"): TextStringObject("PRIVATE_CYCLE_B")})
    first_ref = writer._add_object(first)
    second_ref = writer._add_object(second)
    first[NameObject("/Next")] = second_ref
    second[NameObject("/Next")] = first_ref


@pytest.mark.parametrize(("build", "secrets"), [
    (_nested_chain, ["PRIVATE_NESTED_OWNER_123"]),
    (_orphan_cycle, ["PRIVATE_CYCLE_A", "PRIVATE_CYCLE_B"]),
])
def test_pdf_removes_unreachable_chains_and_cycles(
        build: Any, secrets: list[str]) -> None:
    data = _pdf_with(build)
    assert all(s in pdf_text(data) for s in secrets)
    cleaned, _ = documents.clean_pdf(data)
    assert [s for s in secrets if s in pdf_text(cleaned)] == []
    assert documents.inspect_pdf(cleaned).findings == []


def test_pdf_inspection_reports_unreferenced_objects() -> None:
    found = documents.inspect_pdf(_pdf_with(_orphan_cycle)).findings
    assert any("2 unreferenced objects that" in f for f in found)


def _image(writer: PdfWriter, page: Any, data: bytes,
           filters: list[str]) -> None:
    image = _stream(
        data, **{"/Type": NameObject("/XObject"),
                 "/Subtype": NameObject("/Image"),
                 "/Width": NumberObject(16), "/Height": NumberObject(16),
                 "/ColorSpace": NameObject("/DeviceRGB"),
                 "/BitsPerComponent": NumberObject(8),
                 "/Filter": ArrayObject([NameObject(f) for f in filters])})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject(
            {NameObject("/Im0"): writer._add_object(image)})})


@pytest.mark.parametrize(("encode", "first_filter"), [
    (lambda d: base64.a85encode(d, adobe=True)[2:], "/ASCII85Decode"),
    (lambda d: d.hex().encode() + b">", "/ASCIIHexDecode"),
    (zlib.compress, "/FlateDecode"),
])
def test_pdf_cleans_jpeg_behind_filter_chain(encode: Any,
                                             first_filter: str) -> None:
    jpeg = jpeg_with_exif()
    data = _pdf_with(lambda w, p: _image(w, p, encode(jpeg),
                                         [first_filter, "/DCTDecode"]))
    before = documents.inspect_pdf(data)
    assert any("Exif" in f for f in before.findings)
    cleaned, notes = documents.clean_pdf(data)
    assert notes == []
    reader = PdfReader(io.BytesIO(cleaned))
    image = reader.pages[0]["/Resources"]["/XObject"]["/Im0"].get_object()
    decoded = image.get_data()
    assert b"Exif" not in decoded
    assert documents.containers.jpeg_residuals(decoded) == []
    with Image.open(io.BytesIO(decoded)) as img:
        assert img.size == (16, 16)
    after = documents.inspect_pdf(cleaned)
    assert after.findings == [] and after.unchecked == []


def test_pdf_undecodable_image_chain_is_not_clean() -> None:
    data = _pdf_with(lambda w, p: _image(
        w, p, b"not ascii85 \xff\xfe", ["/ASCII85Decode", "/DCTDecode"]))
    cleaned, notes = documents.clean_pdf(data)
    assert notes
    assert any("could not be decoded" in u
               for u in documents.inspect_pdf(cleaned).unchecked)


def test_pdf_jpeg2000_is_reported_unchecked() -> None:
    data = _pdf_with(lambda w, p: _image(w, p, b"\x00" * 16,
                                         ["/JPXDecode"]))
    assert any("JPEG 2000" in u
               for u in documents.inspect_pdf(data).unchecked)


def _timestamps(writer: PdfWriter, page: Any) -> None:
    stamp = TextStringObject("D:20260101120000Z")
    page[NameObject("/LastModified")] = stamp
    form = writer._add_object(_stream(b"", **{
        "/Type": NameObject("/XObject"), "/Subtype": NameObject("/Form"),
        "/LastModified": stamp}))
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject(
            {NameObject("/Fm0"): form})})


def test_pdf_removes_last_modified_timestamps() -> None:
    data = _pdf_with(_timestamps)
    before = documents.inspect_pdf(data)
    assert "2 objects with a last-modified timestamp" in before.findings
    cleaned, _ = documents.clean_pdf(data)
    assert b"LastModified" not in cleaned
    assert documents.inspect_pdf(cleaned).findings == []


def _filespec(writer: PdfWriter) -> DictionaryObject:
    payload = _stream(b"PRIVATE_ATTACHMENT", **{
        "/Type": NameObject("/EmbeddedFile")})
    return DictionaryObject({
        NameObject("/Type"): NameObject("/Filespec"),
        NameObject("/F"): TextStringObject("private.txt"),
        NameObject("/EF"): DictionaryObject(
            {NameObject("/F"): writer._add_object(payload)})})


def _annotation_attachment(writer: PdfWriter, page: Any) -> None:
    page[NameObject("/Annots")] = ArrayObject([DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"),
        NameObject("/Subtype"): NameObject("/FileAttachment"),
        NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4),
        NameObject("/FS"): _filespec(writer)})])


def _associated_file(writer: PdfWriter, page: Any) -> None:
    writer.root_object[NameObject("/AF")] = ArrayObject(
        [writer._add_object(_filespec(writer))])


def _named_attachment(writer: PdfWriter, page: Any) -> None:
    writer.add_attachment("private.txt", b"PRIVATE_ATTACHMENT")


@pytest.mark.parametrize("build", [_annotation_attachment, _associated_file,
                                   _named_attachment])
def test_pdf_attachments_are_reported_unchecked(build: Any) -> None:
    cleaned, _ = documents.clean_pdf(_pdf_with(build))
    assert documents.inspect_pdf(cleaned).unchecked == [
        "Embedded file attachments (not inspected)"]


def test_office_custom_xml_data_is_kept_unchanged() -> None:
    record = b'<record author="Business Author"><value>23</value></record>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("customXml/item1.xml", record)
        zf.writestr("word/comments.xml",
                    f"<w:comments xmlns:w='{W_NS}'><w:comment "
                    f"w:author='Z_PERSON'/></w:comments>")
    found = documents.inspect_office(buf.getvalue())
    assert "Custom XML data part customXml/item1.xml (retained)" in (
        found.findings)
    assert not any("Business Author" in line for line in found.findings)
    cleaned, _ = documents.clean_office(buf.getvalue())
    members = zip_members(cleaned)
    assert members["customXml/item1.xml"] == record
    assert b"Z_PERSON" not in members["word/comments.xml"]


@pytest.mark.parametrize("target", ["../customXml/records.xml",
                                    "/customXml/records.xml"])
def test_office_linked_custom_xml_is_kept_unchanged(target: str) -> None:
    record = b'<record author="Business Author"><value>23</value></record>'
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/'
            '2006/relationships"><Relationship Id="rId1" Type="http://schemas'
            '.openxmlformats.org/officeDocument/2006/relationships/customXml"'
            f' Target="{target}"/></Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<document/>")
        zf.writestr("word/_rels/document.xml.rels", rels)
        zf.writestr("customXml/records.xml", record)
    cleaned, _ = documents.clean_office(buf.getvalue())
    assert zip_members(cleaned)["customXml/records.xml"] == record
    assert documents.inspect_office(cleaned).findings == [
        "Custom XML data part customXml/records.xml (retained)"]


def test_office_external_custom_xml_link_does_not_exempt_part() -> None:
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/'
            '2006/relationships"><Relationship Id="rId1" Type="http://schemas'
            '.openxmlformats.org/officeDocument/2006/relationships/customXml"'
            ' Target="../word/notes.xml" TargetMode="External"/>'
            '</Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<document/>")
        zf.writestr("word/_rels/document.xml.rels", rels)
        zf.writestr("word/notes.xml", '<note author="Z_PERSON"/>')
    cleaned, _ = documents.clean_office(buf.getvalue())
    assert b"Z_PERSON" not in zip_members(cleaned)["word/notes.xml"]


def test_pdf_rejects_garbage() -> None:
    try:
        documents.inspect_pdf(b"%PDF-1.7 not really a pdf")
    except ValueError as e:
        assert "PDF" in str(e)
    else:
        raise AssertionError("expected ValueError")


def test_png_private_text_is_visible_to_container_check() -> None:
    found = documents.containers.residuals(png_with_private_text())
    assert found == ["PNG chunk 'tEXt' (28 B)"]


def test_text_findings_labels() -> None:
    _, segments = documents.scan_text("a\u200bb p\u0430y c\u00a0d")
    lines = documents.text_findings(segments)
    assert "1 \u00d7 hidden character ZERO WIDTH SPACE (U+200B)" in lines
    assert ("1 \u00d7 look-alike CYRILLIC SMALL LETTER A (U+0430)"
            in lines)
    assert ("1 \u00d7 non-standard character NO-BREAK SPACE (U+00A0)"
            in lines)


def _annotations(writer: PdfWriter, page: Any) -> None:
    def annot(subtype: str | None, title: str) -> DictionaryObject:
        entries: dict[Any, Any] = {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4),
            NameObject("/T"): TextStringObject(title),
            NameObject("/M"): TextStringObject("D:20240101120000Z")}
        if subtype:
            entries[NameObject("/Subtype")] = NameObject(subtype)
        return DictionaryObject(entries)

    page[NameObject("/Annots")] = ArrayObject([
        annot("/Popup", "Z_POPUP"), annot(None, "Z_UNTYPED"),
        annot("/Widget", "FieldName"), annot("/Link", "LinkName")])


def test_pdf_cleans_every_annotation_type() -> None:
    data = _pdf_with(_annotations)
    joined = " | ".join(documents.inspect_pdf(data).findings)
    for needle in ("Z_POPUP", "Z_UNTYPED", "4 annotation dates"):
        assert needle in joined
    cleaned, _ = documents.clean_pdf(data)
    assert documents.inspect_pdf(cleaned).findings == []
    annots = [a.get_object() for a in
              PdfReader(io.BytesIO(cleaned)).pages[0]["/Annots"]]
    assert [a["/T"] for a in annots] == ["Author", "Author", "FieldName",
                                         "LinkName"]
    assert not any("/M" in a for a in annots)


def test_pdf_info_without_identity_keys_is_reported() -> None:
    def titled(writer: PdfWriter, page: Any) -> None:
        writer.metadata = {"/Title": "Z_TITLE"}

    data = _pdf_with(titled)
    assert any("Z_TITLE" in f for f in documents.inspect_pdf(data).findings)
    cleaned, _ = documents.clean_pdf(data)
    assert documents.inspect_pdf(cleaned).findings == []


def test_office_excel_revision_identity_is_removed() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/revisions/revisionHeaders.xml",
                    '<headers><header userName="Z_EDITOR" '
                    'dateTime="2024-01-01T10:00:00Z"/></headers>')
        zf.writestr("xl/revisions/userNames.xml",
                    '<users><userInfo name="Z_USER" '
                    'dateTime="2024-01-01T10:00:00Z"/></users>')
    joined = " | ".join(documents.inspect_office(buf.getvalue()).findings)
    for needle in ("Z_EDITOR", "Z_USER", "2 revision and comment dates"):
        assert needle in joined
    cleaned, _ = documents.clean_office(buf.getvalue())
    members = zip_members(cleaned)
    for name in ("revisionHeaders", "userNames"):
        part = members[f"xl/revisions/{name}.xml"]
        assert b"Z_" not in part and b"2024" not in part
    after = documents.inspect_office(cleaned).findings
    assert not any("revision" in line.lower() for line in after)


@pytest.mark.parametrize("hidden", ["1\u200d2", "1\ufe002", "1\ufe0f2",
                                    "#\u200d*"])
def test_text_removes_joiners_and_selectors_between_digits(
        hidden: str) -> None:
    assert documents.scan_text(hidden)[0] == hidden[0] + hidden[-1]


def test_text_keeps_keycap_emoji() -> None:
    keycap = "1\ufe0f⃣"
    assert documents.scan_text(keycap)[0] == keycap


def _custom_info(writer: PdfWriter, page: Any) -> None:
    writer.metadata = {"/Producer": "Z_TOOL", "/Company": "Z_COMPANY"}


def test_pdf_custom_info_keys_are_reported_and_tracked() -> None:
    found = documents.inspect_pdf(_pdf_with(_custom_info))
    assert any("Z_COMPANY" in line for line in found.findings)
    assert "Z_COMPANY" in found.values


def test_pdf_custom_info_key_alone_is_tracked() -> None:
    def company(writer: PdfWriter, page: Any) -> None:
        writer.metadata = {"/Company": "Z_COMPANY"}

    found = documents.inspect_pdf(_pdf_with(company))
    assert "Z_COMPANY" in found.values


def test_pdf_title_is_not_an_identity_value() -> None:
    def titled(writer: PdfWriter, page: Any) -> None:
        writer.metadata = {"/Title": "Report"}

    assert "Report" not in documents.inspect_pdf(_pdf_with(titled)).values


def renamed_entries(data: bytes, renames: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, \
            zipfile.ZipFile(buf, "w") as dst:
        for name in src.namelist():
            dst.writestr(renames.get(name, name), src.read(name))
    return buf.getvalue()


@pytest.mark.parametrize("renames", [
    {"docProps/core.xml": "docProps/Core.xml",
     "docProps/app.xml": "docProps/App.xml",
     "docProps/custom.xml": "docProps/Custom.xml"},
    {"_rels/.rels": "_rels/.RELS", "docProps/core.xml": "docProps/Core.xml"},
], ids=["part-case", "rels-case"])
def test_office_property_parts_matched_without_case(
        renames: dict[str, str]) -> None:
    data = renamed_entries(make_docx(), renames)
    assert any("Jane Doe" in f
               for f in documents.inspect_office(data).findings)
    cleaned, _ = documents.clean_office(data)
    blob = b"".join(zip_members(cleaned).values())
    for secret in (b"Jane Doe", b"Acme Corp", b"TrackingId"):
        assert secret not in blob
    assert documents.inspect_office(cleaned).findings == []


def test_office_unparseable_xml_still_searched_for_identities() -> None:
    members = zip_members(make_docx())
    members["word/comments.xml"] = (
        f'<w:comments xmlns:w="{W_NS}"><w:comment w:author="Jane Doe"'
        .encode())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, part in members.items():
            zf.writestr(name, part)
    before = documents.inspect_office(buf.getvalue())
    cleaned, _ = documents.clean_office(buf.getvalue())
    found = documents.office_value_residuals(cleaned, before.values)
    assert any("Jane Doe" in f and "word/comments.xml" in f for f in found)


def test_office_image_over_rebuild_limit_is_not_verified(
        monkeypatch: pytest.MonkeyPatch) -> None:
    bmp = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(bmp, "BMP")
    data = office_with_media("word/media/image1.bmp", bmp.getvalue())
    monkeypatch.setattr(documents.detect, "MAX_FRAME_PIXELS", 100)
    cleaned, notes = documents.clean_office(data)
    assert any("could not rebuild" in n for n in notes)
    after = documents.inspect_office(cleaned)
    assert any("image1.bmp" in u for u in after.unchecked)


@pytest.mark.parametrize("text, expected", [
    ("\U0001F468\u200d\u200b\U0001F469", "\U0001F468\u200d\U0001F469"),
    ("1\ufe0f\u200b⃣", "1\ufe0f⃣"),
    ("می\u200c\u200bخواهم",
     "می\u200cخواهم"),
    ("pم\u200c\u115f\u0430", "pمa"),
], ids=["emoji-zwj", "keycap", "persian-zwnj", "hangul-filler"])
def test_text_joiners_judged_after_removable_neighbours(
        text: str, expected: str) -> None:
    cleaned, _ = documents.scan_text(text)
    assert cleaned == expected
    again, segments = documents.scan_text(cleaned)
    assert again == cleaned
    assert documents.text_findings(segments) == []


def test_pdf_indirect_filter_and_subtype_are_resolved() -> None:
    def build(writer: PdfWriter, page: Any) -> None:
        image = _stream(
            jpeg_with_exif(), **{
                "/Type": NameObject("/XObject"),
                "/Subtype": NameObject("/Image"),
                "/Width": NumberObject(16), "/Height": NumberObject(16),
                "/ColorSpace": NameObject("/DeviceRGB"),
                "/BitsPerComponent": NumberObject(8),
                "/Filter": writer._add_object(
                    ArrayObject([NameObject("/DCTDecode")]))})
        widget = DictionaryObject({
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): writer._add_object(
                NameObject("/Widget")),
            NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4),
            NameObject("/T"): TextStringObject("email_address")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/XObject"): DictionaryObject(
                {NameObject("/Im0"): writer._add_object(image)})})
        page[NameObject("/Annots")] = ArrayObject(
            [writer._add_object(widget)])

    data = _pdf_with(build)
    assert any("Embedded JPEG" in f
               for f in documents.inspect_pdf(data).findings)
    cleaned, _ = documents.clean_pdf(data)
    page = PdfReader(io.BytesIO(cleaned)).pages[0]
    image = page["/Resources"]["/XObject"]["/Im0"].get_object()
    assert b"Canon" not in image.get_data()
    assert page["/Annots"][0].get_object()["/T"] == "email_address"
    assert documents.inspect_pdf(cleaned).findings == []


def pdf_with_generation_one_info() -> bytes:
    objects = [(b"<< /Type /Catalog /Pages 3 0 R /Note (Jane Doe) >>", 0),
               (b"<< /Author (Jane Doe) /Creator (Acrobat) >>", 1),
               (b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>", 0),
               (b"<< /Type /Page /Parent 3 0 R /MediaBox [0 0 10 10] >>",
                0)]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, (body, gen) in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} {gen} obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n"
    for offset, (_, gen) in zip(offsets, objects, strict=True):
        out += f"{offset:010d} {gen:05d} n \n".encode()
    out += (b"trailer\n<< /Size 5 /Root 1 0 R /Info 2 1 R >>\nstartxref\n"
            + str(xref).encode() + b"\n%%EOF\n")
    return bytes(out)


def test_pdf_objects_with_nonzero_generation_are_inspected() -> None:
    data = pdf_with_generation_one_info()
    before = documents.inspect_pdf(data)
    assert any("Jane Doe" in f for f in before.findings)
    assert "Jane Doe" in before.values
    cleaned, _ = documents.clean_pdf(data)
    found = documents.pdf_value_residuals(cleaned, before.values)
    assert any("Jane Doe" in f for f in found)


def edited_package(data: bytes, drop: set[str],
                   edit: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, \
            zipfile.ZipFile(buf, "w") as dst:
        for name in src.namelist():
            if name not in drop:
                dst.writestr(name, edit.get(name, src.read(name)))
    return buf.getvalue()


def strict_rels() -> bytes:
    rels = zip_members(make_docx())["_rels/.rels"]
    return (rels.replace(b"/extended-properties", b"/extendedProperties")
            .replace(b"/custom-properties", b"/customProperties"))


@pytest.mark.parametrize("drop, edit", [
    ({"_rels/.rels"}, {}),
    (set(), {"_rels/.rels": b"<not xml"}),
    (set(), {"_rels/.rels": strict_rels()}),
], ids=["no-rels", "broken-rels", "strict-rels"])
def test_office_property_parts_found_without_usable_rels(
        drop: set[str], edit: dict[str, bytes]) -> None:
    data = edited_package(make_docx(), drop, edit)
    before = " | ".join(documents.inspect_office(data).findings)
    for needle in ("Jane Doe", "Acme Corp", "TrackingId"):
        assert needle in before
    cleaned, _ = documents.clean_office(data)
    blob = b"".join(zip_members(cleaned).values())
    for needle in (b"Jane Doe", b"Acme Corp", b"TrackingId"):
        assert needle not in blob


@pytest.mark.parametrize("text, expected", [
    ("pم\u200c\U000e0100\u0430", "pمa"),
    ("\U0001F468\u200d\U000e0100\U0001F469", "\U0001F468\u200d\U0001F469"),
    ("\U0001F600\u200c\U0001F600", "\U0001F600\U0001F600"),
    ("❤\ufe0f\u200d\U0001F525", "❤\ufe0f\u200d\U0001F525"),
], ids=["vs-after-zwnj", "vs-after-zwj", "zwnj-between-emoji",
        "heart-on-fire"])
def test_text_variation_selectors_and_emoji_joiners(
        text: str, expected: str) -> None:
    cleaned, _ = documents.scan_text(text)
    assert cleaned == expected
    again, segments = documents.scan_text(cleaned)
    assert again == cleaned
    assert documents.text_findings(segments) == []


def pdf_with_superseded_object() -> bytes:
    objects = [(1, 0, b"<< /Type /Catalog /Pages 2 0 R >>"),
               (2, 0, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"),
               (3, 0, b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 9 9] "
                      b"/Note 5 1 R >>"),
               (5, 0, b"(OldSecret)")]
    out = bytearray(b"%PDF-1.7\n")
    offsets: dict[int, int] = {}
    for number, gen, body in objects:
        offsets[number] = len(out)
        out += f"{number} {gen} obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n"
    for number in range(1, 6):
        flag = "n" if number in offsets else "f"
        out += f"{offsets.get(number, 0):010d} 00000 {flag} \n".encode()
    out += (b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n"
            + str(xref).encode() + b"\n%%EOF\n")
    update = len(out)
    out += b"5 1 obj\n(NewValue)\nendobj\n"
    second = len(out)
    out += (b"xref\n5 1\n" + f"{update:010d} 00001 n \n".encode()
            + b"trailer\n<< /Size 6 /Root 1 0 R /Prev " + str(xref).encode()
            + b" >>\nstartxref\n" + str(second).encode() + b"\n%%EOF\n")
    return bytes(out)


def test_pdf_superseded_generation_is_reported_unreferenced() -> None:
    found = documents.inspect_pdf(pdf_with_superseded_object()).findings
    assert any("1 unreferenced object that" in f and "(object 5)" in f
               for f in found)


def gif_with_broken_second_frame() -> bytes:
    frames = [Image.new("RGB", (16, 16), c).convert("P")
              for c in ("red", "blue")]
    data = bytearray(save_image(frames[0], "GIF", save_all=True,
                                append_images=frames[1:], duration=100))
    desc = data.rfind(b"\x2c\x00\x00\x00\x00")
    flags = data[desc + 9]
    lzw = desc + 10 + (3 << ((flags & 7) + 1) if flags & 0x80 else 0)
    size = data[lzw + 1]
    data[lzw + 2:lzw + 2 + size] = b"\xff" * size
    return bytes(data)


def test_office_gif_with_broken_later_frame_is_not_verified() -> None:
    gif = gif_with_broken_second_frame()
    with Image.open(io.BytesIO(gif)) as img:
        img.load()
    data = office_with_media("word/media/image1.gif", gif)
    assert any("image1.gif" in u
               for u in documents.inspect_office(data).unchecked)


def test_office_image_end_of_file_error_is_reported(
        monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(data: bytes) -> bytes:
        raise EOFError("failed to decode next frame in WebP file")

    monkeypatch.setattr(documents, "rebuild_image_bytes", fail)
    data = office_with_media("word/media/image1.png",
                             png_with_private_text())
    _, notes = documents.clean_office(data)
    assert any(n.startswith(documents.REBUILD_FAILED) for n in notes)


def test_office_identity_provider_is_reported() -> None:
    people = (f'<w15:people xmlns:w15="{W15_NS}"><w15:person '
              f'w15:author="Author"><w15:presenceInfo '
              f'w15:providerId="ActiveDirectory"/></w15:person></w15:people>')
    data = edited_package(make_docx(), set(),
                          {"word/people.xml": people.encode()})
    before = documents.inspect_office(data)
    assert any("ActiveDirectory" in f for f in before.findings)
    cleaned, _ = documents.clean_office(data)
    assert not any("ActiveDirectory" in f
                   for f in documents.inspect_office(cleaned).findings)


LABEL = "MSIP_Label_1a2b3c4d-0000-1111-2222-333344445555"
PROPS_NS = ("http://schemas.openxmlformats.org/officeDocument/2006/"
            "custom-properties")
VT_NS = ("http://schemas.openxmlformats.org/officeDocument/2006/"
         "docPropsVTypes")
FMTID = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
LABEL_INFO = (
    b'<?xml version="1.0" encoding="utf-8" standalone="yes"?>'
    b'<clbl:labelList xmlns:clbl="http://schemas.microsoft.com/office/2020/'
    b'mipLabelMetadata"><clbl:label id="{1a2b3c4d-0000-1111-2222-'
    b'333344445555}" enabled="1" method="Privileged" siteId="{aaaa1111-'
    b'bbbb-2222-cccc-3333dddd4444}" removed="0"/></clbl:labelList>')
SIG_ORIGIN = ("http://schemas.openxmlformats.org/package/2006/"
              "relationships/digital-signature/origin")
SIG_PART = ("http://schemas.openxmlformats.org/package/2006/"
            "relationships/digital-signature/signature")
SIG_XML = (b'<?xml version="1.0" encoding="UTF-8"?><Signature xmlns="http://'
           b'www.w3.org/2000/09/xmldsig#"><SignedInfo/><SignatureValue>QUJD'
           b'</SignatureValue><KeyInfo><X509Data><X509SubjectName>CN=Jane '
           b'Signer</X509SubjectName></X509Data></KeyInfo></Signature>')


def custom_property(pid: int, name: str, value: str) -> str:
    return (f'<property fmtid="{FMTID}" pid="{pid}" name="{name}">'
            f'<vt:lpwstr>{value}</vt:lpwstr></property>')


def docx_with(parts: dict[str, bytes]) -> bytes:
    members = zip_members(make_docx())
    members.update(parts)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return out.getvalue()


def labeled_docx() -> bytes:
    custom = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              f'<Properties xmlns="{PROPS_NS}" xmlns:vt="{VT_NS}">'
              f'{custom_property(2, "TrackingId", "JD-4471")}'
              f'{custom_property(3, LABEL + "_Enabled", "true")}'
              f'{custom_property(4, LABEL + "_Name", "Confidential")}'
              f'</Properties>')
    return docx_with({"docProps/custom.xml": custom.encode(),
                      "docMetadata/LabelInfo.xml": LABEL_INFO})


def signed_docx() -> bytes:
    members = zip_members(make_docx())
    rels = members["_rels/.rels"].decode().replace(
        "</Relationships>",
        f'<Relationship Id="rSig" Type="{SIG_ORIGIN}" '
        f'Target="_xmlsignatures/origin.sigs"/></Relationships>')
    types = members["[Content_Types].xml"].decode().replace(
        "</Types>",
        '<Default Extension="sigs" ContentType="application/vnd.'
        'openxmlformats-package.digital-signature-origin"/>'
        '<Override PartName="/_xmlsignatures/sig1.xml" ContentType="'
        'application/vnd.openxmlformats-package.digital-signature-'
        'xmlsignature+xml"/></Types>')
    origin_rels = (f'<?xml version="1.0" encoding="UTF-8"?><Relationships '
                   f'xmlns="http://schemas.openxmlformats.org/package/2006/'
                   f'relationships"><Relationship Id="rId1" '
                   f'Type="{SIG_PART}" Target="sig1.xml"/></Relationships>')
    return docx_with({"_rels/.rels": rels.encode(),
                      "[Content_Types].xml": types.encode(),
                      "_xmlsignatures/origin.sigs": b"",
                      "_xmlsignatures/_rels/origin.sigs.rels":
                          origin_rels.encode(),
                      "_xmlsignatures/sig1.xml": SIG_XML})


def signed_pdf() -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf())))
    sig = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Sig"),
        NameObject("/Filter"): NameObject("/Adobe.PPKLite"),
        NameObject("/SubFilter"): NameObject("/adbe.pkcs7.detached"),
        NameObject("/Name"): TextStringObject("Jane Signer"),
        NameObject("/Reason"): TextStringObject("Approved"),
        NameObject("/M"): TextStringObject("D:20240714184209Z"),
        NameObject("/ByteRange"): ArrayObject([NumberObject(0)] * 4),
        NameObject("/Contents"): ByteStringObject(
            b"0\x82 cert for Jane Signer")}))
    field = writer._add_object(DictionaryObject({
        NameObject("/FT"): NameObject("/Sig"),
        NameObject("/T"): TextStringObject("Signature1"),
        NameObject("/V"): sig,
        NameObject("/Subtype"): NameObject("/Widget"),
        NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4)}))
    root = writer._root_object
    root[NameObject("/AcroForm")] = DictionaryObject({
        NameObject("/Fields"): ArrayObject([field]),
        NameObject("/SigFlags"): NumberObject(3)})
    root[NameObject("/Perms")] = DictionaryObject(
        {NameObject("/DocMDP"): sig})
    cert = writer._add_object(StreamObject())
    root[NameObject("/DSS")] = DictionaryObject(
        {NameObject("/Certs"): ArrayObject([cert])})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_office_sensitivity_label_is_kept_and_reported() -> None:
    data = labeled_docx()
    cleaned, _ = documents.clean_office(data)
    parts = zip_members(cleaned)
    custom = parts["docProps/custom.xml"].decode()
    assert f"{LABEL}_Name" in custom and "Confidential" in custom
    assert "TrackingId" not in custom
    assert parts["docMetadata/LabelInfo.xml"] == LABEL_INFO
    after = documents.inspect_office(cleaned).findings
    assert f"Sensitivity label property {LABEL}_Name (retained)" in after
    assert any(f.startswith("Sensitivity label part docMetadata/"
                            "LabelInfo.xml") for f in after)
    assert not any("TrackingId" in f for f in after)


def test_office_digital_signature_is_removed() -> None:
    data = signed_docx()
    before = documents.inspect_office(data)
    assert ("Digital signature part _xmlsignatures/sig1.xml"
            in before.findings)
    assert before.unchecked == []
    cleaned, notes = documents.clean_office(data)
    parts = zip_members(cleaned)
    assert not any(n.startswith("_xmlsignatures/") for n in parts)
    assert b"_xmlsignatures" not in parts["_rels/.rels"]
    assert b"_xmlsignatures" not in parts["[Content_Types].xml"]
    assert not any(b"Jane Signer" in part for part in parts.values())
    assert documents.SIGNATURE_NOTE in notes
    after = documents.inspect_office(cleaned)
    assert not any("signature" in f.lower() for f in after.findings)


def test_pdf_digital_signature_is_removed() -> None:
    data = signed_pdf()
    before = documents.inspect_pdf(data).findings
    assert any(f.startswith("Digital signature (object ")
               and "Name: Jane Signer" in f for f in before)
    assert "Document security store (signature certificates)" in before
    cleaned, notes = documents.clean_pdf(data)
    assert b"Jane Signer" not in cleaned
    assert documents.SIGNATURE_NOTE in notes
    reader = PdfReader(io.BytesIO(cleaned))
    root = reader.trailer["/Root"]
    assert "/DSS" not in root and "/Perms" not in root
    assert "/SigFlags" not in root["/AcroForm"]
    after = documents.inspect_pdf(cleaned).findings
    assert not any("signature" in f.lower() for f in after)


def _damaged_entry(data: bytes, name: str) -> bytes:
    info = zipfile.ZipFile(io.BytesIO(data)).getinfo(name)
    raw = bytearray(data)
    off = info.header_offset
    start = (off + 30 + int.from_bytes(raw[off + 26:off + 28], "little")
             + int.from_bytes(raw[off + 28:off + 30], "little"))
    raw[start + info.compress_size // 2] ^= 0xFF
    return bytes(raw)


def _replaced_entry(data: bytes, name: str, body: bytes) -> bytes:
    members = zip_members(data)
    members[name] = body
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for member, content in members.items():
            zf.writestr(member, content)
    return out.getvalue()


@pytest.mark.parametrize("damaged", [
    _damaged_entry(make_docx(), "word/document.xml"),
    _replaced_entry(make_docx(), "_rels/.rels",
                    b'<?xml version="1.0" encoding="UTF-0"?>'
                    b"<Relationships/>"),
], ids=["bad-entry", "unknown-encoding"])
@pytest.mark.parametrize("handle", [documents.inspect_office,
                                    documents.clean_office])
def test_damaged_office_part_is_a_clear_error(damaged: bytes,
                                              handle: Any) -> None:
    with pytest.raises(ValueError, match="damaged Office file"):
        handle(damaged)


def test_deeply_nested_pdf_is_cleaned_or_a_clear_error() -> None:
    data = make_pdf().replace(
        b"endobj", b"endobj\n99 0 obj\n" + b"[" * 100_000
        + b"]" * 100_000 + b"\nendobj", 1)
    try:
        documents.inspect_pdf(data)
        documents.clean_pdf(data)
    except ValueError as e:
        assert "damaged or unsupported PDF" in str(e)


def test_pdf_with_broken_info_is_a_clear_error() -> None:
    data = make_pdf().replace(
        b"<<\n/Producer (pypdf)\n/Author (Jane Doe)\n/Creator (Word)\n>>",
        b"<>")
    with pytest.raises(ValueError, match="damaged or unsupported PDF"):
        documents.clean_pdf(data)


def test_pdf_stream_over_decompression_limit_is_skipped() -> None:
    bomb = zlib.compress(b"\0" * 80_000_000, 9)
    data = make_pdf().replace(
        b"endobj", b"endobj\n97 0 obj\n<</Length %d /Filter /FlateDecode>>"
        b"stream\n" % len(bomb) + bomb + b"\nendstream\nendobj", 1)
    assert documents.inspect_pdf(data).findings
