"""分镜与画布共用卡片。镜头顺序、采用版和衔接快照独立于自由故事条。"""
import re

import board_graph
from basics import Fail

FIELDS = {"name": 80, "group": 48, "framing": 80, "camera": 300, "action": 1000,
          "audio": 500, "dialogue": 1000, "props": 500, "imagePrompt": 5000, "videoPrompt": 5000}
KINDS = {"images": {"image"}, "videos": {"video"}, "inputs": {"character", "scene", "text", "image"}}
ID = re.compile(r"[a-z0-9]{6,16}")


def validate(raw, cards, limit):
    if not isinstance(raw, list) or len(raw) > limit:
        raise Fail(400, f"分镜时间线最多支持 {limit} 个镜头。")
    items = {c["id"]: c for c in cards}
    shots, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise Fail(400, "分镜格式有误。")
        key = item.get("id")
        if not isinstance(key, str) or not ID.fullmatch(key) or key in seen:
            raise Fail(400, "镜头编号不正确或重复。")
        seen.add(key)
        seconds = item.get("seconds", 5)
        if type(seconds) is not int or not 1 <= seconds <= 60:
            raise Fail(400, "分镜时长应为 1 到 60 秒的整数。")
        shot = {"id": key, "seconds": seconds, "config": board_graph.config(item.get("config", {}))}
        for field, maximum in FIELDS.items():
            text = item.get(field, "")
            if not isinstance(text, str) or len(text) > maximum:
                raise Fail(400, "分镜文字格式或长度不正确。")
            shot[field] = text
        for field, kinds in KINDS.items():
            ids = item.get(field, [])
            if (not isinstance(ids, list) or not all(isinstance(i, str) and i in items
                    and items[i]["type"] in kinds for i in ids) or len(ids) != len(set(ids))):
                raise Fail(400, "分镜引用已失效，请从当前画布选择对应类型的素材。")
            shot[field] = ids
        for field in ("image", "video"):
            selected = item.get(field)
            if selected is not None and selected not in shot[field + "s"]:
                raise Fail(400, "采用版必须在该镜头的候选列表内。")
            shot[field] = selected
        # 每张提取的首帧保留当时的前镜与成片，即使之后改用其他候选图。
        bridges = item.get("bridges", {})
        if not isinstance(bridges, dict):
            raise Fail(400, "衔接记录格式不正确。")
        shot["bridges"] = {}
        for image, link in bridges.items():
            if (image not in shot["images"] or not isinstance(link, dict) or
                    not all(isinstance(link.get(k), str) for k in ("shot", "job")) or
                    not ID.fullmatch(link["shot"]) or link["shot"] == key or
                    not re.fullmatch(r"[a-f0-9]{24}", link["job"])):
                raise Fail(400, "首帧衔接记录无效。")
            shot["bridges"][image] = {"shot": link["shot"], "job": link["job"]}
        shots.append(shot)
    return shots


def remove_cards(shots, gone):
    cleaned = []
    for original in shots:
        shot = dict(original)
        for field in KINDS:
            shot[field] = [k for k in shot[field] if k not in gone]
        for field in ("image", "video"):
            if shot[field] in gone:
                shot[field] = None
        shot["bridges"] = {k: v for k, v in shot["bridges"].items() if k not in gone}
        cleaned.append(shot)
    return cleaned


def plan(board, profiles, key, operation):
    shot = next((s for s in board.get("shots", []) if s["id"] == key), None)
    if not shot or operation not in ("image", "video"):
        raise Fail(400, "请先选择分镜和生成方式。")
    video = operation == "video"
    cards = {c["id"]: c for c in board["cards"]}
    source = cards[shot["image"]] if video and shot["image"] else {"type": "generate"}
    # 虚拟节点仅用于复用输入解析，不把首帧上已执行过的旧连线再次传入。
    node = {**source, "id": "@shot", "config": shot["config"]}
    preview = {**board, "cards": [*cards.values(), node], "links": [[i, "@shot"] for i in shot["inputs"]]}
    labels = [("framing", "景别"), ("props", "道具"), ("action", "动作")]
    if video:
        labels.extend([("camera", "运镜"), ("dialogue", "对白"), ("audio", "声音")])
    parts = [label + " " + shot[field].strip() for field, label in labels if shot[field].strip()]
    parts.append(shot[operation + "Prompt"].strip())
    result = board_graph.plan(preview, profiles, "@shot", operation, "\n".join(parts).strip())
    if video and not source.get("asset") and result["sources"]:
        source = {"asset": result["sources"].pop(0)}
    result.update(shot=key, node=shot["image"] if video else None, seconds=shot["seconds"],
                  first=source.get("asset"), operation=operation)
    return result


def timeline(board, reviewed=False):
    shots = board.get("shots", [])
    if not shots:
        raise Fail(400, "分镜时间线还是空的。")
    gaps = [f"{i:02}" for i, shot in enumerate(shots, 1) if not shot["video"]]
    if gaps:
        raise Fail(400, "以下分镜尚未采用视频：" + "、".join(gaps))
    cards = {c["id"]: c for c in board["cards"]}
    stale = []
    for i, shot in enumerate(shots):
        video = cards[shot["video"]]
        bridge = shot["bridges"].get(video.get("from")) or shot["bridges"].get(shot["image"])
        if bridge and (not i or shots[i-1]["id"] != bridge["shot"] or
                       cards[shots[i-1]["video"]]["job"] != bridge["job"]):
            stale.append(f"{i+1:02}")
    if stale and not reviewed:
        raise Fail(409, "请复核以下分镜的前镜衔接：" + "、".join(stale))
    return [shot["video"] for shot in shots]
