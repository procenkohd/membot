"""Private transcript actions. Only an opaque owner-bound session key goes into buttons."""

from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

import speech
import usage_stats
from timed_titles import STYLES

BUTTON = "🎙 В текст"
INTRO = "🎙 как перевести речь в текст"
LIMITS = "до 5 минут на запись, 10 минут в сутки. файлы из Telegram — до 20 МБ."
SUBTITLES = (
    "пришли видео или ссылку → «🎙 В текст» → под расшифровкой нажми «🎬 Наложить субтитры».\n"
    "выбери стиль — белые, жёлтые или на плашке. пришлю видео с субтитрами. "
    "для монтажа можно скачать их отдельно кнопкой «💬 Субтитры SRT»."
)
HELP = (
    f"{INTRO}\n\n"
    "1. перешли мне голосовое, кружок или аудиофайл. в меню заходить не нужно.\n"
    "для видео — отправь ролик или ссылку и нажми «🎙 В текст» под моим ответом. "
    "на YouTube выбирать качество не нужно. если скачать ролик не получится, "
    "нажми «Текст из субтитров», когда появится эта кнопка. так можно получить готовые субтитры YouTube.\n\n"
    "2. если спрошу разрешение на обработку звука, нажми «Только эту запись». если хочешь, чтобы дальше я расшифровывал "
    "без вопросов, выбери «Разрешить и запомнить». вернуть запрос можно в /privacy.\n\n"
    "3. пришлю расшифровку. под ней можно выбрать, что делать дальше.\n\n"
    "🤏 «Короче, чё там?» — суть в паре предложений.\n"
    "📝 «Конспект» — главное по пунктам.\n"
    "📄 TXT — скачать весь текст.\n"
    "🎬 для видео — «Наложить субтитры» → выбери стиль. SRT — отдельный файл с субтитрами.\n\n"
    f"{LIMITS}"
)
DISCLOSURE = (
    "для расшифровки отправлю звук в Cloudflare. если попросишь пересказ или конспект, туда же отправлю текст."
)
CAPTIONS_INFO = (
    "«Текст из субтитров» — отправлю в FreeTranscriptAPI только ID ролика. "
    "для пересказа или конспекта передам текст в Cloudflare."
)
PRIVACY = DISCLOSURE + "\n\n" + CAPTIONS_INFO + "\n\nпосле обработки удалю свою копию файла. текст для кнопок храню в памяти до 20 минут."
ACTIONS = {"styles", *STYLES, "captions", "speech", "once", "auto", "skip", "short", "notes", "txt", "srt"}


def button(item, action, label):
    return InlineKeyboardButton(text=label, callback_data=f"vid:{item.key}:{action}")


def available(item):
    return (
        speech.enabled() and item.duration <= speech.MAX_SECONDS
        and bool(item.file_id or "audio" in item.sizes or item.transcript)
    )


def quality(item):
    if item.source in ("video", "circle"):
        return "0"
    if item.source == "link":
        return min((q for q in item.sizes if q.isdigit()), key=lambda q: abs(int(q) - 720), default=None)


def styles(item):
    return InlineKeyboardMarkup(inline_keyboard=[[button(item, k, v)] for k, v in STYLES.items()])


def actions(item):
    files = [button(item, "txt", "📄 TXT")]
    if item.srt:
        files.append(button(item, "srt", "💬 Субтитры SRT"))
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [button(item, "short", "🤏 Короче, чё там?"), button(item, "notes", "📝 Конспект")],
            files,
            *([[button(item, "styles", "🎬 Наложить субтитры")]] if item.srt and quality(item) else []),
        ]
    )


async def ask(message, item):
    await message.answer(
        "🎙 расшифровать запись?\n\n" + DISCLOSURE
        + "\n\n«Разрешить и запомнить» — в следующий раз сразу начну расшифровку. отключить можно в /privacy.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [button(item, "once", "Только эту запись")],
                [button(item, "auto", "Разрешить и запомнить")],
                [button(item, "skip", "Отмена")],
            ]
        ),
    )


async def show(message, item):
    text = item.transcript
    # Keep one message readable and avoid hitting Telegram's flood limits.
    if len(text.encode("utf-16-le")) > 7600:
        await message.answer_document(
            BufferedInputFile(text.encode(), filename="text.txt"),
            caption="🎙 полная расшифровка в файле",
            reply_markup=actions(item),
        )
    else:
        await message.answer(
            "🎙 " + text, reply_markup=actions(item), parse_mode=None, disable_web_page_preview=True
        )


async def finish(message, item, kind, track=None, seconds=0):
    if kind == "speech":
        if not item.transcript:
            item.transcript, item.srt = await speech.transcribe(item.uid, track, seconds)
            usage_stats.record(item.uid, "speech:" + item.source)
        await show(message, item)
    elif kind in ("short", "notes"):
        if kind not in item.summaries:
            item.summaries[kind] = await speech.summarize(item.uid, item.transcript, kind == "notes")
            usage_stats.record(item.uid, "speech:" + kind)
        await message.answer(item.summaries[kind][:3900], parse_mode=None, disable_web_page_preview=True)


async def download(message, item, action):
    text = item.transcript if action == "txt" else item.srt
    await message.answer_document(BufferedInputFile(text.encode(), filename=f"transcript.{action}"))
    usage_stats.record(item.uid, "speech:" + action)
