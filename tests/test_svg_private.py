import base64
import io
import subprocess
import sys
from types import ModuleType
import pytest
from PIL import Image
from tracewipe import detect, svg
from samples import webp_with_frame_data

LOCAL = "file:///C:/Users/janedoe/a.png"


@pytest.fixture(scope="module")
def repo() -> ModuleType | None:
    return detect.load_repo(None)[0]


def document(body: str) -> bytes:
    return f'<svg xmlns="{svg.SVG_NS}">{body}</svg>'.encode()


def embedded(fmt: str, mime: str, **options: object) -> str:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 10, 20)).save(out, fmt, **options)
    return f"data:{mime};base64," + base64.b64encode(out.getvalue()).decode()


def artist() -> Image.Exif:
    exif = Image.Exif()
    exif[0x013B] = "janedoe"
    return exif


@pytest.mark.parametrize("uri", [
    embedded("GIF", "image/gif", comment=b"janedoe"),
    embedded("TIFF", "image/tiff", exif=artist()),
    embedded("JPEG", "application/octet-stream", exif=artist()),
], ids=["gif", "tiff", "unlabelled"])
@pytest.mark.parametrize("body", [
    '<image href="{}"/>', "<style>rect{{fill:url({})}}</style>"],
    ids=["link", "style"])
def test_embedded_image_metadata_is_removed(repo: ModuleType | None,
                                            uri: str, body: str) -> None:
    data = document(body.format(uri))
    assert any(f.startswith("Embedded image:")
               for f in svg.inspect(repo, data).findings)
    cleaned = svg.clean(repo, data)[0]
    encoded = cleaned.split(b";base64,")[1].split(b'"')[0].split(b")")[0]
    image = base64.b64decode(encoded)
    assert b"janedoe" not in image
    with Image.open(io.BytesIO(image)) as im:
        assert im.size == (8, 8)
    assert svg.inspect(repo, cleaned).findings == []


@pytest.mark.parametrize("body", [
    f'<image href="{LOCAL}"/>', f'<style>@import url("{LOCAL}");</style>',
    f"<desc>{LOCAL}</desc>"], ids=["link", "style", "description"])
def test_local_paths_are_reported(repo: ModuleType | None,
                                  body: str) -> None:
    found = svg.inspect(repo, svg.clean(repo, document(body))[0]).findings
    assert len(found) == 1
    assert found[0].startswith("File path: ") and "janedoe" in found[0]


def test_processing_instructions_are_removed(
        repo: ModuleType | None) -> None:
    data = (b'<?app janedoe?><?xml-stylesheet href="a.css"?>'
            + document("<g>a<?x janedoe?>b</g>") + b"<?end janedoe?>")
    assert sum(f.startswith("Processing instruction") for f in
               svg.inspect(repo, data).findings) == 3
    cleaned = svg.clean(repo, data)[0]
    assert b"janedoe" not in cleaned
    assert b"xml-stylesheet" in cleaned and b"<g>ab</g>" in cleaned


def test_ordinary_drawing_stays_clean(repo: ModuleType | None) -> None:
    data = document('<a href="https://example.com/home/x"><path '
                    'd="M0 0L1 1"/></a>')
    assert svg.inspect(repo, data).findings == []


def test_style_comments_are_removed(repo: ModuleType | None) -> None:
    data = document("<style>/*janedoe*/a{content:'/*x*/';fill:url(/*y*/)}"
                    "b/**/.c{}/*janedoe</style>")
    assert sum(f.startswith("Style comment") for f in
               svg.inspect(repo, data).findings) == 2
    cleaned = svg.clean(repo, data)[0]
    assert (b"<style>/**/a{content:'/*x*/';fill:url(/*y*/)}b/**/.c{}/**/"
            b"</style>") in cleaned
    assert svg.inspect(repo, cleaned).findings == []


def test_data_attributes_are_reported(repo: ModuleType | None) -> None:
    data = document('<g data-owner="janedoe"/>')
    assert svg.inspect(repo, svg.clean(repo, data)[0]).findings == [
        "Editor or custom data: data-owner"]


@pytest.mark.parametrize("css", ['"\\', "'\\", "url(", "/*", "/**/"])
def test_style_comment_search_does_not_hang(css: str) -> None:
    code = (f"from tracewipe import svg; "
            f"svg._style_comments({css!r} * 200_000)")
    subprocess.run([sys.executable, "-c", code], timeout=20, check=True)


def test_data_inside_an_embedded_webp_frame_is_removed(
        repo: ModuleType | None) -> None:
    chunk = b"SECR" + (12).to_bytes(4, "little") + b"janedoe12345"
    uri = "data:image/webp;base64," + base64.b64encode(
        webp_with_frame_data(chunk)).decode()
    data = document(f'<image href="{uri}"/>')
    assert svg.inspect(repo, data).findings
    cleaned = svg.clean(repo, data)[0]
    image = base64.b64decode(cleaned.split(b";base64,")[1].split(b'"')[0])
    assert b"janedoe" not in image
    with Image.open(io.BytesIO(image)) as im:
        assert im.n_frames == 2
    after = svg.inspect(repo, cleaned)
    assert after.findings == after.unchecked == []


def test_embedded_image_with_a_broken_structure_is_not_called_clean(
        repo: ModuleType | None) -> None:
    uri = "data:image/webp;base64," + base64.b64encode(
        webp_with_frame_data(b"janedoe1")).decode()
    cleaned = svg.clean(repo, document(f'<image href="{uri}"/>'))[0]
    assert svg.inspect(repo, cleaned).unchecked == [
        "Embedded image (structure not recognized)"]


def test_embedded_font_is_not_taken_for_an_image(
        repo: ModuleType | None) -> None:
    uri = "data:font/woff2;base64," + base64.b64encode(
        b"wOF2" + bytes(40)).decode()
    data = document(f"<style>@font-face{{src:url({uri})}}</style>")
    assert svg.inspect(repo, data).unchecked == []


def test_embedded_image_of_another_type_is_not_checked(
        repo: ModuleType | None) -> None:
    uri = "data:image/avif;base64," + base64.b64encode(
        bytes(4) + b"ftypavif" + b"janedoe").decode()
    result = svg.inspect(repo, document(f'<image href="{uri}"/>'))
    assert result.unchecked == ["Embedded image (structure not recognized)"]


def test_embedded_drawing_source_is_reported() -> None:
    data = (b'<svg xmlns="http://www.w3.org/2000/svg" '
            b'content="&lt;mxfile agent=&quot;Jane&quot;/&gt;"/>')
    repo = detect.load_repo(None)[0]
    cleaned = svg.clean(repo, data)[0]
    assert any(f.startswith("Embedded source of the drawing")
               for f in svg.inspect(repo, cleaned).findings)
