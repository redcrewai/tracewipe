import io
import struct
from pathlib import Path
import pytest
from PIL import Image, ImageCms, PngImagePlugin
from tracewipe import clean_image, containers
from samples import jpeg_with_exif, webp_with_frame_data

PAYLOAD = b"PRIVATE_TRAILING_PAYLOAD\xff\xd9tail"
TRACKER = b"PRIVATE_TRACKING_ID"
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
HALF = len(SRGB) // 2


def pixels(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as img:
        return img.convert("RGB").tobytes()


@pytest.mark.parametrize("progressive", [False, True])
def test_jpeg_strip_removes_segments_and_trailing_data(
        progressive: bool) -> None:
    data = jpeg_with_exif(progressive) + PAYLOAD
    before = containers.jpeg_residuals(data)
    assert before is not None
    assert any("APP1" in line for line in before)
    assert any("comment" in line for line in before)
    assert any("after the end" in line for line in before)
    stripped = containers.strip_jpeg(data)
    assert stripped is not None
    assert b"PRIVATE_TRAILING_PAYLOAD" not in stripped
    assert containers.jpeg_residuals(stripped) == []
    assert pixels(stripped) == pixels(data)


def segment(marker: int, payload: bytes) -> bytes:
    return (bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, "big")
            + payload)


def icc(seq: int, count: int, body: bytes) -> bytes:
    return segment(0xE2, b"ICC_PROFILE\x00" + bytes([seq, count]) + body)


def plain_jpeg(extra: bytes) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "JPEG")
    data = buf.getvalue()
    return data[:2] + extra + data[2:]


JFIF = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"


@pytest.mark.parametrize("extra, kept", [
    (icc(1, 1, SRGB), True),
    (icc(1, 2, SRGB[:HALF]) + icc(2, 2, SRGB[HALF:]), True),
    (icc(1, 1, TRACKER), False),
    (icc(1, 1, SRGB + TRACKER), False),
    (icc(1, 2, SRGB[:HALF]), False),
    (icc(1, 2, SRGB[:HALF]) + icc(1, 2, SRGB[:HALF])
     + icc(2, 2, SRGB[HALF:]), False),
    (icc(1, 2, SRGB[:HALF]) + icc(2, 3, SRGB[HALF:]), False),
], ids=["one-chunk", "two-chunks", "fake", "padded", "missing",
        "duplicate", "count-mismatch"])
def test_jpeg_icc_profile_kept_only_when_valid(extra: bytes,
                                               kept: bool) -> None:
    data = plain_jpeg(extra)
    found = containers.jpeg_residuals(data)
    assert found is not None
    assert (found == []) is kept
    stripped = containers.strip_jpeg(data)
    assert stripped is not None
    assert TRACKER not in stripped
    assert (b"ICC_PROFILE" in stripped) is kept
    with Image.open(io.BytesIO(stripped)) as img:
        img.load()
        assert img.info.get("icc_profile") == (SRGB if kept else None)


@pytest.mark.parametrize("extra", [
    segment(0xE0, JFIF + TRACKER),
    segment(0xE0, b"JFXX\x00\x10" + TRACKER),
    segment(0xEE, b"Adobe" + TRACKER),
], ids=["jfif-padded", "jfxx", "adobe-padded"])
def test_jpeg_app_segments_must_match_their_format(extra: bytes) -> None:
    data = plain_jpeg(extra)
    assert containers.jpeg_residuals(data)
    stripped = containers.strip_jpeg(data)
    assert stripped is not None
    assert TRACKER not in stripped
    assert containers.jpeg_residuals(stripped) == []


def test_jpeg_parser_rejects_truncated_data() -> None:
    data = jpeg_with_exif()
    assert containers.parse_jpeg(data[:len(data) // 2]) is None
    assert containers.strip_jpeg(b"not a jpeg") is None


def save(img: Image.Image, fmt: str, **kwargs: object) -> bytes:
    buf = io.BytesIO()
    img.save(buf, fmt, **kwargs)
    return buf.getvalue()


def test_residuals_flag_metadata_in_each_format() -> None:
    rgb = Image.new("RGB", (8, 8), (9, 9, 9))
    info = PngImagePlugin.PngInfo()
    info.add_text("Owner", "x")
    assert containers.residuals(save(rgb, "PNG", pnginfo=info)) == [
        "PNG chunk 'tEXt' (7 B)"]
    gif = save(rgb.convert("P"), "GIF", comment=b"hello")
    assert containers.residuals(gif) == ["GIF comment extension"]
    exif = Image.Exif()
    exif[0x0131] = "Editor"
    webp = save(rgb, "WEBP", exif=exif.tobytes())
    assert any("EXIF" in line for line in containers.residuals(webp))
    tiff = save(rgb, "TIFF", tiffinfo={305: "Editor"})
    assert any("305" in line for line in containers.residuals(tiff))
    assert containers.residuals(save(rgb, "BMP") + b"extra") == [
        "5 bytes after the end of the BMP image"]
    assert containers.residuals(b"unknown") is None


@pytest.mark.parametrize("fmt", sorted(clean_image.EXT))
def test_rebuilt_output_has_no_residuals(fmt: str, tmp_path: Path) -> None:
    src = tmp_path / "in.jpg"
    src.write_bytes(jpeg_with_exif() + PAYLOAD)
    out = tmp_path / f"out{clean_image.EXT[fmt]}"
    clean_image.rebuild(src, out, fmt, 90)
    assert containers.residuals(out.read_bytes()) == []


def test_webp_trailing_bytes_inside_riff_are_not_verified() -> None:
    data = bytearray(save(Image.new("RGB", (4, 4)), "WEBP") + b"HIDE")
    data[4:8] = (len(data) - 8).to_bytes(4, "little")
    assert containers.residuals(bytes(data)) is None


def test_webp_chunk_overrunning_riff_is_not_verified() -> None:
    data = bytearray(save(Image.new("RGB", (4, 4)), "WEBP"))
    data[16:20] = (len(data) * 2).to_bytes(4, "little")
    assert containers.residuals(bytes(data)) is None


def test_oversized_tiff_is_not_verified(
        monkeypatch: pytest.MonkeyPatch) -> None:
    data = save(Image.new("RGB", (100, 100)), "TIFF")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)
    assert containers.residuals(data) is None


def test_webp_without_chunks_has_no_residuals() -> None:
    assert containers.residuals(b"RIFF\x04\x00\x00\x00WEBP") == []


def test_bmp_payload_inside_declared_size_is_found() -> None:
    data = bytearray(save(Image.new("RGB", (40, 40), "red"), "BMP")
                     + b"HIDDEN_PAYLOAD_42")
    data[2:6] = len(data).to_bytes(4, "little")
    assert containers.bmp_residuals(bytes(data)) == [
        "17 bytes after the end of the BMP image"]


def test_bmp_shorter_than_its_pixel_data_is_not_verified() -> None:
    data = bytearray(save(Image.new("RGB", (40, 40), "red"), "BMP")[:-30])
    data[2:6] = len(data).to_bytes(4, "little")
    assert containers.bmp_residuals(bytes(data)) is None


def two_page_tiff(artist: bytes, linked: bool = True) -> bytes:
    text = artist + b"\x00"
    pad = b"\x00" * (len(text) % 2)
    first_ifd = 10 + len(text) + len(pad)
    second_ifd = first_ifd + 2 + 9 * 12 + 4

    def ifd(pixel: int, extra: list[tuple[int, int, int, int]],
            following: int) -> bytes:
        entries = sorted([(256, 3, 1, 1), (257, 3, 1, 1), (258, 3, 1, 8),
                          (259, 3, 1, 1), (262, 3, 1, 1), (273, 4, 1, pixel),
                          (277, 3, 1, 1), (278, 3, 1, 1), (279, 4, 1, 1)]
                         + extra)
        return (struct.pack("<H", len(entries))
                + b"".join(struct.pack("<HHII", *e) for e in entries)
                + struct.pack("<I", following))

    return (b"II*\x00" + struct.pack("<I", first_ifd) + b"\x10\x20" + text
            + pad + ifd(8, [], second_ifd if linked else 0)
            + ifd(9, [(315, 2, len(text), 10)], 0))


def test_tiff_data_outside_linked_structures_is_found() -> None:
    data = two_page_tiff(b"Jane Doe", linked=False)
    with Image.open(io.BytesIO(data)) as img:
        assert img.n_frames == 1
    found = containers.tiff_residuals(data)
    assert found is not None
    assert any("not referenced by the TIFF structure" in line
               for line in found)


@pytest.mark.parametrize("options", [
    {}, {"compression": "tiff_lzw"},
    {"save_all": True, "append_images": [Image.new("RGB", (8, 8), "blue")]},
], ids=["raw", "lzw", "multi-page"])
def test_pillow_written_tiff_has_no_residuals(
        options: dict[str, object]) -> None:
    data = save(Image.new("RGB", (64, 48), (90, 60, 30)), "TIFF", **options)
    assert containers.tiff_residuals(data) == []


def test_tiff_pointing_past_its_end_is_not_verified() -> None:
    data = bytearray(two_page_tiff(b"Jane Doe"))
    data[4:8] = struct.pack("<I", len(data) + 100)
    assert containers.tiff_residuals(bytes(data)) is None


def test_tiff_tags_on_later_frames_are_found() -> None:
    data = two_page_tiff(b"Jane Doe")
    with Image.open(io.BytesIO(data)) as img:
        assert img.n_frames == 2
        assert 315 not in img.tag_v2
    found = containers.tiff_residuals(data)
    assert found is not None
    assert any("315" in line for line in found)


def test_webp_even_chunk_overrunning_riff_by_one_is_not_verified() -> None:
    body = b"WEBPVP8 " + (10).to_bytes(4, "little") + bytes(9)
    data = b"RIFF" + len(body).to_bytes(4, "little") + body
    assert containers.residuals(data) is None


def animated_gif() -> bytes:
    frames = [Image.new("P", (16, 16), i * 60) for i in range(2)]
    return save(frames[0], "GIF", save_all=True, append_images=frames[1:],
                loop=0, duration=100, transparency=0)


def test_pillow_animated_gif_has_no_residuals() -> None:
    assert containers.gif_residuals(animated_gif()) == []


def test_gif_extra_loop_sub_block_is_found() -> None:
    data = animated_gif()
    loop = data.find(b"NETSCAPE2.0") + 11
    sneaky = (data[:loop + 4] + b"\x10Author: Jane Doe"
              + data[loop + 4:])
    found = containers.gif_residuals(sneaky)
    assert found is not None
    assert any("NETSCAPE2.0" in line for line in found)


def test_gif_oversized_control_block_and_private_extension_found() -> None:
    data = animated_gif()
    gce = data.find(b"\x21\xf9\x04")
    padded = (data[:gce + 7] + b"\x05SECRT" + data[gce + 7:])
    found = containers.gif_residuals(padded)
    assert found is not None and found
    private = (data[:gce] + b"\x21\x42\x05SECRT\x00" + data[gce:])
    found = containers.gif_residuals(private)
    assert found is not None
    assert any("0x42" in line for line in found)


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "P", "L", "1"])
def test_pillow_bmp_has_no_residuals(mode: str) -> None:
    data = save(Image.new(mode, (13, 7)), "BMP")
    assert containers.bmp_residuals(data) == []


def test_bmp_bytes_before_pixel_data_are_found() -> None:
    data = bytearray(save(Image.new("RGB", (8, 8), "red"), "BMP"))
    offset = int.from_bytes(data[10:14], "little")
    hidden = b"BMP_SECRET_PAYLOAD"
    data = data[:offset] + hidden + data[offset:]
    data[10:14] = (offset + len(hidden)).to_bytes(4, "little")
    data[2:6] = len(data).to_bytes(4, "little")
    found = containers.bmp_residuals(bytes(data))
    assert found is not None and found


def rle8_bmp(slack: bytes) -> bytes:
    pixels = b"\x02\x00\x00\x00\x02\x01\x00\x01" + slack
    palette = b"\x00\x00\xff\x00\xff\x00\x00\x00"
    header = struct.pack("<IiiHHIIiiII", 40, 2, 2, 1, 8, 1, len(pixels),
                         2835, 2835, 2, 0)
    offset = 14 + len(header) + len(palette)
    size = offset + len(pixels)
    return (b"BM" + struct.pack("<IHHI", size, 0, 0, offset) + header
            + palette + pixels)


def test_bmp_rle_slack_after_end_marker_is_found() -> None:
    with Image.open(io.BytesIO(rle8_bmp(b""))) as img:
        img.load()
    assert containers.bmp_residuals(rle8_bmp(b"")) == []
    found = containers.bmp_residuals(rle8_bmp(b"RLE_SECRET"))
    assert found is not None and found


def true_colour_bmp(colours_used: int, hidden: bytes) -> bytes:
    pixels = bytes(range(24))
    header = struct.pack("<IiiHHIIiiII", 40, 4, 2, 1, 24, 0, len(pixels),
                         2835, 2835, colours_used, 0)
    offset = 54 + len(hidden)
    return (b"BM" + struct.pack("<IHHI", offset + len(pixels), 0, 0, offset)
            + header + hidden + pixels)


@pytest.mark.parametrize("colours_used", [8, 100])
def test_true_colour_bmp_palette_count_does_not_hide_bytes(
        colours_used: int) -> None:
    data = true_colour_bmp(colours_used, b"BMP_SECRET_PAYLOAD" * 2)
    with Image.open(io.BytesIO(data)) as img:
        img.load()
    found = containers.bmp_residuals(data)
    assert found is not None
    assert any("before" in line or "between" in line for line in found)


def test_bmp_rle_runs_past_the_last_pixel_are_found() -> None:
    data = rle8_bmp(b"")
    end = data.rfind(b"\x00\x01")
    sneaky = bytearray(data[:end] + b"\x00\x08SECRET!!" + data[end:])
    sneaky[2:6] = len(sneaky).to_bytes(4, "little")
    with Image.open(io.BytesIO(bytes(sneaky))) as img:
        img.load()
    found = containers.bmp_residuals(bytes(sneaky))
    assert found is not None and found


def test_bmp_with_embedded_jpeg_is_not_verified() -> None:
    jpeg = save(Image.new("RGB", (4, 2), "red"), "JPEG")
    header = struct.pack("<IiiHHIIiiII", 40, 4, 2, 1, 0, 4, len(jpeg),
                         0, 0, 0, 0)
    data = (b"BM" + struct.pack("<IHHI", 54 + len(jpeg), 0, 0, 54)
            + header + jpeg)
    assert containers.bmp_residuals(data) is None


def build_tiff(entries: list[tuple[int, int, int, int]],
               blobs: dict[int, bytes]) -> bytes:
    entries = sorted(entries)
    pos = 8 + 2 + 12 * len(entries) + 4
    places = {}
    tail = b""
    for tag, blob in blobs.items():
        places[tag] = pos + len(tail)
        tail += blob
    ifd = struct.pack("<H", len(entries))
    for tag, typ, count, value in entries:
        if value < 0:
            value = places[-value]
        if typ == 3 and count == 1:
            ifd += struct.pack("<HHIHH", tag, typ, count, value, 0)
        else:
            ifd += struct.pack("<HHII", tag, typ, count, value)
    return b"II*\x00" + struct.pack("<I", 8) + ifd + bytes(4) + tail


def grey_tiff(extra: list[tuple[int, int, int, int]],
              blobs: dict[int, bytes]) -> bytes:
    entries = [(256, 3, 1, 2), (257, 3, 1, 2), (258, 3, 1, 8),
               (259, 3, 1, 1), (262, 3, 1, 1), (273, 4, 1, -1),
               (277, 3, 1, 1), (278, 3, 1, 2), (279, 4, 1, 4)]
    return build_tiff(entries + extra, {1: b"\x10\x20\x30\x40", **blobs})


def test_tiff_kept_tag_with_oversized_array_is_found() -> None:
    plain = grey_tiff([], {})
    assert containers.tiff_residuals(plain) == []
    secret = b"Author: Jane Doe" * 4
    data = grey_tiff([(280, 7, len(secret), -2)], {2: secret})
    with Image.open(io.BytesIO(data)) as img:
        img.load()
    found = containers.tiff_residuals(data)
    assert found is not None
    assert any("not referenced" in line for line in found)


def test_tiff_duplicate_tags_are_not_verified() -> None:
    data = grey_tiff([(282, 5, 1, -2), (282, 5, 1, -3)],
                     {2: struct.pack("<II", 72, 1),
                      3: struct.pack("<II", 96, 1)})
    with Image.open(io.BytesIO(data)) as img:
        img.load()
    assert containers.tiff_residuals(data) is None


def tiled_tiff(extra: bytes) -> bytes:
    tile = bytes(range(256))
    entries = [(256, 3, 1, 16), (257, 3, 1, 16), (258, 3, 1, 8),
               (259, 3, 1, 1), (262, 3, 1, 1), (277, 3, 1, 1),
               (322, 3, 1, 16), (323, 3, 1, 16), (324, 4, 1, -1),
               (325, 4, 1, len(tile) + len(extra))]
    return build_tiff(entries, {1: tile + extra})


def test_tiff_inflated_tile_byte_count_is_found() -> None:
    assert containers.tiff_residuals(tiled_tiff(b"")) == []
    data = tiled_tiff(b"TIFF_SECRET_PAYLOAD")
    with Image.open(io.BytesIO(data)) as img:
        img.load()
    found = containers.tiff_residuals(data)
    assert found is not None
    assert any("not referenced" in line for line in found)


def test_tiff_inflated_strip_byte_count_is_found() -> None:
    data = bytearray(save(Image.new("RGB", (8, 8), "red"), "TIFF")
                     + b"TIFF_SECRET_PAYLOAD")
    ifd = struct.unpack_from("<I", data, 4)[0]
    for k in range(struct.unpack_from("<H", data, ifd)[0]):
        field = ifd + 2 + 12 * k
        tag, typ = struct.unpack_from("<HH", data, field)
        if tag == 279:
            code = "<H" if typ == 3 else "<I"
            count = struct.unpack_from(code, data, field + 8)[0]
            struct.pack_into(code, data, field + 8, count + 19)
    with Image.open(io.BytesIO(bytes(data))) as img:
        img.load()
    found = containers.tiff_residuals(bytes(data))
    assert found is not None
    assert any("not referenced" in line for line in found)


def test_tiff_with_an_empty_tag_is_not_verified() -> None:
    tags = [(256, 3, 1, 1), (257, 3, 1, 1), (258, 3, 1, 8), (259, 3, 1, 1),
            (262, 3, 1, 1), (273, 4, 1, 8), (277, 3, 0, 0)]
    data = (b"II*\0" + struct.pack("<IH", 8, len(tags))
            + b"".join(struct.pack("<HHII", *tag) for tag in tags) + bytes(4))
    assert containers.residuals(data) is None


def test_jpeg_profile_is_kept_next_to_other_app2_data() -> None:
    profile = icc(1, 1, SRGB)
    data = plain_jpeg(segment(0xE2, b"MPF\x00" + TRACKER) + profile)
    found = containers.jpeg_residuals(data)
    assert found is not None and len(found) == 1
    assert containers.strip_jpeg(data) == plain_jpeg(profile)


@pytest.mark.parametrize("marker", [0x02, 0xC8, 0xDC, 0xDE, 0xDF, 0xF0,
                                    0xFD])
def test_unusual_jpeg_segments_are_reported_and_removed(marker: int) -> None:
    out = io.BytesIO()
    Image.new("RGB", (8, 8)).save(out, "JPEG")
    plain = out.getvalue()
    data = (plain[:2] + bytes([0xFF, marker, 0, 16]) + b"janedoe secret"
            + plain[2:])
    assert containers.jpeg_residuals(data) == [
        f"JPEG segment 0x{marker:02X} (18 B)"]
    assert containers.strip_jpeg(data) == plain


def test_webp_chunk_inside_a_frame_is_found() -> None:
    assert containers.residuals(webp_with_frame_data(b"")) == []
    chunk = b"SECR" + (12).to_bytes(4, "little") + b"JaneDoe12345"
    assert containers.residuals(webp_with_frame_data(chunk)) == [
        "WebP chunk 'SECR' (12 B)"]


@pytest.mark.parametrize("extra", [
    b"JaneDoe1", b"SECR" + (99).to_bytes(4, "little") + b"JaneDoe1"],
    ids=["loose bytes", "chunk too long"])
def test_webp_frame_that_does_not_add_up_is_not_verified(
        extra: bytes) -> None:
    assert containers.residuals(webp_with_frame_data(extra)) is None


@pytest.mark.parametrize("name", [b"VP8X", b"ANIM"])
def test_webp_header_chunk_with_extra_data_is_found(name: bytes) -> None:
    data = webp_with_frame_data(b"")
    start = data.index(name)
    size = int.from_bytes(data[start + 4:start + 8], "little")
    end = start + 8 + size
    data = (data[:start + 4] + (size + 8).to_bytes(4, "little")
            + data[start + 8:end] + b"JaneDoe1" + data[end:])
    data = data[:4] + (len(data) - 8).to_bytes(4, "little") + data[8:]
    assert containers.residuals(data) == [
        f"WebP chunk '{name.decode()}' with extra data (8 B)"]
