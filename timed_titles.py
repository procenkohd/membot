"""Generate time-aligned transparent PNG strips for FFmpeg, with no libass dependency."""

import re
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

STYLES = {"white": "⚪ Белые", "yellow": "🟡 Жёлтые", "box": "⬛ На плашке"}


def _stamp(value):
    h, m, s, ms = map(int, re.split("[:,]", value))
    return h * 3600 + m * 60 + s + ms / 1000


def cues(srt):
    end = 0
    for block in srt.strip().split("\n\n"):
        _, times, text = block.split("\n", 2)
        start, stop = map(_stamp, times.split(" --> "))
        start = max(start, end)
        if stop <= start:
            continue
        chunks = textwrap.wrap(" ".join(text.split()), width=38)
        units = sum(map(len, chunks))
        cursor = start
        for line in chunks:
            end = min(stop, cursor + (stop - start) * len(line) / units)
            if end - cursor >= 0.04:
                yield cursor, end, line
            cursor = end


def make_track(srt, style, w, h):
    # Paths and timing metadata are generated here. Untrusted transcript text
    # only goes to Pillow and can never be interpreted as a filter or path.
    if style not in STYLES:
        raise ValueError("style")
    font_file = Path(__file__).parent / "fonts" / "Rubik-Variable.ttf"
    width = int(w * (0.78 if h > w else 0.88))
    height = int(h * 0.21)
    blank = Image.new("RGBA", (width, height))
    blank.save("blank.png")
    parts = ["ffconcat version 1.0"]
    prev = 0
    for idx, (start, end, line) in enumerate(cues(srt)):
        if idx >= 500 or end > 301:
            raise ValueError("too many subtitles")
        if start - prev >= 0.02:
            parts.extend(["file blank.png", f"duration {start - prev:.4f}"])
        else:
            start = prev
        card = blank.copy()
        draw = ImageDraw.Draw(card)
        words = textwrap.wrap(line, width=21) if h > w else [line]
        value = "\n".join(words)
        size = int(min(width / 10, height / 2.5, h * 0.071))
        for _ in range(5):
            font = ImageFont.truetype(str(font_file), max(8, size))
            font.set_variation_by_axes([760])
            stroke = max(1, size // 16) if style != "box" else 0
            settings = {"font": font, "align": "center", "stroke_width": stroke, "spacing": 2}
            a, b, c, d = draw.multiline_textbbox((0, 0), value, **settings)
            ratio = min((width - 20) / max(1, c - a), (height - 14) / max(1, d - b))
            if ratio >= 1:
                break
            size = int(size * ratio * 0.98)
        x, y = (width - c - a) // 2, (height - d - b) // 2
        if style == "box":
            draw.rounded_rectangle(
                (x + a - 10, y + b - 7, x + c + 10, y + d + 7), radius=8, fill=(0, 0, 0, 190)
            )
        draw.multiline_text(
            (x, y), value, fill="#ffe132" if style == "yellow" else "white", stroke_fill="black", **settings
        )
        card.save(f"seg{idx}.png", compress_level=1)
        parts.extend([f"file seg{idx}.png", f"duration {end - start:.4f}"])
        prev = end
    if not prev:
        raise ValueError("no captions")
    parts.append("file blank.png")
    Path("track.ffconcat").write_text("\n".join(parts) + "\n")
    return f"overlay={int(w * 0.06)}:{int(h * (0.54 if h > w else 0.64))}:eof_action=pass"
