"""One isolated lookup or download. No Telegram credentials, cookies or shared media files."""

import ipaddress
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SITES = {"yt": "YouTube", "ig": "Instagram", "tt": "TikTok", "vk": "ВКонтакте"}
LIMIT = 49_000_000  # leave room below the hosted Bot API limit
SOURCE_LIMIT = 90_000_000


class MediaError(Exception):
    pass


def platform(url):
    """Only specific public video routes. Never pass arbitrary input to the generic extractor."""
    if not url or len(url) > 2048 or re.search(r"[\s\\\x00-\x1f]", url):
        return None
    try:
        u = urlsplit(url)
        host = u.hostname
    except ValueError:
        return None
    if u.scheme not in ("https", "http") or not host or u.netloc.lower() != host:
        return None
    path = u.path.rstrip("/")
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        if path == "/watch" and re.fullmatch(r"[\w-]{11}", parse_qs(u.query).get("v", [""])[0], re.ASCII):
            return "yt"
        if re.fullmatch(r"/(?:shorts|embed|live)/[\w-]{11}", path, re.ASCII):
            return "yt"
    if host in ("youtu.be", "www.youtu.be") and re.fullmatch(r"/[\w-]{11}", path, re.ASCII):
        return "yt"
    if host in ("instagram.com", "www.instagram.com", "m.instagram.com") and re.fullmatch(
        r"/(?:[\w.]+/)?(?:reel|reels|p|tv)/[\w-]+", path
    ):
        return "ig"
    if host in ("vm.tiktok.com", "vt.tiktok.com") and re.fullmatch(r"/[\w-]+", path):
        return "tt"
    if host in ("tiktok.com", "www.tiktok.com", "m.tiktok.com") and re.fullmatch(
        r"/(?:@[^/]+/video/\d+|t/[\w-]+|v/\d+\.html)", path
    ):
        return "tt"
    if host in (
        "vk.com",
        "m.vk.com",
        "www.vk.com",
        "vk.ru",
        "vkvideo.ru",
        "www.vkvideo.ru",
        "m.vkvideo.ru",
    ) and (
        re.fullmatch(r"/(?:video|clip)-?\d+_\d+", path)
        or re.match(r"^(?:video|clip)-?\d+_\d+(?:/|$)", parse_qs(u.query).get("z", [""])[0])
    ):
        return "vk"
    return None


def canonical(url):
    site = platform(url)
    if not site:
        raise MediaError("link")
    u = urlsplit(url)
    if site == "vk":
        item = parse_qs(u.query).get("z", [""])[0].split("/")[0]
        if not re.fullmatch(r"(?:video|clip)-?\d+_\d+", item):
            item = u.path.strip("/")
        return "https://vk.com/" + item
    if site == "yt":
        vid = (
            parse_qs(u.query)["v"][0] if u.path.rstrip("/") == "/watch" else u.path.rstrip("/").split("/")[-1]
        )
        return "https://www.youtube.com/watch?v=" + vid
    if site == "ig":
        # The mobile app also shares /username/reel/<shortcode> URLs.
        route, code = u.path.strip("/").split("/")[-2:]
        return f"https://www.instagram.com/{'reel' if route == 'reels' else route}/{code}/"
    host = u.hostname if u.hostname in ("vm.tiktok.com", "vt.tiktok.com") else "www.tiktok.com"
    return u._replace(scheme="https", netloc=host, query="", fragment="").geturl()


def public_connect(event, args):
    # Check the resolved peer at connect time, including redirects and CDN subrequests.
    if (
        event == "subprocess.Popen"
        and "ffmpeg" in Path(args[0]).name.lower()
        and "-i" in args[1]
        and "-protocol_whitelist" not in args[1]
    ):
        raise OSError("external downloader disabled")
    if event != "socket.connect":
        return
    address = args[1]
    if not isinstance(address, tuple):
        raise OSError("non-IP connection")
    try:
        ip = ipaddress.ip_address(address[0])
    except ValueError:
        raise OSError("unresolved address") from None
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if not ip.is_global or ip.is_multicast or ip.is_reserved or address[1] not in (80, 443):
        raise OSError("non-public endpoint")


def size(f, duration):
    return int(f.get("filesize") or f.get("filesize_approx") or (f.get("tbr") or 0) * duration * 125)


def avc(f):
    return (f.get("vcodec") or "").startswith(("avc", "h264"))


def options(info):
    """Public labels map to exact source streams, including their audio cost."""
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        raise MediaError("live")
    if info.get("_type") in ("playlist", "multi_video"):
        raise MediaError("playlist")
    duration = max(0, math.ceil(info.get("duration") or 0))
    formats = [
        f
        for f in info.get("formats") or [info]
        if f.get("protocol") in ("https", "http", "m3u8_native") and f.get("url") and not f.get("has_drm")
    ]
    audio = [f for f in formats if f.get("vcodec") == "none" and f.get("acodec") != "none"]
    audio.sort(key=lambda f: (f.get("ext") == "m4a", f.get("abr") or 0), reverse=True)
    videos = {}
    for f in formats:
        if f.get("vcodec") == "none":
            continue
        w, h = f.get("width"), f.get("height")
        q = int(min(w, h) if w and h else h or w or 0)
        if q > 1080:
            continue
        extra = audio[:1] if f.get("acodec") == "none" else []
        streams = [f, *extra]
        total = sum(size(s, duration) for s in streams)
        if total > LIMIT:
            continue
        rank = (
            f.get("acodec") != "none" or bool(extra),
            avc(f),
            f.get("ext") == "mp4",
            not extra,
            f.get("tbr") or 0,
        )
        if q not in videos or rank > videos[q][0]:
            videos[q] = (rank, streams, total)
    if 0 in videos and len(videos) > 1:
        del videos[0]
    choices = {str(q): streams for q, (_, streams, _) in sorted(videos.items(), reverse=True)}
    if not choices and not any(f.get("vcodec") != "none" for f in formats):
        raise MediaError("missing")
    sound = audio or sorted(
        (f for f in formats if f.get("acodec") != "none"), key=lambda f: size(f, duration) or SOURCE_LIMIT
    )
    if sound and size(sound[0], duration) <= SOURCE_LIMIT and duration * 16000 <= LIMIT:
        choices["audio"] = [sound[0]]
    if videos:
        choices["note"] = videos[min(videos, key=lambda q: abs(q - 480))][1]
    if not choices:
        raise MediaError("large")
    return choices, duration


def convert(paths, kind, copy_video=False, title=None):
    import imageio_ffmpeg

    exe = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
    output = Path("result.m4a" if kind == "audio" else "result.mp4")
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-filter_threads", "1"]
    for path in paths:
        cmd += [
            "-protocol_whitelist",
            "file,pipe",
            "-format_whitelist",
            "mov,matroska,webm,mpegts,mp3,aac,ogg,flv",
            "-max_pixels",
            "16777216",
            "-threads",
            "1",
            "-i",
            str(path),
        ]
    if kind == "audio":
        cmd += ["-vn", "-map", "0:a:0"]
    else:
        if title:
            from video_caption import title_layer

            if not title.get("width") or not title.get("height"):
                # Respect display rotation in Telegram files that have no dimensions.
                probe = subprocess.run(
                    cmd + ["-map", "0:v:0", "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                    capture_output=True,
                    check=False,
                )
                if probe.returncode or not probe.stdout.startswith(b"\x89PNG"):
                    raise MediaError("convert")
                title["width"] = int.from_bytes(probe.stdout[16:20], "big")
                title["height"] = int.from_bytes(probe.stdout[20:24], "big")
            filters = title_layer(**title).replace("[title]", f"[{len(paths)}:v]")
            cmd += [
                "-i",
                "caption.png",
                "-filter_complex_threads",
                "1",
                "-filter_complex",
                filters,
                "-map",
                "[video]",
            ]
        else:
            cmd += ["-map", "0:v:0"]
        cmd += ["-map", f"{len(paths) - 1}:a:0?"]
        if kind == "note":
            cmd += ["-t", "60", "-vf", r"crop=min(iw\,ih):min(iw\,ih),scale=480:480,setsar=1,fps=30"]
        if copy_video and not title and kind != "note":
            cmd += ["-c:v", "copy"]
        else:
            if kind != "note" and not title:
                cmd += ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
            cmd += [
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-pix_fmt",
                "yuv420p",
                "-preset",
                "veryfast",
                "-crf",
                "24",
            ]
    cmd += [
        "-map_metadata",
        "-1",
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(output),
    ]
    if subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        raise MediaError("large" if output.exists() and output.stat().st_size >= LIMIT else "convert")
    if not output.is_file() or not output.stat().st_size:
        raise MediaError("convert")
    if output.stat().st_size > LIMIT:
        raise MediaError("large")


def run(url, kind, layout=None, text=None):
    if url is None:
        if not layout and kind != "note":
            raise MediaError("link")
        title = {"layout": layout, "text": text} if layout else None
        convert([Path("input.bin")], kind, title=title)
        return {"ok": True}
    from yt_dlp import YoutubeDL
    from yt_dlp.downloader import get_suitable_downloader
    from yt_dlp.downloader.hls import HlsFD
    from yt_dlp.downloader.http import HttpFD
    from yt_dlp.utils import DownloadError

    url = canonical(url)

    def progress(status):
        if (status.get("downloaded_bytes") or 0) > SOURCE_LIMIT:
            raise MediaError("large")

    params = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "cachedir": False,
        "proxy": "",
        "socket_timeout": 10,
        "retries": 1,
        "fragment_retries": 1,
        "extractor_retries": 1,
        "skip_unavailable_fragments": False,
        "noplaylist": True,
        "playlistend": 1,
        "max_filesize": SOURCE_LIMIT,
        "progress_hooks": [progress],
        "fixup": "never",
        "hls_prefer_native": True,
        "outtmpl": "stream-%(autonumber)s.bin",
        "format": "best/bestvideo",
        "allowed_extractors": ["youtube", "instagram", "tiktok", "vm[.]tiktok", "vk"],
    }
    try:
        with YoutubeDL(params) as ydl:
            info = ydl.extract_info(url, download=False)
            choices, duration = options(info)
            if kind == "inspect":
                return {
                    "title": " ".join((info.get("title") or "Видео").split())[:110],
                    "duration": duration,
                    "sizes": {k: sum(size(f, duration) for f in fs) for k, fs in choices.items()},
                }
            if kind not in choices:
                raise MediaError("changed")
            streams = choices[kind]
            paths = []
            for i, f in enumerate(streams):
                path = Path(f"in{i}.bin")
                # Download exactly one selected stream, with no external downloader or URL fed to FFmpeg.
                if get_suitable_downloader(f, params) not in (HttpFD, HlsFD):
                    raise MediaError("missing")
                # Do not inherit the selected default video's fragments for a separate audio track.
                stream = {
                    k: info[k]
                    for k in (
                        "id",
                        "title",
                        "extractor",
                        "extractor_key",
                        "duration",
                        "webpage_url",
                        "http_headers",
                    )
                    if k in info
                }
                ok, _ = ydl.dl(str(path), {**stream, **f})
                if not ok or not path.is_file():
                    raise MediaError("missing")
                paths.append(path)
            f = streams[0]
            title = (
                {"width": f.get("width"), "height": f.get("height"), "layout": layout, "text": text}
                if layout
                else None
            )
            convert(paths, kind, avc(f), title)
            return {"ok": True}
    except DownloadError as exc:
        cause = str(exc).lower()
        if any(s in cause for s in ("login", "log in", "sign in", "private", "cookies", "not a bot")):
            raise MediaError("access") from None
        raise MediaError("missing") from None


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_FSIZE, (SOURCE_LIMIT, SOURCE_LIMIT))
    sys.addaudithook(public_connect)
    try:
        result = run(**json.load(sys.stdin))
    except MediaError as err:
        result = {"error": str(err)}
    except Exception as err:  # noqa: BLE001 - send only a safe diagnostic to the bot
        result = {"error": "failed", "reason": type(err).__name__}
    print(json.dumps(result))
