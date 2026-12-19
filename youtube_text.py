"""Read existing public YouTube captions only after an explicit button press."""

import asyncio
import html
import json
import math
import re
from itertools import pairwise

import aiohttp

import speech

ENDPOINT = "https://api.freetranscriptapi.com/v1/transcript"
LIMIT = 512 * 1024
MISSING = "готовых субтитров не нашёл. пришли видео или аудио файлом до 20 МБ — попробую разобрать речь."
BUSY = "сервис субтитров сейчас занят. попробуй позже или пришли запись файлом до 20 МБ."
TOO_LONG = "субтитры длиннее 5 минут. пришли нужный отрывок файлом."


def video_id(url):
    # Sessions already contain canonical URLs. Never send tracking parameters or a clip's full video.
    match = re.fullmatch(r"https://www\.youtube\.com/watch\?v=([\w-]{11})", url or "", re.ASCII)
    return match[1] if match else None


async def fetch(code):
    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=22, connect=6)) as session,
            session.get(
                ENDPOINT, params={"video_url": code, "lang": "ru"}, allow_redirects=False
            ) as response,
        ):
            if response.status == 404:
                raise speech.SpeechError(MISSING)
            if response.status == 429:
                raise speech.SpeechError("лимит сервиса субтитров исчерпан. попробуй позже или пришли файл.")
            if response.status != 200:
                raise speech.SpeechError(BUSY)
            body = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                body.extend(chunk)
                if len(body) > LIMIT:
                    raise speech.SpeechError("слишком много субтитров. пришли отрывок до 5 минут.")
            return json.loads(body)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, RecursionError):  # noqa: UP041 - Python 3.10
        raise speech.SpeechError(BUSY) from None


def parse(data):
    rows = data.get("transcript") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise speech.SpeechError(BUSY)
    segments = []
    for row in rows:
        try:
            start = float(row["start"])
            end = start + float(row["duration"])
            text = " ".join(html.unescape(row["text"]).split())
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            raise speech.SpeechError(BUSY) from None
        if not (0 <= start < end and math.isfinite(end)):
            raise speech.SpeechError(BUSY)
        if end > speech.MAX_SECONDS:
            raise speech.SpeechError(TOO_LONG)
        if text:
            segments.append({"start": start, "end": end, "text": text})
    if not segments:
        raise speech.SpeechError(MISSING)
    if len(segments) > 1000:
        raise speech.SpeechError("слишком много строк субтитров. пришли отрывок покороче.")
    segments.sort(key=lambda s: s["start"])
    seconds = math.ceil(max(s["end"] for s in segments))
    # Auto-captions often linger on screen until well into the next cue.
    for current, following in pairwise(segments):
        if current["start"] < following["start"]:
            current["end"] = min(current["end"], following["start"])
    text = " ".join(s["text"] for s in segments)
    return text, speech.subtitles({"segments": segments}, seconds), seconds


async def read(uid, url):
    code = video_id(url)
    if not code:
        raise speech.SpeechError(MISSING)
    speech.reserve(uid, 0, pending_duration=True)
    text, srt, seconds = parse(await fetch(code))
    speech.reserve(uid, 0, seconds, count_call=False)
    return text, srt
