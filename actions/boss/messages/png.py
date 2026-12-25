"""解码配对截图 PNG 并统计角标区域红色像素。"""

from __future__ import annotations

import struct
import zlib
from io import BytesIO


class _PngFrame:
    """保存截图头信息与 PNG 字节，首次访问像素时才解码并缓存。"""

    def __init__(self, width: int, height: int, channels: int, png: bytes) -> None:
        """记录尺寸、通道与已校验的 PNG 字节，暂不还原像素行。"""

        self.width = width
        self.height = height
        self.channels = channels
        self._png = png
        self._rows: tuple[bytearray, ...] | None = None

    @property
    def rows(self) -> tuple[bytearray, ...]:
        """首次访问像素时用 Pillow 解码并缓存；无像素需求时永不触发。"""

        if self._rows is None:
            self._rows = _decode_png_rows(self._png, self.width, self.height, self.channels)
        return self._rows


def _decode_png(data: bytes) -> _PngFrame:
    """校验 PNG 头并解压 IDAT；像素行延迟到首次访问时才解码。

    头/长度或 zlib 解压失败仍在此立即抛错，由 `_list_page` 收敛为
    `screenshot_invalid`；逐像素解码（含非法过滤器）延后到真正访问像素时。
    """

    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("invalid_png")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    compressed = bytearray()
    while pos + 12 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise ValueError("truncated_png")
        chunk = data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR" and length == 13:
            width, height, bit_depth, color_type = struct.unpack_from(">IIBB", chunk)
            interlace = chunk[12]
        elif kind == b"IDAT":
            compressed.extend(chunk)
        elif kind == b"IEND":
            break
        pos = end
    channels = {2: 3, 6: 4}.get(color_type)
    if (
        width is None or height is None or bit_depth != 8 or channels is None
        or interlace != 0 or width <= 0 or height <= 0
    ):
        raise ValueError("unsupported_png")
    stride = width * channels
    raw = zlib.decompress(compressed)
    if len(raw) != height * (stride + 1):
        raise ValueError("invalid_png_size")
    return _PngFrame(width, height, channels, data)


def _decode_png_rows(
    png: bytes, width: int, height: int, channels: int
) -> tuple[bytearray, ...]:
    """用 Pillow 惰性解码已校验 PNG，并切成逐行字节；失败统一抛 ValueError。"""

    expected_mode = "RGBA" if channels == 4 else "RGB"
    try:
        from PIL import Image
        with Image.open(BytesIO(png)) as image:
            image.load()
            if image.size != (width, height) or image.mode != expected_mode:
                raise ValueError("png_pixel_format_mismatch")
            pixels = image.tobytes()
    except ValueError:
        raise
    except Exception as error:  # noqa: BLE001 - Pillow 解析异常归一化为截图无效
        raise ValueError("invalid_png_pixels") from error
    stride = width * channels
    if len(pixels) != height * stride:
        raise ValueError("invalid_png_pixels_size")
    return tuple(bytearray(pixels[offset : offset + stride]) for offset in range(0, len(pixels), stride))


def _red_pixels(frame: _PngFrame, bounds: tuple[int, int, int, int]) -> tuple[int, int] | None:
    """统计小角标控件区域内高饱和红像素及总像素数。"""

    left, top, right, bottom = bounds
    if left < 0 or top < 0 or right > frame.width or bottom > frame.height:
        return None
    area = (right - left) * (bottom - top)
    if area <= 0 or area > 4096:
        return None
    red = 0
    for y in range(top, bottom):
        row = frame.rows[y]
        for x in range(left, right):
            pixel = x * frame.channels
            r, g, b = row[pixel], row[pixel + 1], row[pixel + 2]
            alpha = row[pixel + 3] if frame.channels == 4 else 255
            if alpha >= 200 and r >= 150 and g < 150 and r * 100 > g * 145 and r * 100 > b * 135:
                red += 1
    return red, area
