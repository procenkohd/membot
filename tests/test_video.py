"""Offline Telegram flow, source selection and real FFmpeg output tests."""

import asyncio
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import imageio_ffmpeg
from aiogram import Bot
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, Update

import bot
import video_flow as flow
import video_worker as worker

LINK = "https://youtu.be/BaW_jenozKc?si=x"
UPLOAD = {
    "file_id": "uploaded",
    "file_unique_id": "user",
    "width": 854,
    "height": 480,
    "duration": 31,
    "file_size": 4096,
}


class Formats(unittest.TestCase):
    def test_links(self):
        for url, site in (
            (LINK, "yt"),
            ("https://youtube.com/shorts/BaW_jenozKc", "yt"),
            ("https://instagram.com/reel/xyz/", "ig"),
            ("https://www.instagram.com/p/x-Y/", "ig"),
            ("https://vt.tiktok.com/XYZ/", "tt"),
            ("https://www.tiktok.com/@a/video/1234", "tt"),
            ("https://vkvideo.ru/video-1_22", "vk"),
            ("https://vk.com/clip4_458", "vk"),
            ("https://vk.com/videos-1?z=video-1_22%2Fclub1", "vk"),
        ):
            self.assertEqual(worker.platform(worker.canonical(url)), site)
        self.assertEqual(flow.find_link("глянь " + LINK), LINK)
        self.assertFalse(flow.find_link(LINK + " " + LINK))
        for bad in [
            "https://youtu.be@127.0.0.1/BaW_jenozKc",
            "https://vk.com:8080/video-1_2",
            "file:///etc/hosts",
            "https://instagram.com.example/reel/321",
            "https://youtube.com/playlist?list=a",
            "https://vk.com/wall-33_45",
        ]:
            self.assertFalse(flow.find_link(bad))
        for private in ["127.0.0.1", "::ffff:192.168.1.1", "::1", "169.254.169.254", "10.0.0.10"]:
            with self.assertRaises(OSError):
                worker.public_connect("socket.connect", (None, (private, 443)))

    def test_qualities_include_audio_size_and_handle_portrait(self):
        vf = {
            "url": "video",
            "protocol": "https",
            "width": 720,
            "height": 1280,
            "vcodec": "avc1",
            "acodec": "none",
            "filesize": 500,
        }
        af = {"url": "audio", "protocol": "https", "acodec": "aac", "vcodec": "none", "filesize": 200}
        formats = [
            vf,
            af,
            dict(vf, width=1080, filesize=worker.LIMIT - 20),
            dict(vf, width=480, has_drm=True),
            dict(vf, width=480, protocol="rtmp"),
        ]
        choices, duration = worker.options({"duration": 32, "formats": formats})
        self.assertEqual(duration, 32)
        self.assertEqual(set(choices), {"audio", "720", "note"})
        self.assertEqual(choices["720"], [vf, af])
        self.assertEqual(choices["audio"], [af])
        with self.assertRaisesRegex(worker.MediaError, "live"):
            worker.options({"is_live": True, "formats": formats})
        with self.assertRaisesRegex(worker.MediaError, "large"):
            worker.options({"formats": [dict(vf, filesize=worker.SOURCE_LIMIT + 1)]})


class Flows(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = Bot("987654:offline")
        self.addAsyncCleanup(self.api.session.close)
        self.addAsyncCleanup(flow.shutdown)
        self.user = {"id": 310, "first_name": "А", "is_bot": False}
        self.base = {"message_id": 52, "date": 123, "from": self.user, "chat": {"id": 310, "type": "private"}}
        self.calls = []
        self.record = self.enterContext(patch.object(bot.usage_stats, "record"))
        self.sub = self.enterContext(patch.object(bot, "is_subscribed", AsyncMock(return_value=True)))
        self.enterContext(patch.object(bot, "SUBSCRIPTION_CHANNEL_ID", "@example"))
        self.enterContext(patch.object(bot.stats, "track"))
        self.enterContext(patch.object(bot.dp.fsm, "storage", MemoryStorage()))
        self.enterContext(patch.object(bot.ui, "_BOT_USERNAME", "randomem_bot"))
        self.enterContext(patch.object(flow, "sessions", flow.OrderedDict()))
        self.meta = {
            "sizes": {"720": 500, "360": 100, "note": 500, "audio": 99},
            "duration": 43,
            "title": "видео",
        }
        self.folders = []

        async def offline(api, method, **kwargs):
            self.calls.append(method)
            if method.__api_method__ == "getFile":
                return type("File", (), {"file_size": 1024, "file_path": "tg"})()
            if method.__api_method__ == "sendMessage":
                return Message.model_validate({**self.base, "text": method.text}, context={"bot": api})
            return True

        async def download(api, path, destination, **kwargs):
            Path(destination).write_bytes(b"telegram")

        async def fake(folder, item, kind, layout=None):
            self.folders.append(folder)
            if kind == "inspect":
                return self.meta
            if item.file_id:
                self.assertEqual((folder / "input.bin").read_bytes(), b"telegram")
            (folder / ("result.m4a" if kind == "audio" else "result.mp4")).write_bytes(b"result")

        self.enterContext(patch.object(Bot, "__call__", offline))
        self.enterContext(patch.object(Bot, "download_file", download))
        self.worker = self.enterContext(patch.object(flow, "worker", AsyncMock(side_effect=fake)))

    async def send(self, text=None, click=None, **extra):
        data = {"message": {**self.base, "text": text, **extra}}
        if click:
            data = {
                "callback_query": {
                    "id": "1",
                    "chat_instance": "test",
                    "from": self.user,
                    "message": self.base,
                    "data": click,
                }
            }
        await bot.dp.feed_update(
            self.api, Update.model_validate({"update_id": 42, **data}, context={"bot": self.api})
        )
        if flow.jobs:
            await asyncio.gather(*list(flow.jobs.values()))
        self.assertTrue(all(not f.exists() for f in self.folders))

    def last(self, name="sendMessage"):
        return next(c for c in reversed(self.calls) if c.__api_method__ == name)

    def actions(self, name="sendMessage"):
        return [b.callback_data for row in self.last(name).reply_markup.inline_keyboard for b in row]

    async def test_link_gate_then_pick(self):
        self.sub.return_value = False
        await self.send("/start")
        self.assertIn("YouTube", self.last().text)
        await self.send(LINK)
        self.worker.assert_not_called()
        resume = self.actions()[-1]
        self.assertTrue(resume.startswith("check_sub:video_"))
        await self.send(click=resume)
        self.worker.assert_not_called()
        self.sub.return_value = True
        await self.send(click=resume)
        choices = self.actions("editMessageText")
        self.assertEqual([x.split(":")[-1] for x in choices], ["720", "360", "audio", "note"])
        self.assertIsNone(flow.lookup(777, choices[0].split(":")[1]))
        self.sub.return_value = False
        await self.send(click=choices[0])
        self.assertEqual(self.worker.call_count, 1)
        self.sub.return_value = True
        await self.send(click=choices[0])
        self.assertIn("make_download", self.last("sendVideo").caption)
        self.record.assert_any_call(310, "download:yt")
        await self.send(click=choices[2])
        self.assertEqual(self.last("sendAudio").title, "видео")
        self.record.assert_any_call(310, "download:audio")

    async def test_single_choice_and_meme(self):
        del self.meta["sizes"]["360"]
        await self.send(flow.BUTTON)
        await self.send(LINK)
        self.assertEqual(self.worker.call_count, 2)
        await self.send(click=self.actions("sendVideo")[0])
        await self.send("подпись")
        actions = self.actions()
        self.assertEqual(len(actions), 4)
        await self.send(click=actions[-1])
        self.assertEqual(self.worker.call_args.args[1].text, "подпись")
        self.assertEqual(self.worker.call_args.args[2:], ("720", "vertical"))
        self.record.assert_any_call(310, "download:meme")

    async def test_direct_and_document(self):
        await self.send(video=UPLOAD)
        note, edit = self.actions()
        await self.send(click=note)
        self.assertEqual(self.last("sendVideoNote").length, 480)
        self.record.assert_any_call(310, "download:tg")
        await self.send(click=edit)
        await self.send("а вот и текст")
        await self.send(click=self.actions()[2])
        self.assertEqual(self.worker.call_args.args[2:], ("0", "bands"))
        await self.send(document={**UPLOAD, "mime_type": "video/mp4"})
        self.assertTrue(self.actions()[0].endswith(":note"))
        await self.send(video={**UPLOAD, "file_size": flow.UPLOAD_LIMIT + 1})
        self.assertIn("20 МБ", self.last().text)

    async def test_guard_and_stale(self):
        with patch.object(bot, "SUBSCRIPTION_CHANNEL_ID", ""):
            await self.send(LINK)
            self.assertIn("не настроено", self.last().text)
        await self.send(click="vid:missing:note")
        self.assertIn("устарела", self.last("answerCallbackQuery").text)
        await self.send("https://example.org/a")
        self.assertEqual(self.last().text, flow.ERRORS["link"])
        await self.send("🏛 Цитата")
        with patch.object(bot.studio, "show_result", AsyncMock(return_value=True)) as render:
            await self.send(LINK)
            render.assert_awaited_once()
        self.worker.assert_not_called()

    async def test_busy_and_error_cleanup(self):
        self.worker.side_effect = worker.MediaError("access")
        await self.send(LINK)
        self.assertEqual(self.last("editMessageText").text, flow.ERRORS["access"])
        self.assertNotIn("download:yt", str(self.record.call_args_list))
        with patch.dict(flow.jobs, {310: object()}):
            msg = Message.model_validate(self.base, context={"bot": self.api})
            await flow.enqueue(msg, flow.keep(310, LINK))
            self.assertIn("дождись", self.last().text)

    async def test_unsubscribed_upload_and_callback(self):
        await self.send(video=UPLOAD)
        note = self.actions()[0]
        self.sub.return_value = False
        await self.send(click=note)
        self.assertIn("check_sub", self.actions())
        await self.send(video=UPLOAD)
        self.assertIn("check_sub", self.actions())
        self.worker.assert_not_called()


class Encoding(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_with_local_file(self):
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            await asyncio.to_thread(
                subprocess.run,
                [
                    exe,
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=s=320x180:r=3",
                    "-t",
                    "0.7",
                    "-c:v",
                    "libx264",
                    "-f",
                    "mp4",
                    str(path / "input.bin"),
                ],
                check=True,
            )
            item = flow.Session(1, None, "file_id", text="Вот это да")
            with patch.dict(os.environ, PATH=str(path)):
                for kind, layout in (("note", None), ("0", "vertical"), ("0", "bands")):
                    await flow.worker(path, item, kind, layout)
                    check = await asyncio.to_thread(
                        subprocess.run,
                        [exe, "-i", str(path / "result.mp4")],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    expected = {None: "480x480", "vertical": "720x1280", "bands": "1280x1008"}
                    self.assertIn(expected[layout], check.stderr)
                    (path / "result.mp4").unlink()
