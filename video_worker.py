"""One isolated lookup or download. No Telegram credentials, cookies or shared media files."""

import ipaddress
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from video_links import MediaError, canonical, platform, resolve

SITES = {"yt": "YouTube", "ig": "Instagram", "tt": "TikTok", "vk": "ВКонтакте"}
LIMIT = 49_000_000  # leave room below the hosted Bot API limit
SOURCE_LIMIT = 90_000_000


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


def youtube_speech_source(info, duration):
    """Prefer a small video with sound. Don't fetch silent video for split formats."""
    candidates = []
    for f in info.get("formats") or [info]:
        if not f.get("url") or f.get("has_drm") or f.get("acodec") in (None, "none"):
            continue
        if f.get("protocol") not in ("https", "m3u8_native"):
            continue
        audio_only = f.get("vcodec") == "none"
        limit = SOURCE_LIMIT if audio_only else LIMIT
        total = size(f, duration)
        if total > limit or (not audio_only and (f.get("height") or 0) > 1080):
            continue
        candidates.append(((audio_only, f["protocol"] != "https", total or limit, f.get("height") or 0), f))
    return min(candidates, key=lambda pair: pair[0])[1] if candidates else None


def youtube_ticket(source, page):
    """Only keep the short-lived HTTPS media URL and ordinary playback headers in RAM."""
    if not source or source.get("protocol") != "https" or source.get("has_drm") or source.get("fragments"):
        return None
    address = source.get("url", "")
    try:
        target = urlsplit(address)
        if (len(address) > 8192 or target.scheme != "https" or target.hostname != target.netloc
                or not target.netloc.endswith(".googlevideo.com") or target.path != "/videoplayback"):
            return None
    except ValueError:
        return None
    headers = {
        k: v for k, v in (source.get("http_headers") or {}).items()
        if k.lower() in {"user-agent", "accept", "accept-language", "referer", "origin"}
        and isinstance(v, str) and len(v) < 1024
    }
    return {"webpage_url": page, "url": address, "protocol": "https", "http_headers": headers}


def selected_streams(page, streams, *, from_session=False):
    """Reuse only complete, direct YouTube streams for the exact selected quality."""
    if not streams or len(streams) > 2:
        return None
    tickets = []
    for source in streams:
        if from_session and source.get("webpage_url") != page:
            return None
        ticket = youtube_ticket(source, page)
        if not ticket:
            return None
        for key in ("vcodec", "width", "height"):
            if key in source:
                ticket[key] = source[key]
        tickets.append(ticket)
    return tickets


def speech_track(path, section=None):
    """Use a bounded decode. File metadata and Telegram durations can be incorrect."""
    import imageio_ffmpeg

    exe = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        exe,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-y",
        "-filter_threads",
        "1",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "mov,matroska,webm,mpegts,mp3,aac,ogg,flv,wav,flac,aiff,asf",
        "-max_pixels",
        "16777216",
    ]
    if section:
        cmd.extend(["-ss", str(section[0])])
    duration = min(301, section[1]) if section else 301
    cmd.extend(
        [
            "-i",
            str(path),
            "-t",
            str(duration),
            "-map",
            "0:a:0",
            "-vn",
            "-map_metadata",
            "-1",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-threads",
            "1",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "32k",
            "-progress",
            "pipe:1",
            "speech.mp3",
        ]
    )
    proc = subprocess.run(cmd, check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    times = [
        int(x[12:]) for x in proc.stdout.splitlines() if x.startswith(b"out_time_us=") and x[12:].isdigit()
    ]
    if proc.returncode or not times or not max(times) or not Path("speech.mp3").is_file():
        raise MediaError("no_audio")
    # MP3 includes a small encoder delay.
    if max(times) > 300_150_000:
        raise MediaError("long_audio")
    return {"seconds": min(300, max(1, math.ceil(max(times) / 1_000_000 - 0.06)))}


def convert(paths, kind, copy_video=False, title=None, section=None, require_audio=False):
    import imageio_ffmpeg

    exe = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
    output = Path("result.m4a" if kind == "audio" else "result.mp4")
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-filter_threads", "1"]
    for path in paths:
        if section:
            cmd += ["-ss", str(section[0]), "-t", str(section[1])]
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
        if title and "srt" in title:
            from timed_titles import make_track

            # Probe a scaled, rotation-corrected frame to compute the caption safe area.
            scale = r"scale='min(iw,960)':'min(ih,960)':force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1"
            probe = subprocess.run(
                cmd
                + [
                    "-map",
                    "0:v:0",
                    "-vf",
                    scale,
                    "-frames:v",
                    "1",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-",
                ],
                capture_output=True,
                check=False,
            )
            if probe.returncode or not probe.stdout.startswith(b"\x89PNG"):
                raise MediaError("convert")
            w = int.from_bytes(probe.stdout[16:20], "big")
            h = int.from_bytes(probe.stdout[20:24], "big")
            if min(w, h) < 144:
                raise MediaError("convert")
            overlay = make_track(title["srt"], title["style"], w, h)
            filters = f"[0:v]{scale},fps=25[base];[base][{len(paths)}:v]{overlay}[video]"
            cmd += [
                "-protocol_whitelist",
                "file",
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                "track.ffconcat",
                "-filter_complex_threads",
                "1",
                "-filter_complex",
                filters,
                "-map",
                "[video]",
                "-t",
                "300",
                "-maxrate",
                "1050k",
                "-bufsize",
                "2100k",
            ]
        elif title:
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
        cmd += ["-map", f"{len(paths) - 1}:a:0" + ("" if require_audio else "?")]
        if kind == "note":
            cmd += ["-t", "60", "-vf", r"crop=min(iw\,ih):min(iw\,ih),scale=480:480,setsar=1,fps=30"]
        if copy_video and not title and not section and kind != "note":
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


def run(url, kind, layout=None, text=None, background="dark", subtitles=None, speech_source=None, selected=None,
        provider_input=False):
    if subtitles and (layout or not kind.isdigit() or len(subtitles["srt"]) > 150000):
        raise MediaError("convert")
    if provider_input:
        if not url or platform(url) != "yt" or not (kind.isdigit() or kind in {"audio", "note", "speech"}):
            raise MediaError("link")
        paths = [Path("input.bin")]
        if Path("audio.bin").is_file():
            paths.append(Path("audio.bin"))
        if kind == "speech":
            return speech_track(paths[-1])
        title = {"layout": layout, "text": text, "background": background} if layout else None
        convert(paths, kind, copy_video=kind.isdigit(), title=subtitles or title, require_audio=True)
        return {"ok": True}
    if url is None:
        if kind == "speech":
            return speech_track(Path("input.bin"))
        if not layout and not subtitles and kind not in {"note", "audio"}:
            raise MediaError("link")
        title = {"layout": layout, "text": text, "background": background} if layout else None
        convert([Path("input.bin")], kind, title=subtitles or title)
        return {"ok": True}
    from yt_dlp import YoutubeDL
    from yt_dlp.downloader import get_suitable_downloader
    from yt_dlp.downloader.hls import HlsFD
    from yt_dlp.downloader.http import HttpFD
    from yt_dlp.utils import DownloadError

    url = resolve(url)

    def progress(status):
        if (status.get("downloaded_bytes") or 0) > SOURCE_LIMIT:
            raise MediaError("large")

    def render(paths, f, section):
        title = (
            {
                "width": f.get("width"),
                "height": f.get("height"),
                "layout": layout,
                "text": text,
                "background": background,
            }
            if layout
            else None
        )
        convert(paths, kind, avc(f), subtitles or title, section)
        return {"ok": True}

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
        "allowed_extractors": [
            "youtube",
            "youtube:clip",
            "vk:wallpost",
            "instagram",
            "instagram:story",
            "tiktok",
            "vm[.]tiktok",
            "vk",
        ],
    }
    try:
        with YoutubeDL(params) as ydl:
            if url.startswith("https://www.youtube.com/watch?"):
                saved = None
                if kind == "speech" and speech_source:
                    saved = selected_streams(url, [speech_source], from_session=True)
                elif kind.isdigit() or kind in {"audio", "note"}:
                    saved = selected_streams(url, selected, from_session=True)
                if saved:
                    paths = []
                    for i, stream in enumerate(saved):
                        path = Path("selected.bin" if i == 0 else "selected-audio.bin")
                        try:
                            ok, _ = ydl.dl(str(path), stream)
                        except DownloadError as exc:
                            if "http error 403" not in str(exc).lower():
                                raise
                            ok = False
                        if not ok or not path.is_file():
                            # Refresh both tracks together once if the direct URL expired.
                            for part in [*paths, path, path.with_suffix(".bin.part")]:
                                part.unlink(missing_ok=True)
                            break
                        paths.append(path)
                    else:
                        if kind == "speech":
                            return speech_track(paths[0])
                        return render(paths, saved[0], None)
            if url.startswith("https://vk.com/wall"):
                post = ydl.extract_info(url, download=False, process=False)
                videos = set()
                for entry in (post or {}).get("entries") or []:
                    if platform(entry.get("url")) == "vk":
                        video = canonical(entry["url"])
                        if video.startswith(("https://vk.com/video", "https://vk.com/clip")):
                            videos.add(video)
                if len(videos) != 1:
                    raise MediaError("playlist" if videos else "missing")
                url = videos.pop()
            info = ydl.extract_info(url, download=False)
            if not info:
                raise MediaError("missing")
            if platform(url) == "tt" and platform(info.get("webpage_url")) == "tt":
                url = canonical(info["webpage_url"])
            section = None
            if url.startswith("https://www.youtube.com/clip/"):
                start, end = info.get("section_start"), info.get("section_end")
                if start is None or end is None or not 0 <= start < end:
                    raise MediaError("missing")
                section = (start, end - start)
                info["duration"] = section[1]
            choices, duration = options(info)
            source = None
            if kind in {"inspect", "speech"} and platform(url) == "yt" and duration <= 300:
                source = youtube_speech_source(info, duration)
            if kind == "inspect":
                result = {
                    "resolved_url": url,
                    "title": " ".join((info.get("title") or "Видео").split())[:110],
                    "duration": duration,
                    "sizes": {k: sum(size(f, duration) for f in fs) for k, fs in choices.items()},
                }
                if url.startswith("https://www.youtube.com/watch?") and not section:
                    result["download_sources"] = {
                        k: tickets for k, fs in choices.items() if (tickets := selected_streams(url, fs))
                    }
                if source and not section:
                    result["speech_source"] = youtube_ticket(source, url)
                return result
            if kind == "speech" and duration > 300:
                raise MediaError("long_audio")
            if kind == "speech" and source:
                choices["speech"] = [source]
            elif kind == "speech" and "audio" in choices:
                choices["speech"] = choices["audio"]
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
            if kind == "speech":
                return speech_track(paths[0], section)
            return render(paths, streams[0], section)
    except DownloadError as exc:
        cause = str(exc).lower()
        # YouTube's verification prompt also mentions sign-in and cookies.
        if platform(url) == "yt" and ("not a bot" in cause or "не робот" in cause):
            raise MediaError("yt_verify") from None
        if any(s in cause for s in ("http error 429", "too many requests", "rate limit", "rate-limit")):
            raise MediaError("rate_limit") from None
        if any(s in cause for s in ("private video", "video is private", "private account")):
            raise MediaError("private") from None
        if any(s in cause for s in ("login", "log in", "sign in", "private", "cookies", "not a bot", "http error 401")):
            raise MediaError("access") from None
        if "http error 403" in cause:
            raise MediaError("forbidden") from None
        if url.startswith(
            ("https://vm.tiktok.com/", "https://vt.tiktok.com/", "https://www.tiktok.com/t/")
        ) and ("no suitable extractor" in cause or "unsupported url" in cause):
            raise MediaError("short") from None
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
