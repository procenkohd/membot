"""Short Telegram conversations for the extra meme formats."""
import asyncio
import logging
import random
from uuid import uuid4

from aiogram import F
from aiogram.filters import StateFilter
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InputMediaPhoto, FSInputFile, BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

import greetings
import news_leads
import render_store
import stickers
import studio_render as art
import ui
import usage_stats

logger = logging.getLogger(__name__)
BUTTON = "🎨 Ещё форматы"
MODES = {
    "quote": "🏛 Увековечить цитату",
    "card": "🌹 Открытка",
    "news": "📰 Сделать новость",
    "document": "📜 Шуточный документ",
    "degrade": "🫠 Всратизация",
}
STYLES = art.STYLES
FAVORITES = "⭐ Избранное"
DIRECT = {"🏛 Цитата": "quote", "🌹 Открытка": "card", "📰 Новость": "news",
          "📜 Документ": "document", "🫠 Всратизация": "degrade"}
FIRST_STEP = {"quote": "quote_text", "news": "news_photo", "card": "card",
              "document": "document", "degrade": "degrade_photo"}
OPTIONS = {
    "mode": list(MODES.items()),
    "quote": [(str(i), name) for i, name in enumerate(art.QUOTES)],
    "news": [(str(i), name) for i, name in enumerate(art.NEWS)],
    "card": [(str(i), c[0]) for i, c in enumerate(art.CARDS)],
    "document": [(str(i), c[0]) for i, c in enumerate(art.DOCS)],
    "photo_optional": [("skip", "Без фото")],
    "name": [("skip", "Без имени")],
    "author": [("skip", "Без имени")],
    "lead": [("skip", "Без лида")],
    "background": [("skip", "Вернуть шаблон")],
    "change_photo": [("skip", "Убрать фото")],
}
PROMPTS = {
    "mode": "что делаем?",
    "quote": "как увековечим?",
    "news": "выбери редакцию.",
    "card": "по какому поводу поздравляем?",
    "document": "какую бумажку выдаём?",
    "quote_text": ("перешли сообщение или напиши цитату. имя из пересылки не добавляю.\n\n"
                   "можно сразу подписать вручную. например\nя уже выехал\n— Серёга\n\n"
                   "под цитатой можно указать автора и загрузить фото кнопкой «🖼 Свой фон»."),
    "author": "кто автор? напиши имя или оставь цитату без подписи.",
    "photo_optional": "пришли фото для рамки или нажми «Без фото».",
    "news_photo": "пришли фото. заголовок можно написать прямо под ним или следующим сообщением.",
    "headline": "теперь напиши заголовок новости.",
    "lead": "напиши короткую подводку под заголовком или нажми «Без лида».",
    "body": "что написать в документе? первая строка — основной текст, ниже можно дописать пояснение.",
    "background": "пришли картинку для фона. текст останется на месте.",
    "overlay": "пришли подпись. одна строка — низ, две — верх и низ. минус уберёт подпись.",
    "change_photo": "пришли новое фото. подпись и оформление останутся.",
    "name": "на чьё имя выписать? напиши имя или нажми «Без имени».",
    "own_doc": ("первая строка — название, ниже — текст. например\n\n"
                "ПРОПУСК\nРазрешается пройти на кухню после полуночи.\nОбратно с бутербродом.\n\n"
                "имя и фото можно добавить дальше."),
    "occasion": "первая строка — повод, вторая — пожелание (необязательно).",
    "degrade_photo": "пришли картинку, которую не жалко. оригинал останется в чате.",
}
LIMITS = {"quote_text": 350, "author": 60, "headline": 180, "name": 60, "occasion": 180,
          "lead": 140, "body": 200, "own_doc": 261, "overlay": 180}


class Studio(StatesGroup):
    waiting = State()


def button(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def field(kind):
    return "paper" if kind == "document" else "style"


def current(spec):
    return spec.get(field(spec["kind"]), 0)


def initial(kind, uid, selected=None):
    spec = {"kind": kind}
    if kind in STYLES:
        i = selected if selected is not None else render_store.preferences(uid, kind)[0]
        if kind == "news" and selected is None:
            i = random.choice([j for j in range(len(art.NEWS)) if j != i])
        if i is not None and 0 <= i < len(STYLES[kind]):
            spec[field(kind)] = i
        elif kind != "card":
            spec[field(kind)] = 0
    return spec


def next_picture(spec, collection):
    name = greetings.next_picture(spec, collection)
    spec["style"] = art.BACKGROUNDS.index(name)


def next_holiday(spec, uid):
    index = render_store.draw_holiday(uid, len(greetings.HOLIDAYS), spec.get("holiday"),
                                      featured=greetings.FEATURED)
    title, wish = greetings.HOLIDAYS[index]
    spec.update(holiday=index, text=title, wish=wish)


async def headline(spec, text):
    spec.update(text=text, lead=await asyncio.to_thread(news_leads.pick, text))
    spec["history"] = [spec["lead"]]


def split_signature(text):
    """Only parse an explicit signature in a typed quote, never forwarded content."""
    quote, _, line = text.rpartition("\n")
    line = line.strip()
    if quote.strip() and line.startswith(("— ", "– ", "- ")) and not quote.lstrip().startswith(("— ", "– ", "- ")):
        return quote.strip(), line[2:].strip()
    return text, None


def form_options(spec):
    if spec["kind"] != "quote" or spec.get("background"):
        return None
    if spec["style"] == 2:
        return ("Произнёс", "Произнесла")
    if spec["style"] == 5 or (not spec.get("author") and spec["style"] in (6, 17, 18)):
        return ("Он", "Она")
    return None


def result_kb(token, spec, submitted=False, starred=False):
    rows = []
    kind = spec["kind"]
    if kind in STYLES:
        if "collection" in spec:
            rows.append([button("🎲 Ещё открытка", f"another:{token}")])
        elif "holiday" in spec:
            rows.append([button("🎲 Ещё праздник", f"daily:{token}")])
        elif "preset" in spec:
            rows.append([button("💬 Другая подпись", f"rewish:{token}")])
        elif kind == "news":
            rows.append([button("🎲 Другой лид", f"relead:{token}"), button("✍️ Свой лид", f"slead:{token}")])
        custom_quote = kind == "quote" and spec.get("background")
        if custom_quote:
            rows.append([button("⬅️", f"prev:{token}"), button("🎲 Оформление", f"spin:{token}"),
                         button("➡️", f"style:{token}")])
            rows.append([button("↩️ Вернуть шаблоны", f"templates:{token}")])
        else:
            rows.append([button("⬅️", f"prev:{token}"), button("🎲 Случайный стиль", f"spin:{token}"),
                         button("➡️", f"style:{token}")])
            styles = [button("📚 Все стили", f"grid:{token}")]
            if not spec.get("background"):
                styles.append(button("⭐ В избранном" if starred else "☆ В избранное", f"star:{token}"))
            rows.append(styles)
        text_action = "body" if kind == "document" else "stext"
        bg_action = "sphoto" if kind == "news" else "sbg"
        bg_title = "🖼 Свой фон" if kind == "quote" and not custom_quote else "🖼 Заменить фон"
        rows.append([button("✏️ Изменить текст", f"{text_action}:{token}"),
                     button(bg_title, f"{bg_action}:{token}")])
        if kind == "quote":
            author_label = "👤 Изменить автора" if spec.get("author") else "👤 Указать автора"
            rows.insert(0, [button(author_label, f"author:{token}")])
            if options := form_options(spec):
                form = art.quote_form(spec.get("author", ""), spec.get("form"))
                rows.insert(1, [button(("✓ " if value == form else "") + label, f"qform:{token}:{value}")
                                for value, label in zip(("m", "f"), options)])
        if kind in ("card", "document"):
            label = "👤 Портрет"
            if kind == "card":
                label = "👤 Изменить фото" if spec.get("photo") else "👤 Добавить фото"
            extra = [button(label, f"sphoto:{token}")]
            if kind == "document":
                extra.insert(0, button("✏️ Имя", f"stext:{token}"))
            rows.append(extra)
    elif kind == "degrade":
        rows.append([button("✏️ Изменить текст", f"overlay:{token}"),
                     button("🖼 Заменить фон", f"sphoto:{token}")])
    effects = []
    level = spec.get("level", 0)
    if level < len(art.LEVELS) - 1:
        effects.append(button("🫠 Ещё хуже" if level else "🫠 Всратизировать", f"worse:{token}"))
    if level:
        effects.append(button("↩️ Оригинал" if kind == "degrade" else "↩️ Без эффекта", f"original:{token}"))
    rows.append(effects)
    rows.append([stickers.sticker_btn(), button("✅ Отправлено", "noop") if submitted
                 else button("📮 В предложку", f"submit_custom:{token}")])
    return keyboard(rows)


def saved_kb(token, entry, uid):
    spec = entry["spec"]
    kind = spec["kind"]
    starred = kind in STYLES and current(spec) in render_store.preferences(uid, kind)[1]
    return result_kb(token, spec, entry.get("submitted", False), starred)


async def caption(spec, bot):
    kind = spec["kind"]
    if kind == "degrade":
        label = art.LEVELS[spec["level"]]
    else:
        styles = STYLES[kind]
        i = current(spec)
        label = f"{styles[i]} · {i+1}/{len(styles)}"
    if spec.get("background"):
        label = "Свой фон"
        if kind == "quote":
            label += " · " + art.PHOTO_QUOTES[spec.get("quote_layout", 0)]
    if kind in STYLES and spec.get("level"):
        label += " · " + art.LEVELS[spec["level"]]
    return label + "\n" + await ui.bot_caption(bot, kind)


def grid_kb(token, kind, page, selected):
    pages = art.pages(kind)
    items = [button(("✓ " if i == selected else "") + str(i+1), f"pick:{token}:{i}") for i in pages[page]]
    cols = 2 if len(items) <= 4 else 3
    rows = [items[i:i+cols] for i in range(0, len(items), cols)]
    nav = [button("Вернуть картинку", f"restore:{token}")]
    if page:
        nav.insert(0, button("⬅️", f"grid:{token}:{page-1}"))
    if page + 1 < len(pages):
        nav.append(button("➡️", f"grid:{token}:{page+1}"))
    return keyboard(rows + [nav])


def favorites(uid, page=0):
    items = []
    for kind, styles in STYLES.items():
        for i in render_store.preferences(uid, kind)[1]:
            if 0 <= i < len(styles):
                items.append(button(f"{MODES[kind].split()[0]} {styles[i]}", f"favuse:{kind}:{i}"))
    if not items:
        return "пока пусто. нажми «☆ В избранное» под цитатой, открыткой, новостью или документом.", None
    page = min(page, (len(items)-1)//8)
    rows = [[b] for b in items[page*8:page*8+8]]
    nav = []
    if page:
        nav.append(button("⬅️", f"favpage:{page-1}"))
    if (page+1)*8 < len(items):
        nav.append(button("➡️", f"favpage:{page+1}"))
    if nav:
        rows.append(nav)
    return "выбери оформление для новой картинки", keyboard(rows)


def step_prompt(step, spec):
    if step in ("photo_optional", "change_photo") and spec.get("kind") == "card":
        prompt = "пришли фото. вырежу человека, кота или что там у тебя и добавлю на открытку."
        if step == "photo_optional":
            prompt += " можно и «Без фото»."
        return prompt
    if step == "background" and spec["kind"] == "quote":
        return "пришли фото для цитаты. стрелками под картинкой меняй оформление, фото останется."
    return PROMPTS[step]


async def ask(message, state, step, spec, *, edit=None, page=0, replace=False):
    key = uuid4().hex[:10]
    options = OPTIONS.get(step, [])
    if step == "background" and not spec.get("background"):
        options = []
    if step == "change_photo" and (spec["kind"] in ("news", "degrade") or not spec.get("photo")):
        options = []
    cols = 2 if step in ("quote", "card", "news") else 1
    limit = 8 if step == "document" else 10
    visible = options[page*limit:(page+1)*limit]
    buttons = [button(label, f"studio:{key}:{value}") for value, label in visible]
    rows = [buttons[i:i+cols] for i in range(0, len(buttons), cols)]
    if step == "document":
        rows.insert(0, [button("✍️ Свой документ", f"studio:{key}:own")])
    if step == "card":
        rows.insert(0, [button("💐 От души", f"studio:{key}:smiles"), button("🫠 Дичь", f"studio:{key}:kitsch")])
        rows.insert(0, [button("🎲 Открытка дня", f"studio:{key}:daily"), button("✍️ Свой повод", f"studio:{key}:own")])
    nav = []
    if page:
        nav.append(button("⬅️ Назад", f"studio:{key}:back"))
    if (page+1)*limit < len(options):
        nav.append(button("Ещё ➡️", f"studio:{key}:more"))
    if nav:
        rows.append(nav)
    rows.append([button("✖️ Отмена", f"studio:{key}:cancel")])
    prompt = step_prompt(step, spec)
    if step in ("card", "document") and field(step) in spec:
        prompt += ("\nдля обычной открытки — " if step == "card" and not spec.get("favorite") else "\nоформление — ") + STYLES[step][current(spec)] + ". его можно сменить под картинкой."
    if edit and step == "quote_text":
        prompt = "пришли новую цитату. если не добавишь строку «— Имя», оставлю прежнего автора."
    if edit and step == "headline":
        prompt = "пришли новый заголовок. к нему подберу новый лид."
    if step == "news_photo":
        prompt += " короткую подводку добавлю сам."
    if edit and step == "own_doc":
        prompt = ("пришли новое название и текст. имя и фото сохранятся. сейчас так\n\n"
                  + "\n".join((spec["title"], spec["reason"], spec["detail"])).strip())
    if edit and step == "body":
        _, _, reason, detail = art.DOCS[spec.get("style", 0)]
        prompt += "\n\n" + spec.get("reason", reason) + "\n" + spec.get("detail", detail)
    if edit and step == "occasion":
        prompt += "\n\n" + spec["text"] + "\n" + spec["wish"]
    send = message.edit_text if replace else message.answer
    await send(prompt, reply_markup=keyboard(rows))
    choices = [b.callback_data.split(":")[-1] for row in rows for b in row]
    await state.update_data(studio={"key": key, "step": step, "spec": spec,
                                    "page": page, "choices": choices, "edit": edit})
    await state.set_state(Studio.waiting)


async def show_result(message, bot, user_id, spec, render_image, edit=None):
    kind = spec["kind"]
    token = edit["token"] if edit else uuid4().hex[:10]
    try:
        source = spec.get("clean_photo") or spec.get("photo")
        raw = (await bot.download(source)).read() if source else None
        background = (await bot.download(spec["background"])).read() if spec.get("background") else None
        image = BufferedInputFile(await render_image(art.render, spec, raw, background), filename="meme.jpg")
        text = await caption(spec, bot)
        entry = {"spec": spec}
        kb = saved_kb(token, entry, user_id)
        if edit:
            sent = await bot.edit_message_media(
                chat_id=message.chat.id, message_id=edit["mid"],
                media=InputMediaPhoto(media=image, caption=text, parse_mode="HTML"), reply_markup=kb)
        else:
            sent = await message.answer_photo(image, caption=text, parse_mode="HTML")
        entry.update(rendered_file_id=sent.photo[-1].file_id, message_id=sent.message_id)
        render_store.save(token, message.chat.id, user_id, entry)
        if not edit:
            await sent.edit_reply_markup(reply_markup=kb)
        if kind in STYLES and not spec.get("background") and not spec.get("collection"):
            render_store.preferences(user_id, kind, last=current(spec))
        usage_stats.record(user_id, kind)
        return True
    except Exception:
        logger.exception("Could not render studio format %s", kind)
        await message.answer("не получилось обновить картинку. попробуй ещё раз или начни заново через /start.")
        return False


async def show_grid(message, token, spec, page):
    kind = spec["kind"]
    pages = art.pages(kind)
    await message.edit_media(
        media=InputMediaPhoto(media=FSInputFile(art.preview_path(kind, page)),
                              caption=f"выбери номер оформления · страница {page+1}/{len(pages)}"),
        reply_markup=grid_kb(token, kind, page, current(spec)))


def register(dp, main_kb, reset_state, render_image, find_render, extra_menu=()):
    async def finish(message, state, bot, uid, spec, edit=None):
        if edit:
            latest = render_store.get(edit["token"], message.chat.id, uid)
            if not latest or latest["rendered_file_id"] != edit["before"]:
                await reset_state(state)
                await message.answer("картинка уже изменилась. открой редактор под ней ещё раз.")
                return
            if latest["spec"] == spec:
                await reset_state(state)
                await message.answer("оставил как было", reply_markup=main_kb)
                return
        if await show_result(message, bot, uid, spec, render_image, edit):
            await reset_state(state)
            if edit:
                await message.answer("обновил картинку выше ↑", reply_markup=main_kb)

    @dp.message(StateFilter(None), F.forward_origin, F.text, F.chat.type == "private")
    async def forwarded(message, state, bot):
        text = message.text.strip()
        if not text or len(text) > LIMITS["quote_text"]:
            await message.answer("для цитаты пришли от 1 до 350 символов")
            return
        uid = message.from_user.id
        spec = initial("quote", uid)
        spec.update(text=text, author="")
        await finish(message, state, bot, uid, spec)

    @dp.message(F.text.in_([BUTTON, FAVORITES, *DIRECT]), ~F.forward_origin)
    async def enter(message, state):
        await reset_state(state)
        if message.text == BUTTON:
            await ask(message, state, "mode", {})
        elif message.text == FAVORITES:
            text, kb = favorites(message.from_user.id)
            await message.answer(text, reply_markup=kb)
        else:
            kind = DIRECT[message.text]
            await ask(message, state, FIRST_STEP[kind], initial(kind, message.from_user.id))

    @dp.callback_query(F.data.startswith("favpage:") | F.data.startswith("favuse:"))
    async def favorite_action(callback, state):
        uid = callback.from_user.id
        parts = callback.data.split(":")
        if parts[0] == "favpage" and len(parts) == 2 and parts[1].isdigit():
            await callback.answer()
            text, kb = favorites(uid, int(parts[1]))
            await callback.message.edit_text(text, reply_markup=kb)
        elif (len(parts) == 3 and parts[1] in STYLES and parts[2].isdigit()
              and int(parts[2]) in render_store.preferences(uid, parts[1])[1]
              and int(parts[2]) < len(STYLES[parts[1]])):
            await callback.answer()
            await reset_state(state)
            kind = parts[1]
            spec = initial(kind, uid, int(parts[2]))
            if kind == "card":
                spec["favorite"] = True
            await ask(callback.message, state, FIRST_STEP[kind], spec)
        else:
            await callback.answer("этого стиля уже нет в избранном", show_alert=True)

    @dp.callback_query(F.data.startswith("studio:"))
    async def choose(callback, state, bot):
        message, uid = callback.message, callback.from_user.id
        draft = (await state.get_data()).get("studio", {})
        parts = callback.data.split(":", 2)
        step = draft.get("step")
        allowed = draft.get("choices", ["cancel", *dict(OPTIONS.get(step, []))])
        if step == "card" and "choices" not in draft:
            allowed.append("own")
        if (len(parts) != 3 or await state.get_state() != Studio.waiting.state
                or parts[1] != draft.get("key") or parts[2] not in allowed):
            await callback.answer("это старое меню. выбери формат заново", show_alert=True)
            return
        await callback.answer()
        value, spec, edit = parts[2], dict(draft["spec"]), draft.get("edit")
        if value == "cancel":
            await reset_state(state)
            await message.answer("отменил", reply_markup=main_kb)
        elif value in ("back", "more"):
            page = draft["page"] + (1 if value == "more" else -1)
            await ask(message, state, step, spec, page=page, replace=True)
        elif step == "mode":
            # Compatibility for the old "Ещё форматы" keyboard.
            next_step = "degrade_photo" if value == "degrade" else value
            await ask(message, state, next_step, initial(value, uid))
        elif step == "card":
            favorite = spec.pop("favorite", False)
            if value in ("smiles", "kitsch"):
                next_picture(spec, value)
                await finish(message, state, bot, uid, spec)
            elif value == "daily":
                next_holiday(spec, uid)
                if not favorite:
                    spec["style"] = random.randrange(len(art.BACKGROUNDS))
                await finish(message, state, bot, uid, spec)
            elif value == "own":
                await ask(message, state, "occasion", spec)
            else:
                spec.update(text=art.CARDS[int(value)][1], preset=int(value))
                greetings.next_wish(spec)
                spec.setdefault("style", int(value == "1"))
                await ask(message, state, "photo_optional", spec)
        elif step == "document" and value == "own":
            await ask(message, state, "own_doc", spec)
        elif step in ("document", "news", "quote"):
            spec["style"] = int(value)
            next_step = {"document": "name", "news": "news_photo", "quote": "quote_text"}[step]
            if step == "quote" and spec.get("text"):
                next_step = "author"
            await ask(message, state, next_step, spec)
        else:
            if step == "name":
                spec["name"] = ""
                if not edit:
                    await ask(message, state, "photo_optional", spec)
                    return
            elif step == "author":
                spec["author"] = ""
            elif step == "lead":
                spec["lead"] = ""
            elif step == "background":
                spec.pop("background", None)
                spec.pop("quote_layout", None)
            elif step == "change_photo":
                spec.pop("photo", None)
            await finish(message, state, bot, uid, spec, edit)

    menu_texts = {b.text for row in main_kb.keyboard for b in row}.union(extra_menu)

    @dp.message(Studio.waiting, lambda m: m.text not in menu_texts or bool(m.forward_origin))
    async def receive(message, state, bot):
        draft = (await state.get_data()).get("studio")
        if not draft:
            await reset_state(state)
            await message.answer("выбери формат заново", reply_markup=main_kb)
            return
        step, spec, edit = draft["step"], dict(draft["spec"]), draft.get("edit")
        text = (message.text or message.caption or "").strip()
        if step in ("news_photo", "degrade_photo", "photo_optional", "change_photo", "background"):
            if not message.photo and not (message.document and (message.document.mime_type or "").startswith("image/")):
                await ask(message, state, step, spec, edit=edit)
                return
            key = "background" if step == "background" else "photo"
            if key == "background" and spec["kind"] == "quote" and not spec.get("background"):
                # Start below the central subject. Saved photos without a layout retain the original centre style.
                spec["quote_layout"] = 1
            spec[key] = message.photo[-1].file_id if message.photo else message.document.file_id
            if spec["kind"] == "degrade":
                spec["as_document"] = bool(message.document)
                spec.pop("clean_photo", None)
            if step == "degrade_photo":
                spec.update(level=1, as_document=bool(message.document))
            if step == "news_photo":
                if not text or len(text) > LIMITS["headline"]:
                    if text:
                        await message.answer("заголовок слишком длинный, максимум 180 символов")
                    await ask(message, state, "headline", spec)
                    return
                await headline(spec, text)
        elif step in LIMITS:
            if step == "quote_text" and not message.forward_origin:
                text, author = split_signature(text)
                if author is not None:
                    if len(author) > LIMITS["author"]:
                        await message.answer("имя автора слишком длинное. пришли цитату и имя ещё раз, имя до 60 символов.")
                        return
                    spec["author"] = author
            if not text or len(text) > LIMITS[step]:
                await message.answer(f"{PROMPTS[step]} максимум {LIMITS[step]} символов.")
                return
            if step == "quote_text":
                spec["text"] = text
                spec.setdefault("author", "")
            elif step == "own_doc":
                title, _, body = text.partition("\n")
                if len(title.strip()) > 60 or len(body.strip()) > 200:
                    await message.answer("название до 60 символов, текст до 200. пришли их заново.")
                    return
                spec["title"] = title.strip()
                if not body.strip():
                    await ask(message, state, "body", spec, edit=edit)
                    return
                reason, _, detail = body.strip().partition("\n")
                spec.update(reason=reason.strip(), detail=detail.strip())
                if not edit:
                    await ask(message, state, "name", spec)
                    return
            elif step == "name":
                spec["name"] = text
                if not edit:
                    await ask(message, state, "photo_optional", spec)
                    return
            elif step == "headline":
                await headline(spec, text)
            elif step == "lead":
                spec.update(lead=text, history=[text])
            elif step == "overlay":
                spec.pop("layout", None)
                spec["overlay"] = "" if text == "-" else text
            elif step == "body":
                reason, _, detail = text.partition("\n")
                spec.update(reason=reason.strip(), detail=detail.strip())
                if not edit:
                    await ask(message, state, "name", spec)
                    return
            elif step == "occasion":
                spec.pop("collection", None)
                spec.pop("picture_history", None)
                spec.pop("holiday", None)
                spec.pop("preset", None)
                spec.pop("wish_history", None)
                title, _, wish = text.partition("\n")
                spec.update(text=title.strip(), wish=wish.strip())
                spec.setdefault("style", 0)
                if not edit:
                    await ask(message, state, "photo_optional", spec)
                    return
            else:
                spec["author" if step == "author" else "text"] = text
        else:
            await ask(message, state, step, spec, page=draft.get("page", 0))
            return
        await finish(message, state, bot, message.from_user.id, spec, edit)

    @dp.callback_query(F.data.regexp(r"^(style|prev|spin|templates|star|grid|pick|restore|author|qform|stext|sphoto|sbg|body|overlay|daily|another|rewish|slead|relead|worse|original):"))
    async def change(callback, state, bot):
        action, token, *other = callback.data.split(":")
        message, uid = callback.message, callback.from_user.id
        entry = await find_render(callback, state, token)
        if not entry or entry.get("message_id", message.message_id) != message.message_id:
            await callback.answer("не нашёл эту картинку, отправь её заново", show_alert=True)
            return
        spec = dict(entry["spec"])
        kind = spec["kind"]
        if action == "original" and kind == "degrade":
            await callback.answer()
            send = message.answer_document if spec.get("as_document") else message.answer_photo
            await send(spec["photo"])
            return
        if action == "worse":
            if kind not in STYLES and kind != "degrade":
                layout = spec.get("layout")
                spec = {"kind": "degrade", "level": 1, "photo": entry["rendered_file_id"]}
                if entry.get("source_file_id") and layout:
                    spec.update(clean_photo=entry["source_file_id"], layout=layout)
            elif spec.get("level", 0) < len(art.LEVELS) - 1:
                spec["level"] = spec.get("level", 0) + 1
            else:
                await callback.answer("дальше уже некуда")
                return
            await callback.answer()
            await show_result(message, bot, uid, spec, render_image)
            return
        if kind not in STYLES and not (kind == "degrade" and action in ("overlay", "sphoto")):
            await callback.answer("эта кнопка здесь не работает")
            return
        i = current(spec)
        size = len(STYLES.get(kind, ()))
        target = {"token": token, "mid": message.message_id, "before": entry["rendered_file_id"]}
        if kind == "quote" and spec.get("background"):
            if action in ("style", "prev", "spin", "templates"):
                if action == "templates":
                    spec.pop("background")
                    spec.pop("quote_layout", None)
                else:
                    count = len(art.PHOTO_QUOTES)
                    step = random.randrange(1, count) if action == "spin" else (1 if action == "style" else -1)
                    spec["quote_layout"] = (spec.get("quote_layout", 0) + step) % count
                await callback.answer()
                await show_result(message, bot, uid, spec, render_image, target)
                return
            if action in ("pick", "grid", "star"):
                await callback.answer("сначала верни шаблоны под цитатой")
                return
        if action == "qform":
            if not form_options(spec) or other not in (["f"], ["m"]):
                await callback.answer("выбери форму под текущей цитатой")
                return
            if other[0] == art.quote_form(spec.get("author", ""), spec.get("form")):
                await callback.answer("уже выбрано")
                return
            spec["form"] = other[0]
            await callback.answer()
            await show_result(message, bot, uid, spec, render_image, target)
            return
        if action == "original" and spec.get("level"):
            spec.pop("level")
            await callback.answer()
            await show_result(message, bot, uid, spec, render_image, target)
            return
        if action == "star":
            _, stars = render_store.preferences(uid, kind, toggle=i)
            await callback.answer("в избранном" if i in stars else "убрал из избранного")
            await message.edit_reply_markup(reply_markup=saved_kb(token, entry, uid))
            return
        if action in ("daily", "another", "rewish", "relead"):
            if action == "another" and kind == "card" and "collection" in spec:
                next_picture(spec, spec["collection"])
            elif action == "daily" and kind == "card" and "holiday" in spec:
                next_holiday(spec, uid)
            elif action == "rewish" and kind == "card" and "preset" in spec:
                greetings.next_wish(spec)
            elif action == "relead" and kind == "news":
                history = spec.get("history", [])
                spec["lead"] = await asyncio.to_thread(news_leads.pick, spec["text"], history)
                spec["history"] = [*history[-31:], spec["lead"]]
            else:
                await callback.answer("открой кнопки под свежей картинкой")
                return
            await callback.answer()
            await show_result(message, bot, uid, spec, render_image, target)
            return
        if action in ("stext", "author", "sphoto", "sbg", "body", "overlay", "slead"):
            if action == "stext":
                step = {"quote": "quote_text", "news": "headline", "card": "occasion", "document": "name"}[kind]
            elif action == "sbg" and kind in ("quote", "document", "card"):
                step = "background"
            elif action == "slead" and kind == "news":
                step = "lead"
            elif action == "body" and kind == "document":
                step = "own_doc" if "title" in spec else "body"
            elif action == "overlay" and kind == "degrade":
                step = "overlay"
            elif action == "author" and kind == "quote":
                step = "author"
            elif action == "sphoto" and kind != "quote":
                step = "change_photo"
            else:
                await callback.answer("недоступно")
                return
            await callback.answer()
            await reset_state(state)
            await ask(message, state, step, spec, edit=target)
            return
        if other and (len(other) != 1 or not other[0].isdigit()):
            await callback.answer("неизвестный вариант")
            return
        if action == "grid":
            draft = await state.get_data()
            if draft.get("submit_render_id") == token:
                await callback.answer("сначала отправь подпись для предложки или нажми «Отмена»", show_alert=True)
                return
            pages = art.pages(kind)
            page = int(other[0]) if other else next(n for n, items in enumerate(pages) if i in items)
            if page >= len(pages):
                await callback.answer("нет такой страницы")
                return
            await callback.answer()
            await show_grid(message, token, spec, page)
            return
        if action == "restore":
            nxt = i
        elif action == "pick" and other and int(other[0]) < size:
            nxt = int(other[0])
        elif action == "spin":
            nxt = (i + random.randrange(1, size)) % size
        elif action in ("style", "prev"):
            nxt = (i + (1 if action == "style" else -1)) % size
        else:
            await callback.answer("неизвестный стиль")
            return
        await callback.answer()
        if action == "restore" or (nxt == i and "background" not in spec):
            media = InputMediaPhoto(media=entry["rendered_file_id"], caption=await caption(spec, bot), parse_mode="HTML")
            await message.edit_media(media=media, reply_markup=saved_kb(token, entry, uid))
            return
        spec.pop("background", None)
        spec[field(kind)] = nxt
        await show_result(message, bot, uid, spec, render_image, target)
