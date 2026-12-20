"""Offline provider contracts and a real mux using locally generated media."""

import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from aiohttp import web
from aiohttp.test_utils import TestServer
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import imageio_ffmpeg

import interapi as fs
import video_flow as flow
import video_worker as worker

CODE = "BaW_jenozKc"
URL = "https://www.youtube.com/watch?v=" + CODE
ENV = {
    "INTERAPI_KEY": "test-key",
    "ADMIN_ID": "310",
    "INTERAPI_PUBLIC": "",
    "INTERAPI_BUDGET": "1000",
}


class Provider(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(fs, "DB", self.temp / "budget.sqlite3"))
        self.enterContext(patch.dict(os.environ, ENV))

    async def test_config_and_accounting(self):
        self.assertTrue(fs.enabled(310))
        self.assertFalse(fs.enabled(311))
        with patch("aiohttp.ClientSession") as client:
            for uid, url in [(311, URL), (310, "https://www.instagram.com/reel/123/")]:
                with self.assertRaises(worker.MediaError):
                    await fs.inspect(uid, url)
            client.assert_not_called()
        self.assertFalse(fs.DB.exists())
        with patch.dict(os.environ, {"INTERAPI_BUDGET": "17"}):
            fs.reserve(2)
            fs.reserve(15)
            with self.assertRaisesRegex(worker.MediaError, "provider_limit"):
                fs.reserve(2)
        for _ in range(28):
            fs.reserve(2)
        with self.assertRaisesRegex(worker.MediaError, "rate_limit"):
            fs.reserve(2)

    @staticmethod
    def reply(data=b"", status=200):
        ctx = MagicMock()
        response = ctx.__aenter__.return_value
        response.status = status
        response.content_length = len(data)
        response.content_type = "application/octet-stream"
        chunks = MagicMock()
        chunks.__aiter__.return_value = [data]
        response.content.iter_chunked = MagicMock(return_value=chunks)
        return ctx

    def requests(self, *responses):
        session = self.enterContext(patch("aiohttp.ClientSession"))
        get = MagicMock(side_effect=responses)
        session.return_value.__aenter__.return_value.get = get
        return get

    def metadata(self):
        return {
            "status": "success",
            "title": "test",
            "duration_sec": 70,
            "media": [
                {
                    "type": "video",
                    "format_id": "136",
                    "height": 720,
                    "ext": "mp4",
                    "bitrate": 1500000,
                },
                {
                    "type": "video",
                    "format_id": "137",
                    "height": 1080,
                    "ext": "mp4",
                    "bitrate": 9000000,
                },
                {"type": "audio", "format_id": "140", "ext": "m4a", "bitrate": 128000},
                {"type": "video", "format_id": "18", "height": 360, "ext": "mp4"},
            ],
        }

    async def test_http(self):
        data = self.metadata()
        get = self.requests(
            self.reply(json.dumps(data).encode()), self.reply(b"combined")
        )
        info = await fs.inspect(310, URL)
        self.assertEqual(info["tracks"]["360"], ("18", None))
        self.assertEqual(info["tracks"]["720"], ("136", "140"))
        self.assertNotIn("1080", info["sizes"])
        self.assertEqual(info["tracks"]["audio"], (None, "140"))
        item = flow.Session(310, URL, use_provider=True, tracks=info["tracks"])
        await fs.download(item, "360", self.temp)
        self.assertEqual((self.temp / "input.bin").read_bytes(), b"combined")
        self.assertEqual(get.call_args_list[0].args, (fs.API,))
        self.assertEqual(get.call_args_list[1].args, (fs.API + "/file",))
        self.assertEqual(get.call_args_list[1].kwargs["params"]["mode"], "file")
        self.assertNotIn("mode", get.call_args_list[0].kwargs["params"])
        for call in get.call_args_list:
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["headers"], {"X-API-Key": "test-key"})
            self.assertEqual(call.kwargs["params"]["url"], URL)
        for key in ["is_private", "is_age_restricted", "has_drm", "is_live"]:
            with self.assertRaises(worker.MediaError):
                fs.formats(dict(data, **{key: True}))

    async def test_errors(self):
        large = self.reply()
        large.__aenter__.return_value.content_length = worker.LIMIT + 1
        self.requests(self.reply(status=401), self.reply(status=302), large)
        item = flow.Session(310, URL, tracks={"audio": (None, "140")})
        for failure in ["provider_auth", "provider_redirect", "large"]:
            with self.assertRaisesRegex(worker.MediaError, failure):
                await fs.download(item, "audio", self.temp)
        self.assertFalse((self.temp / "input.bin").exists())

    async def test_file_mode_over_http(self):
        requests = []
        async def file(request):
            requests.append((dict(request.query), request.headers.get("X-API-Key")))
            if request.query.get("mode") != "file":
                raise web.HTTPFound("/cdn")
            return web.Response(body=b"media")

        app = web.Application()
        app.router.add_get("/youtube/file", file)
        async with TestServer(app) as server:
            with patch.object(fs, "API", str(server.make_url("/youtube"))):
                item = flow.Session(310, URL, tracks=fs.formats(self.metadata())["tracks"])
                for kind in ("720", "audio", "speech", "note"):
                    folder = self.temp / kind
                    folder.mkdir()
                    await fs.download(item, kind, folder)
                    self.assertEqual((folder / "input.bin").read_bytes(), b"media")
        self.assertEqual([q["kind"] for q, _ in requests], ["video", "audio", "audio", "audio", "video"])
        for query, key in requests:
            self.assertEqual(key, "test-key")
            self.assertEqual(set(query), {"url", "kind", "mode", "format_id"})
            self.assertEqual(query["mode"], "file")

    async def test_redirect_is_never_followed_or_logged_with_key(self):
        get = self.requests(self.reply(status=302))
        item = flow.Session(310, URL, tracks={"360": ("18", None)})
        with self.assertLogs("interapi") as logs, self.assertRaisesRegex(worker.MediaError, "provider_redirect"):
            await fs.download(item, "360", self.temp)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        get.assert_called_once()
        self.assertIn("video HTTP 302", logs.output[0])
        self.assertNotIn("test-key", str(logs.output))
        self.assertNotIn(CODE, str(logs.output))

    async def test_host_test_runs_once(self):
        async def fake_worker(folder, item, quality):
            (folder / "result.mp4").write_bytes(b"finished")

        with (
            patch.dict(os.environ, {"INTERAPI_TEST_VIDEO": CODE}),
            patch.object(
                fs, "inspect", AsyncMock(return_value=fs.formats(self.metadata()))
            ) as inspect,
            patch.object(flow, "worker", side_effect=fake_worker),
            self.assertLogs("video_flow") as logs,
        ):
            await flow.check_provider()
            await flow.check_provider()
        inspect.assert_awaited_once_with(310, URL)
        self.assertIn("MP4 OK", logs.output[0])
        self.assertNotIn(CODE, logs.output[0])

    async def test_download_and_mux(self):
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        video, audio = self.temp / "v.mp4", self.temp / "a.m4a"
        await asyncio.to_thread(
            subprocess.run,
            [
                exe,
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=s=320x180:d=1",
                "-c:v",
                "libx264",
                str(video),
            ],
            check=True,
        )
        await asyncio.to_thread(
            subprocess.run,
            [
                exe,
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=duration=1",
                "-c:a",
                "aac",
                str(audio),
            ],
            check=True,
        )
        get = self.requests(
            self.reply(video.read_bytes()), self.reply(audio.read_bytes())
        )
        item = flow.Session(310, URL, use_provider=True, tracks={"720": ("136", "140")})
        await flow.worker(self.temp, item, "720")
        self.assertEqual(
            [x.kwargs["params"]["format_id"] for x in get.call_args_list],
            ["136", "140"],
        )
        await asyncio.to_thread(
            subprocess.run,
            [
                exe,
                "-v",
                "error",
                "-i",
                str(self.temp / "result.mp4"),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-f",
                "null",
                "-",
            ],
            check=True,
        )
        empty = self.temp / "silent"
        empty.mkdir()
        self.requests(self.reply(video.read_bytes()))
        item.tracks = {"360": ("18", None)}
        with self.assertRaisesRegex(worker.MediaError, "convert"):
            await flow.worker(empty, item, "360")
