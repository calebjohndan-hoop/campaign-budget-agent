"""Frame extraction with the ffmpeg bundled by imageio-ffmpeg (DESIGN.md §6.2, §12)."""
import base64
import io
import subprocess

import imageio_ffmpeg
from PIL import Image

from config import DATASET

_FF = None


def _ff():
    global _FF
    if _FF is None:
        _FF = imageio_ffmpeg.get_ffmpeg_exe()
    return _FF


def frame(rel_path, ms=0, max_side=512):
    """PIL image of one frame. Stills are read without a seek: ffmpeg returns nothing for -ss on a JPEG."""
    path = DATASET / rel_path
    if not path.is_file():
        raise FileNotFoundError(rel_path)
    if path.suffix.lower() in (".jpg", ".jpeg", ".png"):
        im = Image.open(path).convert("RGB")
    else:
        cmd = [_ff(), "-v", "error", "-ss", f"{ms / 1000:.3f}", "-i", str(path), "-frames:v", "1",
               "-f", "image2pipe", "-vcodec", "png", "-"]
        p = subprocess.run(cmd, capture_output=True, timeout=60)
        if p.returncode or not p.stdout:
            raise RuntimeError(f"no frame at {ms} ms in {rel_path}")
        im = Image.open(io.BytesIO(p.stdout)).convert("RGB")
    im.thumbnail((max_side, max_side))
    return im


def data_url(im):
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def duration_ms(rel_path):
    _, secs = imageio_ffmpeg.count_frames_and_secs(str(DATASET / rel_path))
    return int(secs * 1000)


def label(ms):
    """00:04 or 00:07.8, as the worked samples write video timestamps."""
    s = ms / 1000
    whole = int(s)
    frac = round(s - whole, 1)
    base = f"{whole // 60:02d}:{whole % 60:02d}"
    return base if frac == 0 else f"{base}{str(frac)[1:]}"
