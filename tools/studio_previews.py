"""Rebuild numbered grids when styles change. Run from the repository root."""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import studio_render as art
import greetings


def sample(kind, i):
    if kind == "quote":
        return art.quote("я щас выйду только лягу на пять минут", "Артём, современник", i)
    if kind == "card":
        for name, title, wish in (*greetings.PICTURE_CARDS, *greetings.SMILE_CARDS):
            if name == art.BACKGROUNDS[i]:
                return art.card(title, wish, None, i)
        return art.card("С пятницей!", "Кто дожил, тот и молодец", None, i)
    if kind == "news":
        return art.news("Местный житель третий час решает, с какой стороны двери ему надо", art.tile("cards2", 2), i,
                        "Обе стороны уже по три раза открывали ему дверь.")
    return art.document(2, "Артём Петрович", None, i)


def grid(kind, indices):
    cols = 2 if len(indices) <= 4 else 3
    rows = (len(indices) + cols - 1) // cols
    sheet = Image.new("RGB", (432*cols, 500*rows), "#10131a")
    d = ImageDraw.Draw(sheet)
    for n, i in enumerate(indices):
        x, y = (n % cols)*432, (n // cols)*500
        im = ImageOps.contain(sample(kind, i), (408, 408), Image.Resampling.LANCZOS)
        sheet.paste(im,(x+(432-im.width)//2, y+12+(408-im.height)//2))
        d.rounded_rectangle((x+14,y+433,x+72,y+484),12,"#ffe279")
        art.label(sheet,(x+16,y+436,x+70,y+478),str(i+1),31)
        art.label(sheet,(x+86,y+434,x+419,y+481),art.STYLES[kind][i],30,
                  "white",align="left",single_line=True)
    return sheet


if __name__ == "__main__":
    for kind in art.STYLES:
        for page, indices in enumerate(art.pages(kind)):
            path = art.preview_path(kind,page)
            path.parent.mkdir(exist_ok=True)
            grid(kind, indices).save(path,quality=88)
            print(path.name)
