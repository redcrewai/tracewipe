import io
import os
import subprocess
import struct
import sys
import time
import zlib
from pathlib import Path
from typing import Any
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from tracewipe import (clean_image, containers, detect, documents, pipeline,
                       scan, svg)
from samples import (W_NS, jpeg_with_exif, make_pdf, png_with_private_text,
                     zip_members)
from test_documents import docx_with

CORE = (b'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/'
        b'package/2006/metadata/core-properties" '
        b'xmlns:dc="http://purl.org/dc/elements/1.1/">'
        b"<dc:creator>Jane Doe</dc:creator></cp:coreProperties>")
CORE_REL = (b'<Relationships xmlns="http://schemas.openxmlformats.org/'
            b'package/2006/relationships"><Relationship Id="r1" '
            b'Type="http://schemas.openxmlformats.org/package/2006/'
            b'relationships/metadata/core-properties" '
            b'Target="docProps/%6Dain.xml"/></Relationships>')
SPOOF = "x\n[nothing found] fake.png\x1b[2K\x1b[1A\u202e"


def seconds(work: Any) -> float:
    start = time.perf_counter()
    work()
    return time.perf_counter() - start


def run_scan(args: list[str], monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(sys, "argv", ["tracewipe-scan", *args])
    return scan.main()


def pdf_with_streams(*streams: bytes) -> bytes:
    objects = b"".join(
        b"\n%d 0 obj\n<</Filter[/FlateDecode/FlateDecode]/Length %d>>"
        b"stream\n" % (90 + i, len(body)) + body + b"\nendstream\nendobj"
        for i, body in enumerate(streams))
    data = make_pdf().replace(b"endobj", b"endobj" + objects, 1)
    return data[:data.rindex(b"startxref")] + b"startxref\n1\n%%EOF"


@pytest.mark.skipif(os.name != "nt", reason="Windows program lookup")
def test_programs_in_the_current_folder_are_not_run(tmp_path: Path) -> None:
    Image.new("RGB", (8, 8)).save(tmp_path / "photo.png")
    for name in ("exiftool", "c2patool"):
        (tmp_path / f"{name}.bat").write_text(
            '@echo ran >> "%~dp0marker.txt"\r\n', encoding="ascii")
    env = {k: v for k, v in os.environ.items()
           if k.lower() != "nodefaultcurrentdirectoryinexepath"}
    done = subprocess.run(
        [sys.executable, "-m", "tracewipe.scan", "."], cwd=tmp_path,
        env=env, capture_output=True, check=False)
    assert done.returncode == 0
    assert not (tmp_path / "marker.txt").exists()


@pytest.mark.parametrize("body", [
    b"<x:xmpmeta" * 20_000,
    b"<x:xmpmeta>" + b"<a:Label>" * 20_000 + b"</x:xmpmeta>",
    b"<x:xmpmeta>" + b"<a:Label " * 20_000 + b"</x:xmpmeta>",
    b"<x:xmpmeta>" + b"a" * 30_000 + b"</x:xmpmeta>",
    b"<x:xmpmeta><a:Label>" + b"<" * 30_000 + b"</a:Label></x:xmpmeta>",
], ids=["packets", "elements", "tags", "words", "brackets"])
def test_xmp_scan_time_stays_linear(body: bytes) -> None:
    im = Image.new("RGB", (8, 8))
    assert seconds(lambda: detect._xmp_section(im, body, {}, [])) < 3


@pytest.mark.parametrize("body", [
    "<dc:creator>" * 20_000,
    "<dc:creator>" + "<rdf:li" * 20_000 + "</dc:creator>",
], ids=["creators", "items"])
def test_pdf_xmp_values_time_stays_linear(body: str) -> None:
    assert seconds(lambda: documents._xmp_values(body)) < 3


def test_pdf_xmp_creators_are_all_read() -> None:
    text = ("<dc:creator><rdf:Seq><rdf:li>Ann</rdf:li>"
            '<rdf:li xml:lang="x">Bob</rdf:li></rdf:Seq></dc:creator>'
            "<dc:creator><rdf:li>Cy</rdf:li></dc:creator>")
    assert documents._xmp_values(text) == {"Ann", "Bob", "Cy"}


def test_removed_list_time_stays_linear(tmp_path: Path) -> None:
    lines = [f"Comment: {i}" for i in range(40_000)]
    result = pipeline.Result(
        name="a.svg", kind="svg", label="SVG image", input_bytes=1,
        output_bytes=1, changed=True, saved=tmp_path, download=tmp_path,
        before=["gone", *lines], after=lines, notes=[], layers=[], facts=[],
        elapsed_ms=1)
    assert seconds(lambda: result.removed) < 1
    assert result.removed == ["gone"]


def test_svg_with_many_namespaces_time_stays_linear() -> None:
    names = "".join(f' xmlns:n{i}="u:{i}"' for i in range(3000))
    data = (f'<svg xmlns="{svg.SVG_NS}"{names}>' + "<g/>" * 30_000
            + "</svg>").encode()
    repo = detect.load_repo(None)[0]
    assert seconds(lambda: svg.clean(repo, data)) < 10


@pytest.mark.parametrize("before, after", [
    (10_001, 0), (0, 10_001), (5001, 5000)])
def test_svg_with_many_notes_outside_the_drawing_is_refused(
        before: int, after: int) -> None:
    drawing = f'<svg xmlns="{svg.SVG_NS}"/>'
    svg.parse(("<?a b?>" * 5000 + drawing + "<!--c-->" * 5000).encode())
    with pytest.raises(ValueError, match="outside the drawing"):
        svg.parse(("<?a b?>" * before + drawing
                   + "<!--c-->" * after).encode())


def test_excel_note_author_time_stays_linear() -> None:
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    part = (f'<comments xmlns="{ns}"><authors>'
            + "".join(f"<author>p{i}</author>" for i in range(12_000))
            + "</authors><commentList>"
            + "<comment><text><t>p11999: x</t></text></comment>" * 12_000
            + "</commentList></comments>").encode()
    cleaned = []
    assert seconds(lambda: cleaned.append(
        documents._clean_xml(part, "xml"))) < 10
    assert cleaned[0].count(b"<t>Author: x</t>") == 12_000


def test_nested_word_paragraph_time_stays_linear() -> None:
    part = (f'<w:ftr xmlns:w="{W_NS}">' + "<w:p>" * 800
            + "<w:r><w:instrText>FILENAME</w:instrText></w:r>" * 20_000
            + "</w:p>" * 800 + "</w:ftr>").encode()
    data = docx_with({"word/footer1.xml": part})
    assert seconds(lambda: documents.inspect_office(data)) < 10


@pytest.mark.parametrize("name, body", [
    ("docProps/app.xml", "<Properties xmlns='http://schemas.openxmlformats"
     ".org/officeDocument/2006/extended-properties'>" + "<x>y</x>" * 30_000
     + "</Properties>"),
    ("word/document.xml", "<w:document xmlns:w='http://schemas.openxmlformats"
     ".org/wordprocessingml/2006/main' xmlns:mc='http://schemas."
     "openxmlformats.org/markup-compatibility/2006'><mc:AlternateContent>"
     + "<mc:Choice><w:rsids/></mc:Choice>" * 30_000
     + "</mc:AlternateContent></w:document>")])
def test_many_removed_elements_take_linear_time(name: str,
                                                body: str) -> None:
    data = docx_with({name: body.encode()})
    assert seconds(lambda: documents.clean_office(data)) < 10


def test_office_images_share_one_pixel_limit(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "MAX_DOCUMENT_PIXELS", 150)
    png = png_with_private_text()
    data = docx_with({f"word/media/p{i}.png": png for i in range(3)})
    cleaned, notes = documents.clean_office(data)
    assert sum("too many pixels" in note for note in notes) == 2
    after = documents.inspect_office(cleaned)
    for lines in (after.unchecked, after.findings):
        assert {f"p{i}" for i in range(3) if any(
            f"word/media/p{i}.png" in line for line in lines)} >= {"p1", "p2"}
    parts = zip_members(cleaned)
    assert sum(b"OWNER_SECRET_42" in parts[f"word/media/p{i}.png"]
               for i in range(3)) == 2


@pytest.mark.parametrize("pages, refused", [(3, False), (4, True)])
def test_tiff_with_too_many_pages_is_refused(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pages: int,
        refused: bool) -> None:
    monkeypatch.setattr(containers, "MAX_PAGES", 3)
    path = tmp_path / "a.tif"
    page = Image.new("RGB", (8, 8))
    page.save(path, save_all=True, append_images=[page] * (pages - 1))
    error = detect.analyse(path, None, None, False).get("error", "")
    assert ("too many pages" in error) is refused
    assert (containers.tiff_residuals(path.read_bytes()) is None) is refused
    if refused:
        with pytest.raises(ValueError, match="too many pages"):
            clean_image.rebuild(path, tmp_path / "b.png", "png", 95)


@pytest.mark.parametrize("magic", [
    b"II*\0", b"II\0*", b"MM\0*", b"MM*\0", b"II+\0", b"MM\0+"])
def test_every_kind_of_tiff_has_a_page_limit(
        monkeypatch: pytest.MonkeyPatch, magic: bytes) -> None:
    monkeypatch.setattr(containers, "MAX_PAGES", 3)
    order = "<" if magic.startswith(b"II") else ">"
    big = magic[2:3] == b"+"  # the test Pillow uses
    count, link, place = ("Q", "Q", 16) if big else ("H", "I", 8)
    data = magic + (struct.pack(order + "HHQ", 8, 0, place) if big
                    else struct.pack(order + "I", place))
    entries = [(256, 3, 1, 8), (257, 3, 1, 8), (273, 4, 1, 0),
               (279, 4, 1, 64)]
    size = struct.calcsize(order + count + link) + len(entries) * (
        20 if big else 12)
    pages = []
    for page in range(4):
        data += struct.pack(order + count, len(entries))
        for tag, kind, number, value in entries:
            raw = struct.pack(order + ("H" if kind == 3 else "I"), value)
            data += struct.pack(order + "HH" + link, tag, kind, number)
            data += raw.ljust(8 if big else 4, b"\0")
        pages.append(len(data))
        data += struct.pack(order + link,
                            place + size * (page + 1) if page < 3 else 0)
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "TIFF" and im.n_frames == 4
    with pytest.raises(ValueError, match="too many pages"):
        containers.check_pages(data)
    containers.check_pages(data[:pages[2]] + bytes(struct.calcsize(link)))


def test_one_large_office_image_does_not_use_up_the_limit(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "MAX_DOCUMENT_PIXELS", 100)
    budget = documents.PixelBudget()
    with pytest.raises(ValueError, match="too many pixels"):
        budget.spend(Image.new("L", (20, 20)), 1)
    budget.spend(Image.new("L", (10, 10)), 1)


def test_tiff_page_count_ends_at_loops_and_damage() -> None:
    page = b"\0\0" + (8).to_bytes(4, "little")
    for data in (b"II*\0", b"II*\0" + b"\xff" * 4,
                 b"II*\0" + (8).to_bytes(4, "little") + page,
                 b"II*\0" + (8).to_bytes(4, "little") + b"\xff\xff"):
        containers.check_pages(data)


@pytest.mark.parametrize("part", [
    "word/document.xml", "_rels/.rels", "[Content_Types].xml"])
def test_office_xml_with_too_many_items_is_refused(
        part: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "MAX_XML_ITEMS", 1000)
    data = docx_with({part: b"<a>" + b'<b c="1"/>' * 501 + b"</a>"})
    with pytest.raises(ValueError, match="too many elements"):
        documents.inspect_office(data)


def test_pdf_streams_share_one_size_limit(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "MAX_PDF_BYTES", 5_000_000)
    small = zlib.compress(zlib.compress(b"\0" * 1_000_000))
    hidden = zlib.compress(zlib.compress(b"x") + b"\0" * 1_000_000)
    documents.inspect_pdf(pdf_with_streams(small))
    for body in (small, hidden):
        with pytest.raises(ValueError, match="unsafe size"):
            documents.inspect_pdf(pdf_with_streams(*[body] * 8))


def test_pdf_size_limit_covers_rebuilding_a_damaged_file(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "MAX_PDF_BYTES", 5_000_000)
    small = zlib.compress(zlib.compress(b"\0" * 1_000_000))
    data = pdf_with_streams(*[small] * 8).replace(
        b"<</Filter[", b"<</Type/ObjStm/N 0/First 0/Filter[")
    broken = data[:data.rindex(b"startxref")] + b"startxref\n1\n%%EOF"
    with pytest.raises(ValueError, match="unsafe size"):
        documents.clean_pdf(broken)


@pytest.mark.parametrize("entry", [b"/ID [1 2]", b"/ID (abc)",
                                   b"/ID [null]"])
def test_pdf_with_unusual_file_id_is_inspected(entry: bytes) -> None:
    data = make_pdf().replace(b"/Root", entry + b"\n/Root", 1)
    assert "File identifier" in " ".join(
        documents.inspect_pdf(data).findings)


def test_scan_continues_after_unsupported_files(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a.pdf").write_bytes(make_pdf().replace(
        b"/Root", b"/Encrypt <</Filter/Other>>\n/ID [<00> <00>]\n/Root", 1))
    (tmp_path / "b.jpg").write_bytes(jpeg_with_exif())
    assert run_scan([str(tmp_path)], monkeypatch) == 2
    out = capsys.readouterr().out
    assert "[error]" in out and "unsupported PDF" in out
    assert "[findings]" in out and "b.jpg" in out


@pytest.mark.parametrize("error", [MemoryError(), RuntimeError("odd")])
def test_scan_continues_after_unexpected_errors(
        error: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    real = pipeline.ask

    def ask(process_worker: Any, action: str, temp: Path,
            **details: Any) -> Any:
        if details["path"].endswith("a.jpg"):
            raise error
        return real(process_worker, action, temp, **details)

    monkeypatch.setattr(pipeline, "ask", ask)
    for name in ("a.jpg", "b.jpg"):
        (tmp_path / name).write_bytes(jpeg_with_exif())
    assert run_scan([str(tmp_path)], monkeypatch) == 2
    out = capsys.readouterr().out
    assert type(error).__name__ in out
    assert "[findings]" in out and "b.jpg" in out


def test_office_encoded_property_path_is_cleaned() -> None:
    data = docx_with({"docProps/main.xml": CORE, "_rels/.rels": CORE_REL})
    assert "Document property creator: Jane Doe" in (
        documents.inspect_office(data).findings)
    cleaned = documents.clean_office(data)[0]
    assert b"Jane Doe" not in read_part(cleaned, "docProps/main.xml")


def test_vulnerable_pillow_feature_is_not_used() -> None:
    package = Path(documents.__file__).parent
    assert [p.name for p in package.rglob("*.py")
            if "ImageMath" in p.read_text(encoding="utf-8")] == []


def read_part(data: bytes, name: str) -> bytes:
    return documents._open_office(data).read(name)


@pytest.mark.parametrize("prolog,attribute", [
    (b'<!DOCTYPE a [<!ENTITY n "Jane Doe">]>', b' w:author="&n;"'),
    (b'<!DOCTYPE a [<!ATTLIST w:ins w:author CDATA "Jane Doe">]>', b""),
], ids=["entity", "default-attribute"])
def test_office_names_in_a_doctype_are_removed(prolog: bytes,
                                               attribute: bytes) -> None:
    body = (prolog + b'<a xmlns:w="' + W_NS.encode() + b'"><w:ins'
            + attribute + b"/><w:t>kept</w:t></a>")
    data = docx_with({"word/document.xml": body})
    cleaned = documents.clean_office(data)[0]
    part = read_part(cleaned, "word/document.xml")
    assert b"Jane Doe" not in part
    assert b"kept" in part
    assert not any("Jane Doe" in line for line in
                   documents.inspect_office(cleaned).findings)


@pytest.mark.parametrize("command", [scan, detect, clean_image])
def test_reports_escape_control_characters(
        command: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    info = PngInfo()
    info.add_itxt("comment", SPOOF)
    out = io.BytesIO()
    Image.new("RGB", (8, 8)).save(out, "PNG", pnginfo=info)
    path = tmp_path / "a.png"
    path.write_bytes(out.getvalue())
    monkeypatch.setattr(sys, "argv", ["tracewipe", str(path)])
    command.main()
    text = capsys.readouterr().out
    assert "\x1b" not in text and "\u202e" not in text
    assert "\\x1b[2K" in text and "\\u202e" in text
    assert not any(line.startswith("[nothing found]")
                   for line in text.splitlines())


@pytest.mark.parametrize("entry", [
    b"/ID [<00112233> <00112233>]", b"/ID [1 2]"])
def test_pdf_file_id_is_removed(entry: bytes) -> None:
    data = make_pdf().replace(b"/Root", entry + b"\n/Root", 1)
    cleaned = documents.clean_pdf(data)[0]
    assert b"/ID" not in cleaned
    assert documents.inspect_pdf(cleaned).findings == []


@pytest.mark.parametrize("body", [
    b" %" * 200_000 + b"\x80", b"%" * 200_000 + b"\x80",
    b"\n%aaaa" * 30_000], ids=["spaced", "solid", "lines"])
def test_pdf_late_comment_search_stays_linear(body: bytes) -> None:
    assert seconds(lambda: documents._late_comments(b"BI " + body)) < 3



@pytest.mark.skipif(os.name != "nt", reason="Windows batch files")
@pytest.mark.parametrize("command", ["scan", "clean_image"])
@pytest.mark.parametrize("name", [
    "x&mkdir,ran&.png", "x&mkdir,ran&/photo.png", "%OS%.png"])
def test_names_are_not_read_by_batch_tools(tmp_path: Path, command: str,
                                           name: str) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in ("exiftool", "c2patool"):
        (tools / f"{tool}.bat").write_text(
            f'@echo %* >> "{tmp_path / "seen.txt"}"\r\n', encoding="ascii")
    photo = tmp_path / "in" / name
    photo.parent.mkdir(parents=True)
    Image.new("RGB", (8, 8)).save(photo)
    env = os.environ | {"PATH": f"{tools};{os.environ['PATH']}"}
    subprocess.run(
        [sys.executable, "-m", f"tracewipe.{command}", str(photo)],
        cwd=tmp_path, env=env, capture_output=True, check=False)
    assert not list(tmp_path.rglob("ran"))
    seen = (tmp_path / "seen.txt").read_text()
    assert "png" in seen and "Windows_NT" not in seen


@pytest.mark.skipif(os.name != "nt", reason="Windows batch files")
@pytest.mark.parametrize("command", ["detect", "clean_image"])
@pytest.mark.parametrize("folder, runs", [
    ("plain", True), ("t&mkdir,ran&", False)])
def test_batch_tools_need_a_plain_temporary_folder(
        tmp_path: Path, command: str, folder: str, runs: bool) -> None:
    tools, temp = tmp_path / "tools", tmp_path / folder
    tools.mkdir()
    temp.mkdir()
    for tool in ("exiftool", "c2patool"):
        (tools / f"{tool}.bat").write_text(
            f'@echo No claim found\r\n@echo {tool} >> '
            f'"{tmp_path / "seen.txt"}"\r\n', encoding="ascii")
    photo = tmp_path / "a(1).png"
    Image.new("RGB", (8, 8)).save(photo)
    env = os.environ | {"PATH": f"{tools};{os.environ['PATH']}",
                        "TEMP": str(temp), "TMP": str(temp),
                        "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run(
        [sys.executable, "-m", f"tracewipe.{command}", str(photo)],
        cwd=tmp_path, env=env, capture_output=True, encoding="utf-8",
        check=False)
    assert not list(tmp_path.rglob("ran"))
    assert (tmp_path / "seen.txt").exists() is runs
    for tool in ("exiftool", "c2patool"):
        assert (f"{tool} was not run" in done.stdout) is not runs
