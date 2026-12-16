"""Private-chat video imports. Short-lived buttons never carry links or caption text."""

import asyncio
import json
import logging
import os
import re
import secrets
import signal
import sys
import tempfile
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path

from aiogram import F
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import StateFilter
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

import ui
import usage_stats
from video_caption import BACKGROUNDS, LAYOUTS, MAX_TEXT
from video_worker import LIMIT, SITES, MediaError, canonical, platform

log = logging.getLogger(__name__)
BUTTON = "📥 СКАЧАТЬ ВИДЕО"
HINT = (
    "📥 просто пришли ссылку на YouTube, Instagram, TikTok или ВК — "
    "выбери качество и скачай видос или только звук.\n"
    "🎥 есть видео на телефоне? пришли его сюда — сделаю кружок или видеомем."
)
HELP = (
    HINT
    + "\n\nможно просто скопировать ссылку из «Поделиться».\nесли есть несколько вариантов, предложу качество. один — пришлю сразу. "
    "под видео можно сделать мем со своей подписью.\n"
    "кружок — до минуты с начала, квадрат по центру. по ссылке — до 49 МБ, из Telegram — до 20 МБ.\n"
    "присылай открытые ролики, которые можно скачивать."
)
ERRORS = {
    "upload": "бот может забрать из Telegram видео до 20 МБ. пришли файл поменьше или ссылку на ролик.",
    "link": "пришли ссылку на один ролик из YouTube, Instagram, TikTok или ВК. подойдёт и из «Поделиться».",
    "short": "не удалось раскрыть короткую ссылку. открой ролик в браузере и пришли адрес из верхней строки.",
    "many": "вижу несколько ссылок. пришли один ролик за раз.",
    "large": "файл слишком большой для Telegram. выбери качество пониже или пришли ролик покороче.",
    "live": "эфир пока не скачать. пришли ссылку на готовую запись.",
    "playlist": "нужна ссылка на один ролик, без альбома или плейлиста.",
    "access": "площадка просит войти или закрыла доступ. попробуй другой открытый ролик.",
    "missing": "не удалось получить видео. проверь, что ссылка открывается без входа, или попробуй позже.",
    "changed": "этот вариант больше недоступен. пришли ссылку заново, обновлю список.",
    "convert": "не удалось собрать файл. попробуй другое качество или другой ролик.",
    "timeout": "площадка долго не отвечает или ролик слишком тяжёлый. попробуй позже.",
    "failed": "не получилось обработать видео. попробуй позже.",
}
UPLOAD_LIMIT = 20 * 1024 * 1024
TTL = 20 * 60
MAX_REQUESTS = 8


class Editing(StatesGroup):
    caption = State()


@dataclass
class Session:
    uid: int
    url: str | None
    file_id: str | None = None
    key: str = field(default_factory=lambda: secrets.token_urlsafe(8))
    created: float = field(default_factory=time.monotonic)
    sizes: dict = field(default_factory=dict)
    title: str = ""
    duration: int = 0
    text: str = ""
    quality: str = ""
    background: str = "dark"

    @property
    def site(self):
        return "tg" if self.file_id else platform(self.url)


sessions = OrderedDict()
jobs = {}
gate = asyncio.Semaphore(1)


def keep(uid, url, file_id=None):
    item = Session(uid, canonical(url) if url else None, file_id)
    if len(sessions) >= 500:
        sessions.popitem(last=False)
    sessions[item.key] = item
    asyncio.get_running_loop().call_later(TTL, sessions.pop, item.key, None)
    return item


def lookup(uid, key):
    item = sessions.get(key)
    if item and item.uid == uid and time.monotonic() - item.created < TTL:
        return item


_LINK = re.compile(r"https?://[^\s<>]+|(?<![\w@./:-])(?:[\w-]+\.)+[a-z]{2,}/[^\s<>]+", re.IGNORECASE)


def _urls(text, entities=()):
    text = (text or "").replace("\u200b", "").replace("\ufeff", "")
    urls = [e.url for e in entities or () if e.type == "text_link" and e.url]
    for match in _LINK.finditer(text):
        link = match.group().rstrip(".,!?)»\"'…;:]}")
        urls.append(link if "://" in link else "https://" + link)
    return urls


def find_link(text, entities=()):
    urls = _urls(text, entities)
    if len(urls) == 1 and platform(urls[0]):
        return urls[0]


def message_link(message):
    if message.text:
        return find_link(message.text, message.entities)
    if message.photo and message.caption:
        return find_link(message.caption, message.caption_entities)


def _video_request(message):
    if message_link(message):
        return True
    if message.forward_origin or not message.text:
        return False
    urls = _urls(message.text, message.entities)
    return message.text.lstrip().lower().startswith(("https://", "http://")) or any(map(platform, urls))


def button(item, action, label):
    return InlineKeyboardButton(text=label, callback_data=f"vid:{item.key}:{action}")


def caption_keyboard(item, background="dark"):
    rows = [
        [
            button(item, "bg." + key, ("✓ " if key == background else "") + label)
            for key, label in BACKGROUNDS.items()
        ]
    ]
    for pair in (("top", "bottom"), ("bands", "vertical")):
        rows.append([button(item, f"{key}.{background}", LAYOUTS[key]) for key in pair])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def keyboard(item, sent=None):
    rows = []
    if not sent:
        for q, size in item.sizes.items():
            if q.isdigit():
                label = f"{q}p" if q != "0" else "Видео"
                if size:
                    label += f"  ·  ≈ {max(0.1, size / 1e6):.1f} МБ"
                rows.append([button(item, q, label)])
    if sent and sent.isdigit():
        rows.append([button(item, "edit" + sent, "📝 Сделать видеомем")])
    extras = [
        button(item, k, label)
        for k, label in [("audio", "🎵 Только звук"), ("note", "⭕️ Кружок до 1 мин")]
        if k in item.sizes and sent != k
    ]
    if extras:
        rows.append(extras)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def worker(folder, item, kind, layout=None):
    command = {
        "url": item.url,
        "kind": kind,
        "layout": layout,
        "text": item.text if layout else None,
        "background": item.background,
    }
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(folder),
        "TMPDIR": str(folder),
        "PYTHONUTF8": "1",
        "PYTHONPATH": os.pathsep.join(str(Path(p).resolve()) for p in sys.path if p),
        "DENO_NO_UPDATE_CHECK": "1",
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("video_worker.py").resolve()),
        cwd=folder,
        env=env,
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(
            proc.communicate(json.dumps(command).encode()), timeout=45 if kind == "inspect" else 180
        )
    except asyncio.TimeoutError:  # noqa: UP041 - support Python 3.10 hosts
        raise MediaError("timeout") from None
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
    if proc.returncode or not output:
        raise MediaError("failed")
    result = json.loads(output.splitlines()[-1])
    if result.get("error"):
        log.warning("Video %s %s: %s %s", item.site, kind, result["error"], result.get("reason", ""))
        raise MediaError(result["error"])
    return result


async def deliver(message, item, kind, folder, layout):
    if item.file_id:
        path = folder / "input.bin"
        file_info = await message.bot.get_file(item.file_id)
        if not file_info.file_path or (file_info.file_size or 0) > UPLOAD_LIMIT:
            raise MediaError("upload")
        await message.bot.download_file(file_info.file_path, destination=path, timeout=90)
        if path.stat().st_size > UPLOAD_LIMIT:
            raise MediaError("upload")
    await worker(folder, item, kind, layout)
    path = folder / ("result.m4a" if kind == "audio" else "result.mp4")
    if not path.is_file() or not path.stat().st_size:
        raise MediaError("failed")
    if path.stat().st_size > LIMIT:
        raise MediaError("large")
    file = FSInputFile(path, filename="Никеланджело" + path.suffix)
    caption = await ui.bot_caption(message.bot, "download")
    if kind == "note":
        link = await ui.bot_link(message.bot, "download")
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📥 Скачать свой видос", url=link)]]
        )
        await message.bot.send_video_note(
            message.chat.id, file, length=480, reply_markup=markup, request_timeout=120
        )
    elif kind == "audio":
        await message.bot.send_audio(
            message.chat.id, file, title=item.title, caption=caption, parse_mode="HTML", request_timeout=120
        )
    else:
        await message.bot.send_video(
            message.chat.id,
            file,
            supports_streaming=True,
            caption=caption,
            parse_mode="HTML",
            reply_markup=keyboard(item, kind),
            request_timeout=120,
        )
    usage_stats.record(item.uid, "download:" + item.site)
    usage_stats.record(
        item.uid, "download:" + ("meme" if layout else kind if not kind.isdigit() else "video")
    )


async def process(message, item, status, kind, layout=None):
    try:
        async with gate:
            if (status.text or "").startswith("⏳"):
                await status.edit_text("🎬 готовлю файл…" if kind != "inspect" else "🔍 проверяю ссылку…")
            with tempfile.TemporaryDirectory(prefix="nik-video-") as tmp:
                folder = Path(tmp)
                if kind == "inspect":
                    info = await worker(folder, item, kind)
                    if info.get("resolved_url") and platform(info["resolved_url"]) == item.site:
                        item.url = canonical(info["resolved_url"])
                    item.sizes, item.title, item.duration = info["sizes"], info["title"], info["duration"]
                    choices = [q for q in item.sizes if q.isdigit()]
                    if len(choices) != 1:
                        duration = (
                            f" · {item.duration // 60}:{item.duration % 60:02}" if item.duration else ""
                        )
                        prompt = (
                            "выбирай качество или формат"
                            if choices
                            else "видео слишком большое, могу достать звук"
                        )
                        await status.edit_text(
                            f"🎬 {SITES[item.site]}{duration}\n{item.title}\n\n{prompt}",
                            reply_markup=keyboard(item),
                        )
                        return
                    kind = choices[0]
                    await status.edit_text("📥 нашёл один вариант, скачиваю…")
                await deliver(message, item, kind, folder, layout)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - never include private links or credentials in logs
        key = str(exc) if isinstance(exc, MediaError) else "failed"
        log.warning("Video job failed %s %s %s", item.site, type(exc).__name__, key)
        retry = keyboard(item) if item.sizes and item.url and key != "changed" else None
        await status.edit_text(ERRORS.get(key, ERRORS["failed"]), reply_markup=retry)
    else:
        try:
            await status.delete()
        except TelegramAPIError:
            log.debug("Could not remove video progress message")


def finished(uid, task):
    jobs.pop(uid, None)
    if not task.cancelled() and task.exception():
        log.warning("Video status failed: %s", type(task.exception()).__name__)


async def enqueue(message, item, kind="inspect", layout=None):
    if item.uid in jobs:
        await message.answer("твой ролик ещё обрабатывается. дождись результата.")
        return
    if len(jobs) >= MAX_REQUESTS:
        await message.answer("очередь заполнена, попробуй чуть позже")
        return
    label = "🔍 проверяю ссылку…" if kind == "inspect" else "🎬 готовлю файл…"
    if jobs:
        label = f"⏳ в очереди перед тобой — {len(jobs)}"

    async def job():
        status = await message.answer(label)
        await process(message, item, status, kind, layout)

    task = asyncio.create_task(job())
    jobs[item.uid] = task
    task.add_done_callback(lambda t: finished(item.uid, t))


async def shutdown():
    tasks = list(jobs.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def register(dp, main_kb, reset_state):
    menu = {b.text for row in main_kb.keyboard for b in row}

    @dp.message(
        F.text == BUTTON, ~F.forward_origin, F.chat.type == "private", flags={"video_subscriber": True}
    )
    async def enter(message, state):
        await reset_state(state)
        await message.answer(HELP, reply_markup=main_kb)

    @dp.message(
        StateFilter(None),
        F.chat.type == "private",
        _video_request,
        flags={"video_subscriber": True},
    )
    async def incoming(message):
        url = message_link(message)
        if not url:
            many = len(_urls(message.text, message.entities)) > 1
            await message.answer(ERRORS["many" if many else "link"])
            return
        await enqueue(message, keep(message.from_user.id, url))

    @dp.message(
        StateFilter(None),
        F.chat.type == "private",
        F.video | F.document.mime_type.startswith("video/"),
        flags={"video_subscriber": True},
    )
    async def uploaded(message):
        video = message.video or message.document
        if (video.file_size or 0) > UPLOAD_LIMIT:
            await message.answer(ERRORS["upload"])
            return
        item = keep(message.from_user.id, None, video.file_id)
        item.sizes = {"note": 0}
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [button(item, "note", "⭕️ Сделать кружок")],
                [button(item, "edit0", "📝 Сделать видеомем")],
            ]
        )
        await message.answer(
            "что сделаем с видео? для кружка возьму первые 60 секунд и центр кадра.", reply_markup=markup
        )

    @dp.callback_query(
        F.data.startswith("vid:"), F.message.chat.type == "private", flags={"video_subscriber": True}
    )
    async def select(callback, state):
        uid = callback.from_user.id
        _, key, action = (callback.data.split(":", 2) + [""])[:3]
        item = lookup(uid, key)
        if not item or callback.message.chat.id != uid:
            await callback.answer("кнопка устарела. пришли видео или ссылку заново", show_alert=True)
            return
        if (action == "edit0" and item.file_id) or (
            action.startswith("edit") and action[4:].isdigit() and action[4:] in item.sizes
        ):
            if await state.get_state():
                await callback.answer("сначала заверши текущее действие или нажми «Отмена»", show_alert=True)
                return
            await callback.answer()
            await state.set_state(Editing.caption)
            await state.update_data(video_key=key, video_quality=action[4:])
            await callback.message.answer(
                f"напиши подпись к видео, до {MAX_TEXT} символов. можно с эмодзи и переносами строк.",
                reply_markup=ui.cancel_kb,
            )
        elif item.text and (action.startswith("bg.") or action.partition(".")[0] in LAYOUTS):
            layout, _, background = action.partition(".")
            background = background or "dark"
            if background not in BACKGROUNDS:
                await callback.answer("выбери фон заново")
                return
            await callback.answer()
            if layout == "bg":
                markup = caption_keyboard(item, background)
                if callback.message.reply_markup != markup:
                    await callback.message.edit_reply_markup(reply_markup=markup)
                return
            # Snapshot the choice so later taps cannot change a queued render.
            await enqueue(callback.message, replace(item, background=background), item.quality, layout)
        elif action in item.sizes:
            await callback.answer()
            await enqueue(callback.message, item, action)
        else:
            await callback.answer("этот вариант уже недоступен")

    @dp.message(
        Editing.caption,
        lambda m: m.text not in menu or bool(m.forward_origin),
        flags={"video_subscriber": True},
    )
    async def caption(message, state):
        text = (message.text or "").strip()
        if not 1 <= len(text) <= MAX_TEXT:
            await message.answer(f"нужен текст от 1 до {MAX_TEXT} символов")
            return
        data = await state.get_data()
        item = lookup(message.from_user.id, data.get("video_key"))
        await reset_state(state)
        if not item:
            await message.answer("пришли видео или ссылку ещё раз", reply_markup=main_kb)
            return
        # A separate ticket keeps the text of older layout buttons intact.
        edit = keep(item.uid, item.url, item.file_id)
        edit.text, edit.quality = text, data["video_quality"]
        edit.sizes, edit.title = item.sizes, item.title
        await message.answer("подпись принял", reply_markup=main_kb)
        await message.answer(
            "выбери фон под текстом, затем нажми, куда поставить подпись.\n"
            "на верхнем поле и в 9:16 подпись будет над видео.",
            reply_markup=caption_keyboard(edit),
        )
