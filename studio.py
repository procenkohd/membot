"""Short Telegram conversations for the extra meme formats."""
import logging
from uuid import uuid4

from aiogram import F
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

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
STYLES = {"quote": art.QUOTES, "news": art.NEWS, "card": ("Утро", "Ночь")}
OPTIONS = {
    "mode": list(MODES.items()),
    "quote": [(str(i), name) for i, name in enumerate(art.QUOTES)],
    "news": [(str(i), name) for i, name in enumerate(art.NEWS)],
    "card": [(str(i), c[0]) for i, c in enumerate(art.CARDS)] + [("own", "✍️ Свой повод")],
    "document": [(str(i), c[0]) for i, c in enumerate(art.DOCS)],
    "photo_optional": [("skip", "Без фото")],
    "author": [("skip", "Без имени")],
}
PROMPTS = {
    "mode": "что делаем?",
    "quote": "как увековечим?",
    "news": "выбери редакцию. на картинке будет пометка «пародия».",
    "card": "по какому поводу поздравляем?",
    "document": "какую бумажку выдаём?",
    "quote_text": "перешли сообщение или напиши цитату. имя из пересылки не добавляю.",
    "author": "кто автор? напиши имя или оставь цитату без подписи.",
    "photo_optional": "пришли фото для рамки или нажми «Без фото».",
    "news_photo": "пришли фото. заголовок можно написать прямо под ним или следующим сообщением.",
    "headline": "теперь напиши заголовок новости.",
    "name": "на чьё имя выписать? напиши имя или прозвище.",
    "occasion": "первая строка — повод, вторая — пожелание (необязательно).",
    "degrade_photo": "пришли картинку, которую не жалко. оригинал останется в чате.",
}
LIMITS = {"quote_text": 350, "author": 60, "headline": 180, "name": 60, "occasion": 180}


class Studio(StatesGroup):
    waiting = State()


def button(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def result_kb(token, spec, submitted=False):
    rows = []
    kind = spec["kind"]
    if kind in STYLES:
        styles = STYLES[kind]
        nxt = styles[(spec["style"] + 1) % len(styles)]
        rows.append([button(f"🎨 Другой стиль · {nxt}", f"style:{token}")])
    if kind != "degrade" or spec["level"] < len(art.LEVELS) - 1:
        label = "🫠 Всратизировать" if kind != "degrade" else "🫠 Ещё хуже"
        rows.append([button(label, f"worse:{token}")])
    if kind == "degrade":
        rows.append([button("↩️ Оригинал", f"original:{token}")])
    rows.append([stickers.sticker_btn(), button("✅ Отправлено", "noop") if submitted
                 else button("📮 В предложку", f"submit_custom:{token}")])
    return keyboard(rows)


async def ask(message, state, step, spec):
    key = uuid4().hex[:10]
    options = OPTIONS.get(step, [])
    cols = 2 if step in ("quote", "card", "news") else 1
    buttons = [button(label, f"studio:{key}:{value}") for value, label in options]
    rows = [buttons[i:i+cols] for i in range(0, len(buttons), cols)]
    rows.append([button("✖️ Отмена", f"studio:{key}:cancel")])
    await state.update_data(studio={"key": key, "step": step, "spec": spec})
    await state.set_state(Studio.waiting)
    await message.answer(PROMPTS[step], reply_markup=keyboard(rows))


async def show_menu(message, state):
    await ask(message, state, "mode", {})


async def show_result(message, bot, user_id, spec, render_image):
    raw = None
    try:
        if spec.get("photo"):
            raw = (await bot.download(spec["photo"])).read()
        image = await render_image(art.render, spec, raw)
        caption = await ui.bot_caption(bot)
        if spec["kind"] == "degrade":
            caption = art.LEVELS[spec["level"]] + " · " + caption
        sent = await message.answer_photo(BufferedInputFile(image, filename="meme.jpg"),
                                          caption=caption)
    except Exception:
        logger.exception("Could not render studio format %s", spec["kind"])
        await message.answer("не получилось собрать картинку. попробуй ещё раз или выбери другой формат.")
        return False
    token = uuid4().hex[:10]
    entry = {"spec": spec, "rendered_file_id": sent.photo[-1].file_id}
    render_store.save(token, message.chat.id, user_id, entry)
    usage_stats.record(user_id, spec["kind"])
    await sent.edit_reply_markup(reply_markup=result_kb(token, spec))
    return True


async def forwarded(message, state):
    text = message.text.strip()
    if not text or len(text) > LIMITS["quote_text"]:
        await message.answer("для цитаты пришли от 1 до 350 символов")
        return
    await ask(message, state, "quote", {"kind": "quote", "text": text})

def register(dp, main_kb, reset_state, render_image, find_render):
    async def finish(message, state, bot, user_id, spec):
        if await show_result(message, bot, user_id, spec, render_image):
            await reset_state(state)
            await message.answer("готово. можно делать следующий мем", reply_markup=main_kb)

    @dp.message(F.text == BUTTON)
    async def enter(message, state):
        await reset_state(state)
        await show_menu(message, state)

    @dp.callback_query(F.data.startswith("studio:"))
    async def choose(callback, state, bot):
        message = callback.message
        draft = (await state.get_data()).get("studio", {})
        _, key, value = callback.data.split(":", 2)
        step = draft.get("step")
        if (await state.get_state() != Studio.waiting.state or key != draft.get("key")
                or (value != "cancel" and value not in dict(OPTIONS.get(step, [])))):
            await callback.answer("это старое меню. открой «Ещё форматы» заново", show_alert=True)
            return
        await callback.answer()
        spec = dict(draft["spec"])
        if value == "cancel":
            await reset_state(state)
            await message.answer("отменил", reply_markup=main_kb)
        elif step == "mode":
            next_step = "degrade_photo" if value == "degrade" else value
            await ask(message, state, next_step, {"kind": value})
        elif step == "card":
            if value == "own":
                await ask(message, state, "occasion", spec)
            else:
                _, title, wish = art.CARDS[int(value)]
                spec.update(text=title, wish=wish, style=int(value == "1"))
                await ask(message, state, "photo_optional", spec)
        elif step in ("document", "news", "quote"):
            spec["style"] = int(value)
            next_step = {"document": "name", "news": "news_photo", "quote": "quote_text"}[step]
            if step == "quote" and spec.get("text"):
                next_step = "author"
            await ask(message, state, next_step, spec)
        else:
            if step == "author":
                spec["author"] = ""
            await finish(message, state, bot, callback.from_user.id, spec)

    menu_texts = {b.text for row in main_kb.keyboard for b in row}

    @dp.message(Studio.waiting, lambda m: m.text not in menu_texts)
    async def receive(message, state, bot):
        draft = (await state.get_data()).get("studio")
        if not draft:
            await show_menu(message, state)
            return
        step, spec = draft["step"], dict(draft["spec"])
        text = (message.text or message.caption or "").strip()
        if step in ("news_photo", "degrade_photo", "photo_optional"):
            if not message.photo and not (message.document and (message.document.mime_type or "").startswith("image/")):
                await message.answer(PROMPTS[step])
                return
            spec["photo"] = message.photo[-1].file_id if message.photo else message.document.file_id
            if step == "degrade_photo":
                spec["level"] = 1
                spec["as_document"] = bool(message.document)
            if step == "news_photo":
                if not text or len(text) > LIMITS["headline"]:
                    if text:
                        await message.answer("заголовок слишком длинный, максимум 180 символов")
                    await ask(message, state, "headline", spec)
                    return
                spec["text"] = text
        elif step in LIMITS:
            if not text or len(text) > LIMITS[step]:
                await message.answer(f"{PROMPTS[step]} максимум {LIMITS[step]} символов.")
                return
            if step == "quote_text":
                await ask(message, state, "author", {**spec, "text": text})
                return
            if step == "name":
                await ask(message, state, "photo_optional", {**spec, "name": text})
                return
            if step == "occasion":
                title, _, wish = text.partition("\n")
                spec.update(text=title, wish=wish.strip(), style=0)
                await ask(message, state, "photo_optional", spec)
                return
            spec["author" if step == "author" else "text"] = text
        else:
            await ask(message, state, step, spec)
            return
        await finish(message, state, bot, message.from_user.id, spec)

    @dp.callback_query(F.data.startswith("style:") | F.data.startswith("worse:") | F.data.startswith("original:"))
    async def change(callback, state, bot):
        action, token = callback.data.split(":", 1)
        entry = await find_render(callback, state, token)
        if not entry:
            await callback.answer("не нашёл эту картинку, отправь её заново", show_alert=True)
            return
        spec = dict(entry["spec"])
        kind = spec["kind"]
        if action == "original" and kind == "degrade":
            await callback.answer()
            if spec.get("as_document"):
                await callback.message.answer_document(spec["photo"])
            else:
                await callback.message.answer_photo(spec["photo"])
            return
        if action == "style" and kind in STYLES:
            spec["style"] = (spec["style"] + 1) % len(STYLES[kind])
        elif action == "worse" and kind != "degrade":
            spec = {"kind": "degrade", "level": 1, "photo": entry["rendered_file_id"]}
        elif action == "worse" and spec["level"] < len(art.LEVELS) - 1:
            spec["level"] += 1
        else:
            await callback.answer("дальше уже некуда")
            return
        await callback.answer()
        await show_result(callback.message, bot, callback.from_user.id, spec, render_image)
