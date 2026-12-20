"""Exercise the actual aiogram routes with an offline Telegram transport."""
from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.types import Message, Update
from aiogram.fsm.storage.memory import MemoryStorage
from PIL import Image

_DATA = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", _DATA.name)
import bot
import greetings
import news_leads
import render_store
import studio
import studio_render as art
import usage_stats


def fixture():
    image = BytesIO()
    Image.new("RGB", (380, 640), "orange").save(image, "JPEG")
    return image.getvalue()


class StudioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.api = Bot("987654:offline")
        self.addAsyncCleanup(self.api.session.close)
        self.requests = []
        self.user = {"id": 717, "first_name": "А", "is_bot": False}
        self.base = {"message_id": 1, "date": 123, "from": self.user,
                     "chat": {"id": 717, "type": "private"}}
        self.photo = [{"file_id": "src", "file_unique_id": "src", "width": 380, "height": 640}]
        self.n = 0

        async def offline(api, method, **kwargs):
            self.requests.append(method)
            if method.__api_method__ in ("sendPhoto", "editMessageMedia"):
                photo = [{**self.photo[0], "file_id": f"result-{self.n}"}]
                return Message.model_validate({**self.base, "photo": photo}, context={"bot": api})
            if method.__api_method__ == "getFile":
                return type("File", (), {"file_path": "source"})()
            return True

        for obj, attr, value in (
            (Bot, "__call__", offline),
            (Bot, "download_file", AsyncMock(side_effect=lambda *a, **k: BytesIO(fixture()))),
            (bot.dp.fsm, "storage", MemoryStorage()),
            (bot, "SUBSCRIPTION_CHANNEL_ID", ""),
            (bot.stats, "track", lambda _: None),
            (bot.ui, "_BOT_USERNAME", "randomem_bot"),
            (bot, "ADMIN_ID", 99),
            (bot, "POST_CHANNEL_ID", "@example"),
            (usage_stats, "DB_FILE", Path(tmp.name) / "usage.sqlite3"),
            (render_store, "DB_FILE", Path(tmp.name) / "renders.sqlite3"),
        ):
            self.enterContext(patch.object(obj, attr, value))

    async def send(self, text=None, click=None, **extra):
        self.n += 1
        if click:
            data = {"callback_query": {"id": str(self.n), "chat_instance": "chat",
                                        "from": self.user, "message": self.base, "data": click}}
        else:
            data = {"message": {**self.base, "text": text, **extra}}
        update = Update.model_validate({"update_id": self.n, **data}, context={"bot": self.api})
        await bot.dp.feed_update(self.api, update)

    def latest(self, name):
        return next(r for r in reversed(self.requests) if r.__api_method__ == name)

    def buttons(self, name="sendMessage"):
        return [b.callback_data for row in self.latest(name).reply_markup.inline_keyboard for b in row]

    async def pick(self, value):
        await self.send(click=next(d for d in self.buttons() if d.endswith(":" + value)))

    def result(self, prefix="submit_custom:"):
        result = next(r for r in reversed(self.requests)
                      if r.__api_method__ in ("editMessageReplyMarkup", "editMessageMedia"))
        return next(b.callback_data for row in result.reply_markup.inline_keyboard
                    for b in row if b.callback_data.startswith(prefix))

    def entry(self, prefix="submit_custom:"):
        return render_store.get(self.result(prefix).split(":")[-1], 717, 717)

    def prepare_launch(self):
        self.enterContext(patch.object(bot, "site_launch_ready", True))
        usage_stats.record(717, "active")
        usage_stats.prepare_site_launch()

    async def test_site_notice_once(self):
        self.prepare_launch()
        await self.send(bot.BTN_CUSTOM_MEME)
        usage_stats.prepare_site_launch()
        await self.send(bot.BTN_CUSTOM_MEME)
        notices = [r for r in self.requests if getattr(r, "disable_notification", None) is True]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0].reply_markup.inline_keyboard[0][0].url, "https://memnik.ru/")
        self.assertIsNot(self.latest("sendMessage"), notices[0])

    async def test_site_notice_covered_by_welcome(self):
        self.prepare_launch()
        await self.send("/start")
        self.assertIn("memnik.ru", self.latest("sendMessage").text)
        self.assertFalse(usage_stats.claim_site_notice(717))

    async def test_launch_window_and_restart(self):
        import asyncio
        from contextlib import closing
        today = usage_stats.datetime.now(usage_stats.TZ).date()
        with closing(usage_stats._connect()) as db, db:
            for uid, days in [(717, 29), (718, 30)]:
                db.execute("INSERT INTO usage VALUES (?, ?, 'active', 1)",
                           ((today - usage_stats.timedelta(days=days)).isoformat(), uid))
        usage_stats.prepare_site_launch()
        usage_stats.record(719, "active")
        usage_stats.prepare_site_launch()
        self.assertFalse(usage_stats.claim_site_notice(719))
        self.assertFalse(usage_stats.claim_site_notice(718))
        claims = await asyncio.gather(*(asyncio.to_thread(usage_stats.claim_site_notice, 717)
                                        for _ in range(3)))
        self.assertEqual(sum(claims), 1)

    async def test_command_like_caption_and_forward_are_not_submissions(self):
        with patch.object(bot.phrase_queue, "add_submission") as queue:
            await self.send("/start")
            self.assertEqual(self.latest("sendMessage").text, bot.START_TEXT)
            await self.send(photo=self.photo, caption="/add hello")
            self.assertEqual(self.entry()["spec"]["text"], "/add hello")
            await self.send(studio.BUTTON)
            await self.pick("quote")
            await self.pick("1")
            await self.send("/add hello", forward_origin={
                "type": "hidden_user", "sender_user_name": "А", "date": 100})
            self.assertEqual(self.entry()["spec"]["text"], "/add hello")
            queue.assert_not_called()

    async def test_forwarded_quote_skip_author_style_and_stale_menu(self):
        await self.send("пошёл лежать", forward_origin={
            "type": "hidden_user", "sender_user_name": "Скрытое имя", "date": 100})
        self.assertEqual(self.entry()["spec"], {
            "kind": "quote", "text": "пошёл лежать", "style": 0, "author": ""})
        await self.send(click=self.result("style:"))
        self.assertEqual(self.entry()["spec"]["style"], 1)
        self.assertEqual(self.latest("editMessageMedia").message_id, 1)
        self.assertEqual(len([r for r in self.requests if r.__api_method__ == "sendPhoto"]), 1)
        await self.send(click=self.result("author:"))
        old = self.buttons()[0]
        await self.pick("skip")
        await self.send(click=old)
        self.assertTrue(self.latest("answerCallbackQuery").show_alert)

    async def test_plaque_author(self):
        render_store.preferences(717, "quote", last=2)
        await self.send("🏛 Цитата")
        await self.send("я выехал\n— Вася")
        spec = self.entry()["spec"]
        self.assertEqual((spec["style"], spec["text"], spec["author"]), (2, "я выехал", "Вася"))
        self.assertEqual(self.buttons("editMessageReplyMarkup")[0], self.result("author:"))
        await self.send(click=self.result("author:"))
        await self.pick("skip")
        self.assertEqual(self.entry()["spec"]["author"], "")
        await self.send(click=self.result("author:"))
        await self.send("Пётр")
        self.assertEqual(self.entry()["spec"]["author"], "Пётр")
        await self.send("🏛 Цитата")
        await self.send("да\n— Вася", forward_origin={
            "type": "hidden_user", "sender_user_name": "А", "date": 100})
        self.assertEqual(self.entry()["spec"]["author"], "")
        self.assertEqual(self.entry()["spec"]["text"], "да\n— Вася")
        self.assertEqual(studio.split_signature("— да?\n— нет"), ("— да?\n— нет", None))

    async def test_quote_gender(self):
        render_store.preferences(717, "quote", last=2)
        await self.send("🏛 Цитата")
        await self.send("я выехала\n— Саша")
        first = self.entry()["spec"]
        female = self.result("qform:").rsplit(":", 1)[0] + ":f"
        await self.send(click=female)
        self.assertEqual(self.entry()["spec"], dict(first, form="f"))
        await self.send(click=female)
        self.assertEqual(self.latest("answerCallbackQuery").text, "уже выбрано")
        await self.send(click=self.result("style:"))
        await self.send(click=self.result("prev:"))
        self.assertEqual(self.entry()["spec"]["form"], "f")
        await self.send(click=self.result("author:"))
        await self.pick("skip")
        self.assertEqual(self.entry()["spec"]["form"], "f")
        await self.send(click=self.result("qform:"))
        self.assertEqual(self.entry()["spec"]["form"], "m")
        await self.send("🏛 Цитата")
        await self.send("В шапке?\n— Мама")
        self.assertNotIn("form", self.entry()["spec"])
        self.assertEqual(art.quote_form("Мама"), "f")
        self.assertEqual(art.quote_form("Батя"), "m")
        self.assertEqual(art.quote_form("Мама", "m"), "m")
        labels = [b.text for row in self.latest("editMessageReplyMarkup").reply_markup.inline_keyboard for b in row]
        self.assertIn("✓ Произнесла", labels)

    async def test_typed_quote_and_cancel(self):
        await self.send(studio.BUTTON)
        await self.pick("news")
        await self.pick("cancel")
        self.assertEqual(self.latest("sendMessage").text, "отменил")
        await self.send(studio.BUTTON)
        await self.pick("quote")
        await self.pick("4")
        await self.send("я" * 351)
        self.assertIn("350", self.latest("sendMessage").text)
        await self.send("встаю")
        await self.send(click=self.result("author:"))
        await self.send("Артём")
        self.assertEqual(self.entry()["spec"]["author"], "Артём")

    async def test_news_and_submit_keeps_studio_keyboard(self):
        await self.send(studio.BUTTON)
        await self.pick("news")
        await self.pick("3")
        await self.send(photo=self.photo, caption="Пропал тапок")
        self.assertEqual(self.entry()["spec"]["text"], "Пропал тапок")
        file_id = self.entry()["rendered_file_id"]
        with patch.object(bot.submission_queue, "add_submission") as submit, \
                patch.object(bot, "notify_admin_submission", AsyncMock()):
            await self.send(click=self.result())
            await self.send("-")
            submit.assert_called_once_with(file_id, "", 717)
        self.assertTrue(self.result("style:"))
        self.assertIn("noop", self.buttons("editMessageReplyMarkup"))

    async def test_own_card_and_document(self):
        await self.send(studio.BUTTON)
        await self.pick("card")
        await self.pick("own")
        await self.send("С получением диплома!\nСоболезную")
        await self.pick("skip")
        self.assertEqual(self.entry()["spec"]["wish"], "Соболезную")
        await self.send(studio.BUTTON)
        await self.pick("document")
        await self.pick("6")
        await self.send("А. А.")
        await self.send(photo=self.photo)
        spec = self.entry()["spec"]
        self.assertEqual((spec["kind"], spec["photo"], spec["name"]), ("document", "src", "А. А."))

    async def test_caption_and_degrade_to_original(self):
        with patch.object(bot.phrase_queue, "add_submission") as queue:
            await self.send(photo=self.photo, caption="привет\nпока")
            queue.assert_not_called()
        entry = self.entry()
        self.assertEqual(entry["spec"]["layout"]["bottom"], "пока")
        for level in range(1, 5):
            await self.send(click=self.result("worse:"))
            self.assertEqual(self.entry()["spec"]["level"], level)
            self.assertEqual(self.entry()["spec"]["photo"], entry["rendered_file_id"])
        self.assertFalse(any(d.startswith("worse:") for d in self.buttons("editMessageReplyMarkup")))
        await self.send(click=self.result("original:"))
        self.assertEqual(self.latest("sendPhoto").photo, entry["rendered_file_id"])

    async def test_image_as_document_and_custom_flow(self):
        doc = {"file_id": "doc", "file_unique_id": "doc", "mime_type": "image/png"}
        await self.send(document=doc, caption="из файла")
        self.assertEqual(self.entry()["source_file_id"], "doc")
        await self.send(bot.BTN_CUSTOM_MEME)
        await self.send(photo=self.photo, caption="из меню")
        self.assertEqual(self.entry()["spec"]["text"], "из меню")
        await self.send(studio.BUTTON)
        await self.pick("degrade")
        await self.send(document=doc)
        await self.send(click=self.result("original:"))
        self.assertEqual(self.latest("sendDocument").document, "doc")

    async def test_feedback_is_unique_per_person_and_private(self):
        with patch.object(bot, "choose_caption", AsyncMock(return_value="кот|отдыхает")):
            await self.send(photo=self.photo)
        vote = self.result("unfunny:")
        await self.send(click=vote)
        await self.send(click=vote)
        self.assertIn("уже", self.latest("answerCallbackQuery").text)
        self.assertTrue(usage_stats.dislike(987, "кот|отдыхает"))
        self.assertIn("2 · кот / отдыхает", usage_stats.dislike_report(["кот|отдыхает"]))
        await self.send("/feedback")
        self.assertIn("только администратору", self.latest("sendMessage").text)
        self.assertNotIn("кот", usage_stats.dislike_report(["другая фраза"]))


    async def test_quick_quote_grid_navigation_favorites_and_edit(self):
        await self.send("🏛 Цитата")
        await self.send("кот уже тут")
        original = self.entry()
        await self.send(click=self.result("grid:"))
        self.assertIn(f"1/{len(art.pages('quote'))}", self.latest("editMessageMedia").media.caption)
        await self.send(click=self.result("grid:"))
        grid = self.latest("editMessageMedia")
        self.assertIn(f"2/{len(art.pages('quote'))}", grid.media.caption)
        pick = next(b.callback_data for row in grid.reply_markup.inline_keyboard
                    for b in row if b.text == "9")
        await self.send(click=pick)
        self.assertEqual(self.entry()["spec"]["style"], 8)
        self.assertNotEqual(self.entry()["rendered_file_id"], original["rendered_file_id"])
        await self.send(click=self.result("star:"))
        self.assertEqual(render_store.preferences(717, "quote"), (8, [8]))
        self.assertEqual(render_store.preferences(999, "quote"), (None, []))
        await self.send(click=self.result("author:"))
        await self.send("Васька")
        await self.send(click=self.result("stext:"))
        await self.send("уйду")
        spec = self.entry()["spec"]
        self.assertEqual((spec["text"], spec["author"], spec["style"]), ("уйду", "Васька", 8))
        await self.send(click=self.result("prev:"))
        self.assertEqual(self.entry()["spec"]["style"], 7)
        await self.send(studio.FAVORITES)
        await self.pick("8")
        await self.send("новая цитата")
        self.assertEqual(self.entry()["spec"]["style"], 8)
        self.assertEqual(self.entry()["spec"]["author"], "")
        await self.send(click=self.result("star:"))
        self.assertEqual(render_store.preferences(717, "quote"), (8, []))
        await self.send("🏛 Цитата")
        await self.send("перезапуск")
        self.assertEqual(self.entry()["spec"]["style"], 8)

    async def test_card_edit_preserves_occasion_and_photo(self):
        await self.send("🌹 Открытка")
        await self.pick("more")
        await self.send(click=next(d for d in self.buttons("editMessageText") if d.endswith(":18")))
        await self.send(photo=self.photo)
        await self.send(click=self.result("prev:"))
        spec = self.entry()["spec"]
        self.assertEqual(spec["style"], len(art.BACKGROUNDS)-1)
        self.assertEqual(spec["text"], art.CARDS[18][1])
        self.assertIn(spec["wish"], greetings.WISHES[art.CARDS[18][0]])
        self.assertEqual(spec["photo"], "src")
        await self.send(click=self.result("spin:"))
        self.assertNotEqual(self.entry()["spec"]["style"], spec["style"])
        await self.send(click=self.result("sphoto:"))
        await self.pick("skip")
        self.assertNotIn("photo", self.entry()["spec"])
        await self.send(click=self.result("stext:"))
        await self.send("С пятницей!\nСпи")
        self.assertEqual(self.entry()["spec"]["wish"], "Спи")

    async def test_paper_and_document_are_independent(self):
        await self.send("📜 Документ")
        await self.pick("more")
        await self.send(click=next(d for d in self.buttons("editMessageText") if d.endswith(":11")))
        await self.send("Артём")
        await self.pick("skip")
        await self.send(click=self.result("style:"))
        spec = self.entry()["spec"]
        self.assertEqual((spec["style"], spec["paper"]), (11, 1))
        await self.send(click=self.result("stext:"))
        await self.send("Олег")
        self.assertEqual(self.entry()["spec"]["name"], "Олег")
        await self.send(click=self.result("grid:"))
        await self.send(click=self.result("pick:").rsplit(":", 1)[0]+":1")
        self.assertEqual(self.latest("editMessageMedia").media.media, self.entry()["rendered_file_id"])

    async def test_style_changed_during_submission(self):
        await self.send("📰 Новость")
        await self.send(photo=self.photo, caption="Пропал тапок")
        await self.send(click=self.result())
        await self.send(click=self.result("style:"))
        with patch.object(bot.submission_queue, "add_submission") as submit, \
                patch.object(bot, "notify_admin_submission", AsyncMock()):
            await self.send("-")
            submit.assert_not_called()
            self.assertIn("изменилась", self.latest("sendMessage").text)
            await self.send(click=self.result())
            await self.send("-")
            submit.assert_called_once_with(self.entry("style:")["rendered_file_id"], "", 717)
            await self.send(click=self.result("star:"))
            self.assertIn("noop", self.buttons("editMessageReplyMarkup"))

    async def test_random_button_and_suggestions(self):
        await self.send(bot.BTN_RANDOM)
        with patch.object(bot, "choose_caption", AsyncMock(return_value="кот|отдыхает")):
            await self.send(photo=self.photo, caption="подпись")
        self.assertEqual(self.entry("submit_last:")["spec"]["kind"], "random")
        await self.send(bot.BTN_SUBMIT)
        await self.pick("phrase")
        self.assertIn("фразы", self.latest("sendMessage").text)
        await self.send(bot.BTN_CANCEL)
        await self.send(bot.BTN_SUBMIT)
        await self.pick("post")
        self.assertIn("фото", self.latest("sendMessage").text)

    async def test_unlimited_holidays_and_custom_card(self):
        await self.send("🌹 Открытка")
        await self.pick("daily")
        key = self.result("daily:")
        seen = set()
        for i in range(6):
            spec = self.entry()["spec"]
            self.assertNotIn(spec["text"], seen)
            seen.add(spec["text"])
            await self.send(click=key)
        self.assertEqual(self.result("daily:"), key)
        await self.send(click=self.result("sphoto:"))
        await self.send(photo=self.photo)
        await self.send(click=self.result("sbg:"))
        await self.send(photo=[dict(self.photo[0], file_id="newbg")])
        await self.send(click=key)
        spec = self.entry()["spec"]
        self.assertEqual((spec["photo"], spec["background"]), ("src", "newbg"))
        await self.send(click=self.result("grid:"))
        await self.send(click=self.result("restore:"))
        self.assertEqual(self.entry()["spec"], spec)
        await self.send(click=self.result("stext:"))
        await self.send("Новый повод\nНовая подпись")
        self.assertNotIn("holiday", self.entry()["spec"])
        await self.send(click=self.result("style:"))
        self.assertNotIn("background", self.entry()["spec"])
        self.assertEqual(self.entry()["spec"]["wish"], "Новая подпись")
        self.assertEqual(len([r for r in self.requests if r.__api_method__ == "sendPhoto"]), 1)

    async def test_wish_cycle(self):
        self.assertEqual(set(greetings.WISHES), {c[0] for c in art.CARDS})
        await self.send("🌹 Открытка")
        await self.pick("0")
        self.assertIn("вырежу", self.latest("sendMessage").text)
        await self.send("???")
        self.assertIn("вырежу", self.latest("sendMessage").text)
        await self.pick("skip")
        wishes = set()
        for i in range(6):
            wishes.add(self.entry()["spec"]["wish"])
            await self.send(click=self.result("rewish:"))
        self.assertEqual(len(wishes), 6)

    async def test_news_lead_auto_custom_skip_and_replace_photo(self):
        await self.send("📰 Новость")
        await self.send(photo=self.photo)
        await self.send("Кот стал мэром")
        first = self.entry()["spec"]["lead"]
        self.assertTrue(any(first.endswith(line) for line in news_leads.RULES[0][1]))
        await self.send(click=self.result("relead:"))
        self.assertNotEqual(first, self.entry()["spec"]["lead"])
        await self.send(click=self.result("slead:"))
        await self.send("Его замом назначили мышь")
        await self.send(click=self.result("sphoto:"))
        await self.send(photo=[dict(self.photo[0], file_id="new")])
        await self.send(click=self.result("style:"))
        spec = self.entry()["spec"]
        self.assertEqual((spec["text"], spec["lead"], spec["photo"]),
                         ("Кот стал мэром", "Его замом назначили мышь", "new"))
        await self.send(click=self.result("stext:"))
        await self.send("На кухне пропали пельмени")
        self.assertIn("пельмен", self.entry()["spec"]["lead"].lower())
        await self.send(click=self.result("slead:"))
        await self.pick("skip")
        self.assertEqual(self.entry()["spec"]["lead"], "")

    async def test_free_document_flow(self):
        await self.send("📜 Документ")
        await self.pick("own")
        await self.send("Я"*61+"\nТекст")
        self.assertIn("60", self.latest("sendMessage").text)
        await self.send("Пропуск\nНа кухню после полуночи\nБез права на салат")
        await self.pick("skip")
        await self.pick("skip")
        self.assertEqual(self.entry()["spec"], dict(kind="document", title="Пропуск", paper=0,
            name="", reason="На кухню после полуночи", detail="Без права на салат"))
        await self.send(click=self.result("style:"))
        await self.send(click=self.result("stext:"))
        await self.send("Вася")
        await self.send(click=self.result("body:"))
        await self.send("Указ")
        await self.send("Чайник поставить")
        spec = self.entry()["spec"]
        self.assertEqual((spec["title"], spec["reason"], spec["name"], spec["paper"]), ("Указ", "Чайник поставить", "Вася", 1))
        await self.send("📜 Документ")
        await self.pick("own")
        await self.send("Справка")
        await self.send("Здесь был кот")
        await self.send("Василий")
        await self.send(photo=self.photo)
        self.assertEqual(self.entry()["spec"]["photo"], "src")

    async def test_document_body_and_custom_bg(self):
        await self.send("📜 Документ")
        await self.pick("2")
        await self.send("Артём")
        await self.send(photo=self.photo)
        await self.send(click=self.result("body:"))
        await self.send("За храп\nХорошо слышно")
        await self.send(click=self.result("sbg:"))
        await self.send(photo=self.photo)
        self.assertEqual(self.entry()["spec"], dict(kind="document", style=2, paper=0,
            name="Артём", reason="За храп", detail="Хорошо слышно", photo="src", background="src"))
        await self.send(click=self.result("sbg:"))
        await self.pick("skip")
        self.assertNotIn("background", self.entry()["spec"])

    async def test_photo_quote_layouts_and_back_to_template(self):
        await self.send("🏛 Цитата")
        await self.send("всё проходит\n— Вася")
        await self.send(click=self.result("style:"))
        await self.send(click=self.result("sbg:"))
        await self.send(photo=self.photo)
        self.assertEqual(self.entry()["spec"]["quote_layout"], 1)
        for action, expected in [("prev", 0), ("prev", len(art.PHOTO_QUOTES)-1), ("style", 0), ("style", 1)]:
            await self.send(click=self.result(action + ":"))
            spec = self.entry()["spec"]
            self.assertEqual((spec["background"], spec["quote_layout"], spec["style"]), ("src", expected, 1))
        await self.send(click=self.result("spin:"))
        spec = self.entry()["spec"]
        self.assertNotEqual(spec["quote_layout"], 1)
        await self.send(click=self.result("sbg:"))
        await self.send(photo=[dict(self.photo[0], file_id="newphoto")])
        self.assertEqual(self.entry()["spec"]["quote_layout"], spec["quote_layout"])
        self.assertEqual(self.entry()["spec"]["background"], "newphoto")
        await self.send(click=self.result("templates:"))
        self.assertEqual(self.entry()["spec"], dict(text="всё проходит", author="Вася", kind="quote", style=1))

    async def test_instant_postcards(self):
        for mode, cards in [("smiles", greetings.SMILE_CARDS), ("kitsch", greetings.PICTURE_CARDS)]:
            await self.send("🌹 Открытка")
            await self.pick(mode)
            first = self.entry()["spec"]
            self.assertIn((art.BACKGROUNDS[first["style"]], first["text"], first["wish"]), cards)
            await self.send(click=self.result("another:"))
            second = self.entry()["spec"]
            self.assertNotEqual(first["text"], second["text"])
            self.assertNotEqual(first["style"], second["style"])
            await self.send(click=self.result("stext:"))
            await self.send("здравствуйте\nвот")
            self.assertNotIn("collection", self.entry()["spec"])
            self.assertNotIn("picture_history", self.entry()["spec"])
            self.assertEqual(self.entry()["spec"]["wish"], "вот")

    async def test_quote_background_and_overlay(self):
        await self.send("🏛 Цитата")
        await self.send("зачем")
        await self.send(click=self.result("sbg:"))
        await self.send(photo=self.photo)
        self.assertEqual(self.entry()["spec"]["background"], "src")
        await self.send(click=self.result("worse:"))
        await self.send(click=self.result("stext:"))
        await self.send("почему")
        self.assertEqual(self.entry()["spec"]["level"], 1)
        await self.send(click=self.result("original:"))
        self.assertEqual(self.entry()["spec"]["text"], "почему")
        await self.send("🫠 Всратизация")
        await self.send(photo=self.photo)
        await self.send(click=self.result("overlay:"))
        await self.send("сверху\nснизу")
        await self.send(click=self.result("sphoto:"))
        await self.send(photo=self.photo)
        self.assertEqual(self.entry()["spec"]["overlay"], "сверху\nснизу")

    async def test_share_entry_and_caption_after_switch(self):
        await self.send("/start make_news")
        await self.send(photo=self.photo, caption="Кот сел на подоконник")
        first = self.entry()["spec"]
        result = self.latest("sendPhoto")
        self.assertIn('href="https://t.me/randomem_bot?start=make_news"', result.caption)
        self.assertEqual(result.parse_mode, "HTML")
        await self.send(click=self.result("style:"))
        media = self.latest("editMessageMedia").media
        self.assertIn("make_news", media.caption)
        self.assertEqual(media.parse_mode, "HTML")
        self.assertEqual(first["lead"], self.entry()["spec"]["lead"])
        previous = self.entry()["spec"]["style"]
        await self.send("📰 Новость")
        await self.send(photo=self.photo, caption="Кошка села на подоконник")
        self.assertNotEqual(self.entry()["spec"]["style"], previous)
        self.assertEqual(studio.initial("news", 717, previous)["style"], previous)
        await self.send("/start make_unknown")
        self.assertEqual(self.latest("sendMessage").text, bot.START_TEXT)

    async def test_shared_subscription(self):
        with patch.object(bot, "is_subscribed", AsyncMock(return_value=False)):
            await self.send("/start make_card")
            self.assertIn("check_sub:card", self.buttons())
        await self.send(click="check_sub:card")
        await self.pick("daily")
        self.assertIn("make_card", self.latest("sendPhoto").caption)

    async def test_chat_updates(self):
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.base import StorageKey
        import chatflow
        state = FSMContext(bot.dp.fsm.storage, StorageKey(bot_id=987654, chat_id=717, user_id=717))
        draft = chatflow.blank_draft()
        chatflow._add(draft, kind="text", text="Старая фраза")
        await state.update_data(ready_chat={"key":"test", "draft":draft})
        msg = Message.model_validate(self.base, context={"bot": self.api})
        cb = AsyncMock(data="chatfix:test:line:0", message=msg, from_user=msg.from_user)
        await chatflow.change_chat(cb, state, self.api)
        await chatflow.change_line(msg.model_copy(update={"text":"Новая фраза"}), state, self.api)
        data = await state.get_data()
        self.assertEqual(data["draft"]["items"][0]["text"], "Новая фраза")
        self.assertIn("make_chat", self.latest("sendPhoto").caption)
        theme = next(name for name in chatflow.chatgen.THEMES if name != draft["theme"])
        cb.data = f'chatfix:{data["ready_chat"]["key"]}:theme:{theme}'
        await chatflow.change_chat(cb, state, self.api)
        data = await state.get_data()
        self.assertEqual(data["draft"]["theme"], theme)
        self.assertEqual(data["draft"]["items"][0]["text"], "Новая фраза")

    async def test_keyboard_and_return_to_help(self):
        await self.send("/start")
        keyboard = self.latest("sendMessage").reply_markup.keyboard
        self.assertEqual(len(keyboard), 3)
        self.assertEqual([b.text for b in keyboard[0]], [bot.video_flow.BUTTON])
        self.assertEqual({b.text for row in keyboard for b in row}, {
            bot.video_flow.BUTTON, bot.BTN_FUN, bot.BTN_TOOLS, bot.BTN_HELP})
        await self.send(bot.BTN_TOOLS)
        tools = self.latest("sendMessage").reply_markup.keyboard
        self.assertEqual({b.text for row in tools for b in row}, {bot.BTN_HOME, *bot.TOOL_HINTS})
        await self.send(bot.BTN_HOME)
        self.assertEqual(self.latest("sendMessage").reply_markup.keyboard, keyboard)
        await self.send(bot.BTN_FUN)
        fun = self.latest("sendMessage").reply_markup.keyboard
        self.assertEqual({b.text for row in fun for b in row}, {
            bot.BTN_HOME, *studio.DIRECT, bot.BTN_CHAT, bot.BTN_PACKS, bot.BTN_SUBMIT,
            bot.BTN_CUSTOM_MEME, bot.BTN_RANDOM, studio.FAVORITES})
        await self.send("🏛 Цитата")
        await self.send(bot.BTN_HELP)
        self.assertIn("Все стили", self.latest("sendMessage").text)
        await self.send(photo=self.photo, caption="текст")
        self.assertEqual(self.entry()["spec"]["kind"], "custom")

    async def test_old_document_and_favorite_pagination(self):
        render_store.save("old", 717, 717, {"spec": {"kind":"document","style":6,"name":"А"},
                                         "rendered_file_id":"old-doc"})
        await self.send(click="style:old")
        self.assertEqual(self.entry()["spec"]["paper"], 1)
        for i in range(10):
            render_store.preferences(717, "quote", toggle=i)
        await self.send(studio.FAVORITES)
        self.assertIn("favpage:1", self.buttons())
        await self.send(click="favpage:1")
        self.assertIn("favuse:quote:9", self.buttons("editMessageText"))
        self.assertIn("favpage:0", self.buttons("editMessageText"))


class FormatTests(unittest.TestCase):
    def test_whole_deck(self):
        count = len(greetings.HOLIDAYS)
        self.assertGreaterEqual(count, 1095)
        for col in zip(*greetings.HOLIDAYS, strict=True):
            self.assertEqual(len({entry.casefold().strip() for entry in col}), count)
        with tempfile.TemporaryDirectory() as tmp, patch.object(render_store, "DB_FILE", Path(tmp)/"test.db"):
            self.assertFalse(any(title.startswith("*") for title, _ in greetings.HOLIDAYS))
            with patch.object(render_store.random, "random", return_value=0):
                draws = [render_store.draw_holiday(55, count, featured=greetings.FEATURED)
                         for _ in range(count)]
            self.assertEqual(set(draws[:len(greetings.FEATURED)]), greetings.FEATURED)
            self.assertEqual(set(draws), set(range(count)))
            self.assertNotEqual(draws[-1], render_store.draw_holiday(55, count))
            self.assertEqual({render_store.draw_holiday(66, 3) for _ in range(3)}, {0, 1, 2})
            self.assertEqual(render_store.draw_holiday(66, 4), 3)

    def test_leads(self):
        self.assertIn("котлет", news_leads.pick("Котлета").lower())
        self.assertIn("марсиан", news_leads.pick("Прилетели марсиане").lower())
        for _, lines in news_leads.RULES:
            self.assertTrue(all(len(line) <= 140 for line in lines))

    def test_composed_news(self):
        for who, stem in [("Кот сел", "кот"), ("Кошка села", "кош"), ("Котята залезли", "котят")]:
            seen = []
            for _ in range(20):
                line = news_leads.pick(who + " на подоконник", seen)
                self.assertIn(stem, line.lower())
                self.assertRegex(line.lower(), "подоконник|стекл|окн")
                self.assertLessEqual(len(line), 140)
                self.assertNotIn(line, seen)
                seen.append(line)
            self.assertGreaterEqual(len({line.split(". ")[-1] for line in seen}), 4)

    def test_picture_cards_rotate_and_match_background(self):
        for mode, cards in [("smiles", greetings.SMILE_CARDS), ("kitsch", greetings.PICTURE_CARDS)]:
            spec = {}
            seen = set()
            for _ in range(len(cards)):
                studio.next_picture(spec, mode)
                item = art.BACKGROUNDS[spec["style"]], spec["text"], spec["wish"]
                self.assertIn(item, cards)
                self.assertNotIn(item, seen)
                seen.add(item)
                self.assertEqual(art.card(spec["text"], spec["wish"], None, spec["style"]).size,
                                 (1080, 720 if mode == "smiles" else 1080))
            last = spec["text"]
            studio.next_picture(spec, mode)
            self.assertNotEqual(last, spec["text"])

    def test_lead_selection_and_lengths(self):
        for title, needle in [("На кухне пропали пельмени", "пельмен"),
                              ("Сотрудникам повысили зарплату", "зарплат"),
                              ("В доме отключили воду", "вод"), ("В город прилетели марсиане", "марсиан")]:
            choices = news_leads._variants(title)
            self.assertGreaterEqual(len(choices), 3)
            self.assertTrue(all(needle in s.lower() for s in choices), choices)
            seen = []
            for _ in range(len(choices)*2):
                line = news_leads.pick(title, seen)
                self.assertNotIn(line, seen[-(len(choices)-1):])
                seen.append(line)
        for title in ("Z"*180, "🌞", "Сегодня в Туле у супермаркета",
                      "Утром котёнок уселся на подоконник", "почему?"*20):
            self.assertTrue(all(0 < len(s) <= 140 for s in news_leads._variants(title)))

    def test_topic_reports_are_complete(self):
        for groups, stories in news_leads.REPORTS:
            with self.subTest(topic=groups):
                fields = dict.fromkeys(("acc", "dat", "gen", "ins"), "пельменей")
                lines = list(news_leads._expand(stories, fields))
                self.assertEqual(len(set(lines)), sum(len(item)-1 for item in stories))
                self.assertTrue(all(0 < len(s) <= 140 for s in lines))

    def test_large_quote_text_and_photo_styles(self):
        for layout in range(len(art.PHOTO_QUOTES)):
            im = art.photo_quote(Image.new("RGB", (580, 930), "green"), "Ш"*350, "Ы"*60, layout)
            self.assertEqual(im.width, 1080)
        for i in range(19, len(art.QUOTES)):
            self.assertIsInstance(art.quote("Щ"*350, "Ы"*60, i), Image.Image)

    def test_grid_assets_and_numbering(self):
        for kind, styles in art.STYLES.items():
            items = []
            for page, indices in enumerate(art.pages(kind)):
                items.extend(indices)
                with Image.open(art.preview_path(kind, page)) as im:
                    im.verify()
            self.assertEqual(items, list(range(len(styles))))

    def test_all_templates_render_locally(self):
        raw = fixture()
        specs = [dict(kind="quote", text="привет 👋", author="", style=i)
                 for i in range(len(art.QUOTES))]
        specs += [dict(kind="document", name="Никита", style=i) for i in range(len(art.DOCS))]
        specs += [dict(kind="news", text="Ж"*180, lead="Ш"*140, style=i) for i in range(len(art.NEWS))]
        specs += [dict(kind="card", text=title, wish=wish, style=i % 2)
                  for i, (_, title, wish) in enumerate(art.CARDS)]
        specs += [dict(kind="document", name="Артём", style=8, paper=i)
                  for i in range(len(art.PAPERS))]
        specs += [dict(kind="card", text="С пятницей", wish="!"*80, style=i)
                  for i in range(len(art.BACKGROUNDS))]
        specs.append(dict(kind="quote", text="Щ"*350, author="Й"*60, style=0))
        for spec in specs:
            with self.subTest(spec=spec):
                with Image.open(BytesIO(art.render(spec, raw))) as im:
                    self.assertEqual(im.format, "JPEG")
                    im.verify()
