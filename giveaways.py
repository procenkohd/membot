"""Free Telegram giveaways. Registration and prize state live in Memnik Desk."""
import asyncio
import logging
import os
import re
from urllib.parse import urlencode
from datetime import datetime, timezone, timedelta

import aiohttp
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

MODE = re.compile(r'draw(?:post)?_([a-f0-9]{32})')
KEY = os.getenv('DRAW_KEY', '').strip()
API = 'https://memnik-seo.memnik-ru.workers.dev/draw-bot'
KINDS = {'animation':'анимация', 'voice':'с озвучкой', 'song':'с песней', 'any':'любой формат'}
log = logging.getLogger(__name__)


async def call(action, **fields):
    if action not in ('tgPrompt', 'tgConfirm', 'tgReject'):
        return await _post(action, **fields)
    for attempt in range(2):
        try:
            return await asyncio.wait_for(_post(action, **fields), timeout=8)
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as error:
            log.warning('site login %s attempt %d: %s', action, attempt+1, type(error).__name__)
            if attempt:
                raise
            await asyncio.sleep(.35)


async def _post(action, **fields):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40 if action == 'packImport' else 15)) as session:
        async with session.post(API, json=dict(action=action, **fields),
                                headers={'Authorization': 'Bearer '+KEY, **({'X-Sticker-Import':'1'} if action == 'packImport' else {})}, allow_redirects=False) as r:
            if r.status != 200:
                log.warning('site service %s HTTP %d', action, r.status)
                raise RuntimeError('draw service unavailable')
            return await r.json()


def channels(d, main):
    return list(dict.fromkeys(c.lower() for c in [main, *d['channels']] if c))


async def missing(bot, uid, d, main):
    result = []
    for c in channels(d, main):
        member = await bot.get_chat_member(c, uid)
        if member.status not in ('creator', 'administrator', 'member') and not getattr(member, 'is_member', False):
            result.append(c)
    return result


async def enter(message, uid, mode, main, main_url):
    if message.chat.type != 'private' or message.chat.id != uid:
        return
    if not KEY:
        return await message.answer('Розыгрыши пока не подключены.')
    draw = MODE.fullmatch(mode)[1]
    try:
        d = await call('details', id=draw)
        if not d.get('closed'):
            end = datetime.fromtimestamp(d['ends']/1000, timezone(timedelta(hours=3)))
            link = 'https://t.me/randomem_bot?start=draw_'+draw
            if mode.startswith('drawpost_'):
                kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🎁 Участвовать', url=link)]])
                required = ', '.join(c if c.startswith('@') else (main_url or 'основной канал бота') for c in channels(d, main))
                text = (f"🎁 {d['title']}\n\nНа memnik.ru можно превратить переписку в видео. "
                        f"Разыгрываем генерации ({KINDS[d['kind']]}).\n"
                        f"Победителей — {len(d['prizes'])}. По местам — "+', '.join(map(str, d['prizes']))+'.\n\n'
                        f"Подпишись на {required} и нажми «Участвовать». Участие бесплатное.\n"
                        f"Итоги {end:%d.%m в %H:%M} МСК. Бот проверит подписки, случайно выберет победителей и напишет им в личку. "
                        "На использование приза — 30 дней.\n\n"+link)
                return await message.answer(text, reply_markup=kb, disable_web_page_preview=True)
            absent = await missing(message.bot, uid, d, main)
            if absent:
                rows = []
                for c in absent:
                    url = 'https://t.me/'+c[1:] if c.startswith('@') else main_url
                    if url:
                        rows.append([InlineKeyboardButton(text='Подписаться · '+c, url=url)])
                rows.append([InlineKeyboardButton(text='Проверить подписки', callback_data='check_sub:'+mode)])
                return await message.answer('Для участия подпишись на каналы и нажми «Проверить подписки».',
                                            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
            result = await call('join', id=draw, uid=uid)
            if 'n' in result:
                share = 'https://t.me/share/url?'+urlencode({'url':link,'text':d['title']})
                kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Поделиться розыгрышем', url=share)]])
                return await message.answer(
                    f"🎁 {d['title']}\n\nТы участвуешь! Твой билет №{result['n']}.\n"
                    f"Итоги {end:%d.%m в %H:%M} МСК. Перед выдачей призов проверю подписки ещё раз. "
                    "Если выиграешь, напишу сюда.", reply_markup=kb)
        await message.answer('Регистрация уже закрыта.')
    except Exception as exc:
        log.warning('Draw entry unavailable: %s', type(exc).__name__)
        await message.answer('Пока не удалось проверить участие. Открой ссылку ещё раз чуть позже.')


async def tick(bot, main):
    task = await call('poll')
    if 'check' in task:
        d = task['check']
        try:
            ok = True
            for c in channels(d, main):
                m = await bot.get_chat_member(c, bot.id)
                if m.status not in ('creator', 'administrator'):
                    ok = False
        except (TelegramBadRequest, TelegramForbiddenError):
            ok = False
        await call('checked', id=d['id'], ok=ok)
    elif 'verify' in task:
        d = task['verify']
        absent = await missing(bot, int(d['uid']), d, main)
        await call('verified', id=d['id'], n=d['n'], ok=not absent)
    elif 'award' in task:
        w = task['award']
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='🎁 Забрать приз', url=w['link'])]])
        try:
            await bot.send_message(int(w['uid']),
                f"🎉 Ты выиграл в розыгрыше «{w['title']}»!\n"
                f"Место — {w['place']}. Генераций — {w['quota']} ({KINDS[w['kind']]}).\n"
                "На активацию и использование есть 30 дней. Открой ссылку в браузере, где будешь делать видео. Не пересылай её.",
                reply_markup=kb)
            ok = True
        except (TelegramForbiddenError, TelegramBadRequest):
            ok = False
        await call('sent', id=w['id'], n=w['n'], ok=ok)
    return bool(task)


async def run(bot, main):
    while True:
        try:
            delay = 1 if await tick(bot, main) else 45
        except TelegramRetryAfter as exc:
            delay = max(1, exc.retry_after)
        except Exception as exc:
            log.warning('Draw worker paused: %s', type(exc).__name__)
            delay = 45
        await asyncio.sleep(delay)


LOGIN = re.compile(r'login_([0-9a-f]{32})')
DECISION = re.compile(r'^site:(yes|no):([0-9a-f]{32})$')


async def site_login(message, uid, ticket):
    if message.chat.type != "private" or message.chat.id != uid:
        return
    try:
        result = await call('tgPrompt', uid=uid, id=ticket)
    except Exception:
        return await message.answer('Не удалось связаться с Мемником. Попробуй ещё раз.')
    if result.get('state') != 'waiting':
        return await message.answer('Ссылка устарела. Начни вход на memnik.ru заново.')
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Подтвердить вход", callback_data="site:yes:"+ticket),
        InlineKeyboardButton(text="Отмена", callback_data="site:no:"+ticket)]])
    await message.answer("Вход на memnik.ru · "+result['mark']+"\nПодтверждай, только если на сайте те же значки.",
                         reply_markup=kb, protect_content=True)


async def confirm_login(callback):
    msg, uid = callback.message, callback.from_user.id
    decision = DECISION.fullmatch(callback.data or '')
    if not decision or not msg or msg.chat.type != "private" or msg.chat.id != uid:
        return await callback.answer()
    try:
        await callback.answer()
    except TelegramBadRequest:
        pass
    try:
        result = await call('tgConfirm' if decision[1]=='yes' else 'tgReject', uid=uid, id=decision[2])
    except Exception:
        return await msg.answer('Нет ответа от сайта. Если вход ещё не выполнен, нажми кнопку выше ещё раз.')
    text = {'approved':'Вход подтверждён. Вернись на сайт.', 'denied':'Вход отменён.'}
    await msg.edit_text(text.get(result.get('state'), 'Запрос уже закрыт.'))
