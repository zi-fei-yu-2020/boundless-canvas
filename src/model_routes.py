"""按供应商的目录、地址和模型名推荐调用方式。这里只做匹配，不提交生成请求。"""
import re
from urllib.parse import urlsplit

import channels
from basics import Fail
from video_protocols import GROK_HOSTS, MOXING

FAST = {channels.FAST_SITE, "https://fastaitoken.com", channels.FAST_VIDEO}
VIDEO = re.compile(r"video|seedance|hailuo|minimax[-_]h[0-9]|sora|kling|veo[-_.0-9]|vidu|(?:^|[-_.])(?:t2v|i2v|r2v)(?:$|[-_.])|海螺")
IMAGE = re.compile(r"image|imagen|dall[-_]?e|seedream|nano[-_ ]?banana|flux|stable[-_]diffusion|midjourney|文生图")
OTHER = re.compile(r"embed|rerank|whisper|moderation|(?:^|[-_/])(tts|asr|audio|realtime)(?:[-_/]|$)")
TEXT = re.compile(r"gpt|claude|gemini|deepseek|grok|qwen|kimi|glm|llama|mistral|minimax[-_]m|doubao|chat|^o[134]|^hy4(?:$|-)")
ENDPOINTS = {
    "/media/generations": ("video", "media-task"), "/videos/generations": ("video", "grok"),
    "/videos": ("video", "videos-json"), "/contents/generations/tasks": ("video", "seedance"),
    "/images/edits": ("image", "images-multi"), "/images/generations": ("image", "images-multi"),
    "/chat/completions": ("text", "chat"), "/responses": ("text", "responses"),
    "/messages": ("text", "messages"),
}


def default_auth(protocol):
    return {"messages": "x-api-key", "gemini": "x-goog-api-key"}.get(protocol, "bearer")


def native(url):
    host = urlsplit(url).hostname or ""
    if host == "generativelanguage.googleapis.com" or url.endswith("/v1beta"):
        return "gemini"
    if host == "api.anthropic.com":
        return "messages"
    if host.endswith((".volces.com", ".bytepluses.com")) or url.endswith(("/api/v3", "/contents/generations/tasks")):
        return "seedance"
    return "chat"


def category_of(mid, meta):
    if mid in ("minimax-h3-context-ir", "minimax-h3-regeneration") or mid.endswith(("-t2v", "-videoedit", "-video-edit")):
        return "other"  # 只有文字、原视频或上下文输入，无法走本站的首帧生成。
    for field in ("output_modalities", "category", "type", "model_type", "capability", "modalities"):
        value = meta.get(field)
        if isinstance(value, dict):
            value = value.get("output")
        if isinstance(value, str):
            value = [value]
        if isinstance(value, list):
            for kind in ("video", "image", "text"):
                if any(isinstance(v, str) and v.lower().split("_")[0] == kind for v in value):
                    return kind
    if VIDEO.search(mid):
        return "video"
    if IMAGE.search(mid):
        return "image"
    if OTHER.search(mid):
        return "other"
    return "text" if TEXT.search(mid) else ""


def route(url, model, category="", *, meta=None, source=""):
    """只接受本地支持的协议，不使用目录提供的主机、地址或鉴权头。"""
    host = urlsplit(url).hostname or ""
    mid = model.strip().lower()
    meta = meta or {}
    endpoints = (meta.get("supported_endpoints") or meta.get("endpoints") or meta.get("endpoint")
                 or meta.get("supported_endpoint_types") or [])
    if isinstance(endpoints, str):
        endpoints = [endpoints]
    hint = next(((kind, proto) for path, (kind, proto) in ENDPOINTS.items()
                 if isinstance(endpoints, list) and any(isinstance(x, str) and x.rstrip("/").endswith(path)
                                                       for x in endpoints)), None)
    if source == "gateway":
        category = "video"
    if not category and mid.startswith("ep-") and native(url) == "seedance":
        category = "video"
    kind = category or category_of(mid, meta) or (hint[0] if hint else "")
    if not kind or kind == "other":
        return {"category": kind}
    if kind == "video":
        if url in FAST:
            protocol = "fastai-video"
        elif source == "gateway":
            protocol = "gateway"
        elif host in MOXING:
            protocol = "media-task"
        elif host in GROK_HOSTS:
            protocol = "grok"
        elif native(url) == "seedance":
            protocol = "seedance"
        elif hint and hint[0] == kind:
            protocol = hint[1]
        else:
            protocol = "videos-json"
    elif kind == "image":
        if native(url) == "gemini" or source == "gemini":
            protocol = "gemini"
        elif host in MOXING and mid.startswith("wan2.7-image"):
            protocol = "wan-image"
        else:
            # Images 的文生图、单图和多图编辑共用一条配置，按实际输入选择端点。
            protocol = "images-multi"
    elif kind == "text":
        if native(url) in ("messages", "gemini") or source in ("messages", "gemini"):
            protocol = source if source in ("messages", "gemini") else native(url)
        elif hint and hint[0] == kind:
            protocol = hint[1]
        else:
            protocol = "chat"
    else:
        raise Fail(400, "请选择文字、图片或视频。")
    return {"category": kind, "protocol": protocol, "auth": default_auth(protocol)}
