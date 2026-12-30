import io
import json
import os
import sys
import struct
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from PIL.TiffImagePlugin import IFDRational
from tracewipe import (__version__, clean_image, containers, detect, scan,
                       webui, worker, worker_main)
from samples import (ai_c2pa_jpeg, ai_sample, broken_c2pa_stores, c2pa_store,
                     image_with_c2pa_field, jpeg_with_exif,
                     jpeg_with_gps, jpeg_with_segment, jpeg_with_split_c2pa,
                     jpeg_with_xmp, tiff_with_c2pa_on_last_page)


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
    assert code == 2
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


def test_clean_never_replaces_its_input(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.jpg"
    src.write_bytes(jpeg_with_exif())
    args = [str(src), "-o", str(src)]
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


@pytest.fixture
def read_only(tmp_path: Path) -> Iterator[Path]:
    folder = tmp_path / "denied"
    folder.mkdir()
    if os.name == "nt":
        rule = ["icacls", str(folder), "/deny", "*S-1-1-0:(WD,AD)"]
        subprocess.run(rule, check=True, capture_output=True)
    else:
        folder.chmod(0o555)
    yield folder
    if os.name == "nt":
        rule = ["icacls", str(folder), "/remove:d", "*S-1-1-0"]
        subprocess.run(rule, check=True, capture_output=True)
    else:
        folder.chmod(0o755)


@pytest.mark.skipif(os.name != "nt" and os.geteuid() == 0,
                    reason="root can write to every folder")
@pytest.mark.parametrize("command", [
    ["clean_image", "photo.jpg", "-o", "denied/out.jpg"],
    ["scan", "photo.jpg", "--clean", "-o", "denied"]])
def test_folder_without_write_permission_exits_2(
        command: list[str], read_only: Path) -> None:
    folder = read_only.parent
    (folder / "photo.jpg").write_bytes(jpeg_with_exif())
    name, *args = command
    done = subprocess.run([sys.executable, "-m", f"tracewipe.{name}", *args],
                          cwd=folder, capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 2
    assert done.stderr.startswith("error: ")
    assert list(read_only.iterdir()) == []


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


def exif_flags(folder: Path, data: bytes) -> dict[str, Any]:
    photo = folder / "a.jpg"
    photo.write_bytes(data)
    return detect.analyse(photo, None, None, False)


@pytest.mark.parametrize("tag, raw, shown", [
    (0x9C9B, "Anna Smith".encode("utf-16-le") + b"\x00\x00",
     "EXIF title (Windows): Anna Smith"),
    (0x9C9E, "Anna".encode("utf-16-le"), "EXIF keywords (Windows): Anna"),
    (0x9C9F, "Clinic".encode("utf-16-le"), "EXIF subject (Windows): Clinic"),
    (0x010D, "C:\\Users\\anna\\a.jpg",
     "EXIF DocumentName: C:\\Users\\anna\\a.jpg"),
    (0xC614, "Anna phone", "EXIF UniqueCameraModel: Anna phone")])
def test_every_exif_text_is_identifying_metadata(
        tmp_path: Path, tag: int, raw: Any, shown: str) -> None:
    report = exif_flags(tmp_path, jpeg_with_exif_text(tag, raw))
    assert report["privacy_flags"] == [shown]
    assert report["verdict"]["identifying_metadata"] is True


def test_exif_without_text_is_not_identifying(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif.update({0x0112: 1, 0x011A: 72.0, 0x011B: 72.0, 0x0128: 2})
    exif.get_ifd(0x8769).update({0x9000: b"0232", 0xA001: 1, 0xA002: 16})
    buf = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buf, "JPEG", exif=exif.tobytes())
    assert exif_flags(tmp_path, buf.getvalue())["privacy_flags"] == []


@pytest.mark.parametrize("gps, found", [
    ({29: "2026:01:02"}, True), ({0: b"\x02\x03\x00\x00"}, False)])
def test_gps_data_without_a_position_is_reported(
        tmp_path: Path, gps: dict[int, Any], found: bool) -> None:
    exif = Image.Exif()
    exif.get_ifd(0x8825).update(gps)
    buf = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buf, "JPEG", exif=exif.tobytes())
    flags = exif_flags(tmp_path, buf.getvalue())["privacy_flags"]
    assert flags == (["EXIF GPS data without a readable position"]
                     if found else [])


def test_damaged_gps_data_is_reported(tmp_path: Path) -> None:
    data = bytearray(jpeg_with_gps())
    entry = data.index(b"\x88\x25" if b"MM\x00*" in data else b"\x25\x88")
    data[entry + 8:entry + 12] = b"\x7f\x7f\x7f\x7f"
    assert exif_flags(tmp_path, bytes(data))["privacy_flags"] == [
        "EXIF GPS data without a readable position"]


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


def test_detect_reports_failed_decoder_check_as_incomplete(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.png"
    Image.new("RGB", (16, 16)).save(src)
    monkeypatch.setattr(detect, "_invisible_watermark",
                        lambda *_: "error: decoder crashed")
    use_this_process(monkeypatch)
    assert run(detect.main, [str(src)], monkeypatch) == 2
    out = capsys.readouterr().out
    assert "AI or provenance marks: not fully checked" in out
    assert "not checked: Stable Diffusion watermark check failed" in out


def test_clean_reports_unknown_output_structure_as_not_checked(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "photo.png"
    Image.new("RGB", (16, 16)).save(src)
    monkeypatch.setattr(containers, "residuals", lambda _: None)
    use_this_process(monkeypatch)
    assert run(clean_image.main, [str(src)], monkeypatch) == 1
    present, _, unchecked = capsys.readouterr().out.partition("Not checked:")
    assert "could not be verified" not in present
    assert "could not be verified" in unchecked


def probed(monkeypatch: pytest.MonkeyPatch, tools: dict[str, Any]) -> Any:
    repo = detect.load_repo(None)[0]
    monkeypatch.setattr(repo, "run_optional_tools", lambda *_, **__: tools)
    return repo


@pytest.mark.parametrize("fmt, unchecked", [("PNG", 1), ("BMP", 0)])
def test_c2patool_without_an_answer_is_reported(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: str,
        unchecked: int) -> None:
    repo = probed(monkeypatch, {"c2patool": {
        "available": True, "ok": False, "error": "exit 9"}})
    src = tmp_path / "photo"
    Image.new("RGB", (16, 16)).save(src, fmt)
    report = detect.analyse(src, repo, None, False)
    found = detect.unchecked_layers(report)
    assert len(found) == unchecked
    assert all("c2patool" in u and "exit 9" in u for u in found)


def marks(tmp_path: Path, data: bytes) -> tuple[bool, dict[str, Any]]:
    src = tmp_path / "image"
    src.write_bytes(data)
    report = detect.analyse(src, detect.load_repo(None)[0], None, False)
    return report["verdict"]["ai_provenance_marks"], report


def test_other_app11_data_is_not_a_c2pa_manifest(tmp_path: Path) -> None:
    found, report = marks(tmp_path, jpeg_with_segment(
        0xEB, b"HDR_RI ver=11\x00" + bytes(40)))
    assert not found
    assert report["provenance"]["has_c2pa"] is False
    assert not any("C2PA" in f["finding"]
                   for f in report["provenance"]["findings"])
    assert any("APP11" in f for f in report["privacy_flags"])
    assert marks(tmp_path, ai_c2pa_jpeg())[0]


def test_stray_bytes_are_not_a_c2pa_manifest(tmp_path: Path) -> None:
    data = jpeg_with_exif()
    assert not marks(tmp_path, data + b"..cAi:..")[0]
    for extra in (c2pa_store(), b"contentauth"):
        found, report = marks(tmp_path, data + extra)
        assert not found
        assert report["provenance"]["has_c2pa"] is False
        assert any("appended" in f for f in report["privacy_flags"])


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "TIFF", "GIF"])
def test_c2pa_manifest_needs_a_valid_store_in_its_field(
        tmp_path: Path, fmt: str) -> None:
    found, report = marks(tmp_path, image_with_c2pa_field(fmt, c2pa_store()))
    assert found
    assert report["provenance"]["has_c2pa"] is True
    fake = b"c2pa contentauth " + bytes(40)
    found, report = marks(tmp_path, image_with_c2pa_field(fmt, fake))
    assert not found
    assert report["provenance"]["has_c2pa"] is False
    assert (report["provenance"]["findings"] or report["privacy_flags"])
    assert not any(f["confidence"] == "confirmed"
                   for f in report["provenance"]["findings"])


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "TIFF", "GIF"])
@pytest.mark.parametrize("store", broken_c2pa_stores(), ids=[
    "header only", "cut off", "empty", "cut manifest", "stray bytes",
    "no manifest"])
def test_incomplete_c2pa_store_is_not_a_manifest(
        tmp_path: Path, fmt: str, store: bytes) -> None:
    report = marks(tmp_path, image_with_c2pa_field(fmt, store))[1]
    assert report["provenance"]["has_c2pa"] is False
    assert report["provenance"]["findings"] or report["privacy_flags"]


def test_split_jpeg_c2pa_store_is_joined(tmp_path: Path) -> None:
    data = jpeg_with_split_c2pa(c2pa_store(), 100)
    assert data.count(b"\xff\xeb") > 2
    assert marks(tmp_path, data)[1]["provenance"]["has_c2pa"] is True
    last = data.rindex(b"\xff\xeb")
    end = last + 2 + int.from_bytes(data[last + 2:last + 4], "big")
    report = marks(tmp_path, data[:last] + data[end:])[1]
    assert report["provenance"]["has_c2pa"] is False


def test_c2pa_store_on_the_last_tiff_page_is_found(tmp_path: Path) -> None:
    found, report = marks(tmp_path,
                          tiff_with_c2pa_on_last_page(c2pa_store()))
    assert found
    assert report["image"]["frames"] == 3
    assert report["provenance"]["has_c2pa"] is True


def test_c2pa_chunk_outside_the_webp_image_is_not_a_manifest(
        tmp_path: Path) -> None:
    store = c2pa_store()
    data = image_with_c2pa_field("WEBP", store)
    size = struct.pack("<I", len(data) - 8 - len(store) - 8
                       - (len(store) & 1))
    found, report = marks(tmp_path, data[:4] + size + data[8:])
    assert not found
    assert report["provenance"]["has_c2pa"] is False
    assert report["provenance"]["findings"]


def test_large_gif_c2pa_field_is_read_quickly() -> None:
    store = bytes(8_000_000)
    data = image_with_c2pa_field("GIF", store)
    start = time.perf_counter()
    assert containers.gif_c2pa(data) == store
    assert time.perf_counter() - start < 10


@pytest.mark.parametrize("marker", [0xFE, 0xE1, 0xEB])
def test_c2pa_store_in_another_place_is_not_a_manifest(
        tmp_path: Path, marker: int) -> None:
    found, report = marks(tmp_path, jpeg_with_segment(
        marker, b"note " + c2pa_store()[:60]))
    assert not found
    assert report["provenance"]["has_c2pa"] is False


def test_c2patool_can_report_a_manifest(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = probed(monkeypatch, {"c2patool": {
        "available": True, "ok": True, "has_manifest": True}})
    src = tmp_path / "photo.png"
    Image.new("RGB", (16, 16)).save(src)
    report = detect.analyse(src, repo, None, False)
    assert report["provenance"]["has_c2pa"] is True
    assert report["verdict"]["ai_provenance_marks"] is True


@pytest.mark.parametrize("tag, text, expected", [
    (0x013B, "Gemini Rossi", False),
    (0x013B, "Kendall Evans", False),
    (0x010E, "Magnetic flux experiment", False),
    (0x010E, "Una imagen de la playa", False),
    (0x010E, "Claude Monet garden", False),
    (0x010E, "Jumbo jet over Cairo", False),
    (0x010E, "Mexcai: a portrait", False),
    (0x0131, "Generated by AI", True),
    (0x0131, "Generated by ScanTool 2", False),
    (0x0131, "Adobe Firefly", True),
    (0x0131, "Claude", True),
    (0x010E, "Created with Gemini", True),
    (0x010E, "Midjourney", True),
    (0x010E, "DALL\u00b7E 3", True)])
@pytest.mark.parametrize("fmt", ["JPEG", "WEBP", "TIFF"])
def test_ordinary_words_are_not_ai_marks(tmp_path: Path, fmt: str, tag: int,
                                         text: str, expected: bool) -> None:
    exif = Image.Exif()
    exif[tag] = text.encode("utf-8")
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, fmt, exif=exif)
    assert marks(tmp_path, buf.getvalue())[0] is expected


@pytest.mark.parametrize("key, text, expected", [
    ("Title", "Gemini at night", False), ("Comment", "Claude", False),
    ("Software", "Gemini", True), ("Comment", "Made by OpenAI", True),
    ("Title", "My talk about c2pa", False),
    ("prompt", "Please enter your email address", False),
    ("prompt", "a cat on a sofa, cinematic", False),
    ("workflow", "Scan, crop, send to Bob", False),
    ("parameters", "f/2.8, ISO 100", False),
    ("dream", "I had a dream", False), ("comfy", "chair", False),
    ("prompt", '{"3": {"class_type": "KSampler", "inputs": {}}}', True),
    ("workflow", '{"last_node_id": 9, "nodes": []}', True),
    ("parameters", "a cat\nSteps: 20, Sampler: Euler, CFG scale: 7", True),
    ("parameters", "cat " * 900 + "\nSteps: 20, Sampler: Euler", True),
    ("generation_data", '{"prompt": "cat", "cfgScale": 7}', True),
    ("dream", '"a cat" -s 50 -S 42 -W 512 -H 512 -C 7.5 -A k_lms', True),
    ("sd-metadata", "{}", True), ("negative_prompt", "blurry", True)])
def test_png_text_names_a_generator_only_in_its_field(
        tmp_path: Path, key: str, text: str, expected: bool) -> None:
    info = PngInfo()
    info.add_text(key, text)
    buf = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buf, "PNG", pnginfo=info)
    assert marks(tmp_path, buf.getvalue())[0] is expected


@pytest.mark.parametrize("score, expected", [
    ({"is_watermarked": False, "confidence": 0.9}, False),
    ({"is_watermarked": True, "confidence": 0.1}, True),
    ({"is_watermarked": True}, True),
    ({"confidence": 0.9}, True), ({"confidence": 0.1}, False)])
def test_synthid_result_is_read_one_way(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        score: dict[str, Any], expected: bool) -> None:
    repo = detect.load_repo(None)[0]
    monkeypatch.setattr(repo, "run_synthid_score",
                        lambda *_, **__: {"available": True, **score})
    src = tmp_path / "photo.png"
    Image.new("RGB", (16, 16)).save(src)
    report = detect.analyse(src, repo, "scorer", False)
    assert report["verdict"]["ai_provenance_marks"] is expected
    assert report["provenance"]["synthid"]["is_watermarked"] is expected
    assert expected == any("SynthID" in f["finding"]
                           for f in report["provenance"]["findings"])


def test_metadata_on_a_later_tiff_page_is_found(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[0x013B] = "Jane Doe"
    exif[0x0131] = "Gemini"
    second = Image.new("RGB", (16, 16), "blue")
    second.encoderinfo = {"exif": exif}
    buf = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buf, "TIFF", save_all=True,
                                    append_images=[second])
    found, report = marks(tmp_path, buf.getvalue())
    assert found
    assert ("EXIF artist / author: Jane Doe (page 2)"
            in report["privacy_flags"])


@pytest.mark.parametrize("answer", [
    None, {}, {"available": False, "error": "crashed"}, {"available": True},
    {"available": "yes", "is_watermarked": True},
    {"available": True, "is_watermarked": "false", "confidence": 0.1},
    {"available": True, "is_watermarked": 1},
    {"available": True, "is_watermarked": True, "confidence": "0.9"},
    {"available": True, "confidence": True},
    {"available": True, "confidence": 7.5},
    {"available": True, "confidence": -0.1},
    {"available": True, "confidence": float("nan")}])
@pytest.mark.parametrize("as_json", [False, True])
def test_synthid_without_a_usable_answer_is_not_checked(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], answer: dict[str, Any] | None,
        as_json: bool) -> None:
    repo = detect.load_repo(None)[0]
    monkeypatch.setattr(repo, "run_synthid_score", lambda *_, **__: answer)
    use_this_process(monkeypatch)
    src = tmp_path / "photo.png"
    Image.new("RGB", (16, 16)).save(src)
    args = [str(src), "--synthid-dir", "scorer", "--no-tools"]
    assert run(detect.main, args + ["--json"] * as_json, monkeypatch) == 2
    out = capsys.readouterr().out
    if as_json:
        report = json.loads(out)
        assert report["verdict"]["ai_provenance_marks"] is False
        assert report["provenance"]["synthid"]["available"] is False
        assert report["provenance"]["synthid"]["error"]
    else:
        assert "AI or provenance marks: not fully checked" in out
        assert "not checked: SynthID" in out


def test_synthid_decision_without_a_score_is_shown(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    repo = detect.load_repo(None)[0]
    monkeypatch.setattr(
        repo, "run_synthid_score", lambda *_, **__: {
            "available": True, "is_watermarked": True, "confidence": None})
    use_this_process(monkeypatch)
    src = tmp_path / "photo.png"
    Image.new("RGB", (16, 16)).save(src)
    args = [str(src), "--synthid-dir", "scorer", "--no-tools"]
    assert run(detect.main, args, monkeypatch) == 1
    assert "SynthID watermarked: True" in capsys.readouterr().out


@pytest.mark.parametrize("attributes, finding", [
    ('exif:GPSLatitude="48,51.5N" exif:GPSLongitude="2,17.6E"',
     "XMP GPS location: 48,51.5N 2,17.6E"),
    ('exif:GPSLatitude="48,51.5N"', "XMP GPS location: 48,51.5N"),
    ('dc:creator="Jane Doe"', "XMP creator: Jane Doe"),
    ('dc:rights="(c) Jane"', "XMP copyright: (c) Jane"),
    ('photoshop:Credit="Jane"', "XMP credit: Jane"),
    ('photoshop:Source="Jane"', "XMP source: Jane"),
    ('aux:OwnerName="Jane"', "XMP owner: Jane"),
    ('xmpRights:Owner="Jane"', "XMP owner: Jane"),
    ('aux:SerialNumber="0042"', "XMP camera serial number: 0042"),
    ('exifEX:BodySerialNumber="42"', "XMP camera serial number: 42"),
    ('aux:LensSerialNumber="7"', "XMP lens serial number: 7")])
def test_identifying_xmp_fields_are_reported(
        tmp_path: Path, attributes: str, finding: str) -> None:
    found, report = marks(tmp_path, jpeg_with_xmp(attributes))
    assert finding in report["privacy_flags"]
    assert report["verdict"]["identifying_metadata"] is True
    assert not found


SOURCE_TYPE = "http://cv.iptc.org/newscodes/digitalsourcetype/"


@pytest.mark.parametrize("attributes, expected", [
    (f'e:DigitalSourceType="{SOURCE_TYPE}digitalCapture"', False),
    (f'e:DigitalSourceType="{SOURCE_TYPE}trainedAlgorithmicMedia"', True),
    ('photoshop:Credit="Made with Google AI"', True),
    ('photoshop:Credit="Edited with Google AI"', True),
    ('photoshop:Credit="Google AI team"', False),
    ('tiff:Software="OpenAI image model"', True),
    ('tiff:Software="Adobe Photoshop 26.1"', False),
    (f'dc:description="{"A calm sea. " * 20}Generated by OpenAI"', True),
    (f'dc:description="{"A calm sea. " * 20}Talk by OpenAI"', False),
    ('e:AISystemUsed="PictureBot"', True),
    ('e:AIPromptInformation="a cat"', True),
    ('e:AISystemUsed=""', False)])
def test_xmp_ai_statements_are_judged_by_their_value(
        tmp_path: Path, attributes: str, expected: bool) -> None:
    assert marks(tmp_path, jpeg_with_xmp(attributes))[0] is expected


def test_iptc_credit_can_name_an_ai_source() -> None:
    meta = {"iptc": {"Credit": "Made with Google AI"}}
    assert detect.ai_hints(meta) == [
        "IPTC names an AI generator/source: 'Made with Google AI'"]


def test_json_lists_checks_that_did_not_finish(tmp_path: Path) -> None:
    src = tmp_path / "a.jpg"
    src.write_bytes(jpeg_with_exif())
    report = detect.analyse(src, None, None, False)
    assert report["unchecked"] == detect.unchecked_layers(report) != []
    report = detect.analyse(src, detect.load_repo(None)[0], None, False)
    assert report["unchecked"] == []


@pytest.mark.parametrize("main", [clean_image.main, scan.main])
def test_help_says_that_credit_is_removed(
        main: Callable[[], int], capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit):
        run(main, ["--help"], monkeypatch)
    text = " ".join(capsys.readouterr().out.split())
    assert ("also removes author, copyright, C2PA and AI provenance "
            "information") in text


@pytest.mark.parametrize("module", ["detect", "clean_image", "scan"])
def test_large_image_gives_no_python_warning(tmp_path: Path,
                                             module: str) -> None:
    src = tmp_path / "large.png"
    Image.new("1", (15000, 10000)).save(src)
    done = subprocess.run(
        [sys.executable, "-m", f"tracewipe.{module}", str(src)],
        capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 2
    assert "too large" in done.stdout + done.stderr
    assert "Warning" not in done.stderr


@pytest.mark.parametrize("attributes, finding", [
    ('dc:description="Anna at 12 Main St"',
     "XMP description: Anna at 12 Main St"),
    ('dc:title="Anna"', "XMP title: Anna"),
    ('photoshop:Headline="Anna"', "XMP headline: Anna"),
    ('photoshop:City="Oslo"', "XMP metadata present")])
def test_other_xmp_is_not_reported_as_none(
        tmp_path: Path, attributes: str, finding: str) -> None:
    report = marks(tmp_path, jpeg_with_xmp(attributes))[1]
    assert any(f.startswith(finding) for f in report["privacy_flags"])
    assert report["verdict"]["identifying_metadata"] is True


def test_every_png_text_chunk_is_reported(tmp_path: Path) -> None:
    info = PngInfo()
    info.add_text("Title", "Anna at 12 Main St")
    out = io.BytesIO()
    Image.new("L", (8, 8)).save(out, "PNG", pnginfo=info)
    report = marks(tmp_path, out.getvalue())[1]
    assert "text chunk 'Title': Anna at 12 Main St" in report["privacy_flags"]


def test_there_is_no_hidden_data_guess(tmp_path: Path) -> None:
    pixels = marks(tmp_path, jpeg_with_exif())[1]["pixels"]
    assert "lsb" not in pixels and "lsb_note" not in pixels

def test_camera_c2pa_record_is_not_ai(tmp_path: Path) -> None:
    source = "http://cv.iptc.org/newscodes/digitalsourcetype/digitalCapture"
    found, report = marks(tmp_path, ai_c2pa_jpeg(source))
    assert found
    assert report["provenance"]["has_c2pa"] is True
    assert report["provenance"]["has_ai_metadata"] is False
    report = marks(tmp_path, ai_c2pa_jpeg())[1]
    assert report["provenance"]["has_ai_metadata"] is True


@pytest.mark.parametrize("tag, text", [
    (0x0110, 'prompt:{"3":{"inputs":{"seed":1},"class_type":"KSampler"}}'),
    (0x010F, 'workflow:{"id":"a","nodes":[]}')])
def test_comfyui_webp_is_an_ai_mark(tmp_path: Path, tag: int,
                                    text: str) -> None:
    exif = Image.Exif()
    exif[tag] = text
    buf = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buf, "WEBP", exif=exif)
    assert marks(tmp_path, buf.getvalue())[0]


def test_json_has_no_invalid_numbers(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    unknown = IFDRational(0, 0)
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0xA432] = (IFDRational(24), unknown)
    exif.get_ifd(0x8825)[1] = "N"
    exif.get_ifd(0x8825)[2] = (unknown, unknown, unknown)
    exif.get_ifd(0x8825)[3] = "E"
    exif.get_ifd(0x8825)[4] = (unknown, unknown, unknown)
    src = tmp_path / "lens.jpg"
    Image.new("RGB", (16, 16)).save(src, exif=exif)
    run(detect.main, [str(src), "--json"], monkeypatch)


    def refuse(value: str) -> None:
        raise AssertionError(value)

    report = json.loads(capsys.readouterr().out, parse_constant=refuse)
    assert report["metadata"]["exif"]["LensSpecification"] == [24.0, None]
    assert not any("nan" in flag for flag in report["privacy_flags"])



CAPTION = ("<dc:description><rdf:Alt><rdf:li xml:lang='x-default'>{}"
           "</rdf:li></rdf:Alt></dc:description>")


@pytest.mark.parametrize("text, expected", [
    ("Sam Altman, chief executive of OpenAI, in Paris", False),
    ("Hand painted, not Midjourney", False),
    ("Slide about SynthID at a conference", False),
    ("Made with Midjourney", True), ("Generated by OpenAI", True),
    ("a cat, Steps: 20, Sampler: Euler", True)])
@pytest.mark.parametrize("where", ["XMP", "EXIF", "PNG"])
def test_captions_need_more_than_a_name(tmp_path: Path, where: str,
                                        text: str, expected: bool) -> None:
    info, exif = PngInfo(), Image.Exif()
    if where == "XMP":
        info.add_itxt("XML:com.adobe.xmp", (
            '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf='
            '"http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            '<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/">'
            + CAPTION.format(text)
            + "</rdf:Description></rdf:RDF></x:xmpmeta>"))
    elif where == "EXIF":
        exif[0x010E] = text
    else:
        info.add_text("Description", text)
    buf = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buf, "PNG", pnginfo=info, exif=exif)
    found, report = marks(tmp_path, buf.getvalue())
    assert found is expected
    assert report["provenance"]["has_ai_metadata"] is expected


@pytest.mark.parametrize("text, expected", [
    ("Sam Altman, chief executive of OpenAI, in Paris", False),
    ("Artists sue Midjourney over training data", False),
    ("Generated by OpenAI", True)])
@pytest.mark.parametrize("record", [105, 120])
def test_iptc_captions_need_more_than_a_name(
        tmp_path: Path, record: int, text: str, expected: bool) -> None:
    body = b"\x1c\x02" + bytes([record, 0, len(text)]) + text.encode()
    segment = (b"Photoshop 3.0\x008BIM\x04\x04\x00\x00"
               + len(body).to_bytes(4, "big") + body
               + bytes(len(body) % 2))
    found, report = marks(tmp_path, jpeg_with_segment(0xED, segment))
    assert found is expected
    assert report["provenance"]["has_ai_metadata"] is expected


@pytest.mark.parametrize("key, text, expected", [
    ("Software", "Lumapix FotoFusion", False),
    ("Creator", "Isora Tanaka", False), ("Software", "Luma", True),
    ("Software", "Veo3", True), ("Creator", "Sora 2", True),
    ("Software", "RunwayML", True), ("Software", "GPT-4o", True)])
def test_product_names_are_whole_words(tmp_path: Path, key: str, text: str,
                                       expected: bool) -> None:
    info = PngInfo()
    info.add_text(key, text)
    buf = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buf, "PNG", pnginfo=info)
    assert marks(tmp_path, buf.getvalue())[0] is expected


def test_composite_synthetic_is_ai(tmp_path: Path) -> None:
    found, report = marks(tmp_path, jpeg_with_xmp(
        f'e:DigitalSourceType="{SOURCE_TYPE}compositeSynthetic"'))
    assert found and report["provenance"]["has_ai_metadata"] is True


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "TIFF"])
@pytest.mark.parametrize("source, expected", [
    ("trainedAlgorithmicMedia", True), ("compositeSynthetic", True),
    ("digitalCapture", False)])
def test_c2pa_names_ai_in_every_format(tmp_path: Path, fmt: str,
                                       source: str, expected: bool) -> None:
    data = image_with_c2pa_field(fmt, c2pa_store(SOURCE_TYPE + source))
    report = marks(tmp_path, data)[1]
    assert report["provenance"]["has_c2pa"] is True
    assert report["provenance"]["has_ai_metadata"] is expected
