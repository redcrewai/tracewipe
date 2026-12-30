import io
import json
import re
import socket
import sys
import time
from collections.abc import Callable
from pathlib import Path
import gradio as gr
import pytest
from PIL import Image
from tracewipe import (__version__, clean_image, detect, scan, terminal,
                       webui, worker)
from samples import ai_sample, jpeg_with_exif, jpeg_with_gps

ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*\x07)")
COMMANDS = [(scan.main, "scan"), (clean_image.main, "clean"),
            (detect.main, "detect"), (webui.main, "web")]
ACTIVE: dict[str, io.StringIO] = {}


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True

    @property
    def text(self) -> str:
        return ANSI.sub("", self.getvalue())

    @property
    def lines(self) -> list[str]:
        return [line.rstrip() for line in re.split(r"[\r\n]+", self.text)]


@pytest.fixture
def tty(monkeypatch: pytest.MonkeyPatch) -> Terminal:
    stream = Terminal()
    monkeypatch.setitem(ACTIVE, "stdout", stream)
    monkeypatch.setenv("COLUMNS", "400")
    monkeypatch.setenv("TERM", "xterm")
    return stream


def attach(monkeypatch: pytest.MonkeyPatch) -> None:
    if "stdout" in ACTIVE:
        monkeypatch.setattr(sys, "stdout", ACTIVE["stdout"])


def run(main: Callable[[], int], monkeypatch: pytest.MonkeyPatch,
        *args: object) -> int:
    attach(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["prog", *map(str, args)])
    return main()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "in"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "gps.jpg").write_bytes(jpeg_with_gps())
    (root / "plain.md").write_text("nothing here\n", encoding="utf-8")
    (root / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0" + bytes(64))
    (root / "empty.txt").write_bytes(b"")
    (root / "broken.pdf").write_bytes(b"%PDF-1.4 garbage")
    return root


def test_scan_shows_what_it_found_and_each_result(
        tty: Terminal, folder: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(scan.main, monkeypatch, folder) == 2
    out = tty.text
    assert f"TraceWipe {__version__}  scan" in out
    assert f"Found 3 supported files in {folder}" in out
    gps = next(x for x in tty.lines if "gps.jpg" in x and "Findings" in x)
    assert gps.startswith("  ! Findings")
    assert str(folder) not in gps
    assert "GPS location embedded" in out
    assert any(x.startswith("  \u2713 Nothing found") and "plain.md" in x
               for x in tty.lines)
    assert any(x.startswith("  \u2717 Failed") and "broken.pdf" in x
               for x in tty.lines)
    assert any(x.startswith("  - Skipped") and "old.doc" in x
               for x in tty.lines)
    assert out.index("Skipped  ") > out.index("Findings  ")
    assert "Scanned 3 files: 1 with findings, 1 with nothing found, " \
           "1 failed." in out
    assert "Skipped 2 unsupported or empty files." in out
    assert "[findings]" not in out


def test_scan_shows_progress_with_a_count(
        tty: Terminal, folder: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    run(scan.main, monkeypatch, folder)
    assert "Scanning" in tty.text
    assert "of 3" in tty.text
    assert tty.text.index("of 3") < tty.text.index("Nothing found")


def test_clean_run_says_what_was_removed_and_where_copies_are(
        tty: Terminal, folder: Path, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    out_dir = tmp_path / "out"
    run(scan.main, monkeypatch, folder, "--clean", "-o", out_dir)
    gps = next(x for x in tty.lines if "gps.jpg" in x and "Clean " in x)
    assert re.search(r"\d+ items? removed$", gps)
    plain = next(x for x in tty.lines if "plain.md" in x and "Clean " in x)
    assert plain.endswith("nothing to remove")
    assert f"Saved to {out_dir}" in tty.text
    assert "Cleaned 3 files" in tty.text


def test_scan_of_an_empty_folder_says_so(
        tty: Terminal, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(scan.main, monkeypatch, tmp_path) == 0
    assert f"Found no supported files in {tmp_path}" in tty.text


def test_scan_of_one_file_names_it_once(
        tty: Terminal, folder: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    run(scan.main, monkeypatch, folder / "plain.md")
    assert "  Found 1 supported file" in tty.lines


def test_file_names_cannot_format_the_terminal(
        tty: Terminal, monkeypatch: pytest.MonkeyPatch) -> None:
    attach(monkeypatch)
    screen = terminal.open_screen()
    assert screen is not None
    screen.results([terminal.Row(
        "clean", "[red]a[/red]\x1b[31m\u202e:smile:.txt", "x", ["[b]c"])])
    assert "\x1b[31m" not in tty.getvalue()
    assert "[red]a[/red]\\x1b[31m\\u202e:smile:.txt" in tty.text
    assert "[b]c" in tty.text


@pytest.mark.parametrize("total", [1, 2])
def test_progress_cannot_be_formatted_by_a_file_name(
        tty: Terminal, monkeypatch: pytest.MonkeyPatch,
        total: int) -> None:
    attach(monkeypatch)
    screen = terminal.open_screen()
    assert screen is not None
    with screen.progress("Cleaning", total) as step:
        step("[red]{task}\x1b[31m.txt")
        time.sleep(0.3)
    assert "[red]{task}\\x1b[31m.txt" in tty.text
    assert ("1 of" in tty.text) == (total > 1)


@pytest.mark.parametrize("term", ["dumb", "unknown"])
def test_simple_terminals_get_plain_output(
        tty: Terminal, monkeypatch: pytest.MonkeyPatch, term: str) -> None:
    attach(monkeypatch)
    monkeypatch.setenv("TERM", term)
    assert terminal.open_screen() is None


def test_redirected_output_stays_plain(
        folder: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    run(scan.main, monkeypatch, folder)
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "TraceWipe" not in out
    assert out.startswith("[error]")


def test_no_color_is_respected(tty: Terminal, folder: Path,
                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    run(scan.main, monkeypatch, folder)
    assert not re.search(r"\x1b\[[\d;]*3[0-8]", tty.getvalue())


@pytest.mark.parametrize("clean", [False, True])
def test_stopping_a_scan_keeps_the_results_so_far(
        tty: Terminal, folder: Path, tmp_path: Path, clean: bool,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    done: list[object] = []
    name = "clean_one" if clean else "report_one"
    original = getattr(scan, name)

    def stop_after_one(*args: object) -> object:
        if done:
            raise KeyboardInterrupt
        done.append(args)
        return original(*args)

    monkeypatch.setattr(scan, name, stop_after_one)
    (folder / "broken.pdf").unlink()
    options = ["--clean", "-o", tmp_path / "out"] if clean else []
    assert run(scan.main, monkeypatch, folder, *options) == 130
    assert "plain.md" in tty.text
    assert "1 file: 1" in tty.text
    assert "stopped" in capsys.readouterr().err


@pytest.mark.parametrize(("main", "target"), [
    (scan.main, (detect, "load_repo")),
    (clean_image.main, (worker.Worker, "ask")),
    (detect.main, (detect, "inspect_one")),
    (webui.main, (gr.Blocks, "launch"))])
def test_ctrl_c_stops_without_a_python_error(
        main: Callable[[], int], target: tuple[object, str],
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    def interrupt(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    src = tmp_path / "a.jpg"
    src.write_bytes(jpeg_with_exif())
    monkeypatch.setattr(*target, interrupt)
    args = (["--no-browser", "-o", tmp_path / "out"]
            if main is webui.main else [src])
    assert run(main, monkeypatch, *args) == 130
    assert capsys.readouterr().err == "stopped\n"
    assert not list(tmp_path.glob(".tracewipe-*"))


def test_clean_command_layout(tty: Terminal, tmp_path: Path,
                              monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "gps.jpg"
    src.write_bytes(jpeg_with_gps())
    assert run(clean_image.main, monkeypatch, src) == 0
    out = tty.text
    assert f"TraceWipe {__version__}  clean" in out
    assert any(x.startswith("  \u2713 Clean") and "gps.jpg" in x
               for x in tty.lines)
    assert f"Saved to {tmp_path / 'gps.clean.jpg'}" in out
    assert re.search(r"Removed +GPS location embedded", out)
    assert re.search(r"Still present +nothing detectable", out)
    assert clean_image.LIMIT_NOTE in out


def test_detect_layout_keeps_every_finding(
        tty: Terminal, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = ai_sample(tmp_path)
    assert run(detect.main, monkeypatch, src, "--no-tools") == 1
    out = tty.text
    repo, _ = detect.load_repo(None)
    report = detect.analyse(src, repo, None, False)
    assert f"TraceWipe {__version__}  detect" in out
    assert any(x.startswith("  ! Findings") for x in tty.lines)
    assert re.search(r"AI or provenance marks +found", out)
    assert re.search(r"Identifying metadata +found", out)
    squeezed = re.sub(r"\s+", "", out)
    for value in (*report["privacy_flags"], report["file_sha256"],
                  report["pixels"]["perceptual_hash"]["dhash"],
                  report["structure"]["quantization"]["fingerprint"],
                  *report["structure"]["segments"]):
        assert re.sub(r"\s+", "", str(value)) in squeezed
    assert "SynthID" in out
    assert "\u2550" * 72 not in out


def test_detect_json_is_never_formatted(
        tty: Terminal, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    run(detect.main, monkeypatch, ai_sample(tmp_path), "--json")
    assert json.loads(tty.getvalue())["provenance"]["has_c2pa"] is True


@pytest.mark.parametrize("shown", [False, True])
def test_detect_without_the_provenance_check_is_incomplete(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: bool,
        request: pytest.FixtureRequest,
        capsys: pytest.CaptureFixture[str]) -> None:
    stream = request.getfixturevalue("tty") if shown else None
    src = tmp_path / "a.png"
    Image.new("RGB", (8, 8)).save(src)
    code = run(detect.main, monkeypatch, src, "--repo", tmp_path / "none")
    out = stream.text if stream else capsys.readouterr().out
    assert code == 2
    assert re.search(r"AI or provenance marks:? +not fully checked", out)
    assert ("? Partly checked" in out) == shown


@pytest.mark.parametrize("shown", [False, True])
def test_detect_explains_a_synthid_folder_that_does_not_work(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: bool,
        request: pytest.FixtureRequest,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("WATERMARKS_SYNTHID_SCORER_URL", raising=False)
    stream = request.getfixturevalue("tty") if shown else None
    src = tmp_path / "a.png"
    Image.new("RGB", (8, 8)).save(src)
    code = run(detect.main, monkeypatch, src, "--synthid-dir",
               tmp_path / "none")
    out = stream.text if stream else capsys.readouterr().out
    assert code == 2
    assert "Check --synthid-dir and --repo" in out
    assert "pass --synthid-dir to enable" not in out
    assert "score_synthid.py" not in out


def test_detect_json_includes_missing_files(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "missing.jpg"
    assert run(detect.main, monkeypatch, missing, "--json") == 2
    assert json.loads(capsys.readouterr().out) == {
        "path": str(missing), "bytes": 0, "error": "not a file"}
    good = tmp_path / "good.jpg"
    good.write_bytes(jpeg_with_exif())
    assert run(detect.main, monkeypatch, good, missing, "--json") == 2
    reports = json.loads(capsys.readouterr().out)
    assert [r["path"] for r in reports] == [str(good), str(missing)]


@pytest.mark.parametrize(("main", "args"), [
    (scan.main, ["{file}", "--clean", "--quality", "0"]),
    (scan.main, ["{file}", "-o", "x"]),
    (scan.main, ["{dir}/none"]),
    (clean_image.main, ["{file}", "--quality", "101"]),
    (clean_image.main, ["{file}", "--quality", "high"]),
    (clean_image.main, ["{dir}/none"]),
    (detect.main, ["{dir}/none"]),
    (webui.main, ["--port", "65536"]),
    (webui.main, ["--port", "0"]),
    (webui.main, ["--host", "::"]),
    (webui.main, ["--output-dir", "{file}"])])
def test_wrong_input_gives_one_clear_error(
        main: Callable[[], int], args: list[str], tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "a.jpg"
    src.write_bytes(jpeg_with_exif())
    monkeypatch.setattr(gr.Blocks, "launch", lambda demo, **kwargs: None)
    filled = [a.format(file=src, dir=tmp_path) for a in args]
    code: object
    try:
        code = run(main, monkeypatch, *filled)
    except SystemExit as e:
        code = e.code
    err = capsys.readouterr().err
    assert code == 2
    assert err.startswith("error: ")
    assert "usage:" not in err
    assert "Traceback" not in err


def test_scan_says_when_image_options_are_not_used(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a.txt").write_text("plain\n", encoding="utf-8")
    assert run(scan.main, monkeypatch, tmp_path, "--quality", "90") == 0
    assert "only used with --clean" in capsys.readouterr().err
    assert run(scan.main, monkeypatch, tmp_path) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(("main", "name"), COMMANDS)
def test_help_uses_the_same_words(
        main: Callable[[], int], name: str,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("NO_COLOR", "1")
    with pytest.raises(SystemExit):
        run(main, monkeypatch, "--help")
    out = capsys.readouterr().out
    assert "--repo PATH" in out
    assert "show the version and exit" in out
    assert ("--quality N" in out) == (name in ("scan", "clean"))
    assert ("--output-dir FOLDER" in out) == (name in ("scan", "web"))


def test_web_start_screen(tty: Terminal, tmp_path: Path,
                          monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}
    monkeypatch.setattr(gr.Blocks, "launch",
                        lambda demo, **kwargs: seen.update(kwargs))
    monkeypatch.setattr(webui, "wait", lambda demo: None)
    out_dir = tmp_path / "out"
    assert run(webui.main, monkeypatch, "--no-browser", "--host",
               "192.0.2.1", "--port", "8123", "-o", out_dir) == 0
    user, password = seen["auth"]
    out = tty.text
    assert f"TraceWipe {__version__}  web" in out
    assert re.search(r"Address +http://192\.0\.2\.1:8123/", out)
    assert str(out_dir) in out
    assert user in out and password in out
    assert "Ctrl+C" in out
    assert seen["quiet"] and seen["prevent_thread_lock"]


def test_web_names_a_port_that_is_in_use(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        code = run(webui.main, monkeypatch, "--no-browser", "--port", port,
                   "-o", tmp_path / "out")
    assert code == 2
    err = capsys.readouterr().err
    assert f"error: cannot listen on 127.0.0.1 port {port}" in err


def test_time_used_to_identify_a_file_counts_towards_its_limit(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "TIME_LIMIT", 10)
    process_worker = worker.Worker(None)
    with process_worker.one_file():
        process_worker._ticks -= 8
        spent = process_worker.spent
    assert spent == 8
    with process_worker.one_file(spent):
        assert process_worker._ticks == 12
