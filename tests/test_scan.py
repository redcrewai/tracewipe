import os
import sys
from pathlib import Path
from typing import Any
import pytest
from PIL import Image, PngImagePlugin
from tracewipe import scan
from samples import ai_sample, jpeg_with_exif, make_docx, make_pdf


def run(args: list[str], monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(sys, "argv", ["tracewipe-scan", *args])
    return scan.main()


def listing(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*"))


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "in"
    (root / "sub").mkdir(parents=True)
    ai_sample(root)
    (root / "report.docx").write_bytes(make_docx())
    (root / "sub" / "paper.pdf").write_bytes(make_pdf())
    (root / "sub" / "hidden.txt").write_text("hi\u200bthere",
                                              encoding="utf-8")
    (root / "plain.md").write_text("nothing here\n", encoding="utf-8")
    (root / "script.py").write_text("print(1)\n", encoding="utf-8")
    (root / "blob.bin").write_bytes(bytes(range(256)))
    (root / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0" + bytes(64))
    (root / "empty.txt").write_bytes(b"")
    return root


def test_report_lists_findings_and_writes_nothing(
        folder: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    before = listing(folder)
    code = run([str(folder)], monkeypatch)
    out = capsys.readouterr().out
    assert code == 1
    assert listing(folder) == before
    for name in ("ai.jpg", "report.docx", "paper.pdf", "hidden.txt"):
        line = next(x for x in out.splitlines() if name in x)
        assert line.startswith("[findings]")
    assert "C2PA manifest" in out
    assert "Jane Doe" in out
    assert next(x for x in out.splitlines()
                if "plain.md" in x).startswith("[nothing found]")
    assert "script.py" not in out
    assert "blob.bin" not in out
    assert "old.doc" in out and "Legacy" in out
    assert "Scanned 5 files" in out
    assert "Skipped 4" in out


def test_no_recursive_stays_in_top_folder(
        folder: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    run([str(folder), "--no-recursive"], monkeypatch)
    out = capsys.readouterr().out
    assert "paper.pdf" not in out
    assert "hidden.txt" not in out
    assert "Scanned 3 files" in out


def test_nothing_found_exits_0(tmp_path: Path,
                               capsys: pytest.CaptureFixture[str],
                               monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.txt").write_text("plain text\n", encoding="utf-8")
    assert run([str(tmp_path)], monkeypatch) == 0
    assert "Scanned 1 file: 1 with nothing found." in capsys.readouterr().out


@pytest.mark.parametrize("options", [[], ["--clean"]])
@pytest.mark.parametrize(("installed", "image", "shown"), [
    (False, True, True), (True, True, False), (False, False, False)])
def test_missing_watermark_decoder_is_mentioned_for_images(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch, options: list[str],
        installed: bool, image: bool, shown: bool) -> None:
    monkeypatch.setattr(scan.detect, "HAS_IMWATERMARK", installed)
    root = tmp_path / "in"
    root.mkdir()
    (root / "a.txt").write_text("plain text\n", encoding="utf-8")
    if image:
        Image.new("RGB", (8, 8)).save(root / "a.png")
    if options:
        options = [*options, "-o", str(tmp_path / "out")]
    assert run([str(root), *options], monkeypatch) in (0, 1)
    assert (scan.detect.NO_DECODER_NOTE in capsys.readouterr().out) == shown


def test_accepts_single_files(tmp_path: Path,
                              capsys: pytest.CaptureFixture[str],
                              monkeypatch: pytest.MonkeyPatch) -> None:
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(jpeg_with_exif())
    assert run([str(photo)], monkeypatch) == 1
    assert "Canon" in capsys.readouterr().out


def test_missing_path_exits_2(tmp_path: Path,
                              capsys: pytest.CaptureFixture[str],
                              monkeypatch: pytest.MonkeyPatch) -> None:
    assert run([str(tmp_path / "nope")], monkeypatch) == 2
    assert "not found" in capsys.readouterr().err


def test_unreadable_file_exits_2(tmp_path: Path,
                                 capsys: pytest.CaptureFixture[str],
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4 garbage")
    assert run([str(tmp_path)], monkeypatch) == 2
    out = capsys.readouterr().out
    assert next(x for x in out.splitlines()
                if "broken.pdf" in x).startswith("[error]")


def test_clean_writes_copies_to_output_folder(
        folder: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    out_dir = tmp_path / "cleaned"
    before = listing(folder)
    code = run([str(folder), "--clean", "-o", str(out_dir)], monkeypatch)
    out = capsys.readouterr().out
    assert code in (0, 1)
    assert listing(folder) == before
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == ["ai.clean.jpg", "hidden.clean.txt", "paper.clean.pdf",
                     "plain.clean.md", "report.clean.docx"]
    assert (out_dir / "hidden.clean.txt").read_text("utf-8") == "hithere"
    assert "Jane Doe" not in (out_dir / "report.clean.docx").read_text(
        "latin-1")
    line = next(x for x in out.splitlines() if "hidden.txt" in x)
    assert line.startswith("[clean]")
    assert "hidden.clean.txt" in line
    assert "Cleaned 5 files" in out
    removed = [x.strip() for x in out.splitlines() if "removed: " in x]
    assert "removed: C2PA manifest" in removed
    assert any("Jane Doe" in x for x in removed)


def test_clean_skips_its_own_output_folder(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.txt").write_text("x\u200by", encoding="utf-8")
    out_dir = tmp_path / "output"
    args = [str(tmp_path), "--clean", "-o", str(out_dir)]
    assert run(args, monkeypatch) == 0
    assert run(args, monkeypatch) == 0
    capsys.readouterr()
    assert sorted(p.name for p in out_dir.iterdir()) == [
        "a.clean-1.txt", "a.clean.txt"]


def test_clean_skips_a_named_file_in_its_output_folder(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.txt").write_text("x\u200by", encoding="utf-8")
    out_dir = tmp_path / "output"
    assert run([str(tmp_path), "--clean", "-o", str(out_dir)],
               monkeypatch) == 0
    capsys.readouterr()
    copy = out_dir / "a.clean.txt"
    assert run([str(copy), "--clean", "-o", str(out_dir)],
               monkeypatch) == 0
    out = capsys.readouterr().out
    assert f"[skipped] {copy}: inside the output folder" in out
    assert sorted(p.name for p in out_dir.iterdir()) == ["a.clean.txt"]


@pytest.mark.parametrize("scanned", [".", "sub"])
def test_clean_refuses_a_folder_inside_its_output_folder(
        scanned: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / scanned
    folder.mkdir(exist_ok=True)
    (folder / "a.txt").write_text("x\u200by", encoding="utf-8")
    assert run([str(folder), "--clean", "-o", str(tmp_path)],
               monkeypatch) == 2
    assert "Choose another output folder" in capsys.readouterr().err
    assert [p.name for p in tmp_path.rglob("*.txt")] == ["a.txt"]


def test_output_requires_clean(tmp_path: Path,
                               monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as e:
        run([str(tmp_path), "-o", str(tmp_path / "out")], monkeypatch)
    assert e.value.code == 2


def test_svg_files_are_scanned(tmp_path: Path,
                               capsys: pytest.CaptureFixture[str],
                               monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><metadata>'
        "Jane Doe</metadata></svg>",
        encoding="utf-8")
    assert run([str(tmp_path)], monkeypatch) == 1
    line = next(x for x in capsys.readouterr().out.splitlines()
                if "logo.svg" in x)
    assert line.startswith("[findings]")
    assert line.endswith("(svg)")


@pytest.mark.parametrize("extra", [[], ["--clean"]])
def test_missing_provenance_check_is_partly_checked(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch, extra: list[str]) -> None:
    (tmp_path / "in").mkdir()
    (tmp_path / "empty").mkdir()
    Image.new("RGB", (16, 16)).save(tmp_path / "in" / "plain.png")
    monkeypatch.chdir(tmp_path)
    code = run(["in", "--repo", "empty", *extra], monkeypatch)
    assert code == 1
    assert capsys.readouterr().out.startswith("[partly checked]")


@pytest.mark.parametrize("side", [12000, 16000])
def test_too_large_image_is_an_error(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, side: int,
        capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "large.png"
    Image.new("1", (side, side)).save(src)
    assert run([str(src)], monkeypatch) == 2
    out = capsys.readouterr().out
    assert "[error]" in out and "1 failed" in out


@pytest.mark.parametrize("options", [[], ["--clean"]])
def test_image_with_oversized_compressed_text_is_named(
        tmp_path: Path, options: list[str],
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "a" * 2_000_000, zip=True)
    Image.new("L", (8, 8)).save(tmp_path / "bomb.png", pnginfo=info)
    assert run([str(tmp_path / "bomb.png"), *options], monkeypatch) == 2
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if "bomb.png" in x)
    assert line.startswith("[error]")
    assert "too large" in line
    assert "unsupported" not in out


def test_html_is_reported_as_partly_checked(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "page.html").write_text("<html></html>", encoding="utf-8")
    assert run([str(tmp_path)], monkeypatch) == 1
    assert "[partly checked]" in capsys.readouterr().out


@pytest.mark.parametrize("options", [[], ["--clean"]])
def test_images_come_with_the_pixel_watermark_limit(
        tmp_path: Path, options: list[str],
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    run([str(tmp_path / "a.txt"), *options], monkeypatch)
    assert scan.clean_image.LIMIT_NOTE not in capsys.readouterr().out
    (tmp_path / "a.jpg").write_bytes(jpeg_with_exif())
    run([str(tmp_path / "a.jpg"), *options], monkeypatch)
    assert scan.clean_image.LIMIT_NOTE in capsys.readouterr().out

def test_files_that_were_not_checked_are_named(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "IMG_1.HEIC").write_bytes(b"\0\0\0\x18ftypheic" + bytes(40))
    (tmp_path / "code.py").write_text("print(1)", encoding="utf-8")
    assert run([str(tmp_path)], monkeypatch) == 1
    out = capsys.readouterr().out
    assert "[skipped]" in out and "IMG_1.HEIC" in out
    assert "code.py" not in out


@pytest.mark.parametrize("data", [b"print(1)", b""])
def test_named_file_that_was_not_checked_is_listed(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    (tmp_path / "code.py").write_bytes(data)
    assert run([str(tmp_path / "code.py")], monkeypatch) == 1
    assert "[skipped]" in capsys.readouterr().out


@pytest.mark.parametrize("name, data", [
    ("cut.jpg", jpeg_with_exif()[:300]), ("cut.docx", make_docx()[:900])])
def test_damaged_file_exits_2(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch, name: str, data: bytes) -> None:
    (tmp_path / name).write_bytes(data)
    assert run([str(tmp_path)], monkeypatch) == 2
    out = capsys.readouterr().out
    assert next(x for x in out.splitlines()
                if name in x).startswith("[error]")


@pytest.mark.parametrize("options", [[], ["--no-recursive"]])
def test_unreadable_folder_exits_2(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch, options: list[str]) -> None:
    denied = tmp_path / "denied"
    denied.mkdir()
    root = denied if options else tmp_path
    real = os.scandir

    def scandir(path: str) -> Any:
        if str(path) == str(denied):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert run([str(root), *options], monkeypatch) == 2
    out = capsys.readouterr().out
    assert f"[error] {denied}" in out
    assert "Permission denied" in out


def test_cleaning_notes_are_shown(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Image.new("I;16", (30, 20), 700).save(tmp_path / "deep.png")
    run(["deep.png", "--clean", "--format", "jpeg"], monkeypatch)
    assert "note: reduced 16-bit" in capsys.readouterr().out



@pytest.mark.parametrize("name, code, said", [
    ("clip.mp4", 1, "[skipped]"), ("backup.bin", 0, ""),
    ("photo.jpg", 2, "larger than"), ("notes.txt", 2, "larger than"),
    ("old.doc", 2, "larger than")])
def test_large_files_are_skipped_like_small_ones(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch, name: str, code: int,
        said: str) -> None:
    monkeypatch.setattr(scan.pipeline, "MAX_UPLOAD", 10)
    path = tmp_path / name
    path.write_bytes(bytes(100))
    monkeypatch.setattr(scan, "ask", lambda worker, action, path, **kw:
                        scan.classify(path))
    assert run([str(tmp_path)], monkeypatch) == code
    assert said in capsys.readouterr().out


def test_clean_exits_with_1_when_data_remains(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><!-- by Jane --></svg>')
    code = run([str(tmp_path / "a.svg"), "--clean", "-o",
                str(tmp_path / "out")], monkeypatch)
    assert "[residual data]" in capsys.readouterr().out
    assert code == 1
