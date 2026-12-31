"""按供应商、协议和模型解析输入能力。账号、下载、任务持久化与轮询退避统一由 channels 处理。"""
import base64
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import job_site
from abilities import BOOK, best_size, lines, normalize as ability_of
from basics import Fail

NATIVE = ("grok", "seedance", "videos-json", "media-task", "video-generations", "openai-video", job_site.KIND)
PUBLIC_FRAME_MODELS = {"minimax-h3-std", "minimax-h3-turbo"}


RATIOS = ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]
GROK_HOSTS = {"api.x.ai", "api.grok.com"}
MOXING = {"www.moxing.pro", "moxing.pro", "api.moxing.pro"}
OPENAI_HOSTS = {"api.openai.com"}
# 各协议的请求格式能带哪些素材。服务商说能做、但格式带不过去的，不在页面上给。
WIRE = {
    "gateway": {"text", "first", "pair", "reference"}, "media-task": {"text", "first", "pair", "reference"},
    "seedance": {"text", "first", "pair", "reference"}, "grok": {"text", "first", "pair", "reference"},
    "videos-json": {"text", "first"}, "video-generations": {"text", "first"}, "openai-video": {"text", "first"},
    job_site.KIND: {"text", "first", "pair", "reference"},
}
# 自动适配时，路径不存在就按这个顺序换下一种。都是中转站常见的写法
FALLBACK = ("videos-json", "video-generations", "grok", "media-task", "openai-video")


def known(row):
    """服务商公布的能力。先看能力表，再看旧配置里存下的。"""
    found = BOOK.find(row)
    if not found and row.get("capabilities"):
        found = ability_of({**row["capabilities"], "resolutions": row.get("resolutions"), "ratios": row.get("ratios")})
    return found


def fixed(row):
    """官方站和专用站只有一种协议，不用猜。"""
    host = urlsplit(row.get("base_url") or "").hostname or ""
    return host in GROK_HOSTS | MOXING | OPENAI_HOSTS or host.endswith((".volces.com", ".bytepluses.com"))


def auto_route(row):
    """旧版 Grok 中转配置没有 automatic 标记。保留显式固定协议和官方站的行为。"""
    kind = row.get("kind")
    return kind in FALLBACK and not fixed(row) and row.get("automatic", kind == "grok")


def kind_in_use(row):
    """自动适配的模型，用上次实际走通的协议。"""
    kind = row.get("kind")
    if not auto_route(row):
        return kind
    hint = BOOK.lookup(row).get("protocol")
    return BOOK.path_of(row) or (hint if hint in FALLBACK and row.get("automatic") is None else kind)


def limits(row):
    """能选的清晰度、时长和画幅。目录里有就用目录的。"""
    found = known(row) or {}
    sizes = found.get("sizes") or row.get("resolutions") or []
    if row.get("kind") == "simple":
        times = [5, 10]
    else:
        low, high = int(row.get("min_s") or 1), int(row.get("max_s") or 30)
        times = found.get("times") or list(range(low, high + 1))
    return {"resolutions": sizes, "size": best_size(sizes, found.get("size")), "lengths": times,
            "min_s": times[0], "max_s": times[-1], "ratios": found.get("ratios") or row.get("ratios") or []}


MOST_IMAGES = 14


def needs_public_frame(row):
    return row.get("kind") == "media-task" and row.get("model", "").lower() in PUBLIC_FRAME_MODELS


def capabilities(row):
    """从实际调度行推导，兼容已保存的旧配置。不给前端返回地址或凭据。"""
    kind = kind_in_use(row)
    mid = (row.get("model") or "").lower()
    host = urlsplit(row.get("base_url") or "").hostname or ""
    caps = dict(text=False, first=True, pair=False, last=False, images=1, videos=0, audios=0, ratios=[])
    found, wire = known(row), WIRE.get(kind, WIRE["gateway"])
    if found and found.get("raw"):
        many = found["reference"] and "reference" in wire
        pair = found["pair"] and "pair" in wire
        most = found["images"] if found["images"] is not None else 9
        caps.update(text=found["text"] and "text" in wire, first=found["first"], pair=pair, reference=many,
                    images=min(MOST_IMAGES, most) if many else 2 if pair else int(found["first"]),
                    videos=min(3, found["videos"]) if many else 0, audios=min(3, found["audios"]) if many else 0,
                    anchored=kind in ("gateway", job_site.KIND) and found["first"], need_video=found["need_video"],
                    text_ratios=found.get("text_ratios") or found["ratios"],
                    ref_ratios=[] if kind == job_site.KIND else found["ratios"])
        return caps
    if needs_public_frame(row):
        caps.update(text=True, pair=True, last=True, images=9, videos=3, audios=3,
                    ratios=RATIOS, provisional=host not in MOXING)
    elif kind == "grok" and mid in ("grok-imagine-video", "grok-imagine-video-1.5", "grok-imagine-video-1.5-lite"):
        caps.update(text=True, text_ratios=RATIOS, provisional=host not in GROK_HOSTS)
        if host in GROK_HOSTS and not mid.endswith("-lite"):
            classic = mid == "grok-imagine-video"
            caps.update(images=7 if classic else 14, pair=not classic, last=not classic, ref_ratios=RATIOS,
                        ref_max_s=10 if classic else 15, ref_sizes=["480p", "720p"])
    elif kind in ("videos-json", "video-generations", "openai-video"):
        # 中转站大多不公布能力，按模型名里的写法判断，其余先放行。不支持时对方会直接拒绝，不扣费
        only = re.search(r"(?:^|[-_.])(t2v|i2v|r2v)(?:$|[-_.])", mid)
        caps.update(text=not only or only[1] == "t2v", first=not only or only[1] != "t2v",
                    text_ratios=RATIOS[:3], provisional=host not in OPENAI_HOSTS)
    elif kind == "seedance" and re.fullmatch(r"(doubao|dreamina)-seedance-2[-.][056](-(fast|mini|flash))?(-\d{6})?", mid):
        official = host.endswith((".volces.com", ".bytepluses.com"))
        caps.update(text=True, ratios=RATIOS, provisional=not official)
        if official:
            caps.update(pair=True, images=9, videos=3, audios=3,
                        audio_needs_visual=bool(re.search(r"seedance-2[.-]0", mid)))
    elif kind not in NATIVE:
        caps.update(images=9, anchored=True)
    caps["reference"] = caps["images"] > 2 or bool(caps["videos"])
    return caps


def options(row):
    caps = capabilities(row)
    return {"inputs": caps, "max_refs": max(0, caps["images"] - 1)}


def usable_ratios(row, mode):
    caps = capabilities(row)
    return caps.get({"text": "text_ratios", "first": "ratios"}.get(mode, "ref_ratios"), caps["ratios"])


def input_mode(row, count, videos=0, audios=0, choice="", ratio="", seconds=5, resolution=""):
    return plan_inputs(capabilities(row), count, videos, audios, choice, ratio, seconds, resolution)


def plan_inputs(caps, count, videos=0, audios=0, choice="", ratio="", seconds=5, resolution=""):
    many, single = caps.get("reference", caps["images"] > 1), caps.get("first", True)
    if not count and not videos and not audios:
        mode = "text"
    elif videos or audios or count > 2:
        mode = "reference"
    elif count == 2:
        mode = "pair" if caps["pair"] and (choice != "reference" or not many) else "reference"
    else:
        mode = "last" if choice == "last" else "first" if single or not many else "reference"
    if not isinstance(choice, str) or not isinstance(ratio, str):
        raise Fail(400, "请重新选择图片用途和画幅。")
    if choice and choice != mode:
        raise Fail(400, "该模型无法按所选方式使用这些素材，请调整素材或切换模型。")
    if caps.get("need_video") and not videos:
        raise Fail(400, "该模型需要一段参考视频，请添加后再生成。")
    if mode == "text" and not caps["text"]:
        raise Fail(400, "请先选择一张图片，或换用支持文生视频的模型。")
    if mode == "last" and not caps["last"]:
        raise Fail(400, "当前模型不支持单独使用尾帧。")
    if count and not caps["images"]:
        raise Fail(400, "该模型不使用图片，请移除图片或切换模型。")
    if count > caps["images"]:
        raise Fail(400, f"当前模型最多支持 {caps['images']} 张图片，请移除多余图片或切换模型。")
    if mode == "reference" and count > 1 and not many:
        raise Fail(400, "当前模型不支持多张参考图，请移除多余图片或切换模型。")
    for n, key, label in ((videos, "videos", "视频"), (audios, "audios", "音频")):
        if n > caps[key]:
            raise Fail(400, f"当前模型最多支持 {caps[key]} 个参考{label}。" if caps[key] else
                       f"当前模型不支持参考{label}，请移除或切换模型。")
    if audios and not count and not videos and caps.get("audio_needs_visual"):
        raise Fail(400, "该模型的音频需要搭配图片或视频。")
    key = {"text": "text_ratios", "first": "ratios"}.get(mode, "ref_ratios")
    if ratio and ratio not in caps.get(key, caps["ratios"]):
        raise Fail(400, "当前输入不支持该画幅，请改用自动画幅。")
    if mode in ("pair", "last", "reference"):
        if seconds > caps.get("ref_max_s", 60) or (resolution and "ref_sizes" in caps and resolution not in caps["ref_sizes"]):
            raise Fail(400, "该模型的参考模式不支持此时长或分辨率，请调整后再试。")
    return mode


def configure(row):
    """接入点别名只显示保守的通用档位。"""
    kind = row["kind"]
    if kind not in NATIVE:
        return
    if kind == job_site.KIND:        # 全部以对方公布的为准
        row.update(min_s=5, max_s=10, resolutions=[], ratios=[], max_refs=options(row)["max_refs"])
        return
    model = row.get("model", "").lower()
    if kind == "media-task":
        if model == "minimax-h3":
            row.update(min_s=4, max_s=15, resolutions=["768p", "2k"])
        else:
            row.update(min_s=2, max_s=15, resolutions=["720p", "480p", "1080p"])
    elif kind == "openai-video":
        row.update(min_s=4, max_s=12, resolutions=["720p"])
    elif kind in ("videos-json", "video-generations"):
        row.update(min_s=1, max_s=15, resolutions=["768p"] if model.startswith("minimax-h3") else ["720p"])
        if model == "grok/grok-imagine-video-1.5":
            row["resolutions"] = ["480p", "720p", "1080p"]
    elif kind == "grok":
        row.update(min_s=1, max_s=15, resolutions=["480p", "720p"])
        if model.startswith("grok-imagine-video-1.5"):
            row["resolutions"].append("1080p")
    else:
        extended = re.search(r"seedance[-_]2[._-][56](?:[-_]|$)", model)
        sizes = ["480p", "720p"]
        if extended and "flash" not in model:
            sizes = ["720p", "1080p"] if re.search(r"seedance[-_]2[._-]6", model) else ["480p", "720p", "1080p"]
        row.update(min_s=4, max_s=30 if extended else 15, resolutions=sizes)
    row.update(ratios=[], max_refs=options(row)["max_refs"])


def base(root, kind):
    if kind == job_site.KIND:
        return job_site.site(root)
    if kind in ("grok", "videos-json", "media-task", "video-generations", "openai-video"):
        return root + "/v1"
    root = root.removesuffix("/contents/generations/tasks")
    path = urlsplit(root).path
    if path.endswith("/v3"):
        return root
    return root + ("/v3" if path.endswith("/api") else "/api/v3")


def task_path(kind):
    if kind in ("media-task", "video-generations", job_site.KIND):
        return {"media-task": "/media/tasks", "video-generations": "/video/generations", job_site.KIND: "/jobs"}[kind]
    return "/contents/generations/tasks" if kind == "seedance" else "/videos"


# JSON 中两处携带同一张 Base64 首帧，给常见的 2 MiB 请求上限预留提示词空间。
JSON_FRAME_LIMIT = 640 * 1024


def frame_bytes(kind, path, limit=None):
    raw = Path(path).read_bytes()
    if kind == "videos-json":
        limit = min(limit or JSON_FRAME_LIMIT, JSON_FRAME_LIMIT)
    if not limit or len(raw) <= limit:
        return raw
    from PIL import Image

    with Image.open(BytesIO(raw)) as source:
        frame = source.convert("RGB")
    while True:
        for quality in (92, 86, 80):
            buf = BytesIO()
            frame.save(buf, "JPEG", quality=quality, optimize=True)
            if buf.tell() <= limit:
                return buf.getvalue()
        if max(frame.size) <= 64:
            raise Fail(413, "图片无法压缩到供应商要求的大小，请更换素材。")
        frame.thumbnail(tuple(max(1, n * 3 // 4) for n in frame.size), Image.Resampling.LANCZOS)


def pixels(size, width, height, ratio=""):
    """按清晰度和画幅算出偶数宽高。"""
    if ratio:
        width, height = map(int, ratio.split(":"))
    side = lines(size) or 720
    scale = side / min(width, height)
    return tuple(max(2, round(n * scale / 2) * 2) for n in (width, height))


def framed(path, width, height):
    """有的接口要求首帧和成片一样大。"""
    from PIL import Image

    import media

    buf = BytesIO()
    with Image.open(path) as source:
        media.fit_image(source, (width, height)).save(buf, "JPEG", quality=92, subsampling=0)
    return buf.getvalue()


def generate(root, row, spec):
    """返回 (地址, 请求体)。请求体是字典就按 JSON 发，是列表就按表单发。"""
    kind = row["kind"]
    endpoint = base(root, kind) + task_path(kind)
    mode = spec.get("mode", "first")
    paths = ([spec["image"]] if spec.get("image") else []) + list(spec.get("refs", []))
    if needs_public_frame(row):
        images = spec.get("image_urls") or ([spec["frame_url"]] if paths else [])
    else:
        images = ["data:image/jpeg;base64," + base64.b64encode(frame_bytes(kind, path, BOOK.lookup(row).get("file_bytes"))).decode("ascii") for path in paths]
    first = images[0] if images else None
    size = spec.get("resolution") or limits(row)["size"] or "720p"
    ratio = spec.get("ratio")
    payload = {"model": row["model"], "duration": spec["seconds"], "resolution": size}
    if kind in ("media-task", "seedance"):
        items = []
        for i, url in enumerate(images):
            role = "reference_image" if mode == "reference" else "last_frame" if i or mode == "last" else "first_frame"
            items.append({"type": "image_url", "role": role, "image_url": {"url": url}})
        for asset in ("video", "audio"):
            key = asset + "_url"
            urls = spec.get(asset + "_urls", [])
            if kind == "seedance":
                urls = []
                for path in spec.get(asset + "_paths", []):
                    ext = path.suffix[1:]
                    urls.append(f"data:{asset}/{ext};base64," + base64.b64encode(path.read_bytes()).decode("ascii"))
            for url in urls:
                items.append({"type": key, "role": "reference_" + asset, key: {"url": url}})
        text = {"type": "text", "text": spec["prompt"]}
        payload["content"] = [text, *items] if kind == "seedance" else [*items, text]
        if kind == "media-task":
            endpoint = base(root, kind) + "/media/generations"
            payload["resolution"] = size.upper() if row["model"].lower() == "minimax-h3" else size.lower()
        if kind == "seedance" or row["model"].lower() != "minimax-h3":
            payload["ratio"] = ratio or ("16:9" if mode == "text" else "adaptive")
    elif kind == "videos-json":
        width, height = spec["width"], spec["height"]
        ratio = ratio or ("16:9" if width > height else "9:16" if height > width else "1:1")
        payload.update(prompt=spec["prompt"], seconds=str(spec["seconds"]), ratio=ratio, resolution=size.upper(),
                       content=[{"type": "text", "text": spec["prompt"]}])
        if first:
            payload["input_reference"] = first
            payload["content"].append({"type": "image_url", "role": "first_frame", "image_url": {"url": first}})
    elif kind == "video-generations":
        width, height = pixels(size, spec["width"], spec["height"], ratio)
        payload.update(prompt=spec["prompt"], width=width, height=height, size=f"{width}x{height}",
                       **({"aspect_ratio": ratio} if ratio else {}))
        if first:
            payload.update(image=first, images=[first])
    elif kind == "openai-video":
        width, height = pixels(size, spec["width"], spec["height"], ratio)
        form = [("model", row["model"]), ("prompt", spec["prompt"]), ("seconds", str(spec["seconds"])), ("size", f"{width}x{height}")]
        form = [(k, None, None, v.encode()) for k, v in form]
        if paths:
            form.append(("input_reference", "first.jpg", "image/jpeg", framed(paths[0], width, height)))
        return endpoint, form
    elif kind == "grok":
        endpoint += "/generations"
        payload["prompt"] = spec["prompt"]
        if ratio:
            payload["aspect_ratio"] = ratio
        if mode in ("first", "pair"):
            payload["image"] = {"url": first}
        if mode in ("pair", "last"):
            payload["last_frame"] = {"url": images[-1]}
        if mode == "reference":
            payload["reference_images"] = [{"url": url} for url in images]
    return endpoint, payload


def media_result(data):
    result = data.get("result")
    if not isinstance(result, dict):
        return ""
    urls = result.get("urls")
    choices = [result.get("primary_url"), *(urls if isinstance(urls, list) else [])]
    return next((url for url in choices if isinstance(url, str) and url), "")


def normalize(kind, data):
    if kind == job_site.KIND:
        return job_site.reply(data)
    if kind in ("video-generations", "videos-json") and isinstance(data.get("data"), dict) and not data.get("status"):
        # 部分中转把任务包在 data 里，状态大写，成片地址有时放在 fail_reason
        task = data["data"]
        inner = task.get("data") if isinstance(task.get("data"), dict) else {}
        reason = str(task.get("fail_reason") or "")
        progress = str(task.get("progress") or "").rstrip("%")
        data = {**inner, **{k: v for k, v in task.items() if v not in (None, "")},
                "progress": float(progress) if re.fullmatch(r"\d+(?:\.\d+)?", progress) else 0,
                "video_url": next((u for u in (task.get("url"), task.get("result_url"), task.get("video_url"), reason, inner.get("url"),
                                               inner.get("video_url")) if isinstance(u, str) and u.startswith("http")), None),
                "error_message": "" if reason.startswith("http") else reason}
    if kind == "media-task":
        task = data.get("task") if isinstance(data.get("task"), dict) else {}
        content = task.get("content")
        direct = content.get("url") if isinstance(content, dict) else None
        return {**data, **task, "task_id": data.get("task_id") or task.get("id"),
                "video_url": media_result(data) or direct or data.get("video_url")}
    if kind in ("videos-json", "video-generations", "openai-video"):
        if data.get("fail_reason") and not data.get("error_message"):
            data = {**data, "error_message": data["fail_reason"]}
        if not any(data.get(k) for k in ("video_url", "download_url", "result_url")) and isinstance(data.get("url"), str):
            return {**data, "video_url": data["url"]}
    if kind == "grok":
        video = data.get("video")
        if not isinstance(video, dict):
            video = {}
        if video.get("respect_moderation") is False:
            return {"status": "failed", "error_message": "服务商未通过内容审核。"}
        return {**data, "task_id": data.get("request_id") or data.get("task_id"),
                "video_url": video.get("url") or data.get("video_url")}
    if kind == "seedance":
        content = data.get("content")
        if isinstance(content, dict):
            return {**data, "video_url": content.get("video_url") or data.get("video_url")}
    return data
