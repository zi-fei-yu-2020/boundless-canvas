"""图片和视频的公共处理：上传校验、按画布比例裁切、读取成片时长和音量。"""
import io
import math

from PIL import Image, ImageOps

from basics import Fail

FPS = 24                    # 拼接导出用的帧率
REFS_MAX = 8                # 旧网关默认上限，另有一张底图
VIDEO_IMAGES_MAX = 14       # 单个视频请求最多接收的图片总数，各接口再收紧
IMAGE_MAX_BYTES = 15 * 2**20
IMAGE_MAX_PIXELS = 40_000_000
IMAGE_MIN_SIDE = 128
SOURCE_MAX_SIDE = 2688      # 存底图的最长边，够最大画布裁切
REF_MAX_SIDE = 1536         # 参考图存多大
SILENT_PEAK = 0.001

# 首帧裁切用的画布，横屏写法；竖屏时宽高对调
CANVAS = {
    "fast": {"wide": (864, 480), "square": (640, 640)},
    "standard": {"wide": (1344, 768), "square": (768, 768)},
}


def shapes(tier):
    wide = CANVAS[tier]["wide"]
    return [wide, wide[::-1], CANVAS[tier]["square"]]


def pick_canvas(img_w, img_h, tier):
    """按图片比例选横、竖、方三种画布里裁得最少的一种。"""
    ratio = math.log(img_w / img_h)
    return min(shapes(tier), key=lambda c: abs(math.log(c[0] / c[1]) - ratio))


def fit_image(img, size):
    """转正、铺白底，再居中裁切到指定尺寸。"""
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        base = Image.new("RGBA", img.size, "white")
        img = Image.alpha_composite(base, img)
    return ImageOps.fit(img.convert("RGB"), size, Image.LANCZOS)


def read_image(data, *, original=False):
    """先校验并转正。图片作品保留透明通道，视频输入铺白底、缩放。"""
    if not data:
        raise Fail(400, "请先选一张图片。")
    if len(data) > IMAGE_MAX_BYTES:
        raise Fail(413, f"图片太大了，请控制在 {IMAGE_MAX_BYTES >> 20} MB 以内。")
    bad = Fail(400, "这张图读不出来，请换成 JPG、PNG 或 WebP。")
    try:
        img = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP"))
    except Image.DecompressionBombError:
        raise Fail(400, "图片尺寸太大了，请缩小后再上传。") from None
    except Exception:
        raise bad from None
    if img.width * img.height > IMAGE_MAX_PIXELS:
        raise Fail(400, "图片尺寸太大了，请缩小后再上传。")
    if min(img.size) < IMAGE_MIN_SIDE:
        raise Fail(400, f"图片太小了，短边至少 {IMAGE_MIN_SIDE} 像素。")
    try:
        img.load()
        img = ImageOps.exif_transpose(img)
        if original:
            alpha = "A" in img.getbands() or "transparency" in img.info
            clean = img.convert("RGBA" if alpha else "RGB")
            clean.info.clear()
            return clean
        k = min(1, SOURCE_MAX_SIDE / max(img.size))
        return fit_image(img, (max(1, round(img.width * k)), max(1, round(img.height * k))))
    except Exception:
        raise bad from None


def media_seconds(path):
    """读取成片的容器时长，保留音轨比画面稍长的部分。"""
    try:
        import av
        with av.open(str(path)) as box:
            if box.duration and box.duration > 0:
                return box.duration / av.time_base
            return max((float(s.duration * s.time_base) for s in box.streams
                        if s.type in ("video", "audio") and s.time_base and s.duration and s.duration > 0),
                       default=None)
    except (ImportError, OSError, ValueError, EOFError):
        return None


def audio_peak(path):
    """成片的音频峰值（0–1）。没有音轨算 0；没装 PyAV 返回 None。"""
    try:
        import av
        import numpy as np
    except ImportError:
        return None
    with av.open(str(path)) as box:
        if not box.streams.audio:
            return 0.0
        resampler, peak = av.AudioResampler(format="fltp"), 0.0
        for frame in box.decode(audio=0):
            for f in resampler.resample(frame):
                peak = max(peak, float(np.abs(f.to_ndarray()).max(initial=0)))
        return peak


def check_reference(data, kind):
    """只读限定容器的本地字节，不按用户提交的文件名或播放列表加载。"""
    import av
    if data[4:8] == b"ftyp":
        fmt, ext = "mov", "mp4" if kind == "video" else "m4a"
    elif kind == "audio" and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        fmt = ext = "wav"
    elif kind == "audio" and (data[:3] == b"ID3" or data[:1] == b"\xff"):
        fmt = ext = "mp3"
    else:
        raise Fail(400, "视频请用 MP4，音频请用 MP3、M4A 或 WAV。")
    try:
        with av.open(io.BytesIO(data), format=fmt, options={"protocol_whitelist": "pipe"}) as box:
            streams = box.streams.video if kind == "video" else box.streams.audio
            if not streams or (kind == "audio" and fmt == "mov" and box.streams.video):
                raise ValueError
            if not next((p.size for p in box.demux(streams[0]) if p.size), None):
                raise ValueError
    except (OSError, ValueError, EOFError):
        raise Fail(400, "素材无法读取，请检查文件类型和内容。") from None
    return ext


def poster(path, dest):
    """无首帧任务用成片的第一帧做作品封面。预览失败仍保留可下载的视频。"""
    try:
        import av
        with av.open(str(path)) as box:
            frame = next(box.decode(video=0)).to_image()
            size = frame.size
            frame.thumbnail((800, 800))
            frame.save(dest, "JPEG", quality=88)
            return size
    except (ImportError, OSError, StopIteration, ValueError, EOFError, IndexError):
        return None
