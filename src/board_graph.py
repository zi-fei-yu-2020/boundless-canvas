"""自由画布的持久化约束与有序输入。来源线与可编辑输入线分开。"""
from basics import Fail
from library import profile_version

SOURCES = {"text", "character", "scene", "image"}
TARGETS = {"generate", "image"}
PROFILES = {"character", "scene"}
FIELDS = {"prompt": 2000, "negative": 1000, "style": 200, "ratio": 10, "videoSize": 24,
          "textModel": 100, "imageModel": 100, "videoModel": 100}


def config(value):
    if not isinstance(value, dict) or value.keys() - FIELDS.keys():
        raise Fail(400, "画布设置格式有误。")
    result = {}
    for name, raw in value.items():
        if not isinstance(raw, str) or len(raw) > FIELDS[name]:
            raise Fail(400, "请检查画布设置的内容和长度。")
        if raw.strip():
            result[name] = raw.strip()
    if result.get("ratio", "") not in ("", "1:1", "16:9", "9:16", "3:4", "4:3"):
        raise Fail(400, "请选择可用的画面比例。")
    return result


def validate(cards, body):
    index = {c["id"]: c for c in cards}
    edges, cast = body.get("links", []), body.get("cast", [])
    if not isinstance(edges, list) or len(edges) > 800:
        raise Fail(400, "请检查连线数量。")
    if (not isinstance(cast, list) or not all(isinstance(k, str) and k in index
            and index[k]["type"] in PROFILES for k in cast) or len(set(cast)) != len(cast)):
        raise Fail(400, "请重新选择当前画布上的角色或场景。")
    seen, counts = set(), {}
    parents = {k: ([v["from"]] if v["from"] else []) for k, v in index.items()}
    for edge in edges:
        if not isinstance(edge, list) or len(edge) != 2 or not all(isinstance(k, str) and k in index for k in edge):
            raise Fail(400, "输入和目标必须在同一张画布上。")
        a, b = edge
        if index[a]["type"] not in SOURCES or index[b]["type"] not in TARGETS:
            raise Fail(400, "请从文本、角色、场景或图片连到生图节点或图片。")
        if (a, b) in seen:
            raise Fail(400, "不能重复连接。")
        seen.add((a, b))
        counts[b] = counts.get(b, 0) + 1
        if counts[b] > 16:
            raise Fail(400, "单个节点最多连接 16 个输入。")
        parents[b].append(a)

    done, visiting = set(), set()

    def check(k):
        if k in visiting:
            raise Fail(400, "这条连线会形成循环，请更换输入。")
        if k in done:
            return
        visiting.add(k)
        for parent in parents[k]:
            check(parent)
        visiting.remove(k)
        done.add(k)

    for key in index:
        check(key)
    return {"schema": 2, "settings": config(body.get("settings", {})), "links": edges, "cast": cast}


def plan(board, profiles, target, operation, draft):
    """只读，固定来源版本。每个输入只取一次，按连线顺序加入。"""
    cards = {c["id"]: c for c in board["cards"]}
    node = cards.get(target) if isinstance(target, str) else None
    if not node or node["type"] not in TARGETS and not (node["type"] == "text" and operation == "video") or operation not in ("image", "video"):
        raise Fail(400, "请选择图片或生图节点。")
    if not isinstance(draft, str) or len(draft) > 5000:
        raise Fail(400, "请检查节点提示词。")
    settings = {**board.get("settings", {}), **node.get("config", {})}
    ids = list(dict.fromkeys([*board.get("cast", []), *(a for a, b in board.get("links", []) if b == target)]))
    refs, parts = [], []
    if node["type"] == "image" and operation == "image":
        refs.append(node["asset"])
    for key in ids:
        c = cards[key]
        if c["type"] in PROFILES:
            version = profile_version(profiles, board["owner"], c["profile"], c["profile_rev"])
            label = "角色" if c["type"] == "character" else "场景"
            parts.append(label + " " + version["name"] + " " + version["description"])
            refs.extend(version["refs"])
        elif c["type"] == "image":
            refs.append(c["asset"])
        elif c.get("text"):
            parts.append(c["text"])
    if draft.strip():
        parts.append(draft.strip())
    for field, label in (("prompt", "补充要求"), ("style", "风格"), ("ratio", "构图比例"), ("negative", "避免")):
        if field in settings and not (field == "ratio" and operation == "video"):
            parts.append(label + " " + settings[field])
    prompt = "\n".join(parts)
    if len(prompt) > 5000:
        raise Fail(400, "合并后超过 5000 字，请精简节点或项目设定。")
    sources = list(dict.fromkeys(refs))
    if operation == "video" and node["type"] == "image":
        sources = [aid for aid in sources if aid != node["asset"]]
    return {"prompt": prompt, "sources": sources, "nodes": ids, "revision": board["rev"], "size": settings.get("videoSize", ""),
            "ratio": settings.get("ratio", "") if operation == "image" else "",
            "model": settings.get(operation + "Model", ""), "node": target, "board": board["id"]}
