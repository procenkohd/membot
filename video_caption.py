"""Lay out a video title inside the area clear of common mobile player controls."""

from math import sqrt

from PIL import Image, ImageDraw

from chatgen import split_runs
from memegen import DEFAULT_FONT_ID
from studio_render import label

LAYOUTS = {
    "top": "⬆️ Сверху",
    "bottom": "⬇️ Снизу",
    "bands": "🎞 На верхнем поле",
    "vertical": "📱 Вертикально 9:16",
}
BACKGROUNDS = {"dark": "🌑 Тёмный", "light": "☀️ Светлый"}
MAX_TEXT = 160


def _caption(text, width, height, background):
    # Count emoji sequences as a single visible symbol. The final fit uses actual glyph widths.
    count = sum(1 if kind == "emoji" else len(token) for kind, token in split_runs(text))
    size = int(min(width * 0.13, 1.15 * sqrt(width * height / max(1, count))))
    # Too many manual breaks would reduce even a short caption to a few pixels.
    if len(text.splitlines()) > 6:
        text = " ".join(text.split())
    pad_x = max(6, min(size // 3, width // 28))
    pad_y = max(4, min(size // 5, height // 9))
    ink = Image.new("RGBA", (width - 2 * pad_x, height - 2 * pad_y))
    dark = background == "dark"
    label(
        ink,
        (0, 0, *ink.size),
        text.upper(),
        size,
        color="white" if dark else "black",
        face=DEFAULT_FONT_ID,
        keep_breaks=True,
    )
    bounds = ink.getbbox()
    if not bounds:
        raise ValueError("empty video caption")
    ink = ink.crop(bounds)
    card = Image.new("RGBA", (ink.width + 2 * pad_x, ink.height + 2 * pad_y))
    ImageDraw.Draw(card).rounded_rectangle(
        (0, 0, card.width - 1, card.height - 1),
        radius=min(pad_x, card.height // 4),
        fill=(0, 0, 0, 175) if dark else (255, 255, 255, 202),
    )
    card.alpha_composite(ink, (pad_x, pad_y))
    return card


def title_layer(width, height, layout, text, background="dark"):
    if layout not in LAYOUTS or background not in BACKGROUNDS or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError("invalid video caption")
    ratio = max(0.25, min(4, width / height))
    w = min(1280, int(1280 * ratio)) // 2 * 2
    h = int(w / ratio) // 2 * 2
    if layout == "vertical":
        w, h = 720, 1280
    elif layout == "bands":
        h += 2 * (h // 5)
        if ratio > 1:
            h = min(h, w - 4)
        else:
            h = min(h, 1280)
            w = max(w, (h * 9 // 16 + 1) // 2 * 2)

    field = layout in ("bands", "vertical")
    portrait = h > w
    top = round(h * 0.16)
    bottom = round(h * (0.73 if portrait else 0.81))
    # Keep portrait captions clear of the right-hand reaction column.
    left = round(w * 0.06)
    right = round(w * (0.84 if portrait else 0.94))
    cap_height = round(h * (0.22 if field else 0.25))
    if field and not portrait:
        cap_height = round(h * 0.16)
    card = _caption(text, right - left, cap_height, background)
    x = max(left, min((w - card.width) // 2, right - card.width))
    y = bottom - card.height if layout == "bottom" else top
    if field:
        # Allocate only as much space as needed above the picture. Wide originals
        # on a 9:16 canvas have extra space: keep the caption close to the video.
        gap = max(8, h // 45)
        min_top = top + card.height + gap
        frame_h = min(int(w / ratio), h - min_top - h // 18) // 2 * 2
        video_y = (max(min_top, (h - frame_h) // 2) + 1) // 2 * 2
        y = video_y - gap - card.height
        # Use a small, blurred duplicate only behind the intact, sharp image.
        base = (
            f"[0:v]split[bg][src];[bg]scale=128:128:force_original_aspect_ratio=increase,"
            f"crop=128:128,gblur=sigma=10,scale={w}:{h},setsar=1[blur];"
            f"[src]scale={w}:{frame_h}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2,setsar=1[clip];[blur][clip]overlay=(W-w)/2:{video_y}[base];"
        )
    else:
        base = (
            f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease:"
            f"force_divisible_by=2,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1[base];"
        )
    overlay = Image.new("RGBA", (w, h))
    overlay.alpha_composite(card, (x, y))
    overlay.save("caption.png")
    return base + "[base][title]overlay=0:0:repeatlast=1[video]"
