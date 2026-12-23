import asyncio
import http.client
import json
import os
import re
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote
import gradio as gr
import gradio.utils as gr_utils
import pytest
from tracewipe import pipeline, webui
from samples import ai_sample, jpeg_with_exif

VIEW = ["summary", "download", "slider", "text_row", "before_text",
        "after_text", "findings", "details", "facts", "layers"]


@pytest.fixture
def engine(tmp_path: Path) -> pipeline.Engine:
    return pipeline.load_engine(tmp_path / "out", None, isolate=False)


@pytest.fixture(autouse=True)
def gradio_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRADIO_TEMP_DIR", str(tmp_path / "gradio"))


def view(outputs: list[Any]) -> dict[str, Any]:
    return dict(zip(VIEW, outputs[2:], strict=True))


def test_build_app(engine: pipeline.Engine) -> None:
    demo = webui.build_app(engine)
    assert isinstance(demo, gr.Blocks)
    assert demo.analytics_enabled is False


def test_all_cleaning_jobs_share_one_queue(engine: pipeline.Engine) -> None:
    demo = webui.build_app(engine)
    jobs = [f for f in demo.fns.values()
            if f.name in ("on_files", "on_pasted", "on_text")]
    assert len(jobs) == 3
    assert len({f.concurrency_id for f in jobs}) == 1
    assert {f.concurrency_limit for f in jobs} == {1}


def test_run_files_batch_with_failure(engine: pipeline.Engine,
                                      tmp_path: Path) -> None:
    bad = tmp_path / "blob.bin"
    bad.write_bytes(b"\x00\x01" * 20)
    with pytest.warns(UserWarning):
        out = webui.run_files(engine, [str(ai_sample(tmp_path)), str(bad)],
                              None, "same", 95, [], gr.Progress())
    history = out[0]
    assert [e["result"] is not None for e in history] == [True, False]
    assert history[0]["title"].startswith("\u2705")
    assert out[1]["choices"] == [(e["title"], i)
                                 for i, e in enumerate(history)]
    assert out[1]["value"] == 0
    assert out[1]["label"] == "Queue (2)"
    v = view(out)
    assert v["slider"]["visible"] is True
    assert all(Path(p).is_file() for p in v["slider"]["value"])
    assert v["text_row"]["visible"] is False
    assert 'tw-verdict tw-clean' in v["summary"]["value"]
    assert "No metadata or provenance marks remain" in v["summary"]["value"]
    removed = v["findings"]["value"].split("Removed", 1)[1]
    assert "<li>C2PA manifest</li>" in removed
    assert v["details"]["visible"] is True
    failed = webui.pick(history, 1)
    assert "tw-error" in failed[0]["value"]
    assert "Could not clean blob.bin" in failed[0]["value"]
    assert failed[1]["visible"] is False
    assert failed[7]["visible"] is False


def test_run_files_requires_input(engine: pipeline.Engine) -> None:
    with pytest.raises(gr.Error):
        webui.run_files(engine, [], None, "same", 95, [], gr.Progress())


def test_pasted_image_is_named(engine: pipeline.Engine,
                               tmp_path: Path) -> None:
    pasted = tmp_path / "image.png"
    pasted.write_bytes(jpeg_with_exif())
    out = webui.run_files(engine, None, str(pasted), "png", 95, [],
                          gr.Progress())
    assert out[0][0]["name"] == "pasted-image.png"


def test_clear_queue_resets_view() -> None:
    out = webui.clear_queue()
    assert out[0] == []
    assert out[1]["choices"] == []
    assert out[1]["label"] == "Queue (0)"
    assert out[2]["value"] == webui.EMPTY


def test_run_text_highlights(engine: pipeline.Engine) -> None:
    out = webui.run_text(engine, "pa\u0430y\u200bpal", [])
    v = view(out)
    assert v["text_row"]["visible"] is True
    assert v["slider"]["visible"] is False
    assert v["after_text"]["value"] == "paaypal"
    assert ("\u0430", "look-alike") in v["before_text"]["value"]
    assert ("\u27e8ZWSP\u27e9", "removed") in v["before_text"]["value"]


def test_run_text_rejects_blank(engine: pipeline.Engine) -> None:
    with pytest.raises(gr.Error):
        webui.run_text(engine, "  ", [])


def test_history_is_capped(engine: pipeline.Engine,
                           monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webui, "MAX_HISTORY", 2)
    history: list[dict[str, Any]] = []
    for text in ("a\u200b", "b\u200b", "c\u200b"):
        history = webui.run_text(engine, text, history)[0]
    assert len(history) == 2
    assert history[-1]["result"].cleaned_text == "c"


def result(**changes: Any) -> pipeline.Result:
    base = {"name": "a.jpg", "kind": "image", "label": "JPEG image",
            "input_bytes": 100, "output_bytes": 80, "changed": True,
            "saved": Path("a.clean.jpg"), "download": Path("a.clean.jpg"),
            "before": ["GPS"], "after": [], "notes": [], "layers": [],
            "facts": [], "elapsed_ms": 10}
    return pipeline.Result(**(base | changes))


@pytest.mark.parametrize("changes, title", [
    ({}, "\u2705 a.jpg"),
    ({"after": ["GPS"]}, "\u26a0 a.jpg (1 left)"),
    ({"unchecked": ["x.emf"]}, "\u2754 a.jpg (1 not checked)"),
])
def test_queue_marks_only_clean_files_as_clean(changes: dict[str, Any],
                                               title: str) -> None:
    entry = webui._entry("a.jpg", result(**changes), None)
    assert entry["title"] == title


@pytest.mark.parametrize("changes, tone, head", [
    ({}, "clean", "No metadata or provenance marks remain"),
    ({"kind": "pdf"}, "clean", "Nothing detectable remains"),
    ({"after": ["GPS"]}, "residual", "1 item(s) still detectable"),
    ({"unchecked": ["x.emf"]}, "partial", "Partly checked"),
])
def test_verdict_banner_tone_and_wording(changes: dict[str, Any],
                                         tone: str, head: str) -> None:
    r = result(**changes)
    page = webui.summary_html(r)
    assert f"tw-verdict tw-{tone}" in page
    assert head in page
    assert r.limits in page


def test_findings_grouped_with_still_present_first() -> None:
    page = webui.findings_html(result(before=["GPS", "Make"],
                                      after=["Make"],
                                      unchecked=["x.emf"]))
    assert page.index("Still present") < page.index("Not checked") \
        < page.index("Removed")
    assert "<li>GPS</li>" in page.split("Removed", 1)[1]


def test_html_escapes_untrusted_text() -> None:
    page = webui.summary_html(result(name="<img src=x onerror=alert(1)>",
                                     after=["<script>x</script>"]))
    assert "<img" not in page
    assert "<script>" not in webui.findings_html(
        result(after=["<script>x</script>"]))


def test_header_names_missing_extras(engine: pipeline.Engine) -> None:
    page = webui.header_html(engine)
    assert "not installed" in page
    assert "only detected" not in webui.NOTES
    assert "cannot check for them" in webui.NOTES
    assert "Stable Diffusion" in webui.NOTES


def test_notes_are_labelled_below_the_header_bar(
        engine: pipeline.Engine) -> None:
    labels = re.findall(r'<p class="tw-sub"><b class="tw-label">([^<]+)'
                        r"</b>", webui.NOTES)
    assert labels == ["Important:", "Intended use:"]
    assert "tw-sub" not in webui.header_html(engine)
    demo = webui.build_app(engine)
    html = [b.value for b in demo.blocks.values()
            if isinstance(b, gr.HTML)]
    assert html[:2] == [webui.header_html(engine), webui.NOTES]


def test_missing_optional_extras_are_marked_optional(
        engine: pipeline.Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webui.shutil, "which", lambda name: None)
    monkeypatch.setattr(webui.detect, "HAS_IMWATERMARK", False)
    page = webui.header_html(engine)
    chips = re.findall(r'<span class="tw-chip (\w+)" title="([^"]+)">'
                       r"([^<]+)</span>", page)
    hint = "optional, not installed: see Getting started"
    assert chips == [("on", "installed", "watermarks-remover"),
                     ("opt", hint, "SD watermark decoder"),
                     ("opt", hint, "exiftool")]
    assert ".tw-chip.opt::before { background: #8a8079; }" in webui.CSS


def test_missing_watermarks_remover_is_a_warning(
        engine: pipeline.Engine) -> None:
    engine.repo = None
    page = webui.header_html(engine)
    assert ('<span class="tw-chip off" title="not loaded: provenance '
            'checks are off">watermarks-remover</span>') in page


def test_header_names_redcrew(engine: pipeline.Engine) -> None:
    page = webui.header_html(engine)
    assert '<span class="tw-rc-red">Red</span>Crew' in page
    assert 'class="tw-rc-mark"' in page
    assert '<a class="tw-rc" href="https://redcrew.ai"' in page
    assert "files you own or have the right to change" in webui.NOTES


def test_header_lines_share_a_left_edge(engine: pipeline.Engine) -> None:
    page = webui.header_html(engine)
    brand = page[page.index('<div class="tw-brand">'):]
    assert re.sub(r"<svg.*?</svg>", "<svg>", brand).startswith(
        '<div class="tw-brand"><a class="tw-rc"')
    assert f'<div class="tw-name">{webui.LOGO}<h1>TraceWipe</h1></div><p>' \
        in brand
    assert 'viewBox="2 2 28 28"' in webui.LOGO
    assert 'viewBox="8.5 -14 207.5 254"' in webui.RC_MARK
    assert 'V36 Z" stroke-width="7"' in webui.RC_MARK
    link = webui.CSS.split(".tw-rc {")[1].split("}")[0]
    assert "padding-left: 0 !important;" in link


def test_logo_colors_follow_the_theme() -> None:
    assert "#" not in webui.RC_MARK.replace("url(#", "")
    used = set(re.findall(r'class="(tw-rc-\w+)"', webui.RC_MARK))
    assert used == {"tw-rc-mark", "tw-rc-line", "tw-rc-fill",
                    "tw-rc-strike", "tw-rc-dot"}
    for name in used:
        assert f".{name} {{" in webui.CSS
    assert ".tw-rc-red { color: var(--rc-red); }" in webui.CSS
    assert ".tw-rc { --rc-red: #b2393c; --rc-gold: #86702d;" in webui.CSS
    assert (".dark .tw-rc { --rc-red: #c8474a; --rc-gold: #c4a44a; }"
            in webui.CSS)


def test_theme_uses_only_local_fonts() -> None:
    fonts = [*webui.THEME._font, *webui.THEME._font_mono]
    assert not any(isinstance(f, gr.themes.GoogleFont) for f in fonts)
    assert webui.THEME._font_mono[0] == "JetBrains Mono"


def test_bundled_fonts_are_served_locally() -> None:
    names = re.findall(r'url\("gradio_api/file=([^"]+)"\)',
                       webui.FONT_CSS)
    assert len(names) == 2
    for name in names:
        path = Path(unquote(name))
        assert path.parent == webui.FONTS
        assert path.read_bytes()[:4] == b"wOF2"
    assert "https://" not in webui.FONT_CSS


def test_dark_mode_is_default_unless_theme_given() -> None:
    assert "__theme" in webui.DARK_FIRST
    assert "classList.add('dark')" in webui.DARK_FIRST


def test_favicon_is_the_logo_mark() -> None:
    svg = webui.FAVICON.read_text(encoding="utf-8")
    assert webui.FAVICON.parent == webui.STATIC
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert re.findall(r"<(?:rect|path) [^>]+>", svg) == re.findall(
        r"<(?:rect|path) [^>]+>", webui.LOGO)


def launch_kwargs(monkeypatch: pytest.MonkeyPatch,
                  tmp_path: Path) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    monkeypatch.setattr("sys.argv", ["tracewipe-web", "--no-browser",
                                     "--output-dir", str(tmp_path)])
    monkeypatch.setattr(webui.pipeline, "start_pruning", lambda e: None)
    monkeypatch.setattr(gr.Blocks, "launch",
                        lambda self, **kw: seen.update(kw))
    assert webui.main() == 0
    return seen


def test_main_sets_favicon(monkeypatch: pytest.MonkeyPatch,
                           tmp_path: Path) -> None:
    seen = launch_kwargs(monkeypatch, tmp_path)
    assert seen["favicon_path"] == str(webui.FAVICON)


def test_main_hides_the_gradio_footer(monkeypatch: pytest.MonkeyPatch,
                                      tmp_path: Path) -> None:
    assert launch_kwargs(monkeypatch, tmp_path)["footer_links"] == []


def test_unexpected_error_details_stay_out_of_the_browser(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = launch_kwargs(monkeypatch, tmp_path)
    hidden = gr_utils.error_payload(RuntimeError("C:/private/scan.pdf"),
                                    seen["show_error"])
    shown = gr_utils.error_payload(gr.Error("Add a file first."),
                                   seen["show_error"])
    assert "private" not in str(hidden)
    assert shown["error"] == "Add a file first."


def test_layers_do_not_blame_missing_extras() -> None:
    r = result(layers=[("Pixel rebuild (Pillow)", True),
                       ("Stable Diffusion watermark decode", False)])
    page = webui.layers_md(r)
    assert "not installed" not in page
    assert "**Not run:** Stable Diffusion watermark decode" in page


def test_markdown_escapes_file_names() -> None:
    assert webui.md_escape("[x](http://e)") == r"\[x\]\(http://e\)"


def test_fmt_bytes() -> None:
    assert webui.fmt_bytes(512) == "512 B"
    assert webui.fmt_bytes(2048) == "2.0 KB"
    assert webui.fmt_bytes(3 * 1024 ** 3) == "3.0 GB"


def test_telemetry_switches_are_off() -> None:
    assert os.environ["GRADIO_ANALYTICS_ENABLED"] == "False"
    assert os.environ["HF_HUB_DISABLE_TELEMETRY"].upper() in {"1", "TRUE"}
    assert gr.analytics.analytics_enabled() is False


def test_markdown_escapes_math_delimiters() -> None:
    assert webui.md_escape("$$x$$") == r"\$\$x\$\$"


def api_names(demo: gr.Blocks) -> set[str]:
    return {fn.api_name for fn in demo.fns.values()}


def test_folder_controls_only_when_allowed(engine: pipeline.Engine) -> None:
    assert "set_folder" not in api_names(webui.build_app(engine))
    allowed = api_names(webui.build_app(engine, allow_folder=True))
    assert {"set_folder", "browse_folder"} <= allowed


def handlers(engine: pipeline.Engine) -> dict[str, Any]:
    demo = webui.build_app(engine, allow_folder=True)
    return {fn.name: fn.fn for fn in demo.fns.values() if fn.fn}


def test_page_actions_clean_files_and_text(engine: pipeline.Engine,
                                           tmp_path: Path) -> None:
    run = handlers(engine)
    src = tmp_path / "p.jpg"
    src.write_bytes(jpeg_with_exif())
    history = run["on_files"]([str(src)], "png", 95, [])[0]
    assert history[0]["result"].saved.name == "p.clean.png"
    history = run["on_pasted"](str(src), "same", 95, history)[0]
    assert history[-1]["result"].saved.suffix == ".jpg"
    outputs = run["on_text"]("a\u200bb", history)
    history = outputs[0]
    assert history[-1]["result"].cleaned_text == "ab"
    assert len(history) == 3
    ignored = run["on_pasted"](None, "same", 95, history)
    assert ignored[0] is history and len(ignored) == len(outputs)


def test_page_actions_change_settings(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    run = handlers(engine)
    assert [run["on_format"](f)["visible"]
            for f in ("same", "png", "jpeg")] == [True, False, True]
    typed, picked = tmp_path / "typed", tmp_path / "picked"
    assert run["on_folder"](str(typed)) == str(typed.resolve())
    monkeypatch.setattr(webui, "pick_folder", lambda _: str(picked))
    assert run["on_browse"]() == str(picked.resolve())
    assert engine.output_dir == picked.resolve()


def test_set_folder_applies_or_keeps_old(engine: pipeline.Engine,
                                         tmp_path: Path) -> None:
    target = tmp_path / "chosen"
    assert webui.set_folder(engine, str(target)) == str(target.resolve())
    afile = tmp_path / "f.txt"
    afile.write_text("x")
    with pytest.warns(UserWarning):
        assert webui.set_folder(engine, str(afile)) == str(target.resolve())


@pytest.mark.parametrize("stdout, expected", [("picked\n", "picked"),
                                              ("\n", None)])
def test_browse_folder_uses_dialog_result(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch, stdout: str,
        expected: str | None) -> None:
    stdout = stdout.replace("picked", str(tmp_path / "picked"))

    def fake_run(*_: object, **__: object) -> Any:
        return webui.subprocess.CompletedProcess([], 0, stdout, "")

    monkeypatch.setattr(webui.subprocess, "run", fake_run)
    before = str(engine.output_dir)
    result = webui.browse_folder(engine)
    if expected is None:
        assert result == before
    else:
        assert result == str((tmp_path / "picked").resolve())


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def local_port(tmp_path: Path,
               monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    port = free_port()
    launch = gr.Blocks.launch
    running = []

    def launch_in_background(demo: gr.Blocks, **kwargs: Any) -> None:
        running.append(demo)
        launch(demo, prevent_thread_lock=True, quiet=True, **kwargs)

    monkeypatch.setattr(gr.Blocks, "launch", launch_in_background)
    monkeypatch.setattr(sys, "argv", [
        "tracewipe-web", "--no-browser", "--port", str(port),
        "--output-dir", str(tmp_path / "output")])
    try:
        assert webui.main() == 0
        yield port
    finally:
        for demo in running:
            demo.close(verbose=False)


def post_folder(port: int, host: str, folder: Path) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request("POST", "/gradio_api/call/set_folder",
                     json.dumps({"data": [str(folder)]}),
                     {"Host": f"{host}:{port}",
                      "Origin": f"http://{host}:{port}",
                      "Content-Type": "application/json"})
        return conn.getresponse().status
    finally:
        conn.close()


@pytest.mark.parametrize("host", ["evil.example", "localhost.evil.example",
                                  "127.0.0.1.evil.example", "192.0.2.1"])
def test_local_interface_refuses_other_host_names(
        local_port: int, tmp_path: Path, host: str) -> None:
    assert post_folder(local_port, host, tmp_path / "other") == 400
    assert not (tmp_path / "other").exists()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_local_interface_accepts_local_host_names(
        local_port: int, tmp_path: Path, host: str) -> None:
    assert post_folder(local_port, host, tmp_path / "other") == 200


def test_network_interface_accepts_any_host_name(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}
    monkeypatch.setattr(gr.Blocks, "launch",
                        lambda demo, **kwargs: seen.update(kwargs))
    monkeypatch.setattr(sys, "argv", [
        "tracewipe-web", "--no-browser", "--host", "0.0.0.0",
        "--output-dir", str(tmp_path / "output")])
    assert webui.main() == 0
    assert seen["server_name"] == "0.0.0.0"
    assert [m.cls for m in seen["app_kwargs"]["middleware"]] == [
        webui.SameOrigin, webui.UploadLimit]


def launch_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                   host: str) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(gr.Blocks, "launch",
                        lambda demo, **kwargs: seen.update(kwargs))
    monkeypatch.setattr(sys, "argv", [
        "tracewipe-web", "--no-browser", "--host", host,
        "--output-dir", str(tmp_path / "output")])
    assert webui.main() == 0
    return seen


@pytest.mark.parametrize(("host", "address"), [
    ("::1", "[::1]"), ("[::1]", "[::1]"), ("0:0:0:0:0:0:0:1", "[::1]"),
    ("127.0.0.1", "127.0.0.1"), ("127.0.0.2", "127.0.0.2"),
    ("LOCALHOST", "localhost"), ("", "127.0.0.1")])
def test_every_local_address_is_guarded(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str,
        address: str) -> None:
    seen = launch_options(tmp_path, monkeypatch, host)
    assert seen["server_name"] == address
    guard = seen["app_kwargs"]["middleware"][0]
    assert guard.cls is webui.TrustedHostMiddleware
    assert address in guard.kwargs["allowed_hosts"]
    assert "*" not in guard.kwargs["allowed_hosts"]


@pytest.mark.parametrize(("host", "address"), [
    ("192.0.2.1", "192.0.2.1"), ("2001:db8::1", "[2001:db8::1]"),
    ("[2001:db8::1]", "[2001:db8::1]"), ("my-pc", "my-pc")])
def test_network_addresses_accept_other_host_names(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str,
        address: str) -> None:
    seen = launch_options(tmp_path, monkeypatch, host)
    assert seen["server_name"] == address
    assert [m.cls for m in seen["app_kwargs"]["middleware"]] == [
        webui.SameOrigin, webui.UploadLimit]


@pytest.mark.parametrize("host", ["::", "[::]"])
def test_unspecified_ipv6_address_is_refused(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], host: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        launch_options(tmp_path, monkeypatch, host)
    assert stopped.value.code == 2
    assert "0.0.0.0" in capsys.readouterr().err
    assert not (tmp_path / "output").exists()


def request(port: int, method: str, path: str, body: str | None = None,
            **headers: str) -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request(method, path, body, {
            key.replace("_", "-"): value for key, value in headers.items()})
        response = conn.getresponse()
        response.read()
        return response
    finally:
        conn.close()


@pytest.mark.parametrize("origin", [
    "https://evil.example", "null", "http://127.0.0.1:1",
    "http://127.0.0.1.evil.example"])
def test_requests_from_other_websites_are_refused(
        local_port: int, tmp_path: Path, origin: str) -> None:
    folder = tmp_path / "other"
    body = json.dumps({"data": [str(folder)]})
    for method, path in [("POST", "/gradio_api/call/set_folder"),
                         ("POST", "/gradio_api/upload"),
                         ("GET", "/config")]:
        response = request(local_port, method, path, body, Origin=origin,
                           Content_Type="application/json")
        assert response.status == 403
    assert not folder.exists()


def test_interface_cannot_be_framed(local_port: int) -> None:
    response = request(local_port, "GET", "/")
    assert response.status == 200
    assert response.getheader("X-Frame-Options") == "DENY"
    assert response.getheader("Content-Security-Policy") == (
        "frame-ancestors 'none'")


def upload(port: int, size: int) -> http.client.HTTPResponse:
    body = ('--b\r\nContent-Disposition: form-data; name="files"; '
            'filename="private.txt"\r\n\r\n' + "x" * size
            + "\r\n--b--\r\n")
    return request(port, "POST", "/gradio_api/upload", body,
                   Content_Type="multipart/form-data; boundary=b")


def test_uploads_stay_in_the_working_folder(
        local_port: int, tmp_path: Path) -> None:
    assert upload(local_port, 10).status == 200
    folder = Path(os.environ["GRADIO_TEMP_DIR"])
    assert folder.name == "uploads"
    assert folder.parent.name.startswith(pipeline.WORK_PREFIX)
    assert [p.name for p in folder.rglob("*") if p.is_file()] == [
        "private.txt"]
    assert not (tmp_path / "gradio").exists()


def test_uploads_stop_at_the_storage_limit(
        local_port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "MAX_STORED", 5000)
    assert upload(local_port, 3000).status == 200
    assert upload(local_port, 3000).status == 413
    assert upload(local_port, 100).status == 200
    assert request(local_port, "GET", "/config").status == 200


def test_uploads_make_room_by_dropping_finished_results(
        engine: pipeline.Engine, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "p.jpg"
    src.write_bytes(jpeg_with_exif())
    done = pipeline.clean_file(engine, src, "p.jpg")
    monkeypatch.setattr(pipeline, "MAX_STORED",
                        pipeline.stored_bytes(engine.work_dir))
    seen = []

    async def accept(*_: Any) -> None:
        seen.append("accepted")

    scope = {"type": "http", "method": "POST", "path": "/gradio_api/upload",
             "headers": [(b"content-length", b"100")]}
    asyncio.run(webui.UploadLimit(accept, engine)(scope, None, None))
    assert seen == ["accepted"]
    assert not done.download.exists() and done.saved.is_file()


def test_uploads_need_a_known_size(local_port: int) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", local_port, timeout=30)
    try:
        conn.request("POST", "/gradio_api/upload", iter([b"x"]),
                     {"Content-Type": "multipart/form-data; boundary=b"},
                     encode_chunked=True)
        assert conn.getresponse().status == 411
    finally:
        conn.close()


def test_uploads_in_progress_count_towards_the_limit(
        engine: pipeline.Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "MAX_STORED", 100)
    scope = {"type": "http", "method": "POST", "path": "/gradio_api/upload",
             "headers": [(b"content-length", b"60")]}
    seen: list[int] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.start":
            seen.append(message["status"])

    async def nested(*_: Any) -> None:
        await limit(scope, receive, send)
        raise RuntimeError("disconnected")

    async def accept(*_: Any) -> None:
        seen.append(200)

    limit = webui.UploadLimit(nested, engine)
    with pytest.raises(RuntimeError):
        asyncio.run(limit(scope, receive, send))
    limit.app = accept
    asyncio.run(limit(scope, receive, send))
    assert seen == [413, 200]


def test_waiting_jobs_are_limited(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sizes = []
    queue = gr.Blocks.queue

    def spy(demo: gr.Blocks, **kwargs: Any) -> gr.Blocks:
        sizes.append(kwargs.get("max_size"))
        return queue(demo, **kwargs)

    monkeypatch.setattr(gr.Blocks, "queue", spy)
    launch_options(tmp_path, monkeypatch, "127.0.0.1")
    assert sizes[-1] == webui.MAX_WAITING == 20


@pytest.mark.parametrize("host", [
    "127.0.0.1", "127.0.0.2", "::1", "localhost", "0.0.0.0", "192.0.2.1",
    "my-pc"])
def test_every_address_refuses_other_websites(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    seen = launch_options(tmp_path, monkeypatch, host)
    assert webui.SameOrigin in [m.cls for m in
                                seen["app_kwargs"]["middleware"]]


def test_network_interface_needs_a_new_password_each_time(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    passwords = set()
    for _ in range(2):
        user, password = launch_options(tmp_path, monkeypatch,
                                        "192.0.2.1")["auth"]
        shown = capsys.readouterr().out
        assert user in shown and password in shown
        assert len(password) >= 20
        passwords.add(password)
    assert len(passwords) == 2
    assert launch_options(tmp_path, monkeypatch, "127.0.0.1")["auth"] is None


@pytest.fixture
def as_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(webui, "listen_address",
                        lambda host: ("127.0.0.1", False))
    monkeypatch.setattr(webui.secrets, "token_urlsafe",
                        lambda size: "secret-password")


def test_network_interface_answers_only_after_login(
        as_network: None, local_port: int) -> None:
    form = "application/x-www-form-urlencoded"
    for method, path in [("GET", "/config"), ("POST", "/gradio_api/upload"),
                         ("POST", "/gradio_api/call/on_text")]:
        assert request(local_port, method, path, "{}",
                       Content_Type="application/json").status == 401
    assert request(local_port, "POST", "/login",
                   "username=tracewipe&password=wrong",
                   Content_Type=form).status == 400
    signed_in = request(local_port, "POST", "/login",
                        "username=tracewipe&password=secret-password",
                        Content_Type=form)
    assert signed_in.status == 200
    cookie = "; ".join(value.split(";")[0] for value in
                       signed_in.headers.get_all("Set-Cookie"))
    assert request(local_port, "GET", "/config", Cookie=cookie).status == 200
