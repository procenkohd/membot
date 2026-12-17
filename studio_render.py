"""Шаблоны студии. Отрисовка в памяти, без сетевых вызовов."""
from io import BytesIO
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from card_cutout import place_subject
from greetings import CARDS, PICTURE_CARDS, SMILE_CARDS
from chatgen import EMOJI_PNG_MIN, measure, render_emoji, split_runs
from memegen import (FONTS_DIR, FONT_CHOICES_BY_ID, _load_font, _prepare_photo,
                     make_classic_meme, make_demotivator)

ASSETS = Path(__file__).parent / "assets"
QUOTES = ("Философ", "Волк", "Мраморная доска", "Книга", "Мотивация", "Учебник", "Форум",
          "Пацанские цитаты", "Волчий бизнес", "Свиток", "Третьяковка", "Статус ВК 2011",
          "Психология", "Надгробие", "Великие слова", "Бизнес-коуч", "Поле чудес",
          "Собрание сочинений", "Ответы Mail.ru", "Дом образцового содержания",
          "Музей быта", "Кассовый чек", "Караоке", "Тетрадь", "Объявление",
          "Статус ICQ", "Агитплакат", "Телетекст", "Вкладыш")
NEWS = ("Местное ТВ", "Жёлтая пресса", "Газета", "Пост в Telegram",
        "Криминальная хроника", "Сельская новь", "Федеральный эфир", "Скандал!",
        "Подслушано", "Экстренный выпуск", "Глянец")
BACKGROUNDS = ("Кофе и розы", "Лебеди", "Купола", "Котята", "Мужчина с букетом",
               "Дельфины", "Роскошная жизнь", "Советская зима", "Деревня", "Мишки",
               "Букет колбасы", "Лихие 90-е", "Горячие бутеры", "Гаражный кот",
               "Фламинго", "Мандарины", "Пионы", "Ёжик", "Самовар", "Космический батон")
SMILE_START = len(BACKGROUNDS) + len(PICTURE_CARDS)
BACKGROUNDS += tuple(name for name, *_ in PICTURE_CARDS) + tuple(dict.fromkeys(name for name, *_ in SMILE_CARDS))
PAPERS = ("Классика", "Советская грамота", "Гжель", "Золото на синем",
          "Университет", "Личный архив")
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
    ("Хотел как лучше", "СПРАВКА", "Предъявитель вообще-то хотел как лучше.",
     "Чего все доебались, комиссия установить не смогла."),
    ("Непрошеные советы", "ЛИЦЕНЗИЯ", "На выдачу непрошеных советов",
     "Вопрос «а ты не пробовал раньше ложиться?» согласован."),
    ("Диванный эксперт", "УДОСТОВЕРЕНИЕ", "Почётный диванный эксперт",
     "Место работы совпадает с местом отдыха."),
    ("Неоконченное общение", "ДИПЛОМ", "О неоконченном разговоре",
     "Практика пройдена. Тема выпускной работы — «Я потом перезвоню»."),
    ("Можно нести хуйню", "РАЗРЕШЕНИЕ", "Разрешается публично нести хуйню.",
     "Предъявлять до начала выступления, а не как в прошлый раз."),
    ("Без инициативы", "БЛАГОДАРНОСТЬ", "За отсутствие инициативы",
     "Благодаря вам в пятницу не было ещё одного созвона."),
    ("Своё мнение", "СВИДЕТЕЛЬСТВО", "О наличии собственного мнения",
     "Оригинал хранится у мамы. На руки выдана копия."),
    ("Наблюдатель", "ГРАМОТА", "За многолетнее наблюдение за ситуацией",
     "Ситуация просит уже хоть что-нибудь сделать."),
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


def label(im, box, text, size, color=INK, face="rubik", align="center", outline=None, *, single_line=False, keep_breaks=False):
    """Fit actual ink bounds, including accents, emoji and long words, into the box."""
    if not text.strip():
        return
    x, y, right, bottom = box
    w, h = right - x, bottom - y
    if face == "serif":
        choice = {"path": FONTS_DIR / "CormorantGaramond.ttf", "weight": 700}
    elif face == "body":
        choice = {**FONT_CHOICES_BY_ID["inter"], "weight": 470}
    else:
        choice = SCRIPT if face == "script" else FONT_CHOICES_BY_ID[face]
    lo, hi, best = 5, size, None
    while lo <= hi:
        px = (lo + hi) // 2
        f = _load_font(px, choice)
        stroke = max(1, px // 23) if outline else 0
        gap = max(2, px // 5)
        rows = []
        paragraphs = text.splitlines() if keep_breaks else [text]
        lines = [text] if single_line else (
            line for paragraph in paragraphs
            for line in _lines(paragraph, f, px, w - 2 * stroke - max(4, px // 5))
        )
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


def _portrait(im, photo, box, border):
    x, y, r, b = box
    size = r-x, b-y
    mask = Image.new("L", size)
    ImageDraw.Draw(mask).ellipse((0, 0, size[0]-1, size[1]-1), fill=255)
    d = ImageDraw.Draw(im)
    d.ellipse((x-13, y-13, r+13, b+13), fill=border, outline="#fff3c8", width=4)
    im.paste(ImageOps.fit(photo, size, centering=(.5, .42)), (x,y), mask)
    d.ellipse(box, outline="#fff5c7", width=3)


# Only used to suggest the initial grammatical form of a printed byline.
_FEMININE_NAMES = frozenset("""
    мама мамуля мать маман мамочка бабушка бабуля бабка сестра подруга жена тётя тетя девушка дочь
    маша мария машка анна аня оля ольга катя екатерина елена лена наташа наталья вера валя валентина
    настя анастасия света светлана даша дарья татьяна таня алиса арина лиза елизавета юля юлия
    кристина алина ира ирина ксения ксюша виталия полина виктория вика марина карина янина яна
    соня софья софия люда людмила диана нина варя варвара алёна алена настюха
""".split())


def quote_form(author, selected=None):
    if selected in ("m", "f"):
        return selected
    words = author.casefold().split()
    return "f" if words and words[0] in _FEMININE_NAMES else "m"


PHOTO_QUOTES = ("По центру", "Внизу", "Слева", "Справа", "Полароид", "Субтитры")


def photo_quote(photo, text, author, layout):
    # Use a shallow dark gradient only under the words, leaving faces elsewhere intact.
    if layout == 4:
        im = Image.new("RGB", (1080, 1260), "#faf6e9")
        im.paste(ImageOps.fit(photo, (982, 802), Image.Resampling.LANCZOS), (49, 48))
        label(im, (60, 878, 1020, 1098 if author else 1190), text, 71, INK, "script")
        label(im, (84, 1114, 998, 1216), author, 44, "#605b51", "pt_serif")
        return im
    im = ImageOps.fit(photo, (1080, 1080), Image.Resampling.LANCZOS)
    if layout == 0:
        im = ImageEnhance.Brightness(im).enhance(.58)
        label(im, (74, 110, 1006, 794 if author else 970), f"«{text}»", 96,
              "white", "pt_serif", outline="#121117")
        label(im, (74, 825, 1006, 984), author, 57, "#fff2c3", "script", outline="#121117")
        return im
    side = layout in (2, 3)
    mask = Image.linear_gradient("L").point(lambda z: min(226, max(0, (z - 75) * 1.65)))
    if side:
        mask = mask.transpose(Image.Transpose.ROTATE_270 if layout == 2 else Image.Transpose.ROTATE_90)
    im.paste((8, 8, 16), (0, 0, 1080, 1080), mask.resize(im.size))
    x, y, right = {1: (56, 512, 1024), 2: (60, 98, 592), 3: (488, 98, 1020),
                   5: (64, 599, 1016)}[layout]
    align = "left" if side else "center"
    label(im, (x, y, right, 875 if author else 996), text, 78 if side else 84,
          "#ffe337" if layout == 5 else "white", "rubik" if layout == 5 else "pt_serif",
          align, outline="#111220")
    if author:
        label(im, (x, 902, right, 1012), author, 46, "white", "body", align, outline="#111220")
    return im


def print_quote(text, author, style):
    """Standalone print and screen pastiches. Keep user text within measured boxes."""
    name = author or "Автор неизвестен"
    if style == 19:  # Blue enamel street plate
        im = Image.new("RGB", (1080, 820), "#073d80")
        d = ImageDraw.Draw(im)
        for k, w in [(18, 8), (33, 2)]:
            d.rounded_rectangle((k, k, 1079-k, 819-k), 22, outline="white", width=w)
        for x in (56, 1024):
            for y in (58, 762):
                d.ellipse((x-9,y-9,x+9,y+9), "#c2c7d0", INK, 2)
        label(im, (87, 67, 993, 178), "ДОМ ОБРАЗЦОВОГО СОДЕРЖАНИЯ", 61, "white", "oswald")
        d.line((78, 201, 1002, 201), "white", 4)
        label(im, (78, 233, 1002, 586), text.upper(), 93, "white", "oswald")
        d.line((78, 625, 1002, 625), "white", 4)
        label(im, (86, 646, 994, 755), name, 56, "white", "pt_serif")
    elif style == 20:  # Gallery caption
        im = Image.new("RGB", (1080, 910), "#e8e2d4")
        d = ImageDraw.Draw(im)
        d.rectangle((75, 96, 1030, 868), "#b0aa9f")
        d.rectangle((60, 75, 1015, 847), "#fffef8")
        label(im, (118,124,955,176), "МУЗЕЙ БЫТА     /     ЗАЛ 04", 32, "#777166", "body", "left")
        label(im, (118,207,955,320), name, 62, INK, "serif", "left")
        label(im, (118,345,955,644), f"«{text}»", 73, INK, "pt_serif", "left")
        d.line((118,685,956,685), "#847764", 2)
        label(im, (118,714,950,792), "Личная переписка. Пальцем по стеклу.", 35, INK, "body", "left")
    elif style == 21:  # Thermal receipt
        im = Image.new("RGB", (940, 1110), "#363333")
        d = ImageDraw.Draw(im)
        d.rectangle((76,44,864,1066), "#fffdef")
        for x in range(76,865,26):
            for y, k in [(44,1), (1066,-1)]:
                d.polygon([(x,y),(x+13,y+k*12),(x+26,y)], "#363333")
        for y in (216,695,837):
            for x in range(114,819,28):
                d.line((x,y,x+14,y), INK, 3)
        label(im, (110,91,830,188), "КАССОВЫЙ ЧЕК   № 0001", 49, INK, "roboto_condensed")
        label(im, (111,247,829,656), text, 64, INK, "body", "left")
        label(im, (111,719,827,815), "КАССИР   " + name, 37, INK, "body", "left")
        label(im, (116,855,824,930), "ИТОГ                              0,00 ₽", 45)
        for x in range(190,750,9):
            d.rectangle((x,951,x+1+(x*31%7),1017),INK)
    elif style == 22:  # Karaoke
        im = _background(3).resize((1080, 810))
        im = ImageEnhance.Brightness(im).enhance(.46)
        d = ImageDraw.Draw(im)
        label(im,(48,30,1032,114),"КАРАОКЕ   •   " + name,43,"white","oswald",outline="#3d165d")
        for j in range(4):
            d.ellipse((67+j*45,354,94+j*45,381), "#ffde00" if j < 3 else "white")
        label(im,(48,415,1032,702),text,83,"#fff23e","rubik",outline="#151052")
        d.rounded_rectangle((55,746,1025,756),5,"#bab5e2")
        d.rounded_rectangle((55,746,631,756),5,"#fff23e")
    elif style == 23:  # Old school exercise book
        im = Image.new("RGB",(1080,1080),"#fffef1")
        d = ImageDraw.Draw(im)
        for i in range(0,1080,44):
            d.line((i,0,i,1080),"#b9daef",2)
            d.line((0,i,1080,i),"#b9daef",2)
        d.line((932,0,932,1080),"#f87c81",4)
        label(im,(57,72,898,187),"Классная работа",67,"#214384","script")
        label(im,(68,234,895,711),text,79,"#214384","script")
        label(im,(108,749,899,880),name,52,"#214384","script")
        label(im,(945,180,1052,341),"2",111,"#bd2031","script")
        label(im,(256,896,1024,1027),"Родители, распишитесь!",47,"#bd2031","script")
    elif style == 24:  # Classified ad
        im = Image.new("RGB",(1080,1060),"#f8e561")
        d = ImageDraw.Draw(im)
        d.rectangle((24,23,1056,788),outline=INK,width=7)
        label(im,(50,42,1030,226),"ВНИМАНИЕ!",154,"#bb191d","oswald")
        label(im,(63,248,1017,588),text,82,INK,"rubik")
        label(im,(64,627,1016,751),name,55,INK,"pt_serif")
        for x in range(0,1080,135):
            d.line((x,801,x,1060),INK,2)
            stub = Image.new("RGB",(254,120),"#f8e561")
            label(stub,(6,6,248,114),"забрать себе",32,INK,"roboto_condensed")
            im.paste(stub.transpose(Image.Transpose.ROTATE_90),(x+7,804))
    elif style == 25:  # Internet forum signature
        im = Image.new("RGB",(1080,830),"#16191d")
        d = ImageDraw.Draw(im)
        d.rectangle((0,0,1080,105),"#444c5e")
        label(im,(42,12,1040,91),"ICQ    /    Статус пользователя",43,"white","body","left")
        for j,xy in enumerate([(0,-36),(25,-25),(36,0),(25,25),(0,36),(-25,25),(-36,0),(-25,-25)]):
            x,y=106+xy[0],232+xy[1]
            d.ellipse((x-19,y-19,x+19,y+19), "#e94036" if j==6 else "#73db38",INK,2)
        d.ellipse((85,211,127,253),"#ffd230",INK,2)
        label(im,(198,145,1020,242),name,55,"#a3edff","rubik","left")
        label(im,(201,259,1020,310),"Нет на месте • 2007",30,"#a1a7b2","body","left")
        d.rounded_rectangle((52,370,1028,760),18,"#282d34")
        label(im,(88,398,992,732),text,72,"#99ee55","body","left")
    elif style == 26:  # Soviet-style poster
        im = Image.new("RGB",(960,1100),"#a6211b")
        d = ImageDraw.Draw(im)
        for x in range(-1300,2350,170):
            d.polygon([(480,675),(x,0),(x+92,0)],"#dc4731")
        d.polygon([(0,522),(960,397),(960,897),(0,999)],"#1d2121")
        label(im,(53,83,907,349),"ТОВАРИЩИ!",150,"#fff2bf","oswald",outline="#8c1517")
        label(im,(55,527,905,861),text.upper(),97,"#fff2bf","oswald")
        label(im,(51,975,909,1072),name.upper(),53,"#ffdfaa","roboto_condensed")
    elif style == 27:  # Teletext
        im = Image.new("RGB",(1080,835),"#090b0f")
        d=ImageDraw.Draw(im)
        label(im,(43,21,1037,99),"P. 101      ТЕЛЕТЕКСТ      21:45",44,"#74e6e5","roboto_condensed")
        d.rectangle((40,116,1040,243),"#231cdb")
        label(im,(62,130,1018,227),name.upper(),60,"#ffef33","oswald")
        label(im,(57,275,1023,682),text,76,"white","roboto_condensed","left")
        for i,(tag,col) in enumerate(zip(("НОВОСТИ","СПОРТ","ПОГОДА","ВЫХОД"),("#f63332","#4ad041","#f7ed00","#03dfff"))):
            label(im,(i*255+33,719,i*255+280,795),tag,38,col,"oswald")
        for y in range(0,835,4):
            d.line((0,y,1080,y),fill=0,width=1)
    else:  # Wrapper insert
        im = Image.new("RGB",(1080,1050),"#fff6ce")
        d=ImageDraw.Draw(im)
        d.rectangle((24,24,1056,1026),outline="#d83045",width=9)
        label(im,(55,49,1025,182),"Мудрость — это…",93,"#c42242","script")
        for x,c in [(402,"#ffaa32"),(664,"#fbcd2e")]:
            d.ellipse((x-144,204,x+144,492),c,INK,5)
            for s in (-1,1):
                d.ellipse((x+s*50-10,307,x+s*50+10,341),INK)
            d.arc((x-83,300,x+83,431),10,170,INK,6)
        label(im,(70,534,1010,828),text,77,INK,"pt_serif")
        label(im,(60,859,1020,983),name,50,"#ba193d","script")
    return im


def quote(text, author, style, form=None):
    female = quote_form(author, form) == "f"
    if style >= 19:
        return print_quote(text, author, style)
    if style >= 7:
        return extra_quote(text, author, style, female)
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
        label(im, (95, 183, 985, 270), author or ("НЕИЗВЕСТНАЯ" if female else "НЕИЗВЕСТНЫЙ"), 71, "white")
        phrase = "ПРОИЗНЕСЛА СЛЕДУЮЩЕЕ" if female else "ПРОИЗНЁС СЛЕДУЮЩЕЕ"
        label(im, (100, 296, 980, 350), phrase, 36, GOLD, "oswald")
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
        label(im, (65,152,1015,237), author or ("Незнакомка" if female else "Неизвестный автор"), 53, "#285756", align="left")
        label(im, (68,264,1012,583), f"«{text}»", 63, INK, "pt_serif", "left")
        d.line((65,627,1015,627), "#285756", 3)
        questions = ("Что она хотела сказать? Зачем она это сделала?" if female
                     else "Что он хотел сказать? Зачем он это сделал?")
        label(im, (65,656,1015,772), "Вопросы к тексту. " + questions, 37, "#285756", align="left")
        label(im, (490,788,590,828), "147", 25)
    else:
        im = Image.new("RGB", (1080, 715), "#edf0f7")
        d = ImageDraw.Draw(im)
        d.rectangle((0,0,1080,93), fill="#566b99")
        label(im, (35,15,1045,77), "Форум   /   Обо всём   /   Нужен совет", 34, "white", align="left")
        d.rectangle((30,122,1050,676), fill="white", outline="#acbdd7", width=3)
        label(im, (65,146,1015,213), author or ("Гостья" if female else "Гость"), 41, "#495e98", align="left")
        label(im, (65,239,1015,515), text, 54, INK, "pt_serif", "left")
        d.line((65,552,1015,552), "#acbdd7", 2)
        label(im, (65,577,1015,641), "Сообщений: 1     •     Предупреждений: 12", 31, "#596d8d", align="left")
    return im


def card(title, wish, photo, style, background=None):
    if background:
        im = ImageOps.fit(background, (1080,1080), Image.Resampling.LANCZOS)
        style = 2
    elif style >= SMILE_START:
        im = tile("smiles", style - SMILE_START, size=(1080, 720))
        if photo:
            place_subject(im, photo, (12, 144, 401, 585))
        ink = ("#132bab", "#8c064b", "#282081", "#891944")[style % 4]
        for (x, y, x2, y2), line in [((23, 8, 1057, 136), title), ((21, 564, 1059, 706), wish)]:
            label(im, (x+4, y+5, x2+4, y2+5), line.upper(), 91, "#532976", "rubik", outline="#442879")
            label(im, (x, y, x2, y2), line.upper(), 91, ink, "rubik", outline="white")
        return im
    elif style < 2:
        im = _background(2 + style)
    else:
        im = tile(f"cards{1 + (style - 2) // 9}", (style - 2) % 9)
    night = style in (1, 5, 6, 11, 13, 15, 19)
    if photo:
        box = (510, 270, 1040, 776) if style == 4 else (90, 237, 990, 776)
        place_subject(im, photo, box)
    outline = "#371268" if night else "#982149"
    title_box = (438, 22, 1040, 257) if style == 4 else (48, 34, 1032, 225 if photo or style >= 2 else 523)
    label(im, title_box, title, 112 if photo else 146,
          "#fff6ae", "script", outline=outline)
    label(im, (75, 788 if photo or style >= 2 else 552, 1005, 1025 if photo or style >= 2 else 833), wish,
          63, "#fffdf2", "script", outline=outline)
    return im


def _paper(paper):
    if paper < 4:
        with Image.open(ASSETS / "papers.jpg") as sheet:
            w, h = sheet.width // 2, sheet.height // 2
            x, y = paper % 2 * w, paper // 2 * h
            return sheet.crop((x+3,y+3,x+w-3,y+h-3)).resize((1500,1000),Image.Resampling.LANCZOS)
    if paper == 4:
        im = Image.new("RGB", (1500,1000), "#fbfaf0")
        d = ImageDraw.Draw(im)
        for offset, stroke, color in [(20,17,"#123d36"),(38,4,"#be954b"),(51,2,"#123d36"),
                                      (66,4,"#123d36"),(74,1,"#be954b")]:
            d.rectangle((offset,offset,1499-offset,999-offset), outline=color, width=stroke)
        for x in (74,1425):
            for y in (74,925):
                d.regular_polygon((x,y,56),4,fill="#123d36")
                d.regular_polygon((x,y,40),4,outline="#e7bc67",width=3)
                for angle in (0,45):
                    d.regular_polygon((x,y,19),4,rotation=angle,fill="#e7bc67")
    else:
        im = Image.new("RGB", (1500,1000), "#eee4cc")
        d = ImageDraw.Draw(im)
        for i in range(32,69,7):
            d.rectangle((i,i,1499-i,999-i),outline="#7b6542",width=1)
        for x in (128,1372):
            for y in (128,872):
                for i in range(0,180,15):
                    d.regular_polygon((x,y,77),4,rotation=i,outline="#784325",width=1)
                d.ellipse((x-40,y-40,x+40,y+40),fill="#eee4cc",outline="#784325",width=3)
                d.regular_polygon((x,y,25),8,fill="#784325")
    return im


def document(index, name, photo, paper=0, *, body=None, background=None, title=None):
    if title is None:
        _, title, reason, detail = DOCS[index]
    else:
        title = title.upper()
        reason, detail = "", ""
    if body is not None:
        reason, detail = body
    im = _paper(paper)
    if background:
        bg = ImageOps.fit(background, im.size, Image.Resampling.LANCZOS)
        center = (160,122,1340,887)
        tint = "#061634" if paper == 3 else "#fffcee"
        im = Image.blend(bg, Image.new("RGB", bg.size, tint), .73)
        ImageDraw.Draw(im).rectangle(center, outline="#b98f49", width=4)
    ink, heading, gold = (
        ("#392521", "#852016", "#a46e28"), ("#472516","#aa1510","#ae7021"),
        ("#102945","#164583","#487bb0"), ("#fff6dc","#ffe098","#d3a753"),
        ("#14352c","#123d36","#996a25"), ("#44291b","#5b2919","#805535"),
    )[paper]
    d = ImageDraw.Draw(im)
    label(im, (248,145,1252,274), title, 145, heading, "serif", single_line=len(title) <= 23)
    for x1,x2 in ((455,720),(780,1045)):
        d.line((x1,310,x2,310), gold, 3)
    d.polygon([(730,310),(750,300),(770,310),(750,320)],fill=gold)
    award = title in ("ГРАМОТА", "БЛАГОДАРНОСТЬ")
    left, right = (472,1310) if photo else (193,1307)
    if photo:
        _portrait(im, photo, (182,390,438,646), gold)
    if name:
        label(im,(left,346,right,397), "НАГРАЖДАЕТСЯ" if award else "НА ИМЯ",37,ink,"serif")
        label(im,(left,417,right,535),name,94,heading,"serif")
    start = 552 if name else 370
    split = 648 if name else 565
    label(im,(left,start,right,split if detail else 736),reason,58 if name else 78,ink,"serif")
    if detail:
        label(im,(left,split+13,right,736),detail,35 if name else 46,ink,"pt_serif")
    d.line((366,784,1134,784),gold,2)
    label(im,(361,804,747,868),"Председатель комиссии",29,ink,"pt_serif")
    label(im,(760,792,1140,878),"Никеланджело",42,heading,"script")
    return im


def _news_photo(photo, size):
    canvas = ImageOps.fit(photo, size).filter(ImageFilter.GaussianBlur(24))
    foreground = ImageOps.contain(photo, size, Image.Resampling.LANCZOS)
    canvas.paste(foreground, ((canvas.width-foreground.width)//2, (canvas.height-foreground.height)//2))
    return canvas


def _headline(im, box, text, lead, size, color, face, align="center"):
    x,y,r,b = box
    if not lead:
        label(im, box, text, size, color, face, align)
        return
    split = y + int((b-y) * (.52 if len(text)<65 else .58))
    label(im,(x,y,r,split),text,size,color,face,align)
    label(im,(x,split+18,r,b),lead,39,color,"body",align)


def news(text, photo, style, lead=""):
    if style >= 4:
        return extra_news(text, photo, style, lead)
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
        label(im, (75, 58, 1004, 115), "Чат подъезда  •  СРОЧНО", 43, "#71cffb", face, "left")
        im.paste(_news_photo(photo, (988, 621)), (46, 144))
        _headline(im, (76, 790, 1004, 1076), text, lead, 67, fg, face, "left")
        d.rounded_rectangle((74, 1104, 250, 1172), 34, fill="#293d50")
        label(im, (82, 1109, 241, 1166), "🤡  147", 36, fg)
        label(im, (741, 1114, 1005, 1161), "1,2 тыс.   14:06", 33, "#98acbf", face)
        return im
    im = Image.new("RGB", (1080, 1150), bg)
    d = ImageDraw.Draw(im)
    d.rectangle((0,0,1080,103), fill=accent)
    label(im, (36,13,1044,90), masthead, 50, "white", face)
    if style == 2:
        photo = ImageOps.grayscale(photo).convert("RGB")
    im.paste(_news_photo(photo, (1080, 683)), (0, 104))
    d.rectangle((0,787,1080,798), fill=accent)
    _headline(im, (42,823,1038,1108), text.upper() if style < 2 else text, lead, 83, fg, face,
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


def render(spec, raw=None, backdrop=None):
    background = _prepare_photo(backdrop, 1500, pad=False) if backdrop else None
    kind = spec["kind"]
    if kind == "card" and raw:
        with Image.open(BytesIO(raw)) as src:
            photo = ImageOps.exif_transpose(src).convert("RGBA")
        photo.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
    else:
        photo = _prepare_photo(raw, 1280, pad=False) if raw else None
    if kind == "degrade":
        if spec.get("layout"):
            layout = spec["layout"]
            renderer = make_demotivator if layout["fmt"] == "demotivator" else make_classic_meme
            photo = _prepare_photo(renderer(raw, layout["top"], layout["bottom"]).getvalue(), 1280, pad=False)
        elif spec.get("overlay"):
            first, _, rest = spec["overlay"].partition("\n")
            meme = make_classic_meme(raw, first if rest else "", rest or first)
            photo = _prepare_photo(meme.getvalue(), 1280, pad=False)
        return degrade(photo, spec["level"])
    if kind == "quote":
        if background:
            im = photo_quote(background, spec["text"], spec["author"], spec.get("quote_layout", 0))
        else:
            im = quote(spec["text"], spec["author"], spec["style"], spec.get("form"))
    elif kind == "card":
        im = card(spec["text"], spec["wish"], photo, spec["style"], background)
    elif kind == "news":
        im = news(spec["text"], photo, spec["style"], spec.get("lead", ""))
    elif kind == "document":
        body = (spec["reason"], spec["detail"]) if "reason" in spec else None
        im = document(spec.get("style"), spec["name"], photo, spec.get("paper", 0),
                      body=body, background=background, title=spec.get("title"))
    else:
        raise ValueError(kind)
    return degrade(im, spec["level"]) if spec.get("level") else _jpeg(im)


def tile(atlas, index, size=(1080, 1080)):
    with Image.open(ASSETS / f"{atlas}.jpg") as sheet:
        w, h = sheet.width // 3, sheet.height // 3
        x, y = index % 3 * w, index // 3 * h
        return sheet.crop((x+4, y+4, x+w-4, y+h-4)).resize(size, Image.Resampling.LANCZOS)


def extra_quote(text, author, style, female=False):
    if style < 16:
        im = tile("quotes", style - 7)
        if style == 9:
            label(im, (255, 170, 971, 726), text, 83, "#472413", "pt_serif")
            label(im, (256, 736, 970, 896), author, 50, "#7b321c", "script")
        elif style == 13:
            label(im, (175, 167, 910, 610), text, 84, "#f5eee4", "pt_serif")
            label(im, (285, 649, 917, 830), author, 49, GOLD)
        elif style == 14:
            label(im, (92, 75, 1010, 495), text, 85, "white", "script", outline="#231834")
            label(im, (383, 530, 997, 646), author, 42, "#ffe6b5", outline="#371929")
        else:
            left = {7: 576, 8: 601, 10: 553, 11: 570, 12: 412, 15: 565}[style]
            face = {7: "oswald", 11: "script", 15: "rubik"}.get(style, "pt_serif")
            accent = {7: "white", 8: "#bbdfff", 11: "#ff71a2", 12: "#ffedd8"}.get(style, GOLD)
            label(im, (left, 127, 1008, 756), text, 71, "white", face, outline="#291e25")
            label(im, (left, 805, 1008, 957), author, 40, accent, outline="#291e25")
        return im

    if style == 16:
        im = Image.new("RGB", (1080, 852), "#362425")
        d = ImageDraw.Draw(im)
        for i in range(10, 850, 11):
            d.line((0,i,1080,i), "#5b3830", 3)
        d.rounded_rectangle((29,32,1049,807), 58, "#15131b", "#af866a", 9)
        d.rounded_rectangle((66,65,913,770), 84, "#112e72", "#68667c", 7)
        for y in range(121, 750, 7):
            d.line((93,y,879,y), "#183d8b", 2)
        for y in (172, 312):
            d.ellipse((936,y-40,1016,y+40), "#604941", "#dab795", 4)
            d.line((970,y+23,982,y-23), "#edddc3", 7)
        for y in range(433,727,14):
            d.line((936,y,1015,y), "#554d4d", 5)
        label(im,(116,105,858,203),"ПОЛЕ ЧУДЕС",70,"#fff161","oswald",outline="#811942")
        label(im,(109,245,867,562),text,62,"white","rubik",outline="#091740")
        label(im,(116,605,852,718),author or "Сектор «Приз»",44,"#8cffdd")
    elif style == 17:
        im = Image.new("RGB", (1220, 815), "#3f231c")
        d = ImageDraw.Draw(im)
        for x in (25, 610):
            d.rectangle((x,22,x+582,785), fill="#f3e7c9", outline="#a08262", width=5)
        for i in range(40):
            d.line((610-i,28,610-i,781), (162+2*i,146+2*i,121+2*i))
        im.paste(ImageOps.fit(tile("quotes",3),(378,455),centering=(.22,.5)), (114,109))
        label(im,(74,610,530,727),author or ("Имя неизвестно" if female else "Автор неизвестен"),49,INK,"pt_serif")
        label(im,(671,70,1138,122),"ИЗ ЛИЧНОЙ ПЕРЕПИСКИ",25,"#7a5232")
        d.line((674,142,1139,142),"#7a5232",2)
        label(im,(670,191,1138,658),text,53,INK,"pt_serif")
        label(im,(822,700,980,744),"183",27,INK,"pt_serif")
    else:
        im = Image.new("RGB",(1080,840),"#f4f6fb")
        d = ImageDraw.Draw(im)
        d.rectangle((0,0,1080,108),fill="#0644b8")
        label(im,(44,16,480,88),"@ Ответы",50,"#ffbd13",align="left")
        label(im,(600,23,1032,92),"Вопрос решён",33,"white")
        label(im,(52,142,1028,235),"Что вы об этом думаете?",57,INK,align="left")
        d.rounded_rectangle((36,270,1044,791),23,"white","#bdcfda",3)
        d.line([(72,333),(85,347),(108,315)],fill="#358551",width=8)
        label(im,(128,298,1007,371),"Лучший ответ",42,"#358551",align="left")
        label(im,(70,390,1007,476),author or ("Пользовательница удалена" if female else "Пользователь удалён"),38,"#2865ae",align="left")
        label(im,(70,509,1007,748),text,51,INK,"roboto_condensed","left")
    return im


def extra_news(text, photo, style, lead):
    im = Image.new("RGB", (1080, 1220), "#faf2d9")
    d = ImageDraw.Draw(im)
    if style == 5:
        label(im,(48,39,1032,180),"Сельская новь",134,INK,"pt_serif")
        d.line((38,200,1042,200),INK,6)
        label(im,(44,213,1036,258),"ГАЗЕТА СЕЛА НИЖНИЕ ПЫЖИ   •   № 48",32,INK,"oswald")
        im.paste(_news_photo(photo.convert("L").convert("RGB"),(996,556)),(42,280))
        d.line((42,852,1038,852),INK,3)
        _headline(im,(52,879,1028,1170),text, lead, 87,INK,"pt_serif")
    elif style == 8:
        d.rectangle((0,0,1080,1220),"#edf0f5")
        d.rounded_rectangle((24,23,1056,1197),38,"white")
        d.ellipse((54,58,164,168),fill="#3380c6")
        label(im,(60,70,158,156),"П",62,"white")
        label(im,(191,49,1020,112),"Подслушано в гаражах",46,"#204e7c",align="left")
        label(im,(194,118,658,163),"сегодня в 15:43",30,"#758497",align="left")
        _headline(im,(56,222,1024,462),text, lead, 57,INK,"roboto_condensed","left")
        im.paste(_news_photo(photo,(1000,565)),(40,497))
        label(im,(62,1096,1011,1165),"❤  14       Комментарии  3       Поделиться",33,"#497596",align="left")
    elif style == 10:
        im.paste(_news_photo(photo,(1080,1220)))
        label(im,(30,19,1040,218),"БОМОНД",198,"white","pt_serif",outline="#29102b")
        label(im,(42,232,688,281),"ДЕКАБРЬ    /    ЛИЦО НОМЕРА",32,"white",outline="#29102b")
        d.rectangle((29,813,1049,1171),"#ae1256")
        _headline(im,(55,840,1024,1145),text, lead, 90,"white","pt_serif","left")
    elif style == 7:
        d.rectangle((0,0,1080,1220),"#ffe41a")
        d.rectangle((0,0,1080,156),"#d10219")
        label(im,(28,7,1052,147),"ВОТ ЭТО ДА!",115,"white","oswald",outline="#51111a")
        im.paste(_news_photo(photo,(1080,682)),(0,157))
        d.ellipse((451,292,803,644),outline="red",width=15)
        d.polygon([(32,301),(308,425),(277,359),(451,485),(231,517),(294,466),(26,361)],fill="red",outline="white",width=6)
        _headline(im,(37,854,1043,1186),text.upper(), lead, 97,"#141821","oswald")
    else:
        title, main, accent, sub = {
            4: ("ДЕЖУРНЫЙ ГАРАЖ","#14161b","#c21a12","ХРОНИКА ПРОИСШЕСТВИЙ   •   23:40"),
            6: ("ВЕСТИ ДВОРА","#032d77","#2273d2","ПРЯМОЙ ЭФИР    /    НАШ КОРРЕСПОНДЕНТ"),
            9: ("ЭКСТРЕННЫЙ ВЫПУСК","#ac0915","#241b29","СРОЧНО     •     СРОЧНО     •     СРОЧНО"),
        }[style]
        bg = _news_photo(photo,(1080,792))
        if style == 4:
            bg = ImageEnhance.Color(bg).enhance(.25)
            overlay = ImageDraw.Draw(bg, "RGBA")
            for y in range(0,792,5):
                overlay.line((0,y,1080,y),(40,49,52,80))
        im.paste(bg)
        d.polygon([(0,28),(791,28),(746,137),(0,137)],main)
        label(im,(32,38,729,128),title,70,"white","oswald","left")
        d.rectangle((0,717,1080,799),accent)
        label(im,(37,728,1041,786),sub,40,"white","oswald","left")
        d.rectangle((0,800,1080,1220),main)
        _headline(im,(46,833,1034,1171),text, lead, 83,"white","roboto_condensed","left")
    return im


STYLES = {"quote": QUOTES, "card": BACKGROUNDS, "news": NEWS, "document": PAPERS}


def pages(kind):
    count = len(STYLES[kind])
    size = 5 if kind == "quote" else 6
    return [range(i, min(i + size, count)) for i in range(0, count, size)]


def preview_path(kind, page):
    return ASSETS / "previews" / f"{kind}-{page}.jpg"
