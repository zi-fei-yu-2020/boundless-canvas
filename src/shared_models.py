"""站点授权与连接。使用现有数据卷密钥，凭据与个人配置分开保存。"""
import json
import uuid
from contextlib import contextmanager

import providers
import suppliers
import channels
from basics import Fail, write_json


def allowed(user, category):
    return user.admin or (category == "text" and user.shared_text) or (category == "image" and user.shared_image)


class Shared:
    # 由 Studio.cond 串行保护，与权限变更同一把锁。
    def __init__(self, folder, cipher):
        self.path = folder / "shared-models.json"
        self.cipher = cipher
        self.pending = folder / "shared-update.json"
        # 一次换密钥可能同时更新共享模型和视频接口。中断后在读取任一配置前完成写入。
        if self.pending.exists():
            self._finish(json.loads(self.pending.read_text(encoding="utf8")))
        self.videos = channels.Channels(folder / "channels.json", cipher)
        self.settings = {}
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf8"))
            self.settings = json.loads(cipher.decrypt(data["data"].encode()))

    def _finish(self, payload):
        write_json(self.path, payload["models"])
        path = self.path.with_name("channels.json")
        write_json(path, payload["videos"])
        path.chmod(0o600)
        self.pending.unlink()

    def _encrypted(self, settings):
        return {"data": self.cipher.encrypt(json.dumps(settings).encode()).decode()}

    @contextmanager
    def directory(self):
        # 先持有 Studio.cond，再锁住同时在更新余额和耗时的共享视频列表。
        with self.videos._lock:
            if self.pending.exists():
                raise Fail(503, "共享配置写入未完成，请检查数据卷并重启服务。")
            settings = dict(self.settings)
            rows = dict(settings.get("bindings", {}))
            keys = dict(settings.get("credentials", {}))
            for src in self.videos.rows:
                ident = src["id"]
                cid = src.get("credential", "channel-" + ident)
                # 旧版表单只更改单个视频的连接，不能复用原供应商的凭据编号。
                if "credential" not in src and cid in keys:
                    cid += "-" + src["revision"]
                keys[cid] = src["api_key"]
                kind = channels.kind_of(src)
                protocol = "fastai-video" if kind == "gateway" and src["base_url"] in suppliers.FAST_URLS else kind
                rows[ident] = {**{k: v for k, v in src.items() if k != "api_key"},
                               "category": "video", "protocol": protocol, "kind": kind, "credential": cid,
                               "model": src.get("model") or "", "auth": src.get("auth") or "bearer",
                               "revision": src.get("revision") or ident}
            yield suppliers.workspace({**settings, "bindings": rows, "credentials": keys})

    def video_default(self, available):
        selected = self.settings.get("default")
        return selected if any(c["id"] == selected for c in available) else None

    def listing(self):
        with self.directory() as settings:
            data = providers.view(settings, True)
            enabled = []
            for item in data["models"]:
                row = settings["bindings"][item["id"]]
                item["enabled"] = bool(row.get("enabled"))
                if item["category"] == "video":
                    if item["enabled"]:
                        enabled.append(item)
                    for field in ("checked", "balance", "typical_s", "learned", "last_success"):
                        if field in row:
                            item[field] = row[field]
            data["defaults"]["video"] = self.video_default(enabled)
            if len(enabled) == 1:
                data["defaults"]["video"] = enabled[0]["id"]
            return data

    @staticmethod
    def _video(row, settings, old):
        """回写原视频格式，保留任务引用、测试结果和原来的网关路由。"""
        url = settings["suppliers"][row["credential"]]["base_url"]
        if row["protocol"] == "fastai-video" and url not in suppliers.FAST_URLS:
            raise Fail(400, "请确认 FastAI 视频网关地址。")
        fields = ("id", "name", "enabled", "revision", "credential", "kind", "model", "auth", "price", "currency", "size_prices", "automatic")
        video = {k: row[k] for k in fields if k in row}
        video.update(base_url=url, api_key=settings["credentials"][row["credential"]])
        if old and channels.same_connection(old, video):
            return {**old, **video}
        video["typical_s"] = 180
        channels.Channels._complete(video)
        return video

    def _persist(self, settings, jobs):
        # 共用供应商时只有凭据和地址共享，接口测试、价格和启用状态仍然按模型保留。
        old = {r["id"]: r for r in self.videos.rows}
        videos, content = {}, {}
        for ident, row in settings["bindings"].items():
            if row["category"] == "video":
                videos[ident] = self._video(row, settings, old.get(ident))
            else:
                content[ident] = row
        if len(videos) > self.videos.LIMIT:
            raise Fail(400, f"最多添加 {self.videos.LIMIT} 个视频接口。")
        for job in jobs:
            if job.status == "running" and job.channel in old:
                prior, current = old[job.channel], videos.get(job.channel)
                if not current or any(current.get(k) != prior.get(k)
                                      for k in ("base_url", "api_key", "kind", "model", "auth", "enabled")):
                    raise Fail(409, "该视频模型有任务正在生成，请在任务结束后再修改连接或停用。")
        saved = {**settings, "bindings": content}
        rows = list(videos.values())
        encrypted = self._encrypted(saved)
        if rows != self.videos.rows:
            payload = {"models": encrypted, "videos": self.videos.sealed(rows)}
            write_json(self.pending, payload)
            self._finish(payload)
            self.videos.rows = rows
        else:
            write_json(self.path, encrypted)
        self.settings = saved

    def supplier(self, body, delete, jobs):
        with self.directory() as settings:
            ident, changes = suppliers.update(settings, body, delete, admin=True)
            changes.pop("video_choice_required", None)
            self._persist({**settings, **changes}, jobs)
            return {"id": ident}

    def configure(self, action, body, jobs):
        if action not in ("save", "delete", "toggle", "default", "catalog", "test"):
            raise Fail(400, "不支持此操作。")
        with self.directory() as settings:
            if action in ("save", "catalog"):
                if not body.get("supplier_id"):
                    raise Fail(400, "请选择共享供应商。")
                row = providers.prepare(settings, body, action == "catalog", shared_video=True)
                if action == "catalog":
                    return row
                if body.get("id"):
                    row["enabled"] = settings["bindings"][row["id"]]["enabled"]
                else:
                    row["id"] = uuid.uuid4().hex[:16] if row["category"] == "video" else "shared-" + uuid.uuid4().hex
            else:
                ident = body.get("id")
                row = providers.resolve(settings, ident) if isinstance(ident, str) else None
                if not row or row["revision"] != body.get("revision"):
                    raise Fail(409, "模型已变更，请刷新页面。")
                if action == "test":
                    return self.videos.get(ident) if row["category"] == "video" else row
                if action == "toggle":
                    row.update(enabled=not row["enabled"], revision=uuid.uuid4().hex)
                if action == "default" and not row["enabled"]:
                    raise Fail(400, "请先启用模型。")
            changes = providers.change(settings, row, action, body.get("default") != "0")
            if not row["enabled"]:
                if changes["default"] == row["id"]:
                    changes["default"] = None
                if changes["defaults"].get(row["category"]) == row["id"]:
                    changes["defaults"].pop(row["category"])
            changes.pop("video_choice_required", None)
            self._persist({**settings, **changes}, jobs)
            return {"id": row["id"], "revision": row["revision"]}

    def resolve(self, user, ident):
        row = providers.resolve(self.settings, ident)
        if not row or not row["enabled"]:
            raise Fail(409, "共享模型已停用或删除，请重新选择。")
        if not allowed(user, row["category"]):
            raise Fail(403, "请联系管理员开通此类共享模型。")
        return row

    def view(self, user, prefs, personal, editor=False):
        result = providers.view(prefs, editor) if personal else {"models": [], "defaults": {}}
        for row in providers.view(self.settings)["models"]:
            if not self.settings["bindings"][row["id"]]["enabled"] or not allowed(user, row["category"]):
                continue
            result["models"].append({**row, "shared": True, "name": "共享 · " + row["name"]})
        ids = {row["id"] for row in result["models"]}
        for category in ("text", "image"):
            selected = prefs.get("defaults", {}).get(category)
            if selected is None:
                selected = self.settings.get("defaults", {}).get(category)
            if selected in ids:
                result["defaults"][category] = selected
            else:
                result["defaults"].pop(category, None)
        return result if personal or result["models"] else None
