import io
import os
import shutil
import struct
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pytest
from PIL import Image, ImageCms
from tracewipe import clean_image, detect, pipeline
from samples import (jpeg_with_gps, jpeg_with_iptc, jpeg_with_segment,
                     stealth_png)


def rebuild(tmp_path: Path, img_path: Path, fmt: str) -> Path:
    out = tmp_path / f"out{clean_image.EXT[fmt]}"
    clean_image.rebuild(img_path, out, fmt, 95)
    return out


@pytest.mark.parametrize("data, expected", [
    (jpeg_with_gps(), ["GPS location embedded: -33.86000, -70.50000"]),
    (jpeg_with_iptc(), ["IPTC By-line: Jane Doe", "IPTC City: Utrecht"]),
], ids=["gps", "iptc"])
def test_location_and_author_are_found_and_removed(
        tmp_path: Path, data: bytes, expected: list[str]) -> None:
    src = tmp_path / "photo.jpg"
    src.write_bytes(data)
    out = tmp_path / "out.jpg"
    repo, _ = detect.load_repo(None)
    report = clean_image.clean_and_check(src, out, "jpeg", 95, repo)
    assert [line for line in report["before"]
            if line.startswith(("GPS", "IPTC"))] == expected
    assert report["after"] == []
    assert b"Jane Doe" not in out.read_bytes()


def test_rgb_transparency_key_becomes_alpha(tmp_path: Path) -> None:
    src = tmp_path / "key.png"
    img = Image.new("RGB", (4, 4), (10, 20, 30))
    img.putpixel((3, 3), (200, 200, 200))
    img.save(src, transparency=(10, 20, 30))
    with Image.open(rebuild(tmp_path, src, "png")) as out:
        rgba = out.convert("RGBA")
        assert rgba.getpixel((0, 0))[3] == 0
        assert rgba.getpixel((3, 3)) == (200, 200, 200, 255)


def test_grayscale_transparency_key_becomes_alpha(tmp_path: Path) -> None:
    src = tmp_path / "gray.png"
    img = Image.new("L", (4, 4), 7)
    img.putpixel((1, 1), 90)
    img.save(src, transparency=7)
    with Image.open(rebuild(tmp_path, src, "png")) as out:
        la = out.convert("LA")
        assert la.getpixel((0, 0))[1] == 0
        assert la.getpixel((1, 1)) == (90, 255)


def animated(path: Path, fmt: str, **kwargs: object) -> None:
    frames = [Image.new("RGB", (4, 4), (i * 80, 0, 0)) for i in range(3)]
    frames[0].save(path, fmt, save_all=True, append_images=frames[1:],
                   duration=[40, 80, 120], **kwargs)


@pytest.mark.parametrize("loop", [None, 0, 1, 3])
def test_gif_loop_count_and_timing_preserved(tmp_path: Path,
                                             loop: int | None) -> None:
    src = tmp_path / "anim.gif"
    animated(src, "GIF", **({} if loop is None else {"loop": loop}))
    with Image.open(src) as a, Image.open(rebuild(tmp_path, src,
                                                  "gif")) as b:
        assert a.info.get("loop") == b.info.get("loop")
        assert b.n_frames == 3
        durations = []
        for i in range(3):
            b.seek(i)
            durations.append(b.info["duration"])
        assert durations == [40, 80, 120]


def test_webp_loop_count_preserved(tmp_path: Path) -> None:
    src = tmp_path / "anim.webp"
    animated(src, "WEBP", loop=2, lossless=True)
    with Image.open(rebuild(tmp_path, src, "webp")) as out:
        assert out.info.get("loop") == 2
        assert out.n_frames == 3


def test_frame_pixel_limit(tmp_path: Path,
                           monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "big.png"
    Image.new("RGB", (20, 20)).save(src)
    monkeypatch.setattr(detect, "MAX_FRAME_PIXELS", 100)
    with pytest.raises(ValueError, match="too large"):
        rebuild(tmp_path, src, "png")


def test_only_kept_frames_count_toward_limits(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "anim.gif"
    animated(src, "GIF")
    monkeypatch.setattr(clean_image, "MAX_FRAMES", 1)
    with Image.open(rebuild(tmp_path, src, "png")) as out:
        assert out.size == (4, 4)
    with pytest.raises(ValueError, match="too many frames"):
        rebuild(tmp_path, src, "gif")
    monkeypatch.setattr(clean_image, "MAX_FRAMES", 1000)
    monkeypatch.setattr(clean_image, "MAX_TOTAL_PIXELS", 40)
    with pytest.raises(ValueError, match="decoded pixels"):
        rebuild(tmp_path, src, "gif")


@pytest.mark.parametrize("fmt", ["BMP", "GIF", "TIFF"])
def test_metadata_free_image_reports_clean(tmp_path: Path,
                                           fmt: str) -> None:
    path = tmp_path / f"plain.{fmt.lower()}"
    Image.new("RGB", (8, 8), "red").save(path, fmt)
    repo, _ = detect.load_repo(None)
    report = detect.analyse(path, repo, None, False)
    assert clean_image.summary(report) == (False, [])


def no_hard_links(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> None:
        raise OSError("operation not supported")

    monkeypatch.setattr(clean_image.os, "link", fail)
    monkeypatch.setattr(clean_image.shutil, "copyfileobj", fail)


@pytest.mark.parametrize("system", sorted({"posix", os.name}))
def test_publish_without_hard_links_is_all_or_nothing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        system: str) -> None:
    tmp = tmp_path / ".pending.jpg"
    dest = tmp_path / "out.jpg"
    tmp.write_bytes(b"complete-output")
    no_hard_links(monkeypatch)
    monkeypatch.setattr(clean_image.os, "name", system)
    clean_image.publish(tmp, dest)
    assert dest.read_bytes() == b"complete-output"
    assert not tmp.exists()


def test_failed_publish_leaves_no_empty_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp = tmp_path / ".pending.jpg"
    dest = tmp_path / "out.jpg"
    tmp.write_bytes(b"new")
    no_hard_links(monkeypatch)

    def fail(*_: object) -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(clean_image.os, "replace", fail)
    monkeypatch.setattr(clean_image.os, "name", "posix")
    with pytest.raises(OSError, match="disk failure"):
        clean_image.publish(tmp, dest)
    assert not dest.exists()
    assert tmp.read_bytes() == b"new"


@pytest.mark.parametrize("system", sorted({"posix", os.name}))
def test_publish_without_hard_links_never_overwrites(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        system: str) -> None:
    tmp = tmp_path / ".pending.jpg"
    dest = tmp_path / "out.jpg"
    tmp.write_bytes(b"new")
    dest.write_bytes(b"old")
    no_hard_links(monkeypatch)
    monkeypatch.setattr(clean_image.os, "name", system)
    with pytest.raises(OSError):
        clean_image.publish(tmp, dest)
    assert dest.read_bytes() == b"old"


def rendered(path: Path) -> list[bytes]:
    with Image.open(path) as img:
        out = []
        for index in range(img.n_frames):
            img.seek(index)
            out.append(img.convert("RGBA").tobytes())
    return out


def moving_dot(path: Path, fmt: str, **kwargs: object) -> None:
    frames = []
    for x in (0, 3, 6):
        frame = Image.new("RGBA", (9, 3), (0, 0, 0, 0))
        frame.paste((255, 0, 0, 255), (x, 0, x + 1, 3))
        frames.append(frame)
    frames[0].save(path, fmt, save_all=True, append_images=frames[1:],
                   duration=[40, 80, 120], loop=0, **kwargs)


@pytest.mark.parametrize("disposal", [2, 3])
def test_transparent_gif_renders_the_same(tmp_path: Path,
                                          disposal: int) -> None:
    src = tmp_path / "moving.gif"
    moving_dot(src, "GIF", disposal=disposal)
    out = rebuild(tmp_path, src, "gif")
    assert rendered(out) == rendered(src)


def colorful_gif(path: Path, count: int, colors: int) -> None:
    rng = np.random.default_rng(1)
    frames = []
    for _ in range(count):
        index = rng.integers(0, colors, (40, 40), dtype=np.uint8)
        index[:5, :5] = 0
        frame = Image.frombytes("P", (40, 40), index.tobytes())
        frame.putpalette(rng.integers(0, 256, colors * 3,
                                      dtype=np.uint8).tobytes())
        frames.append(frame)
    frames[0].save(path, save_all=True, append_images=frames[1:],
                   transparency=0, disposal=2, duration=50)


@pytest.mark.parametrize("count", [1, 3])
@pytest.mark.parametrize("colors", [2, 40, 256])
def test_transparent_gif_keeps_its_colors(tmp_path: Path, count: int,
                                          colors: int) -> None:
    src = tmp_path / "colors.gif"
    colorful_gif(src, count, colors)
    out = tmp_path / "out.gif"
    notes = clean_image.rebuild(src, out, "gif", 95)
    assert clean_image.COLORS_NOTE not in notes
    before, after = (np.array([np.frombuffer(f, np.uint8).reshape(-1, 4)
                               for f in rendered(p)]) for p in (src, out))
    assert (before[..., 3] == after[..., 3]).all()
    shown = before[..., 3] > 0
    assert (before[shown] == after[shown]).all()


@pytest.mark.parametrize("colors, noted", [(256, False), (300, True)])
@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_gif_that_loses_colors_comes_with_a_note(
        tmp_path: Path, mode: str, colors: int, noted: bool) -> None:
    src = tmp_path / "many.png"
    img = Image.new(mode, (colors, 1))
    for x in range(colors):
        img.putpixel((x, 0), (x % 256, x // 256, 9, 255)[:len(mode)])
    img.save(src)
    notes = clean_image.rebuild(src, tmp_path / "out.gif", "gif", 95)
    assert (clean_image.COLORS_NOTE in notes) is noted


def test_transparent_webp_has_no_ghosting(tmp_path: Path) -> None:
    src = tmp_path / "moving.webp"
    moving_dot(src, "WEBP", lossless=True)
    out = rebuild(tmp_path, src, "webp")
    assert [f[3::4] for f in rendered(out)] == [
        f[3::4] for f in rendered(src)]


def test_single_frame_gif_keeps_duration(tmp_path: Path) -> None:
    src = tmp_path / "one.gif"
    Image.new("RGB", (3, 3), "red").save(src, "GIF", duration=230)
    with Image.open(rebuild(tmp_path, src, "gif")) as img:
        assert img.info["duration"] == 230


def test_static_gif_gains_no_duration(tmp_path: Path) -> None:
    src = tmp_path / "plain.gif"
    Image.new("RGB", (3, 3), "red").save(src, "GIF")
    with Image.open(rebuild(tmp_path, src, "gif")) as img:
        assert not img.info.get("duration")


def test_cmyk_pixels_reach_their_profile_unconverted(
        monkeypatch: pytest.MonkeyPatch) -> None:
    modes: list[str] = []

    def transform(im: Image.Image, *_: object,
                  **__: object) -> Image.Image:
        modes.append(im.mode)
        return Image.new("RGB", im.size)

    monkeypatch.setattr(ImageCms, "ImageCmsProfile", lambda _: None)
    monkeypatch.setattr(ImageCms, "profileToProfile", transform)
    img = Image.new("CMYK", (2, 2))
    img.info["icc_profile"] = b"profile"
    assert clean_image.to_srgb(img).mode == "RGB"
    assert modes == ["CMYK"]


def gray_profile(gamma: float) -> bytes:
    curve = b"curv" + struct.pack(">IIHH", 0, 1, round(gamma * 256), 0)
    white = b"XYZ " + struct.pack(">Iiii", 0, 63190, 65536, 54061)
    head = struct.pack(">I4sI", 0, b"lcms", 0x02100000) + b"mntrGRAYXYZ "
    head = head.ljust(36, b"\0") + b"acsp"
    head = head.ljust(68, b"\0") + struct.pack(">iii", 63190, 65536, 54061)
    head = head.ljust(128, b"\0")
    table = struct.pack(">I4sII4sII", 2, b"wtpt", 156, 20,
                        b"kTRC", 176, 16)
    data = head + table + white + curve
    return struct.pack(">I", len(data)) + data[4:]


@pytest.mark.parametrize("mode", ["L", "LA", "I;16"])
def test_gray_color_profile_is_applied(tmp_path: Path, mode: str) -> None:
    src = tmp_path / "gray.png"
    img = Image.new("L", (4, 4), 128)
    if mode == "LA":
        img.putalpha(200)
    if mode == "I;16":
        img = Image.fromarray(np.full((4, 4), 128 * 257, "<u2"))
    img.save(src, icc_profile=gray_profile(1.8))
    with Image.open(rebuild(tmp_path, src, "png")) as out:
        assert out.mode == ("LA" if mode == "LA" else "L")
        assert out.getpixel((0, 0)) == pytest.approx(
            (147, 200) if mode == "LA" else 147, abs=1)
        assert "icc_profile" not in out.info


def test_single_frame_gif_keeps_loop(tmp_path: Path) -> None:
    src = tmp_path / "still.gif"
    Image.new("P", (4, 4), 0).save(src, loop=1)
    with Image.open(rebuild(tmp_path, src, "gif")) as out:
        assert out.info.get("loop") == 1


def test_rotated_animated_webp_turns_every_frame(tmp_path: Path) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6
    src = tmp_path / "moving.webp"
    moving_dot(src, "WEBP", lossless=True, exif=exif)
    with Image.open(rebuild(tmp_path, src, "webp")) as img:
        assert img.n_frames == 3
        assert img.size == (3, 9)


def test_overlapping_cleans_never_score_synthid(tmp_path: Path) -> None:
    scored: list[str] = []
    waiting = threading.Event()
    first_done = threading.Event()

    def strip(src: Path, out: Path, **_: object) -> None:
        if not waiting.is_set():
            waiting.set()
            time.sleep(0.3)
        else:
            first_done.wait(2)
        repo.run_synthid_score(src)
        shutil.copyfile(src, out)

    def score(path: Path) -> None:
        scored.append(path.name)

    repo = SimpleNamespace(clean_image=strip, run_synthid_score=score)
    src = tmp_path / "a.png"
    Image.new("RGB", (8, 8)).save(src)

    def work(n: int) -> None:
        clean_image.clean(src, tmp_path / f"out{n}.png", "png", 95, repo)

    first = threading.Thread(target=work, args=(1,))
    second = threading.Thread(target=work, args=(2,))
    first.start()
    waiting.wait(5)
    second.start()
    first.join(10)
    first_done.set()
    second.join(10)
    assert scored == []
    assert repo.run_synthid_score is score


@pytest.mark.parametrize("mode,hidden,visible", [
    ("RGBA", (200, 10, 20, 0), (200, 10, 20, 1)),
    ("LA", (200, 0), (200, 1))])
def test_colors_under_transparent_pixels_are_removed(
        tmp_path: Path, mode: str, hidden: tuple[int, ...],
        visible: tuple[int, ...]) -> None:
    src = tmp_path / "erased.png"
    img = Image.new(mode, (8, 8), hidden)
    img.putpixel((1, 1), visible)
    img.save(src)
    out = tmp_path / "out.png"
    notes = clean_image.rebuild(src, out, "png", 95)
    with Image.open(out) as result:
        assert result.getpixel((0, 0)) == (0,) * len(hidden)
        assert result.getpixel((1, 1)) == visible
    assert clean_image.TRANSPARENT_NOTE in notes


def deep_gray(path: Path, dtype: str = "<u2", **options: object) -> Path:
    row = np.linspace(0, 65535, 256).astype(dtype)
    Image.fromarray(np.tile(row, (64, 1))).save(path, **options)
    return path


def srgb_profile() -> bytes:
    return ImageCms.ImageCmsProfile(
        ImageCms.createProfile("sRGB")).tobytes()


def is_gradient(path: Path) -> bool:
    with Image.open(path) as im:
        row = np.asarray(im.convert("L") if im.mode != "I;16" else im)[0]
    top = 65535 if row.dtype == np.uint16 else 255
    wanted = np.linspace(0, top, 256)
    return bool(np.abs(row.astype(float) - wanted).max() < top * 0.03)


@pytest.mark.parametrize("name, dtype, fmt, profile", [
    ("a.png", "<u2", "png", True), ("a.png", "<u2", "jpeg", False),
    ("a.png", "<u2", "webp", False), ("a.tif", "<u2", "tiff", True)])
def test_deep_gray_images_are_scaled_with_a_note(
        tmp_path: Path, name: str, dtype: str, fmt: str,
        profile: bool) -> None:
    options = {"icc_profile": srgb_profile()} if profile else {}
    src = deep_gray(tmp_path / name, dtype, **options)
    out = tmp_path / f"out{clean_image.EXT[fmt]}"
    assert clean_image.DEPTH_NOTE in clean_image.rebuild(src, out, fmt, 95)
    assert is_gradient(out)


@pytest.mark.parametrize("name, dtype, fmt", [
    ("a.png", "<u2", "png"), ("a.tif", "<u2", "tiff"),
    ("a.tif", ">u2", "tiff")])
def test_deep_gray_images_keep_their_depth(tmp_path: Path, name: str,
                                           dtype: str, fmt: str) -> None:
    src = deep_gray(tmp_path / name, dtype)
    out = tmp_path / f"out{clean_image.EXT[fmt]}"
    assert clean_image.rebuild(src, out, fmt, 95) == []
    with Image.open(src) as before, Image.open(out) as after:
        assert np.array_equal(np.asarray(before), np.asarray(after))


@pytest.mark.parametrize("dtype", ["float32", "int32"])
def test_images_that_would_lose_their_values_are_refused(
        tmp_path: Path, dtype: str) -> None:
    src = tmp_path / "a.tif"
    Image.fromarray(np.ones((8, 8), dtype)).save(src)
    with pytest.raises(ValueError, match="32-bit"):
        clean_image.rebuild(src, tmp_path / "out.tif", "tiff", 95)


def test_deep_gray_preview_and_hash_show_the_picture(tmp_path: Path) -> None:
    src = deep_gray(tmp_path / "a.png")
    preview = pipeline.make_preview(src, tmp_path / "preview", True)
    assert is_gradient(preview)
    small = tmp_path / "small.png"
    with Image.open(src) as im:
        detect.eight_bit(im).save(small)
    hashes = [detect.analyse(p, None, None, False)["pixels"][
        "perceptual_hash"] for p in (src, small)]
    assert hashes[0] == hashes[1]


def test_structure_findings_are_listed_once(tmp_path: Path) -> None:
    src = tmp_path / "a.jpg"
    src.write_bytes(jpeg_with_segment(0xE5, b"private-data") + b"tail")
    before = clean_image.clean_and_check(
        src, tmp_path / "out.jpg", "jpeg", 95, None)["before"]
    assert sum("APP5" in line for line in before) == 1
    assert sum("after" in line for line in before) == 1


def deep_color_png() -> bytes:
    def chunk(name: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + name + data
                + struct.pack(">I", zlib.crc32(name + data)))

    row = b"\0" + struct.pack(">HHH", 1007, 300, 40000) * 16
    return (b"\x89PNG\r\n\x1a\n" + chunk(
        b"IHDR", struct.pack(">IIBBBBB", 16, 16, 16, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * 16)) + chunk(b"IEND", b""))


def test_deep_color_images_come_with_a_note(tmp_path: Path) -> None:
    src = tmp_path / "deep.png"
    src.write_bytes(deep_color_png())
    assert clean_image.rebuild(src, tmp_path / "out.png", "png", 95) == [
        clean_image.DEPTH_NOTE]
    Image.new("RGB", (16, 16)).save(src)
    assert clean_image.rebuild(src, tmp_path / "out.png", "png", 95) == []


def test_damaged_animation_is_named_as_damaged(tmp_path: Path) -> None:
    src = tmp_path / "damaged.gif"
    Image.new("P", (8, 8)).save(src)
    src.write_bytes(src.read_bytes()[:-1] + b"!")
    with pytest.raises(ValueError, match="damaged"):
        clean_image.rebuild(src, tmp_path / "out.gif", "gif", 95)

@pytest.mark.parametrize("mark", detect.STEALTH_MARKS)
def test_prompt_hidden_in_the_lowest_bits_is_removed(tmp_path: Path,
                                                     mark: bytes) -> None:
    src, out = tmp_path / "a.png", tmp_path / "b.png"
    src.write_bytes(stealth_png(mark))
    repo = detect.load_repo(None)[0]
    rep = clean_image.clean_and_check(src, out, "png", 95, repo)
    assert any(mark.decode() in line for line in rep["before"])
    assert rep["after"] == []
    with Image.open(src) as a, Image.open(out) as b:
        before, after = np.asarray(a).astype(int), np.asarray(b).astype(int)
    assert before.shape == after.shape
    assert np.abs(before - after).max() <= 1
    assert not detect.stealth_mark(Image.fromarray(after.astype(np.uint8)))


def test_transparent_pixels_hold_no_part_of_a_hidden_prompt() -> None:
    with Image.open(io.BytesIO(stealth_png(b"stealth_pnginfo"))) as im:
        pixels = np.array(im)
    pixels[..., 3] &= 1
    cleaned = clean_image.without_stealth(Image.fromarray(pixels))[0]
    assert not np.asarray(cleaned)[..., 3].any()



def test_quality_changes_the_jpeg(tmp_path: Path) -> None:
    src = tmp_path / "a.png"
    Image.effect_noise((64, 64), 50).convert("RGB").save(src)
    sizes = []
    for quality in (20, 95):
        out = tmp_path / f"{quality}.jpg"
        clean_image.rebuild(src, out, "jpeg", quality)
        sizes.append(out.stat().st_size)
    assert sizes[0] < sizes[1]
