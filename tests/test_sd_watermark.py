import random
from pathlib import Path
import numpy as np
import pytest
from PIL import Image
from tracewipe import detect, pipeline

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
    assert any("SDXL invisible watermark likely" in f
               for f in flags_for(path))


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
