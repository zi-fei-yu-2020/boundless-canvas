"""共享与个人图生视频接口。Grok、Seedance 和 JSON 视频任务的请求格式见 video_protocols。

密钥默认放在 Authorization: Bearer <密钥>，也可以改成 X-API-Key。地址末尾的 /v1、/v1/videos 写不写都行。

一、gateway：FastAIToken 这类视频网关。图片要先上传换成链接，时长、比例、分辨率按模型能做的来选。

    POST {地址}/api/v1/uploads              表单字段 file，返回 {"url": "..."}
    POST {地址}/v1/videos/generations       {"model", "prompt", "mode", "duration", "ratio", "resolution", "images"}
    GET  {地址}/v1/videos/{任务号}          progress 是 0 到 100，做完给 video_url
    GET  {地址}/api/v1/models               每个模型能做什么，不用密钥

二、simple：自己写的服务，按下面的约定来。

    POST {地址}/v1/videos
    {
      "model": "后台填了才有",
      "prompt": "要求",
      "seconds": 5,
      "width": 1344,
      "height": 768,
      "seed": 1,
      "image": "<底图的 base64，没有 data: 前缀>",
      "refs": ["<参考图的 base64>"]
    }

    马上做完就直接给视频，否则给一个任务号，再来问：

    {"status": "succeeded", "video_b64": "..."}
    {"status": "succeeded", "video_url": "https://..."}
    {"id": "任务号"}

    GET {地址}/v1/videos/{任务号}
    {"status": "queued"|"running"|"succeeded"|"failed", "progress": 0.4,
     "video_url": "...", "error": "..."}

    progress 写 0 到 1 或 0 到 100 都认。

成片链接和接口同源（协议、域名、端口都一样）才带密钥，别的地址当公开链接。
任务号一拿到就交给 spec["on_task"] 存盘，服务重启后带着 spec["task"] 接着问，不重新提交、不重复扣费。
"""
import base64
import http.client
import json
import math
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from io import BytesIO
from pathlib import Path

import job_api
import job_site
import media
from abilities import BOOK, MODES, best_size, lines, normalize as ability_of
from basics import Fail, write_json
import video_protocols as video

DONE = {"succeeded", "success", "completed", "done", "ok"}
FAILED = {"failed", "failure", "error", "cancelled", "canceled", "expired"}
MOVED = (301, 302, 303, 307, 308)
FAST_SITE = "https://www.fastaitoken.com"       # 查余额、验密钥
FAST_VIDEO = "https://video.fastaitoken.com"    # 上传和出片只在这个域名
TIMEOUT = 3600          # 有的模型要做二十到六十分钟
PATIENCE = 600          # 连续问不到结果，忍多久才算失败。对方可能还在做，也还在扣费
ASK_EVERY = 5           # 每条任务轮询间隔，服务商可能另有限流
QUEUE = (10, 15, 20, 30, 30, *(60,) * 28)       # 对方说忙、还没受理时，隔多久再试，合计约半小时


class ApiFail(RuntimeError):
    """给用户看的接口错误。"""

    def __init__(self, message):
        super().__init__(message)
        self.user_message = message


class Rejected(ApiFail):
    """已明确拒单或终态失败，可由用户确认后再次提交。"""


class MissingModel(Rejected):
    """提交时服务商明确拒绝了模型 ID。"""


class Busy(Rejected):
    """对方现在忙，没有受理。可以放心等一会儿再提交。"""


class WrongPath(Rejected):
    """对方没有这个提交路径，肯定没有受理。"""


class Unreachable(ApiFail):
    """没连上或中途断了，过会儿可能就好。sent 表示请求也许已经送到对方。"""

    def __init__(self, message, sent=False):
        super().__init__(message)
        self.sent = sent


class Paused(RuntimeError):
    """服务要重启。任务留着，起来以后接着问。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不自动跳转，不然密钥会跟着跳到别的网站。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener():
    return urllib.request.build_opener(_NoRedirect()).open


def patience(method, timeout):
    """多久没有动静就算断了。查询和下载可以放心重来，卡住的连接早点换一条；下单的不催。"""
    return timeout if method != "GET" else 45 if timeout >= 180 else min(timeout, 20)


def origin(url):
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port or {"https": 443, "http": 80}.get(parts.scheme)


class Http:
    """只发 http/https。测试时换掉 opener 和 sleep。"""

    def __init__(self, opener=None, sleep=None):
        self.opener = opener or _opener()
        self.sleep = sleep or time.sleep

    def _send(self, method, url, headers, data=None, timeout=60):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.netloc:
            raise ApiFail("接口地址不对。")
        for again in range(3):
            if again:
                self.sleep(again)
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with self.opener(req, timeout=patience(method, timeout)) as response:
                    return response.status, response.headers, response.read()
            except urllib.error.HTTPError as e:
                try:
                    raw = e.read()
                except OSError:
                    raw = b""
                return e.code, e.headers or {}, raw
            except urllib.error.URLError as e:
                # 证书、域名或握手没过，说明什么都没发出去
                early = isinstance(e.reason, (ssl.SSLCertVerificationError, socket.gaierror, ConnectionRefusedError)) or "handshake" in str(e.reason)
                trouble = Unreachable("连不上这个接口，请检查地址。", isinstance(e.reason, TimeoutError) and not early)
            except (OSError, http.client.HTTPException):
                early, trouble = False, Unreachable("和接口的连接中途断了。", True)
            if not early and method != "GET":
                break
        raise trouble

    def request(self, method, url, headers, body=None, timeout=60, form=None):
        """返回 (状态码, 解开的 JSON 或原始内容)。form 是 (文件名, 类型, 内容)，按表单上传。"""
        sent, data = dict(headers), None
        if isinstance(form, list):
            # 字段名与文件名由协议适配器提供，保留多张参考图的提交顺序。
            mark = uuid.uuid4().hex
            chunks = []
            for field, filename, mime, payload in form:
                disposition = f'Content-Disposition: form-data; name="{field}"'
                if filename:
                    disposition += f'; filename="{filename}"\r\nContent-Type: {mime}'
                chunks.extend([f'--{mark}\r\n{disposition}\r\n\r\n'.encode(), payload, b"\r\n"])
            data = b"".join(chunks) + f"--{mark}--\r\n".encode()
            sent["Content-Type"] = f"multipart/form-data; boundary={mark}"
        elif form:
            name, kind, content = form
            mark = uuid.uuid4().hex
            data = (f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                    f"Content-Type: {kind}\r\n\r\n").encode() + content + f"\r\n--{mark}--\r\n".encode()
            sent["Content-Type"] = f"multipart/form-data; boundary={mark}"
        elif body is not None:
            data = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        code, got, raw = self._send(method, url, sent, data, timeout)
        if code in MOVED:
            raise ApiFail("接口返回了跳转，请把地址写成最终的那个。")
        if "json" in (got.get("Content-Type") or "").lower() or raw[:1] in (b"{", b"["):
            try:
                return code, json.loads(raw.decode())
            except ValueError:
                pass
        return code, raw

    def download(self, url, home, headers):
        """下载成片，可以跳转。只有和 home 同源的那几跳才带 headers。"""
        for _ in range(6):
            mine = headers if origin(url) == origin(home) else {"User-Agent": "boundless-canvas"}
            code, got, raw = self._send("GET", url, mine, timeout=180)
            if code not in MOVED:
                return code, got.get("Content-Type") or "", raw
            url = urllib.parse.urljoin(url, got.get("Location") or "")
        raise ApiFail("成片的地址一直在跳转。")


def masked(key):
    return "••••" if len(key) <= 4 else "••••" + key[-4:]


def clean_url(url):
    url = (url or "").strip().strip("\"'<>").strip()
    if url and "://" not in url:
        url = "https://" + url
    if not url or len(url) > 300:
        raise Fail(400, "请填写接口地址，不要超过 300 字。")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.netloc or parts.username or parts.password:
        raise Fail(400, "地址要以 http:// 或 https:// 开头，密钥单独填，不要写在地址里。")
    try:
        parts.port
    except ValueError:
        raise Fail(400, "地址里的端口不对。") from None
    # 粘贴的是文档或某个具体接口的地址，也认得出是哪个站
    path = re.sub(r"/(?:llms\.txt|openapi\.json|docs)$", "", parts.path.rstrip("/"))
    path = re.sub(r"(?<=/v1)/(?:models|capabilities|jobs|chat/completions|responses|messages|images/generations|images/edits|video/generations)$", "", path)
    path = re.sub(r"(?:/v1)+(?:/videos(?:/generations)?|/media/generations)?$", "", path)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def is_fast(url):
    host = urllib.parse.urlsplit(url).hostname or ""
    return host == "fastaitoken.com" or host.endswith(".fastaitoken.com")


def root(row):
    """真正发请求的地址。FastAIToken 主站不收图片，出片统一走它的视频域名。"""
    url = clean_url(row["base_url"])
    if kind_of(row) != "gateway":
        return url
    return FAST_VIDEO if not row.get("protocol") and is_fast(url) else url.removesuffix("/api")


def kind_of(row):
    return row.get("kind") or ("gateway" if is_fast(row["base_url"]) else "simple")


def clean_name(name):
    name = re.sub(r"[\x00-\x1f]", "", str(name or "")).strip()
    if not name or len(name) > 40:
        raise Fail(400, "请给接口起个名字，最多 40 字。")
    return name


def clean_key(key, required):
    key = re.sub(r"(?i)^bearer\s+", "", str(key or "").strip().strip("\"'")).strip()
    if not key:
        if required:
            raise Fail(400, "请填写密钥，至少 8 位。")
        return ""
    if len(key) < 8 or len(key) > 500 or key.startswith("••"):
        raise Fail(400, "密钥至少 8 位。留空表示不修改。")
    return key


def headers_for(row):
    key = row["api_key"]
    if row.get("auth") == "x-api-key":
        return {"X-API-Key": key, "Accept": "application/json", "User-Agent": "boundless-canvas"}
    return {"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "boundless-canvas"}


def _detail(data):
    """从各家的写法里找出那句人话：error 可能是一句话，也可能是 {code, message}。"""
    if not isinstance(data, dict):
        return ""
    error = data.get("error")
    if isinstance(error, dict):
        error = error.get("message") or error.get("code")
    text = data.get("error_message") or error or data.get("message") or data.get("error_code") or ""
    hint = data.get("error_hint")
    text = str(text).strip()
    if hint and str(hint).strip() not in text:
        text = f"{text}（{str(hint).strip()}）" if text else str(hint).strip()
    return text[:240]


def _ok(code, data):
    if 200 <= code < 300 and isinstance(data, dict):
        return
    detail = _detail(data)
    if code in (401, 403):
        raise ApiFail("接口不认这把密钥，请管理员到后台检查" + (f"：{detail}" if detail else "。"))
    if 200 <= code < 300:
        raise ApiFail("对方返回的不是视频接口的内容，请管理员检查地址和接口类型。")
    raise ApiFail(detail or f"接口返回了 {code}。")


def _status(data):
    return str(data.get("status") or "").lower()


def _link(data):
    return next((str(data[k]) for k in ("video_url", "download_url", "result_url") if data.get(k)), "")


def _ready(data):
    if _status(data) in FAILED:
        return False
    if not (data.get("video_b64") or _link(data)):
        return False
    return _status(data) in DONE or _status(data) == ""


def _progress(value, percent):
    """折成 0 到 100。percent 为真时 1 就是 1%，否则不超过 1 的当小数。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if not percent and value <= 1:
        value *= 100
    return max(0, min(99, round(value)))


class Prefs:
    """全站出片设置。没有明确开启时，普通用户不能使用个人接口。"""

    def __init__(self, path):
        self.path, self._lock = Path(path), threading.Lock()
        self.allow_personal = False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.allow_personal = raw.get("allow_personal") is True
        except (OSError, ValueError):
            pass

    def update(self, changes):
        if not changes or changes.keys() - {"allow_personal"} or not all(
                isinstance(value, bool) for value in changes.values()):
            raise Fail(400, "请检查出片设置。")
        with self._lock:
            data = {"allow_personal": self.allow_personal, **changes}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, data)
            self.allow_personal = data["allow_personal"]
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
            return data


def same_connection(row, other):
    return all(row.get(k) == other.get(k) for k in ("base_url", "kind", "model", "auth", "api_key"))


class Channels:
    """存在数据目录的 channels.json。密钥加密后落盘，给网页时打码。"""

    LIMIT = 12
    SEALED = "enc:"

    def __init__(self, path, cipher=None):
        self.path, self._lock, self.cipher = Path(path), threading.RLock(), cipher
        self.rows = []
        if not self.path.exists():
            return
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(rows, list):
                raise ValueError("应当是一个列表")
            plain = False
            for row in rows:
                key = row.get("api_key") or ""
                if key.startswith(self.SEALED):
                    row["api_key"] = self.cipher.decrypt(key[len(self.SEALED):].encode()).decode()
                elif key:
                    plain = True
        except Exception as e:
            # 当成空配置继续运行的话，下一次保存就把原来的接口盖掉了
            raise RuntimeError(f"{self.path} 读不出来，为避免覆盖原有接口已停止启动。请从备份恢复，或移走这个文件。（{type(e).__name__}）") from None
        self.rows = rows
        if plain and self.cipher:       # 旧版本明文保存的密钥，读到就加密
            self._save()

    def sealed(self, rows):
        if not self.cipher:
            return rows
        return [{**r, "api_key": self.SEALED + self.cipher.encrypt(r["api_key"].encode()).decode()}
                 if r.get("api_key") else r for r in rows]

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.path, self.sealed(self.rows))
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _copy(self, row, hide):
        out = {k: row.get(k) for k in ("id", "name", "base_url", "model", "auth", "enabled", "typical_s")}
        out["kind"] = kind_of(row)
        out.update(video.options(row))
        out["auth"] = out["auth"] or "bearer"
        out["enabled"] = bool(out["enabled"])
        out["typical_s"] = out["typical_s"] or 180
        out["learned"] = bool(row.get("learned"))      # 有实际耗时记录才展示预计时间
        out["tiers"] = offers(row)
        out["prices"] = prices_for(row.get("model"))
        out.update(currency=row.get("currency","CNY"), price=row.get("price",""), revision=row.get("revision",""))
        if row.get("balance") is not None:
            out["balance"] = row["balance"]
        out.update(video.limits(row))
        out["size_prices"] = row.get("size_prices") or {}
        if hide:
            out["api_key"] = masked(row.get("api_key") or "")
            out["checked"] = row.get("checked")
        return out

    def public(self):
        """创作页用：开着的接口，没有密钥，也没有地址。"""
        with self._lock:
            rows = []
            for row in self.rows:
                if not row.get("enabled"):
                    continue
                item = self._copy(row, False)
                item.pop("base_url", None)
                item.pop("auth", None)
                item.pop("balance", None)
                rows.append(item)
            return rows

    def availability(self):
        """普通用户只需知道共享接口有没有配置、开放几个，不需要看到管理配置内容。"""
        with self._lock:
            return {"configured": bool(self.rows), "enabled": sum(bool(r.get("enabled")) for r in self.rows)}

    def admin(self):
        with self._lock:
            return [self._copy(r, True) for r in self.rows]

    def get(self, channel_id):
        with self._lock:
            for row in self.rows:
                if row["id"] == channel_id:
                    return dict(row)
        return None

    def label(self, channel_id):
        row = self.get(channel_id)
        return row["name"] if row else "接口"

    @staticmethod
    def _complete(row):
        video.configure(row)
        if kind_of(row) != "simple" and not row["model"]:
            raise Fail(400, "请选一个模型。")

    def note_check(self, tested, result):
        """记下最近一次测试。测的时候又改过接口，这次结果就不要了。"""
        with self._lock:
            for row in self.rows:
                if row["id"] == tested["id"] and same_connection(row, tested):
                    row["checked"] = {k: result[k] for k in ("ok", "detail", "status", "catalog") if k in result}
                    row["checked"]["at"] = time.time()
                    if result.get("balance") is not None:
                        row["balance"] = result["balance"]
                    self._save()
                    return

    def learn(self, channel_id, seconds, *, used=None):
        """只记录同一连接已保存的成片。重启后取回的成片不参与耗时估算。"""
        with self._lock:
            for row in self.rows:
                if row["id"] != channel_id or (used is not None and not same_connection(row, used)):
                    continue
                row["last_success"] = time.time()
                if seconds is not None and seconds > 0:
                    prev = row.get("typical_s") if row.get("learned") else seconds
                    row["typical_s"] = round(prev * 0.7 + seconds * 0.3, 1)
                    row["learned"] = True
                self._save()
                return


# ---------- 试一试 ----------

_known, _known_lock = {}, threading.Lock()


def models(url, http, fresh=False):
    """视频网关有哪些模型、各能做什么，记十分钟。问不到就返回空表。"""
    url = root({"base_url": url, "kind": "gateway"})
    cache = getattr(http, "model_cache", _known)
    with _known_lock:
        at, rows = cache.get(url, (0, []))
    if rows and not fresh and time.monotonic() - at < 600:
        return rows
    try:
        code, data = http.request("GET", url + "/api/v1/models", {"Accept": "application/json", "User-Agent": "boundless-canvas"}, timeout=15)
    except ApiFail:
        return [] if fresh else rows
    got = data.get("data") or data.get("models") if isinstance(data, dict) else data
    if code != 200 or not isinstance(got, list):
        return [] if fresh else rows
    found = [m for m in got if isinstance(m, dict) and m.get("id")]
    BOOK.learn(url, {str(m["id"]): ability_of(m) for m in found})
    with _known_lock:
        if len(cache) >= 128 and url not in cache:
            cache.pop(next(iter(cache)))
        cache[url] = time.monotonic(), found
    return found


def _balance(data):
    value = data.get("balance") if isinstance(data, dict) else None
    return None if isinstance(value, bool) or not isinstance(value, (int, float)) else round(value, 2)


def catalog_check(found):
    """目录查询不能证明生成权限，也不能用缺少条目推断生成会失败。"""
    if found:
        return {"ok": True, "status": 200, "catalog": "matched", "detail": "连接成功，目录已匹配。"}
    return {"ok": None, "status": 200, "catalog": "unlisted", "detail": "连接成功，目录未列出此模型。"}


def catalog_pages(data, http, url, headers, split=False):
    """只允许在原目录上追加已知分页参数，不跟随供应商返回的链接。"""
    from urllib.parse import urlencode

    def rows(page):
        if isinstance(page, dict):
            page = page.get("data", page.get("models"))
        return page if isinstance(page, list) else None

    first = rows(data)
    if first is None:
        return None, True
    items, partial = [], False
    kinds = [""]
    if split and isinstance(data, dict) and {"first_id", "last_id", "has_more"} <= data.keys():
        kinds.extend(["video", "image"])
    for kind in kinds:
        page, params, seen = data, ({"kind": kind} if kind else {}), set()
        for n in range(8):
            if n or kind:
                try:
                    code, page = http.request("GET", url + "?" + urlencode(params), headers, timeout=10)
                except ApiFail:
                    partial = True
                    break
                if code != 200 or rows(page) is None:
                    partial |= n > 0 or code not in (404, 405)
                    break
            entries = rows(page)
            items.extend(m for m in entries[:2000] if not kind or isinstance(m, dict)
                         and (m.get("kind") or m.get("category") or m.get("type")) == kind)
            partial |= len(entries) > 2000
            if not isinstance(page, dict):
                break
            token = page.get("nextPageToken") or page.get("next_page_token")
            if token:
                field = "pageToken" if "nextPageToken" in page else "page_token"
            elif page.get("has_more") or page.get("next_cursor"):
                field, token = ("cursor", page["next_cursor"]) if page.get("next_cursor") else ("after", page.get("last_id"))
            else:
                break
            if not isinstance(token, str) or not token or len(token) > 512 or token in seen or len(items) >= 2000:
                partial = True
                break
            seen.add(token)
            params[field] = token
        else:
            partial = True
    return items, partial


def probe(row, http):
    """不花钱地看地址、密钥和模型对不对。"""
    try:
        if kind_of(row) == job_site.KIND:
            return _probe_jobs(row, http)
        if kind_of(row) in video.NATIVE:
            url = video.base(root(row), kind_of(row)) + "/models"
            code, data = http.request("GET", url, headers_for(row), timeout=15)
            if code in (404, 405):
                return {"ok": None, "status": code, "catalog": "unavailable",
                        "detail": f"服务有响应，无法查询模型目录（HTTP {code}）。请核对接口地址和协议。"}
            bad = None if code == 200 and isinstance(data, list) else _refused(code, data)
            if bad:
                return bad
            if code != 200:
                return {"ok": False, "status": code, "detail": f"读取目录失败（HTTP {code}）。"}
            entries, _ = catalog_pages(data, http, url, headers_for(row), not video.fixed(row))
            if entries is None:
                return {"ok": None, "status": code, "catalog": "unavailable",
                        "detail": "服务有响应，未识别到模型列表。请核对接口地址和协议。"}
            found = False
            for item in entries:
                if (item.get("id") if isinstance(item, dict) else item) == row["model"]:
                    found = True
                    if isinstance(item, dict):
                        BOOK.learn(row["base_url"], {row["model"]: ability_of(item)}, row)
                    break
            return catalog_check(found)
        return _probe_gateway(row, http) if kind_of(row) == "gateway" else _probe_simple(row, http)
    except ApiFail as e:
        return {"ok": False, "detail": e.user_message}


def _probe_jobs(row, http):
    code, data = job_api.capabilities(row, http)
    bad = _refused(code, data)
    if bad:
        return bad
    ability = job_site.ability(data) if code == 200 else None
    if not ability:
        return {"ok": False, "status": code, "detail": "没有读到这个站的能力说明，请检查地址。"}
    BOOK.learn(row["base_url"], {row["model"]: ability}, row)
    rest = job_site.left(data)
    return {"ok": True, "status": code, "catalog": "matched",
            "detail": "连接成功" + (f"，今天还能做 {rest} 份。" if rest is not None else "。")}


def _refused(code, data):
    if code in (401, 403):
        return {"ok": False, "status": code, "detail": "连接成功，访问被拒绝。请检查密钥和权限。"}
    if code == 429:
        return {"ok": False, "status": code, "detail": "服务商限制了请求，请稍后再试或检查额度。"}
    if code >= 500:
        return {"ok": False, "status": code, "detail": f"对方服务器出错了（HTTP {code}）。"}
    if not isinstance(data, dict):
        return {"ok": False, "status": code, "detail": "打开的不是接口，请检查地址。"}
    return None


def _probe_gateway(row, http):
    url = root(row)
    # 视频域名查什么都不验密钥，要到主站去验
    where = FAST_SITE + "/v1/usage" if url == FAST_VIDEO else url + "/v1/models"
    code, data = http.request("GET", where, headers_for(row), timeout=15)
    bad = _refused(code, data)
    if bad:
        return bad
    if code != 200:
        return {"ok": False, "status": code, "detail": _detail(data) or f"对方返回了 HTTP {code}。"}
    left = _balance(data)
    known = models(row["base_url"], http, True)
    match = next((m for m in known if m["id"] == row.get("model")), None)
    out = catalog_check(bool(match)) if known else {
        "ok": None, "status": code, "catalog": "unavailable", "detail": "连接成功，未获取到模型目录。"}
    out["balance"] = left
    return out


def _probe_simple(row, http):
    """问一个不存在的任务：密钥不对会被拒，正常应当回一段 JSON 说没有。"""
    code, data = http.request("GET", root(row) + "/v1/videos/h3-connection-test", headers_for(row), timeout=10)
    if code in (404, 405) and not isinstance(data, dict):
        code, data = http.request("GET", root(row) + "/health", headers_for(row), timeout=10)
        if code == 404:
            return {"ok": False, "status": code, "detail": "地址能打开，但没找到视频接口。"}
        return _refused(code, data) or {"ok": True, "status": code, "detail": "服务在线。密钥对不对，要真做一条才知道。"}
    return _refused(code, data) or {"ok": True, "status": code, "detail": "视频接口在，密钥没有被拒绝。"}


# ---------- 出片 ----------

def _fail(data):
    if _status(data) in FAILED:
        raise Rejected(_detail(data) or "接口没有做成这条视频。")


def _video(row, data, http):
    if data.get("video_b64"):
        try:
            raw = base64.b64decode(data["video_b64"], validate=False)
        except (ValueError, TypeError):
            raise ApiFail("接口返回的视频解不开。") from None
    else:
        home = root(row)
        url = urllib.parse.urljoin(home + "/", _link(data))
        for again in range(4):      # 片子已经做好、钱也扣了，多试几次
            if again:
                http.sleep(3 * again)
            try:
                code, kind, raw = http.download(url, home, headers_for(row))
            except Unreachable:
                continue
            if code < 400:
                break
        else:
            raise ApiFail("片子做好了，但没有下载下来。可以点「重新取片」再试，不会另外下单。")
        if "html" in kind.lower() or "json" in kind.lower():
            raise ApiFail("成片的地址打开后不是视频。")
    if not raw or len(raw) < 32:
        raise ApiFail("接口返回的视频是空的。")
    return raw


def _simple_order(row, spec, http):
    body = {"prompt": spec["prompt"], "seconds": spec["seconds"], "width": spec["width"], "height": spec["height"],
            "seed": spec["seed"], "image": base64.b64encode(Path(spec["image"]).read_bytes()).decode(),
            "refs": [base64.b64encode(Path(p).read_bytes()).decode() for p in spec["refs"]]}
    if row.get("model"):
        body["model"] = row["model"]
    return "/v1/videos", body


def _nearest(options, target, size):
    """从写成文字的选项里挑最接近的，读不懂的不要。"""
    rated = []
    for o in options:
        try:
            rated.append((abs(math.log(size(o) / target)), o))
        except (ValueError, TypeError, ZeroDivisionError, AttributeError):
            continue
    return min(rated)[1] if rated else None


def _ratio(text):
    w, h = text.split(":")
    return int(w) / int(h)


def _upload(row, name, content, http, mime="image/jpeg"):
    """传一张图。传图不计费，对方存储偶尔抽风时多试几次，免得整条任务白白失败。"""
    for again in range(5):
        if again:
            http.sleep(2 * again)
        try:
            code, data = http.request("POST", root(row) + "/api/v1/uploads", headers_for(row), timeout=120, form=(name, mime, content))
        except Unreachable:
            if again == 4:
                raise
            continue
        if code < 500:
            break
    else:
        raise ApiFail(f"服务商暂时收不了素材，这条还没提交，不会扣费。请过一会儿重试。（{_detail(data) or code}）")
    _ok(code, data)
    url = str(data.get("url") or "")
    if not url:
        raise ApiFail("图片没有传上去。")
    return urllib.parse.urljoin(root(row) + "/", url)


def gateway_plan(row, spec):
    """不花钱的部分：定下模式、比例和分辨率。能力读不到时按常见的来。"""
    found = video.known(row) or {}
    raw = found.get("raw") or ["text_to_video", "first_last_frame", "image_to_video", "omni"]
    use = spec.get("mode") or ("reference" if spec["refs"] else "first")
    wanted = {"text": ("text_to_video",), "first": ("first_last_frame", "image_to_video", "omni"),
              "pair": ("first_last_frame",), "reference": ("omni", "image_to_video")}[use]
    mode = next((m for m in wanted if m in raw), None)
    if not mode:
        # 有些目录只写 t2v、i2v 等别名。按目录给出的名称提交。
        mode = next((m for m in raw if m in MODES[use]), None)
        if not mode and use == "first":
            mode = next((m for m in raw if m in MODES["pair"]), None)
    if not mode:
        raise ApiFail("这个接口的模型不支持当前的素材组合，请调整素材或换一个模型。")
    times = found.get("times")
    if times and spec["seconds"] not in times:      # 不拦的话对方会改成边界值，按改过的扣费
        raise ApiFail(f"这个接口的模型只能做 {times[0]} 到 {times[-1]} 秒的。" if len(times) > 1 else f"这个接口的模型只能做 {times[0]} 秒的。")
    options = video.limits(row)
    shape = spec["width"] / spec["height"]
    ratios = options["ratios"] or ["16:9", "9:16", "1:1"]
    ratio = spec.get("ratio") if spec.get("ratio") in ratios else _nearest(ratios, shape, _ratio) or "16:9"
    size = str(spec.get("resolution") or "")
    choices = options["resolutions"] or ["768p"]
    if size not in choices:
        size = best_size(choices, found.get("size")) if spec.get("tier") != "fast" else _nearest(choices, 480, lines)
    return {"mode": mode, "duration": spec["seconds"], "ratio": ratio, "resolution": size}


# MiniMax 官方标价，美元 / 秒。768P 是 H3 旗舰；1080P 官方列在 H3-Max。
# https://platform.minimax.io/docs/pricing/overview
OFFICIAL = {
    "minimax-h3-time": {"768p": 0.08, "1080p": 0.16},
    "minimax-h3": {"768p": 0.08, "1080p": 0.16, "2k": 0.13},
}


def prices_for(model):
    return dict(OFFICIAL.get(model) or {})


def quote(model, resolution, seconds):
    rate = prices_for(model).get(resolution)
    if rate is None or not seconds:
        return None
    return round(rate * seconds, 2)


def seconds_ok(row, seconds):
    """简易接口只做 5 秒和 10 秒。其他接口按模型能做的范围，还没测过就先放到 1 到 30 秒。"""
    if not isinstance(seconds, int):
        return False
    return seconds in video.limits({**row, "kind": kind_of(row)})["lengths"]


def span(row):
    options = video.limits(row)
    return options["min_s"], options["max_s"]


def look(row, width, height, resolution="", mode="", ratio=""):
    """接口实际会出的比例和分辨率。简易接口返回空。"""
    if row and kind_of(row) in video.NATIVE:
        return resolution or video.limits(row)["size"]
    if not row or kind_of(row) != "gateway":
        return ""
    plan = gateway_plan(row, {"width": width, "height": height, "seconds": (video.limits(row)["lengths"] or [5])[0],
                              "refs": [], "mode": mode, "ratio": ratio, "resolution": resolution})
    return f"{plan['ratio']} · {plan['resolution']}"


def offers(row):
    """这个接口有几档画质是真有区别的。对方没有更小的画面时，「快速」和「标准」一样大、一样贵。"""
    if kind_of(row) in video.NATIVE:
        return ["standard"]
    if kind_of(row) == "simple":
        return ["standard", "fast"]
    sizes = video.limits(row)["resolutions"]
    return ["standard", "fast"] if sizes and _nearest(sizes, 480, lines) != _nearest(sizes, 768, lines) else ["standard"]


def _gateway_order(row, spec, http):
    from PIL import Image

    if not video.known(row):
        models(row["base_url"], http)       # 目录里写着能做什么，读到就记进能力表
    plan, images = gateway_plan(row, spec), []
    if spec.get("image"):
        with Image.open(spec["image"]) as img:      # 成片比例跟着首帧，先裁成和预览一样的
            buf = BytesIO()
            media.fit_image(img, (spec["width"], spec["height"])).save(buf, "JPEG", quality=95, subsampling=0)
        images.append(_upload(row, "first.jpg", buf.getvalue(), http))
    images += [_upload(row, f"ref{i}.jpg", Path(p).read_bytes(), http) for i, p in enumerate(spec["refs"], 1)]
    more = {}
    for field, kind in (("videos", "video"), ("audio", "audio")):
        paths = spec.get(kind + "_paths") or []
        if paths:
            more[field] = [_upload(row, f"{kind}{i}{p.suffix}", p.read_bytes(), http, MEDIA_TYPES[p.suffix]) for i, p in enumerate(paths, 1)]
    prompt, refs = spec["prompt"], len(spec["refs"])
    if refs and plan["mode"] not in MODES["pair"] and video.capabilities(row).get("anchored"):
        prompt = re.sub(r"参考图\s*([1-9])(?!\d)", lambda m: f"图片{int(m[1]) + 1}" if int(m[1]) <= refs else m[0], prompt)
        names = "、".join(f"图片{i + 2}" for i in range(refs))
        prompt = f"视频从图片1这个画面开始，构图和场景不变。{names}是参考图，用来确定人物、服装和物品的样子。{prompt}"
    body = {"model": row["model"], "prompt": prompt, **more, **plan}
    if images:
        body["images"] = images
    return "/v1/videos/generations", body


MEDIA_TYPES = {".mp4": "video/mp4", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".wav": "audio/wav"}
NO_MONEY = re.compile(r"额度|余额|欠费|用完|quota|balance|billing|insufficient|payment|credit", re.I)


def may_be_accepted(data):
    """响应同时带错误和任务号时，不换路径或重复派发。"""
    if not isinstance(data, dict):
        return False
    return any(isinstance(part, dict) and any(part.get(k) for k in ("id", "task_id", "request_id", "job_id"))
               for part in (data, data.get("data"), data.get("task")))


def refuse(code, data):
    """对方没有受理时，说清原因。都不会扣费。"""
    detail = _detail(data)
    low = detail.lower()
    if code == 429 and not NO_MONEY.search(detail):
        raise Busy("服务商的视频并发额度已满，请等现有任务完成后再试。" if "too many video generations in progress" in low else
                   detail or "服务商限流，请稍后重试。")
    if code == 402 or "insufficient balance" in low or "payment required" in low:
        raise Rejected("视频上游账户余额不足，请联系服务商确认分组可用余额。" if not detail or "insufficient balance" in low or
                       "payment required" in low else detail)
    if "not served by this plugin" in low:
        raise WrongPath("上游未给该视频协议配置所选模型，请核对视频协议和服务商路由。")
    if code in (400, 409, 413, 415, 422, 429):
        raise Rejected(detail or "服务商拒绝提交，请核对参数、权限和余额。")
    if code in (401, 403):
        raise Rejected("接口拒绝了这把密钥，请检查密钥和权限" + (f"：{detail}" if detail else "。"))
    if code == 404:
        raise Rejected(detail or "服务商没有找到这个接口或素材。")
    _ok(code, data)


def _paths(row, spec):
    """自动适配时，依次可以试哪些协议。手动指定的、官方站的不换。"""
    kind = spec.get("route") or video.kind_in_use(row) or kind_of(row)
    if spec.get("route") or not video.auto_route(row):
        return [kind]
    need = "first" if spec.get("mode") in (None, "", "first") else spec["mode"]
    return [kind, *(k for k in video.FALLBACK if k != kind and need in video.WIRE[k]
                    and not (k == "media-task" and video.needs_public_frame({**row, "kind": k})))]


def _order(row, spec, http, wait):
    """提交，返回 (实际用的配置, 对方的答复)。

    只有对方明确没受理时才再试：没有这个路径就换下一种协议，忙就排队等。断线时说不准收到没有，绝不自动重发。
    """
    wrong = None
    try:
        actual = BOOK.effective(row) if video.auto_route(row) and not spec.get("route") else row
    except Fail as e:
        raise Rejected(e.message) from None
    for kind in _paths(row, spec):
        use = actual if kind == kind_of(actual) else {**actual, "kind": kind}
        for pause in (*QUEUE, 0):
            try:
                data = _submit(use, spec, http, wait)
            except MissingModel:
                BOOK.record(row, "missing", code=404)
                if not video.auto_route(row) or spec.get("route"):
                    raise
                from providers import reidentify
                if spec.get("on_unsent"):
                    spec["on_unsent"]()
                updated = reidentify(use, http)
                if not updated:
                    raise
                use = updated
                data = _submit(use, spec, http, wait)
            except WrongPath as e:
                BOOK.record(row, "route", protocol=kind)
                wrong = wrong or e
                break
            except Busy:
                if not pause:
                    raise
                if spec.get("on_unsent"):
                    spec["on_unsent"]()
                spec["on_phase"]("waiting")
                wait(pause)
                continue
            if video.auto_route(row) and (data.get("task_id") or data.get("id") or _ready(data)):
                BOOK.learn_path(row, kind)
            if spec.get("on_route"):
                spec["on_route"](kind)
            return use, data
        if spec.get("on_unsent"):
            spec["on_unsent"]()
    raise wrong


def _submit(row, spec, http, wait):
    kind = kind_of(row)
    if kind == job_site.KIND:
        data = video.normalize(kind, job_api.order(row, spec, http, wait))
        _fail(data)
        return data
    if kind in video.NATIVE:
        if video.needs_public_frame(row) and spec.get("image") and not spec.get("frame_url"):
            raise Rejected("这个模型需要公网 HTTPS 首帧地址，请配置 CANVAS_PUBLIC_URL 或使用 MiniMax-H3。")
        try:
            url, body = video.generate(root(row), row, spec)
        except Fail as exc:
            raise Rejected(exc.message) from None
    else:
        path, body = (_gateway_order if kind == "gateway" else _simple_order)(row, spec, http)
        url = root(row) + path
    if spec["stop"]():
        raise ApiFail("这条已经取消。")
    if spec.get("on_send"):
        spec["on_send"]()       # 从这里开始对方可能受理并扣费
    headers = {**headers_for(row), "Idempotency-Key": f"h3-{spec['id']}"} if spec.get("id") else headers_for(row)
    try:
        payload = {"form": body} if isinstance(body, list) else {"body": body}
        code, data = http.request("POST", url, headers, timeout=180, **payload)
    except Unreachable as e:
        if e.sent:
            raise ApiFail("提交时连接断了，对方可能已经开始做。请管理员先到对方后台看一眼，再决定要不要重试。") from None
        raise
    if code >= 400 and may_be_accepted(data):
        raise ApiFail("服务商同时返回了错误和任务编号，请核对生成记录，避免重复提交。")
    if code in (404, 405, 501) and not (kind == "media-task" and isinstance(data, dict) and "model" in _detail(data).lower()):
        detail = _detail(data).lower()
        if "model" not in detail and "模型" not in detail or "url" in detail or "route" in detail:
            raise WrongPath(f"服务商未提供匹配的视频提交路径（HTTP {code}），请尝试其他视频接口。")
        raise MissingModel("服务商没有找到这个模型，请从最新列表里重新选择。（" + _detail(data) + "）")
    if code in (401, 403):
        BOOK.record(row, "denied", code=code)
    if code in (400, 413, 422):
        message = _detail(data).lower()
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            message += " " + str(data["error"].get("param", "")).lower()
        field = next((key for key in ("resolution", "duration", "aspect_ratio", "ratio", "image")
                      if key in message), None)
        if field or code == 413:
            BOOK.record(row, "limit", field=field or "image", code=code, size=spec.get("resolution", ""),
                        seconds=spec["seconds"], mode=spec.get("mode", "first"))
    if kind == "media-task" and code in (400, 422):
        error = data.get("error") if isinstance(data, dict) else None
        error = error if isinstance(error, dict) else {}
        field = str(error.get("param") or "")
        trace = str(error.get("request_id") or "")
        detail = _detail(data) or "请核对模型和生成参数。"
        if detail == "请求参数不合法，请检查后重试。":
            detail = "服务商未说明具体原因。" if not field else ""
        if re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.\[\]-]{0,59}", field):
            detail += f"请检查字段 {field}。"
        if re.fullmatch(r"[A-Za-z0-9_-]{6,80}", trace):
            detail += f"请求编号 {trace}"
        raise Rejected(f"服务商拒绝了 {row['model']} 的请求（HTTP {code}）。{detail}")
    if code == 404:
        raise Rejected("服务商未找到媒体模型，请从最新目录重新选择并检查账号权限。")
    if 400 <= code < 500:
        refuse(code, data)
    _ok(code, data)
    data = video.normalize(kind, data)
    _fail(data)
    return data


def run(row, spec, out, on_step, on_phase, http):
    """提交并等到成片写进 out。spec['stop']() 变真就停；spec['paused']() 变真就抛 Paused，任务留着下次接着问。"""
    try:
        _run(row, spec, out, on_step, on_phase, http)
    except ApiFail as e:        # 有的平台会把密钥写进报错里
        key = row["api_key"]
        detail = e.user_message
        if key:
            detail = detail.replace(key, masked(key))
        for key in ("image_urls", "video_urls", "audio_urls"):
            for url in spec.get(key, []):
                detail = detail.replace(url, "[素材链接]")
        if spec.get("frame_url"):
            detail = detail.replace(spec["frame_url"], "[首帧链接]")
        if detail != e.user_message:
            raise (Rejected if isinstance(e, Rejected) else ApiFail)(detail) from None
        raise


def _run(row, spec, out, on_step, on_phase, http):
    paused = spec.get("paused") or (lambda: False)
    start, seen, task = time.monotonic(), 0, spec.get("task") or ""

    def take(payload):
        on_phase("fetching")
        Path(out).write_bytes(_video(row, payload, http))

    def rest(seconds):
        """等一会儿，期间能取消、能随服务重启暂停。"""
        for _ in range(max(1, round(seconds * 2))):
            if spec["stop"]():
                raise ApiFail("这条已经取消。")
            if paused():
                raise Paused
            http.sleep(0.5)

    if not task:
        on_phase("preparing")
        row, data = _order(row, {**spec, "on_phase": on_phase}, http, rest)
        if _ready(data):
            return take(data)
        task = str(data.get("task_id") or data.get("id") or "").strip()
        if not task or task in (".", "..") or "/" in task or len(task) > 200:
            raise ApiFail("接口没有返回任务号。")
        if spec.get("on_task"):
            spec["on_task"](task)
    elif spec.get("route"):
        row = {**row, "kind": spec["route"]}
    on_phase("remote")
    deadline, lost_at, missing = start + spec["timeout"], None, 0
    kind = kind_of(row)
    prefix = video.base(root(row), kind) + video.task_path(kind) if kind in video.NATIVE else root(row) + "/v1/videos"
    url, percent = prefix + "/" + urllib.parse.quote(task, safe=""), kind != "simple"
    while time.monotonic() < deadline:
        rest(ASK_EVERY)
        try:
            code, data = http.request("GET", url, headers_for(row), timeout=60)
            missing = missing + 1 if code == 404 else 0
            # 刚提交完可能还查不到；对方忙或限流也不算这条失败
            shaky = code in (408, 425, 429) or code >= 500 or 0 < missing < 4
        except Unreachable:
            shaky = True
        if shaky:
            lost_at = lost_at or time.monotonic()
            if time.monotonic() - lost_at > PATIENCE:
                raise ApiFail("一直问不到这条的结果，对方可能还在做。过一会儿点「重新取片」，不会另外下单。")
            continue
        lost_at = None
        _ok(code, data)
        data = video.normalize(kind, data)
        _fail(data)
        if kind in video.NATIVE and _status(data) in DONE and not _ready(data):
            if kind in ("videos-json", "openai-video"):
                # 部分中转仅在独立的内容接口返回视频。使用本次查询地址，保留网关路径和原任务号。
                return take({"video_url": url + "/content"})
            raise ApiFail("服务商已完成任务，但未提供可下载的视频地址，请核对原任务。")
        if _ready(data):
            return take(data)
        if spec.get("on_eta") and type(data.get("eta")) is int:
            spec["on_eta"](data["eta"])
        done = _progress(data.get("progress"), percent)
        if done > seen:         # 对方内部换线路重做时进度会往回掉，页面上不跟着掉
            seen = done
            on_step(done, 100, time.monotonic() - start)
    raise ApiFail("接口太久没有返回视频，已经停止等待。过一会儿点「重新取片」，不会另外下单。")
