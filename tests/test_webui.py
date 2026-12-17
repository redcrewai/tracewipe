import os
import re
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
    return pipeline.load_engine(tmp_path / "out", None)


def view(outputs: list[Any]) -> dict[str, Any]:
    return dict(zip(VIEW, outputs[2:], strict=True))


def test_build_app(engine: pipeline.Engine) -> None:
    demo = webui.build_app(engine)
    assert isinstance(demo, gr.Blocks)
    assert demo.analytics_enabled is False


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
    assert "https://redcrew.ai" in page
    assert "files you own or have the right to change" in webui.NOTES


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
