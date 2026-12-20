"""Optional, metered public video imports. No API key, media URL or user data in logs."""

import asyncio
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import closing

import aiohttp

from storage import data_path
from video_links import MediaError
from video_worker import LIMIT
from youtube_text import video_id

API = "https://api.interapi.dev/api/v1/youtube"
log = logging.getLogger(__name__)
DB = data_path("interapi.sqlite3")
QUALITIES = ("1080", "720", "480", "360", "240", "144")


def enabled(uid):
    return bool(os.getenv("INTERAPI_KEY", "").strip()) and (
        os.getenv("INTERAPI_PUBLIC") == "1"
        or str(uid) == os.getenv("ADMIN_ID", "").strip()
    )


def reserve(cost):
    # The free trial is shared across the bot. Persist a ceiling, including ambiguous timeouts.
    limit = os.getenv("INTERAPI_BUDGET", "1000")
    if not re.fullmatch(r"[0-9]{1,8}", limit):
        raise MediaError("provider_limit")
    with closing(sqlite3.connect(DB, timeout=1)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS calls (at INTEGER, credits INTEGER)")
        used, recent = db.execute(
            "SELECT coalesce(sum(credits),0), count(CASE WHEN at >= ? THEN 1 END) FROM calls",
            (int(time.time()) - 3600,),
        ).fetchone()
        if used + cost > int(limit):
            raise MediaError("provider_limit")
        if recent >= 30:
            raise MediaError("rate_limit")
        db.execute("INSERT INTO calls VALUES (?, ?)", (int(time.time()), cost))


def claim_test(code):
    with closing(sqlite3.connect(DB, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS probes (video_id TEXT PRIMARY KEY)")
        return (
            db.execute("INSERT OR IGNORE INTO probes VALUES (?)", (code,)).rowcount == 1
        )


def check_status(status, stage):
    if status != 200:
        log.warning("InterAPI %s HTTP %d", stage, status)
    if status in {301, 302, 303, 307, 308}:
        raise MediaError("provider_redirect")
    if status == 413:
        raise MediaError("large")
    if status in {408, 504}:
        raise MediaError("timeout")
    if status == 429:
        raise MediaError("rate_limit")
    if status == 402:
        raise MediaError("provider_limit")
    if status == 401:
        raise MediaError("provider_auth")
    if status == 403:
        raise MediaError("access")
    if status != 200:
        raise MediaError("provider")


def formats(data):
    if not isinstance(data, dict) or data.get("status") != "success":
        raise MediaError("provider")
    if data.get("is_live"):
        raise MediaError("live")
    if any(
        data.get(k)
        for k in ("is_private", "age_restricted", "is_age_restricted", "has_drm")
    ):
        raise MediaError("access")
    rows = data.get("media")
    seconds = data.get("duration_sec")
    if not isinstance(rows, list) or type(seconds) is not int or seconds <= 0:
        raise MediaError("provider")
    videos, audio = {}, {}
    for entry in rows:
        if not isinstance(entry, dict) or entry.get("has_drm"):
            continue
        tag = str(entry.get("format_id", ""))
        if not re.fullmatch(r"[0-9]{1,5}", tag):
            continue
        if entry.get("type") == "audio" and entry.get("ext") == "m4a":
            rate = entry.get("bitrate")
            audio[tag] = rate if type(rate) is int and rate > 0 else 128000
        if entry.get("type") == "video" and entry.get("ext") == "mp4":
            q = str(entry.get("height"))
            if q in QUALITIES and (q not in videos or tag in {"18", "22"}):
                videos[q] = tag, entry.get("bitrate")
    sound = "140" if "140" in audio else max(audio, key=audio.get, default=None)
    selections, sizes = {}, {}
    for q in QUALITIES:
        if q not in videos:
            continue
        tag, rate = videos[q]
        # Progressive 18 and 22 already carry audio. Adaptive formats need a second file.
        extra = None if tag in {"18", "22"} else sound
        if not extra and tag not in {"18", "22"}:
            continue
        size = (
            int((rate + audio.get(extra, 0)) * seconds / 8)
            if type(rate) is int and rate > 0
            else 0
        )
        if size <= LIMIT:
            selections[q] = (tag, extra)
            sizes[q] = size
    if not selections:
        raise MediaError("large" if videos and sound else "provider")
    if sound and seconds * 16000 <= LIMIT:
        selections["audio"] = (None, sound)
        sizes["audio"] = 0
    selections["note"] = selections[
        min((q for q in sizes if q.isdigit()), key=lambda q: abs(int(q) - 480))
    ]
    sizes["note"] = 0
    return {
        "title": " ".join(str(data.get("title") or "YouTube").split())[:110],
        "duration": seconds,
        "sizes": sizes,
        "tracks": selections,
    }


def auth(uid, url):
    if not enabled(uid) or not video_id(url):
        raise MediaError("link")
    return {"X-API-Key": os.environ["INTERAPI_KEY"].strip()}


async def inspect(uid, url):
    headers = auth(uid, url)
    reserve(15)
    try:
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=60, connect=10)
            ) as client,
            client.get(
                API, params={"url": url}, headers=headers, allow_redirects=False
            ) as response,
        ):
            check_status(response.status, "formats")
            body = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                body.extend(chunk)
                if len(body) > 512 * 1024:
                    raise MediaError("provider")
            try:
                return formats(json.loads(body))
            except MediaError as exc:
                if str(exc) == "provider":
                    log.warning("InterAPI formats: no usable media in response")
                raise
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, RecursionError) as exc:  # noqa: UP041
        log.warning("InterAPI formats: %s", type(exc).__name__)
        raise MediaError("timeout" if isinstance(exc, asyncio.TimeoutError) else "provider") from None


async def download(item, kind, folder):
    """Use only the official file endpoint. No keys in URLs, child processes or redirects."""
    headers = auth(item.uid, item.url)
    video, audio = item.tracks.get("audio" if kind == "speech" else kind, (None, None))
    if not video and not audio:
        raise MediaError("changed")
    total = 0
    stream = "connect"
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=95, connect=10)
        ) as client:
            for tag, stream in ((video, "video"), (audio, "audio")):
                if not tag:
                    continue
                # The default auto mode may redirect to a CDN. Request bytes from
                # InterAPI itself and never forward our key to a redirect target.
                params = {"url": item.url, "kind": stream, "format_id": tag, "mode": "file"}
                async with client.get(
                    API + "/file", params=params, headers=headers, allow_redirects=False
                ) as r:
                    check_status(r.status, stream)
                    if r.content_type.startswith(("application/json", "text/")) or r.content_type in {
                        "application/vnd.apple.mpegurl", "application/x-mpegurl", "application/dash+xml",
                    }:
                        log.warning("InterAPI %s: expected file, received non-media response", stream)
                        raise MediaError("provider")
                    if total + (r.content_length or 0) > LIMIT:
                        raise MediaError("large")
                    name = "audio.bin" if stream == "audio" and video else "input.bin"
                    with (folder / name).open("xb") as out:
                        async for chunk in r.content.iter_chunked(65536):
                            total += len(chunk)
                            if total > LIMIT:
                                raise MediaError("large")
                            out.write(chunk)
                        if not out.tell():
                            log.warning("InterAPI %s: empty file", stream)
                            raise MediaError("provider")
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:  # noqa: UP041
        log.warning("InterAPI %s: %s", stream, type(exc).__name__)
        raise MediaError("timeout" if isinstance(exc, asyncio.TimeoutError) else "provider") from None
