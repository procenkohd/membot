"""Standard WebP still plus an optional MNFR sprite sheet for the video timeline."""
import base64
import gzip
import io
import json
import struct
import subprocess
from PIL import Image

SIDE = 192


def frames(raw, tgs):
    if len(raw) > 1024 * 1024:
        raise ValueError('oversized sticker')
    if tgs:
        from rlottie_python import LottieAnimation
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            data = json.loads(stream.read(2_000_000))
        if any('p' in a or 'u' in a for a in data.get('assets', [])):
            raise ValueError('external assets')
        duration = (data['op'] - data['ip']) / data['fr']
        if not 0 < duration <= 4 or max(data['w'], data['h']) > 1024:
            raise ValueError('invalid TGS')
        anim = LottieAnimation.from_data(json.dumps(data))
        count = max(2, round(duration * 12))
        return [anim.render_pillow_frame(i * anim.lottie_animation_get_totalframe() // count,
                                         width=SIDE, height=SIDE) for i in range(count)], duration
    import imageio_ffmpeg
    args = [imageio_ffmpeg.get_ffmpeg_exe(), '-v','error','-threads','1','-f','webm',
            '-c:v','libvpx-vp9','-i','pipe:0','-an','-frames:v','40','-vf',
            f'fps=12,scale={SIDE}:{SIDE}:force_original_aspect_ratio=decrease,format=rgba,pad={SIDE}:{SIDE}:(ow-iw)/2:(oh-ih)/2:color=black@0',
            '-f','rawvideo','-pix_fmt','rgba','pipe:1']
    buf = subprocess.run(args,input=raw,capture_output=True,timeout=10,check=True).stdout
    step = SIDE * SIDE * 4
    return [Image.frombytes('RGBA',(SIDE,SIDE),buf[i:i+step]) for i in range(0,len(buf),step)],len(buf)/step/12


def encode(raw, tgs, budget):
    seq, duration = frames(raw, tgs)
    if len(seq) < 2:
        raise ValueError('static')
    def webp(image, quality):
        data = io.BytesIO()
        image.save(data, 'WEBP', quality=quality, method=2)
        return data.getvalue()
    still = webp(max(seq,key=lambda im: im.getchannel('A').getbbox() is not None),82)
    for side, limit, quality in [(192,36,77),(144,24,66),(112,16,60),(88,10,52),(72,6,45)]:
        n = min(len(seq),limit)
        sheet = Image.new('RGBA',(side*6,side*((n+5)//6)))
        for i in range(n):
            sheet.paste(seq[i*len(seq)//n].resize((side,side)),(i%6*side,i//6*side))
        payload = struct.pack('<HHH',side,n,round(duration*1000))+webp(sheet,quality)
        result = still+b'MNFR'+struct.pack('<I',len(payload))+payload
        if len(result) <= budget:
            return base64.b64encode(result[:4]+struct.pack('<I',len(result)-8)+result[8:]).decode()
    raise ValueError('too large')
