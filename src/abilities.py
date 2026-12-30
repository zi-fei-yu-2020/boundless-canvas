"""模型能力表。能做什么以服务商自己公布的目录为准，读不到时才用内置规则。

单独存放，不写进供应商配置：能力更新时不影响已提交任务和用户的选择。
"""
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from basics import write_json

MODES = {
    "text": {"text_to_video", "text2video", "t2v", "text"},
    "first": {"image_to_video", "image2video", "i2v", "image", "first_frame"},
    "pair": {"first_last_frame", "first_last_frames", "start_end_frame", "start_end_to_video", "flf2v", "last_frame", "keyframes"},
    "reference": {"omni", "reference", "reference_to_video", "r2v", "multi_reference", "subject_reference", "references"},
}


def _words(value):
    if isinstance(value, str):
        value = [value]
    return [v.strip() for v in value if isinstance(v, str) and v.strip()] if isinstance(value, list) else []


def _pick(item, *names):
    return next((item[n] for n in names if item.get(n) not in (None, "", [])), None)


def _count(value):
    return value if type(value) is int and value >= 0 else None


def lines(text):
    """清晰度折成短边像素，读不懂的算 0。"""
    text = str(text).lower()
    named = re.search(r"\b([248])k\b", text)
    if named:
        return {"2": 1440, "4": 2160, "8": 4320}[named[1]]
    pair = re.search(r"(\d{3,4})\s*[x×*]\s*(\d{3,4})", text)
    if pair:
        return min(int(pair[1]), int(pair[2]))
    single = re.search(r"\d{3,4}", text)
    return int(single[0]) if single else 0


def best_size(sizes, preferred=""):
    """没有指定时用哪个清晰度：服务商推荐的，否则最接近 720p 的。页面、报价和下单都用同一个结果。"""
    if preferred in sizes:
        return preferred
    known = [s for s in sizes if lines(s)]
    return min(known, key=lambda s: (abs(lines(s) - 720), -lines(s))) if known else (sizes[0] if sizes else "")


def normalize(item):
    """把目录里一条模型说明翻成统一格式。没有能力信息时返回 None。"""
    if not isinstance(item, dict):
        return None
    raw = [m.lower().replace("-", "_") for m in _words(_pick(item, "modes", "supported_modes", "generation_types", "video_modes_supported"))]
    raw = [m for m in raw if any(m in aliases for aliases in MODES.values())]
    ratios = [r for r in _words(_pick(item, "ratios", "aspect_ratios", "supported_aspect_ratios", "supported_ratios"))
              if re.fullmatch(r"[1-9]\d{0,3}:[1-9]\d{0,3}", r)][:20]
    sizes = [s for s in _words(_pick(item, "resolutions", "supported_resolutions"))
             if len(s) <= 24 and s.isprintable()][:20]
    times = _pick(item, "durations", "supported_durations", "lengths")
    times = sorted({int(t) for t in times if type(t) in (int, float) and 1 <= t <= 60}) if isinstance(times, list) else []
    try:
        fixed = int(item.get("fixed_duration") or 0)
        low, high = int(item.get("min_duration") or fixed or 0), int(item.get("max_duration") or fixed or 0)
    except (TypeError, ValueError, OverflowError):
        low = high = 0
    if low and high and 1 <= low <= high and low <= 60:
        high = min(high, 60)
        times = times or list(range(low, high + 1))
    if not raw and not sizes and not times and not ratios:
        return None
    out = dict(raw=raw, ratios=ratios, sizes=sizes, times=times, size=str(_pick(item, "default_resolution") or ""))
    if raw:
        has = {name: bool(words.intersection(raw)) for name, words in MODES.items()}

        def reach(key, limit):
            modes = {m.lower().replace("-", "_") for m in _words(item.get(key))}
            if modes and not MODES["reference"].intersection(modes):
                return 0
            return _count(item.get(limit)) or 0

        out.update(has, first=has["first"] or has["pair"], images=_count(item.get("max_images")),
                   videos=reach("video_modes", "max_videos"), audios=reach("audio_modes", "max_audios"),
                   need_video=bool(item.get("video_required") or _count(item.get("min_videos"))))
    return out


class Book:
    def __init__(self):
        self.lock, self.path = threading.RLock(), None
        self.rows, self.paths = {}, {}

    def open(self, path):
        """换一个数据目录就从头读，读坏了当没有，会重新向服务商要。"""
        with self.lock:
            self.path, self.rows, self.paths = Path(path), {}, {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.rows, self.paths = dict(data["models"]), dict(data["paths"])
            except (OSError, ValueError, KeyError, TypeError):
                pass

    @staticmethod
    def site(url):
        parts = urlsplit(url or "")
        host = (parts.netloc or "").lower()
        if host in ("fastaitoken.com", "www.fastaitoken.com", "video.fastaitoken.com"):
            return "fastaitoken.com"        # 主站和视频域名是同一份目录
        return host + parts.path.rstrip("/").removesuffix("/v1").removesuffix("/api")

    def _key(self, url, model):
        return self.site(url) + "|" + (model or "").strip().lower()

    def find(self, row):
        with self.lock:
            return self.rows.get(self._key(row.get("base_url"), row.get("model")))

    def learn(self, url, found):
        """found 是 {模型编号: 能力}。只更新这次读到的，偶尔读不到时保留上一次的。"""
        with self.lock:
            fresh = {self._key(url, mid): {**row, "at": time.time()} for mid, row in found.items() if row}
            if not fresh:
                return
            self.rows.update(fresh)
            while len(self.rows) > 5000:
                del self.rows[next(iter(self.rows))]
            self._save()

    def path_of(self, row):
        """这个模型上次实际走通的接口协议。"""
        with self.lock:
            return self.paths.get(self._key(row.get("base_url"), row.get("model")))

    def learn_path(self, row, kind):
        with self.lock:
            key = self._key(row.get("base_url"), row.get("model"))
            if self.paths.get(key) != kind:
                self.paths[key] = kind
                self._save()

    def _save(self):
        if self.path:
            try:
                write_json(self.path, {"models": self.rows, "paths": self.paths})
            except OSError:
                pass


BOOK = Book()
