"""Create one transparent title layer for FFmpeg. Use the bot's classic meme font."""

from PIL import Image, ImageDraw

from memegen import DEFAULT_FONT, _draw_caption, _load_font

LAYOUTS = {
    "top": "⬆️ Сверху",
    "bottom": "⬇️ Снизу",
    "bands": "🎞 На верхнем поле",
    "vertical": "📱 Вертикально 9:16",
}
MAX_TEXT = 160


def title_layer(width, height, layout, text):
    if layout not in LAYOUTS or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError("invalid video caption")
    # Keep the entire source visible. A 16:9 clip with bands stays landscape.
    ratio = max(0.25, min(4, width / height))
    w = min(1280, int(1280 * ratio)) // 2 * 2
    h = int(w / ratio) // 2 * 2
    if layout == "vertical":
        w, h = 720, 1280
    elif layout == "bands":
        h += 2 * (h // 5)
        if ratio > 1:
            h = min(h, w - 4)
    margin = max(12, min(w, h) // 28)
    band = 0
    if layout in ("bands", "vertical"):
        band = max(h // 8, (h - int(w / ratio)) // 2)
        band = min(h // 3, band) // 2 * 2
    overlay = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(overlay)
    size = min(w // 9, h // 7)
    anchor = "bottom" if layout == "bottom" else "top"
    top = margin if layout != "vertical" else max(30, band // 4)
    _draw_caption(
        draw,
        text,
        _load_font(size, DEFAULT_FONT),
        DEFAULT_FONT,
        (w, h),
        anchor,
        w - 2 * margin,
        max(2, size // 15),
        band - top - margin if band else h // 3,
        top,
    )
    overlay.save("caption.png")
    return (
        f"[0:v]scale={w}:{h - 2 * band}:force_original_aspect_ratio=decrease:"
        f"force_divisible_by=2,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1[base];"
        "[base][title]overlay=0:0:repeatlast=1[video]"
    )
