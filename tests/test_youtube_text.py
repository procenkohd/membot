import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import speech
import youtube_text as yt


class Captions(unittest.IsolatedAsyncioTestCase):
    URL = "https://www.youtube.com/watch?v=5obxGaqhXts"

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(speech, "DB", Path(folder) / "quota.db"))

    def test_parse(self):
        text, srt, seconds = yt.parse({"transcript": [
            {"start": 0.199, "duration": 4.761, "text": "ты &amp; я"},
            {"start": 1.839, "duration": 5.641, "text": "в кино"},
        ]})
        self.assertEqual(seconds, 8)
        self.assertEqual(text, "ты & я в кино")
        self.assertIn("00:00:00,199 --> 00:00:01,839", srt)
        self.assertIn("00:00:01,839 --> 00:00:07,480", srt)
        for data in ([{}], [], None, [{"start": 0, "duration": float("nan"), "text": "x"}]):
            with self.assertRaises(speech.SpeechError):
                yt.parse({"transcript": data})
        with self.assertRaisesRegex(speech.SpeechError, "5 минут"):
            yt.parse({"transcript": [{"start": 299, "duration": 2, "text": "долго"}]})

    async def test_http_and_budget(self):
        with patch("aiohttp.ClientSession") as client:
            get = client.return_value.__aenter__.return_value.get = MagicMock()
            reply = get.return_value.__aenter__.return_value
            reply.status = 200
            chunks = MagicMock()
            chunks.__aiter__.return_value = [b'{"transcript":[', b'{"start":0,"duration":2,"text":"hi"}]}']
            reply.content.iter_chunked = MagicMock(return_value=chunks)
            self.assertEqual((await yt.read(5, self.URL))[0], "hi")
            get.assert_called_once_with(yt.ENDPOINT, params={"video_url": "5obxGaqhXts", "lang": "ru"},
                                        allow_redirects=False)
            for status, msg in [(404, "не нашёл"), (429, "лимит"), (502, "занят")]:
                reply.status = status
                with self.assertRaisesRegex(speech.SpeechError, msg):
                    await yt.read(5, self.URL)
            with closing(sqlite3.connect(speech.DB)) as db:
                self.assertEqual(db.execute("SELECT seconds,calls,units FROM budget").fetchone(), (2, 4, 0))

    async def test_no_request(self):
        with patch.object(yt, "fetch", AsyncMock()) as fetch:
            for url in (None, "https://www.youtube.com/clip/ABCDE", self.URL + "&si=abc"):
                with self.assertRaises(speech.SpeechError):
                    await yt.read(5, url)
            speech.reserve(5, 0, 600)
            with self.assertRaisesRegex(speech.SpeechError, "10 минут"):
                await yt.read(5, self.URL)
            fetch.assert_not_called()
