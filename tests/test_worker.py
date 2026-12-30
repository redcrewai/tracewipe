import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
import pytest
from tracewipe import (clean_image, detect, pipeline, scan, terminal, webui,
                       worker, worker_main)
from samples import jpeg_with_exif, make_docx, make_pdf

HELPER = Path(__file__).with_name("misbehaving_worker.py")


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[pipeline.Engine]:
    engine = pipeline.load_engine(tmp_path / "out", None)
    yield engine
    pipeline.close_engine(engine)


@pytest.fixture
def misbehaving(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "COMMAND",
                        [sys.executable, "-X", "utf8", str(HELPER)])


def clean(engine: pipeline.Engine, folder: Path, name: str,
          data: bytes = b"hi\xe2\x80\x8b there") -> pipeline.Result:
    src = folder / name
    src.write_bytes(data)
    return pipeline.clean_file(engine, src, name)


def is_running(pid: int) -> bool:
    if os.name == "nt":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                capture_output=True, text=True, check=True)
        return str(pid) in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_until_stopped(pids: list[int], seconds: float) -> bool:
    end = time.monotonic() + seconds
    while any(map(is_running, pids)) and time.monotonic() < end:
        time.sleep(0.2)
    return not any(map(is_running, pids))


def test_results_match_cleaning_in_the_same_process(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    direct = pipeline.load_engine(tmp_path / "direct", None, isolate=False)
    for name, data in (("a.jpg", jpeg_with_exif()), ("a.pdf", make_pdf()),
                       ("a.docx", make_docx()), ("a.txt", b"hi\xc2\xadyou")):
        one = clean(engine, tmp_path, name, data)
        two = clean(direct, tmp_path, name, data)
        for key in ("kind", "label", "before", "after", "notes", "layers",
                    "facts", "unchecked", "segments", "cleaned_text",
                    "status"):
            assert getattr(one, key) == getattr(two, key), (name, key)
        assert (one.preview is None) is (two.preview is None)
        assert one.saved.read_bytes() == two.saved.read_bytes()
    assert engine.worker._process.poll() is None


def test_files_are_read_outside_this_process(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("parsed in the main process")

    monkeypatch.setattr(pipeline, "detect_kind", refuse)
    monkeypatch.setattr(pipeline.Image, "open", refuse)
    assert clean(engine, tmp_path, "a.jpg", jpeg_with_exif()).clean


def test_refusals_keep_their_message(engine: pipeline.Engine,
                                     tmp_path: Path) -> None:
    with pytest.raises(pipeline.InputError, match="^Unsupported file type"):
        clean(engine, tmp_path, "a.bin", bytes(64))


@pytest.mark.parametrize("name,message", [
    ("crash.txt", "stopped unexpectedly"),
    ("exit.txt", "stopped unexpectedly"),
    ("outside.txt", "outside its folder"),
    ("type.txt", "invalid reply"),
    ("partial.txt", "invalid reply"),
    ("garbage.txt", "invalid reply")])
def test_a_bad_file_does_not_stop_the_next_one(
        misbehaving: None, engine: pipeline.Engine, tmp_path: Path,
        name: str, message: str) -> None:
    with pytest.raises(pipeline.InputError, match=message):
        clean(engine, tmp_path, name)
    assert not [p for p in engine.work_dir.iterdir() if p.is_dir()]
    assert not (tmp_path / "out").exists()
    assert clean(engine, tmp_path, "good.txt").cleaned_text == "hi there"


def test_printed_text_is_not_taken_for_a_reply(
        misbehaving: None, engine: pipeline.Engine, tmp_path: Path) -> None:
    assert clean(engine, tmp_path, "noise.txt").cleaned_text == "hi there"


def test_a_hanging_file_is_stopped_with_its_programs(
        misbehaving: None, engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    clean(engine, tmp_path, "good.txt")
    kept = sorted(engine.work_dir.iterdir())
    monkeypatch.setattr(worker, "TIME_LIMIT", 3)
    started = time.perf_counter()
    with pytest.raises(pipeline.InputError, match="time limit"):
        clean(engine, tmp_path, "hang.txt")
    assert time.perf_counter() - started < 15
    pids = [int(p) for p in (tmp_path / "pids").read_text().split()]
    assert wait_until_stopped(pids, 5)
    assert sorted(engine.work_dir.iterdir()) == kept


@pytest.mark.skipif(sys.platform == "darwin",
                    reason="macOS does not enforce the memory limit")
def test_memory_use_is_limited(misbehaving: None, engine: pipeline.Engine,
                               tmp_path: Path,
                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "MEMORY_LIMIT", 2 * 1024 ** 3)
    with pytest.raises(RuntimeError, match="MemoryError"):
        clean(engine, tmp_path, "memory.txt")
    assert clean(engine, tmp_path, "good.txt").cleaned_text == "hi there"


def test_posix_limits_are_set_even_if_one_is_refused(
        monkeypatch: pytest.MonkeyPatch) -> None:
    limits = {}

    def setrlimit(kind: str, values: tuple[int, int]) -> None:
        if kind == "memory":
            raise ValueError("refused")
        limits[kind] = values

    fake = SimpleNamespace(RLIMIT_AS="memory", RLIMIT_CORE="core",
                           getrlimit=lambda kind: (5, 9),
                           setrlimit=setrlimit)
    monkeypatch.setattr(worker_main, "RESOURCE", fake)
    worker_main._limit_posix(1000)
    assert limits == {"core": (0, 9)}
    monkeypatch.setattr(fake, "setrlimit", limits.__setitem__)
    worker_main._limit_posix(1000)
    assert limits == {"memory": (1000, 9), "core": (0, 9)}


def test_scan_continues_after_a_crash(
        misbehaving: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    for name in ("crash.txt", "good.txt"):
        (folder / name).write_text("hi")
    monkeypatch.setattr(sys, "argv", [
        "tracewipe-scan", str(folder), "--clean", "-o",
        str(tmp_path / "out")])
    assert scan.main() == 2
    out = capsys.readouterr().out
    assert "[error]" in out and "stopped unexpectedly" in out
    assert "[clean]" in out and "1 failed" in out


def test_closing_stops_the_worker(engine: pipeline.Engine,
                                  tmp_path: Path) -> None:
    clean(engine, tmp_path, "a.txt")
    process = engine.worker._process
    pipeline.close_engine(engine)
    assert process.poll() is not None


def test_closing_does_not_wait_for_a_file(
        misbehaving: None, engine: pipeline.Engine, tmp_path: Path) -> None:
    errors: list[str] = []

    def work() -> None:
        try:
            clean(engine, tmp_path, "hang.txt")
        except pipeline.InputError as e:
            errors.append(str(e))

    thread = threading.Thread(target=work)
    thread.start()
    end = time.monotonic() + 20
    while not (tmp_path / "pids").exists() and time.monotonic() < end:
        time.sleep(0.1)
    started = time.perf_counter()
    pipeline.close_engine(engine)
    assert time.perf_counter() - started < 15
    thread.join(15)
    assert len(errors) == 1 and "closing" in errors[0]


def test_a_hanging_worker_ends_without_the_app(tmp_path: Path) -> None:
    (tmp_path / "hang.txt").write_text("hi")
    code = ("import sys; from pathlib import Path; "
            "from tracewipe import pipeline, worker; "
            "worker.TIME_LIMIT = 4; worker.EXIT_SECONDS = 1; "
            "worker.COMMAND = [sys.executable, sys.argv[1]]; "
            "e = pipeline.load_engine(Path(sys.argv[2]), None); "
            "pipeline.clean_file(e, Path(sys.argv[3]), 'hang.txt')")
    app = subprocess.Popen([
        sys.executable, "-c", code, str(HELPER), str(tmp_path / "out"),
        str(tmp_path / "hang.txt")])
    end = time.monotonic() + 20
    while not (tmp_path / "pids").exists() and time.monotonic() < end:
        time.sleep(0.1)
    app.kill()
    app.wait()
    worker_pid = int((tmp_path / "pids").read_text().split()[0])
    assert wait_until_stopped([worker_pid], 15)


def test_scan_shares_one_time_limit_between_its_steps(
        misbehaving: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    for name in ("slow-hang.txt", "slow-ok.txt"):
        (folder / name).write_text("hi")
    monkeypatch.setattr(worker, "TIME_LIMIT", 6)
    allowed: list[int] = []
    real = worker.Worker._reply

    def reply(self: worker.Worker) -> bytes:
        try:
            return real(self)
        finally:
            allowed.append(self._ticks)

    monkeypatch.setattr(worker.Worker, "_reply", reply)
    monkeypatch.setattr(sys, "argv", [
        "tracewipe-scan", str(folder / "slow-ok.txt")])
    assert scan.main() == 0
    assert len(allowed) == 2 and allowed[1] <= allowed[0] <= 8
    monkeypatch.setattr(sys, "argv", ["tracewipe-scan", str(folder)])
    assert scan.main() == 2
    out = capsys.readouterr().out
    assert "time limit" in out and "1 failed" in out


@pytest.mark.parametrize("name,message", [
    ("hang.jpg", "time limit"), ("crash.jpg", "stopped unexpectedly")])
def test_image_commands_survive_a_bad_file(
        misbehaving: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], name: str, message: str) -> None:
    monkeypatch.setattr(worker, "TIME_LIMIT", 4)
    bad = tmp_path / name
    good = tmp_path / "good.jpg"
    for path in (bad, good):
        path.write_bytes(jpeg_with_exif())
    monkeypatch.setattr(sys, "argv", ["tracewipe-clean", str(bad)])
    assert clean_image.main() == 2
    assert message in capsys.readouterr().err
    assert sorted(tmp_path.iterdir()) == sorted([bad, good])
    monkeypatch.setattr(sys, "argv", ["tracewipe-detect", str(bad),
                                      str(good), "--no-tools"])
    assert detect.main() == 2
    out = capsys.readouterr().out
    assert message in out and "good.jpg" in out and "EXIF" in out


@pytest.mark.parametrize("main,args", [
    (clean_image.main, []), (detect.main, ["--no-tools"])])
def test_image_commands_open_files_outside_this_process(
        main: Callable[[], int], args: list[str], tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("parsed in the main process")

    src = tmp_path / "a.jpg"
    src.write_bytes(jpeg_with_exif())
    monkeypatch.setattr(pipeline.Image, "open", refuse)
    monkeypatch.setattr(sys, "argv", ["prog", str(src), *args])
    assert main() == 0


def svg_with_comments(count: int) -> bytes:
    return (b'<svg xmlns="http://www.w3.org/2000/svg">'
            + b"".join(b"<!--c%d-->" % i for i in range(count))
            + b"<metadata>Jane Doe</metadata></svg>")


def test_long_reports_are_shortened(tmp_path: Path) -> None:
    path = tmp_path / "a.svg"
    path.write_bytes(svg_with_comments(30_000))
    process_worker = worker.Worker(None)
    try:
        outcome = scan.report_one(path, "svg", process_worker)
    finally:
        process_worker.close()
    assert outcome.status == "findings"
    assert len(outcome.found) == terminal.MAX_LINES + 1
    assert re.fullmatch(r"and 29,\d{3} more", outcome.found[-1])


def test_shortened_reports_do_not_call_kept_items_removed(
        tmp_path: Path) -> None:
    engine = pipeline.load_engine(tmp_path / "out", None)
    path = tmp_path / "a.svg"
    path.write_bytes(svg_with_comments(3000))
    try:
        result = pipeline.clean_file(engine, path, path.name)
    finally:
        pipeline.close_engine(engine)
    assert result.status == "residual"
    assert terminal.count_lines(result.after) == 3000
    assert len(result.after) == terminal.MAX_LINES + 1
    assert result.removed
    assert not any("Comment" in line or " more" in line
                   for line in result.removed)
    assert "3000 item(s) still detectable" in webui.verdict(result)[0]


def test_long_report_lines_are_cut() -> None:
    assert terminal.shortened(["x" * 5000, "y"]) == [
        "x" * (terminal.MAX_LINE - 1) + "\u2026", "y"]


def test_a_crafted_file_does_not_end_a_folder_scan(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    for name in ("a.txt", "c.txt"):
        (tmp_path / name).write_text("fine", "utf-8")
    (tmp_path / "b.svg").write_bytes(svg_with_comments(100_000))
    monkeypatch.setattr(sys, "argv", ["tracewipe-scan", str(tmp_path)])
    assert scan.main() == 1
    lines = capsys.readouterr().out.splitlines()
    assert sum(line.startswith("[nothing found]") for line in lines) == 2
    assert len(lines) < terminal.MAX_LINES + 20
