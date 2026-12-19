"""Recognize one public video without network I/O. Only the worker resolves short links."""

import re
from http.client import HTTPException, HTTPSConnection
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit


class MediaError(Exception):
    pass


def _youtube(host, path, query, nested):
    code = None
    if host in ("youtu.be", "www.youtu.be"):
        code = path[1:]
    elif host in ("youtube-nocookie.com", "www.youtube-nocookie.com"):
        if path.startswith("/embed/"):
            code = path[7:]
    elif host in (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "gaming.youtube.com",
    ):
        if path in ("/watch", "/watch_popup", "/watch_popup.php"):
            code = query.get("v", query.get("vi"))
        elif re.fullmatch(r"/(?:shorts|embed|live|v|vi|e|watch)/[\w-]{11}", path, re.ASCII):
            code = path.rsplit("/", 1)[1]
        elif re.fullmatch(r"/clip/[\w-]+", path, re.ASCII):
            return "https://www.youtube.com" + path
        elif path in ("/attribution_link", "/redirect") and not nested:
            target = query.get("u") or query.get("q") or query.get("url")
            if target:
                site, link = _parse(urljoin("https://www.youtube.com/", target), nested=True)
                if site == "yt":
                    return link
    if code and re.fullmatch(r"[\w-]{11}", code, re.ASCII):
        return "https://www.youtube.com/watch?v=" + code


def _instagram(host, path):
    if host not in ("instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am", "www.instagr.am"):
        return
    base = "https://www.instagram.com"
    if re.fullmatch(r"/stories/(?!highlights/)[\w.]+/[0-9]+", path, re.ASCII):
        return base + path + "/"
    if path.startswith("/share/"):
        if re.fullmatch(r"/share/(?:(?:reel|reels|p|tv|r)/)?[\w-]+", path, re.ASCII):
            return base + path
        return
    match = re.fullmatch(r"/(?:[\w.]+/)?(reel|reels|p|tv)/([\w-]+)(?:/embed(?:/captioned)?)?", path, re.ASCII)
    if match:
        route, code = match.groups()
        return f"{base}/{'reel' if route == 'reels' else route}/{code}/"


def _tiktok(host, path, query):
    if host in ("vm.tiktok.com", "vt.tiktok.com") and re.fullmatch(r"/[\w-]+", path, re.ASCII):
        return f"https://{host}{path}/"
    if host not in ("tiktok.com", "www.tiktok.com", "m.tiktok.com", "www.tiktokv.com"):
        return
    base = "https://www.tiktok.com"
    if re.fullmatch(r"/t/[\w-]+", path, re.ASCII):
        return base + path + "/"
    if re.fullmatch(r"/@[\w.-]*/video/\d+", path, re.ASCII):
        return base + path
    match = re.fullmatch(r"/(?:(?:share/)?video|v|embed(?:/v2)?|player/v1)/(\d+)(?:\.html)?", path, re.ASCII)
    if match:
        return base + "/share/video/" + match[1]
    code = query.get("item_id", "") if path in ("", "/share/video") else ""
    if re.fullmatch(r"[0-9]+", code):
        return base + "/share/video/" + code


def _vk(host, path, query):
    if host in ("vk.cc", "www.vk.cc") and re.fullmatch(r"/[\w-]+", path, re.ASCII):
        return "https://vk.cc" + path
    if not re.fullmatch(r"(?:(?:m|www|new|vksport)\.)?(?:vk\.com|vk\.ru|vkvideo\.ru|vkontakte\.ru)", host):
        return
    base = "https://vk.com/"
    if path == "/video_ext.php":
        oid, vid = query.get("oid", ""), query.get("id", "")
        if re.fullmatch("-?[0-9]+", oid) and re.fullmatch("[0-9]+", vid):
            params = {"oid": oid, "id": vid}
            if re.fullmatch(r"[\w-]+", query.get("hash", ""), re.ASCII):
                params["hash"] = query["hash"]
            return base + "video_ext.php?" + urlencode(params)
        return
    for target in (query.get("z", ""), query.get("w", ""), path):
        item = target.lstrip("/").split("/", 1)[0].split("?", 1)[0]
        if re.fullmatch(r"(?:video|clip|wall)-?[0-9]+_[0-9]+", item):
            if re.fullmatch(r"(?:[\da-f]+|ln-[\da-zA-Z]+)", query.get("list", ""), re.ASCII):
                return base + item + "?list=" + query["list"]
            return base + item


def _parse(url, nested=False):
    if not url or len(url) > 2048 or re.search(r"[\s\\\x00-\x1f]", url):
        return None, None
    try:
        u = urlsplit(url)
        host = u.hostname
        if u.scheme not in ("https", "http") or not host or u.netloc.lower() != host:
            return None, None
        path = u.path.rstrip("/")
        query = {k: v[0] for k, v in parse_qs(u.query).items()}
        if link := _youtube(host, path, query, nested):
            return "yt", link
        if link := _instagram(host, path):
            return "ig", link
        if link := _tiktok(host, path, query):
            return "tt", link
        if link := _vk(host, path, query):
            return "vk", link
    except ValueError:
        pass
    return None, None


def platform(url):
    return _parse(url)[0]


def canonical(url):
    link = _parse(url)[1]
    if not link:
        raise MediaError("link")
    return link


def _redirect(url):
    # No automatic redirects, cookies or response bodies. Validate every destination first.
    u = urlsplit(url)
    conn = HTTPSConnection(u.hostname, timeout=6)
    try:
        conn.request(
            "GET",
            u.path,
            headers={
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with conn.getresponse() as response:
            if response.status == 429:
                raise MediaError("rate_limit")
            if response.status == 403:
                raise MediaError("forbidden")
            if response.status == 401:
                raise MediaError("access")
            if response.status in (301, 302, 303, 307, 308):
                return response.getheader("Location")
    except TimeoutError:
        raise MediaError("timeout") from None
    except (OSError, HTTPException):
        raise MediaError("short") from None
    finally:
        conn.close()


def resolve(url):
    site, link = _parse(url)
    if not site:
        raise MediaError("link")
    seen = set()
    while link.startswith(("https://www.instagram.com/share/", "https://vk.cc/")):
        if link in seen or len(seen) >= 3:
            raise MediaError("short")
        seen.add(link)
        location = _redirect(link)
        if site == "ig" and (not location or location in (link + "/", urlsplit(link).path + "/")):
            location = _redirect(link + "/")
        if not location:
            raise MediaError("short")
        try:
            target = urljoin(link, location)
            dest = urlsplit(target)
        except ValueError:
            raise MediaError("short") from None
        if dest.hostname == "www.instagram.com" and dest.path.startswith("/accounts/login"):
            raise MediaError("access")
        new_site, link = _parse(target)
        if new_site != site:
            raise MediaError("short")
    return link
