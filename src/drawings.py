"""图片生成任务。提交后就在后台做，关掉或刷新页面都不影响，做完在作品里和画布上都找得到。"""
import json
import logging
import secrets
import threading
import time
from pathlib import Path

from basics import Fail, write_json

log = logging.getLogger("h3")
PER_USER, TOTAL = 6, 16
KEEP = 86400            # 做完没看到的，留一天


class Drawings:
    def __init__(self, folder):
        self.path, self.lock = Path(folder) / "drawings.json", threading.RLock()
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            self.rows = {r["id"]: r for r in rows if isinstance(r, dict) and r.get("id")}
        except (OSError, ValueError, TypeError):
            self.rows = {}
        for row in self.rows.values():
            if row["status"] == "running":
                row.update(status="failed", finished=time.time(), uncertain=True,
                           error="服务重启时这张正在生成。请先看看作品里有没有，再决定要不要重做。")
        if self.rows:
            self._save()

    def _save(self):
        now = time.time()
        for key in [k for k, r in self.rows.items() if r["status"] != "running" and now - (r["finished"] or 0) > KEEP]:
            del self.rows[key]
        write_json(self.path, list(self.rows.values()))

    def start(self, user, work, *, prompt, model, ratio="", sources=(), key=None, board="", node="", shot=""):
        """work 不带参数，返回 {"asset": …}。同一个请求编号再提交一次，拿到的还是原来那张。"""
        with self.lock:
            same = next((r for r in self.rows.values() if key and r["key"] == key and r["owner"] == user.name), None)
            if same:
                return self.view(same)
            running = [r["owner"] for r in self.rows.values() if r["status"] == "running"]
            if running.count(user.name) >= PER_USER or len(running) >= TOTAL:
                raise Fail(429, f"同时最多生成 {PER_USER} 张，请等前面的做完再提交。这次没有提交，不会扣费。")
            row = dict(id=secrets.token_hex(12), owner=user.name, key=key, status="running", created=time.time(), finished=None,
                       prompt=prompt, model=model, ratio=ratio, sources=list(sources), board=board, node=node, shot=shot,
                       asset=None, error="", uncertain=False)
            self.rows[row["id"]] = row
            self._save()
        threading.Thread(target=self._run, args=(row, work), daemon=True, name="h3-draw").start()
        return self.view(row)

    def _run(self, row, work):
        try:
            asset = work()["asset"]
            update = dict(status="done", asset={k: asset[k] for k in ("id", "width", "height")})
        except Fail as e:
            update = dict(status="failed", error=e.message, uncertain=bool(getattr(e, "uncertain", False)))
        except Exception:
            log.exception("图片任务 %s 失败", row["id"])
            update = dict(status="failed", error="生成时出错了，请先看看作品和用量记录，再决定要不要重做。", uncertain=True)
        with self.lock:
            row.update(update, finished=time.time())
            self._save()

    @staticmethod
    def view(row):
        return {k: v for k, v in row.items() if k not in ("owner", "key")}

    def listing(self, user):
        """正在做的，和做完还没确认看到的。"""
        with self.lock:
            return [self.view(r) for r in sorted(self.rows.values(), key=lambda r: r["created"]) if r["owner"] == user.name]

    def seen(self, user, ident):
        with self.lock:
            row = self.rows.get(ident)
            if row and row["owner"] == user.name and row["status"] != "running":
                del self.rows[ident]
                self._save()
