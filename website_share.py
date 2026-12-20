"""Private, expiring PNG transfers from the web editor to Telegram."""
import asyncio
import base64
import hashlib
from io import BytesIO
import json
import re

import aiohttp
from PIL import Image

HOST = "https://memnik-transfer.memnik-ru.workers.dev"
LIMIT = 8 * 1024 * 1024
TOKEN = re.compile(r"img_[a-zA-Z0-9_-]{43}")
PATH = re.compile(r"/(?:[a-z0-9-]{1,140}\.html)?")
_slots = asyncio.Semaphore(2)
_active = set()


def decode(data, key):
    from Cryptodome.Cipher import AES

    if not 40 <= len(data) <= LIMIT:
        raise ValueError()
    aes = AES.new(key, AES.MODE_GCM, nonce=data[:12])
    raw = aes.decrypt_and_verify(data[12:-16], data[-16:])
    line, sep, payload = raw.partition(b"\n")
    if not sep or len(line) > 1024:
        raise ValueError()
    meta = json.loads(line)
    sizes, path = meta["sizes"], meta["path"]
    if not PATH.fullmatch(path) or not isinstance(sizes, list) or not 1 <= len(sizes) <= 10:
        raise ValueError()
    if any(type(n) is not int or n < 50 for n in sizes) or sum(sizes) != len(payload):
        raise ValueError()
    files, offset = [], 0
    for size in sizes:
        image = payload[offset:offset+size]
        offset += size
        if not image.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82"):
            raise ValueError()
        with Image.open(BytesIO(image), formats=["PNG"]) as pic:
            if max(pic.size) > 4096 or pic.width * pic.height > 8_000_000 or pic.is_animated:
                raise ValueError()
            pic.verify()
        files.append(image)
    return files, "Сделано тут → https://memnik.ru" + path


async def retrieve(session, proof, key):
    async with session.post(HOST+"/take", headers={"X-Proof": proof}, allow_redirects=False) as res:
        if res.status == 410:
            return None
        if res.status != 200:
            raise OSError()
        buf = bytearray()
        async for part in res.content.iter_chunked(65536):
            buf.extend(part)
            if len(buf) > LIMIT:
                raise ValueError()
    return await asyncio.to_thread(decode, bytes(buf), key)


async def deliver(message, mode):
    from aiogram.types import BufferedInputFile, InputMediaDocument

    if mode in _active:
        return
    _active.add(mode)
    try:
        key = base64.urlsafe_b64decode(mode[4:] + "=")
        proof = hashlib.sha256(key).hexdigest()
        async with _slots, aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
            result = await retrieve(session, proof, key)
            if not result:
                await message.answer("уже выдал файл или прошло 10 минут. на сайте нажми «Поделиться» ещё раз.")
                return
            images, caption = result
            files = [BufferedInputFile(b, filename=f"memnik-{i}.png") for i, b in enumerate(images, 1)]
            if len(files) == 1:
                await message.answer_document(files[0], caption=caption, parse_mode=None)
            else:
                media = [InputMediaDocument(media=f, caption=caption if i == 0 else None, parse_mode=None)
                         for i, f in enumerate(files)]
                await message.answer_media_group(media)
            # Do not consume a transfer when Telegram fails to accept the file.
            try:
                async with session.post(HOST+"/done", headers={"X-Proof": proof}, allow_redirects=False) as res:
                    await res.read()
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
                pass  # The storage alarm will still purge the encrypted copy.
    except Exception:
        await message.answer("не получилось забрать картинку. открой ссылку с сайта ещё раз или скачай PNG.")
    finally:
        _active.discard(mode)
