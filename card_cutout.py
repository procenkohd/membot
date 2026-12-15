"""Local postcard foreground extraction. No photo uploads or model downloads."""
from hashlib import sha256
import logging
from pathlib import Path
from threading import Lock

from PIL import Image, ImageFilter, ImageOps

_MODEL = Path(__file__).parent / "models" / "u2netp.onnx"
_SIDE = 160  # The 320px network uses ~400 MiB of working memory in OpenCV.
_lock = Lock()
_masks = {}  # At most 16 tiny grayscale masks, no source photos.
logger = logging.getLogger(__name__)


def _predict(photo):
    import cv2
    import numpy as np

    rgb = photo.convert("RGB").resize((_SIDE, _SIDE), Image.Resampling.LANCZOS)
    if all(lo == hi for lo, hi in rgb.getextrema()):
        return None
    key = sha256(rgb.tobytes()).digest()
    # Do not keep the network and its large work buffers between requests.
    with _lock:
        if key not in _masks:
            data = np.asarray(rgb, dtype=np.float32) / 255
            data -= [.485, .456, .406]
            data /= [.229, .224, .225]
            net = cv2.dnn.readNetFromONNX(str(_MODEL))
            net.setInput(data.transpose(2, 0, 1)[None])
            scores = net.forward("1959")[0, 0]  # fused output, not a side prediction
            del net
            area = (scores > .5).mean()
            if not .01 < area < .97 or scores.max() - scores.min() < .45:
                return None
            alpha = np.clip((scores - .26) / .48, 0, 1)
            if len(_masks) >= 16:
                _masks.pop(next(iter(_masks)))
            _masks[key] = Image.fromarray((alpha * 255).astype("uint8"))
        mask = _masks[key]
    return mask.resize(photo.size, Image.Resampling.BICUBIC)


def cutout(photo):
    """Preserve transparent cutouts. Return None if no subject is distinguishable."""
    mask = photo.getchannel("A") if "A" in photo.getbands() else None
    if mask is None or mask.getextrema()[0] > 240:
        try:
            mask = _predict(photo)
        except Exception:
            logger.exception("Could not isolate postcard subject")
            return None
    if mask is None:
        return None
    bounds = mask.point(lambda a: 255 if a > 12 else 0).getbbox()
    if not bounds:
        return None
    subject = photo.crop(bounds)
    subject.putalpha(mask.crop(bounds))
    return subject


def place_subject(im, photo, box):
    subject = cutout(photo)
    x, y, right, bottom = box
    if subject is None:
        if "A" in photo.getbands() and not photo.getchannel("A").getbbox():
            return
        # Keep the whole photo, with soft edges, rather than clipping it to a shape.
        subject = ImageOps.contain(photo.convert("RGBA"), (right-x, bottom-y), Image.Resampling.LANCZOS)
        fade = max(1, min(subject.size) // 12)
        mask = Image.new("L", subject.size)
        if min(subject.size) > 2 * fade:
            mask.paste(255, (fade, fade, subject.width-fade, subject.height-fade))
            subject.putalpha(mask.filter(ImageFilter.GaussianBlur(fade / 2)))
    else:
        subject = ImageOps.contain(subject, (right-x, bottom-y), Image.Resampling.LANCZOS)
    pos = ((x + right - subject.width) // 2, (y + bottom - subject.height) // 2)
    shadow = Image.new("L", im.size)
    shadow.paste(subject.getchannel("A"), (pos[0], pos[1]+8))
    im.paste("#311025", (0, 0, *im.size), shadow.filter(ImageFilter.GaussianBlur(14)).point(lambda a: a*.48))
    im.paste(subject, pos, subject.getchannel("A"))
