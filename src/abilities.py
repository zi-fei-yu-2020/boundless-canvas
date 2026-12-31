"""模型能力表。能做什么以服务商自己公布的目录为准，读不到时才用内置规则。

单独存放，不写进供应商配置：能力更新时不影响已提交任务和用户的选择。
"""
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from basics import Fail, write_json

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
    if isinstance(item.get("capabilities"), dict):
        item = {**item, **item["capabilities"]}
    raw = [m.lower().replace("-", "_") for m in _words(_pick(item, "modes", "supported_modes", "generation_types", "video_modes_supported"))]
    raw = [m for m in raw if any(m in aliases for aliases in MODES.values())]
    if not raw:
        raw = [mode for field, mode in (("text_to_video", "text_to_video"), ("image_to_video", "image_to_video"),
                                      ("first_last_frame", "first_last_frame"), ("reference_to_video", "reference_to_video"))
               if item.get(field) is True]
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
        self.rows, self.paths, self.catalogs, self.events = {}, {}, {}, {}

    def open(self, path):
        """换一个数据目录就从头读，读坏了当没有，会重新向服务商要。"""
        with self.lock:
            self.path, self.rows, self.paths, self.catalogs, self.events = Path(path), {}, {}, {}, {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                # 旧缓存没有凭据归属，启动后按供应商重新读取，保留原配置与任务。
                if isinstance(data, dict) and data.get("version") == 2:
                    self.rows, self.paths = dict(data["models"]), dict(data["paths"])
                    self.catalogs, self.events = dict(data["catalogs"]), dict(data["events"])
            except (OSError, ValueError, KeyError, TypeError):
                pass

    @staticmethod
    def site(url):
        parts = urlsplit(url or "")
        host = (parts.netloc or "").lower()
        if host in ("fastaitoken.com", "www.fastaitoken.com", "video.fastaitoken.com"):
            return "fastaitoken.com"        # 主站和视频域名是同一份目录
        return parts.scheme + "://" + host + parts.path.rstrip("/").removesuffix("/v1")

    def scope(self, row):
        # 供应商编号由服务端生成。地址或密钥改变后，新连接不能借用原来的成功记录。
        ident = row.get("credential") or ("channel-" + row["id"] if row.get("id") else "")
        return hashlib.sha256(json.dumps([self.site(row.get("base_url")), ident, row.get("api_key")]).encode()).hexdigest()

    def _key(self, row):
        return "|".join((self.scope(row), row.get("category") or "video", row.get("model") or ""))

    def find(self, row):
        with self.lock:
            public = self.site(row.get("base_url")) + "|" + (row.get("model") or "").lower()
            if row.get("automatic", row.get("kind") == "grok"):
                match = self.lookup(row)
                if match.get("id"):
                    row = {**row, "model": match["id"]}
            return self.rows.get(self._key(row)) or self.rows.get(public)

    def learn(self, url, found, row=None):
        """只有无需凭据的公开目录可以跨账号共享。"""
        with self.lock:
            def key(mid):
                return self._key({**row, "model": mid}) if row else self.site(url) + "|" + mid.lower()
            fresh = {key(mid): {**info, "at": time.time()} for mid, info in found.items() if info}
            if fresh:
                self.rows.update(fresh)
                self._save()

    def directory(self, row, models, partial=False):
        with self.lock:
            key = self.scope(row)
            if partial:
                models = {**self.catalogs.get(key, {}).get("models", {}), **models}
            self.catalogs[key] = dict(at=time.time(), models=models, partial=partial)
            self._save()

    def lookup(self, row):
        """完整 ID 优先。只对无前缀的短名，在同用途、目录完整且结果唯一时补前缀。"""
        with self.lock:
            saved = self.catalogs.get(self.scope(row), {})
            models, mid = saved.get("models", {}), row.get("model", "")
            if mid in models:
                item = models[mid]
                return item if not item.get("category") or item["category"] == row.get("category", "video") else {}
            if not mid or "/" in mid or saved.get("partial"):
                return {}
            choices = [m for k, m in models.items() if k.endswith("/" + mid)
                       and m.get("category") == (row.get("category") or "video")]
            if len(choices) == 1:
                return choices[0]
            return {"ambiguous": True} if choices else {}

    def effective(self, row):
        """兼容旧记录时只在请求副本中展开 ID，历史任务仍按原配置续查。"""
        if not row.get("automatic", row.get("kind") == "grok"):
            return row
        match = self.lookup(row)
        if match.get("ambiguous"):
            raise Fail(409, "此模型有多个同名渠道，请在配置里选择带供应商前缀的完整模型。")
        if match.get("id") and match["id"] != row.get("model"):
            return {**row, "model": match["id"]}
        return row

    def path_of(self, row):
        with self.lock:
            return self.paths.get(self._key(row))

    def learn_path(self, row, kind):
        with self.lock:
            key = self._key(row)
            if self.paths.get(key) != kind:
                self.paths[key] = kind
                self._save()

    def record(self, row, status, **fields):
        """只存结构化结果和参数，不记录输入素材、提示词或上游返回的原文。"""
        with self.lock:
            key = self._key(row)
            info = self.events.setdefault(key, {})
            event = dict(status=status, at=time.time(), **fields)
            info["recent"] = [event, *info.get("recent", [])][:6]
            if status == "verified":
                info["success"] = event
            if status in ("matched", "denied", "unlisted", "unknown", "missing"):
                info["check"] = event
            if status == "limit":
                info["limit"] = event
            self._save()

    def info(self, row):
        with self.lock:
            events = dict(self.events.get(self._key(row), {}))
            catalog = self.catalogs.get(self.scope(row), {})
            check = events.get("check", {})
            if not catalog.get("partial") and catalog.get("at", 0) > check.get("at", 0):
                exact = bool(self.lookup(row).get("id")) if row.get("automatic", row.get("kind") == "grok") else row.get("model") in catalog["models"]
                events["check"] = dict(status="matched" if exact else "unlisted", at=catalog["at"])
            return events

    def _save(self):
        for table, limit in ((self.rows, 5000), (self.paths, 5000), (self.events, 5000), (self.catalogs, 128)):
            while len(table) > limit:
                del table[next(iter(table))]
        while sum(len(c["models"]) for c in self.catalogs.values()) > 10000:
            del self.catalogs[next(iter(self.catalogs))]
        if self.path:
            try:
                write_json(self.path, dict(version=2, models=self.rows, paths=self.paths,
                                           catalogs=self.catalogs, events=self.events))
            except OSError:
                pass


BOOK = Book()
