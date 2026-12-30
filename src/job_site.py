"""任务式视频站的能力说明和答复格式，不联网。请求部分在 job_api。

这种站先查 /api/v1/capabilities，再向 /api/v1/jobs 提交。没有“模型”的概念，整站当成一个视频模型，
画质档位当成清晰度；会画图的站另有一个图片模型。
"""
KIND = "job-api"
DRAW = "job-draw"
VIDEO_MODEL, IMAGE_MODEL = "h3-video", "h3-draw"
SHAPES = {"16:9": "wide", "9:16": "tall", "1:1": "square"}
WORDS = 1000                # 画图描述的上限


def site(url):
    return url.rstrip("/").removesuffix("/api") + "/api/v1"


def ability(data):
    """把能力说明翻成 abilities 的格式。不是这种站就返回 None。"""
    if not isinstance(data, dict) or not isinstance(data.get("limits"), dict) or not isinstance(data.get("tiers"), list):
        return None
    limits, sizes = data["limits"], {}
    for tier in data["tiers"]:
        if not isinstance(tier, dict) or not isinstance(tier.get("id"), str):
            continue
        sides = [min(s["width"], s["height"]) for s in tier.get("shapes") or []
                 if isinstance(s, dict) and type(s.get("width")) is int and type(s.get("height")) is int]
        sizes[f"{min(sides, default=768)}p · {str(tier.get('label') or tier['id'])[:10]}"] = tier["id"]
    times = [t for t in limits.get("lengths") or [] if type(t) is int and 1 <= t <= 60]
    if not sizes or not times:
        return None
    refs = limits.get("refs") if type(limits.get("refs")) is int else 0
    draw = data.get("draw") if isinstance(data.get("draw"), dict) else {}
    return dict(raw=[KIND], text=bool(draw.get("enabled")), first=True, pair="refs_with_tail" in limits, reference=refs > 0,
                images=1 + refs, videos=0, audios=0, need_video=False, ratios=[], text_ratios=list(SHAPES),
                sizes=list(sizes), size=next(iter(sizes)), tiers=sizes, times=sorted(times),
                draw_refs=draw.get("refs") if type(draw.get("refs")) is int else 0)


def left(data):
    """今天还剩几份，没有上限时返回 None。"""
    quota = data.get("quota") if isinstance(data, dict) else None
    value = quota.get("remaining") if isinstance(quota, dict) else None
    return value if type(value) is int else None


def reply(data):
    made = data.get("media") if isinstance(data.get("media"), dict) else {}
    return {"id": data.get("id"), "status": data.get("status"), "progress": data.get("progress_pct"),
            "video_url": made.get("video") if data.get("status") == "done" else None,
            "error_message": data.get("error"), "eta": data.get("remaining_s")}
