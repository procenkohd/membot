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
            if method.__api_method__ == "sendPhoto":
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
            (bot.ui, "_BOT_CAPTION", "бот"),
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
        return next(d for d in self.buttons("editMessageReplyMarkup") if d.startswith(prefix))

    def entry(self, prefix="submit_custom:"):
        return render_store.get(self.result(prefix).split(":")[-1], 717, 717)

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
            await self.pick("skip")
            self.assertEqual(self.entry()["spec"]["text"], "/add hello")
            queue.assert_not_called()

    async def test_forwarded_quote_skip_author_style_and_stale_menu(self):
        await self.send("пошёл лежать", forward_origin={
            "type": "hidden_user", "sender_user_name": "Скрытое имя", "date": 100})
        old = self.buttons()[0]
        await self.pick("1")
        await self.send(click=old)
        self.assertTrue(self.latest("answerCallbackQuery").show_alert)
        await self.pick("skip")
        self.assertEqual(self.entry()["spec"], {
            "kind": "quote", "text": "пошёл лежать", "style": 1, "author": ""})
        await self.send(click=self.result("style:"))
        self.assertEqual(self.entry()["spec"]["style"], 2)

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


class FormatTests(unittest.TestCase):
    def test_all_templates_render_locally(self):
        raw = fixture()
        specs = [dict(kind="quote", text="привет 👋", author="", style=i)
                 for i in range(len(art.QUOTES))]
        specs += [dict(kind="document", name="Никита", style=i) for i in range(len(art.DOCS))]
        specs += [dict(kind="news", text="Срочно", style=i) for i in range(len(art.NEWS))]
        specs += [dict(kind="card", text=title, wish=wish, style=i % 2)
                  for i, (_, title, wish) in enumerate(art.CARDS)]
        specs.append(dict(kind="quote", text="Щ"*350, author="Й"*60, style=0))
        for spec in specs:
            with self.subTest(spec=spec):
                with Image.open(BytesIO(art.render(spec, raw))) as im:
                    self.assertEqual(im.format, "JPEG")
                    im.verify()
