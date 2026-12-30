"""个人供应商和模型共用加密存储，在编辑界面按凭据分组，地址相同的账号也相互独立。"""
import uuid
from urllib.parse import urlsplit

import channels
import personal
import model_routes
import video_protocols as video
from basics import Fail


def workspace(settings):
    """以统一的模型结构编辑旧接口。保留 personal 标识，旧任务、默认值和画布引用继续有效。"""
    bindings = dict(settings.get("bindings", {}))
    credentials = dict(settings.get("credentials", {}))
    suppliers = dict(settings.get("suppliers", {}))
    old = settings.get("channel")
    if old:
        cid = old.get("credential", "legacy-" + old["revision"])
        credentials[cid] = old["api_key"]
        url = channels.root(old)
        bindings["personal"] = {
            **{k: v for k, v in old.items() if k != "api_key"},
            "id": "personal", "name": old.get("name") or old["model"], "category": "video",
            "credential": cid, "base_url": url,
            "protocol": old.get("protocol") or ("fastai-video" if url == channels.FAST_VIDEO else "gateway"),
        }
    # 旧表单分别录入相同凭据时合成一组。已经独立保存的供应商不自动合并。
    inferred = {}
    for row in bindings.values():
        cid = row["credential"]
        if cid not in suppliers:
            url = row["base_url"]
            if row["id"] == "personal" and old["base_url"] in FAST_URLS:
                url = old["base_url"]
            group = (url, credentials[cid])
            if group in inferred:
                bindings[row["id"]] = {**row, "credential": inferred[group]}
                continue
            inferred[group] = cid
            host = urlsplit(row["base_url"]).hostname or "个人供应商"
            label = "FastAI" if channels.is_fast(row["base_url"]) else host[:36]
            name = label
            names = {s["name"] for s in suppliers.values()}
            index = 2
            while name in names:
                name = f"{label} {index}"
                index += 1
            suppliers[cid] = dict(id=cid, name=name, base_url=url, revision=cid, inferred=True)
    return {**settings, "bindings": bindings, "suppliers": suppliers,
            "credentials": {cid: credentials[cid] for cid in suppliers}}


def public_name(settings, row):
    # 只公开原来已展示的名称，不向共享用户返回从地址推断的名称。
    vendor = settings.get("suppliers", {}).get(row.get("credential"))
    return vendor["name"] if vendor and not vendor.get("inferred") else ""


def display_name(settings, row, fallback):
    name = public_name(settings, row)
    return name + " · " + fallback if name else fallback


def persist(store, user, settings, changes):
    """未编辑的旧网关保留原始参数和已验证的能力，避免影响正在续查的订单。"""
    bindings = dict(changes["bindings"])
    old = bindings.pop("personal", None)
    channel = None
    if old:
        previous = settings["bindings"]["personal"]
        key = changes["credentials"][old["credential"]]
        channel = {**settings["channel"], "credential": old["credential"]}
        if old != previous:
            if not channel.get("protocol") and {**previous, "revision": old["revision"]} == old:
                # 只换密钥时，原网关继续按原来的方式查询模型能力。
                channel.update(api_key=key, revision=old["revision"])
                channel.pop("checked", None)
            else:
                channel = {**old, "api_key": key}
    suppliers = changes.get("suppliers", settings["suppliers"])
    store.update(user, **{**changes, "channel": channel, "bindings": bindings, "suppliers": suppliers})


def model_input(settings, body):
    """模型弹窗只指定本人的供应商编号，服务端决定目标地址和凭据。"""
    if "supplier_id" not in body:
        return body
    ident = body["supplier_id"]
    supplier = settings.get("suppliers", {}).get(ident) if isinstance(ident, str) else None
    if not supplier or supplier["revision"] != body.get("supplier_revision"):
        raise Fail(409, "供应商已变更，请刷新后重新选择。")
    return {**body, "base_url": supplier["base_url"], "api_key": "", "reuse": ""}


def update(settings, body, delete=False, *, admin=False):
    if any(not isinstance(value, str) for value in body.values()):
        raise Fail(400, "请检查供应商配置。")
    vendors = dict(settings["suppliers"])
    bindings = dict(settings["bindings"])
    credentials = dict(settings["credentials"])
    ident = body.get("id", "")
    old = vendors.get(ident)
    if (ident or delete) and (not old or old["revision"] != body.get("revision")):
        raise Fail(409, "供应商已变更，请刷新后重试。")
    linked = [m for m in bindings.values() if m["credential"] == ident]
    if delete:
        if linked and body.get("cascade") != "1":
            raise Fail(409, "请先移走或删除此供应商下的模型。")
        for row in linked:
            del bindings[row["id"]]
        del vendors[ident]
        del credentials[ident]
        gone = {row["id"] for row in linked}
        return ident, dict(suppliers=vendors, bindings=bindings, credentials=credentials, **forget(settings, gone))
    else:
        # 旧的站点视频接口支持自建服务，文字和图片仍须使用公网 HTTPS。
        if admin and all(m["category"] == "video" for m in linked):
            url = channels.clean_url(body.get("base_url"))
        else:
            url = personal.clean_url(body.get("base_url"))
        name = (body.get("name") or "").strip()
        names = {s["name"] for s in vendors.values() if s["id"] != ident}
        if not name:
            label = (urlsplit(url).hostname or "供应商").removeprefix("www.")[:34]
            name = label
            index = 2
            while name in names:
                name = f"{label} {index}"
                index += 1
        name = channels.clean_name(name)
        if name in names and (not old or name != old["name"]):
            raise Fail(400, "该供应商名称已使用，请换个名称以区分账号。")
        moved = old and url != old["base_url"]
        key = channels.clean_key(body.get("api_key"), not old)
        # 跨站沿用旧密钥时，确认必须对应这次提交的地址。修改路径不需要确认。
        if moved and not key and channels.origin(url) != channels.origin(old["base_url"]):
            if body.get("confirm_reuse_url") != body["base_url"]:
                raise Fail(400, "请确认新地址可以使用现有密钥，或填写新密钥。")
        if key and (not key.isascii() or not key.isprintable()):
            raise Fail(400, "密钥格式不正确。")
        ident = ident or uuid.uuid4().hex
        vendors[ident] = dict(id=ident, name=name, base_url=url, revision=uuid.uuid4().hex)
        if old and old.get("inferred") and old["name"] == name:
            vendors[ident]["inferred"] = True
        if key:
            credentials[ident] = key
        if key or moved:
            for row in linked:
                if moved and row.get("automatic") and channels.origin(url) != channels.origin(old["base_url"]):
                    route = {k: v for k, v in model_routes.route(url, row["model"], row["category"]).items() if k != "tools"}
                    row = {**row, **route}
                    if row["category"] == "video":
                        row["kind"] = row["protocol"] if row["protocol"] in video.NATIVE else "gateway"
                        row.pop("max_refs", None)
                        video.configure(row)
                if row["protocol"] == "fastai-video" and url not in FAST_URLS:
                    raise Fail(400, "请先更换 FastAI 视频模型的协议或供应商。")
                dest = channels.FAST_VIDEO if row["protocol"] == "fastai-video" else url
                updated = {**row, "base_url": dest, "revision": uuid.uuid4().hex}
                if dest != row["base_url"]:
                    updated.pop("checked", None)
                if dest != row["base_url"] and row["kind"] == "gateway" and row["category"] == "video":
                    updated.pop("capabilities", None)
                    updated.update(resolutions=[], ratios=[], min_s=1, max_s=30)
                bindings[row["id"]] = updated
    return ident, dict(suppliers=vendors, bindings=bindings, credentials=credentials)


def forget(settings, gone):
    """删掉的模型不再当默认。"""
    out = {"defaults": {k: v for k, v in settings.get("defaults", {}).items() if v not in gone}}
    if settings.get("default") in gone:
        out.update(default=None, video_choice_required=True)
    return out


FAST_URLS = model_routes.FAST
