import random
from pathlib import Path
from typing import Any
import numpy as np
import pytest
from PIL import Image
from tracewipe import clean_image, detect, pipeline

pytestmark = pytest.mark.skipif(not detect.HAS_IMWATERMARK,
                                reason="optional SD decoder not installed")
SD_V1 = b"StableDiffusionV1"


@pytest.fixture
def engine(tmp_path: Path) -> pipeline.Engine:
    engine = pipeline.load_engine(tmp_path / "out", None, isolate=False)
    yield engine
    pipeline.close_engine(engine)


def picture(size: int) -> np.ndarray:
    rng = random.Random(23)
    pixels = bytes(rng.randrange(60, 200) for _ in range(size * size * 3))
    return np.frombuffer(pixels, np.uint8).reshape(size, size, 3).copy()


def marked(path: Path, bits: list[int], size: int = 512) -> Path:
    embed = detect._load_max_dct()(watermarks=bits, wmLen=len(bits))
    bgr = embed.encode(picture(size)[:, :, ::-1].copy())
    Image.fromarray(bgr[:, :, ::-1]).save(path, "PNG")
    return path


def sd_v1_bits() -> list[int]:
    return [int(b) for b in np.unpackbits(np.frombuffer(SD_V1, np.uint8))]


def flags_for(path: Path) -> list[str]:
    return detect.analyse(path, None, None, False)["privacy_flags"]


def test_stable_diffusion_mark_is_decoded(tmp_path: Path) -> None:
    path = marked(tmp_path / "sd.png", sd_v1_bits())
    report = detect.analyse(path, None, None, False)
    assert any("Stable Diffusion invisible watermark decoded" in f
               for f in report["privacy_flags"])
    assert report["verdict"]["ai_provenance_marks"] is True


def test_sdxl_mark_is_decoded(tmp_path: Path) -> None:
    path = marked(tmp_path / "sdxl.png", detect.SDXL_BITS)
    assert any("SDXL invisible watermark decoded" in f
               for f in flags_for(path))


@pytest.mark.parametrize("name", [m.name for m in detect.PIXEL_MARKS])
def test_every_known_mark_is_decoded(tmp_path: Path, name: str) -> None:
    mark = next(m for m in detect.PIXEL_MARKS if m.name == name)
    path = marked(tmp_path / "a.png", mark.bits)
    assert flags_for(path) == [f"{name} invisible watermark decoded"]


def damaged_bits(bits: list[int], wrong: int) -> list[int]:
    return [1 - b if i < wrong else b for i, b in enumerate(bits)]


@pytest.mark.parametrize("wrong, found", [(7, True), (8, False)])
def test_partly_damaged_mark_is_likely(tmp_path: Path, wrong: int,
                                       found: bool) -> None:
    path = marked(tmp_path / "a.png", damaged_bits(detect.SDXL_BITS, wrong))
    likely = "SDXL invisible watermark likely (85% bit match)"
    assert flags_for(path) == ([likely] if found else [])


def test_short_mark_must_match_completely(tmp_path: Path) -> None:
    path = marked(tmp_path / "a.png", damaged_bits(detect.SD_V2_BITS, 1))
    assert flags_for(path) == []


def test_narrow_image_is_not_run_rather_than_failed(tmp_path: Path) -> None:
    path = tmp_path / "narrow.png"
    Image.new("RGB", (7, 65536 // 4)).save(path)
    status = detect.analyse(path, None, None, False)["pixels"][
        "invisible_watermark"]
    assert status.startswith("skipped")


def test_unmarked_image_has_no_watermark_flag(tmp_path: Path) -> None:
    path = tmp_path / "plain.png"
    Image.fromarray(picture(512)).save(path, "PNG")
    report = detect.analyse(path, None, None, False)
    assert isinstance(report["pixels"]["invisible_watermark"], dict)
    assert not any("watermark" in f for f in report["privacy_flags"])


def test_small_image_is_not_run_rather_than_failed(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    path = tmp_path / "small.png"
    Image.fromarray(picture(120)).save(path, "PNG")
    status = detect.analyse(path, None, None, False)["pixels"][
        "invisible_watermark"]
    assert status.startswith("skipped")
    r = pipeline.clean_file(engine, path, "small.png")
    assert r.clean
    assert ("Stable Diffusion watermark decode", False) in r.layers


def test_surviving_mark_is_reported_still_present(
        engine: pipeline.Engine, tmp_path: Path) -> None:
    path = marked(tmp_path / "sd.png", sd_v1_bits())
    r = pipeline.clean_file(engine, path, "sd.png", "png")
    assert any("Stable Diffusion" in line for line in r.before)
    assert any("Stable Diffusion" in line for line in r.after)
    assert r.status == "residual"


@pytest.mark.parametrize("left, status", [
    (["SDXL invisible watermark likely (86% bit match)"], "residual"),
    ([], "clean")])
def test_pixel_mark_is_never_listed_as_removed(
        engine: pipeline.Engine, tmp_path: Path, left: list[str],
        status: str, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    path = marked(tmp_path / "a.png", detect.SDXL_BITS)
    analyse = detect.analyse

    def reread(src: Path, *args: Any) -> dict[str, Any]:
        rep = analyse(src, *args)
        if src != path:
            rep["privacy_flags"] = list(left)
        return rep

    monkeypatch.setattr(detect, "analyse", reread)
    r = pipeline.clean_file(engine, path, "a.png")
    assert (r.removed, r.after, r.status) == ([], left, status)
    assert (clean_image.MARK_UNREADABLE in r.notes) is (not left)
    copy = tmp_path / "b.png"
    rep = clean_image.clean_and_check(path, copy, "png", 95, None)
    clean_image._print_result(path, copy, "png", rep["notes"], rep["before"],
                              rep["after"], rep["unchecked"], 1, 1)
    out = capsys.readouterr().out
    assert "Removed (0)" in out and "\u2713 SDXL" not in out
    assert (clean_image.MARK_UNREADABLE in out) is (not left)


def animation(path: Path, *frames: Image.Image) -> Path:
    frames[0].save(path, "WEBP", save_all=True, lossless=True,
                   append_images=frames[1:])
    return path


def test_mark_on_a_later_frame_is_found(tmp_path: Path) -> None:
    plain = Image.fromarray(picture(512))
    with Image.open(marked(tmp_path / "sd.png", sd_v1_bits())) as mark:
        path = animation(tmp_path / "a.webp", plain, mark)
    report = detect.analyse(path, None, None, False)
    flags = [f for f in report["privacy_flags"] if "watermark" in f]
    assert len(flags) == 1 and flags[0].endswith("(frame 2)")
    assert report["verdict"]["ai_provenance_marks"] is True


def test_frames_over_the_limit_are_reported(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [Image.fromarray(np.roll(picture(300), n)) for n in range(4)]
    path = animation(tmp_path / "a.webp", *frames)
    report = detect.analyse(path, None, None, False)
    assert not any("frames" in u for u in detect.unchecked_layers(report))
    monkeypatch.setattr(detect, "MAX_LATER_PIXELS", 2 * 300 * 300)
    report = detect.analyse(path, None, None, False)
    assert ("Stable Diffusion watermark check covered 3 of 4 frames"
            in detect.unchecked_layers(report))
