"""任务式视频站：先查 /api/v1/capabilities，再向 /api/v1/jobs 提交，图片先传到 /api/v1/assets。

没有“模型”这个概念，整站当成一个视频模型，画质档位当成清晰度；会画图的站另有一个图片模型。
没有首帧时，用它自己的画图接口先画一张，所以也能只写文字出片。
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait as wait_for_futures
from pathlib import Path

import channels
import media
from job_site import SHAPES, WORDS, site


_taken, _lock = {}, threading.Lock()


def _claim(row, ident):
    """同一个站的任务号只能认领一次，只记近期的。调用者持有 _lock。"""
    key = (site(row["base_url"]), ident)
    if not isinstance(ident, str) or not ident or key in _taken:
        return False
    _taken[key] = None
    if len(_taken) > 4096:
        del _taken[next(iter(_taken))]
    return True


def capabilities(row, http):
    code, data = http.request("GET", site(row["base_url"]) + "/capabilities", channels.headers_for(row), timeout=20)
    return code, data


def _call(row, http, method, path, body=None, form=None, timeout=60):
    code, data = http.request(method, site(row["base_url"]) + path, channels.headers_for(row), body, timeout=timeout, form=form)
    if not 200 <= code < 300 or not isinstance(data, dict):
        channels.refuse(code, data)
    return data


def upload(row, http, name, content, mime="image/jpeg", wait=None):
    """传图不占额度，线路不稳时多试几次。卡住的早点换一条连接，不干等。"""
    for again in range(8):
        try:
            data = _call(row, http, "POST", "/assets", form=[("image", name, mime, content)], timeout=30 + len(content) // 50000)
            return str(data["id"])
        except channels.Unreachable:
            (wait or http.sleep)(min(5, again + 1))
    raise channels.ApiFail("素材没有传上去，线路不稳。这条还没有提交，不会扣费，可以直接重试。")


def draw(row, http, words, shape="wide", like=(), wait=None, timeout=900):
    """画一张图，返回素材编号。"""
    task = _call(row, http, "POST", "/pictures", {"words": words[:WORDS], "kind": "first", "shape": shape,
                                                  **({"like": list(like)} if like else {})})
    end, lost = time.monotonic() + timeout, 0
    while task.get("status") in ("queued", "running"):
        if time.monotonic() > end:
            raise channels.ApiFail("服务商画图等得太久，已停止等待。请到服务商那边查看结果。")
        (wait or http.sleep)(min(15, max(2, task.get("poll_after_s") or 5)))
        try:
            task, lost = _call(row, http, "GET", "/pictures/" + str(task["id"])), 0
        except channels.ApiFail:
            lost += 1
            if lost > 20:
                raise
    if task.get("status") != "done" or not task.get("asset"):
        raise channels.Rejected(task.get("error") or "服务商没有画成这张图。")
    return str(task["asset"])


def _prepare(spec, calls):
    """只用于不扣费的请求。取消时不等待卡住的连接，也不再启动后续请求。"""
    pool = ThreadPoolExecutor(3)
    try:
        futures = []
        for call, args in calls:
            if spec["stop"]():
                raise channels.ApiFail("这条已经取消。")
            futures.append(pool.submit(call, *args))
        while wait_for_futures(futures, timeout=0.25).not_done:
            if spec["stop"]():
                raise channels.ApiFail("这条已经取消。")
        return [future.result() for future in futures]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _assets(row, spec, http, wait):
    """视频排队时复用上传结果和已经扣过画图额度的首帧。"""
    from io import BytesIO

    from PIL import Image

    if not spec.get("image"):
        spec["on_send"]()           # 画图也占对方的额度，从这里起算已经开始
        spec["on_phase"]("drawing")
        first = draw(row, http, spec["prompt"], SHAPES.get(spec.get("ratio"), "wide"), wait=wait)
        spec["on_phase"]("preparing")
        return [("from_asset", first)]
    more = [(f"ref{i}.jpg", Path(p).read_bytes()) for i, p in enumerate(spec["refs"], 1)]
    with Image.open(spec["image"]) as img:
        buf = BytesIO()
        media.fit_image(img, (spec["width"], spec["height"])).save(buf, "JPEG", quality=95, subsampling=0)
    files = [("first.jpg", buf.getvalue()), *more]
    first, *more = _prepare(spec, [(upload, (row, http, name, content, "image/jpeg", wait)) for name, content in files])
    fields = [("from_asset", first)]
    if more and spec.get("mode") == "pair":
        fields.append(("tail_asset", more[0]))
    elif more:
        fields.append(("ref_assets", ",".join(more)))
    return fields


def order(row, spec, http, wait):
    """提交一条视频，返回对方的答复。"""
    known = channels.video.known(row) or {}
    tiers = known.get("tiers") or {}
    size = spec.get("resolution")
    if size and size not in tiers:
        raise channels.Rejected("无法确认所选的画质档位，请刷新模型目录再试。")
    tier = tiers.get(size) or next(iter(tiers.values()), "standard")
    fields = [("prompt", spec["prompt"]), ("tier", tier), ("seconds", str(spec["seconds"])), ("private", "1")]
    if "job_assets" not in spec:
        spec["job_assets"] = _assets(row, spec, http, wait)
    fields.extend(spec["job_assets"])
    before, = _prepare(spec, [(_mine, (row, http))])
    if spec["stop"]():
        raise channels.ApiFail("这条已经取消。")
    spec["on_send"]()
    try:
        data = _call(row, http, "POST", "/jobs", form=[(k, None, None, v.encode()) for k, v in fields], timeout=90)
        with _lock:
            _claim(row, data.get("id"))
        return data
    except channels.Unreachable as e:
        if not e.sent:
            raise
        # 没等到回音：去对方的任务列表里核对，不盲目重新下单
        for pause in (4, 10, 20) if before is not None else ():
            wait(pause)
            now = _mine(row, http)
            with _lock:
                found = [j for j in (now or {}).values() if j["id"] not in before
                         and (site(row["base_url"]), j["id"]) not in _taken
                         and j.get("tier") == tier and j.get("seconds") == spec["seconds"]]
                if len(found) == 1 and _claim(row, found[0]["id"]):
                    return found[0]
        raise channels.ApiFail("提交时连接断了，无法确定对应的任务。请先到服务商那边核对，再决定要不要重做。") from None


def _mine(row, http):
    try:
        rows = _call(row, http, "GET", "/jobs?limit=50").get("jobs") or []
        return {j["id"]: j for j in rows if isinstance(j, dict) and isinstance(j.get("id"), str)}
    except channels.ApiFail:
        return None


def picture(row, http, prompt, sources, ratio=""):
    """当图片模型用：返回图片内容。"""
    like = [upload(row, http, f"ref{i}{p.suffix}", p.read_bytes(), "image/png" if p.suffix == ".png" else "image/jpeg")
            for i, p in enumerate(sources, 1)]
    shape = {"4:3": "wide", "3:4": "tall"}.get(ratio) or SHAPES.get(ratio, "wide")
    asset = draw(row, http, prompt, shape, like)
    url = site(row["base_url"]) + "/assets/" + asset
    for again in range(4):
        try:
            code, _, raw = http.download(url, url, channels.headers_for(row))
            if code == 200:
                return raw
        except channels.Unreachable:
            pass
        http.sleep(2 * (again + 1))
    raise channels.ApiFail("图片画好了，但没有下载下来。请到服务商那边查看。")
