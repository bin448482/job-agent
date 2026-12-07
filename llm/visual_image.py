"""把审核帧和约定局部图拼成带帧序标注的 PNG，并按调用方矩形遮蔽多余数据。

本模块只做确定性的图像布局，不识别页面、不解释截图、不调用模型。帧序由输入列表
顺序决定，并在拼图上以 ``FRAME 1/2`` 标注；顶部三项等控件局部图按提供的矩形裁切
后单独排列，便于模型按标签区分相邻图标。调用方从 XML 边界给出裁切和遮蔽矩形，
本模块不猜测语义区域。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO


class VisualImageError(ValueError):
    """携带稳定错误码的图像拼制失败，不暴露 Pillow 解析异常。"""


@dataclass(frozen=True)
class Rect:
    """表示一张截图内的像素矩形，使用左上/右下坐标且不含右边和下边。"""

    x1: int
    y1: int
    x2: int
    y2: int

    def validate(self, width: int, height: int) -> None:
        """拒绝非整数、倒置或超出图像边界的矩形。"""

        values = (self.x1, self.y1, self.x2, self.y2)
        if any(type(value) is not int for value in values):
            raise VisualImageError("visual_image_region_invalid")
        if not (0 <= self.x1 < self.x2 <= width and 0 <= self.y1 < self.y2 <= height):
            raise VisualImageError("visual_image_region_invalid")


@dataclass(frozen=True)
class FrameImage:
    """承载一帧原始 PNG、帧序号、角色以及可选的裁切和遮蔽矩形。"""

    frame_id: str
    role: str
    png: bytes = field(repr=False)
    crop: Rect | None = None
    masks: tuple[Rect, ...] = ()

    def __post_init__(self) -> None:
        """只接受固定的帧序号和已知角色，避免拼图顺序错位。"""

        if self.frame_id not in {"f1", "f2", "f3"}:
            raise VisualImageError("visual_image_frame_id_invalid")
        if self.role not in {"current", "single", "before", "action", "after"}:
            raise VisualImageError("visual_image_frame_role_invalid")
        if not isinstance(self.png, bytes) or not self.png:
            raise VisualImageError("visual_image_bytes_invalid")


@dataclass(frozen=True)
class ControlCrop:
    """表示从某一帧裁出的控件局部图，矩形使用该帧的原始像素坐标。"""

    control_key: str
    frame_id: str
    rect: Rect

    def __post_init__(self) -> None:
        """要求控件键和帧序号符合合同，避免拼图标签歧义。"""

        if not self.control_key or not self.control_key.isascii():
            raise VisualImageError("visual_image_control_key_invalid")
        if self.frame_id not in {"f1", "f2", "f3"}:
            raise VisualImageError("visual_image_control_frame_invalid")


def _load_pillow():
    """延迟导入 Pillow，缺依赖时返回稳定错误码而不是导入期崩溃。"""

    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as error:  # pragma: no cover - 依赖安装由运行时任务负责
        raise VisualImageError("visual_image_dependency_missing") from error
    return Image, ImageDraw, ImageFont


def _decode_png(png: bytes):
    """把 PNG 字节解码为 RGB 图像，失败时只抛稳定错误码。"""

    Image, _, _ = _load_pillow()
    try:
        with Image.open(BytesIO(png)) as opened:
            opened.load()
            return opened.convert("RGB")
    except Exception as error:  # noqa: BLE001 - 归一化为稳定错误码
        raise VisualImageError("visual_image_invalid") from error


def _apply_masks(image, masks: tuple[Rect, ...], mask_color: tuple[int, int, int]):
    """在图像副本的指定矩形上填充不透明颜色，遮蔽无关内容。"""

    _, ImageDraw, _ = _load_pillow()
    if not masks:
        return image
    masked = image.copy()
    draw = ImageDraw.Draw(masked)
    for rect in masks:
        rect.validate(masked.width, masked.height)
        draw.rectangle([rect.x1, rect.y1, rect.x2 - 1, rect.y2 - 1], fill=mask_color)
    return masked


def _crop(image, rect: Rect | None):
    """按矩形裁切图像；不提供矩形时保留整帧。"""

    if rect is None:
        return image
    rect.validate(image.width, image.height)
    return image.crop((rect.x1, rect.y1, rect.x2, rect.y2))


def _scale_to_width(image, max_width: int):
    """等比缩放到不超过给定宽度，避免超宽截图撑破画布。"""

    Image, _, _ = _load_pillow()
    if image.width <= max_width:
        return image
    ratio = max_width / image.width
    return image.resize((max_width, max(1, int(image.height * ratio))), Image.LANCZOS)


def _fit_into(image, box_width: int, box_height: int):
    """把局部图等比放入固定单元格，超出时缩小并保持纵横比。"""

    Image, _, _ = _load_pillow()
    ratio = min(box_width / image.width, box_height / image.height, 1.0)
    target = (max(1, int(image.width * ratio)), max(1, int(image.height * ratio)))
    return image.resize(target, Image.LANCZOS)


def compose_review_image(
    frames: tuple[FrameImage, ...] | list[FrameImage],
    controls: tuple[ControlCrop, ...] | list[ControlCrop] = (),
    *,
    max_width: int = 720,
    padding: int = 12,
    label_height: int = 24,
    control_box_height: int = 96,
    mask_color: tuple[int, int, int] = (0, 0, 0),
) -> bytes:
    """按输入顺序拼出带帧序标注的对照图并返回 PNG 字节。

    每一帧先应用遮蔽矩形，再按可选裁切矩形裁剪，然后等比缩放到 ``max_width``；
    画布在每帧上方写明 ``FRAME <序号> <frame_id> <role>``。控件局部图按调用方
    矩形从对应原始帧裁出，排成一行并标注 ``<control_key> <frame_id>``，使模型能
    按标签把相邻的对勾或时钟归到正确入口。整个函数不解释图像内容。
    """

    Image, ImageDraw, ImageFont = _load_pillow()
    if not frames:
        raise VisualImageError("visual_image_no_frames")
    if type(max_width) is not int or max_width < 64:
        raise VisualImageError("visual_image_width_invalid")
    if type(padding) is not int or padding < 0:
        raise VisualImageError("visual_image_padding_invalid")

    font = ImageFont.load_default()
    rendered_frames = []
    for frame in frames:
        image = _decode_png(frame.png)
        image = _apply_masks(image, frame.masks, mask_color)
        image = _crop(image, frame.crop)
        image = _scale_to_width(image, max_width)
        rendered_frames.append((frame, image))

    rendered_controls = []
    for control in controls:
        source = next((frame for frame in frames if frame.frame_id == control.frame_id), None)
        if source is None:
            raise VisualImageError("visual_image_control_frame_missing")
        image = _decode_png(source.png)
        image = _apply_masks(image, source.masks, mask_color)
        image = _crop(image, control.rect)
        rendered_controls.append((control, image))

    control_row_height = control_box_height + label_height if rendered_controls else 0
    canvas_height = padding
    for _, image in rendered_frames:
        canvas_height += label_height + image.height + padding
    if rendered_controls:
        canvas_height += label_height + control_row_height + padding

    canvas = Image.new("RGB", (max_width, canvas_height), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)

    y = padding
    for index, (frame, image) in enumerate(rendered_frames, start=1):
        label = f"FRAME {index} {frame.frame_id.upper()} {frame.role.upper()}"
        draw.text((padding, y), label, fill=(0, 0, 0), font=font)
        y += label_height
        x = max(padding, (max_width - image.width) // 2)
        canvas.paste(image, (x, y))
        draw.rectangle([x, y, x + image.width - 1, y + image.height - 1], outline=(0, 0, 0))
        y += image.height + padding

    if rendered_controls:
        draw.text((padding, y), "CONTROLS", fill=(0, 0, 0), font=font)
        y += label_height
        count = len(rendered_controls)
        cell_width = max(40, (max_width - padding * (count + 1)) // count)
        for position, (control, image) in enumerate(rendered_controls):
            fitted = _fit_into(image, cell_width, control_box_height)
            cell_x = padding + position * (cell_width + padding)
            image_x = cell_x + max(0, (cell_width - fitted.width) // 2)
            canvas.paste(fitted, (image_x, y))
            draw.rectangle(
                [image_x, y, image_x + fitted.width - 1, y + fitted.height - 1],
                outline=(0, 0, 0),
            )
            caption = f"{control.control_key} {control.frame_id.upper()}"
            draw.text((cell_x, y + control_box_height + 2), caption, fill=(0, 0, 0), font=font)

    output = BytesIO()
    try:
        canvas.save(output, format="PNG")
    except Exception as error:  # noqa: BLE001 - 归一化为稳定错误码
        raise VisualImageError("visual_image_encode_failed") from error
    return output.getvalue()


__all__ = [
    "ControlCrop",
    "FrameImage",
    "Rect",
    "VisualImageError",
    "compose_review_image",
]
