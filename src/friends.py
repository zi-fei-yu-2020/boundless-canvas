"""账号与权限。保存在 friends.json，不修改只读的 config.json。"""
import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass, field, replace

from basics import Fail, write_json

NAME_MAX = 12
DAILY_MAX = 100
ITERATIONS = 600_000


@dataclass
class User:
    name: str
    credential_hash: bytes = field(repr=False)
    disabled: bool
    daily: int | None
    admin: bool
    shared: bool = True
    id: str = ""
    joined: float | None = None
    password: dict | None = field(default=None, repr=False)
    epoch: str = ""
    shared_text: bool = False
    shared_image: bool = False
    text_daily: int | None = None
    image_daily: int | None = None
    video_daily: int | None = None
    count_personal: bool = True
    budget_cny: int | None = None
    budget_usd: int | None = None


SWITCHES = ("shared", "shared_text", "shared_image", "count_personal", "disabled")
CAPS = ("text_daily", "image_daily", "video_daily", "budget_cny", "budget_usd")

GRANTS = ("shared_text", "shared_image", "shared")
DEFAULT_FIELDS = {*GRANTS, *CAPS, "daily", "count_personal"}


def clean_name(raw):
    if not isinstance(raw, str):
        raise Fail(400, "请填写用户名。")
    name = "".join(c for c in unicodedata.normalize("NFKC", raw) if c == " " or unicodedata.category(c)[0] not in "CZ")
    name = re.sub(" +", " ", name).strip()
    if not name or len(name) > NAME_MAX:
        raise Fail(400, f"用户名需要 1 到 {NAME_MAX} 个字。")
    return name


def clean_key(name):
    return unicodedata.normalize("NFKC", name).casefold().replace(" ", "")


def password_hash(password, salt, rounds):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), rounds).hex()


def credentials(password):
    if not isinstance(password, str) or not 8 <= len(password) <= 128 or not password.strip():
        raise Fail(400, "密码需要 8 到 128 个字符，不能全为空格。")
    salt = secrets.token_hex(16)
    try:
        value = password_hash(password, salt, ITERATIONS)
    except UnicodeError:
        raise Fail(400, "密码中含有无效字符。") from None
    return {"password": {"salt": salt, "rounds": ITERATIONS, "hash": value}}


def changes(body):
    if not body or body.keys() - {*SWITCHES, *CAPS, "daily", "password"}:
        raise Fail(400, "请检查提交的账号设置。")
    result = body.copy()
    for key in SWITCHES:
        if key in body and not isinstance(body[key], bool):
            raise Fail(400, "请检查账号状态和权限。")
    for key in CAPS:
        value = body.get(key)
        if value is not None and (type(value) is not int or not 0 <= value <= 100000000):
            raise Fail(400, "分类额度和预算须为非负整数，留空不限。")
    daily = body.get("daily")
    if daily is not None and (type(daily) is not int or not 1 <= daily <= DAILY_MAX):
        raise Fail(400, f"每天额度应在 1 到 {DAILY_MAX} 之间，留空表示不限。")
    if "password" in body:
        result.update(credentials(body["password"]))
    if body.get("disabled"):
        result["epoch"] = secrets.token_hex(12)
    return result


def account(row, base=None):
    password = row.get("password")
    if password is None:
        if base is None:
            raise ValueError("用户记录缺少密码摘要")
        key = base.credential_hash
    else:
        key = hashlib.sha256(password["hash"].encode()).digest()
    if base is None:
        base = User(row["name"], key, False, None, False, id=row["id"], joined=row["joined"])
    fields = {k: row[k] for k in (*SWITCHES, *CAPS, "daily", "epoch") if k in row}
    return replace(base, credential_hash=key, password=password, **fields)


class Friends:
    def __init__(self, path):
        self.path, self.lock = path, threading.RLock()
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"friends": []}
        self.rows = raw["friends"]
        self.overrides = raw.get("overrides", {})
        self.retired = set(raw.get("retired", []))
        self.registration = raw.get("registration", True)
        self.defaults = raw.get("defaults", {})
        self._fixed = self._users = None

    def _save(self, **updates):
        data = dict(friends=self.rows, overrides=self.overrides, retired=sorted(self.retired),
                    registration=self.registration, defaults=self.defaults)
        data.update(updates)
        write_json(self.path, data)
        self._fixed = self._users = None
        self.defaults = data["defaults"]
        self.rows, self.overrides = data["friends"], data["overrides"]
        self.retired, self.registration = set(data["retired"]), data["registration"]

    def users(self, fixed):
        with self.lock:
            # 配置重载和账号写盘都替换整份数据，登录校验可以复用同一份快照。
            if self._fixed is fixed:
                return self._users
            users = {r["name"]: account(r) for r in self.rows}
            for name, user in fixed.items():
                if user.admin:
                    users[name] = user
                elif name not in self.retired:
                    users[name] = account(self.overrides.get(name, {}), user)
            self._fixed, self._users = fixed, users
            return users

    def set_registration(self, enabled):
        if not isinstance(enabled, bool):
            raise Fail(400, "请选择是否开放注册。")
        with self.lock:
            self._save(registration=enabled)

    def new_user_defaults(self, config):
        return {**dict.fromkeys(GRANTS, False), **dict.fromkeys(CAPS),
                "daily": config.default_daily, "count_personal": True, **self.defaults}

    def set_defaults(self, body, config):
        if body.keys() - DEFAULT_FIELDS:
            raise Fail(400, "默认权限只能设置共享资源和额度。")
        fields = changes(body)
        with self.lock:
            self._save(defaults={**self.defaults, **fields})
            return self.new_user_defaults(config)

    def add(self, body, config, taken, public=False):
        if public and not self.registration:
            raise Fail(403, "注册已关闭，请联系管理员添加账号。")
        body = body.copy()
        name = clean_name(body.pop("name", None))
        if "password" not in body or (public and set(body) != {"password"}):
            raise Fail(400, "请填写用户名和密码。")
        fields = changes(body)
        with self.lock:
            if public and not self.registration:
                raise Fail(403, "注册已关闭，请联系管理员添加账号。")
            names = {*taken, *config.fixed, *self.overrides, *(r["name"] for r in self.rows)}
            if clean_key(name) in {clean_key(n) for n in names | self.retired}:
                raise Fail(409, "这个用户名已被使用，请换一个。")
            row = dict(id=secrets.token_hex(12), name=name, joined=time.time(), disabled=False,
                       **self.new_user_defaults(config))
            row.update(fields)
            self._save(friends=[*self.rows, row])
        return account(row)

    def batch(self, body, config):
        """按预览时的账号 ID 一次写入，避免把新注册用户或已另行授权的账号意外纳入。"""
        ids, patch = body.get("ids"), body.get("changes")
        scope = body.get("apply")
        if (body.keys() - {"ids", "changes", "apply", "expected"}
                or not isinstance(ids, list) or not ids or not all(isinstance(uid, str) for uid in ids)
                or len(set(ids)) != len(ids) or not isinstance(patch, dict)
                or patch.keys() - (DEFAULT_FIELDS | {"disabled"})
                or scope not in (None, "unassigned", "all", "selected")):
            raise Fail(400, "请检查选中的账号和批量设置。")
        changes(patch)
        with self.lock:
            users = {u.id: u for u in config.users.values()}
            if any(uid not in users for uid in ids):
                raise Fail(409, "账号列表已变化，请刷新后重新选择。")
            targets = [users[uid] for uid in ids]
            if any(u.admin for u in targets):
                raise Fail(403, "批量操作不能包含管理员。")
            if scope:
                if patch != self.new_user_defaults(config):
                    raise Fail(409, "新用户默认权限已变化，请刷新后重试。")
                if scope == "unassigned" and any(getattr(u, k) for u in targets for k in GRANTS):
                    raise Fail(409, "有用户已获得授权，请刷新后重新确认。")
            updates = {}
            for user in targets:
                diff = {k: v for k, v in patch.items() if getattr(user, k) != v}
                if diff:
                    updates[user.id] = (user, changes(diff))
            if "expected" in body and body["expected"] != len(updates):
                raise Fail(409, "实际影响人数已变化，请刷新后重新确认。")
            if updates:
                self._update(updates)
            return {"updated": len(updates)}

    def _update(self, updates):
        # 调用方持有 lock。配置文件中的普通账号用 overrides 保存，注册账号直接更新。
        overrides = self.overrides.copy()
        for user, fields in updates.values():
            if user.id.startswith("fixed-"):
                overrides[user.name] = {**overrides.get(user.name, {}), **fields}
        rows = [{**r, **updates[r["id"]][1]} if r["id"] in updates else r for r in self.rows]
        self._save(friends=rows, overrides=overrides)

    def change(self, user, fields):
        """fields 为 None 时注销账号，只保留不可重复使用的名字。"""
        if user.admin:
            raise Fail(403, "管理员账号由服务器配置管理。")
        with self.lock:
            if fields is not None:
                self._update({user.id: (user, fields)})
                return
            rows = [r for r in self.rows if r["name"] != user.name]
            overrides = self.overrides.copy()
            overrides.pop(user.name, None)
            retired = self.retired | {user.name}
            self._save(friends=rows, overrides=overrides, retired=sorted(retired))
