"""Opt-in import of Telegram sticker packs into the sender's Memnik account."""
import asyncio
import base64
import io
import logging
import re
import secrets
import time
from PIL import Image
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
import giveaways

LINK = re.compile(r'(?:https?://)?t\.me/addstickers/([A-Za-z0-9_]{1,64})/?', re.I)
pending = {}
running = set()
slots = asyncio.Semaphore(4)
log = logging.getLogger(__name__)


async def offer(message):
    match = LINK.fullmatch((message.text or '').strip())
    name = message.sticker.set_name if message.sticker else match and match[1]
    if not name:
        return await message.answer('У этого стикера нет набора. Пришли другой или ссылку t.me/addstickers/…')
    now = time.monotonic()
    for uid, (_, _, until) in list(pending.items()):
        if until < now:
            pending.pop(uid, None)
    ticket = secrets.token_hex(10)
    pending[message.from_user.id] = (ticket, name, now + 600)
    await message.answer(f'Добавить набор {name} в твои стикеры на memnik.ru? В скринах будет один кадр. Поддерживаемые анимации доступны в видеоредакторе.',
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text='Добавить набор', callback_data='packyes:'+ticket),
            InlineKeyboardButton(text='Отмена', callback_data='packno:'+ticket)]]))


def convert(file):
    file.seek(0)
    with Image.open(file) as im:
        if max(im.size) > 1024:
            raise ValueError('size')
        im = im.convert('RGBA')
        for side in (512, 384, 256, 160):
            im.thumbnail((side, side), Image.Resampling.LANCZOS)
            data = io.BytesIO()
            im.save(data, 'WEBP', quality=89)
            if data.tell() <= 32000:
                return base64.b64encode(data.getvalue()).decode('ascii')
    raise ValueError('image')


async def picture(bot, sticker, budget=100000):
    if sticker.is_animated or sticker.is_video:
        from sticker_motion import encode
        try:
            async with slots:
                src = await bot.download(sticker.file_id, timeout=15)
                return await asyncio.to_thread(encode, src.getvalue(), sticker.is_animated, budget)
        except Exception:
            logging.warning("Sticker animation unavailable, using thumbnail")
    target = sticker.thumbnail if sticker.is_animated or sticker.is_video else sticker
    if not target:
        return None
    async with slots:
        return await asyncio.to_thread(convert, await bot.download(target.file_id, timeout=15))


async def confirm(callback):
    uid = callback.from_user.id
    item = pending.get(uid)
    action, ticket = callback.data.split(':', 1)
    if not item or ticket != item[0] or item[2] < time.monotonic():
        return await callback.answer('Пришли стикер ещё раз', show_alert=True)
    if uid in running or len(running) >= 3:
        return await callback.answer('Идёт загрузка, попробуй чуть позже', show_alert=True)
    pending.pop(uid)
    if action == 'packno':
        await callback.answer()
        return await callback.message.edit_text('Добавление отменено')
    running.add(uid)
    try:
        await callback.answer('Загружаю набор…')
        await callback.message.edit_text('Загружаю стикеры…')
        pack = await callback.bot.get_sticker_set(name=item[1])
        if len(pack.stickers) > 120:
            return await callback.message.edit_text('Выбери набор до 120 стикеров.')
        items = []
        for i in range(0, len(pack.stickers), 4):
            chunk = await asyncio.gather(*(picture(callback.bot, s, min(108000, 3840000 // len(pack.stickers))) for s in pack.stickers[i:i+4]), return_exceptions=True)
            items.extend(x for x in chunk if isinstance(x, str))
        if not items:
            return await callback.message.edit_text('Не удалось получить картинки. Проверь ссылку или выбери другой набор.')
        result = await giveaways.call('packImport', uid=uid, name=pack.name, title=pack.title, items=items)
        if result.get('full'):
            return await callback.message.edit_text('Уже есть 10 наборов. Убери один в редакторе и повтори.')
        if result.get('count') != len(items):
            raise RuntimeError('import')
        await callback.message.edit_text(
            f'Добавлено {len(items)} из {len(pack.stickers)}. Войди на сайт через этот Telegram и открой «Мои стикеры».',
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text='Редактор', url='https://memnik.ru/graficheskiy-redaktor.html#stickers'),
                InlineKeyboardButton(text='Переписки', url='https://memnik.ru/fejk-perepiska-telegram.html')]]))
    except Exception as exc:
        log.warning('Sticker import failed: %s', type(exc).__name__)
        await callback.message.edit_text('Не удалось загрузить набор. Пришли стикер ещё раз.')
    finally:
        running.discard(uid)
