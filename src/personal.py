"""个人视频网关。账户设置与管理员接口分开，所有外部请求只连公网 HTTPS。"""
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import urllib.parse
import uuid

from cryptography.fernet import Fernet

import channels
import video_protocols as video
from basics import Fail, write_json


def endpoint(url):
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        if (parts.scheme != "https" or not host or "@" in parts.netloc or "%" in parts.netloc
                or "\\" in url or parts.port == 0 or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
            raise ValueError
    except (ValueError, TypeError):
        raise channels.ApiFail("请填写公网 HTTPS 地址。") from None
    return parts


def public_ip(address):
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or
                            ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48")):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local)


def clean_url(value):
    if not isinstance(value, str):
        raise Fail(400, "请填写视频网关地址。")
    value = value.strip()
    try:
        parts = endpoint(value)
    except channels.ApiFail as e:
        raise Fail(400, e.user_message) from None
    if parts.query or parts.fragment:
        raise Fail(400, "地址中请勿包含参数，密钥请单独填写。")
    host = parts.hostname.rstrip(".")
    try:
        allowed = public_ip(host)
    except ValueError:
        allowed = "." in host and not host.endswith((".local", ".localhost"))
    if not allowed:
        raise Fail(400, "个人接口仅支持公网地址。")
    return channels.clean_url(value)


class PublicConnection(http.client.HTTPSConnection):
    def connect(self):
        # 只连接本次校验过的地址。TLS 校验和 SNI 仍使用原始域名。
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not addresses or not all(public_ip(a[4][0]) for a in addresses):
            raise channels.ApiFail("个人接口只能连接公网服务。")
        for family, kind, proto, _, addr in addresses:
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(self.timeout)
                sock.connect(addr)
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except OSError:
                sock.close()
        raise OSError("无法建立安全连接")


class PublicHttp(channels.Http):
    def __init__(self):
        super().__init__()
        self.context = ssl.create_default_context()
        self.model_cache = {}

    def _send(self, method, url, headers, data=None, timeout=60):
        parts = endpoint(url)
        conn = PublicConnection(parts.hostname, parts.port, timeout=timeout, context=self.context)
        target = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        try:
            conn.request(method, target, data, headers)
            with conn.getresponse() as reply:
                limit = (256 if timeout >= 180 else 4) << 20
                raw = reply.read(limit + 1)
                if len(raw) > limit:
                    raise channels.ApiFail("接口返回的内容过大。")
                return reply.status, reply.headers, raw
        except (OSError, http.client.HTTPException, ValueError):
            raise channels.Unreachable("暂时无法连接，请检查网关地址和证书。", sent=True) from None
        finally:
            conn.close()


def minimax(model):
    return isinstance(model, str) and len(model) <= 80 and bool(re.fullmatch(
        r"(?i)(?:minimax[/_.-](?:minimax[-_.])?(?:h3|hailuo|video|i2v)|h3|hailuo)(?:[-_.][\w.-]+)?", model))


def choices(url, http):
    try:
        return [{"id": m["id"], "label": str(m["label"])[:100]} for m in channels.choices(url, http)
                if minimax(m["id"])]
    except (TypeError, ValueError):
        raise Fail(400, "网关返回的模型列表格式有误。") from None


def candidate(body, old):
    old = old or {}
    if any(not isinstance(v, str) for v in body.values()):
        raise Fail(400, "请检查接口配置格式。")
    url = clean_url(body.get("base_url", old.get("base_url")))
    key = channels.clean_key(body.get("api_key"), False)
    if not key:
        if not old:
            raise Fail(400, "请填写 API 密钥。")
        if url != old["base_url"]:
            raise Fail(400, "更换地址后请重新填写密钥。")
        key = old["api_key"]
    if not key.isascii() or not key.isprintable():
        raise Fail(400, "密钥格式不正确。")
    model = channels.clean_model(body.get("model", old.get("model")))
    if not minimax(model):
        raise Fail(400, "请选择 MiniMax 图生视频模型。")
    return {"base_url": url, "api_key": key, "kind": "gateway", "enabled": True, "model": model,
            "auth": channels.clean_auth(body.get("auth", old.get("auth"))), "revision": uuid.uuid4().hex}


def verify(row, http):
    try:
        result = channels.probe(row, http)
        if result["ok"] is False or result.get("catalog") == "unlisted":
            return {"ok": False, "detail": "密钥未通过验证，请检查密钥和鉴权方式。" if result.get("status") in (401, 403)
                    else "验证未通过，请检查网关地址、密钥和模型。"}
        known = channels.models(row["base_url"], http)
        match = next((m for m in known if m["id"] == row["model"]), None)
        if not known and row["model"] not in channels.OFFICIAL:
            return {"ok": False, "detail": "网关未返回模型列表，请选择预设模型。"}
        if known and (not match or not {"image_to_video", "first_last_frame"}.intersection(match.get("modes") or [])):
            return {"ok": False, "detail": "这个网关没有提供所选的图生视频模型。"}
        for field in ("resolutions", "ratios"):
            values = result.get(field) or []
            pattern = r"[1-9]\d{0,3}:[1-9]\d{0,3}" if field == "ratios" else r"(?i)[1-9]\d{0,4}[pk]?"
            row[field] = [v for v in values if isinstance(v, str) and re.fullmatch(pattern, v)][:20]
        lo, hi = max(1, int(result.get("min_s", 1))), min(60, int(result.get("max_s", 30)))
        if lo > hi:
            raise ValueError
        row.update(min_s=lo, max_s=hi)
    except (ValueError, TypeError, OverflowError, channels.ApiFail):
        return {"ok": False, "detail": "无法读取模型信息，请检查视频网关地址。"}
    return {"ok": True, "detail": "密钥与模型验证通过。" if match else "密钥验证通过，网关未返回模型列表，模型尚未确认。"}


class Settings:
    """加密保存个人设置。密码变更后不向新登录身份提供旧密钥。"""
    def __init__(self, data):
        self.path = data / "personal-channels.json"
        key = data / "personal.key"
        if not key.exists() and not self.path.exists():
            with os.fdopen(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(Fernet.generate_key())
        self.cipher = Fernet(key.read_bytes())
        self.lock = threading.RLock()
        self.rows = {}
        if self.path.exists():
            encrypted = json.loads(self.path.read_text(encoding="utf-8"))
            self.rows = json.loads(self.cipher.decrypt(encrypted["data"].encode()))

    def read(self, user):
        with self.lock:
            item = self.rows.get(user.name, {})
            return item.copy() if item.get("account") == user.credential_hash.hex() else {}

    def update(self, user, **changes):
        with self.lock:
            item = {**self.read(user), **changes, "account": user.credential_hash.hex()}
            if item.get("default") is not None:
                item.pop("video_choice_required", None)
            rows = {**self.rows, user.name: item}
            if (not item.get("channel") and not item.get("bindings") and not item.get("suppliers")
                    and not item.get("defaults") and item.get("default") is None
                    and not item.get("video_choice_required")):
                rows.pop(user.name)
            encrypted = self.cipher.encrypt(json.dumps(rows).encode()).decode()
            write_json(self.path, {"data": encrypted})
            self.rows = rows

    def rekey(self, old_account, user):
        """本人改密码后，把个人接口挂到新的登录身份上。管理员重置密码不走这里，仍然清除。"""
        with self.lock:
            item = self.rows.get(user.name)
            if not item or item.get("account") != old_account:
                return
            rows = {**self.rows, user.name: {**item, "account": user.credential_hash.hex()}}
            write_json(self.path, {"data": self.cipher.encrypt(json.dumps(rows).encode()).decode()})
            self.rows = rows

    def for_job(self, job):
        with self.lock:
            settings = self.rows.get(job.owner, {})
            if job.channel == "personal":
                row = settings.get("channel")
            else:
                row = settings.get("bindings", {}).get(job.channel)
                if row and row["category"] == "video":
                    row = {**row, "api_key": settings["credentials"][row["credential"]]}
                else:
                    return None
            return row if row and row["revision"] == job.personal_revision else None


def public(row):
    if row.get("protocol"):
        return {"id": row["id"], "name": row["name"], "kind": row["kind"], "model": row["model"],
                "tiers": channels.offers(row), "prices": {}, "resolutions": row["resolutions"],
                "ratios": row["ratios"], "min_s": row["min_s"], "max_s": row["max_s"],
                "typical_s": row.get("typical_s", 180), "revision": row["revision"],
                **video.options(row), "price": row.get("price", ""), "currency": row.get("currency", "CNY")}
    return {**video.options(row), "id": "personal", "name": "我的接口", "kind": "gateway", "model": row["model"],
            "tiers": channels.offers(row), "prices": channels.prices_for(row["model"]),
            "resolutions": row["resolutions"], "ratios": row["ratios"], "min_s": row["min_s"], "max_s": row["max_s"],
            "typical_s": row.get("typical_s", 180), "revision": row["revision"]}


def editor(row):
    if not row:
        return {"configured": False}
    return {"configured": True, "base_url": row["base_url"], "auth": row["auth"], "model": row["model"],
            "api_key": channels.masked(row["api_key"]), "checked": row.get("checked")}
