"""Cloudflare contract, quota, and real isolated audio preparation. No credentials required."""

import asyncio
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import imageio_ffmpeg

import speech
import video_flow as flow

ENV = {"CLOUDFLARE_ACCOUNT_ID": "a" * 32, "CLOUDFLARE_API_TOKEN": "test-only"}
TRANSCRIPT = {
    "text": "Встречаемся в пять.",
    "segments": [{"start": 0.012, "end": 1.35, "text": " Встречаемся в пять. "}],
}


class Contract(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(speech, "DB", Path(tmp) / "quota.sqlite3"))
        self.enterContext(patch.dict(os.environ, ENV))

    def test_persistent_limits(self):
        self.assertFalse(speech.consent(3))
        speech.consent(3, True)
        self.assertTrue(speech.consent(3))
        self.assertFalse(speech.consent(4))
        speech.consent(3, False)
        self.assertFalse(speech.consent(3))
        speech.reserve(3, 240, 300)
        speech.reserve(3, 240, 300)
        with self.assertRaisesRegex(speech.SpeechError, "10 минут"):
            speech.reserve(3, 1, 1)
        speech.reserve(4, speech.DAILY_UNITS - 480, 1)
        with self.assertRaisesRegex(speech.SpeechError, "на сегодня закончились"):
            speech.reserve(5, 1, 1)

    async def test_real_request_contract(self):
        with patch("aiohttp.ClientSession") as client:
            post = client.return_value.__aenter__.return_value.post = MagicMock()
            reply = post.return_value.__aenter__.return_value
            reply.status = 200
            reply.json = AsyncMock(return_value={"result": TRANSCRIPT, "success": True})
            text, srt = await speech.transcribe(3, b"abc", 11)
            self.assertIn("в пять", text)
            self.assertIn("00:00:00,012 --> 00:00:01,350", srt)
            self.assertTrue(post.call_args.args[0].endswith(speech.WHISPER))
            self.assertEqual(post.call_args.kwargs["json"]["audio"], "YWJj")
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
            reply.json.return_value = {
                "success": True,
                "result": {"response": "<think>private</think>Позже."},
            }
            self.assertEqual(await speech.summarize(3, text), "Позже.")
            self.assertTrue(post.call_args.args[0].endswith(speech.GPT))
            self.assertEqual(post.call_args.kwargs["json"]["messages"][1]["content"], text)
            reply.status = 429
            with self.assertRaisesRegex(speech.SpeechError, "ограничил"):
                await speech.transcribe(3, b"abc", 3)
            reply.status = 403
            with self.assertRaisesRegex(speech.SpeechError, "403"):
                await speech.transcribe(3, b"abc", 3)
        self.assertNotIn(text.encode(), speech.DB.read_bytes())

    async def test_silence_and_invalid_duration(self):
        with patch.object(speech, "request", AsyncMock(return_value={"text": ""})) as api:
            with self.assertRaisesRegex(speech.SpeechError, "5 минут"):
                await speech.transcribe(7, b"abc", 301)
            api.assert_not_called()
            with self.assertRaisesRegex(speech.SpeechError, "не разобрал"):
                await speech.transcribe(7, b"abc", 3)

    async def test_isolated_worker(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        item = flow.Session(7, None, "sample")

        def generate(length):
            subprocess.run(
                [
                    imageio_ffmpeg.get_ffmpeg_exe(),
                    "-v",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=330:sample_rate=16000",
                    "-t",
                    str(length),
                    "-c:a",
                    "libopus",
                    "-f",
                    "ogg",
                    str(folder / "input.bin"),
                ],
                check=True,
            )

        for length in (4, 300, 303):
            await asyncio.to_thread(generate, length)
            if length > 300:
                with self.assertRaisesRegex(flow.MediaError, "long_audio"):
                    await flow.worker(folder, item, "speech")
            else:
                self.assertEqual((await flow.worker(folder, item, "speech"))["seconds"], length)
                self.assertTrue(0 < (folder / "speech.mp3").stat().st_size < 1_300_000)
        (folder / "input.bin").write_bytes(b"bad")
        with self.assertRaisesRegex(flow.MediaError, "no_audio"):
            await flow.worker(folder, item, "speech")

    async def test_video_subtitles(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        item = flow.Session(7, None, "vid", source="video", srt=speech.subtitles(TRANSCRIPT, 2))
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        await asyncio.to_thread(
            subprocess.run,
            [
                exe,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=360x640:d=2",
                "-c:v",
                "libx264",
                "-f",
                "mp4",
                str(folder / "input.bin"),
            ],
            check=True,
        )
        for style in ["white", "yellow", "box"]:
            item.sub_style = style
            with self.subTest(style=style):
                await flow.worker(folder, item, "0")
                path = folder / "result.mp4"
                for at, active in [(0.7, True), (1.8, False)]:
                    frame = await asyncio.to_thread(
                        subprocess.check_output,
                        [
                            exe,
                            "-loglevel",
                            "error",
                            "-ss",
                            str(at),
                            "-i",
                            str(path),
                            "-frames:v",
                            "1",
                            "-pix_fmt",
                            "gray",
                            "-f",
                            "rawvideo",
                            "-",
                        ],
                    )
                    self.assertEqual(len(frame), 360 * 640)
                    self.assertEqual(max(frame) > 160, active)
                path.unlink()

    async def test_install_check_only_once(self):
        with patch.object(
            speech, "request", AsyncMock(side_effect=[{"text": ""}, {"response": "OK"}])
        ) as api:
            await speech.check_installation()
            await speech.check_installation()
            self.assertEqual(api.await_count, 2)
