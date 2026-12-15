"""Шаблоны студии. Отрисовка в памяти, без сетевых вызовов."""
from io import BytesIO
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from chatgen import EMOJI_PNG_MIN, measure, render_emoji, split_runs
from memegen import FONTS_DIR, FONT_CHOICES_BY_ID, _load_font, _prepare_photo

ASSETS = Path(__file__).parent / "assets"
QUOTES = ("Философ", "Волк", "Мраморная доска", "Книга", "Мотивация", "Учебник", "Форум")
NEWS = ("Местное ТВ", "Жёлтая пресса", "Газета", "Пост в Telegram")
CARDS = (
    ("Доброе утро", "Доброе утро!", "Проснись, там про тебя в домовом чате пишут"),
    ("Спокойной ночи", "Сладких снов!", "Утром продолжим выяснять, кто тут самый умный"),
    ("Пятница", "С пятницей!", "Кто дожил, тот и молодец"),
    ("Зарплата", "С днём зарплаты!", "Пусть задержится хотя бы до вечера"),
    ("Выздоровление", "Поправляйся!", "Нам без тебя даже обсудить тебя неудобно"),
    ("Годовщина", "С годовщиной!", "Ровно год назад мы в последний раз нормально поговорили"),
    ("Счётчики", "С днём снятия показаний!", "Воды тебе горячей, а цифр небольших"),
    ("Выход из дома", "С выходом из дома!", "Пусть домофон узнает тебя на обратном пути"),
    ("Просто так", "Хорошему человеку", "Ты там поел вообще?"),
)
DOCS = (
    ("Повестка на шашлыки", "ПОВЕСТКА", "Явиться на шашлыки при первой возможности.",
     "При себе иметь хлеб. Кто ещё раз привезёт хлеб, тот везёт и мангал."),
    ("Сертификат адекватности", "СЕРТИФИКАТ", "Временно признан образцом адекватности.",
     "Срок действия — трое суток или до первого комментария."),
    ("За участие в разговоре", "ГРАМОТА", "За участие в разговоре",
     "Особо отмечены реплики «мда» и «такое бывает»."),
    ("Можно ничего не делать", "РАЗРЕШЕНИЕ", "Разрешается ничего не делать",
     "При появлении срочных дел предъявить настоящий документ и лечь обратно."),
    ("Просто устал", "СПРАВКА", "Вообще человек нормальный.",
     "Просто устал. Вопросами о том, от чего именно, не беспокоить."),
    ("Пассажир маршрутки", "УДОСТОВЕРЕНИЕ", "Почётный пассажир маршрутки",
     "Имеет право передавать за проезд в обе стороны и знать, кто выходит у рынка."),
    ("Среднее специальное мнение", "ДИПЛОМ", "О среднем специальном мнении",
     "Квалификация — специалист широкого профиля по вопросам, которые ему не задавали."),
)
LEVELS = ("Оригинал", "ВК 2014", "Одноклассники", "Мамина галерея", "Археологическая находка")
GOLD = "#e7c68c"
INK = "#222027"
SCRIPT = {"path": FONTS_DIR / "Pacifico-Regular.ttf", "weight": None}


def _line_parts(line, font, size):
    parts = []
    x = 0
    for kind, token in split_runs(line):
        if kind == "emoji":
            # Measure first, draw only the final size. Stay below the
            # chat renderer's threshold for remote high-resolution PNGs.
            parts.append((x, token, (0, -size, size, 0), True))
            x += size
            continue
        parts.append((x, token, font.getbbox(token, anchor="ls"), False))
        x += round(font.getlength(token))
    return parts


def _lines(text, font, size, width):
    line = ""
    for word in text.split():
        trial = f"{line} {word}" if line else word
        if measure(trial, font, size) <= width:
            line = trial
            continue
        if line:
            yield line
        line = word
        if measure(word, font, size) > width:
            line = ""
            for kind, part in split_runs(word):
                for char in ([part] if kind == "emoji" else part):
                    if line and measure(line + char, font, size) > width:
                        yield line
                        line = ""
                    line += char
    if line:
        yield line


def label(im, box, text, size, color=INK, face="rubik", align="center", outline=None, *, single_line=False):
    """Fit actual ink bounds, including accents, emoji and long words, into the box."""
    if not text.strip():
        return
    x, y, right, bottom = box
    w, h = right - x, bottom - y
    choice = SCRIPT if face == "script" else FONT_CHOICES_BY_ID[face]
    lo, hi, best = 5, size, None
    while lo <= hi:
        px = (lo + hi) // 2
        f = _load_font(px, choice)
        stroke = max(1, px // 23) if outline else 0
        gap = max(2, px // 5)
        rows = []
        lines = [text] if single_line else _lines(text, f, px, w - 2 * stroke - max(4, px // 5))
        for line in lines:
            parts = _line_parts(line, f, px)
            left = min(dx + b[0] for dx, _, b, _ in parts) - stroke
            end = max(dx + b[2] for dx, _, b, _ in parts) + stroke
            top = min(b[1] for _, _, b, _ in parts) - stroke
            base = max(b[3] for _, _, b, _ in parts) + stroke
            rows.append((parts, left, top, end - left, base - top))
        total = sum(r[-1] for r in rows) + (len(rows) - 1) * gap
        if total <= h and all(r[-2] <= w for r in rows):
            best = f, rows, total, gap, stroke
            lo = px + 1
        else:
            hi = px - 1
    if best is None:
        raise ValueError("Текст не помещается")
    f, rows, total, gap, stroke = best
    d = ImageDraw.Draw(im)
    y += (h - total) // 2
    for parts, left, top, width, height in rows:
        start = x - left + ((w - width) // 2 if align == "center" else 0)
        for dx, token, bounds, emoji in parts:
            if emoji:
                size = bounds[2]
                icon = render_emoji(token, min(size, EMOJI_PNG_MIN - 1))
                if icon is not None:
                    icon = icon.resize((size, size), Image.Resampling.LANCZOS)
                    im.paste(icon, (start + dx, y - top - size), icon)
                    continue
            d.text((start + dx, y - top), token, color, f, anchor="ls",
                   stroke_width=stroke, stroke_fill=outline)
        y += height + gap


def _background(index):
    with Image.open(ASSETS / "studio.jpg") as atlas:
        w, h = atlas.width // 2, atlas.height // 2
        x, y = index % 2 * w, index // 2 * h
        return atlas.crop((x + 5, y + 5, x + w - 5, y + h - 5)).resize((1080, 1080), Image.Resampling.LANCZOS)


def _badge(im, cx, cy, radius, title, color, angle=-12):
    seal = Image.new("RGBA", (2 * radius, 2 * radius))
    d = ImageDraw.Draw(seal)
    for pad, width in [(4, 6), (14, 2)]:
        d.ellipse((pad, pad, 2 * radius - pad, 2 * radius - pad), outline=color, width=width)
    for yy in (radius - 27, radius + 27):
        d.line((19, yy, 2 * radius - 19, yy), color, 3)
    label(seal, (20, radius - 23, 2 * radius - 20, radius + 23), title, 36, color, "oswald")
    for yy in (radius - 50, radius + 50):
        d.ellipse((radius-7, yy-7, radius+7, yy+7), fill=color)
    seal = seal.rotate(angle, resample=Image.Resampling.BICUBIC)
    im.paste(seal, (cx - radius, cy - radius), seal)


def _portrait(im, photo, box, border):
    x, y, r, b = box
    size = r-x, b-y
    mask = Image.new("L", size)
    ImageDraw.Draw(mask).ellipse((0, 0, size[0]-1, size[1]-1), fill=255)
    d = ImageDraw.Draw(im)
    d.ellipse((x-13, y-13, r+13, b+13), fill=border, outline="#fff3c8", width=4)
    im.paste(ImageOps.fit(photo, size, centering=(.5, .42)), (x,y), mask)
    d.ellipse(box, outline="#fff5c7", width=3)


def quote(text, author, style):
    if style < 2:
        im = _background(style)
        accent = GOLD if not style else "#97cdfa"
        d = ImageDraw.Draw(im)
        label(im, (530, 114, 1000, 217), "«", 160, accent, "pt_serif")
        label(im, (540, 245, 1026, 745), text, 73, "white", "pt_serif")
        d.line((698, 793, 868, 793), accent, 3)
        label(im, (535, 838, 1031, 960), author, 38, accent)
    elif style == 2:
        im = ImageOps.colorize(Image.effect_noise((1080, 850), 28), "#0e1114", "#535657")
        d = ImageDraw.Draw(im)
        for t in (28, 38):
            d.rectangle((t, t, 1079-t, 849-t), outline=GOLD, width=3)
        for x in (68, 1012):
            for y in (68, 782):
                d.ellipse((x-10,y-10,x+10,y+10), fill=GOLD, outline="black", width=2)
        label(im, (100, 92, 980, 157), "НА ЭТОМ САМОМ МЕСТЕ", 40, GOLD, "oswald")
        label(im, (95, 183, 985, 270), author or "НЕИЗВЕСТНЫЙ", 71, "white")
        label(im, (100, 296, 980, 350), "ПРОИЗНЁС СЛЕДУЮЩЕЕ", 36, GOLD, "oswald")
        label(im, (103, 393, 977, 727), f"«{text}»", 69, "white", "pt_serif")
    elif style == 3:
        im = Image.new("RGB", (880, 1160), "#6d1b27")
        d = ImageDraw.Draw(im)
        d.rectangle((0, 0, 46, 1160), fill="#45131c")
        for t in (53, 65):
            d.rectangle((t+30,t,880-t,1160-t), outline=GOLD, width=3)
        label(im, (122, 102, 797, 219), author, 51, GOLD)
        label(im, (122, 245, 797, 728), text, 84, "#ffefd2", "pt_serif")
        for dx in (-1, 1):
            d.polygon([(450, 856), (450+dx*104, 815), (450+dx*104, 929), (450, 962)], outline=GOLD, width=5)
        label(im, (115, 990, 800, 1050), "СОБРАНИЕ СООБЩЕНИЙ  •  ТОМ I", 28, GOLD)
    elif style == 4:
        im = Image.new("RGB", (1080, 1080), "black")
        im.paste(_background(2).crop((0, 80, 1080, 748)).resize((958, 526)), (61, 61))
        ImageDraw.Draw(im).rectangle((51,51,1029,597), outline="white", width=3)
        label(im, (52, 642, 1028, 904), text.upper(), 71, "white", "oswald")
        label(im, (52, 925, 1028, 1027), author, 39, "white", "pt_serif")
    elif style == 5:
        im = Image.new("RGB", (1080, 850), "#f6f0dc")
        d = ImageDraw.Draw(im)
        d.rectangle((0,0,1080,110), fill="#285756")
        label(im, (65,20,1015,90), "§ 14.   РЕЧЬ СОВРЕМЕННИКОВ", 44, "white", align="left")
        label(im, (65,152,1015,237), author or "Неизвестный автор", 53, "#285756", align="left")
        label(im, (68,264,1012,583), f"«{text}»", 63, INK, "pt_serif", "left")
        d.line((65,627,1015,627), "#285756", 3)
        label(im, (65,656,1015,772), "Вопросы к тексту. Что хотел сказать автор? Зачем он это сделал?", 37, "#285756", align="left")
        label(im, (490,788,590,828), "147", 25)
    else:
        im = Image.new("RGB", (1080, 715), "#edf0f7")
        d = ImageDraw.Draw(im)
        d.rectangle((0,0,1080,93), fill="#566b99")
        label(im, (35,15,1045,77), "Форум   /   Обо всём   /   Нужен совет", 34, "white", align="left")
        d.rectangle((30,122,1050,676), fill="white", outline="#acbdd7", width=3)
        label(im, (65,146,1015,213), author or "Гость", 41, "#495e98", align="left")
        label(im, (65,239,1015,515), text, 54, INK, "pt_serif", "left")
        d.line((65,552,1015,552), "#acbdd7", 2)
        label(im, (65,577,1015,641), "Сообщений: 1     •     Предупреждений: 12", 31, "#596d8d", align="left")
    return im


def card(title, wish, photo, night):
    im = _background(3 if night else 2)
    if photo:
        _portrait(im, photo, (315, 237, 815, 737), "#d69e3a")
    outline = "#371268" if night else "#982149"
    label(im, (48, 34, 1032, 205 if photo else 523), title, 112 if photo else 146,
          "#fff6ae", "script", outline=outline)
    label(im, (75, 788 if photo else 552, 1005, 1025 if photo else 833), wish,
          63, "#fffdf2", "script", outline=outline)
    return im


def document(index, name, photo):
    _, title, reason, detail = DOCS[index]
    im = Image.new("RGB", (1080, 1230), "#fffae9")
    d = ImageDraw.Draw(im)
    red, blue = "#972c27", "#203e65"
    for pad, width, color in [(22,8,blue), (38,3,"#b58d50"), (50,2,blue)]:
        d.rectangle((pad,pad,1080-pad,1230-pad), outline=color, width=width)
    for x in (52,1028):
        for y in (52,1178):
            d.regular_polygon((x,y,21), 8, fill="#b58d50")
    label(im, (85,76,995,134), "КАНЦЕЛЯРИЯ БЕСПОЛЕЗНЫХ БУМАГ", 33, blue)
    d.line((135,160,945,160), "#b58d50", 3)
    label(im, (80,184,1000,310), title, 105, red, "oswald")
    if photo:
        _portrait(im, photo, (431,349,649,567), "#b58d50")
    label(im, (96,605 if photo else 368,984,728 if photo else 592), name, 80, blue, "pt_serif")
    label(im, (100,757 if photo else 636,980,855), reason, 55, INK)
    label(im, (100,872,980,972), detail, 36, INK, "pt_serif")
    label(im, (100,1008,543,1083), "Зав. отделом", 37, blue, "pt_serif", "left")
    label(im, (418,989,757,1092), "Никеланджело", 38, blue, "script")
    d.line((100,1097,761,1097), blue, 2)
    label(im, (100,1114,770,1150), "ШУТОЧНЫЙ ДОКУМЕНТ  •  СИЛЫ НЕ ИМЕЕТ", 23, red, align="left")
    _badge(im, 882, 1059, 94, "ПРИНЯТО", "#314e9d")
    return im


def _news_photo(photo, size):
    canvas = ImageOps.fit(photo, size).filter(ImageFilter.GaussianBlur(24))
    foreground = ImageOps.contain(photo, size, Image.Resampling.LANCZOS)
    canvas.paste(foreground, ((canvas.width-foreground.width)//2, (canvas.height-foreground.height)//2))
    return canvas


def news(text, photo, style):
    bg, fg, accent, masthead, face = (
        ("#10264a", "white", "#bf2029", "МЕСТНОЕ ТВ    /    ПРЯМОЙ ЭФИР", "roboto_condensed"),
        ("#ffde29", INK, "#ce1534", "СЕНСАЦИЯ!     •     СОСЕДИ В ШОКЕ", "oswald"),
        ("#f0ebdb", "#282623", "#39342f", "УЕЗДНЫЙ ВЕСТНИК", "pt_serif"),
        ("#1a2734", "white", "#147190", "СРОЧНО   /   ЧАТ ПОДЪЕЗДА", "rubik"),
    )[style]
    if style == 3:
        im = Image.new("RGB", (1080, 1230), "#0e1720")
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((36, 34, 1044, 1196), 38, fill=bg)
        label(im, (75, 58, 774, 115), "Чат подъезда  •  СРОЧНО", 43, "#71cffb", face, "left")
        d.rounded_rectangle((810, 57, 1008, 116), 16, fill=accent)
        label(im, (818, 64, 1000, 107), "ПАРОДИЯ", 31, fg)
        im.paste(_news_photo(photo, (988, 621)), (46, 144))
        label(im, (76, 790, 1004, 1076), text, 67, fg, face, "left")
        d.rounded_rectangle((74, 1104, 250, 1172), 34, fill="#293d50")
        label(im, (82, 1109, 241, 1166), "🤡  147", 36, fg)
        label(im, (741, 1114, 1005, 1161), "1,2 тыс.   14:06", 33, "#98acbf", face)
        return im
    im = Image.new("RGB", (1080, 1150), bg)
    d = ImageDraw.Draw(im)
    d.rectangle((0,0,1080,103), fill=accent)
    label(im, (36,13,824,90), masthead, 50, "white", face, "left")
    label(im, (844,23,1050,80), "ПАРОДИЯ", 32, "white")
    if style == 2:
        photo = ImageOps.grayscale(photo).convert("RGB")
    im.paste(_news_photo(photo, (1080, 683)), (0, 104))
    d.rectangle((0,787,1080,798), fill=accent)
    label(im, (42,823,1038,1108), text.upper() if style < 2 else text, 83, fg, face,
          "center" if style in (1, 2) else "left")
    return im


def _jpeg(im, quality=92):
    out = BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=quality)
    return out.getvalue()


def degrade(photo, level):
    """Каждый уровень строится заново по исходному готовому мему."""
    im = ImageEnhance.Color(photo).enhance(1 + .68 * level)
    im = ImageEnhance.Contrast(im).enhance(1 + .15 * level)
    w, h = im.size
    scale = min(1, (880, 660, 435, 260)[level-1] / max(w,h))
    im = im.resize((max(1, int(w*scale)), max(1, int(h*scale))))
    im = Image.open(BytesIO(_jpeg(im, (38,24,14,7)[level-1]))).resize((w,h), Image.Resampling.NEAREST)
    if level >= 2:
        d = ImageDraw.Draw(im)
        unit = max(1, min(w,h)//115)
        x, y = round(.69*w), round(.43*h)
        radius = unit*14
        d.ellipse((x-radius,y-radius,x+radius,y+radius), outline="#ff0015", width=unit)
        d.line((x-46*unit,y+18*unit,x-16*unit,y+2*unit), "#ff0015", unit*2)
        d.polygon([(x-14*unit,y),(x-22*unit,y+unit),(x-18*unit,y+8*unit)], fill="#ff0015")
    if level >= 3 and min(w,h) > 160:
        rng = random.Random(72)
        for _ in range(25):
            x, y = rng.randrange(w), rng.randrange(h)
            a = rng.randrange(unit, 5*unit)
            d.polygon([(x-a,y),(x-unit,y-unit),(x,y-2*a),(x+unit,y-unit),
                       (x+a,y),(x+unit,y+unit),(x,y+2*a),(x-unit,y+unit)], "#fffca2")
        label(im, (w//20,h*56//100,w*55//100,h*72//100), "КЛАСС!!!", h//9, "#ffec22", "script", outline="#900097", single_line=True)
    if level >= 4:
        im = ImageOps.posterize(im, 4)
        d = ImageDraw.Draw(im, "RGBA")
        for y in range(0,h,4):
            d.line((0,y,w,y), fill=(20,5,50,68))
        im = im.rotate(3, expand=True, fillcolor="#17121f")
    return _jpeg(im, (64,48,35,18)[level-1])


def render(spec, raw=None):
    photo = _prepare_photo(raw, 1280, pad=False) if raw else None
    kind = spec["kind"]
    if kind == "degrade":
        return degrade(photo, spec["level"])
    if kind == "quote":
        im = quote(spec["text"], spec["author"], spec["style"])
    elif kind == "card":
        im = card(spec["text"], spec["wish"], photo, spec["style"])
    elif kind == "news":
        im = news(spec["text"], photo, spec["style"])
    elif kind == "document":
        im = document(spec["style"], spec["name"], photo)
    else:
        raise ValueError(kind)
    return _jpeg(im)
