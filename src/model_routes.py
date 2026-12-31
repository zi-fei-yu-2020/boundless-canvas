"""按供应商的目录、地址和模型名推荐调用方式。这里只做匹配，不提交生成请求。"""
import re
from urllib.parse import urlsplit

import abilities
import channels
import job_site
from basics import Fail
from video_protocols import GROK_HOSTS, MOXING, OPENAI_HOSTS

FAST = {channels.FAST_SITE, "https://fastaitoken.com", channels.FAST_VIDEO}
VIDEO = re.compile(r"video|seedance|hailuo|minimax[-_]h[0-9]|sora|kling|veo[-_.0-9]|vidu|(?:^|[-_.])(?:t2v|i2v|r2v)(?:$|[-_.])|海螺")
IMAGE = re.compile(r"image|imagen|dall[-_]?e|seedream|nano[-_ ]?banana|flux|stable[-_]diffusion|midjourney|文生图")
OTHER = re.compile(r"embed|rerank|whisper|moderation|(?:^|[-_/])(tts|asr|audio|realtime)(?:[-_/]|$)")
SEES = re.compile(r"gpt-(?:4o|4\.1|[5-9])|^o[34]|claude|gemini|(?:^|[-_/])(?:vl|vision|omni)|-vl|4v|5v|grok-[2-9]|pixtral|doubao.*(?:vision|seed)|kimi-k|step-\d+v|minimax-m[3-9]")
TOOLS = re.compile(r"^gpt-image|^chatgpt-image|^dall-e-2$")
TO_VIDEO = re.compile(r"to[-_ ]?video|[-_]?2video|t2v|i2v|r2v|video[-_ ]?gen")
TO_IMAGE = re.compile(r"to[-_ ]?image|t2i|i2i|image[-_ ]?(?:gen|edit)")
TEXT = re.compile(r"gpt|claude|gemini|deepseek|grok|qwen|kimi|glm|llama|mistral|minimax[-_]m|doubao|chat|^o[134]|^hy4(?:$|-)")
ENDPOINTS = {
    "/media/generations": ("video", "media-task"), "/videos/generations": ("video", "grok"),
    "/video/generations": ("video", "video-generations"),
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
    if mid in ("minimax-h3-context-ir", "minimax-h3-regeneration") or mid.endswith(("-videoedit", "-video-edit")):
        return "other"  # 只有原视频或上下文输入，本站没有对应的入口。
    if set((abilities.normalize(meta) or {}).get("raw", [])) - {"text", "image"}:
        return "video"  # 写明了文生视频、首尾帧这些方式的，一定是视频模型
    for field in ("output_modalities", "category", "kind", "type", "model_type", "task", "capability", "capabilities", "modalities", "tags"):
        value = meta.get(field)
        if isinstance(value, dict):
            value = value.get("output") or [k for k, on in value.items() if on is True]
        if isinstance(value, str):
            value = [value]
        words = [v.lower() for v in value if isinstance(v, str)] if isinstance(value, list) else []
        # 「文生视频」「图生视频」说的是产出，不能只看开头那个词
        if any(TO_VIDEO.search(w) for w in words):
            return "video"
        if any(TO_IMAGE.search(w) for w in words):
            return "image"
        kinds = {kind for kind in ("video", "image", "text") for w in words if re.split(r"[-_ ]", w)[0] == kind}
        if len(kinds) == 1 or kinds and field == "output_modalities":
            return next(kind for kind in ("video", "image", "text") if kind in kinds)
        # 同时写了几种，多半是能输入什么，交给模型名判断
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
    if source in (job_site.KIND, job_site.DRAW) or mid in (job_site.VIDEO_MODEL, job_site.IMAGE_MODEL):
        drawing = source == job_site.DRAW or mid == job_site.IMAGE_MODEL
        return {"category": "image" if drawing else "video", "protocol": job_site.DRAW if drawing else job_site.KIND, "auth": "bearer"}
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
        elif host in OPENAI_HOSTS:
            protocol = "openai-video"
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
    return {"category": kind, "protocol": protocol, "auth": default_auth(protocol), "tools": tools_of(kind, protocol, mid, meta)}


def tools_of(kind, protocol, mid, meta):
    """常见模型的附加能力，添加时替用户勾好。"""
    if kind == "text":
        inputs = meta.get("input_modalities") or (meta.get("architecture") or {}).get("input_modalities") if isinstance(
            meta.get("architecture") or {}, dict) else None
        if isinstance(inputs, list) and inputs:
            return "vision" if "image" in inputs else ""
        return "vision" if SEES.search(mid) else ""
    if kind == "image" and protocol == "images-multi" and TOOLS.search(mid.split("/")[-1]):
        return "cutout,inpaint,outpaint"
    return ""


def profile(mid, choice, meta):
    """只保留本站能解释的能力，忽略外部返回的 URL、请求头和自由文本。"""
    out = {"id": mid, **{k: choice[k] for k in ("category", "protocol", "auth") if k in choice}}
    caps = meta.get("capabilities")
    data = {**meta, **caps} if isinstance(caps, dict) else meta
    flags = {"vision": ("vision", "supports_vision"), "structured": ("structured_output", "structured_outputs", "json_schema"),
             "inpaint": ("inpaint", "inpainting"), "outpaint": ("outpaint", "outpainting"),
             "cutout": ("cutout", "background_removal"), "upscale": ("upscale", "super_resolution"),
             "edit": ("image_editing", "image_to_image", "supports_editing"),
             "generate": ("text_to_image", "supports_generation")}
    for name, aliases in flags.items():
        for field in aliases:
            if type(data.get(field)) is bool:
                out[name] = data[field]
                break
    inputs = data.get("input_modalities")
    if isinstance(inputs, list) and inputs:
        if choice["category"] == "text":
            out.setdefault("vision", "image" in inputs)
        if choice["category"] == "image":
            out.setdefault("edit", "image" in inputs)
    params = data.get("supported_parameters")
    if isinstance(params, list) and "response_format" in params:
        out.setdefault("structured", True)
    for name in ("max_reference_images", "max_input_images", "max_images"):
        if type(data.get(name)) is int and 0 <= data[name] <= 100:
            out["max_refs"] = min(4, data[name])
            break
    for name in ("max_image_bytes", "max_file_size_bytes", "max_input_bytes"):
        if type(data.get(name)) is int and 0 < data[name] <= 1024**3:
            out["file_bytes"] = data[name]
            break
    if choice["category"] == "image":
        out["ratios"] = (abilities.normalize(data) or {}).get("ratios", [])
    return out
