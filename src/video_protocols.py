"""按供应商、协议和模型解析输入能力。账号、下载、任务持久化与轮询退避统一由 channels 处理。"""
import base64
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from basics import Fail

NATIVE = ("grok", "seedance", "videos-json", "media-task")
PUBLIC_FRAME_MODELS = {"minimax-h3-std", "minimax-h3-turbo"}


RATIOS = ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]
GROK_HOSTS = {"api.x.ai", "api.grok.com"}
MOXING = {"www.moxing.pro", "moxing.pro", "api.moxing.pro"}


def needs_public_frame(row):
    return row.get("kind") == "media-task" and row.get("model", "").lower() in PUBLIC_FRAME_MODELS


def capabilities(row):
    """从实际调度行推导，兼容已保存的旧配置。不给前端返回地址或凭据。"""
    kind = row.get("kind")
    mid = (row.get("model") or "").lower()
    host = urlsplit(row.get("base_url") or "").hostname or ""
    caps = dict(text=False, pair=False, last=False, images=1, videos=0, audios=0, ratios=[])
    if needs_public_frame(row):
        caps.update(text=True, pair=True, last=True, images=9, videos=3, audios=3,
                    ratios=RATIOS, provisional=host not in MOXING)
    elif kind == "grok" and mid in ("grok-imagine-video", "grok-imagine-video-1.5", "grok-imagine-video-1.5-lite"):
        caps.update(text=True, text_ratios=RATIOS, provisional=host not in GROK_HOSTS)
        if host in GROK_HOSTS and not mid.endswith("-lite"):
            classic = mid == "grok-imagine-video"
            caps.update(images=7 if classic else 14, pair=not classic, last=not classic, ref_ratios=RATIOS,
                        ref_max_s=10 if classic else 15, ref_sizes=["480p", "720p"])
    elif kind == "videos-json" and re.fullmatch(r"grok-imagine-video(?:-1\.5(?:-lite)?)?", mid):
        caps.update(text=True, text_ratios=RATIOS[:3], provisional=True)
    elif kind == "seedance" and re.fullmatch(r"(doubao|dreamina)-seedance-2[-.][056](-(fast|mini|flash))?(-\d{6})?", mid):
        official = host.endswith((".volces.com", ".bytepluses.com"))
        caps.update(text=True, ratios=RATIOS, provisional=not official)
        if official:
            caps.update(pair=True, images=9, videos=3, audios=3,
                        audio_needs_visual=bool(re.search(r"seedance-2[.-]0", mid)))
    elif kind not in NATIVE:
        model = row.get("capabilities") or {}
        modes = model.get("modes") or []
        limit = model.get("max_images")
        images = max(1, min(9, limit)) if type(limit) is int else 9
        if modes and "omni" not in modes:
            images = 1
        caps.update(images=images, anchored=True)
    return caps


def options(row):
    caps = capabilities(row)
    return {"inputs": caps, "max_refs": caps["images"] - 1}


def input_mode(row, count, videos=0, audios=0, choice="", ratio="", seconds=5, resolution=""):
    return plan_inputs(capabilities(row), count, videos, audios, choice, ratio, seconds, resolution)


def plan_inputs(caps, count, videos=0, audios=0, choice="", ratio="", seconds=5, resolution=""):
    if not count and not videos and not audios:
        mode = "text"
    elif videos or audios or count > 2:
        mode = "reference"
    elif count == 2:
        mode = "pair" if caps["pair"] and choice != "reference" else "reference"
    else:
        mode = "last" if choice == "last" else "first"
    if not isinstance(choice, str) or not isinstance(ratio, str):
        raise Fail(400, "请重新选择图片用途和画幅。")
    if choice and choice != mode:
        raise Fail(400, "该模型无法按所选方式使用这些素材，请调整素材或切换模型。")
    if mode == "text" and not caps["text"]:
        raise Fail(400, "请先选择一张图片，或换用支持文生视频的模型。")
    if mode == "last" and not caps["last"]:
        raise Fail(400, "当前模型不支持单独使用尾帧。")
    if count > caps["images"]:
        raise Fail(400, f"当前模型最多支持 {caps['images']} 张图片，请移除多余图片或切换模型。")
    for n, key, label in ((videos, "videos", "视频"), (audios, "audios", "音频")):
        if n > caps[key]:
            raise Fail(400, f"当前模型最多支持 {caps[key]} 个参考{label}。" if caps[key] else
                       f"当前模型不支持参考{label}，请移除或切换模型。")
    if audios and not count and not videos and caps.get("audio_needs_visual"):
        raise Fail(400, "该模型的音频需要搭配图片或视频。")
    key = "text_ratios" if mode == "text" else "ratios" if mode == "first" else "ref_ratios"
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
    model = row.get("model", "").lower()
    if kind == "media-task":
        if model == "minimax-h3":
            row.update(min_s=4, max_s=15, resolutions=["768p", "2k"])
        else:
            row.update(min_s=2, max_s=15, resolutions=["720p", "480p", "1080p"])
    elif kind == "videos-json":
        row.update(min_s=1, max_s=15, resolutions=["768p"] if model.startswith("minimax-h3") else ["720p"])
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
    if kind in ("grok", "videos-json", "media-task"):
        return root + "/v1"
    root = root.removesuffix("/contents/generations/tasks")
    path = urlsplit(root).path
    if path.endswith("/v3"):
        return root
    return root + ("/v3" if path.endswith("/api") else "/api/v3")


def task_path(kind):
    if kind == "media-task":
        return "/media/tasks"
    return "/contents/generations/tasks" if kind == "seedance" else "/videos"


# JSON 中两处携带同一张 Base64 首帧，给常见的 2 MiB 请求上限预留提示词空间。
JSON_FRAME_LIMIT = 640 * 1024


def frame_bytes(kind, path):
    raw = Path(path).read_bytes()
    if kind != "videos-json" or len(raw) <= JSON_FRAME_LIMIT:
        return raw
    from PIL import Image

    with Image.open(BytesIO(raw)) as source:
        frame = source.convert("RGB")
    while True:
        for quality in (92, 86, 80):
            buf = BytesIO()
            frame.save(buf, "JPEG", quality=quality, optimize=True)
            if buf.tell() <= JSON_FRAME_LIMIT:
                return buf.getvalue()
        frame.thumbnail(tuple(max(1, n * 3 // 4) for n in frame.size), Image.Resampling.LANCZOS)


def generate(root, row, spec):
    kind = row["kind"]
    endpoint = base(root, kind) + task_path(kind)
    mode = spec.get("mode", "first")
    paths = ([spec["image"]] if spec.get("image") else []) + list(spec.get("refs", []))
    if needs_public_frame(row):
        images = spec.get("image_urls") or ([spec["frame_url"]] if paths else [])
    else:
        images = ["data:image/jpeg;base64," + base64.b64encode(frame_bytes(kind, path)).decode("ascii") for path in paths]
    first = images[0] if images else None
    size = spec.get("resolution") or (row.get("resolutions") or ["720p"])[0]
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
    if kind == "media-task":
        task = data.get("task") if isinstance(data.get("task"), dict) else {}
        content = task.get("content")
        direct = content.get("url") if isinstance(content, dict) else None
        return {**data, **task, "task_id": data.get("task_id") or task.get("id"),
                "video_url": media_result(data) or direct or data.get("video_url")}
    if kind == "videos-json":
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
