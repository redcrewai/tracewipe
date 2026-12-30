import base64
import io
import random
import time
import zipfile
import zlib
from pathlib import PurePosixPath
from typing import Any
import pytest
from lxml import etree
from PIL import Image, PngImagePlugin
from pypdf import PdfReader, PdfWriter
from pypdf.errors import DependencyError
from pypdf.generic import (ArrayObject, ByteStringObject, DictionaryObject,
                           NameObject, NumberObject, StreamObject,
                           TextStringObject)
from tracewipe import documents
from samples import (CP_NS, OFFICE_SECRETS, PDF_SECRETS, W15_NS, W_NS,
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


@pytest.mark.parametrize("data, text", [
    ("caf\u00e9".encode(), "caf\u00e9"),
    (b"\xef\xbb\xbfhi", "hi"),
    (b"\xff\xfe" + "hi".encode("utf-16-le"), "hi"),
    (b"\xfe\xff" + "hi".encode("utf-16-be"), "hi"),
    (b"caf\xe9", None), (b"\xff\xfeh", None), (b"\xef\xbb\xbf\xe9", None),
    ("\u3053\u308c".encode("iso2022_jp"), None),
    ("\uc548\ub155".encode("iso2022_kr"), None),
    ("\u043f\u0440\u0438 \u0432\n".encode("utf-16-le"), None),
    ("\u043f\u0440\u0438 \u0432\n".encode("utf-16-be"), None),
    ("hi there\n".encode("utf-16-le"), None),
    ("Wait\u2026 I am here".encode("utf-16-le"), None),
    ("Wait\u2026 I am here".encode("utf-16-be"), None),
    ("\u201cYes\u201d \u2022 no\u2122".encode("utf-16-le"), None),
    ("\u0928\u092e \u0926\u0941".encode("utf-16-le"), None),
    (b"name\tage\nanna\x00\t41\n", "name\tage\nanna\x00\t41\n"),
    (b"hidden\x00 zero", "hidden\x00 zero"), (b"\t\t\n", "\t\t\n"),
    (b"", ""),
    (b"\x1b[31mred\x1b(B\x1b[m", "\x1b[31mred\x1b(B\x1b[m")])
def test_decode_text_keeps_the_encoding(data: bytes,
                                        text: str | None) -> None:
    decoded, bom, codec = documents.decode_text(data)
    assert decoded == text
    if decoded is not None:
        assert bom + decoded.encode(codec) == data


def test_leading_comments_do_not_hang_the_html_check() -> None:
    comments = "<!-- a -->\n" * 5000
    started = time.perf_counter()
    assert documents.unchecked_text(comments + "# Title\n", ".md") == []
    assert documents.unchecked_text("<!-- x" * 5000, ".md") == []
    assert documents.unchecked_text(comments + "<html>", ".md")
    assert time.perf_counter() - started < 5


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


def test_office_rotated_jpeg_keeps_its_pixels() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    photo = Image.new("RGB", (16, 8), (200, 40, 40))
    photo.paste((20, 40, 200), (0, 0, 8, 8))
    photo.save(buf, "JPEG", exif=exif.tobytes())
    data = office_with_media("word/media/image1.jpeg", buf.getvalue())
    media = zip_members(documents.clean_office(data)[0])[
        "word/media/image1.jpeg"]
    with (Image.open(buf) as before,
          Image.open(io.BytesIO(media)) as after):
        assert after.size == (16, 8)
        assert after.tobytes() == before.tobytes()
        assert not after.getexif()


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


@pytest.mark.parametrize(("encode", "filters"), [
    (bytes, ["/DCT"]),
    (zlib.compress, ["/Fl", "/DCT"]),
    (zlib.compress, ["/FlateDecode", "/DCT"]),
    (zlib.compress, ["/Fl", "/DCTDecode"]),
    (lambda d: base64.a85encode(d, adobe=True)[2:], ["/A85", "/DCT"]),
    (lambda d: d.hex().encode() + b">", ["/AHx", "/DCT"])])
def test_pdf_cleans_jpeg_behind_short_filter_names(
        encode: Any, filters: list[str]) -> None:
    jpeg = jpeg_with_exif()
    data = _pdf_with(lambda w, p: _image(w, p, encode(jpeg), filters))
    assert any("Exif" in f for f in documents.inspect_pdf(data).findings)
    cleaned, notes = documents.clean_pdf(data)
    assert notes == []
    page = PdfReader(io.BytesIO(cleaned)).pages[0]
    image = page["/Resources"]["/XObject"]["/Im0"].get_object()
    decoded = StreamObject.get_data(image)
    assert image["/Filter"] == "/DCTDecode" and b"Exif" not in decoded
    with Image.open(io.BytesIO(decoded)) as new, Image.open(
            io.BytesIO(jpeg)) as old:
        assert new.tobytes() == old.tobytes()
    after = documents.inspect_pdf(cleaned)
    assert after.findings == [] and after.unchecked == []


@pytest.mark.parametrize("filters", [
    ["/JBIG2Decode"], ["/FlateDecode", "/JBIG2Decode"], ["/FooDecode"]])
def test_pdf_images_with_unread_filters_are_not_clean(
        filters: list[str]) -> None:
    data = _pdf_with(lambda w, p: _image(w, p, b"\x00" * 16, filters))
    cleaned = documents.clean_pdf(data)[0]
    assert any(filters[-1] in u and "not inspected" in u
               for u in documents.inspect_pdf(cleaned).unchecked)


@pytest.mark.parametrize("name", ["/FlateDecode", "/Fl", "/CCITTFaxDecode"])
def test_pdf_images_with_known_filters_are_not_called_unchecked(
        name: str) -> None:
    data = _pdf_with(lambda w, p: _image(
        w, p, zlib.compress(bytes(768)), [name]))
    assert documents.inspect_pdf(data).unchecked == []


def test_pdf_undecodable_image_chain_is_not_clean() -> None:
    data = _pdf_with(lambda w, p: _image(
        w, p, b"not ascii85 \xff\xfe", ["/ASCII85Decode", "/DCTDecode"]))
    cleaned, notes = documents.clean_pdf(data)
    assert notes
    assert any("could not be decoded" in u
               for u in documents.inspect_pdf(cleaned).unchecked)


def web_capture_names(trees: tuple[str, ...]) -> DictionaryObject:
    content_set = pdf_dict(
        S=NameObject("/SPS"), T=TextStringObject("CAPTURE_TITLE"),
        SI=pdf_dict(AU=TextStringObject("https://intranet/CAPTURE_TOKEN"),
                    TS=TextStringObject("D:20210304050607Z")))
    tree = pdf_dict(Kids=ArrayObject([pdf_dict(Names=ArrayObject(
        [TextStringObject("CAPTURE_KEY"), content_set]))]))
    return pdf_dict(
        Dests=pdf_dict(Names=ArrayObject()),
        Fonts=pdf_dict(URLS=TextStringObject("other use")),
        **dict.fromkeys(trees, tree))


@pytest.mark.parametrize("trees", [("URLS", "IDS"), ("URLS",), ("IDS",)])
def test_pdf_web_capture_sources_are_removed(trees: tuple[str, ...]) -> None:
    data = pdf_with("/Names", web_capture_names(trees))
    assert "Web capture sources" in documents.inspect_pdf(data).findings
    cleaned = documents.clean_pdf(data)[0]
    text = pdf_text(cleaned)
    assert "CAPTURE" not in text and "20210304" not in text
    assert "other use" in text
    root = PdfReader(io.BytesIO(cleaned)).root_object
    assert "/Dests" in root["/Names"]
    after = documents.inspect_pdf(cleaned)
    assert after.findings == [] and after.unchecked == []


def test_pdf_web_capture_ids_of_page_templates_are_removed() -> None:
    def build(writer: PdfWriter, page: Any) -> None:
        template = writer._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Template"),
            NameObject("/ID"): TextStringObject("CAPTURE-janedoe")}))
        writer._root_object[NameObject("/Names")] = DictionaryObject({
            NameObject("/Templates"): DictionaryObject({
                NameObject("/Names"): ArrayObject([
                    TextStringObject("a"), template])})})

    data = _pdf_with(build)
    assert "Web capture information" in documents.inspect_pdf(data).findings
    assert "CAPTURE" not in pdf_text(documents.clean_pdf(data)[0])


def test_pdf_web_capture_ids_of_pages_and_images_are_removed() -> None:
    def build(writer: PdfWriter, page: Any) -> None:
        _image(writer, page, b"\x00" * 768, [])
        image = page["/Resources"]["/XObject"]["/Im0"]
        for obj in (page, image):
            obj[NameObject("/ID")] = TextStringObject("CAPTURE-janedoe")
        page[NameObject("/PZ")] = NumberObject(1)

    data = _pdf_with(build)
    found = documents.inspect_pdf(data).findings
    assert "Web capture information" in found
    cleaned = documents.clean_pdf(data)[0]
    assert "CAPTURE" not in pdf_text(cleaned)
    assert "/PZ" not in PdfReader(io.BytesIO(cleaned)).pages[0]
    assert documents.inspect_pdf(cleaned).findings == []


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
        "Part word/document.xml is not linked to the document (retained)",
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
    assert not any("revision and" in line.lower() for line in after)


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
            part = src.read(name)
            if name == "word/_rels/document.xml.rels":
                for old, new in renames.items():
                    part = part.replace(old.removeprefix("word/").encode(),
                                        new.removeprefix("word/").encode())
            dst.writestr(renames.get(name, name), part)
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
    ("\u845b\U000e0100\u4e2d\ufe00", "\u845b\U000e0100\u4e2d\ufe00"),
    ("a\U000e0100b\ufe00", "ab"),
], ids=["vs-after-zwnj", "vs-after-zwj", "zwnj-between-emoji",
        "heart-on-fire", "vs-after-cjk", "vs-after-latin"])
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
    def fail(*_: object) -> bytes:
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


SS_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
AC_NS = "http://schemas.microsoft.com/office/spreadsheetml/2010/11/ac"
RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_REL = ("http://schemas.openxmlformats.org/officeDocument/2006/"
           "relationships")
THUMBNAIL_REL = ("http://schemas.openxmlformats.org/package/2006/"
                 "relationships/metadata/thumbnail")
PRIVATE_FOLDER = "C:\\Users\\janedoe\\Secret\\"


@pytest.mark.parametrize("body,kept", [
    (f'<mc:AlternateContent xmlns:mc="{MC_NS}"><mc:Choice Requires="x15">'
     f'<x:absPath xmlns:x="{AC_NS}" url="{PRIVATE_FOLDER}"/></mc:Choice>'
     f'</mc:AlternateContent>', []),
    (f'<x:absPath xmlns:x="{AC_NS}" url="{PRIVATE_FOLDER}"/>', []),
    (f'<mc:AlternateContent xmlns:mc="{MC_NS}"><mc:Choice Requires="x15">'
     f'<x:absPath xmlns:x="{AC_NS}" url="{PRIVATE_FOLDER}"/></mc:Choice>'
     f'<mc:Fallback><other/></mc:Fallback></mc:AlternateContent>',
     [b"Choice", b"Fallback"]),
], ids=["wrapped", "bare", "with-fallback"])
def test_office_workbook_folder_path_is_removed(body: str,
                                                kept: list[bytes]) -> None:
    data = docx_with({"xl/workbook.xml": (
        f'<workbook xmlns="{SS_NS}"><workbookPr/>{body}<sheets/></workbook>'
    ).encode()})
    before = documents.inspect_office(data)
    assert f"Workbook folder path: {PRIVATE_FOLDER}" in before.findings
    cleaned = documents.clean_office(data)[0]
    part = zip_members(cleaned)["xl/workbook.xml"]
    assert b"janedoe" not in part and b"absPath" not in part
    assert b"workbookPr" in part and b"sheets" in part
    assert (b"AlternateContent" in part) is bool(kept)
    assert all(name in part for name in kept)
    after = documents.inspect_office(cleaned).findings
    assert not any("folder path" in f for f in after)
    assert documents.office_value_residuals(cleaned, before.values) == []


def test_office_template_path_is_removed() -> None:
    target = "file:///C:\\Users\\janedoe\\Templates\\Secret.dotm"
    data = docx_with({
        "word/settings.xml": (
            f'<w:settings xmlns:w="{W_NS}" xmlns:r="{DOC_REL}">'
            f'<w:zoom w:percent="100"/><w:attachedTemplate r:id="rId1"/>'
            f'</w:settings>').encode(),
        "word/_rels/settings.xml.rels": (
            f'<Relationships xmlns="{RELS_NS}"><Relationship Id="rId1" '
            f'Type="{DOC_REL}/attachedTemplate" Target="{target}" '
            f'TargetMode="External"/><Relationship Id="rId2" '
            f'Type="{DOC_REL}/image" Target="media/a.png"/>'
            f'</Relationships>').encode()})
    before = documents.inspect_office(data)
    assert f"Attached template: {target}" in before.findings
    cleaned = documents.clean_office(data)[0]
    parts = zip_members(cleaned)
    assert b"janedoe" not in parts["word/_rels/settings.xml.rels"]
    assert b"rId2" in parts["word/_rels/settings.xml.rels"]
    assert b"attachedTemplate" not in parts["word/settings.xml"]
    assert b"zoom" in parts["word/settings.xml"]
    after = documents.inspect_office(cleaned).findings
    assert not any("template" in f.lower() for f in after)
    assert documents.office_value_residuals(cleaned, before.values) == []


@pytest.mark.parametrize("name,linked", [
    ("docProps/thumbnail.jpeg", True), ("docProps/thumbnail.emf", True),
    ("docProps/thumbnail.wmf", False), ("preview/first.png", True)])
def test_office_preview_thumbnail_is_removed(name: str,
                                             linked: bool) -> None:
    members = zip_members(make_docx())
    rel = (f'<Relationship Id="rT" Type="{THUMBNAIL_REL}" '
           f'Target="{name}"/>' if linked else "")
    rels = members["_rels/.rels"].decode().replace(
        "</Relationships>", rel + "</Relationships>")
    types = members["[Content_Types].xml"].decode().replace(
        "</Types>", f'<Override PartName="/{name}" ContentType="image/x"/>'
                    f'</Types>')
    data = docx_with({"_rels/.rels": rels.encode(),
                      "[Content_Types].xml": types.encode(),
                      name: b"\x01\x00preview"})
    before = documents.inspect_office(data)
    assert any(f.startswith(f"Preview thumbnail {name}")
               for f in before.findings)
    assert not any(name in u for u in before.unchecked)
    cleaned = documents.clean_office(data)[0]
    parts = zip_members(cleaned)
    assert name not in parts
    assert name.encode() not in parts["_rels/.rels"]
    assert name.encode() not in parts["[Content_Types].xml"]
    assert parts.keys() == zip_members(make_docx()).keys()
    after = documents.inspect_office(cleaned)
    assert not any("humbnail" in f for f in after.findings)


def test_office_thumbnail_link_does_not_remove_other_parts() -> None:
    members = zip_members(make_docx())
    rels = members["_rels/.rels"].decode().replace(
        "</Relationships>",
        f'<Relationship Id="rT" Type="{THUMBNAIL_REL}" '
        f'Target="word/document.xml"/></Relationships>')
    cleaned = documents.clean_office(
        docx_with({"_rels/.rels": rels.encode()}))[0]
    assert "word/document.xml" in zip_members(cleaned)


@pytest.mark.parametrize("root", [
    f'<w:rsids xmlns:w="{W_NS}"/>',
    f'<w:attachedTemplate xmlns:w="{W_NS}"/>',
    f'<x:absPath xmlns:x="{AC_NS}" url="C:\\a"/>'])
def test_office_removable_root_element_does_not_crash(root: str) -> None:
    data = docx_with({"word/settings.xml": root.encode()})
    assert "word/settings.xml" in zip_members(documents.clean_office(data)[0])


def word_part(body: str) -> bytes:
    return (f'<w:x xmlns:w="{W_NS}" xmlns:r="{DOC_REL}"><w:keep/>{body}'
            f'</w:x>').encode()


def external_rel(kind: str, target: str) -> bytes:
    return (f'<Relationships xmlns="{RELS_NS}"><Relationship Id="r1" '
            f'Type="{DOC_REL}/{kind}" Target="{target}" '
            f'TargetMode="External"/></Relationships>').encode()


LOCAL_FILE = "file:///C:\\Users\\janedoe\\data.xlsx"


@pytest.mark.parametrize("name,part,finding", [
    ("xl/pivotCache/pivotCacheDefinition1.xml",
     f'<pivotCacheDefinition xmlns="{SS_NS}" refreshedBy="janedoe" '
     f'refreshedDate="45000.5"><keep/></pivotCacheDefinition>'.encode(),
     "Pivot table refreshed by: janedoe"),
    ("word/settings.xml", word_part(
        '<w:docVars><w:docVar w:name="owner" w:val="janedoe"/></w:docVars>'),
     "Document variable owner: janedoe"),
    ("word/settings.xml", word_part(
        '<w:mailMerge><w:connectString w:val="Source=C:\\Users\\janedoe"/>'
        '<w:dataSource r:id="r1"/></w:mailMerge>'),
     "Mail merge settings: Source=C:\\Users\\janedoe"),
    ("word/_rels/settings.xml.rels",
     external_rel("mailMergeSource", LOCAL_FILE),
     f"Mail merge source: {LOCAL_FILE}"),
    ("word/_rels/settings.xml.rels",
     external_rel("mailMergeHeaderSource", LOCAL_FILE),
     f"Mail merge source: {LOCAL_FILE}"),
    ("word/styles.xml", word_part("<!-- made by janedoe -->"),
     "Hidden XML notes in word/styles.xml: made by janedoe"),
    ("word/styles.xml", word_part("<?app janedoe?>"),
     "Hidden XML notes in word/styles.xml: app janedoe"),
    ("word/styles.xml",
     b"<!--janedoe-->" + word_part("") + b"<?end janedoe?>",
     "Hidden XML notes in word/styles.xml: janedoe; end janedoe"),
], ids=["pivot", "variables", "merge-query", "merge-source", "merge-header",
        "comment", "instruction", "outside-root"])
def test_office_hidden_identity_is_removed(name: str, part: bytes,
                                           finding: str) -> None:
    data = docx_with({name: part})
    before = documents.inspect_office(data)
    assert finding in before.findings
    cleaned = documents.clean_office(data)[0]
    result = zip_members(cleaned)[name]
    assert b"janedoe" not in result and b"45000" not in result
    assert (b"keep" in part) is (b"keep" in result)
    after = documents.inspect_office(cleaned)
    assert not any("janedoe" in f for f in after.findings)
    assert documents.office_value_residuals(cleaned, before.values) == []


def test_office_text_around_a_removed_comment_is_kept() -> None:
    data = docx_with({"word/styles.xml": word_part(
        "<w:t>one<!--janedoe--> two<?x janedoe?> three</w:t>")})
    part = zip_members(documents.clean_office(data)[0])["word/styles.xml"]
    assert b"<w:t>one two three</w:t>" in part


def test_office_mail_merge_recipients_are_removed() -> None:
    types = zip_members(make_docx())["[Content_Types].xml"].decode().replace(
        "</Types>", '<Override PartName="/word/recipientData.xml" '
                    'ContentType="application/xml"/></Types>')
    rels = (f'<Relationships xmlns="{RELS_NS}"><Relationship Id="r2" '
            f'Type="{DOC_REL}/recipientData" Target="recipientData.xml"/>'
            f'</Relationships>')
    data = docx_with({
        "[Content_Types].xml": types.encode(),
        "word/_rels/settings.xml.rels": rels.encode(),
        "word/recipientData.xml":
            f'<w:recipients xmlns:w="{W_NS}"/>'.encode()})
    assert ("Mail merge recipient list word/recipientData.xml"
            in documents.inspect_office(data).findings)
    parts = zip_members(documents.clean_office(data)[0])
    assert "word/recipientData.xml" not in parts
    assert not any(b"recipientData" in part for part in parts.values())


def test_office_recipient_link_does_not_remove_other_parts() -> None:
    data = docx_with({"word/_rels/settings.xml.rels": (
        f'<Relationships xmlns="{RELS_NS}"><Relationship Id="r2" '
        f'Type="{DOC_REL}/recipientData" Target="document.xml"/>'
        f'</Relationships>').encode()})
    assert "word/document.xml" in zip_members(documents.clean_office(data)[0])


@pytest.mark.parametrize("attribute,text,expected", [
    ("descr", "C:\\Users\\janedoe\\my photos\\cat.v2.jpg", ""),
    ("descr", "A cat. C:\\Users\\janedoe\\cat.jpg", "A cat."),
    ("descr", "file:///home/janedoe/cat.png on a mat", "on a mat"),
    ("title", "\\\\server\\janedoe\\cat.png", ""),
    ("descr", "/Users/janedoe/Desktop", ""),
    ("name", "C:\\Users\\janedoe\\cat.jpg", "Picture"),
    ("descr", "See https://example.com/home/cat.png", None),
    ("descr", "Ratio 3:1 and/or home/away", None),
    ("name", "Picture 1", None),
])
def test_office_picture_path_is_removed_and_alt_text_kept(
        attribute: str, text: str, expected: str | None) -> None:
    data = docx_with({"word/header1.xml": word_part(
        f'<wp:docPr xmlns:wp="urn:wp" id="1" {attribute}="{text}"/>')})
    found = [f for f in documents.inspect_office(data).findings
             if f.startswith("File path in a picture description")]
    assert bool(found) is (expected is not None)
    cleaned = documents.clean_office(data)[0]
    part = zip_members(cleaned)["word/header1.xml"].decode()
    value = text if expected is None else expected
    assert f'{attribute}="{value}"' in part
    assert not any(f.startswith("File path in a picture") for f in
                   documents.inspect_office(cleaned).findings)


def test_office_old_style_picture_path_is_removed() -> None:
    data = docx_with({"word/header1.xml": word_part(
        '<v:shape xmlns:v="urn:schemas-microsoft-com:vml" '
        'alt="C:\\Users\\janedoe\\cat.jpg"><v:imagedata '
        'xmlns:o="urn:schemas-microsoft-com:office:office" '
        'o:title="C:\\Users\\janedoe\\cat.jpg"/></v:shape>')})
    part = zip_members(documents.clean_office(data)[0])["word/header1.xml"]
    assert b"janedoe" not in part and b"imagedata" in part


@pytest.mark.parametrize("name,part,finding", [
    ("xl/externalLinks/_rels/externalLink1.xml.rels",
     external_rel("externalLinkPath", LOCAL_FILE),
     f"Link to a local file: {LOCAL_FILE} (retained)"),
    ("word/_rels/header1.xml.rels", external_rel("image", LOCAL_FILE),
     f"Link to a local file: {LOCAL_FILE} (retained)"),
    ("ppt/slides/_rels/slide1.xml.rels",
     external_rel("oleObject", "\\\\server\\janedoe\\a.xlsx"),
     "Link to a local file: \\\\server\\janedoe\\a.xlsx (retained)"),
    ("word/_rels/header1.xml.rels",
     external_rel("hyperlink", "FILE:///C:/Users/jane%20doe/a.txt"),
     "Link to a local file: FILE:///C:/Users/jane%20doe/a.txt (retained)"),
    ("word/header1.xml", word_part(
        '<w:instrText>INCLUDEPICTURE "C:\\\\Users\\\\janedoe\\\\a.png"'
        '</w:instrText>'),
     'Link to a local file: INCLUDEPICTURE "C:\\\\Users\\\\janedoe\\\\a.png"'
     ' (retained)'),
    ("xl/connections.xml",
     f'<connections xmlns="{SS_NS}"><connection id="1" name="Sales" '
     f'sourceFile="C:\\Users\\janedoe\\d.csv"><dbPr connection="Password='
     f'hunter2"/></connection></connections>'.encode(),
     "Data connection Sales: C:\\Users\\janedoe\\d.csv (retained)"),
], ids=["workbook", "picture", "ole", "hyperlink", "field", "connection"])
def test_office_local_links_are_kept_and_reported(name: str, part: bytes,
                                                  finding: str) -> None:
    data = docx_with({name: part})
    cleaned = documents.clean_office(data)[0]
    assert zip_members(cleaned)[name] == part
    after = documents.inspect_office(cleaned).findings
    assert finding in after
    assert not any("hunter2" in f for f in after)


def test_office_web_links_are_not_reported() -> None:
    data = docx_with({"word/_rels/header1.xml.rels": external_rel(
        "hyperlink", "https://example.com/Users/a")})
    assert not any("Link to a local file" in f for f in
                   documents.inspect_office(data).findings)


def test_office_too_many_comments_are_refused(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "MAX_XML_ITEMS", 1000)
    data = docx_with({"word/styles.xml": word_part("<!--a-->" * 1001)})
    with pytest.raises(ValueError, match="too many elements"):
        documents.inspect_office(data)


@pytest.mark.parametrize("name,part,finding", [
    ("word/settings.xml", word_part(
        '<w14:docId xmlns:w14="http://schemas.microsoft.com/office/word/'
        '2010/wordml" w14:val="7A3B21C4"/>'), "Document ID: 7A3B21C4"),
    ("word/settings.xml", word_part(
        '<w15:docId xmlns:w15="http://schemas.microsoft.com/office/word/'
        '2012/wordml" w15:val="{7A3B21C4}"/>'), "Document ID: {7A3B21C4}"),
    ("xl/workbook.xml",
     f'<workbook xmlns="{SS_NS}"><xr:revisionPtr xmlns:xr="http://schemas.'
     f'microsoft.com/office/spreadsheetml/2014/revision" documentId="8_'
     f'7A3B21C4"/><keep/></workbook>'.encode(), "Document ID: 8_7A3B21C4"),
    ("xl/workbook.xml",
     f'<workbook xmlns="{SS_NS}"><keep/><customWorkbookViews>'
     f'<customWorkbookView name="7A3B21C4 - Personal View" guid="1"/>'
     f'</customWorkbookViews></workbook>'.encode(),
     "Custom view: 7A3B21C4 - Personal View"),
    ("xl/worksheets/sheet1.xml",
     f'<worksheet xmlns="{SS_NS}"><keep/><scenario name="Best" '
     f'user="7A3B21C4" comment="Created by 7A3B21C4 on 1/1/2024"/>'
     f'</worksheet>'.encode(), "Scenario author: 7A3B21C4"),
    ("word/header1.xml", word_part(
        '<w:permStart w:id="1" w:ed="CORP\\7A3B21C4"/>'),
     "Editing permission: CORP\\7A3B21C4"),
], ids=["w14-id", "w15-id", "excel-id", "view", "scenario", "permission"])
def test_office_persistent_ids_and_user_names_are_removed(
        name: str, part: bytes, finding: str) -> None:
    data = docx_with({name: part})
    before = documents.inspect_office(data)
    assert finding in before.findings
    cleaned = documents.clean_office(data)[0]
    result = zip_members(cleaned)[name]
    assert b"7A3B21C4" not in result and b"keep" in result
    label = finding.split(":")[0]
    assert not any(f.startswith(label) for f in
                   documents.inspect_office(cleaned).findings)
    assert documents.office_value_residuals(cleaned, before.values) == []


def test_office_custom_views_keep_different_names() -> None:
    views = "".join(f'<customWorkbookView name="{n}" guid="{n}"/>'
                    for n in ("Ann", "Bob"))
    data = docx_with({"xl/workbook.xml": (
        f'<workbook xmlns="{SS_NS}">{views}</workbook>').encode()})
    part = zip_members(documents.clean_office(data)[0])["xl/workbook.xml"]
    assert b'name="View 1"' in part and b'name="View 2"' in part


def test_office_scenario_comment_without_the_user_is_kept() -> None:
    data = docx_with({"xl/worksheets/sheet1.xml": (
        f'<worksheet xmlns="{SS_NS}"><scenario name="Best" user="Ann" '
        f'comment="High price"/></worksheet>').encode()})
    parts = zip_members(documents.clean_office(data)[0])
    assert b'comment="High price"' in parts["xl/worksheets/sheet1.xml"]


@pytest.mark.parametrize("name,part,finding", [
    ("ppt/presProps.xml",
     b'<p:presentationPr xmlns:p="urn:p"><p:htmlPubPr '
     b'target="C:\\Users\\janedoe\\a.htm"/></p:presentationPr>',
     "File path in ppt/presProps.xml: C:\\Users\\janedoe\\a.htm (retained)"),
    ("ppt/tags/tag1.xml",
     b'<p:tagLst xmlns:p="http://schemas.openxmlformats.org/presentationml/'
     b'2006/main"><p:tag name="OWNER" val="janedoe"/></p:tagLst>',
     "Presentation tag OWNER: janedoe (retained)"),
], ids=["path", "tag"])
def test_office_other_private_data_is_reported(name: str, part: bytes,
                                               finding: str) -> None:
    cleaned = documents.clean_office(docx_with({name: part}))[0]
    assert zip_members(cleaned)[name] == part
    assert finding in documents.inspect_office(cleaned).findings


def pdf_with(key: str, value: Any, on_page: bool = False) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf())))
    target = writer.pages[0] if on_page else writer._root_object
    if isinstance(value, StreamObject):
        value = writer._add_object(value)
    target[NameObject(key)] = value
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def pdf_dict(**items: Any) -> DictionaryObject:
    return DictionaryObject({NameObject(f"/{key}"): value
                             for key, value in items.items()})


def pdf_with_xref_stream() -> bytes:
    out = bytearray(b"%PDF-1.5\n")
    offsets = []
    for number, body in enumerate((
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 9 9]>>"), 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    offsets.append(len(out))
    table = bytes(5) + b"".join(
        b"\x01" + offset.to_bytes(3, "big") + b"\x00" for offset in offsets)
    out += (b"4 0 obj\n<</Type/XRef/Size 5/W[1 3 1]/Root 1 0 R/Length %d>>"
            b"stream\n%s\nendstream\nendobj\nstartxref\n%d\n%%%%EOF"
            % (len(table), table, offsets[-1]))
    return bytes(out)


def test_pdf_cross_reference_stream_is_not_reported() -> None:
    assert documents.inspect_pdf(pdf_with_xref_stream()).findings == []


def test_pdf_private_record_is_not_taken_for_an_annotation() -> None:
    record = pdf_dict(M=TextStringObject("D:20240101"),
                      NM=TextStringObject("part-7"))
    data = pdf_with("/Extra", record)
    cleaned, _ = documents.clean_pdf(data)
    for pdf in (data, cleaned):
        root = PdfReader(io.BytesIO(pdf)).trailer["/Root"]
        assert root["/Extra"] == record
    assert not any("annotation" in line
                   for line in documents.inspect_pdf(cleaned).findings)


def test_pdf_typed_object_is_not_taken_for_document_information() -> None:
    record = pdf_dict(Type=NameObject("/Record"),
                      Author=TextStringObject("Jane Roe"))
    found = documents.inspect_pdf(pdf_with("/Extra", record)).findings
    assert any("/Extra" in line for line in found)
    assert not any(line.startswith("Document information")
                   and "Jane Roe" in line for line in found)


def pdf_stream(data: bytes) -> StreamObject:
    stream = StreamObject()
    stream.set_data(data)
    return stream


@pytest.mark.parametrize("key,value,on_page,finding", [
    ("/Thumb", pdf_stream(b"janedoe"), True, "1 page thumbnail"),
    ("/SpiderInfo", pdf_dict(V=TextStringObject("janedoe")), False,
     "Web capture information"),
    ("/OCUsage", pdf_dict(CreatorInfo=pdf_dict(
        Creator=TextStringObject("janedoe"))), False,
     "1 layer creator record"),
    ("/Annots", ArrayObject([pdf_dict(
        Type=NameObject("/Annot"), Subtype=NameObject("/Text"),
        Rect=ArrayObject([NumberObject(0)] * 4),
        NM=TextStringObject("janedoe"))]), True, "1 annotation ID"),
], ids=["thumbnail", "web-capture", "layer-creator", "annotation-id"])
def test_pdf_private_records_are_removed(key: str, value: Any, on_page: bool,
                                         finding: str) -> None:
    data = pdf_with(key, value, on_page)
    assert finding in documents.inspect_pdf(data).findings
    cleaned = documents.clean_pdf(data)[0]
    assert finding not in documents.inspect_pdf(cleaned).findings
    assert b"janedoe" not in cleaned


@pytest.mark.parametrize("action", [
    pdf_dict(S=NameObject("/URI"),
             URI=TextStringObject("file:///C:/Users/janedoe/a.txt")),
    pdf_dict(S=NameObject("/GoToR"),
             F=TextStringObject("C:\\Users\\janedoe\\a.pdf")),
    pdf_dict(S=NameObject("/Launch"),
             F=pdf_dict(UF=TextStringObject("\\\\server\\janedoe\\a.pdf"))),
], ids=["uri", "document", "launch"])
def test_pdf_local_paths_are_reported(action: DictionaryObject) -> None:
    cleaned = documents.clean_pdf(pdf_with("/OpenAction", action))[0]
    found = [f for f in documents.inspect_pdf(cleaned).findings
             if f.startswith("File path in object ")]
    assert len(found) == 1
    assert "janedoe" in found[0] and found[0].endswith("(retained)")


@pytest.mark.parametrize("text, found", [
    ("C:\\Users\\jane\\a.jpg", True),
    ("C:\\Users\\jane\\a.jpg\n", True),
    ("Photo:\r\nC:\\Users\\jane\\a.jpg", True), ("A caption\n", False),
    ("\x01C:\\\x02\x03", False)])
def test_pdf_paths_in_text_with_line_breaks_are_reported(
        text: str, found: bool) -> None:
    data = pdf_with("/StructTreeRoot", pdf_dict(Alt=TextStringObject(text)))
    assert any(line.startswith("File path in object ") for line in
               documents.inspect_pdf(data).findings) is found


def test_pdf_web_links_are_not_reported() -> None:
    data = pdf_with("/OpenAction", pdf_dict(
        S=NameObject("/URI"),
        URI=TextStringObject("https://example.com/home/a.pdf")))
    assert not any("File path" in f
                   for f in documents.inspect_pdf(data).findings)


@pytest.mark.parametrize("key,value,expected", [
    ("/OpenAction", pdf_dict(S=NameObject("/JavaScript"),
                             JS=TextStringObject("app.alert(1)")),
     "JavaScript"),
    ("/AcroForm", pdf_dict(XFA=pdf_stream(b"<x/>")), "XFA form data"),
], ids=["script", "xfa"])
def test_pdf_scripts_and_xfa_are_not_called_clean(key: str, value: Any,
                                                  expected: str) -> None:
    cleaned = documents.clean_pdf(pdf_with(key, value))[0]
    assert any(expected in u
               for u in documents.inspect_pdf(cleaned).unchecked)


APP_NS = ("http://schemas.openxmlformats.org/officeDocument/2006/"
          "extended-properties")


@pytest.mark.parametrize("name,part,finding", [
    ("docProps/app.xml",
     f'<Properties xmlns="{APP_NS}"><Pages>3</Pages><Owner>janedoe</Owner>'
     f'</Properties>'.encode(), "Application property Owner: janedoe"),
    ("xl/workbook.xml",
     f'<workbook xmlns="{SS_NS}"><definedName name="Pages" '
     f'comment="janedoe">1</definedName></workbook>'.encode(),
     "Defined name comment: janedoe"),
    ("word/settings.xml", word_part(
        '<w:writeProtection w:owner="janedoe" w:hash="Pages"/>'),
     "Write protection value: janedoe"),
], ids=["app-field", "name-comment", "write-protection"])
def test_office_unneeded_values_are_removed(name: str, part: bytes,
                                            finding: str) -> None:
    data = docx_with({name: part})
    assert finding in documents.inspect_office(data).findings
    cleaned = documents.clean_office(data)[0]
    result = zip_members(cleaned)[name]
    assert b"janedoe" not in result and b"Pages" in result
    assert finding not in documents.inspect_office(cleaned).findings


@pytest.mark.parametrize("name,part,finding", [
    ("word/header1.xml", word_part(
        '<w:sdtPr><w:alias w:val="janedoe"/><w:tag w:val="t1"/></w:sdtPr>'),
     "Content control names in word/header1.xml: janedoe; t1 (retained)"),
    ("word/header1.xml", word_part('<w:p owner="janedoe"/>'),
     "Unknown data in word/header1.xml: owner (retained)"),
    ("word/header1.xml", word_part('<j:x xmlns:j="urn:jd" j:y="janedoe"/>'),
     "Unknown data in word/header1.xml: x; y (retained)"),
    ("extra/notes.xml", b"<n>janedoe</n>",
     "Part extra/notes.xml is not linked to the document (retained)"),
], ids=["control", "attribute", "namespace", "unlinked"])
def test_office_unknown_data_is_reported(name: str, part: bytes,
                                         finding: str) -> None:
    cleaned = documents.clean_office(docx_with({name: part}))[0]
    assert zip_members(cleaned)[name] == part
    assert finding in documents.inspect_office(cleaned).findings


def test_pdf_page_comments_are_removed() -> None:
    content = (b"% janedoe\nq (100% \\) (50%) ok) Tj\r%janedoe\rQ "
               b"[<41> (a)] TJ %janedoe")
    for stream in (pdf_stream(content), pdf_stream(content).flate_encode()):
        data = pdf_with("/Contents", stream, on_page=True)
        assert any(f.startswith("3 comments in page content: janedoe")
                   for f in documents.inspect_pdf(data).findings)
        cleaned = documents.clean_pdf(data)[0]
        page = PdfReader(io.BytesIO(cleaned)).pages[0]
        assert page["/Contents"].get_object().get_data() == (
            b"\nq (100% \\) (50%) ok) Tj\r\rQ [<41> (a)] TJ ")
        assert not any("page content" in f for f in
                       documents.inspect_pdf(cleaned).findings)


def test_pdf_inline_images_are_not_damaged() -> None:
    content = (b"%janedoe\nBI /W 2 /H 1 /BPC 8 /CS /G ID %\n\nEI Q\n"
               b"% made by janedoe\nq")
    cleaned = documents.clean_pdf(pdf_with(
        "/Contents", pdf_stream(content), on_page=True))[0]
    page = PdfReader(io.BytesIO(cleaned)).pages[0]
    assert page["/Contents"].get_object().get_data() == content[8:]
    assert ("1 comment in page content that may be picture or text data: "
            "made by janedoe (retained)"
            in documents.inspect_pdf(cleaned).findings)


def pdf_with_content(*pages: list[StreamObject]) -> bytes:
    writer = PdfWriter()
    added: dict[int, Any] = {}
    for streams in pages:
        for stream in streams:
            if id(stream) not in added:
                added[id(stream)] = writer._add_object(stream)
        refs = [added[id(stream)] for stream in streams]
        page = writer.add_blank_page(50, 50)
        page[NameObject("/Contents")] = (ArrayObject(refs) if len(refs) > 1
                                         else refs[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def page_content(data: bytes, number: int = 0) -> list[bytes]:
    page = PdfReader(io.BytesIO(data)).pages[number]
    contents = page["/Contents"].get_object()
    parts = contents if isinstance(contents, ArrayObject) else [contents]
    return [part.get_object().get_data() for part in parts]


PIXELS = b"\x10%\x80\x90\xa0%\xb0\xc0"


@pytest.mark.parametrize("parts", [
    [b"BI /W 4 /H 2 /D [0 1]ID " + PIXELS + b"\nEI Q"],
    [b"BI /W 4 /H 2 /DP <</K 0>>ID " + PIXELS + b"\nEI Q"],
    [b"BI /W 4 /H 2 /X (a)ID " + PIXELS + b"\nEI Q"],
    [b"BI /W 4 /H 2 /X <00>ID " + PIXELS + b"\nEI Q"],
    [b"BI /W 4 /H 2 /X {}ID " + PIXELS + b"\nEI Q"],
    [b"BI /W 4 /H 2\x00ID " + PIXELS + b"\nEI Q"],
    [b"BI /W 4 /H 2 ID\x00" + PIXELS + b"\nEI Q"],
    [b"BI/W 4/H 2/F/A85 ID%5sdq,77Kd<~>\nEI Q"],
    [b"q(a)BI/W 4/H 2/F/A85 ID%5sdq,77Kd<~>\nEI Q"],
    [b"q BI /W 4 /H 2 ID", PIXELS + b"\nEI Q"],
    [b"q BI", b"/W 4 /H 2]ID " + PIXELS + b"\nEI Q"],
    [b"q BI /W 4 /H 2 ID " + PIXELS[:3], PIXELS[3:] + b"\nEI Q"],
    [b"BT (ab", b"%cd) Tj ET"]])
def test_pdf_picture_and_text_data_is_not_cut(parts: list[bytes]) -> None:
    data = pdf_with_content([pdf_stream(part) for part in parts])
    assert page_content(documents.clean_pdf(data)[0]) == parts


def test_pdf_comments_are_removed_from_every_part() -> None:
    data = pdf_with_content([pdf_stream(b"%by janedoe\nq"),
                             pdf_stream(b"%again janedoe\nQ")])
    assert ("2 comments in page content: by janedoe; again janedoe"
            in documents.inspect_pdf(data).findings)
    cleaned = documents.clean_pdf(data)[0]
    assert page_content(cleaned) == [b"\nq", b"\nQ"]


def test_pdf_shared_part_is_kept_when_one_page_needs_it() -> None:
    shared = pdf_stream(b"%by janedoe\nEI Q")
    data = pdf_with_content([shared], [pdf_stream(b"q BI /W 1 ID"), shared])
    scan = documents._scan_content(PdfReader(io.BytesIO(data)).root_object)
    assert not any(spans for _, _, spans in scan.comments.values())
    assert scan.retained and set(scan.retained) == {b"by janedoe"}
    cleaned = documents.clean_pdf(data)[0]
    assert page_content(cleaned, 1) == [b"q BI /W 1 ID",
                                        b"%by janedoe\nEI Q"]
    assert any("janedoe (retained)" in f
               for f in documents.inspect_pdf(cleaned).findings)


@pytest.mark.parametrize("content", [
    b"BI /W 1 ID x\nEI Q %by janedoe\nq", b"(never closed\n%by janedoe\nq"])
def test_pdf_comments_that_may_be_data_are_reported(content: bytes) -> None:
    cleaned = documents.clean_pdf(
        pdf_with_content([pdf_stream(content)]))[0]
    assert page_content(cleaned) == [content]
    assert any("janedoe (retained)" in f
               for f in documents.inspect_pdf(cleaned).findings)


def test_pdf_repeated_parts_do_not_use_up_memory(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "MAX_CONTENT_BYTES", 5000)
    part = pdf_stream(b"%by janedoe\n" + b"q Q " * 100)
    result = documents.inspect_pdf(pdf_with_content([part] * 20))
    assert any("page content" in u for u in result.unchecked)


def test_pdf_layer_user_is_removed() -> None:
    layer = pdf_dict(Type=NameObject("/OCG"), Usage=pdf_dict(
        User=pdf_dict(Name=TextStringObject("janedoe"))))
    data = pdf_with("/OCProperties", pdf_dict(OCGs=ArrayObject([layer])))
    assert "1 layer user record" in documents.inspect_pdf(data).findings
    cleaned = documents.clean_pdf(data)[0]
    assert b"janedoe" not in cleaned
    assert "1 layer user record" not in (
        documents.inspect_pdf(cleaned).findings)


@pytest.mark.parametrize("value", [
    TextStringObject("janedoe"), pdf_stream(b"janedoe")],
    ids=["text", "stream"])
@pytest.mark.parametrize("on_page,place", [
    (False, "the document"), (True, "1 page")])
def test_pdf_custom_keys_are_reported(value: Any, on_page: bool,
                                      place: str) -> None:
    cleaned = documents.clean_pdf(pdf_with("/ACME_User", value, on_page))[0]
    assert (f"Custom data /ACME_User on {place} (retained)"
            in documents.inspect_pdf(cleaned).findings)


@pytest.mark.parametrize("text,reported", [
    ("janedoe", True), ("sRGB IEC61966-2.1", False), ("FOGRA39", False)])
def test_pdf_color_profile_text_is_reported(text: str,
                                            reported: bool) -> None:
    data = pdf_with("/OutputIntents", ArrayObject([pdf_dict(
        S=NameObject("/GTS_PDFA1"), Info=TextStringObject(text))]))
    found = [f for f in documents.inspect_pdf(data).findings
             if f.startswith("Color profile text")]
    assert bool(found) is reported


PC_NS = "http://schemas.microsoft.com/office/powerpoint/2013/main/command"
CHANGES_REL = ("http://schemas.microsoft.com/office/2016/11/relationships/"
               "changesInfo")
CHANGES = (f'<pc:chgInfo xmlns:pc="{PC_NS}"><pc:docChgLst><pc:chgData '
           f'name="Jane Doe" userId="S::jane@example.com" providerId="AD" '
           f'clId="Web-1" dt="2026-01-02T03:04:05"/></pc:docChgLst>'
           f'</pc:chgInfo>').encode()


def test_office_coauthoring_history_is_removed() -> None:
    types = zip_members(make_docx())["[Content_Types].xml"].replace(
        b"</Types>", b'<Override PartName="/ppt/changesInfos/changesInfo1.xml'
        b'" ContentType="application/vnd.ms-powerpoint.changesinfo+xml"/>'
        b"</Types>")
    rels = (f'<Relationships xmlns="{RELS_NS}"><Relationship Id="r1" '
            f'Type="{CHANGES_REL}" Target="changesInfos/changesInfo1.xml"/>'
            f'<Relationship Id="r2" Type="{DOC_REL}/theme" '
            f'Target="theme/theme1.xml"/></Relationships>').encode()
    data = docx_with({"[Content_Types].xml": types,
                      "ppt/_rels/presentation.xml.rels": rels,
                      "ppt/changesInfos/changesInfo1.xml": CHANGES})
    before = documents.inspect_office(data)
    assert ("Co-authoring history: changesInfos/changesInfo1.xml"
            in before.findings)
    assert "Jane Doe" in before.values
    cleaned = documents.clean_office(data)[0]
    members = zip_members(cleaned)
    assert "ppt/changesInfos/changesInfo1.xml" not in members
    assert b"changesInfo" not in b"".join(members.values())
    assert b"theme1.xml" in members["ppt/_rels/presentation.xml.rels"]
    assert not any("history" in f
                   for f in documents.inspect_office(cleaned).findings)


def test_office_coauthoring_times_are_removed() -> None:
    kind = ("http://schemas.microsoft.com/office/2015/10/relationships/"
            "revisionInfo")
    rels = (f'<Relationships xmlns="{RELS_NS}"><Relationship Id="r1" '
            f'Type="{kind}" Target="revisionInfo.xml"/></Relationships>')
    data = docx_with({
        "ppt/_rels/presentation.xml.rels": rels.encode(),
        "ppt/revisionInfo.xml":
            b'<r:revInfo xmlns:r="http://schemas.microsoft.com/office/'
            b'powerpoint/2015/10/main"><r:revLst><r:client id="{1}" v="2" '
            b'dt="2026-01-02T03:04:05"/></r:revLst></r:revInfo>'})
    assert ("Co-authoring history: revisionInfo.xml"
            in documents.inspect_office(data).findings)
    members = zip_members(documents.clean_office(data)[0])
    assert "ppt/revisionInfo.xml" not in members
    assert b"revisionInfo" not in b"".join(members.values())


def test_office_unlinked_coauthoring_names_are_removed() -> None:
    name = "ppt/changesInfos/changesInfo1.xml"
    cleaned = documents.clean_office(docx_with({name: CHANGES}))[0]
    part = zip_members(cleaned)[name]
    assert b"Jane" not in part and b"jane" not in part


def excel_notes(*texts: str, author: str = "Jane Doe") -> bytes:
    notes = "".join(f'<comment ref="A{i}" authorId="0"><text>{text}</text>'
                    f'</comment>' for i, text in enumerate(texts, 1))
    return (f'<comments xmlns="{SS_NS}"><authors><author>{author}</author>'
            f'</authors><commentList>{notes}</commentList></comments>'
            ).encode()


@pytest.mark.parametrize("text, kept", [
    ("<r><t>Jane Doe:</t></r><r><t>\nCheck this</t></r>",
     b"<r><t>Author:</t></r><r><t>\nCheck this</t></r>"),
    ("<t>Jane Doe:\nCheck this</t>", b"<t>Author:\nCheck this</t>")])
def test_office_excel_note_prefix_is_removed(text: str, kept: bytes) -> None:
    data = docx_with({"xl/comments1.xml": excel_notes(text)})
    values = documents.inspect_office(data).values
    cleaned = documents.clean_office(data)[0]
    assert kept in zip_members(cleaned)["xl/comments1.xml"]
    assert documents.office_value_residuals(cleaned, values) == []


def test_office_excel_note_authors_stay_different() -> None:
    thread = "tc={0B3C5E1A-1111-2222-3333-444455556666}"
    names = ["Jane Doe", thread, "John Roe", "Author"]
    authors = "</author><author>".join(names)
    data = docx_with({"xl/comments1.xml": excel_notes(
        "<t>Check this</t>", author=authors)})
    before = documents.inspect_office(data)
    assert {"Jane Doe", "John Roe"} <= before.values
    assert not any(thread in line for line in before.findings)
    cleaned = documents.clean_office(data)[0]
    part = zip_members(cleaned)["xl/comments1.xml"]
    assert [el.text for el in etree.fromstring(part).iter(
        f"{{{SS_NS}}}author")] == ["Author", thread, "Author 2", "Author 3"]
    assert not any("author" in line for line in
                   documents.inspect_office(cleaned).findings)
    assert zip_members(documents.clean_office(cleaned)[0])[
        "xl/comments1.xml"] == part


def test_office_name_inside_an_excel_note_is_reported() -> None:
    data = docx_with({"xl/comments1.xml": excel_notes(
        "<t>Ask Jane Doe: she knows</t>")})
    values = documents.inspect_office(data).values
    cleaned = documents.clean_office(data)[0]
    assert b"Ask Jane Doe: she knows" in zip_members(cleaned)[
        "xl/comments1.xml"]
    assert ("Identity value 'Jane Doe' still present in xl/comments1.xml"
            in documents.office_value_residuals(cleaned, values))


@pytest.mark.parametrize("kind, target", [
    ("externalLinkPath", "https://x-my.sharepoint.com/personal/jane/P.xlsx"),
    ("externalLinkPath", "Pay.xlsx"),
    ("xlExternalLinkPath/xlPathMissing", "Pay.xlsx")])
def test_office_links_to_other_workbooks_are_reported(kind: str,
                                                      target: str) -> None:
    data = docx_with({"xl/externalLinks/_rels/externalLink1.xml.rels":
                      external_rel(kind, target)})
    after = documents.inspect_office(documents.clean_office(data)[0]).findings
    assert (f"Link to another workbook: {target} (retained; can hold values "
            f"copied from it)") in after


CLOUD_FILE = "https://x-my.sharepoint.com/personal/jane/Pay.xlsx"


@pytest.mark.parametrize("name, part, shown", [
    ("word/charts/_rels/chart1.xml.rels",
     external_rel("oleObject", CLOUD_FILE), CLOUD_FILE),
    ("ppt/slides/_rels/slide1.xml.rels",
     external_rel("package", CLOUD_FILE), CLOUD_FILE),
    ("word/header1.xml", word_part(
        f'<w:instrText> LINK Excel.Sheet.12 "{CLOUD_FILE}" \\a '
        f'</w:instrText>'),
     f'LINK Excel.Sheet.12 "{CLOUD_FILE}" \\a')],
    ids=["chart", "package", "field"])
def test_office_links_to_files_in_the_cloud_are_reported(
        name: str, part: bytes, shown: str) -> None:
    cleaned = documents.clean_office(docx_with({name: part}))[0]
    assert zip_members(cleaned)[name] == part
    assert (f"Link to another file: {shown} (retained; can hold values "
            f"copied from it)") in documents.inspect_office(cleaned).findings


def bound_control(mapping: str, store: str, text: str) -> str:
    return (f'<w:sdt><w:sdtPr><w:dataBinding w:prefixMappings="{mapping}" '
            f'w:xpath="/a:b[1]" w:storeItemID="{store}"/><w:text/></w:sdtPr>'
            f'<w:sdtContent><w:r><w:t>{text}</w:t></w:r></w:sdtContent>'
            f'</w:sdt>')


CORE_STORE = "{6C3C8BC8-F283-45AE-878A-BAB7291924A1}"
APP_STORE = "{6668398D-A668-4E3E-A5EB-62B293D839F1}"
COVER_STORE = "{55AF091B-3C7A-41E3-B477-F2FDAA23CFDA}"


def test_office_text_shown_from_properties_is_kept() -> None:
    parts = (bound_control(f"xmlns:a='{CP_NS}'", CORE_STORE, "Whale Report"),
             bound_control("", APP_STORE.lower(), "Otter Works"),
             bound_control(f"xmlns:a='{CP_NS}'", "", "Penguin"))
    kept = bound_control("xmlns:a='urn:x'", COVER_STORE, "1 May")
    data = docx_with({"word/header1.xml": word_part("".join(parts) + kept)})
    cleaned = zip_members(documents.clean_office(data)[0])["word/header1.xml"]
    for text in (b"Whale Report", b"Otter Works", b"Penguin", b"1 May"):
        assert text in cleaned
    assert cleaned.count(b"<w:sdt>") == 4
    assert cleaned.count(b"dataBinding") == 1
    assert COVER_STORE.encode() in cleaned


def stamped_pdf(on_child: bool) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(signed_pdf())))
    field = writer._root_object["/AcroForm"]["/Fields"][0].get_object()
    stamp = pdf_stream(b"BT (Digitally signed by JANE SIGNER) Tj ET")
    look = pdf_dict(N=writer._add_object(stamp))
    if on_child:
        child = writer._add_object(pdf_dict(
            Subtype=NameObject("/Widget"), AP=look))
        field[NameObject("/Kids")] = ArrayObject([child])
    else:
        field[NameObject("/AP")] = look
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize("on_child", [False, True])
def test_pdf_signature_stamp_is_removed(on_child: bool) -> None:
    data = stamped_pdf(on_child)
    assert "JANE SIGNER" in pdf_text(data)
    cleaned = documents.clean_pdf(data)[0]
    assert "JANE SIGNER" not in pdf_text(cleaned)
    assert "Signature1" in pdf_text(cleaned)


def test_pdf_nested_custom_text_is_reported() -> None:
    record = pdf_dict(ACME_Author=TextStringObject("Jane Doe"),
                      MC_1=NumberObject(4))
    data = pdf_with("/Resources", pdf_dict(Properties=pdf_dict(MC0=record)),
                    True)
    after = documents.inspect_pdf(documents.clean_pdf(data)[0]).findings
    assert "Custom data /ACME_Author: Jane Doe (retained)" in after
    assert not any("MC_1" in f for f in after)


def test_pdf_private_record_keys_are_not_called_retained() -> None:
    data = pdf_with("/PieceInfo", pdf_dict(
        ACME_Author=TextStringObject("Jane Doe")))
    assert not any("retained" in f and "ACME" in f
                   for f in documents.inspect_pdf(data).findings)


@pytest.mark.parametrize("name", ["DCT", "DCTDecode"])
def test_pdf_inline_jpeg_is_reported_unchecked(name: str) -> None:
    content = f"q BI /W 8 /H 8 /CS /G /F /{name} ID ".encode() + (
        jpeg_with_exif()) + b"\nEI Q"
    data = pdf_with_content([pdf_stream(content)])
    cleaned = documents.clean_pdf(data)[0]
    assert ("1 JPEG image inside page code (not inspected)"
            in documents.inspect_pdf(cleaned).unchecked)


def test_pdf_other_inline_image_is_not_called_unchecked() -> None:
    data = pdf_with_content([pdf_stream(
        b"BI /W 4 /H 2 /F /A85 ID%5sdq~>\nEI Q")])
    assert documents.inspect_pdf(data).unchecked == []


CHART_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
HOME_PATH = "C:\\Users\\janedoe\\[pay.xlsx]Sheet1"


@pytest.mark.parametrize("part", [
    f'<pivotCacheRecords xmlns="{SS_NS}"><r><s v="Jane Doe"/></r>'
    f'</pivotCacheRecords>',
    f'<pivotCacheDefinition xmlns="{SS_NS}"><cacheFields><cacheField '
    f'name="Name"><sharedItems><s v="Jane Doe"/></sharedItems></cacheField>'
    f'</cacheFields></pivotCacheDefinition>'])
def test_office_stored_pivot_data_is_reported(part: str) -> None:
    data = docx_with({"xl/pivotCache/part1.xml": part.encode()})
    cleaned = documents.clean_office(data)[0]
    assert ("Stored pivot table data (retained; can hold source rows that "
            "are no longer visible)") in documents.inspect_office(
                cleaned).findings


def test_office_pivot_without_stored_data_is_not_reported() -> None:
    part = (f'<pivotCacheDefinition xmlns="{SS_NS}"><cacheFields>'
            f'<cacheField name="Name"><sharedItems/></cacheField>'
            f'</cacheFields></pivotCacheDefinition>').encode()
    found = documents.inspect_office(docx_with(
        {"xl/pivotCache/pivotCacheDefinition1.xml": part})).findings
    assert not any("pivot table data" in f for f in found)


@pytest.mark.parametrize("target, shown", [
    ("../../jane.doe/Desktop/pay.xlsx", True), ("pay.xlsx", True),
    ("//server/jane/pay.xlsx", True), ("/C/Users/jane/pay.xlsx", True),
    ("https://example.com/a", False), ("mailto:a@example.com", False),
    ("#Sheet2!A1", False), ("www.example.com", False)])
def test_office_links_without_a_web_address_are_reported(
        target: str, shown: bool) -> None:
    found = documents.inspect_office(docx_with({
        "word/_rels/header1.xml.rels":
            external_rel("hyperlink", target)})).findings
    assert (f"Link to a local file: {target} (retained)" in found) is shown


@pytest.mark.parametrize("name, part", [
    ("xl/worksheets/sheet1.xml",
     f'<worksheet xmlns="{SS_NS}"><c t="str"><f>CELL("filename")</f>'
     f'<v>{HOME_PATH}</v></c></worksheet>'),
    ("xl/worksheets/sheet1.xml",
     f'<worksheet xmlns="{SS_NS}"><c><f>\'{HOME_PATH}\'!A1</f></c>'
     f'<c><f>\'{HOME_PATH}\'!A1</f></c></worksheet>'),
    ("xl/charts/chart1.xml",
     f'<c:chart xmlns:c="{CHART_NS}"><c:f>\'{HOME_PATH}\'!A1</c:f>'
     f'</c:chart>')])
def test_office_paths_in_formulas_are_reported_once(name: str,
                                                    part: str) -> None:
    found = documents.inspect_office(docx_with({name: part.encode()})
                                     ).findings
    assert len([f for f in found if "janedoe" in f
                and f.startswith(f"File path in {name}")]) == 1


@pytest.mark.parametrize("kind", ["/Launch", "/GoToR"])
@pytest.mark.parametrize("target", [
    "/C/Users/jane/pay.xlsx", "//server/jane/pay.pdf", "../jane/pay.pdf"])
def test_pdf_file_targets_are_reported(kind: str, target: str) -> None:
    for value in (TextStringObject(target),
                  pdf_dict(Type=NameObject("/Filespec"),
                           F=TextStringObject(target))):
        data = pdf_with("/OpenAction", pdf_dict(S=NameObject(kind), F=value))
        found = documents.inspect_pdf(documents.clean_pdf(data)[0]).findings
        assert len([f for f in found if target in f]) == 1


@pytest.mark.parametrize("text", [
    "E = h\u03bd", "\u03bde", "SMS\u043a\u0430", "PDF\u043e\u043c",
    "\u0622\u06dd\u0661", "\u0600\u0661", "\u070f\u0710",
    "\u0d28\u0d4d\u200d", "\u0995\u09cd\u200d \u0995"])
def test_text_keeps_letters_that_carry_meaning(text: str) -> None:
    assert documents.scan_text(text)[0] == text


@pytest.mark.parametrize("text, expected", [
    ("p\u0430yp\u0430l", "paypal"), ("a\u200d", "a"),
    ("\u0d28\u0d4d\u200d\u200d", "\u0d28\u0d4d\u200d")])
def test_text_still_removes_hidden_marks(text: str, expected: str) -> None:
    assert documents.scan_text(text)[0] == expected


@pytest.mark.parametrize("hidden", [
    "\u17b4", "\u180b", "\u180f", "\u2065", "\ufff0", "\U000e0000",
    "\U000e0080", "\U000e01f0", "\U000e0fff"])
def test_text_removes_every_ignorable_character(hidden: str) -> None:
    cleaned, segments = documents.scan_text(f"Quar{hidden}terly")
    assert cleaned == "Quarterly"
    assert [s["action"] for s in segments if "code" in s] == ["removed"]


def test_text_ignorable_characters_do_not_shield_a_joiner() -> None:
    assert documents.scan_text(
        "Quar\u17b4\u200d\u17b4terly")[0] == "Quarterly"


@pytest.mark.parametrize("text", [
    "\u182d\u180b\u1820", "\u1820\u180c\u200d\u1828"])
def test_text_keeps_mongolian_variation_selectors(text: str) -> None:
    assert documents.scan_text(text)[0] == text


@pytest.mark.parametrize("text", [
    "\u8fd9\u200d\u4efd", "\u3053\u200c\u306e", "\uc774\u200d\ubb38",
    "\u05d4\u200c\u05de", "\u0e2d\u200d\u0e01", "\u10d4\u200c\u10e1",
    "\u1ea1\u200d\u1ea3", "\uff28\u200d\uff45", "\u8fd9\u200c\u0645",
    "\U00020000\u200d\U00020001", "\u0f40\u200d\u0f41",
    "\u16a0\u200c\u16a2", "\u2c81\u200d\u2c83", "\ua4d0\u200c\ua4d1",
    "\u1401\u200d\u1402"],
    ids=["chinese", "japanese", "korean", "hebrew", "thai", "georgian",
         "vietnamese", "fullwidth", "mixed", "rare-ideographs",
         "tibetan", "runic", "coptic", "lisu", "canadian"])
def test_text_removes_joiners_from_scripts_that_do_not_join(
        text: str) -> None:
    cleaned, segments = documents.scan_text(text)
    assert cleaned == text[0] + text[2]
    assert [s["action"] for s in segments if "code" in s] == ["removed"]


@pytest.mark.parametrize("text", [
    "\u0645\u06cc\u200c\u062e", "\u0647\u200d\u0645",
    "\u0915\u094d\u200c\u0937", "\u0915\u094d\u200d\u0937",
    "\u09b0\u200d\u09cd\u09af", "\u0dad\u0dca\u200d\u0dc2",
    "\u179f\u17ca\u200c\u17b8", "\u1820\u200d\u1828",
    "\u05d0\u05b2\u200d\u05bd", "\u05d0\u05b2\u200c\u05bd",
    "\u05d5\u200c\u05b9"],
    ids=["persian", "urdu", "hindi-zwnj", "hindi-zwj", "bengali", "sinhala",
         "khmer", "mongolian", "hebrew-meteg-zwj", "hebrew-meteg-zwnj",
         "hebrew-holam"])
def test_text_keeps_joiners_that_shape_words(text: str) -> None:
    assert documents.scan_text(text)[0] == text


@pytest.mark.parametrize("text", [
    "\u182c\u1820\u1828\u180e\u1820", "\u1828\u180b\u180e\u1821",
    "\u06f1\u06f4\u06f0\u06f3 \u0647\u200d.\u0634", "\u0647\u200d",
    "\u06f5\u200c\u0627\u0645", "\u0665\u200c\u0645"],
    ids=["mongolian-vowel", "mongolian-variant", "persian-calendar",
         "persian-end", "persian-ordinal", "arabic-digit"])
def test_text_keeps_characters_that_spell_words(text: str) -> None:
    cleaned, segments = documents.scan_text(text)
    assert cleaned == text
    assert documents.text_findings(segments) == []


@pytest.mark.parametrize("text, expected", [
    ("\u1828\u180e\u180e\u1820", "\u1828\u180e\u1820"),
    ("\u1828\u180e\u1828", "\u1828\u1828"), ("a\u180eb", "ab"),
    ("\u1828\u180e", "\u1828"), ("\u0647\u200d\u200d.", "\u0647\u200d."),
    ("\u0627\u200d.", "\u0627."), ("\u0647\u200c.", "\u0647."),
    ("\u06f5\u200c\u06f5", "\u06f5\u06f5"), ("\u06f5\u200d\u0627",
                                              "\u06f5\u0627"),
    ("5\u200c\u0627", "5\u0627"), ("\u200d.", "."),
    ("\u0647\u200d\u200c\u0647", "\u0647\u200c\u0647"),
    ("\u06f5\u200c\n", "\u06f5\n"), ("\u06f5\u200c", "\u06f5")])
def test_text_removes_the_same_characters_elsewhere(
        text: str, expected: str) -> None:
    assert documents.scan_text(text)[0] == expected


@pytest.mark.parametrize("text, expected", [
    ("\U0001F600\ufe05", "\U0001F600"), ("\u2764\ufe00", "\u2764"),
    ("\u2764\ufe0f", "\u2764\ufe0f"), ("\u2764\ufe0e", "\u2764\ufe0e"),
    ("\u2229\ufe00", "\u2229\ufe00"), ("\u2229\ufe01", "\u2229")])
def test_text_keeps_only_real_selectors_after_symbols(
        text: str, expected: str) -> None:
    assert documents.scan_text(text)[0] == expected


def with_properties(core: str = "", app: str = "",
                    custom: str = "") -> dict[str, bytes]:
    return {
        "docProps/core.xml": (
            f'<cp:coreProperties xmlns:cp="{CP_NS}" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'{core}</cp:coreProperties>').encode(),
        "docProps/app.xml": (
            f'<Properties xmlns="{APP_NS}" xmlns:vt="{VT_NS}">{app}'
            f'</Properties>').encode(),
        "docProps/custom.xml": (
            f'<Properties xmlns="{PROPS_NS}" xmlns:vt="{VT_NS}">{custom}'
            f'</Properties>').encode()}


def left_after_cleaning(parts: dict[str, bytes]) -> list[str]:
    data = docx_with(parts)
    before = documents.inspect_office(data)
    cleaned = documents.clean_office(data)[0]
    return documents.office_value_residuals(cleaned, before.values)


def style_part(name: str) -> dict[str, bytes]:
    return {"word/styles.xml": (
        f'<w:styles xmlns:w="{W_NS}"><w:style w:styleId="{name}">'
        f'<w:name w:val="{name}"/></w:style></w:styles>').encode()}


@pytest.mark.parametrize("name, properties", [
    ("Normal", {"app": "<Template>Normal</Template>"}),
    ("Normal.dotm", {"app": "<Template>Normal.dotm</Template>"}),
    ("Office Theme",
     {"app": '<TitlesOfParts><vt:vector size="1" baseType="lpstr"><vt:lpstr>'
             'Office Theme</vt:lpstr></vt:vector></TitlesOfParts>'}),
    ("Microsoft Office Word",
     {"app": "<Application>Microsoft Office Word</Application>"}),
    ("16.0000", {"app": "<AppVersion>16.0000</AppVersion>"}),
    ("en-US", {"core": "<dc:language>en-US</dc:language>"}),
    ("ShortT", {"custom": '<property name="ShortT"><vt:lpwstr>Acme Tower'
                          '</vt:lpwstr></property>'}),
    ("false", {"custom": '<property name="Checked"><vt:bool>false</vt:bool>'
                         '</property>'}),
    ("0x0101", {"custom": '<property name="ContentTypeId"><vt:lpwstr>0x0101'
                          '</vt:lpwstr></property>'})])
def test_office_technical_values_are_not_identities(
        name: str, properties: dict[str, str]) -> None:
    assert left_after_cleaning(
        {**with_properties(**properties), **style_part(name)}) == []


@pytest.mark.parametrize("name, properties", [
    ("Jane Doe", {"core": "<dc:creator>Jane Doe</dc:creator>"}),
    ("Tower plan", {"core": "<dc:title>Tower plan</dc:title>"}),
    ("Acme Corp", {"app": "<Company>Acme Corp</Company>"}),
    ("JaneDoe.dotm", {"app": "<Template>JaneDoe.dotm</Template>"}),
    ("Acme Tower", {"custom": '<property name="ShortT"><vt:lpwstr>Acme Tower'
                              '</vt:lpwstr></property>'})])
def test_office_identities_are_still_searched_for(
        name: str, properties: dict[str, str]) -> None:
    assert left_after_cleaning(
        {**with_properties(**properties), **style_part(name)}) == [
            f"Identity value '{name}' still present in word/styles.xml"]


def test_office_part_titles_are_removed() -> None:
    app = ('<HeadingPairs><vt:vector size="2" baseType="variant"><vt:variant>'
           '<vt:lpstr>Title</vt:lpstr></vt:variant><vt:variant><vt:i4>1'
           '</vt:i4></vt:variant></vt:vector></HeadingPairs><TitlesOfParts>'
           '<vt:vector size="2" baseType="lpstr"><vt:lpstr>Old plan'
           '</vt:lpstr><vt:lpstr>Budget</vt:lpstr></vt:vector>'
           '</TitlesOfParts><Pages>1</Pages>')
    data = docx_with(with_properties(app=app))
    assert "Application property TitlesOfParts: Old plan Budget" in (
        documents.inspect_office(data).findings)
    part = zip_members(documents.clean_office(data)[0])["docProps/app.xml"]
    assert b"Old plan" not in part and b"HeadingPairs" not in part
    assert b"<Pages>1</Pages>" in part


@pytest.mark.parametrize("user, message", [
    ("", "restrictions"), ("secret", "password-protected")])
def test_encrypted_pdfs_say_why_they_are_refused(user: str,
                                                 message: str) -> None:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf())))
    writer.encrypt(user, "owner", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    for step in (documents.inspect_pdf, documents.clean_pdf):
        with pytest.raises(ValueError, match=message):
            step(out.getvalue())


@pytest.mark.parametrize("key", [
    "/DefaultGray", "/DefaultRGB", "/DefaultCMYK"])
def test_pdf_default_color_spaces_are_not_custom_data(key: str) -> None:
    space = ArrayObject([NameObject("/CalGray"), pdf_dict()])
    assert not any(key in f for f in documents.inspect_pdf(
        pdf_with(key, space)).findings)
    assert f"Custom data {key} on the document (retained)" in (
        documents.inspect_pdf(pdf_with(
            key, TextStringObject("Jane Doe"))).findings)


def test_pdf_encryption_that_cannot_be_read_is_refused(
        monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: Any) -> None:
        raise DependencyError("cryptography is required")

    monkeypatch.setattr(documents, "PdfReader", fail)
    with pytest.raises(ValueError, match="encrypted PDFs"):
        documents.inspect_pdf(make_pdf())


def test_link_to_the_default_template_is_not_an_identity() -> None:
    rels = (f'<Relationships xmlns="{RELS_NS}"><Relationship Id="rId1" '
            f'Type="{DOC_REL}/attachedTemplate" Target="Normal" '
            f'TargetMode="External"/></Relationships>').encode()
    assert left_after_cleaning({"word/_rels/settings.xml.rels": rels,
                                **style_part("Normal")}) == []


OFFICE_RELS = ("http://schemas.openxmlformats.org/officeDocument/2006/"
               "relationships")
BIBLIOGRAPHY = ("http://schemas.openxmlformats.org/officeDocument/2006/"
                "bibliography")
PRINTER = "\\\\server\\jane".encode("utf-16-le")


def printer_rel(target: str) -> bytes:
    return (f'<Relationships xmlns="{RELS_NS}"><Relationship Id="rId7" '
            f'Type="{DOC_REL}/printerSettings" Target="{target}"/>'
            f'</Relationships>').encode()


@pytest.mark.parametrize("folder, name, markup", [
    ("xl/worksheets", "sheet1.xml",
     f'<worksheet xmlns="{SS_NS}" xmlns:r="{OFFICE_RELS}"><pageSetup '
     f'orientation="landscape" r:id="rId7"/></worksheet>'),
    ("word", "extra.xml",
     f'<w:sectPr xmlns:w="{W_NS}" xmlns:r="{OFFICE_RELS}">'
     f'<w:printerSettings r:id="rId7"/><w:pgSz w:orient="landscape"/>'
     f'</w:sectPr>')])
def test_office_printer_settings_are_removed(folder: str, name: str,
                                             markup: str) -> None:
    top = folder.split("/")[0]
    target = f"/{top}/printerSettings/printerSettings1.bin"
    data = docx_with({f"{folder}/{name}": markup.encode(),
                      f"{folder}/_rels/{name}.rels": printer_rel(target),
                      target[1:]: PRINTER})
    assert f"Printer settings: {target}" in (
        documents.inspect_office(data).findings)
    cleaned = documents.clean_office(data)[0]
    members = zip_members(cleaned)
    assert target[1:] not in members
    assert b"rId7" not in members[f"{folder}/{name}"]
    assert b"landscape" in members[f"{folder}/{name}"]
    assert b"rId7" not in members[f"{folder}/_rels/{name}.rels"]
    after = documents.inspect_office(cleaned)
    assert not any("rinter" in f for f in after.findings + after.unchecked)


def test_only_printer_data_is_dropped_with_printer_settings() -> None:
    data = docx_with({
        "word/_rels/extra.xml.rels": printer_rel("/word/document.xml")})
    assert "word/document.xml" in zip_members(documents.clean_office(data)[0])


@pytest.mark.parametrize("part, shown", [
    (f'<b:Sources xmlns:b="{BIBLIOGRAPHY}" StyleName="APA" '
     f'SelectedStyle="\\APA.XSL"/>', False),
    (f'<b:Sources xmlns:b="{BIBLIOGRAPHY}"><b:Source/></b:Sources>', True),
    (f'<b:Sources xmlns:b="{BIBLIOGRAPHY}"><!--Jane--></b:Sources>', True),
    (f'<!--Jane--><b:Sources xmlns:b="{BIBLIOGRAPHY}"/>', True),
    (f'<b:Sources xmlns:b="{BIBLIOGRAPHY}">Jane</b:Sources>', True),
    (f'<b:Sources xmlns:b="{BIBLIOGRAPHY}" Owner="Jane"/>', True),
    (f'<b:Sources xmlns:b="{BIBLIOGRAPHY}" '
     f'SelectedStyle="C:\\Users\\jane\\a.xsl"/>', True),
    ('<Sources/>', True), ('<b:Sources', True)])
def test_office_empty_bibliography_is_not_reported(part: str,
                                                   shown: bool) -> None:
    found = documents.inspect_office(docx_with(
        {"customXml/item1.xml": part.encode()})).findings
    assert any(f.startswith("Custom XML data part") for f in found) is shown


def test_pdf_information_on_sections_is_removed() -> None:
    info = pdf_dict(Author=TextStringObject("Jane Doe"),
                    Creator=TextStringObject("Acme Writer"),
                    Title=TextStringObject("Old plan"))
    data = pdf_with("/StructTreeRoot", pdf_dict(
        Type=NameObject("/StructTreeRoot"),
        RoleMap=pdf_dict(Author=NameObject("/Span")),
        K=pdf_dict(S=NameObject("/Part"), Info=info)))
    before = documents.inspect_pdf(data)
    assert any("Jane Doe" in f for f in before.findings)
    cleaned = documents.clean_pdf(data)[0]
    assert not any("Jane Doe" in f or "Old plan" in f
                   for f in documents.inspect_pdf(cleaned).findings)
    assert documents.pdf_value_residuals(cleaned, before.values) == []
    tree = PdfReader(io.BytesIO(cleaned)).root_object["/StructTreeRoot"]
    assert tree["/RoleMap"]["/Author"] == "/Span"
    assert tree["/K"]["/S"] == "/Part"


def field_paragraph(code: str, *shown: str) -> str:
    runs = "".join(f"<w:r><w:t>{text}</w:t></w:r>" for text in shown)
    return (f'<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r>'
            f'<w:instrText>{code}</w:instrText></w:r><w:r>'
            f'<w:fldChar w:fldCharType="separate"/></w:r>{runs}<w:r>'
            f'<w:fldChar w:fldCharType="end"/></w:r></w:p>')


SHOWN_PATH = "S:\\Jane Doe\\plan.docx"


@pytest.mark.parametrize("content, shown", [
    (field_paragraph(" FILENAME \\p ", "S:\\Jane", " Doe\\plan.docx"), True),
    (field_paragraph("filename \\* Upper \\p", SHOWN_PATH), True),
    (f'<w:p><w:fldSimple w:instr="FILENAME \\p"><w:r><w:t>{SHOWN_PATH}'
     f'</w:t></w:r></w:fldSimple></w:p>', True),
    (field_paragraph(" FILENAME ", "plan.docx"), False),
    (field_paragraph(" PAGE ", SHOWN_PATH), False),
    (f"<w:p><w:r><w:t>{SHOWN_PATH}</w:t></w:r></w:p>", False)])
def test_word_file_path_fields_are_reported(content: str,
                                            shown: bool) -> None:
    part = f'<w:ftr xmlns:w="{W_NS}">{content}</w:ftr>'.encode()
    cleaned = documents.clean_office(docx_with({"word/footer1.xml": part}))[0]
    expected = f"File path in word/footer1.xml: {SHOWN_PATH} (retained)"
    found = documents.inspect_office(cleaned).findings
    assert found.count(expected) == shown
    assert any("File path" in f for f in found) is shown
    text = zip_members(cleaned)["word/footer1.xml"]
    assert b"plan.docx" in text

def test_word_style_revision_ids_are_removed() -> None:
    members = zip_members(make_docx())
    members["word/styles.xml"] = (
        f'<w:styles xmlns:w="{W_NS}"><w:style w:styleId="a">'
        f'<w:name w:val="a"/><w:rsid w:val="007F31C2"/></w:style>'
        f"</w:styles>").encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, part in members.items():
            zf.writestr(name, part)
    data = documents.clean_office(buf.getvalue())[0]
    assert b"007F31C2" not in zip_members(data)["word/styles.xml"]
    assert b"styleId" in zip_members(data)["word/styles.xml"]
    found = documents._inspect_xml
    result, counts = documents.Inspection(), documents.Counter()
    found("word/styles.xml", members["word/styles.xml"], "", result, counts,
          set())
    assert counts["rsid"] == 1


def written(writer: PdfWriter) -> bytes:
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_pdf_review_status_loses_the_reviewer() -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(100, 100)
    note = DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"),
        NameObject("/Subtype"): NameObject("/Text"),
        NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4),
        NameObject("/StateModel"): TextStringObject("Review"),
        NameObject("/State"): TextStringObject("Accepted"),
        NameObject("/RC"): TextStringObject("<p>set by Jane Doe</p>"),
        NameObject("/Contents"): TextStringObject(
            "Accepted set by Jane Doe")})
    page[NameObject("/Annots")] = ArrayObject([writer._add_object(note)])
    data = written(writer)
    assert any("Accepted set by Jane Doe" in f
               for f in documents.inspect_pdf(data).findings)
    cleaned = documents.clean_pdf(data)[0]
    assert "Jane" not in pdf_text(cleaned)
    assert "Accepted" in pdf_text(cleaned)
    assert documents.inspect_pdf(cleaned).findings == []


def test_deleted_pdf_page_is_removed() -> None:
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    gone = DictionaryObject({
        NameObject("/Type"): NameObject("/Page"),
        NameObject("/Secret"): TextStringObject("SECRET_PAGE")})
    writer.root_object[NameObject("/StructTreeRoot")] = DictionaryObject({
        NameObject("/Type"): NameObject("/StructTreeRoot"),
        NameObject("/Pg"): writer._add_object(gone)})
    data = written(writer)
    assert any("deleted page" in f
               for f in documents.inspect_pdf(data).findings)
    cleaned = documents.clean_pdf(data)[0]
    assert "SECRET_PAGE" not in pdf_text(cleaned)
    assert len(PdfReader(io.BytesIO(cleaned)).pages) == 1
    assert documents.inspect_pdf(cleaned).findings == []


def test_pdf_c2pa_manifest_is_named() -> None:
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    stream = StreamObject()
    stream.set_data(b"manifest")
    writer.root_object[NameObject("/AF")] = ArrayObject([
        writer._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Filespec"),
            NameObject("/AFRelationship"): NameObject("/C2PA_Manifest"),
            NameObject("/EF"): DictionaryObject({
                NameObject("/F"): writer._add_object(stream)})}))])
    cleaned = documents.clean_pdf(written(writer))[0]
    assert "C2PA manifest (retained)" in (
        documents.inspect_pdf(cleaned).findings)

@pytest.mark.parametrize("unit", [b"BI /DCT ", b"BI ", b"/DCT ", b"ID "])
def test_repeated_picture_markers_do_not_hang(unit: bytes) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(100, 100)
    stream = StreamObject()
    stream.set_data(b"/DCT " + unit * (3_000_000 // len(unit)))
    page[NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    data = written(writer)
    started = time.perf_counter()
    documents.inspect_pdf(data)
    assert time.perf_counter() - started < 10


@pytest.mark.parametrize("code, found", [
    (b"BI /W 1 /F /DCT ID x EI", 1),
    (b"BI /F [/A85 /DCTDecode] ID x EI BI /F /DCT ID y EI", 2),
    (b"BI ID /F /DCT ID x EI", 1),
    (b"BI /F /DCT" + b" " * 501 + b"ID x EI", 0),
    (b"BI" + b" " * 501 + b"/DCT ID x EI", 0),
    (b"BI /F \x03 /DCT ID x EI", 0), (b"/DCT ID BI ID x EI", 0),
    (b"BI /F /DCTX ID x EI", 0)])
def test_inline_jpegs_are_counted(code: bytes, found: int) -> None:
    assert documents._count_inline_jpegs(code) == found



def test_only_real_flags_keep_their_tags() -> None:
    def flag(name: str) -> str:
        tags = "".join(chr(0xE0000 + ord(c)) for c in name)
        return f"\U0001F3F4{tags}\U000E007F"

    real = "".join(map(flag, ("gbeng", "gbsct", "gbwls")))
    assert documents.scan_text(real)[0] == real
    assert documents.scan_text(flag("user42"))[0] == "\U0001F3F4"


VML = ('<xml xmlns:v="urn:schemas-microsoft-com:vml" '
       'xmlns:o="urn:schemas-microsoft-com:office:office" '
       'xmlns:x="urn:schemas-microsoft-com:office:excel">'
       '<v:shape id="s1" type="#t202"><v:imagedata o:relid="r1" '
       'o:title="{}"/><x:ClientData ObjectType="Note"/></v:shape></xml>')


def test_office_note_drawings_are_inspected() -> None:
    name = "xl/drawings/vmlDrawing1.vml"
    plain = VML.format("logo").encode()
    cleaned = documents.clean_office(docx_with({name: plain}))[0]
    assert zip_members(cleaned)[name] == plain
    assert not any(name in u for u in
                   documents.inspect_office(cleaned).unchecked)
    data = docx_with({name: VML.format("C:\\Users\\jane\\logo").encode()})
    assert any("jane" in f for f in documents.inspect_office(data).findings)
    part = zip_members(documents.clean_office(data)[0])[name]
    assert b"jane" not in part and b"ClientData" in part
    broken = documents.inspect_office(docx_with({name: b"<xml><br></xml>"}))
    assert any(name in u for u in broken.unchecked)


@pytest.mark.parametrize("tag", ["FmlaMacro", "FmlaLink", "FmlaRange"])
def test_paths_in_excel_buttons_are_reported(tag: str) -> None:
    button = f"<x:{tag}>{{}}</x:{tag}></x:ClientData>"
    drawing = VML.format("logo").replace("/></v:shape>",
                                         f">{button}</v:shape>")
    for target, expected in (("[1]!Go", False),
                             ("'C:\\Users\\jane\\b.xlsm'!Go", True)):
        data = docx_with({"xl/drawings/vmlDrawing1.vml":
                          drawing.format(target).encode()})
        cleaned = documents.clean_office(data)[0]
        found = documents.inspect_office(cleaned).findings
        assert any("jane" in f for f in found) is expected


def test_office_old_link_list_is_removed() -> None:
    name = "docProps/app.xml"
    part = (b'<Properties xmlns="http://schemas.openxmlformats.org/'
            b'officeDocument/2006/extended-properties"><Pages>1</Pages>'
            b"<HLinks>file:///C:/Users/jane/a.docx</HLinks></Properties>")
    data = docx_with({name: part})
    assert any("HLinks" in f and "jane" in f
               for f in documents.inspect_office(data).findings)
    cleaned = zip_members(documents.clean_office(data)[0])[name]
    assert b"jane" not in cleaned and b"Pages" in cleaned
