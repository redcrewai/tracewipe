import base64
import io
import os
import subprocess
import sys
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
import pytest
from lxml import etree
from PIL import EpsImagePlugin, Image, WmfImagePlugin
from tracewipe import detect, pipeline, scan
from samples import (W15_NS, ai_sample, jpeg_with_exif, make_docx, make_pdf,
                     png_with_prompt, zip_members)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[pipeline.Engine]:
    engine = pipeline.load_engine(tmp_path / "out", None, isolate=False)
    yield engine
    pipeline.close_engine(engine)


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / "in" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return path


def broken_decoder(monkeypatch: pytest.MonkeyPatch) -> None:
    class Decoder:
        def __init__(self, **_: object) -> None:
            pass

        def decode(self, *_: object) -> object:
            raise ValueError("corrupt coefficients")

    monkeypatch.setattr(detect, "HAS_IMWATERMARK", True)
    monkeypatch.setattr(detect, "_load_max_dct", lambda: Decoder)


def large_jpeg(tmp_path: Path) -> Path:
    path = tmp_path / "in" / "photo.jpg"
    path.parent.mkdir(exist_ok=True)
    Image.new("RGB", (300, 300), (120, 80, 40)).save(path, "JPEG")
    return path


def test_failed_watermark_decoder_is_not_clean(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    broken_decoder(monkeypatch)
    r = pipeline.clean_file(engine, large_jpeg(tmp_path), "photo.jpg")
    assert r.status == "partial"
    assert any("Stable Diffusion" in u and "corrupt coefficients" in u
               for u in r.unchecked)


def test_missing_watermark_decoder_does_not_block_clean(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detect, "HAS_IMWATERMARK", False)
    src = write(tmp_path, "photo.jpg", jpeg_with_exif())
    r = pipeline.clean_file(engine, src, "photo.jpg")
    assert r.clean
    assert ("Stable Diffusion watermark decode", False) in r.layers


def test_bundled_repo_is_loaded(engine: pipeline.Engine) -> None:
    assert engine.repo is not None
    assert Path(engine.repo_info) == detect.VENDOR_DIR


def test_c2pa_manifest_removed_with_all_layers(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    r = pipeline.clean_file(engine, ai_sample(tmp_path), "ai.jpg")
    assert "C2PA manifest" in r.removed
    assert any("trainedAlgorithmicMedia" in line for line in r.removed)
    assert r.clean
    layers = dict(r.layers)
    assert layers["watermarks-remover strip pass"] is True
    assert layers["C2PA / AI-provenance check"] is True
    assert r.preview is not None and all(p.is_file() for p in r.preview)


def test_jpeg_is_cleaned_and_saved(engine: pipeline.Engine,
                                   tmp_path: Path) -> None:
    src = write(tmp_path, "photo.jpg", jpeg_with_exif())
    r = pipeline.clean_file(engine, src, "photo.jpg")
    assert r.kind == "image"
    assert any("camera make" in line for line in r.before)
    assert r.clean
    assert r.saved.parent == (tmp_path / "out").resolve()
    assert r.saved.name == "photo.clean.jpg"
    assert r.download.name == r.saved.name
    with Image.open(r.saved) as img:
        assert not img.getexif()
    assert src.read_bytes() == jpeg_with_exif()


def test_png_prompt_removed_and_format_conversion(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    src = write(tmp_path, "gen.png", png_with_prompt())
    r = pipeline.clean_file(engine, src, "gen.png", "webp", 80)
    assert any("parameters" in line for line in r.removed)
    assert r.saved.suffix == ".webp"


def test_second_run_gets_unique_name(engine: pipeline.Engine,
                                     tmp_path: Path) -> None:
    src = write(tmp_path, "a.jpg", jpeg_with_exif())
    first = pipeline.clean_file(engine, src, "a.jpg")
    second = pipeline.clean_file(engine, src, "a.jpg")
    assert first.saved != second.saved
    assert second.saved.name == "a.clean-1.jpg"


@pytest.mark.parametrize("text, status", [
    ("\u845b\U000e0155\u57ce", "partial"), ("\u845b\ufe00", "partial"),
    ("\u845b\u200b\U000e0155", "partial"), ("\u845b\u57ce", "clean")])
def test_selectors_after_ideographs_are_not_called_clean(
        engine: pipeline.Engine, tmp_path: Path, text: str,
        status: str) -> None:
    r = pipeline.clean_text(engine, text)
    assert r.status == status
    assert r.saved.read_text("utf-8") == text.replace("\u200b", "")
    source = tmp_path / "in.txt"
    source.write_text(text, "utf-8")
    assert bool(scan.inspect(source, "text", None)[1]) == (
        status == "partial")


def test_text(engine: pipeline.Engine) -> None:
    r = pipeline.clean_text(engine, "a\u200bb\u00a0c")
    assert r.cleaned_text == "ab c"
    assert r.clean
    assert len(r.removed) == 2
    assert r.saved.read_text(encoding="utf-8") == "ab c"


def test_text_file(engine: pipeline.Engine, tmp_path: Path) -> None:
    src = write(tmp_path, "notes.md", "x\u200by".encode("utf-8"))
    r = pipeline.clean_file(engine, src, "notes.md")
    assert r.kind == "text"
    assert r.saved.name == "notes.clean.md"
    assert r.cleaned_text == "xy"


def test_docx_and_pdf(engine: pipeline.Engine, tmp_path: Path) -> None:
    doc = pipeline.clean_file(
        engine, write(tmp_path, "report.docx", make_docx()), "report.docx")
    assert doc.label == "Word document"
    assert doc.clean
    pdf = pipeline.clean_file(
        engine, write(tmp_path, "paper.pdf", make_pdf()), "paper.pdf")
    assert pdf.label == "PDF document"
    assert pdf.clean


def test_unsupported_content_gives_partial_status(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    doc = pipeline.clean_file(
        engine, write(tmp_path, "r.docx", make_docx(emf=True)), "r.docx")
    assert doc.after == []
    assert doc.status == "partial"
    assert any("image3.emf" in u for u in doc.unchecked)


def jobs(engine: pipeline.Engine) -> list[Path]:
    return [p for p in engine.work_dir.iterdir() if p.is_dir()]


def test_original_is_not_retained(engine: pipeline.Engine,
                                  tmp_path: Path) -> None:
    data = jpeg_with_exif()
    pipeline.clean_file(engine, write(tmp_path, "p.jpg", data), "p.jpg")
    stored = [p for job in jobs(engine) for p in job.rglob("*")
              if p.is_file()]
    assert stored
    assert all(p.read_bytes() != data for p in stored)


def test_failed_job_leaves_nothing(engine: pipeline.Engine,
                                   tmp_path: Path) -> None:
    with pytest.raises(pipeline.InputError):
        pipeline.clean_file(
            engine, write(tmp_path, "bad.pdf", b"%PDF-1.7 garbage"),
            "bad.pdf")
    assert jobs(engine) == []


def test_expired_jobs_are_removed_on_next_job(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = write(tmp_path, "p.jpg", jpeg_with_exif())
    first = pipeline.clean_file(engine, src, "p.jpg")
    monkeypatch.setattr(pipeline, "RETENTION_SECONDS", -1)
    pipeline.clean_file(engine, src, "p.jpg")
    assert not first.download.exists()


def test_idle_server_prunes_expired_jobs(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    result = pipeline.clean_file(engine, write(tmp_path, "p.jpg",
                                               jpeg_with_exif()), "p.jpg")
    monkeypatch.setattr(pipeline, "RETENTION_SECONDS", -1)
    monkeypatch.setattr(pipeline, "PRUNE_INTERVAL_SECONDS", 0.05)
    thread = pipeline.start_pruning(engine)
    try:
        deadline = time.time() + 5
        while result.download.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert not result.download.exists()
    finally:
        engine.stop.set()
        thread.join(5)


def test_expired_uploads_are_removed(engine: pipeline.Engine) -> None:
    old, new, partial = (engine.uploads / name for name in (
        "a/old.txt", "b/new.txt", "partial"))
    for path in (old, new, partial):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    past = time.time() - pipeline.RETENTION_SECONDS - 60
    for path in (old, partial, engine.uploads):
        os.utime(path, (past, past))
    pipeline.prune_jobs(engine)
    assert not old.exists() and not partial.exists()
    assert new.is_file()


def test_uploads_are_removed_with_the_engine(tmp_path: Path) -> None:
    engine = pipeline.load_engine(tmp_path / "out", None, isolate=False)
    engine.uploads.mkdir()
    (engine.uploads / "private.txt").write_bytes(b"x" * 5)
    assert pipeline.stored_bytes(engine.work_dir) >= 5
    pipeline.close_engine(engine)
    assert not engine.uploads.exists()
    assert pipeline.stored_bytes(engine.work_dir) == 0


def test_full_storage_drops_the_oldest_results_first(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = write(tmp_path, "p.jpg", jpeg_with_exif())
    results = [pipeline.clean_file(engine, src, "p.jpg") for _ in range(3)]
    for age, r in zip((30, 20, 10), results, strict=True):
        past = time.time() - age
        os.utime(r.download.parent.parent, (past, past))
    monkeypatch.setattr(pipeline, "MAX_STORED",
                        pipeline.stored_bytes(engine.work_dir))
    newest = pipeline.clean_file(engine, src, "p.jpg")
    assert [r.download.is_file() for r in (*results, newest)] == [
        False, True, True, True]
    assert all(r.saved.is_file() for r in (*results, newest))


def test_cleaning_stops_when_uploads_fill_the_storage(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = write(tmp_path, "p.jpg", jpeg_with_exif())
    kept = pipeline.clean_file(engine, src, "p.jpg")
    engine.uploads.mkdir()
    (engine.uploads / "big.bin").write_bytes(bytes(5000))
    monkeypatch.setattr(pipeline, "MAX_STORED", 5000)
    with pytest.raises(pipeline.InputError, match="storage is full"):
        pipeline.clean_file(engine, src, "p.jpg")
    with pytest.raises(pipeline.InputError, match="storage is full"):
        pipeline.clean_text(engine, "text")
    assert kept.download.is_file()
    assert len(jobs(engine)) == 2


def test_making_room_keeps_a_job_that_is_running(
        engine: pipeline.Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    job = pipeline._new_job(engine)
    (job / "cleaned.png").write_bytes(bytes(100))
    monkeypatch.setattr(pipeline, "MAX_STORED", 50)
    assert not pipeline.make_room(engine, 1)
    assert (job / "cleaned.png").is_file()


def make_work_dir(age: float, locked_file: bool = True) -> Path:
    path = Path(pipeline.tempfile.mkdtemp(prefix=pipeline.WORK_PREFIX))
    job = path / "job"
    job.mkdir()
    (job / "preview.jpg").write_bytes(b"x")
    if locked_file:
        lock = path / pipeline.LOCK_NAME
        lock.write_bytes(b"")
        old = time.time() - age
        os.utime(lock, (old, old))
    return path


def test_stale_cleanup_respects_live_owners() -> None:
    dead = make_work_dir(age=7200)
    live = make_work_dir(age=7200)
    unknown = make_work_dir(age=7200, locked_file=False)
    fresh = make_work_dir(age=0)
    handle = pipeline.try_lock(live / pipeline.LOCK_NAME)
    assert handle is not None
    try:
        pipeline.remove_stale_work_dirs()
        assert not dead.exists()
        assert (live / "job" / "preview.jpg").is_file()
        assert (unknown / "job" / "preview.jpg").is_file()
        assert (fresh / "job" / "preview.jpg").is_file()
    finally:
        handle.close()
        for path in (live, unknown, fresh):
            pipeline.shutil.rmtree(path, ignore_errors=True)


def test_stale_cleanup_skips_unreadable_dirs(
        monkeypatch: pytest.MonkeyPatch) -> None:
    foreign = make_work_dir(age=7200)
    real = Path.is_file

    def denied(self: Path) -> bool:
        if self.parent == foreign:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self)

    monkeypatch.setattr(Path, "is_file", denied)
    try:
        pipeline.remove_stale_work_dirs()
        assert foreign.is_dir()
    finally:
        monkeypatch.undo()
        pipeline.shutil.rmtree(foreign, ignore_errors=True)


def test_stale_cleanup_keeps_folders_of_other_users(
        monkeypatch: pytest.MonkeyPatch) -> None:
    path = make_work_dir(age=7200)
    owner = path.stat().st_uid
    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "getuid", lambda: owner + 1, raising=False)
            pipeline.remove_stale_work_dirs()
        assert path.is_dir()
        with monkeypatch.context() as patch:
            patch.setattr(os, "getuid", lambda: owner, raising=False)
            pipeline.remove_stale_work_dirs()
        assert not path.exists()
    finally:
        pipeline.shutil.rmtree(path, ignore_errors=True)


def test_stale_cleanup_does_not_follow_lock_symlinks(tmp_path: Path) -> None:
    target = tmp_path / "victim.txt"
    target.write_bytes(b"keep")
    path = make_work_dir(age=7200, locked_file=False)
    try:
        try:
            (path / pipeline.LOCK_NAME).symlink_to(target)
        except OSError:
            pytest.skip("symlinks are not available here")
        old = time.time() - 7200
        os.utime(target, (old, old))
        pipeline.remove_stale_work_dirs()
        assert path.is_dir()
        assert target.read_bytes() == b"keep"
    finally:
        pipeline.shutil.rmtree(path, ignore_errors=True)


def test_text_after_facts_match_the_rescan(engine: pipeline.Engine) -> None:
    r = pipeline.clean_text(engine, "pم\u200c\u115f\u0430 x\u200b")
    after = {label: value for label, _, value in r.facts}
    hidden = sum("hidden character" in line for line in r.after)
    looks = sum("look-alike" in line for line in r.after)
    assert after["Hidden characters"] == str(hidden)
    assert after["Look-alike letters"] == str(looks)


def test_embedded_image_rebuild_failure_is_not_clean(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(data: bytes) -> bytes:
        raise OSError("simulated rebuild failure")

    monkeypatch.setattr(pipeline.documents, "rebuild_image_bytes", fail)
    r = pipeline.clean_file(engine, write(tmp_path, "r.docx", make_docx()),
                            "r.docx")
    assert r.status != "clean"
    assert any("image1.png" in u for u in r.unchecked)
    facts = {k: after for k, _, after in r.facts}
    assert facts["Items not checked"] == str(len(r.unchecked))


def test_xml_part_the_cleaner_cannot_parse_is_not_clean(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    members = zip_members(make_docx())
    members["word/people.xml"] = (
        f'<w15:people xmlns:w15="{W15_NS}">' + "<w15:x>" * 300
        + '<w15:presenceInfo w15:providerId="ActiveDirectory"/>'
        + "</w15:x>" * 300 + "</w15:people>").encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, part in members.items():
            zf.writestr(name, part)
    r = pipeline.clean_file(engine, write(tmp_path, "d.docx",
                                          buf.getvalue()), "d.docx")
    assert r.status != "clean"
    assert any("people.xml" in u for u in r.unchecked)


def test_engine_holds_its_lock(engine: pipeline.Engine) -> None:
    assert engine.lock is not None
    assert pipeline.try_lock(engine.work_dir / pipeline.LOCK_NAME) is None
    pipeline.close_engine(engine)
    assert not engine.work_dir.exists()


def test_image_limits_reported_as_input_error(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detect, "MAX_FRAME_PIXELS", 10)
    with pytest.raises(pipeline.InputError, match="too large"):
        pipeline.clean_file(engine, write(tmp_path, "p.jpg",
                                          jpeg_with_exif()), "p.jpg")


@pytest.mark.parametrize(("name", "data", "message"), [
    ("blob.bin", b"\x00\x01\x02" * 10, "Unsupported file type"),
    ("empty.txt", b"", "empty"),
    ("bad.pdf", b"%PDF-1.7\ngarbage", "Could not process bad.pdf"),
    ("old.doc", b"\xd0\xcf\x11\xe0" + b"\x00" * 100, "Legacy"),
])
def test_rejections(engine: pipeline.Engine, tmp_path: Path, name: str,
                    data: bytes, message: str) -> None:
    with pytest.raises(pipeline.InputError, match=message):
        pipeline.clean_file(engine, write(tmp_path, name, data), name)


@pytest.mark.parametrize(("fmt", "quality"), [("gif", 95), ("same", 0)])
def test_bad_options(engine: pipeline.Engine, tmp_path: Path, fmt: str,
                     quality: int) -> None:
    src = write(tmp_path, "a.jpg", jpeg_with_exif())
    with pytest.raises(pipeline.InputError):
        pipeline.clean_file(engine, src, "a.jpg", fmt, quality)


def test_size_limit(engine: pipeline.Engine, tmp_path: Path,
                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "MAX_UPLOAD", 100)
    src = write(tmp_path, "a.jpg", jpeg_with_exif())
    with pytest.raises(pipeline.InputError, match="larger than"):
        pipeline.clean_file(engine, src, "a.jpg")


def test_text_limits(engine: pipeline.Engine,
                     monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(pipeline.InputError):
        pipeline.clean_text(engine, "   ")
    monkeypatch.setattr(pipeline, "MAX_TEXT", 3)
    with pytest.raises(pipeline.InputError, match="longer than"):
        pipeline.clean_text(engine, "abcd")


def test_hostile_filename_stays_in_output_dir(engine: pipeline.Engine,
                                              tmp_path: Path) -> None:
    src = write(tmp_path, "evil.jpg", jpeg_with_exif())
    r = pipeline.clean_file(engine, src, "..\\..\\evil name.jpg")
    assert r.saved.parent == (tmp_path / "out").resolve()
    assert r.saved.name == "evil_name.clean.jpg"


def test_set_output_dir_creates_and_uses_folder(engine: pipeline.Engine,
                                                tmp_path: Path) -> None:
    chosen = tmp_path / "picked" / "nested"
    assert pipeline.set_output_dir(engine, str(chosen)) == chosen.resolve()
    assert engine.output_dir == chosen.resolve()
    r = pipeline.clean_text(engine, "a\u200bb")
    assert r.saved.parent == chosen.resolve()


def test_set_output_dir_resolves_relative_paths(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert pipeline.set_output_dir(engine, " rel ") == (tmp_path / "rel")


@pytest.mark.parametrize("value", ["", "   "])
def test_set_output_dir_rejects_blank(engine: pipeline.Engine,
                                      value: str) -> None:
    before = engine.output_dir
    with pytest.raises(pipeline.InputError):
        pipeline.set_output_dir(engine, value)
    assert engine.output_dir == before


def test_set_output_dir_rejects_a_file(engine: pipeline.Engine,
                                      tmp_path: Path) -> None:
    afile = tmp_path / "file.txt"
    afile.write_text("x")
    before = engine.output_dir
    with pytest.raises(pipeline.InputError):
        pipeline.set_output_dir(engine, str(afile))
    assert engine.output_dir == before


SVG_NS = 'xmlns="http://www.w3.org/2000/svg"'
RDF_NS = 'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
DC_NS = 'xmlns:dc="http://purl.org/dc/elements/1.1/"'
SODIPODI_NS = ('xmlns:sodipodi='
               '"http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"')
INKSCAPE_NS = ('xmlns:inkscape='
               '"http://www.inkscape.org/namespaces/inkscape"')
SECRET_SVG = (f"<svg {SVG_NS}><metadata>Jane Doe</metadata>"
              '<rect width="10" height="10"/></svg>')


def svg_with_metadata() -> bytes:
    png = base64.b64encode(png_with_prompt()).decode("ascii")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!-- Generated by c2pa-tool -->\n'
        f'<svg {SVG_NS} {RDF_NS} {DC_NS} {SODIPODI_NS} '
        'generator="AI Studio" '
        'sodipodi:docname="secret-plan.svg">'
        '<metadata><rdf:RDF><dc:creator>Jane Doe</dc:creator></rdf:RDF>'
        '</metadata><rect width="10" height="10"/>'
        f'<image href="data:image/png;base64,{png}"/></svg>'
    ).encode("utf-8")


def inkscape_svg() -> bytes:
    return (
        f'<svg {SVG_NS} {INKSCAPE_NS} {SODIPODI_NS} '
        'inkscape:export-filename="C:/Users/jane/logo.png">'
        '<!-- drawn by Jane -->'
        '<sodipodi:namedview id="nv" inkscape:zoom="2"/>'
        '<rect width="10" height="10"/></svg>'
    ).encode("utf-8")


@pytest.mark.parametrize("head", [
    b"", b"\xef\xbb\xbf", b'<?xml version="1.0"?>\n',
    b"<!-- icon -->\n",
    b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x.dtd">\n',
    b'<!DOCTYPE svg [<!ENTITY a "b">]>\n'])
def test_svg_is_detected_by_content(head: bytes) -> None:
    data = head + b'<svg xmlns="http://www.w3.org/2000/svg"/>'
    assert pipeline.detect_kind(data, "drawing.txt") == "svg"


def test_html_with_inline_svg_stays_text() -> None:
    data = b"<!DOCTYPE html><html><body><svg></svg></body></html>"
    assert pipeline.detect_kind(data, "page.html") == "text"


def test_svg_metadata_is_removed(engine: pipeline.Engine,
                                 tmp_path: Path) -> None:
    src = write(tmp_path, "drawing.svg", svg_with_metadata())
    result = pipeline.clean_file(engine, src, src.name)
    out = result.saved.read_bytes()
    assert result.kind == "svg"
    assert result.saved.name == "drawing.clean.svg"
    assert result.status == "clean"
    assert result.before
    for secret in (b"Jane Doe", b"<metadata", b"c2pa", b"AI Studio",
                   b"secret-plan"):
        assert secret not in out
    assert b'<rect width="10" height="10"/>' in out
    embedded = base64.b64decode(out.split(b"base64,")[1].split(b'"')[0])
    assert b"parameters" not in embedded
    Image.open(io.BytesIO(embedded)).load()


def test_svg_c2pa_namespace_is_removed_with_its_manifest(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    src = write(tmp_path, "logo.svg", (
        f'<svg {SVG_NS} xmlns:c2pa="http://c2pa.org/manifest" '
        f'{SODIPODI_NS}><metadata><c2pa:manifest>AAAWgmp1bWIAAAAe'
        '</c2pa:manifest></metadata><rect width="10" height="10"/>'
        '<sodipodi:namedview id="nv"/></svg>').encode("utf-8"))
    result = pipeline.clean_file(engine, src, src.name)
    out = result.saved.read_bytes()
    assert b"c2pa" not in out
    assert not any("c2pa" in item.lower() for item in result.after)
    assert b"xmlns:sodipodi=" in out


def test_svg_editor_data_and_comments_are_reported(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    src = write(tmp_path, "logo.svg", inkscape_svg())
    result = pipeline.clean_file(engine, src, src.name)
    assert result.status == "residual"
    after = " ".join(result.after)
    assert "drawn by Jane" in after
    assert "inkscape:export-filename" in after
    assert "sodipodi:namedview" in after


def test_svg_needs_watermarks_remover(engine: pipeline.Engine,
                                      tmp_path: Path) -> None:
    engine.repo = None
    src = write(tmp_path, "drawing.svg", svg_with_metadata())
    with pytest.raises(pipeline.InputError, match="watermarks-remover"):
        pipeline.clean_file(engine, src, src.name)


@pytest.mark.parametrize("data", [
    b"<!--" + b"a" * 9000 + b"-->" + SECRET_SVG.encode("utf-8"),
    b" " * 9000 + SECRET_SVG.encode("utf-8"),
    b"<!-- a -->" * 2000 + SECRET_SVG.encode("utf-8"),
    SECRET_SVG.encode("utf-16"),
    b"<!DOCTYPE other>" + SECRET_SVG.encode("utf-8")],
    ids=["long-comment", "long-space", "many-comments", "utf-16",
         "other-doctype"])
def test_svg_after_any_preamble_is_cleaned(
        engine: pipeline.Engine, tmp_path: Path, data: bytes) -> None:
    src = write(tmp_path, "drawing", data)
    result = pipeline.clean_file(engine, src, src.name)
    out = result.saved.read_bytes()
    assert result.kind == "svg"
    assert result.saved.suffix == ".svg"
    assert b"Jane Doe" not in out
    assert b"<rect" in out


@pytest.mark.parametrize("head", [
    "<!-- a -->", "<?a b?>", "<!DOCTYPE x " + "[]" * 200])
def test_kind_detection_does_not_hang(head: str) -> None:
    code = ("import sys; from tracewipe import pipeline; "
            "print(pipeline.detect_kind(sys.argv[1].encode() * 200 "
            "+ b'<html></html>', 'page.html'))")
    done = subprocess.run([sys.executable, "-c", code, head], timeout=30,
                          capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "text"


def test_svg_entities_are_resolved(engine: pipeline.Engine,
                                   tmp_path: Path) -> None:
    src = write(tmp_path, "illustrator.svg", (
        '<!DOCTYPE svg [<!ENTITY ns "http://www.w3.org/2000/svg">'
        '<!ENTITY word "Hello">]><svg xmlns="&ns;"><text>&word;</text>'
        "</svg>").encode("utf-8"))
    result = pipeline.clean_file(engine, src, src.name)
    root = etree.fromstring(result.saved.read_bytes())
    assert result.clean
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert root[0].text == "Hello"
    assert b"<!" not in result.saved.read_bytes()


@pytest.mark.parametrize("data", [
    f"<svg {SVG_NS}><rect></svg>",
    f"<svg {SVG_NS}><text>&missing;</text></svg>",
    f'<!DOCTYPE svg SYSTEM "x.dtd"><svg {SVG_NS}><text>&far;</text></svg>',
    "<!DOCTYPE svg [<!ENTITY a0 'aaaaaaaaaa'>" + "".join(
        f"<!ENTITY a{i} '{f'&a{i - 1};' * 10}'>" for i in range(1, 10))
    + f"]><svg {SVG_NS}><text>&a9;</text></svg>",
    "<!-- never closed"],
    ids=["unclosed", "undefined", "external", "expansion", "no-root"])
def test_svg_that_cannot_be_parsed_fails(
        engine: pipeline.Engine, tmp_path: Path, data: str) -> None:
    src = write(tmp_path, "broken.svg", data.encode("utf-8"))
    with pytest.raises(pipeline.InputError, match="valid"):
        pipeline.clean_file(engine, src, src.name)
    assert not list(engine.output_dir.glob("*"))


def test_svg_external_entity_is_not_read(engine: pipeline.Engine,
                                         tmp_path: Path) -> None:
    secret = write(tmp_path, "secret.txt", b"TOP_SECRET")
    src = write(tmp_path, "xxe.svg", (
        f'<!DOCTYPE svg [<!ENTITY x SYSTEM "{secret.as_uri()}">]>'
        f"<svg {SVG_NS}><text>&x;</text></svg>").encode("utf-8"))
    with pytest.raises(pipeline.InputError):
        pipeline.clean_file(engine, src, src.name)


def test_markdown_that_starts_with_svg_stays_text() -> None:
    data = SECRET_SVG.encode("utf-8") + b"\n\n# Title\n"
    assert pipeline.detect_kind(data, "readme.md") == "text"


def test_svg_metadata_is_found_by_namespace(engine: pipeline.Engine,
                                            tmp_path: Path) -> None:
    src = write(tmp_path, "drawing.svg", (
        f'<s:svg xmlns:s="http://www.w3.org/2000/svg" {DC_NS} '
        'dc:rights="Acme Corp"><s:metadata>PRIVATE</s:metadata>'
        "<s:text>a<dc:creator>Jane Doe</dc:creator>b</s:text>"
        "</s:svg>").encode("utf-8"))
    result = pipeline.clean_file(engine, src, src.name)
    out = result.saved.read_bytes()
    assert result.clean
    assert "Jane Doe" in " ".join(result.before)
    for secret in (b"PRIVATE", b"Jane Doe", b"Acme Corp"):
        assert secret not in out
    assert b"<s:text>ab</s:text>" in out


def test_svg_custom_namespace_data_is_reported(engine: pipeline.Engine,
                                               tmp_path: Path) -> None:
    src = write(tmp_path, "drawing.svg", (
        f'<svg {SVG_NS} xmlns:i="http://ns.adobe.com/AdobeIllustrator/10.0/">'
        "<i:pgf>data</i:pgf></svg>").encode("utf-8"))
    result = pipeline.clean_file(engine, src, src.name)
    assert result.status == "residual"
    assert "i:pgf" in " ".join(result.after)


def test_svg_wrapped_embedded_image_survives(engine: pipeline.Engine,
                                             tmp_path: Path) -> None:
    png = base64.encodebytes(png_with_prompt()).decode("ascii")
    src = write(tmp_path, "drawing.svg", (
        f'<svg {SVG_NS}><image href="data:image/png;base64,'
        f'{png.replace(chr(10), "&#10;")}"/></svg>').encode("utf-8"))
    out = pipeline.clean_file(engine, src, src.name).saved.read_bytes()
    embedded = base64.b64decode(out.split(b"base64,")[1].split(b'"')[0])
    assert b"parameters" not in embedded
    Image.open(io.BytesIO(embedded)).load()


def test_nested_svg_is_reported_as_not_checked(engine: pipeline.Engine,
                                               tmp_path: Path) -> None:
    nested = base64.b64encode(SECRET_SVG.encode("utf-8")).decode("ascii")
    src = write(tmp_path, "drawing.svg", (
        f'<svg {SVG_NS}><image href="data:image/svg+xml;base64,{nested}"/>'
        "</svg>").encode("utf-8"))
    assert pipeline.clean_file(engine, src, src.name).status == "partial"


def test_image_without_provenance_check_is_partial(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    engine.repo = None
    src = write(tmp_path, "photo.jpg", jpeg_with_exif())
    result = pipeline.clean_file(engine, src, src.name)
    assert result.status == "partial"
    assert "provenance" in " ".join(result.unchecked)


@pytest.mark.parametrize("item", ["<!--a-->", "<metadata/>x"])
def test_svg_cleaning_does_not_hang(tmp_path: Path, item: str) -> None:
    src = write(tmp_path, "flood.svg",
                f"<svg {SVG_NS}>{item * 200_000}</svg>".encode("utf-8"))
    code = ("import sys; from pathlib import Path; "
            "from tracewipe import pipeline; "
            "e = pipeline.load_engine(Path(sys.argv[2]), None); "
            "print(pipeline.clean_file(e, Path(sys.argv[1]), 'a.svg').kind)")
    done = subprocess.run(
        [sys.executable, "-c", code, str(src), str(tmp_path / "out")],
        timeout=30, capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "svg"


def tiff_without_page_size() -> bytes:
    buf = io.BytesIO()
    pages = [Image.new("RGB", (4, 4), "red"), Image.new("RGB", (4, 4))]
    pages[0].save(buf, "TIFF", save_all=True, append_images=pages[1:])
    raw = bytearray(buf.getvalue())
    first = int.from_bytes(raw[4:8], "little")
    count = int.from_bytes(raw[first:first + 2], "little")
    second = int.from_bytes(
        raw[first + 2 + count * 12:first + 6 + count * 12], "little")
    count = int.from_bytes(raw[second:second + 2], "little")
    for i in range(count):
        entry = second + 2 + i * 12
        if int.from_bytes(raw[entry:entry + 2], "little") == 256:
            raw[entry:entry + 2] = (65000).to_bytes(2, "little")
    return bytes(raw)


def test_tiff_without_page_size_is_a_clear_error(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    src = write(tmp_path, "pages.tif", tiff_without_page_size())
    assert "cannot decode image" in detect.analyse(src, None, None,
                                                   False)["error"]
    with pytest.raises(pipeline.InputError):
        pipeline.clean_file(engine, src, src.name)


def test_deeply_nested_svg_is_rejected(engine: pipeline.Engine,
                                       tmp_path: Path) -> None:
    data = (b'<svg xmlns="http://www.w3.org/2000/svg">' + b"<g>" * 1500
            + b"</g>" * 1500 + b"</svg>")
    src = write(tmp_path, "deep.svg", data)
    with pytest.raises(pipeline.InputError, match="nested too deeply"):
        pipeline.clean_file(engine, src, src.name)


@pytest.mark.parametrize("offset,value", [(10, 99), (6, 200)],
                         ids=["compression", "version"])
def test_unreadable_office_zip_is_refused(engine: pipeline.Engine,
                                          tmp_path: Path, offset: int,
                                          value: int) -> None:
    data = bytearray(make_docx())
    at = data.find(b"PK\x01\x02")
    while at >= 0:
        data[at + offset] = value
        at = data.find(b"PK\x01\x02", at + 1)
    src = write(tmp_path, "a.docx", bytes(data))
    with pytest.raises(pipeline.InputError):
        pipeline.clean_file(engine, src, "a.docx")


EPS = (b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n"
       b"%%EndComments\nshowpage\n%%EOF\n")
WMF = (b"\xd7\xcd\xc6\x9a" + bytes(6) + b"\x64\0\x64\0\x60\0" + bytes(6)
       + b"\x01\0\x09\0\0\x03\x0c" + bytes(5) + b"\x03" + bytes(5)
       + b"\x03" + bytes(5))


@pytest.mark.parametrize("name", ["a.eps", "a.wmf", "a.png", "a.jpg"])
@pytest.mark.parametrize("data", [EPS, WMF], ids=["eps", "wmf"])
def test_other_image_formats_never_reach_their_decoders(
        engine: pipeline.Engine, tmp_path: Path, name: str, data: bytes,
        monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    for plugin in (EpsImagePlugin.EpsImageFile,
                   WmfImagePlugin.WmfStubImageFile):
        monkeypatch.setattr(plugin, "_open",
                            lambda self: opened.append(self.format))
    src = write(tmp_path, name, data)
    message = ("does not match" if name in ("a.png", "a.jpg")
               else "Unsupported file type")
    with pytest.raises(pipeline.InputError, match=message):
        pipeline.clean_file(engine, src, name)
    assert opened == []


def test_text_about_postscript_stays_text() -> None:
    assert pipeline.detect_kind(b"%!PS is a header", "notes.txt") == "text"


def test_every_image_open_names_its_formats() -> None:
    for path in Path(pipeline.__file__).parent.rglob("*.py"):
        for call in path.read_text(encoding="utf-8").split("Image.open(")[1:]:
            assert "IMAGE_FORMATS)" in call[:90], path


def test_failed_strip_pass_is_not_listed_as_run(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object, **__: object) -> None:
        raise RuntimeError("odd")

    monkeypatch.setattr(engine.repo, "clean_image", fail)
    src = write(tmp_path, "photo.jpg", jpeg_with_exif())
    r = pipeline.clean_file(engine, src, src.name)
    assert ("watermarks-remover strip pass", False) in r.layers
    assert any("pass failed (odd)" in n for n in r.notes)


WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml."


@pytest.mark.parametrize("name, ctype, expected", [
    ("a.exe", WORD + "document.main+xml", ".docx"),
    ("a.xlsx", WORD + "document.main+xml", ".docx"),
    ("a", WORD + "document.main+xml", ".docx"),
    ("a.dotx", WORD + "template.main+xml", ".dotx"),
    ("a.docm", "application/vnd.ms-word.document.macroEnabled.main+xml",
     ".docm"),
    ("a.zip", "application/vnd.ms-word.template.macroEnabledTemplate"
              ".main+xml", ".dotm"),
    ("a.docm", "application/unknown+xml", ".docm"),
    ("a.exe", "application/unknown+xml", ".docx")])
def test_office_extension_follows_the_content(
        engine: pipeline.Engine, tmp_path: Path, name: str, ctype: str,
        expected: str) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for part, data in zip_members(make_docx()).items():
            zf.writestr(part, data.replace(
                (WORD + "document.main+xml").encode(), ctype.encode()))
    src = write(tmp_path, name, buf.getvalue())
    assert pipeline.clean_file(engine, src, name).saved.suffix == expected


def test_rich_text_files_are_refused() -> None:
    data = b"{\\rtf1\\ansi{\\info{\\author Jane Doe}}Hello}"
    for name in ("letter.rtf", "letter.txt"):
        with pytest.raises(pipeline.InputError, match="RTF"):
            pipeline.detect_kind(data, name)


@pytest.mark.parametrize("name, text, markup", [
    ("page.html", "<p>fragment</p>", True),
    ("page.txt", "<!DOCTYPE html>\n<html></html>", True),
    ("page.txt", "<?xml version='1.0'?>\n<!-- a -->\n<html>", True),
    ("notes.md", "Use the <html> element.", False)])
def test_html_is_only_partly_checked(engine: pipeline.Engine, tmp_path: Path,
                                     name: str, text: str,
                                     markup: bool) -> None:
    src = tmp_path / name
    src.write_text(text, encoding="utf-8")
    result = pipeline.clean_file(engine, src, name, "same", 95)
    assert result.unchecked == (
        [pipeline.documents.HTML_UNCHECKED] if markup else [])

@pytest.mark.parametrize("name, data", [
    ("ru.txt", "\u041f\u0440\u0438\u0432\u0435\u0442".encode("cp1251")),
    ("sjis.txt", "\u3053\u308c\u306f\u666e\u901a".encode("shift_jis")),
    ("latin.xml", '<?xml version="1.0" encoding="ISO-8859-1"?>'
                  "<a>caf\u00e9</a>".encode("latin-1"))])
def test_text_in_an_unknown_encoding_is_not_changed(
        engine: pipeline.Engine, tmp_path: Path, name: str,
        data: bytes) -> None:
    r = pipeline.clean_file(engine, write(tmp_path, name, data), name)
    assert r.saved.read_bytes() == data
    assert r.status == "partial"
    assert "encoding" in r.unchecked[0]


def test_text_keeps_its_encoding(engine: pipeline.Engine,
                                 tmp_path: Path) -> None:
    text = '<?xml version="1.0" encoding="UTF-16"?><a>caf\u00e9{}b</a>'
    data = text.format("\u200b").encode("utf-16")
    r = pipeline.clean_file(engine, write(tmp_path, "u.xml", data), "u.xml")
    assert r.saved.read_bytes() == text.format("").encode("utf-16")
    assert r.clean


@pytest.mark.parametrize("fmt, choice", [("TIFF", "same"), ("GIF", "png")])
def test_lost_pages_are_not_clean(engine: pipeline.Engine, tmp_path: Path,
                                  fmt: str, choice: str) -> None:
    pages = [Image.new("L", (30, 20), i * 60) for i in range(4)]
    buf = io.BytesIO()
    pages[0].save(buf, fmt, save_all=True, append_images=pages[1:])
    src = write(tmp_path, "scan", buf.getvalue())
    r = pipeline.clean_file(engine, src, "scan", choice)
    assert r.status == "partial"
    assert any("first of 4 pages" in line for line in r.unchecked)


@pytest.mark.parametrize("name, data", [
    ("cut.jpg", jpeg_with_exif()[:300]),
    ("cut.bin", jpeg_with_exif()[:300]),
    ("cut.pdf", b"\x00\xff" * 50)])
def test_damaged_file_is_not_called_unsupported(name: str,
                                                data: bytes) -> None:
    with pytest.raises(pipeline.DamagedError, match="damaged"):
        pipeline.detect_kind(data, name)



def test_pdf_item_that_stays_is_not_listed_as_removed(
        tmp_path: Path) -> None:
    kept = "File path in object {}: C:\\Users\\jane\\a.pdf (retained)"
    result = pipeline.Result(
        name="a.pdf", kind="pdf", label="PDF document", input_bytes=1,
        output_bytes=1, changed=True, saved=tmp_path, download=tmp_path,
        before=["Document information (object 1): Author: Jane",
                kept.format(7)],
        after=[kept.format(4)], notes=[], layers=[], facts=[], elapsed_ms=1)
    assert result.removed == [
        "Document information (object 1): Author: Jane"]
    assert result.status == "residual"


def test_output_folder_cannot_be_a_file(engine: pipeline.Engine,
                                        tmp_path: Path) -> None:
    path = write(tmp_path, "photo.jpg", b"x")
    with pytest.raises(pipeline.InputError, match="is a file, not a folder"):
        pipeline.set_output_dir(engine, str(path))


def test_shown_text_marks_are_limited(engine: pipeline.Engine) -> None:
    count = pipeline.MAX_SEGMENTS + 50
    r = pipeline.clean_text(engine, "\u200b" * count + "x")
    assert r.cleaned_text == "x"
    assert any(line.startswith(f"{count} ") for line in r.before)
    assert len(r.segments) == pipeline.MAX_SEGMENTS + 1
    assert "not shown" in r.segments[-1]["text"]
