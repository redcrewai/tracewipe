import io
import json
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from tracewipe import (__version__, clean_image, containers, detect, scan,
                       webui, worker, worker_main)
from samples import ai_c2pa_jpeg, ai_sample, jpeg_with_exif


def run(main: Callable[[], int], args: list[str],
        monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(sys, "argv", ["prog", *args])
    return main()


def test_output_switches_to_utf8(monkeypatch: pytest.MonkeyPatch) -> None:
    streams = [io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
               for _ in range(2)]
    monkeypatch.setattr(sys, "stdout", streams[0])
    monkeypatch.setattr(sys, "stderr", streams[1])
    detect.use_utf8_stdout()
    for stream in streams:
        print("\u2713 \u540d.jpg", file=stream, flush=True)
        assert stream.buffer.getvalue().decode().strip() == (
            "\u2713 \u540d.jpg")


def test_detect_json_reports_c2pa(tmp_path: Path,
                                  capsys: pytest.CaptureFixture[str],
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    code = run(detect.main,
               [str(ai_sample(tmp_path)), "--json", "--no-tools"],
               monkeypatch)
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert report["provenance"]["has_c2pa"] is True
    assert report["verdict"]["ai_provenance_marks"] is True


def test_detect_text_report(tmp_path: Path,
                            capsys: pytest.CaptureFixture[str],
                            monkeypatch: pytest.MonkeyPatch) -> None:
    code = run(detect.main, [str(ai_sample(tmp_path)), "--no-tools"],
               monkeypatch)
    out = capsys.readouterr().out
    assert code == 1
    assert "\u2550" * 72 in out
    assert "C2PA manifest: yes   AI metadata: yes" in out
    assert "AI or provenance marks: found" in out
    assert "Metadata, structure and pixel findings" in out
    assert "est. quality" not in out


def test_detect_plain_photo_has_no_ai_marks(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(jpeg_with_exif())
    code = run(detect.main, [str(photo), "--json", "--no-tools"],
               monkeypatch)
    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert report["verdict"]["identifying_metadata"] is True
    assert any("camera make" in f for f in report["privacy_flags"])


def test_detect_missing_file(monkeypatch: pytest.MonkeyPatch,
                             tmp_path: Path) -> None:
    assert run(detect.main, [str(tmp_path / "nope.jpg")], monkeypatch) == 2


def test_detect_bad_repo_warns_and_continues(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    code = run(detect.main,
               [str(ai_sample(tmp_path)), "--repo", str(tmp_path)],
               monkeypatch)
    captured = capsys.readouterr()
    assert code == 0
    assert "no watermarks-remover image_meta.py" in captured.err


def test_clean_removes_c2pa(tmp_path: Path,
                            capsys: pytest.CaptureFixture[str],
                            monkeypatch: pytest.MonkeyPatch) -> None:
    src = ai_sample(tmp_path)
    code = run(clean_image.main, [str(src)], monkeypatch)
    out = capsys.readouterr().out
    assert code == 0
    assert "\u2713 C2PA manifest" in out
    assert "Input:  " in out
    assert "note: watermarks-remover" not in out
    assert "etc." not in out
    cleaned = tmp_path / "ai.clean.jpg"
    repo, _ = detect.load_repo(None)
    report = detect.analyse(cleaned, repo, None, False)
    assert report["provenance"]["has_c2pa"] is False
    assert src.read_bytes() == ai_c2pa_jpeg()


@pytest.mark.parametrize("installed", [False, True])
def test_clean_says_when_the_watermark_decoder_is_missing(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch, installed: bool) -> None:
    monkeypatch.setattr(clean_image.detect, "HAS_IMWATERMARK", installed)
    path = tmp_path / "a.png"
    Image.new("RGB", (8, 8)).save(path)
    monkeypatch.setattr(sys, "argv", ["tracewipe-clean", str(path)])
    assert clean_image.main() == 0
    out = capsys.readouterr().out
    assert (clean_image.detect.NO_DECODER_NOTE in out) != installed


def test_clean_png_output(tmp_path: Path,
                          monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    out = tmp_path / "out" / "photo.png"
    out.parent.mkdir()
    code = run(clean_image.main,
               [str(src), "-o", str(out), "--format", "png"], monkeypatch)
    assert code == 0
    with Image.open(out) as img:
        assert img.format == "PNG"
        assert not img.getexif()


def test_clean_lists_container_items_it_removed(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    info = PngInfo()
    info.add_text("PrivateOwner", "Jane Doe")
    src = tmp_path / "owner.png"
    Image.new("RGB", (8, 8), "red").save(src, "PNG", pnginfo=info)
    run(clean_image.main, [str(src)], monkeypatch)
    out = capsys.readouterr().out
    assert "Removed (0)" not in out
    assert "Container: PNG chunk 'tEXt'" in out


@pytest.mark.parametrize("extra", [["--quality", "0"], ["-o", "{src}"]])
def test_clean_rejects_bad_arguments(tmp_path: Path, extra: list[str],
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    args = [str(src), *(a.replace("{src}", str(src)) for a in extra)]
    assert run(clean_image.main, args, monkeypatch) == 2
    assert src.read_bytes() == jpeg_with_exif()


def test_clean_rejects_non_image(tmp_path: Path,
                                 capsys: pytest.CaptureFixture[str],
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "notes.txt"
    src.write_text("hello", encoding="utf-8")
    assert run(clean_image.main, [str(src)], monkeypatch) == 2
    assert "tracewipe-scan --clean" in capsys.readouterr().err


def test_detect_non_image_names_scan(tmp_path: Path,
                                     capsys: pytest.CaptureFixture[str],
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "notes.txt"
    src.write_text("hello", encoding="utf-8")
    code = run(detect.main, [str(src), "--no-tools"], monkeypatch)
    out = capsys.readouterr().out
    assert code == 2
    assert "tracewipe-scan" in out
    assert "BytesIO" not in out


@pytest.mark.parametrize("main, prog", [
    (detect.main, "tracewipe-detect"),
    (clean_image.main, "tracewipe-clean"),
    (scan.main, "tracewipe-scan"),
    (webui.main, "tracewipe-web"),
])
def test_version_option(main: Callable[[], int], prog: str,
                        capsys: pytest.CaptureFixture[str],
                        monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run(main, ["--version"], monkeypatch)
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"{prog} {__version__}\n"


def test_clean_rejects_bad_repo(tmp_path: Path,
                                capsys: pytest.CaptureFixture[str],
                                monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    code = run(clean_image.main, [str(src), "--repo", str(tmp_path / "x")],
               monkeypatch)
    assert code == 2
    assert "image_meta.py" in capsys.readouterr().err


def use_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    repo, _ = detect.load_repo(None)

    def call(self: worker.Worker, action: str, temp: Path,
             **details: Any) -> dict[str, Any]:
        return worker_main.answer(repo, {"action": action, "temp": str(temp),
                                         **details})

    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setattr(worker.Worker, "call", call)


def test_clean_keeps_rebuild_when_repo_fails(tmp_path: Path) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    out = tmp_path / "photo.clean.jpg"
    repo = SimpleNamespace(clean_image=broken)
    notes = clean_image.clean(src, out, "jpeg", 90, repo)
    assert any("failed (boom)" in n for n in notes)
    with Image.open(out) as img:
        assert not img.getexif()


def test_clean_never_scores_synthid(tmp_path: Path,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    repo, _ = detect.load_repo(None)
    sent: list[object] = []
    scorer = repo.run_synthid_score
    monkeypatch.setenv("WATERMARKS_SYNTHID_SCORER_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(repo, "_synthid_score_http",
                        lambda *args, **kwargs: sent.append(args))
    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    clean_image.clean(src, tmp_path / "out.jpg", "jpeg", 90, repo)
    assert sent == []
    assert repo.run_synthid_score is scorer


def test_clean_creates_missing_output_folder(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    out = tmp_path / "a" / "b" / "photo.png"
    code = run(clean_image.main,
               [str(src), "-o", str(out), "--format", "png"], monkeypatch)
    assert code == 0
    assert out.is_file()
    assert not list(out.parent.glob(".tracewipe-*"))


def test_clean_unusable_output_folder_exits_2(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    blocker = tmp_path / "blocker"
    blocker.write_bytes(b"KEEP_ME")
    code = run(clean_image.main, [str(src), "-o", str(blocker / "out.jpg")],
               monkeypatch)
    assert code == 2
    assert "cannot write to" in capsys.readouterr().err
    assert blocker.read_bytes() == b"KEEP_ME"


def test_detect_undecodable_image_exits_2(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"\xff\xd8\xff\xe0garbage")
    assert run(detect.main, [str(bad), "--no-tools"], monkeypatch) == 2


def test_detect_any_missing_input_exits_2(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = tmp_path / "good.jpg"
    good.write_bytes(jpeg_with_exif())
    args = [str(good), str(tmp_path / "missing.jpg"), "--no-tools"]
    assert run(detect.main, args, monkeypatch) == 2


def test_clean_never_overwrites_default_output(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "p.jpg"
    src.write_bytes(jpeg_with_exif())
    existing = tmp_path / "p.clean.jpg"
    existing.write_bytes(b"KEEP_ME")
    assert run(clean_image.main, [str(src)], monkeypatch) == 0
    assert existing.read_bytes() == b"KEEP_ME"
    assert (tmp_path / "p.clean-1.jpg").is_file()
    assert not list(tmp_path.glob(".tracewipe-*"))


def test_clean_refuses_existing_explicit_output(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "p.jpg"
    src.write_bytes(jpeg_with_exif())
    target = tmp_path / "chosen.jpg"
    target.write_bytes(b"KEEP_ME")
    code = run(clean_image.main, [str(src), "-o", str(target)], monkeypatch)
    assert code == 2
    assert target.read_bytes() == b"KEEP_ME"
    assert not list(tmp_path.glob(".tracewipe-*"))


def test_detect_sees_segments_between_scans(tmp_path: Path) -> None:
    data = jpeg_with_exif(progressive=True)
    parts, _ = containers.parse_jpeg(data)
    scan = [start for marker, start, _ in parts if marker == 0xDA][1]
    segment = b"\xff\xef\x00\x06HIDE"
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(data[:scan] + segment + data[scan:])
    report = detect.analyse(photo, None, None, False)
    assert any("APP15" in flag for flag in report["privacy_flags"])


def test_xmp_variants_are_all_read(tmp_path: Path) -> None:
    packets = (b"<x:xmpmeta><rdf:RDF xmpMM:DocumentID='uuid:one'/>"
               b"</x:xmpmeta><x:xmpmeta><xmp:CreatorTool a=\"b\">Z_TOOL"
               b"</xmp:CreatorTool></x:xmpmeta>"
               b"<rdf:RDF xmpMM:InstanceID=\"uuid:two\"></rdf:RDF>")
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(jpeg_with_exif())
    with Image.open(photo) as img:
        meta: dict[str, object] = {}
        flags: list[str] = []
        detect._xmp_section(img, packets, meta, flags)
    joined = " | ".join(flags)
    for needle in ("uuid:one", "Z_TOOL", "uuid:two"):
        assert needle in joined


MIDJOURNEY_XMP = (
    b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description '
    b'xmlns:iptcExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/" '
    b'iptcExt:DigImageGUID="b983e36a-7c9e-4d4f-8dc8-2287a6cb7bad" '
    b'iptcExt:DigitalSourceType="http://cv.iptc.org/newscodes/'
    b'digitalsourcetype/trainedAlgorithmicMedia"/></rdf:RDF></x:xmpmeta>')


def test_xmp_image_guid_is_named(tmp_path: Path) -> None:
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(jpeg_with_exif())
    with Image.open(photo) as img:
        meta: dict[str, object] = {}
        flags: list[str] = []
        detect._xmp_section(img, MIDJOURNEY_XMP, meta, flags)
    assert any("DigImageGUID" in f
               and "b983e36a-7c9e-4d4f-8dc8-2287a6cb7bad" in f
               for f in flags)


SD_NEXT_TEXT = ("ghost in a teacup, macro photography\nNegative prompt: \n"
                "Steps: 6, Size: 1024x1536, Sampler: UniPC FlowMatch, "
                "Seed: 20261104, App: SD.Next, Model: MOSS-Image")


def jpeg_with_exif_text(tag: int, raw: bytes) -> bytes:
    exif = Image.Exif()
    if tag == 0x9286:
        exif.get_ifd(0x8769)[tag] = raw
    else:
        exif[tag] = raw
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, "JPEG", exif=exif.tobytes())
    return buf.getvalue()


@pytest.mark.parametrize("tag, raw", [
    (0x9286, b"UNICODE\x00" + SD_NEXT_TEXT.encode("utf-16-be")),
    (0x9286, b"UNICODE\x00" + SD_NEXT_TEXT.encode("utf-16-le")),
    (0x9286, b"ASCII\x00\x00\x00" + SD_NEXT_TEXT.encode("ascii")),
    (0x9C9C, SD_NEXT_TEXT.encode("utf-16-le") + b"\x00\x00"),
    (0x9286, b"UNICODE\x00\xfe\xff" + SD_NEXT_TEXT.encode("utf-16-be")),
    (0x9286, b"UNICODE\x00" + SD_NEXT_TEXT.encode("utf-16")),
    (0x9286, b"UNICODE\x00" + ("漢字 " + SD_NEXT_TEXT)
     .encode("utf-16-be")),
], ids=["unicode-be", "unicode-le", "ascii", "xp-comment", "bom-be",
        "bom-native", "cjk-first-be"])
def test_ai_settings_in_exif_text_are_recognised(
        tmp_path: Path, tag: int, raw: bytes) -> None:
    photo = tmp_path / "gen.jpg"
    photo.write_bytes(jpeg_with_exif_text(tag, raw))
    report = detect.analyse(photo, None, None, False)
    assert report["verdict"]["ai_provenance_marks"] is True
    assert report["ai_hints"]
    assert "Steps: 6" in json.dumps(report["metadata"]["exif"])


def test_plain_user_comment_is_not_an_ai_mark(tmp_path: Path) -> None:
    photo = tmp_path / "plain.jpg"
    photo.write_bytes(jpeg_with_exif_text(
        0x9286, b"UNICODE\x00" + ("Holiday at the lake, " * 8)
        .encode("utf-16-be")))
    report = detect.analyse(photo, None, None, False)
    assert report["ai_hints"] == []
    comment = [f for f in report["privacy_flags"] if "user comment" in f]
    assert comment and "Holiday at the lake" in comment[0]
    assert len(comment[0]) < 200


def test_user_comment_without_character_code_is_reported(
        tmp_path: Path) -> None:
    photo = tmp_path / "short.jpg"
    photo.write_bytes(jpeg_with_exif_text(0x9286, b"Alice"))
    flags = detect.analyse(photo, None, None, False)["privacy_flags"]
    assert any("user comment" in f and "Alice" in f for f in flags)


@pytest.mark.parametrize("error", [EOFError, SyntaxError])
def test_clean_reports_decoder_errors_as_unreadable(
        tmp_path: Path, error: type[Exception],
        monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> list[str]:
        raise error("failed to decode next frame")

    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    use_this_process(monkeypatch)
    monkeypatch.setattr(clean_image, "clean", fail)
    assert run(clean_image.main, [str(src)], monkeypatch) == 2


def test_clean_reports_failed_decoder_check(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.png"
    Image.new("RGB", (16, 16)).save(src)
    monkeypatch.setattr(detect, "_invisible_watermark",
                        lambda *_: "error: decoder crashed")
    use_this_process(monkeypatch)
    code = run(clean_image.main, [str(src)], monkeypatch)
    out = capsys.readouterr().out
    assert code == 1
    assert "Not checked:" in out
    assert "Stable Diffusion watermark check failed (decoder crashed)" in out
