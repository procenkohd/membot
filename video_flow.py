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

import interapi
import speech
import speech_ui
import ui
import usage_stats
import youtube_text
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
    "provider": "не удалось получить ответ от сервиса загрузки YouTube. попробуй позже.",
    "provider_redirect": "сервис YouTube вернул перенаправление вместо файла. попробуй позже.",
    "provider_auth": "сервис загрузки YouTube сейчас недоступен.",
    "provider_limit": "лимит сервиса загрузки YouTube закончился.",
    "no_audio": "не нашёл звуковую дорожку. пришли запись с голосом.",
    "long_audio": "расшифровываю до 5 минут за раз. пришли отрывок покороче.",
    "upload": "бот может забрать из Telegram файл до 20 МБ. пришли файл поменьше или ссылку на ролик.",
    "link": "пришли ссылку на один ролик из YouTube, Instagram, TikTok или ВК. подойдёт и из «Поделиться».",
    "short": "не удалось раскрыть короткую ссылку. открой ролик в браузере и пришли адрес из верхней строки.",
    "many": "вижу несколько ссылок. пришли один ролик за раз.",
    "large": "файл слишком большой для Telegram. выбери качество пониже или пришли ролик покороче.",
    "live": "эфир пока не скачать. пришли ссылку на готовую запись.",
    "playlist": "нужна ссылка на один ролик, без альбома или плейлиста.",
    "yt_verify": (
        "YouTube просит подтвердить, что я не робот. а я робот.\n\n"
        "сейчас скачать ролик по ссылке не могу. попробуй позже. "
        "если видео уже есть на телефоне, можешь прислать его сюда файлом до 20 МБ."
    ),
    "rate_limit": "площадка временно ограничила число запросов. попробуй позже.",
    "private": "это закрытое видео. пришли ссылку на открытый ролик.",
    "access": "не удалось получить видео без входа в аккаунт. бот работает без авторизации на площадке.",
    "forbidden": "площадка отказала боту в доступе к видео. если у тебя есть сам файл, пришли его сюда (до 20 МБ).",
    "missing": "не удалось получить видео. проверь, что ссылка открывается без входа, или попробуй позже.",
    "changed": "этот вариант больше недоступен. пришли ссылку заново, обновлю список.",
    "convert": "не удалось собрать файл. попробуй другое качество или другой ролик.",
    "timeout": "площадка долго не отвечает или ролик слишком тяжёлый. попробуй позже.",
    "failed": "не получилось обработать видео. попробуй позже.",
}
UPLOAD_LIMIT = 20 * 1024 * 1024
TTL = 20 * 60
MAX_REQUESTS = 8
RECHECK_DELAY = 60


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

    provider_offered: bool = False
    use_provider: bool = False
    tracks: dict = field(default_factory=dict, repr=False)
    captions_offered: bool = False
    pending_consent: bool = False
    source: str = "link"
    sub_style: str = ""
    transcript: str = field(default="", repr=False)
    srt: str = field(default="", repr=False)
    summaries: dict = field(default_factory=dict, repr=False)
    retry_at: float | None = None
    # Telegram handles only, scoped to this user's short-lived link session.
    delivered: dict[str, str] = field(default_factory=dict, repr=False)
    download_sources: dict = field(default_factory=dict, repr=False)
    speech_source: dict | None = field(default=None, repr=False)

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
    if speech_ui.available(item):
        rows.append([button(item, "speech", speech_ui.BUTTON)])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def worker(folder, item, kind, layout=None):
    command = {
        "url": item.url,
        "kind": kind,
        "layout": layout,
        "text": item.text if layout else None,
        "background": item.background,
    }
    if item.use_provider and item.url and kind != "inspect":
        await interapi.download(item, kind, folder)
        command["provider_input"] = True
    if item.sub_style:
        command["subtitles"] = {"srt": item.srt, "style": item.sub_style}
    if item.site == "yt" and kind in item.download_sources:
        command["selected"] = item.download_sources[kind]
    if kind == "speech" and item.site == "yt" and item.speech_source:
        command["speech_source"] = item.speech_source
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


async def check_provider():
    """Optional one-time host check. Do not send anything to a chat or store media."""
    code = os.getenv("INTERAPI_TEST_VIDEO", "").strip()
    if not code:
        return
    stage = "config"
    try:
        uid = int(os.getenv("ADMIN_ID") or 0)
        url = "https://www.youtube.com/watch?v=" + code
        if not uid or not interapi.enabled(uid) or not youtube_text.video_id(url):
            log.warning("InterAPI check: missing or invalid configuration")
            return
        if not interapi.claim_test(code):
            return
        stage = "formats"
        info = await interapi.inspect(uid, url)
        item = Session(uid, url, use_provider=True, tracks=info["tracks"])
        quality = min((q for q in info["sizes"] if q.isdigit()), key=lambda q: abs(int(q) - 360))
        stage = "media"
        with tempfile.TemporaryDirectory(prefix="nik-check-") as tmp:
            folder = Path(tmp)
            await worker(folder, item, quality)
            size = (folder / "result.mp4").stat().st_size
            log.warning("InterAPI check: MP4 OK %sp video+audio %d bytes", quality, size)
    except Exception as exc:  # noqa: BLE001 - never log API requests or URLs
        log.warning("InterAPI check failed at %s: %s", stage,
                    str(exc) if isinstance(exc, MediaError) else type(exc).__name__)


async def fetch_telegram(bot, file_id, path):
    file_info = await bot.get_file(file_id)
    if not file_info.file_path or (file_info.file_size or 0) > UPLOAD_LIMIT:
        raise MediaError("upload")
    await bot.download_file(file_info.file_path, destination=path, timeout=90)
    if path.stat().st_size > UPLOAD_LIMIT:
        raise MediaError("upload")


async def prepare(message, item, kind, folder, layout):
    path = folder / "input.bin"
    if item.file_id:
        await fetch_telegram(message.bot, item.file_id, path)
    elif item.delivered and (layout or item.sub_style or kind in {"speech", "note", "audio"}):
        # A meme must use the exact quality the user edited. For sound, circles and
        # subtitled copies the most recently sent video also works.
        file_id = item.delivered.get(kind)
        if not layout:
            file_id = file_id or next(reversed(item.delivered.values()))
        if file_id:
            try:
                await fetch_telegram(message.bot, file_id, path)
            except (MediaError, TelegramAPIError, OSError, asyncio.TimeoutError):  # noqa: UP041 - Python 3.10
                path.unlink(missing_ok=True)
            else:
                item = replace(item, url=None, file_id=file_id)
    return await worker(folder, item, kind, layout)


async def deliver(message, item, kind, folder, layout):
    if item.use_provider and kind in item.delivered and not layout and not item.sub_style:
        await message.bot.send_video(
            message.chat.id, item.delivered[kind], supports_streaming=True,
            caption=await ui.bot_caption(message.bot, "download"), parse_mode="HTML",
            reply_markup=keyboard(item, kind), request_timeout=120,
        )
        return
    await prepare(message, item, kind, folder, layout)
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
        sent = await message.bot.send_video(
            message.chat.id,
            file,
            supports_streaming=True,
            caption=caption,
            parse_mode="HTML",
            reply_markup=None if item.sub_style else keyboard(item, kind),
            request_timeout=120,
        )
        if item.url and not layout and not item.sub_style and path.stat().st_size <= UPLOAD_LIMIT:
            video = getattr(sent, "video", None)
            if video and (video.file_size or 0) <= UPLOAD_LIMIT:
                item.delivered.pop(kind, None)
                item.delivered[kind] = video.file_id
    if item.sub_style:
        usage_stats.record(item.uid, "speech:burn")
        return
    usage_stats.record(item.uid, "download:" + item.site)
    usage_stats.record(
        item.uid, "download:" + ("meme" if layout else kind if not kind.isdigit() else "video")
    )


speech_gate = asyncio.Semaphore(2)


def offer_captions(item, key, text, rows):
    if (key in {"yt_verify", "rate_limit", "timeout"} and speech.enabled()
            and youtube_text.video_id(item.url) and item.duration <= speech.MAX_SECONDS
            and not item.transcript):
        item.captions_offered = True
        rows.insert(0, [button(item, "captions", "💬 Текст из субтитров")])
        if key == "yt_verify":
            text = "YouTube пока не даёт скачать видео. могу достать текст, если у ролика есть субтитры."
        return text + "\n\n" + speech_ui.CAPTIONS_INFO
    return text


async def process_speech(message, item, status, kind):
    try:
        if kind == "captions":
            if not item.transcript:
                async with speech_gate:
                    item.transcript, item.srt = await youtube_text.read(item.uid, item.url)
                usage_stats.record(item.uid, "speech:youtube")
            await speech_ui.show(message, item)
        elif kind == "speech":
            async with gate:
                with tempfile.TemporaryDirectory(prefix="nik-speech-") as tmp:
                    folder = Path(tmp)
                    info = await prepare(message, item, kind, folder, None)
                    track = folder / "speech.mp3"
                    if not track.is_file() or not 0 < track.stat().st_size <= 1_300_000:
                        raise MediaError("no_audio")
                    # Retain only the compressed sound while waiting for the API.
                    audio = track.read_bytes()
            if item.site == "yt":
                item.speech_source = None
                try:
                    await status.edit_text("🎙 звук готов, расшифровываю…")
                except TelegramAPIError:
                    pass
            async with speech_gate:
                await speech_ui.finish(message, item, kind, audio, info["seconds"])
        else:
            async with speech_gate:
                await speech_ui.finish(message, item, kind)
    except speech.SpeechError as exc:
        await status.edit_text(str(exc))
    except MediaError as exc:
        rows = []
        text = offer_captions(item, str(exc), ERRORS.get(str(exc), ERRORS["failed"]), rows)
        await status.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)
    except Exception as exc:  # noqa: BLE001 - never log user audio or credentials
        log.warning("Speech processing failed: %s", type(exc).__name__)
        await status.edit_text("не получилось обработать запись. попробуй позже.")
    else:
        try:
            await status.delete()
        except TelegramAPIError:
            pass


def recent_youtube_choices(uid, url):
    """Reuse only this user's still-active session. Explicit retries always go to the site."""
    if platform(url) != "yt":
        return None
    page = canonical(url)
    for old in reversed(sessions.values()):
        if (old.url == page and not old.text and old.sizes and lookup(uid, old.key)
                and (old.use_provider or any(k.isdigit() for k in old.download_sources))):
            return old
    return None


async def process(message, item, status, kind, layout=None):
    if kind in {"speech", "short", "notes", "captions"}:
        await process_speech(message, item, status, kind)
        return
    try:
        async with gate:
            if (status.text or "").startswith("⏳"):
                await status.edit_text("🎬 готовлю файл…" if kind != "inspect" else "🔍 проверяю ссылку…")
            with tempfile.TemporaryDirectory(prefix="nik-video-") as tmp:
                folder = Path(tmp)
                if kind == "inspect":
                    if item.use_provider:
                        info = await interapi.inspect(item.uid, item.url)
                        item.tracks = info["tracks"]
                    else:
                        info = await worker(folder, item, kind)
                    if info.get("resolved_url") and platform(info["resolved_url"]) == item.site:
                        item.url = canonical(info["resolved_url"])
                    item.captions_offered = False
                    item.sizes, item.title, item.duration = info["sizes"], info["title"], info["duration"]
                    if item.site == "yt":
                        item.download_sources = info.get("download_sources", {})
                    if item.site == "yt" and speech.enabled():
                        item.speech_source = info.get("speech_source")
                    choices = [q for q in item.sizes if q.isdigit()]
                    if len(choices) != 1 or item.use_provider:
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
                            reply_markup=keyboard(item), parse_mode=None,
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
        if kind in item.download_sources:
            item.download_sources.pop(kind, None)
        retry = keyboard(item) if item.sizes and item.url and key not in {"changed", "private", "access"} else None
        text = ERRORS.get(key, ERRORS["failed"])
        if item.use_provider and key == "provider":
            text = ("не удалось получить список форматов YouTube. попробуй позже."
                    if kind == "inspect" else "сервис загрузки YouTube не отдал файл. попробуй ещё раз позже.")
        if item.url and kind == "inspect" and key in {"yt_verify", "rate_limit", "timeout"}:
            item.retry_at = time.monotonic() + RECHECK_DELAY
            rows = []
            # A repeated link may fail even when we already delivered this video.
            # Keep the original session's owner, expiry and transcription consent.
            for old in reversed(sessions.values()):
                if old.url == item.url and old.delivered and not old.text and lookup(item.uid, old.key):
                    rows = keyboard(old, next(reversed(old.delivered))).inline_keyboard
                    text = "по этой ссылке я уже присылал тебе видео. можешь поработать с ним прямо здесь."
                    break
            if not rows:
                text = offer_captions(item, key, text, rows)
            text += "\n\nповторить проверку ссылки можно через минуту."
            retry = InlineKeyboardMarkup(inline_keyboard=[
                *rows, [button(item, "retry", "🔄 Проверить ссылку ещё раз")]
            ])
        elif item.url and kind.isdigit() and not layout and not item.sub_style:
            rows = retry.inline_keyboard if retry else []
            text = offer_captions(item, key, text, rows)
            retry = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
        await status.edit_text(text, reply_markup=retry)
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
        await message.answer("предыдущий файл ещё обрабатывается. дождись результата.")
        return
    if len(jobs) >= MAX_REQUESTS:
        await message.answer("очередь заполнена, попробуй чуть позже")
        return
    if (kind == "inspect" and not item.provider_offered and youtube_text.video_id(item.url)
            and interapi.enabled(item.uid)):
        item.provider_offered = True
        await message.answer(
            "🎬 YouTube\n\nдля открытого видео, которое тебе можно скачивать, "
            "могу запросить варианты качества через InterAPI. передам только ссылку на ролик.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [button(item, "provider", "📥 Выбрать качество через InterAPI")],
                [button(item, "standard", "Обычная загрузка")],
            ]),
        )
        return
    label = "🔍 проверяю ссылку…" if kind == "inspect" else "🎬 готовлю файл…"
    if kind in {"speech", "short", "notes", "captions"}:
        label = "🎙 разбираю речь…" if kind == "speech" else "📝 читаю расшифровку…"
        if kind == "captions":
            label = "💬 ищу субтитры YouTube…"
        if kind == "speech" and item.site == "yt":
            label = "🎬 извлекаю звук из видео…" if item.delivered else "📥 скачиваю запись с YouTube…"
    elif jobs:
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


async def start_speech(message, item):
    if item.duration > speech.MAX_SECONDS:
        await message.answer(ERRORS["long_audio"])
    elif speech.consent(item.uid):
        await enqueue(message, item, "speech")
    else:
        item.pending_consent = True
        await speech_ui.ask(message, item)


def register(dp, main_kb, reset_state, extra_menu=()):
    menu = {b.text for row in main_kb.keyboard for b in row}.union(extra_menu)

    @dp.message(
        StateFilter(None),
        F.chat.type == "private",
        F.voice | F.video_note | F.audio | F.document.mime_type.startswith("audio/"),
        flags={"video_subscriber": True},
    )
    async def sound(message):
        if not speech.enabled():
            await message.answer("расшифровка пока не подключена.")
            return
        media = message.voice or message.video_note or message.audio or message.document
        if (media.file_size or 0) > UPLOAD_LIMIT:
            await message.answer("для расшифровки нужен файл до 20 МБ.")
            return
        item = keep(message.from_user.id, None, media.file_id)
        item.duration = getattr(media, "duration", 0) or 0
        item.source = "voice" if message.voice else "circle" if message.video_note else "audio"
        await start_speech(message, item)

    @dp.message(F.chat.type == "private", ~F.forward_origin, F.text == "/privacy")
    async def privacy(message):
        auto = speech.consent(message.from_user.id)
        markup = (
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="Спрашивать каждый раз", callback_data="speech:forget")]
                ]
            )
            if auto
            else None
        )
        await message.answer(
            speech_ui.PRIVACY
            + ("\n\nавторасшифровка включена." if auto else "\n\nсейчас спрашиваю перед отправкой."),
            reply_markup=markup,
        )

    @dp.callback_query(F.data == "speech:forget", F.message.chat.type == "private")
    async def forget(callback):
        speech.consent(callback.from_user.id, False)
        await callback.answer("авторасшифровка отключена", show_alert=True)
        await callback.message.edit_text("теперь буду спрашивать перед отправкой в Cloudflare.")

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
        old = recent_youtube_choices(message.from_user.id, url)
        if old:
            await message.answer(
                f"🎬 YouTube\n{old.title}\n\nуже нашёл этот ролик. выбирай качество или формат.",
                reply_markup=keyboard(old), parse_mode=None,
            )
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
        item.source = "video"
        item.duration = getattr(video, "duration", 0) or 0
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [button(item, "note", "⭕️ Сделать кружок")],
                [button(item, "edit0", "📝 Сделать видеомем")],
                *([[button(item, "speech", speech_ui.BUTTON)]] if speech_ui.available(item) else []),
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
        if action in {"standard", "provider"}:
            if not item.provider_offered or item.sizes or not youtube_text.video_id(item.url):
                await callback.answer("пришли ссылку ещё раз", show_alert=True)
                return
            if await state.get_state() or uid in jobs or len(jobs) >= MAX_REQUESTS:
                await callback.answer("сначала заверши текущее действие или попробуй позже")
                return
            if action == "provider" and not interapi.enabled(uid):
                await callback.answer("выбери обычную загрузку", show_alert=True)
                return
            item.use_provider = action == "provider"
            await enqueue(callback.message, item)
            await callback.answer()
            return
        if action == "retry":
            if not item.url or item.retry_at is None:
                await callback.answer("проверка уже запущена. смотри последнее сообщение.")
                return
            if await state.get_state():
                await callback.answer("сначала заверши текущее действие или нажми «Отмена»", show_alert=True)
                return
            wait = item.retry_at - time.monotonic()
            if wait > 0:
                await callback.answer(f"попробуй через {int(wait) + 1} сек.")
                return
            if uid in jobs or len(jobs) >= MAX_REQUESTS:
                await callback.answer("бот занят, попробуй чуть позже")
                return
            item.retry_at = None
            await enqueue(callback.message, item)
            await callback.answer()
            return
        if action in speech_ui.ACTIONS:
            if await state.get_state():
                await callback.answer("сначала заверши текущее действие или нажми «Отмена»", show_alert=True)
                return
            if action == "captions":
                if not item.captions_offered or not speech.enabled():
                    await callback.answer("кнопка устарела. пришли ссылку заново", show_alert=True)
                    return
                await callback.answer()
                await enqueue(callback.message, item, "captions")
                return
            if not speech_ui.available(item):
                await callback.answer("для этой записи расшифровка недоступна", show_alert=True)
                return
            await callback.answer()
            if action in {"once", "auto", "skip"}:
                if not item.pending_consent:
                    return
                item.pending_consent = False
                await callback.message.edit_text("отменил" if action == "skip" else "разрешение получено")
                if action == "skip":
                    return
                if action == "auto":
                    speech.consent(uid, True)
                await enqueue(callback.message, item, "speech")
            elif action == "speech":
                if item.transcript:
                    await speech_ui.show(callback.message, item)
                else:
                    await start_speech(callback.message, item)
            elif item.srt and action == "styles" and speech_ui.quality(item):
                await callback.message.answer("какие субтитры наложить?", reply_markup=speech_ui.styles(item))
            elif item.srt and action in speech_ui.STYLES and speech_ui.quality(item):
                await enqueue(callback.message, replace(item, sub_style=action), speech_ui.quality(item))
            elif item.transcript and action in {"short", "notes"}:
                await enqueue(callback.message, item, action)
            elif item.transcript and (action == "txt" or (action == "srt" and item.srt)):
                await speech_ui.download(callback.message, item, action)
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
        edit.use_provider = item.use_provider
        edit.tracks = item.tracks.copy()
        edit.delivered = item.delivered.copy()
        edit.download_sources = item.download_sources.copy()
        edit.text, edit.quality = text, data["video_quality"]
        edit.sizes, edit.title = item.sizes, item.title
        edit.duration, edit.source = item.duration, item.source
        await message.answer("подпись принял", reply_markup=main_kb)
        await message.answer(
            "выбери фон под текстом, затем нажми, куда поставить подпись.\n"
            "на верхнем поле и в 9:16 подпись будет над видео.",
            reply_markup=caption_keyboard(edit),
        )
