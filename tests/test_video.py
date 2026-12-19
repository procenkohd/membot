"""Offline Telegram flow, source selection and real FFmpeg output tests."""

import asyncio
import contextlib
import io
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
from PIL import Image

import bot
import video_caption as caption
import video_flow as flow
import video_links as links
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
    def test_youtube_saved_format_to_real_ffmpeg(self):
        from yt_dlp.networking import Response

        page = links.canonical(LINK)
        url = "https://r1.googlevideo.com/videoplayback?id=fixture"
        ticket = worker.youtube_ticket({"url": url, "protocol": "https"}, page)
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            subprocess.run(
                [imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i",
                 "color=s=160x90:r=5", "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1",
                 "-c:v", "libx264", "-c:a", "aac", "sample.mp4"],
                check=True,
            )
            data = Path("sample.mp4").read_bytes()
            response = Response(io.BytesIO(data), url, {"Content-Length": str(len(data))})
            with (
                patch("yt_dlp.YoutubeDL.YoutubeDL.urlopen", return_value=response) as http,
                patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info") as inspect,
            ):
                result = worker.run(page, "speech", speech_source=ticket)
                self.assertEqual(http.call_args.args[0].url, url)
                inspect.assert_not_called()
                self.assertEqual(Path("selected.bin").read_bytes(), data)
                self.assertGreater(Path("speech.mp3").stat().st_size, 0)
                self.assertGreater(result["seconds"], 0)

    def test_selected_youtube_quality_with_separate_audio(self):
        from yt_dlp.networking import Response

        page = links.canonical(LINK)
        url = "https://r1.googlevideo.com/videoplayback?id="
        video = {"protocol": "https", "url": url + "v", "vcodec": "avc1", "acodec": "none",
                 "height": 90, "width": 160, "http_headers": {"Cookie": "drop"}}
        audio = {"protocol": "https", "url": url + "a", "vcodec": "none", "acodec": "aac"}
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            subprocess.run([exe, "-loglevel", "error", "-f", "lavfi", "-i", "color=s=160x90:r=5",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-map", "0:v",
                            "-c:v", "libx264", "video.mp4", "-t", "1", "-map", "1:a", "-c:a", "aac",
                            "sound.m4a"], check=True)
            data = {url + "v": Path("video.mp4").read_bytes(), url + "a": Path("sound.m4a").read_bytes()}

            def response(request):
                blob = data[request.url]
                return Response(io.BytesIO(blob), request.url, {"Content-Length": str(len(blob))})

            with (
                patch("yt_dlp.YoutubeDL.YoutubeDL.urlopen", side_effect=response) as http,
                patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info",
                      return_value={"duration": 1, "formats": [video, audio]}) as inspect,
            ):
                choices = worker.run(page, "inspect")["download_sources"]
                selected = choices["90"]
                self.assertNotIn("Cookie", selected[0]["http_headers"])
                self.assertEqual(worker.run(page, "90", selected=selected), {"ok": True})
                inspect.assert_called_once()
                self.assertEqual(http.call_count, 2)
                subprocess.run([exe, "-v", "error", "-i", "result.mp4", "-map", "0:v:0", "-map", "0:a:0",
                                "-f", "null", "-"], check=True)

    def test_expired_youtube_selection_refresh(self):
        from yt_dlp.utils import DownloadError

        page = links.canonical(LINK)
        source = {"url": "https://r1.googlevideo.com/videoplayback?id=1", "protocol": "https",
                  "vcodec": "avc1", "acodec": "aac", "height": 360}
        selected = worker.selected_streams(page, [source])
        self.assertIsNone(worker.selected_streams("other", selected, from_session=True))
        self.assertIsNone(worker.selected_streams(page, [source, dict(source, has_drm=True)]))
        self.assertIsNone(worker.selected_streams(page, [dict(source, url="https://invalid.org/video")]))
        with (
            tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp),
            patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info", side_effect=DownloadError("Sign in to confirm you’re not a bot")) as inspect,
            patch("yt_dlp.YoutubeDL.YoutubeDL.dl", side_effect=DownloadError("HTTP Error 403")) as dl,
        ):
            with self.assertRaisesRegex(worker.MediaError, "yt_verify"):
                worker.run(page, "360", selected=selected)
            inspect.assert_called_once()
            dl.assert_called_once()

    def test_youtube_download_then_transcribe(self):
        page = links.canonical(LINK)
        video = {
            "url": "https://r1.googlevideo.com/videoplayback?id=example", "protocol": "https",
            "acodec": "aac", "vcodec": "avc1", "height": 360, "filesize": 1000,
            "http_headers": {"User-Agent": "player", "Cookie": "example", "Authorization": "example"},
        }
        audio = dict(video, url=video["url"] + "2", vcodec="none", filesize=100)
        info = {"duration": 12, "formats": [
            audio, dict(video, height=720, filesize=4000), dict(video, acodec="none", filesize=200),
            dict(video, has_drm=True, filesize=10), video,
        ]}
        self.assertIs(worker.youtube_speech_source(info, 12), video)
        self.assertIs(worker.youtube_speech_source({"formats": [audio, dict(video, acodec="none")]}, 12), audio)
        self.assertIsNone(worker.youtube_ticket(dict(video, url="https://invalid.org/videoplayback"), page))
        self.assertIsNone(worker.youtube_ticket(dict(video, url="https://r.googlevideo.com@localhost/videoplayback"), page))

        def download(filename, fmt):
            self.assertEqual(fmt["url"], video["url"])
            Path(filename).write_bytes(b"downloaded mp4")
            return True, True

        def decode(path, section=None):
            self.assertEqual(path.read_bytes(), b"downloaded mp4")
            return {"seconds": 12}

        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.chdir(tmp),
            patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info", return_value=info) as inspect,
            patch("yt_dlp.YoutubeDL.YoutubeDL.dl", side_effect=download) as dl,
            patch.object(worker, "speech_track", side_effect=decode),
        ):
            result = worker.run(page, "inspect")
            src = result["speech_source"]
            self.assertEqual(src["http_headers"], {"User-Agent": "player"})
            dl.assert_not_called()
            self.assertEqual(worker.run(page, "speech", speech_source=src), {"seconds": 12})
            inspect.assert_called_once()
            dl.assert_called_once()
            # A different page cannot use the saved download. Recheck duration first.
            inspect.return_value = dict(info, duration=301)
            with self.assertRaisesRegex(worker.MediaError, "long_audio"):
                worker.run(page, "speech", speech_source=dict(src, webpage_url="other"))
            dl.assert_called_once()
            self.assertNotIn("speech_source", worker.run(page, "inspect"))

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
            "https://vk.com/wall-33",
        ]:
            self.assertFalse(flow.find_link(bad))
        for private in ["127.0.0.1", "::ffff:192.168.1.1", "::1", "169.254.169.254", "10.0.0.10"]:
            with self.assertRaises(OSError):
                worker.public_connect("socket.connect", (None, (private, 443)))

    def test_share_formats(self):
        yt = "https://www.youtube.com/watch?v=BaW_jenozKc"
        reel = "https://www.instagram.com/reel/ABC123/"
        tiktok = "https://www.tiktok.com/share/video/123"
        vk = "https://vk.com/video-12_34"
        for raw, expected in (
            ("www.instagram.com/share/Abcd12345?igsh=test", "https://www.instagram.com/share/Abcd12345"),
            ("instagram.com/share/reel/Abc1/", "https://www.instagram.com/share/reel/Abc1"),
            ("m.instagram.com/name.a/reels/ABC123/?igsh=x", reel),
            ("instagr.am/reel/ABC123/embed/captioned/", reel),
            ("instagram.com/stories/my.name/1234/", "https://www.instagram.com/stories/my.name/1234/"),
            ("youtu.be/BaW_jenozKc?t=1", yt),
            ("m.youtube.com/live/BaW_jenozKc?feature=shared", yt),
            ("music.youtube.com/watch?list=x&v=BaW_jenozKc", yt),
            ("youtube-nocookie.com/embed/BaW_jenozKc", yt),
            ("www.youtube.com/attribution_link?u=%2Fwatch%3Fv%3DBaW_jenozKc", yt),
            ("youtube.com/clip/Abcd-123?si=2", "https://www.youtube.com/clip/Abcd-123"),
            ("m.tiktok.com/v/123.html", tiktok),
            ("www.tiktok.com/embed/v2/123", tiktok),
            ("www.tiktokv.com/share/video/123/", tiktok),
            ("tiktok.com/player/v1/123/", tiktok),
            ("vt.tiktok.com/Z123/?lang=en", "https://vt.tiktok.com/Z123/"),
            ("m.tiktok.com/t/Z123", "https://www.tiktok.com/t/Z123/"),
            ("vk.cc/abc12", "https://vk.cc/abc12"),
            ("vk.ru/wall-33_45", "https://vk.com/wall-33_45"),
            ("m.vkvideo.ru/video-12_34?share=true", vk),
            ("vk.com/feed?z=video-12_34%2Fclub1", vk),
            ("vk.ru/clips?w=clip-12_34", "https://vk.com/clip-12_34"),
            (
                "vkvideo.ru/video_ext.php?id=34&oid=-12&hash=ab1&hd=1",
                "https://vk.com/video_ext.php?oid=-12&id=34&hash=ab1",
            ),
        ):
            with self.subTest(raw=raw):
                url = flow.find_link("вот он → «" + raw + "»")
                self.assertEqual(links.canonical(url), expected)
                self.assertEqual(links.canonical(expected), expected)
        for url in (
            "https://youtube.com/redirect?q=https://example.com/abc",
            "https://instagram.com/share/reel/a/b",
            "https://vk.cc/a/b",
            "https://www.instagram.com/stories/highlights/123/",
            "https://instagram.com/reels/audio/123",
            "https://www.youtube.com/attribution_link?u=%2F%2Ftest.invalid%2Fwatch%3Fv%3DBaW_jenozKc",
        ):
            self.assertIsNone(flow.find_link(url))

    def test_short_resolver(self):
        url = "https://www.instagram.com/share/test"
        with patch.object(links, "_redirect", side_effect=["/share/reel/123/", "/person/reel/ABC/?igsh=x"]):
            self.assertEqual(links.resolve(url), "https://www.instagram.com/reel/ABC/")
        with patch.object(links, "_redirect", return_value="https://vkvideo.ru/clip-33_1"):
            self.assertEqual(links.resolve("https://vk.cc/abc"), "https://vk.com/clip-33_1")
        for bad in [
            url,
            "/login",
            "//localhost/reel/foo",
            "https://vk.cc/a",
            "https://www.instagram.com.evil/reel/abc",
        ]:
            with patch.object(links, "_redirect", return_value=bad) as redirect:
                with self.assertRaisesRegex(worker.MediaError, "short"):
                    links.resolve(url)
                redirect.assert_called_once()
        with (
            patch.object(links, "_redirect", return_value="/accounts/login/?next=/reel/abc"),
            self.assertRaisesRegex(worker.MediaError, "access"),
        ):
            links.resolve(url)

    def test_youtube_refusals(self):
        from yt_dlp.utils import DownloadError

        for reason, code in (
            ("Sign in to confirm you’re not a bot. Use --cookies", "yt_verify"),
            ("Private video. Sign in if you have access", "private"),
            ("Sign in to confirm your age", "access"),
            ("HTTP Error 429: Too Many Requests. Use cookies", "rate_limit"),
            ("HTTP Error 403: Forbidden", "forbidden"),
            ("Video unavailable", "missing"),
        ):
            with (
                self.subTest(reason=reason),
                patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info", side_effect=DownloadError(reason)),
                self.assertRaisesRegex(worker.MediaError, f"^{code}$"),
            ):
                worker.run(LINK, "inspect")

    def test_share_http_status(self):
        for status, code in ((401, "access"), (403, "forbidden"), (429, "rate_limit")):
            with self.subTest(status=status), patch.object(links, "HTTPSConnection") as conn:
                conn.return_value.getresponse.return_value.__enter__.return_value.status = status
                with self.assertRaisesRegex(worker.MediaError, f"^{code}$"):
                    links.resolve("https://www.instagram.com/share/test")

    def test_tiktok_expired_and_resolved(self):
        from yt_dlp.utils import DownloadError

        short = "https://vm.tiktok.com/Abcd/"
        direct = "https://www.tiktok.com/@a/video/123"
        with (
            patch(
                "yt_dlp.YoutubeDL.YoutubeDL.extract_info",
                side_effect=DownloadError("No suitable extractor found"),
            ),
            self.assertRaisesRegex(worker.MediaError, "short"),
        ):
            worker.run(short, "inspect")
        info = {
            "url": "x",
            "protocol": "https",
            "height": 360,
            "width": 640,
            "webpage_url": direct + "?lang=ru",
        }
        with patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info", return_value=info):
            self.assertEqual(worker.run(short, "inspect")["resolved_url"], direct)

    def test_clip_time_range(self):
        url = "https://www.youtube.com/clip/UgytZKpehg-hEMBSn3F4AaABCQ"
        info = {
            "url": "x",
            "protocol": "https",
            "height": 360,
            "width": 640,
            "duration": 300,
            "section_start": 2,
            "section_end": 8.5,
        }
        with patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info", return_value=info):
            self.assertEqual(worker.run(url, "inspect")["duration"], 7)
        with (
            patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info", return_value={"duration": 300}),
            self.assertRaisesRegex(worker.MediaError, "missing"),
        ):
            worker.run(url, "inspect")

    def test_single_video_wall(self):
        video = "https://vk.com/video-1_2"
        entries = [{"url": video}, {"url": "https://example.com/x.mp3"}]
        info = {"url": "x", "protocol": "https", "height": 360, "width": 640}
        with patch("yt_dlp.YoutubeDL.YoutubeDL.extract_info", side_effect=[{"entries": entries}, info]):
            self.assertEqual(worker.run("https://vk.com/wall-33_45", "inspect")["resolved_url"], video)
        with (
            patch(
                "yt_dlp.YoutubeDL.YoutubeDL.extract_info",
                return_value={"entries": entries + [{"url": "https://vk.com/video-1_3"}]},
            ),
            self.assertRaisesRegex(worker.MediaError, "playlist"),
        ):
            worker.run("https://vk.com/wall-33_45", "inspect")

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
        self.enterContext(patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": ""}))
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
        self.sent_video = {**UPLOAD, "file_id": "downloaded"}

        async def offline(api, method, **kwargs):
            self.calls.append(method)
            if method.__api_method__ == "getFile":
                return type("File", (), {"file_size": 1024, "file_path": "tg"})()
            if method.__api_method__ == "sendMessage":
                return Message.model_validate({**self.base, "text": method.text}, context={"bot": api})
            if method.__api_method__ == "sendVideo":
                return Message.model_validate({**self.base, "video": self.sent_video}, context={"bot": api})
            return True

        async def download(api, path, destination, **kwargs):
            Path(destination).write_bytes(b"telegram")

        async def fake(folder, item, kind, layout=None):
            self.folders.append(folder)
            if kind == "inspect":
                return self.meta
            if item.file_id:
                self.assertEqual((folder / "input.bin").read_bytes(), b"telegram")
            if kind == "speech":
                (folder / "speech.mp3").write_bytes(b"audio")
                return {"seconds": 5}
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

    async def test_share_button_to_download(self):
        direct = "https://www.instagram.com/reel/ABCDE/"
        self.meta["resolved_url"] = direct
        hidden = {
            "type": "text_link",
            "url": "https://www.instagram.com/share/Short123",
            "offset": 0,
            "length": 4,
        }
        self.sub.return_value = False
        await self.send("вот!", entities=[hidden])
        self.worker.assert_not_called()
        resume = self.actions()[-1]
        self.sub.return_value = True
        await self.send(click=resume)
        await self.send(click=self.actions("editMessageText")[0])
        self.assertEqual(self.worker.call_args.args[1].url, direct)
        self.record.assert_any_call(310, "download:ig")
        await self.send(LINK + " " + direct)
        self.assertEqual(self.last().text, flow.ERRORS["many"])

    async def test_forwarded_video_link(self):
        await self.send(LINK, forward_origin={"type": "user", "date": 123, "sender_user": self.user})
        self.assertTrue(self.actions("editMessageText")[0].endswith(":720"))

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
        self.assertEqual(len(actions), 6)
        self.assertTrue(actions[0].endswith(":bg.dark"))
        self.assertTrue(actions[1].endswith(":bg.light"))
        await self.send(click=actions[1])
        self.assertEqual(self.worker.call_count, 2)
        light = self.actions("editMessageReplyMarkup")
        self.assertTrue(all(action.endswith(".light") for action in light[2:]))
        self.assertTrue(
            self.last("editMessageReplyMarkup").reply_markup.inline_keyboard[0][1].text.startswith("✓")
        )
        await self.send(click=light[-1])
        self.assertEqual(self.worker.call_args.args[1].background, "light")
        self.assertEqual(self.worker.call_args.args[1].text, "подпись")
        self.assertIsNone(self.worker.call_args.args[1].url)
        self.assertEqual(self.worker.call_args.args[2:], ("720", "vertical"))
        self.record.assert_any_call(310, "download:meme")

    async def test_direct_and_document(self):
        await self.send(video=UPLOAD)
        note, edit = self.actions()
        await self.send(click=note)
        self.assertEqual(self.last("sendVideoNote").length, 480)
        self.record.assert_any_call(310, "download:tg")
        await self.send(click=edit)
        await self.send("а вот и текст 😂")
        await self.send(click=self.actions()[4])
        self.assertEqual(self.worker.call_args.args[1].background, "dark")
        self.assertEqual(self.worker.call_args.args[1].text, "а вот и текст 😂")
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

    async def test_use_sent_file_for_followups_but_preserve_other_qualities(self):
        await self.send(LINK)
        high, low, audio, note = self.actions("editMessageText")
        await self.send(click=high)
        ticket = flow.lookup(310, high.split(":")[1])
        self.assertEqual(ticket.delivered, {"720": "downloaded"})
        for action in (audio, note):
            await self.send(click=action)
            source = self.worker.call_args.args[1]
            self.assertIsNone(source.url)
            self.assertEqual(source.file_id, "downloaded")
        self.sent_video.update(file_id="other", file_size=flow.UPLOAD_LIMIT + 1)
        await self.send(click=low)
        self.assertEqual(self.worker.call_args.args[1].url, links.canonical(LINK))
        self.assertEqual(ticket.delivered, {"720": "downloaded"})
        with patch.object(Bot, "download_file", AsyncMock(side_effect=OSError)):
            await self.send(click=note)
        self.assertEqual(self.worker.call_args.args[1].url, links.canonical(LINK))

    async def test_provider_choice_and_reuse(self):
        self.enterContext(patch.dict(os.environ, {"ADMIN_ID": "310", "INTERAPI_KEY": "test"}))
        meta = dict(self.meta, tracks={"720": ("136", "140")})
        inspect = self.enterContext(patch.object(flow.interapi, "inspect", AsyncMock(return_value=meta)))
        await self.send(LINK)
        provider, standard = self.actions()
        self.assertTrue(provider.endswith(":provider"))
        self.assertTrue(standard.endswith(":standard"))
        inspect.assert_not_called()
        self.worker.assert_not_called()
        await self.send(click=provider)
        inspect.assert_awaited_once_with(310, links.canonical(LINK))
        high = self.actions("editMessageText")[0]
        self.worker.assert_not_called()
        await self.send(click=high)
        self.assertTrue(self.worker.call_args.args[1].use_provider)
        self.assertEqual(self.worker.call_args.args[1].tracks, meta["tracks"])
        await self.send(click=high)
        self.worker.assert_awaited_once()
        self.assertEqual(self.last("sendVideo").video, "downloaded")
        await self.send(LINK)
        self.assertEqual(self.actions()[0], high)
        await self.send("https://youtu.be/5obxGaqhXts")
        await self.send(click=self.actions()[1])
        self.assertFalse(self.worker.call_args.args[1].use_provider)
        inspect.assert_awaited_once()

    async def test_reuse_youtube_choices_only_for_same_session(self):
        self.meta["download_sources"] = {"720": [{"url": "test"}]}
        await self.send(LINK)
        high = self.actions("editMessageText")[0]
        ticket = flow.lookup(310, high.split(":")[1])
        self.assertIsNone(flow.recent_youtube_choices(311, LINK))
        await self.send(links.canonical(LINK))
        self.assertEqual(self.actions()[0], high)
        self.worker.assert_awaited_once()
        ticket.created -= flow.TTL + 1
        await self.send(LINK)
        self.assertEqual(self.worker.await_count, 2)

    async def test_repeat_link_offers_only_own_recent_video(self):
        await self.send(LINK)
        high = self.actions("editMessageText")[0]
        await self.send(click=high)
        self.worker.side_effect = worker.MediaError("yt_verify")
        await self.send(LINK)
        actions = self.actions("editMessageText")
        self.assertIn(high.rsplit(":", 1)[0] + ":edit720", actions)
        self.assertTrue(actions[-1].endswith(":retry"))
        ticket = flow.lookup(310, high.split(":")[1])
        ticket.uid = 311
        await self.send(LINK)
        self.assertEqual(len(self.actions("editMessageText")), 1)
        ticket.uid = 310
        ticket.created -= flow.TTL + 1
        await self.send(LINK)
        self.assertEqual(len(self.actions("editMessageText")), 1)

    async def test_caption_fallback(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(flow.speech, "DB", Path(tmp) / "quota.sqlite3"))
        self.enterContext(patch.object(flow.speech, "enabled", return_value=True))
        fetch = self.enterContext(patch.object(flow.youtube_text, "fetch", AsyncMock(return_value={
            "transcript": [{"start": 0.1, "duration": 3.5, "text": "уже готово"}]
        })))
        cloud = self.enterContext(patch.object(flow.speech, "request", AsyncMock(return_value={"response": "суть"})))
        self.worker.side_effect = worker.MediaError("yt_verify")
        await self.send(LINK)
        self.assertIn("FreeTranscriptAPI", self.last("editMessageText").text)
        captions, retry = self.actions("editMessageText")
        self.assertTrue(captions.endswith(":captions"))
        self.assertTrue(retry.endswith(":retry"))
        fetch.assert_not_called()
        self.sub.return_value = False
        await self.send(click=captions)
        fetch.assert_not_called()
        self.sub.return_value = True
        await self.send(click=captions)
        fetch.assert_awaited_once_with("BaW_jenozKc")
        self.assertIn("уже готово", self.last().text)
        self.assertEqual([x.split(":")[-1] for x in self.actions()], ["short", "notes", "txt", "srt"])
        short, notes, txt, srt = self.actions()
        await self.send(click=captions)
        await self.send(click=srt)
        self.assertEqual(self.last("sendDocument").document.filename, "transcript.srt")
        await self.send(click=txt)
        self.assertEqual(self.last("sendDocument").document.filename, "transcript.txt")
        cloud.assert_not_called()
        await self.send(click=short)
        await self.send(click=notes)
        self.assertEqual(self.last().text, "суть")
        self.assertEqual(cloud.await_count, 2)
        fetch.assert_awaited_once()
        self.worker.assert_awaited_once()

    async def test_no_caption_request_for_other_sites_or_private_video(self):
        self.enterContext(patch.object(flow.speech, "enabled", return_value=True))
        fetch = self.enterContext(patch.object(flow.youtube_text, "fetch", AsyncMock()))
        self.worker.side_effect = worker.MediaError("timeout")
        await self.send("https://www.instagram.com/reel/ABCDE/")
        retry, = self.actions("editMessageText")
        await self.send(click=retry.replace(":retry", ":captions"))
        self.worker.side_effect = worker.MediaError("private")
        await self.send(LINK)
        self.assertIsNone(self.last("editMessageText").reply_markup)
        fetch.assert_not_called()

    async def test_one_format_fails_and_no_subtitles(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(flow.speech, "DB", Path(tmp) / "quota.sqlite3"))
        self.enterContext(patch.object(flow.speech, "enabled", return_value=True))
        self.enterContext(patch.object(flow.youtube_text, "fetch", AsyncMock(return_value={"transcript": []})))
        self.worker.side_effect = [dict(self.meta, sizes={"360": 20, "audio": 5}), worker.MediaError("yt_verify")]
        await self.send(LINK)
        caption = self.actions("editMessageText")[0]
        self.assertTrue(caption.endswith(":captions"))
        await self.send(click=caption)
        self.assertIn("не нашёл", self.last("editMessageText").text)
        self.assertFalse(flow.lookup(310, caption.split(":")[1]).transcript)

    async def test_captions_after_speech_download_fails(self):
        self.enterContext(patch.object(flow.speech, "enabled", return_value=True))
        self.enterContext(patch.object(flow.speech, "consent", return_value=True))
        self.worker.side_effect = [self.meta, worker.MediaError("yt_verify")]
        await self.send(LINK)
        btn = self.actions("editMessageText")[-1]
        await self.send(click=btn)
        self.assertTrue(self.actions("editMessageText")[0].endswith(":captions"))

    async def test_youtube_challenge_retry(self):
        self.worker.side_effect = [worker.MediaError("yt_verify"), self.meta]
        await self.send(LINK)
        self.assertIn("YouTube", self.last("editMessageText").text)
        retry, = self.actions("editMessageText")
        self.assertTrue(retry.endswith(":retry"))
        ticket = flow.lookup(310, retry.split(":")[1])
        self.assertIsNone(flow.lookup(311, ticket.key))
        await self.send(click=retry)
        self.assertIn("сек.", self.last("answerCallbackQuery").text)
        self.worker.assert_awaited_once()
        ticket.retry_at = 0
        self.sub.return_value = False
        await self.send(click=retry)
        self.assertIn("check_sub", self.actions())
        self.worker.assert_awaited_once()
        self.sub.return_value = True
        await self.send(click=retry)
        self.assertEqual(self.worker.call_args.args[1].url, links.canonical(LINK))
        self.assertTrue(self.actions("editMessageText")[0].endswith(":720"))
        await self.send(click=retry)
        self.assertEqual(self.worker.await_count, 2)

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

    async def test_speech_guide_entry_points(self):
        self.enterContext(patch.object(bot, "SPEECH_READY", True))
        await self.send("/speech")
        self.assertEqual(self.last().text, flow.speech_ui.HELP)
        self.assertIn("Короче, чё там?", self.last().text)
        self.assertIn("Наложить субтитры", self.last().text)
        self.assertIn("5 минут", self.last().text)
        await self.send("/start make_speech")
        self.assertEqual(self.last().text, flow.speech_ui.HELP)
        self.sub.return_value = False
        await self.send("/start make_speech")
        self.assertIn("check_sub:speech", self.actions())
        self.assertNotIn("YouTube", self.last().text)
        self.sub.return_value = True
        await self.send(click="check_sub:speech")
        self.assertEqual(self.last().text, flow.speech_ui.HELP)
        self.assertEqual(self.last().reply_markup, bot.tools_kb)
        self.worker.assert_not_called()

    async def test_speech_flow(self):
        import speech

        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(speech, "DB", Path(tmp) / "quota.sqlite3"))
        self.enterContext(
            patch.dict(os.environ, {"CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_API_TOKEN": "test-key"})
        )
        response = {
            "text": "Встреча в пять.",
            "segments": [{"start": 0, "end": 1, "text": "Встреча в пять."}],
        }
        api = self.enterContext(patch.object(speech, "request", AsyncMock(return_value=response)))
        voice = {"file_id": "voice", "file_unique_id": "abc", "duration": 5}
        await self.send(voice=voice)
        self.assertIn("Cloudflare", self.last().text)
        self.assertNotIn("можешь делиться", self.last().text)
        self.assertIn("/privacy", self.last().text)
        _once, auto, skip = self.actions()
        api.assert_not_called()
        await self.send(click=skip)
        await self.send(click=auto)
        api.assert_not_called()
        await self.send(voice=voice)
        await self.send(click=self.actions()[0])
        self.assertFalse(speech.consent(310))
        self.assertIn("Встреча", self.last().text)
        self.record.assert_any_call(310, "speech:voice")
        short, notes, txt, srt = self.actions()
        await self.send(click=txt)
        self.assertEqual(self.last("sendDocument").document.data.decode(), response["text"])
        await self.send(click=srt)
        self.assertIn("-->", self.last("sendDocument").document.data.decode())
        api.return_value = {"response": "В пять."}
        await self.send(click=short)
        await self.send(click=short)
        self.assertEqual(api.await_count, 2)
        self.assertEqual(self.last().text, "В пять.")
        await self.send(click=notes)
        self.assertEqual(api.await_count, 3)
        api.return_value = response
        await self.send(video_note={**voice, "length": 480})
        await self.send(click=self.actions()[1])
        self.assertTrue(speech.consent(310))
        self.record.assert_any_call(310, "speech:circle")
        await self.send(audio=voice)
        self.record.assert_any_call(310, "speech:audio")
        await self.send(document={**voice, "mime_type": "audio/ogg"})
        self.assertIn("Встреча", self.last().text)
        await self.send(video=UPLOAD)
        btn = self.actions()[-1]
        await self.send(click=btn)
        self.record.assert_any_call(310, "speech:video")
        await self.send(click=self.actions()[-1])
        self.assertEqual(len(self.actions()), 3)
        await self.send(click=self.actions()[0])
        self.record.assert_any_call(310, "speech:burn")
        await self.send(LINK)
        btn = self.actions("editMessageText")[-1]
        self.assertTrue(btn.endswith(":speech"))
        await self.send(click=self.actions("editMessageText")[0])
        await self.send(click=btn)
        self.assertIsNone(self.worker.call_args.args[1].url)
        self.assertEqual(self.worker.call_args.args[1].file_id, "downloaded")
        self.record.assert_any_call(310, "speech:link")
        await self.send(click=self.actions()[-1])
        await self.send(click=self.actions()[0])
        self.assertIsNone(self.worker.call_args.args[1].url)
        self.assertEqual(self.worker.call_args.args[1].file_id, "downloaded")
        before = api.await_count
        await self.send(voice={**voice, "duration": 301})
        self.assertIn("5 минут", self.last().text)
        await self.send(audio={**voice, "file_size": flow.UPLOAD_LIMIT + 10})
        self.assertIn("20 МБ", self.last().text)
        self.sub.return_value = False
        await self.send(voice=voice)
        self.assertIn("check_sub", self.actions())
        await self.send("/privacy")
        self.assertIn("20 минут", self.last().text)
        self.assertNotIn("можешь делиться", self.last().text)
        await self.send(click=self.actions()[0])
        self.assertFalse(speech.consent(310))
        self.assertEqual(api.await_count,before)


class VideoCaption(unittest.TestCase):
    def test_contrast_and_emoji(self):
        for theme, bg, ink in [
            ("dark", (0, 0, 0, 175), (255, 255, 255, 255)),
            ("light", (255, 255, 255, 202), (0, 0, 0, 255)),
        ]:
            with self.subTest(theme=theme):
                card = caption._caption("Тест 👨‍💻🔥", 560, 280, theme)
                pixels = set(card.getdata())
                self.assertIn(bg, pixels)
                self.assertIn(ink, pixels)
                self.assertTrue(any(r - b > 90 and a > 200 for r, _, b, a in pixels))

    def test_breaks_and_scaling(self):
        short = caption._caption("ДА", 560, 280, "dark")
        two = caption._caption("ДА\nДА", 560, 280, "dark")
        self.assertGreater(two.height, short.height)
        for text in ["Ш" * 160, "😂" * 160, "я\n" * 79, "ну да, конечно. " * 10]:
            with self.subTest(text=text[:5]):
                card = caption._caption(text, 560, 280, "light")
                self.assertLessEqual(card.width, 560)
                self.assertLessEqual(card.height, 280)
                self.assertIsNotNone(card.getbbox())

    def test_safe_area(self):
        for w, h in [(1920, 1080), (1080, 1920), (720, 720), (1920, 480)]:
            for layout in caption.LAYOUTS:
                with (
                    self.subTest(w=w, h=h, layout=layout),
                    patch.object(Image.Image, "save", autospec=True) as save,
                ):
                    filters = caption.title_layer(w, h, layout, ("на минутку 😎 " * 15)[:160])
                    image = save.call_args.args[0]
                    left, top, right, bottom = image.getbbox()
                    self.assertGreaterEqual(top, round(image.height * 0.16))
                    self.assertGreaterEqual(left, round(image.width * 0.06))
                    self.assertLessEqual(
                        right, round(image.width * (0.84 if image.height > image.width else 0.94))
                    )
                    self.assertLessEqual(
                        bottom, round(image.height * (0.73 if image.height > image.width else 0.81))
                    )
                    if layout in ("bands", "vertical"):
                        y = int(filters.split("overlay=(W-w)/2:")[1].split("[base]")[0])
                        self.assertGreater(y, bottom)
                        self.assertLess(y - bottom, image.height * 0.04)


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
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440",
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
            item = flow.Session(1, None, "file_id", text="Вот это да 🔥", background="light")
            with patch.dict(os.environ, PATH=str(path)):
                await flow.worker(path, item, "audio")
                self.assertGreater((path / "result.m4a").stat().st_size, 0)
                await flow.worker(path, item, "speech")
                self.assertGreater((path / "speech.mp3").stat().st_size, 0)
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
                    if layout:
                        with Image.open(path / "caption.png") as layer:
                            self.assertIn((255, 255, 255, 202), set(layer.getdata()))
                    (path / "result.mp4").unlink()
