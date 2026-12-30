import io
import struct
from PIL import Image, ImageCms, TiffTags

IMAGE_FORMATS = ("JPEG", "PNG", "WEBP", "GIF", "TIFF", "BMP")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM",
            b"sRGB", b"sBIT", b"pHYs", b"bKGD", b"acTL", b"fcTL", b"fdAT",
            b"cICP"}
SIGNATURES = (b"\xff\xd8", PNG_SIGNATURE, b"GIF8", b"RIFF", b"II*\x00",
              b"MM\x00*", b"BM")
MAX_PAGES = 2000
WEBP_KEEP = {b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF"}
WEBP_FRAME_KEEP = {b"VP8 ", b"VP8L", b"ALPH"}
WEBP_FIXED_SIZES = {b"VP8X": 10, b"ANIM": 6}
GIF_LOOP_APPS = {b"NETSCAPE2.0", b"ANIMEXTS1.0"}
TIFF_KEEP = {254, 255, 256, 257, 258, 259, 262, 266, 273, 274, 277, 278,
             279, 280, 281, 282, 283, 284, 296, 317, 318, 319, 320, 322,
             323, 324, 325, 338, 339, 340, 341, 530, 531, 532}
TIFF_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4,
                   10: 8, 11: 4, 12: 8, 13: 4}
TIFF_IFD_TAGS = {330, 34665, 34853, 40965}
TIFF_DATA_TAGS = {273: 279, 324: 325, 513: 514}
TIFF_SHAPE_TAGS = {256, 257, 258, 259, 277, 278, 284, 322, 323}
TIFF_PAGE_HEADERS = (b"II*\x00\x08\x00\x00\x00", b"MM\x00*\x00\x00\x00\x08")
JPEG_NO_LENGTH = {0x01, *range(0xD0, 0xD8)}
JPEG_KEEP = {*range(0xC0, 0xC8), *range(0xC9, 0xDC), 0xDD}


def _is_icc(payload: bytes) -> bool:
    return payload.startswith(b"ICC_PROFILE\x00") and len(payload) > 14


def _icc_valid(data: bytes, parts: list[tuple[int, int, int]]) -> bool:
    chunks = sorted((p[12], p[13], p[14:]) for p in
                    (data[start + 4:end] for marker, start, end in parts
                     if marker == 0xE2) if _is_icc(p))
    count = len(chunks)
    if [(seq, n) for seq, n, _ in chunks] != [
            (seq, count) for seq in range(1, count + 1)]:
        return False
    profile = b"".join(body for _, _, body in chunks)
    if not profile:
        return True
    if (len(profile) < 128 or profile[36:40] != b"acsp"
            or int.from_bytes(profile[:4], "big") != len(profile)):
        return False
    try:
        ImageCms.ImageCmsProfile(io.BytesIO(profile))
    except OSError:
        return False
    return True


def _jpeg_kept(payload: bytes, marker: int, icc_ok: bool) -> bool:
    if marker == 0xE0:
        return payload.startswith(b"JFIF\x00") and len(payload) == 14
    if marker == 0xE2:
        return icc_ok and _is_icc(payload)
    if marker == 0xEE:
        return payload.startswith(b"Adobe") and len(payload) == 12
    if marker == 0xDC:
        return len(payload) == 2
    return marker in JPEG_KEEP


def scan_end(data: bytes, pos: int) -> int | None:
    n = len(data)
    while True:
        pos = data.find(b"\xff", pos)
        if pos < 0 or pos + 1 >= n:
            return None
        nxt = data[pos + 1]
        if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
            pos += 2
        elif nxt == 0xFF:
            pos += 1
        else:
            return pos


def parse_jpeg(data: bytes) -> tuple[list[tuple[int, int, int]], int] | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    parts = [(0xD8, 0, 2)]
    i, n = 2, len(data)
    while i < n:
        if data[i] != 0xFF:
            return None
        start = i
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            return None
        marker = data[i]
        i += 1
        if marker == 0xD9:
            parts.append((marker, start, i))
            return parts, i
        if marker in JPEG_NO_LENGTH:
            parts.append((marker, start, i))
            continue
        if i + 2 > n:
            return None
        length = int.from_bytes(data[i:i + 2], "big")
        end = i + length
        if length < 2 or end > n:
            return None
        if marker == 0xDA:
            stop = scan_end(data, end)
            if stop is None:
                return None
            end = stop
        parts.append((marker, start, end))
        i = end
    return None


def jpeg_residuals(data: bytes) -> list[str] | None:
    parsed = parse_jpeg(data)
    if parsed is None:
        return None
    parts, eoi = parsed
    icc_ok = _icc_valid(data, parts)
    found = []
    for marker, start, end in parts:
        if _jpeg_kept(data[start + 4:end], marker, icc_ok):
            continue
        if marker == 0xFE:
            found.append(f"JPEG comment segment ({end - start} B)")
        elif not 0xE0 <= marker <= 0xEF:
            found.append(f"JPEG segment 0x{marker:02X} ({end - start} B)")
        else:
            ident = data[start + 4:start + 16].split(b"\x00")[0]
            label = ident.decode("latin1", "replace") or "unnamed"
            found.append(f"JPEG APP{marker - 0xE0} segment '{label}' "
                         f"({end - start} B)")
    if eoi < len(data):
        found.append(f"{len(data) - eoi:,} bytes after the end of the JPEG "
                     f"image")
    return found


def strip_jpeg(data: bytes) -> bytes | None:
    parsed = parse_jpeg(data)
    if parsed is None:
        return None
    parts, _ = parsed
    icc_ok = _icc_valid(data, parts)
    return b"".join(data[start:end] for marker, start, end in parts
                    if _jpeg_kept(data[start + 4:end], marker, icc_ok))


def png_residuals(data: bytes) -> list[str] | None:
    if not data.startswith(PNG_SIGNATURE):
        return None
    found = []
    i, n = 8, len(data)
    while i + 12 <= n:
        length = int.from_bytes(data[i:i + 4], "big")
        ctype = data[i + 4:i + 8]
        end = i + 12 + length
        if end > n:
            return None
        if ctype not in PNG_KEEP:
            found.append(f"PNG chunk '{ctype.decode('latin1', 'replace')}' "
                         f"({length:,} B)")
        i = end
        if ctype == b"IEND":
            if i < n:
                found.append(f"{n - i:,} bytes after the end of the PNG "
                             f"image")
            return found
    return None


def _gif_skip_blocks(data: bytes, i: int) -> int | None:
    n = len(data)
    while i < n:
        size = data[i]
        i += 1
        if size == 0:
            return i
        i += size
    return None


def gif_residuals(data: bytes) -> list[str] | None:
    if not data.startswith((b"GIF87a", b"GIF89a")) or len(data) < 13:
        return None
    found = []
    flags = data[10]
    i = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
    n = len(data)
    while i < n:
        block = data[i]
        if block == 0x3B:
            if i + 1 < n:
                found.append(f"{n - i - 1:,} bytes after the end of the GIF "
                             f"image")
            return found
        if block == 0x21 and i + 2 <= n:
            label = data[i + 1]
            nxt = _gif_skip_blocks(data, i + 2)
            if label == 0xFE:
                found.append("GIF comment extension")
            elif label == 0x01:
                found.append("GIF plain-text extension")
            elif label == 0xFF:
                app = data[i + 3:i + 14]
                name = app.decode("latin1", "replace").strip()
                if app not in GIF_LOOP_APPS:
                    found.append(f"GIF application extension '{name}'")
                elif nxt != i + 19 or data[i + 2] != 11 or (
                        data[i + 14:i + 16] != b"\x03\x01"):
                    found.append(f"GIF application extension '{name}' "
                                 f"with extra data")
            elif label == 0xF9:
                if nxt != i + 8 or data[i + 2] != 4:
                    found.append("GIF graphic control extension with "
                                 "extra data")
            else:
                found.append(f"GIF extension 0x{label:02X}")
        elif block == 0x2C and i + 10 <= n:
            local = data[i + 9]
            j = i + 10 + (3 * 2 ** ((local & 7) + 1)
                          if local & 0x80 else 0)
            nxt = _gif_skip_blocks(data, j + 1)
        else:
            return None
        if nxt is None:
            return None
        i = nxt
    return None


def _webp_chunks(data: bytes, i: int, end: int,
                 keep: set[bytes]) -> list[str] | None:
    found = []
    while i + 8 <= end:
        fourcc = data[i:i + 4]
        size = int.from_bytes(data[i + 4:i + 8], "little")
        body = i + 8
        if body + size > end:
            return None
        name = fourcc.decode("latin1", "replace").strip()
        extra = size - WEBP_FIXED_SIZES.get(fourcc, size)
        if fourcc not in keep:
            found.append(f"WebP chunk '{name}' ({size:,} B)")
        elif extra > 0:
            found.append(f"WebP chunk '{name}' with extra data "
                         f"({extra:,} B)")
        elif fourcc == b"ANMF":
            inner = _webp_chunks(data, body + 16, body + size,
                                 WEBP_FRAME_KEEP)
            if inner is None:
                return None
            found += inner
        i = body + size + (size & 1)
    return found if end <= i <= end + 1 else None


def webp_c2pa(data: bytes) -> bytes:
    i = 12
    riff_end = min(len(data), 8 + int.from_bytes(data[4:8], "little"))
    while i + 8 <= riff_end:
        end = i + 8 + int.from_bytes(data[i + 4:i + 8], "little")
        if data[i:i + 4] == b"C2PA":
            return data[i + 8:end] if end <= riff_end else b""
        i = end + (end - i & 1)
    return b""


def gif_c2pa(data: bytes) -> bytes:
    if len(data) < 13:
        return b""
    flags = data[10]
    i: int | None = 13 + (3 * 2 ** ((flags & 7) + 1) if flags & 0x80 else 0)
    while i is not None and i + 10 <= len(data):
        if data[i] == 0x2C:
            local = data[i + 9]
            i += 11 + (3 * 2 ** ((local & 7) + 1) if local & 0x80 else 0)
        elif data[i] != 0x21:
            return b""
        elif data[i + 1:i + 11] == b"\xff\x0bC2PA_GIF":
            i += 14
            store = bytearray()
            while i < len(data) and data[i]:
                store += data[i + 1:i + 1 + data[i]]
                i += 1 + data[i]
            return bytes(store)
        else:
            i += 2
        i = _gif_skip_blocks(data, i)
    return b""


def webp_residuals(data: bytes) -> list[str] | None:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    riff_end = 8 + int.from_bytes(data[4:8], "little")
    if riff_end > len(data):
        return None
    found = _webp_chunks(data, 12, riff_end, WEBP_KEEP)
    if found is None:
        return None
    if riff_end < len(data):
        found.append(f"{len(data) - riff_end:,} bytes after the end of the "
                     f"WebP image")
    return found


def _tiff_numbers(data: bytes, order: str, typ: int, count: int,
                  start: int) -> list[int] | None:
    if typ not in (3, 4, 13):
        return None
    code = "H" if typ == 3 else "I"
    return list(struct.unpack_from(f"{order}{count}{code}", data, start))


def _tiff_data_sizes(numbers: dict[int, list[int]],
                     offsets: int) -> list[int] | None:
    if (offsets not in (273, 324) or numbers.get(259, [1])[0] != 1
            or numbers.get(284, [1])[0] != 1):
        return None
    width = numbers.get(256, [0])[0]
    height = numbers.get(257, [0])[0]
    bits = numbers.get(258, [1])
    pixel_bits = (sum(bits) if len(bits) > 1
                  else bits[0] * numbers.get(277, [1])[0])
    count = len(numbers.get(offsets, []))
    if offsets == 324:
        across = numbers.get(322, [0])[0]
        down = numbers.get(323, [0])[0]
        if not across or not down:
            return None
        tiles = -(-width // across) * -(-height // down)
        size = (across * pixel_bits + 7) // 8 * down
        return [size if k < tiles else 0 for k in range(count)]
    row = (width * pixel_bits + 7) // 8
    rows = min(numbers.get(278, [height])[0], height) or height
    return [max(0, min(rows, height - k * rows)) * row for k in range(count)]


def _tiff_value_caps(numbers: dict[int, list[int]]) -> dict[int, int]:
    samples = numbers.get(277, [1])[0]
    bits = numbers.get(258, [1])[0]
    return {258: samples, 280: samples, 281: samples, 338: samples,
            339: samples, 340: samples, 341: samples, 318: 2, 319: 6,
            320: 3 << min(bits, 16), 530: 2, 532: 6}


def _tiff_ifd(data: bytes, order: str, offset: int,
              covered: list[tuple[int, int]]) -> list[int] | None:
    if offset + 2 > len(data):
        return None
    (entries,) = struct.unpack_from(order + "H", data, offset)
    end = offset + 2 + 12 * entries + 4
    if end > len(data):
        return None
    covered.append((offset, end))
    numbers: dict[int, list[int]] = {}
    arrays: list[tuple[int, int, int, int]] = []
    seen: set[int] = set()
    for k in range(entries):
        field = offset + 2 + 12 * k
        tag, typ, count = struct.unpack_from(order + "HHI", data, field)
        size = TIFF_TYPE_SIZES.get(typ)
        if size is None or size * count > len(data) or tag in seen:
            return None
        seen.add(tag)
        start = field + 8
        if size * count > 4:
            (start,) = struct.unpack_from(order + "I", data, start)
            if start + size * count > len(data):
                return None
            arrays.append((tag, size, count, start))
        if (tag in TIFF_IFD_TAGS or tag in TIFF_DATA_TAGS
                or tag in TIFF_DATA_TAGS.values() or tag in TIFF_SHAPE_TAGS):
            values = _tiff_numbers(data, order, typ, count, start)
            if not values:
                return None
            numbers[tag] = values
    if 273 in numbers and 324 in numbers:
        return None
    caps = _tiff_value_caps(numbers)
    for tag, size, count, start in arrays:
        if (tag in TIFF_KEEP and tag not in TIFF_DATA_TAGS
                and tag not in TIFF_DATA_TAGS.values()):
            count = min(count, caps.get(tag, 1))
        covered.append((start, start + size * count))
    for offsets, lengths in TIFF_DATA_TAGS.items():
        expected = _tiff_data_sizes(numbers, offsets)
        for k, (start, length) in enumerate(zip(numbers.get(offsets, []),
                                                numbers.get(lengths, []),
                                                strict=False)):
            if start + length > len(data):
                return None
            if expected is not None:
                length = min(length, expected[k])
            covered.append((start, start + length))
    (following,) = struct.unpack_from(order + "I", data, end - 4)
    return [following] + [v for tag in TIFF_IFD_TAGS
                          for v in numbers.get(tag, [])]


def _tiff_unreferenced(data: bytes) -> int | None:
    order = {b"II": "<", b"MM": ">"}.get(data[:2])
    if (order is None or len(data) < 8
            or struct.unpack_from(order + "H", data, 2)[0] != 42):
        return None
    covered = [(0, 8)]
    pending = [struct.unpack_from(order + "I", data, 4)[0]]
    seen: set[int] = set()
    while pending:
        offset = pending.pop()
        if offset == 0 or offset in seen:
            continue
        seen.add(offset)
        linked = _tiff_ifd(data, order, offset, covered)
        if linked is None:
            return None
        pending += linked
    gaps, pos = [], 0
    for start, stop in sorted(covered):
        if start > pos:
            gaps.append(data[pos:start])
        pos = max(pos, stop)
    gaps.append(data[pos:])
    return sum(_tiff_stray(gap) for gap in gaps)


def _tiff_stray(gap: bytes) -> int:
    for header in TIFF_PAGE_HEADERS:
        gap = gap.replace(header, b"")
    return len(gap) - gap.count(0)


def check_pages(data: bytes) -> None:
    order = {b"II": "<", b"MM": ">"}.get(data[:2])
    if order is None or not {42, 43} & set(data[2:4]):
        return
    seen: set[int] = set()
    count, link, start, entry = (("Q", "Q", 8, 20) if data[2:3] == b"+"
                                 else ("H", "I", 4, 12))
    head, tail = struct.calcsize(count), struct.calcsize(link)
    offset = struct.unpack_from(order + link, data.ljust(16, b"\0"),
                                start)[0]
    while 0 < offset <= len(data) - head and offset not in seen:
        seen.add(offset)
        if len(seen) > MAX_PAGES:
            raise ValueError(f"TIFF image has too many pages (limit "
                             f"{MAX_PAGES:,})")
        end = offset + head + entry * struct.unpack_from(
            order + count, data, offset)[0]
        if end > len(data) - tail:
            return
        offset = struct.unpack_from(order + link, data, end)[0]


def tiff_residuals(data: bytes) -> list[str] | None:
    tags: dict[int, None] = {}
    try:
        with Image.open(io.BytesIO(data),
                        formats=IMAGE_FORMATS) as im:
            if im.format != "TIFF":
                return None
            check_pages(data)
            for frame in range(getattr(im, "n_frames", 1)):
                im.seek(frame)
                tags |= dict.fromkeys(im.tag_v2.keys())
    except (OSError, ValueError, SyntaxError, EOFError,
            Image.DecompressionBombError):
        return None
    stray = _tiff_unreferenced(data)
    if stray is None:
        return None
    found = [f"TIFF tag {t} ({TiffTags.lookup(t).name})"
             for t in tags if t not in TIFF_KEEP]
    if stray:
        found.append(f"{stray:,} bytes not referenced by the TIFF structure")
    return found


def _rle_end(data: bytes, start: int, four_bit: bool, width: int,
             height: int) -> int | None:
    i, n, pixels, x = start, len(data), 0, 0
    while pixels < width * height:
        if i + 1 >= n:
            return None
        count, value = data[i], data[i + 1]
        i += 2
        if count:
            count = max(0, min(count, width - x))
            pixels += count
            x += count
        elif value == 0:
            pixels += -pixels % width
            x = 0
        elif value == 1:
            return i
        elif value == 2:
            if i + 2 > n:
                return None
            pixels += data[i] + data[i + 1] * width
            x = pixels % width
            i += 2
        else:
            length = value // 2 if four_bit else value
            if i + length > n:
                return None
            i += length
            pixels += 2 * length if four_bit else length
            x += value
            i += i & 1
    if data[i:i + 2] == b"\x00\x00":
        i += 2
    if data[i:i + 2] == b"\x00\x01":
        i += 2
    return i


def _bmp_layout(data: bytes) -> tuple[int, int] | None:
    offset = int.from_bytes(data[10:14], "little")
    header = int.from_bytes(data[14:18], "little")
    if header == 12 and len(data) >= 26:
        width = int.from_bytes(data[18:20], "little")
        height = int.from_bytes(data[20:22], "little")
        bits = int.from_bytes(data[24:26], "little")
        compression, colours, entry = 0, 0, 3
    elif header >= 40 and len(data) >= 54:
        width = int.from_bytes(data[18:22], "little", signed=True)
        height = int.from_bytes(data[22:26], "little", signed=True)
        bits = int.from_bytes(data[28:30], "little")
        compression = int.from_bytes(data[30:34], "little")
        colours, entry = int.from_bytes(data[46:50], "little"), 4
    else:
        return None
    colours = (colours or 1 << bits) if bits <= 8 else 0
    masks = {3: 12, 6: 16}.get(compression, 0) if header == 40 else 0
    start = 14 + header + masks + colours * entry
    if compression in (0, 3, 6):
        end = offset + (abs(width) * bits + 31) // 32 * 4 * abs(height)
    elif compression in (1, 2):
        rle = _rle_end(data, offset, compression == 2, abs(width),
                       abs(height))
        if rle is None:
            return None
        end = rle
    else:
        return None
    return start, end


def bmp_residuals(data: bytes) -> list[str] | None:
    if not data.startswith(b"BM") or len(data) < 30:
        return None
    declared = int.from_bytes(data[2:6], "little")
    offset = int.from_bytes(data[10:14], "little")
    layout = _bmp_layout(data)
    if layout is None:
        return None
    start, end = layout
    if declared > len(data) or end > len(data):
        return None
    found = []
    gap = data[start:offset]
    if len(gap) - gap.count(0):
        found.append(f"{len(gap) - gap.count(0):,} bytes between the BMP "
                     f"header and its pixel data")
    if end < len(data):
        found.append(f"{len(data) - end:,} bytes after the end of the BMP "
                     f"image")
    return found


def residuals(data: bytes) -> list[str] | None:
    if data.startswith(b"\xff\xd8"):
        return jpeg_residuals(data)
    if data.startswith(PNG_SIGNATURE):
        return png_residuals(data)
    if data.startswith(b"GIF8"):
        return gif_residuals(data)
    if data[:4] == b"RIFF":
        return webp_residuals(data)
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return tiff_residuals(data)
    if data.startswith(b"BM"):
        return bmp_residuals(data)
    return None
