"""单机用量账本。金额用百万分之一货币单位，报价不代替已核实的账单。"""
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime
from decimal import Decimal

from basics import BEIJING, Fail

SCALE = 1000000
UNITS = {"text": "文字次数", "image": "图片张数", "video": "视频秒数"}


def price(currency, raw):
    if currency not in ("CNY", "USD") or not isinstance(raw, str) or (
            raw and not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,6})?", raw)):
        raise Fail(400, "金额需为非负数，最多 6 位小数，支持人民币或美元。")
    return currency, raw


def quote(row, units=1, size=""):
    """分清晰度填了单价的，按实际要用的那一档算。"""
    raw = (row.get("size_prices") or {}).get(size) or row.get("price", "")
    currency, raw = price(row.get("currency", "CNY"), raw)
    return currency, int(Decimal(raw) * SCALE) * units if raw else None


def today():
    return datetime.now(BEIJING).date().isoformat()


def token_count(data):
    if not isinstance(data, dict):
        return None
    usage = data.get("usage") or data.get("usageMetadata")
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens", usage.get("totalTokenCount"))
    if total is None and all(type(usage.get(k)) is int for k in ("input_tokens", "output_tokens")):
        total = usage["input_tokens"] + usage["output_tokens"]
    return total if type(total) is int and 0 <= total <= 10**10 else None


def request_key(request):
    value = request.headers.get("Idempotency-Key")
    if value is not None and not re.fullmatch(r"[a-zA-Z0-9_.-]{8,100}", value):
        raise Fail(400, "请求编号格式不正确。")
    return value


def entry(ident, category, model, quantity, payer, operation, batch=None, key=None, size=""):
    currency, estimate = quote(model, quantity, size)
    return dict(id=ident, category=category, model=model.get("model") or model.get("name") or "未命名模型",
                binding=model.get("id", ""), revision=model.get("revision", ""), payer=payer,
                quantity=quantity, currency=currency, estimate=estimate, operation=operation,
                batch=batch, request_key=key)


class Usage:
    def __init__(self, folder):
        self.path = folder / "usage.sqlite3"
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks(
                  id TEXT PRIMARY KEY, owner TEXT NOT NULL, day TEXT NOT NULL, category TEXT NOT NULL,
                  model TEXT, binding TEXT, revision TEXT, payer TEXT NOT NULL, quantity INTEGER NOT NULL,
                  counted INTEGER, currency TEXT, estimate INTEGER, actual INTEGER, tokens INTEGER,
                  operation TEXT, batch TEXT, request_key TEXT, status TEXT, reason TEXT DEFAULT '',
                  created REAL, started REAL, finished REAL, checked_by TEXT, checked_at REAL,
                  UNIQUE(owner,request_key));
                CREATE INDEX IF NOT EXISTS daily_usage ON tasks(day,owner,category);
                CREATE INDEX IF NOT EXISTS by_batch ON tasks(batch);
                CREATE TABLE IF NOT EXISTS deadlines(batch TEXT PRIMARY KEY,expires REAL);
            """)

    @contextmanager
    def db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    @staticmethod
    def _expire(db):
        now = time.time()
        db.execute("""UPDATE tasks SET status='cancelled',reason='报价过期，未派发',finished=?
                      WHERE status='reserved' AND batch IN (SELECT batch FROM deadlines WHERE expires<=?)""",
                   (now, now))
        db.execute("DELETE FROM deadlines WHERE expires<=?", (now,))

    def held_shares(self, owner, exclude=None):
        with self.db() as db:
            return db.execute("""SELECT coalesce(sum((quantity+4)/5),0) FROM tasks JOIN deadlines USING(batch)
                               WHERE owner=? AND day=? AND status='reserved' AND category='video'
                               AND counted=1 AND id!=? AND expires>?""",
                              (owner, today(), exclude or "", time.time())).fetchone()[0]

    def _insert(self, db, user, row, status):
        now = time.time()
        counted = user.count_personal or row["payer"] != "personal"
        day = today()
        if row["request_key"] and db.execute("SELECT 1 FROM tasks WHERE owner=? AND request_key=?",
                                             (user.name, row["request_key"])).fetchone():
            raise Fail(409, "这次提交服务器已经收到过，没有重复下单。请先看作品或用量记录；确实要再做一次，就再点一下。")
        if counted:
            cap = getattr(user, row["category"] + "_daily")
            budget = getattr(user, "budget_" + row["currency"].lower())
            active = " FROM tasks WHERE owner=? AND day=? AND counted=1 AND status NOT IN ('failed','cancelled')"
            if cap is not None:
                used = db.execute("SELECT coalesce(sum(quantity),0)" + active + " AND category=?",
                                  (user.name, day, row["category"])).fetchone()[0]
                if used + row["quantity"] > cap:
                    raise Fail(429, "今天的" + UNITS[row["category"]] + "额度不足，当前上限为 " + str(cap) + "。")
            if budget is not None and row["payer"] != "gpu":
                if row["estimate"] is None:
                    raise Fail(409, "已设置日预算，此模型缺少单价，请先填写。")
                spent, unknown = db.execute("""SELECT coalesce(sum(coalesce(actual,estimate)),0),
                    count(*)-count(coalesce(actual,estimate))""" + active + " AND currency=? AND payer!='gpu'",
                    (user.name, day, row["currency"])).fetchone()
                if unknown:
                    raise Fail(409, "今日有金额未知的任务，请先核对费用。")
                if spent + row["estimate"] > budget * SCALE:
                    raise Fail(429, "今日 " + row["currency"] + " 预算不足，已包含待处理任务的预留费用。")
        try:
            db.execute("""INSERT INTO tasks(id,owner,day,category,model,binding,revision,payer,quantity,counted,
                        currency,estimate,operation,batch,request_key,status,created,started)
                        VALUES(:id,:owner,:day,:category,:model,:binding,:revision,:payer,:quantity,:counted,
                        :currency,:estimate,:operation,:batch,:request_key,:status,:created,:started)""",
                       dict(row, owner=user.name, day=day, counted=counted, status=status, created=now,
                            started=now if status == "running" else None))
        except sqlite3.IntegrityError:
            raise Fail(409, "请求已记录，未重复派发。") from None

    def reserve(self, user, rows, expires):
        with self.db(True) as db:
            self._expire(db)
            db.execute("INSERT INTO deadlines VALUES(?,?)", (rows[0]["batch"], expires))
            for row in rows:
                self._insert(db, user, row, "reserved")

    def begin(self, user, row):
        with self.db(True) as db:
            self._expire(db)
            held = db.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone()
            if held:
                if (held["owner"] != user.name or held["status"] != "reserved" or not held["batch"] or
                        any(held[k] != row[k] for k in ("category","binding","payer","quantity","currency","estimate","revision"))):
                    raise Fail(409, "任务已处理或报价发生变化，请重新核对。")
                # 跨日或管理员重新设置额度时重新检查，仍在一个事务内。
                row = {**row, "batch": held["batch"]}
                db.execute("DELETE FROM tasks WHERE id=?", (row["id"],))
            self._insert(db, user, row, "running")

    def finish(self, ident, status, reason="", tokens=None, *, reserved_only=False):
        with self.db(True) as db:
            db.execute("""UPDATE tasks SET status=?, reason=?, finished=?, tokens=?
                       WHERE id=? AND status IN ('reserved',?)""",
                       (status, reason or "", time.time(), tokens, ident, "reserved" if reserved_only else "running"))

    def reopen(self, ident):
        """重新取片：把还没核实费用的「待核实」记录改回进行中，取到后记为完成。"""
        with self.db(True) as db:
            db.execute("""UPDATE tasks SET status='running', reason='', finished=NULL
                       WHERE id=? AND status='unknown' AND actual IS NULL""", (ident,))

    def video(self, job):
        if job.status in ("queued", "running"):
            return
        status, sent = job.status, job.sent or bool(job.remote)
        if job.channel and status != "done" and not job.rejected and sent:
            status = "unknown"
        self.finish(job.id, status, job.error if not job.channel else {
            "unknown": "受理结果不明，请核对服务商记录。",
            "failed": "视频请求失败，详情见作品。" if sent else "还没发给服务商就中断了，没有费用。"
        }.get(status, ""))

    def recover(self, jobs, batches):
        items = {item["attempt"]: item for batch in batches.values() for item in batch["items"]}
        with self.db(True) as db:
            self._expire(db)
            pending = db.execute("SELECT id,status FROM tasks WHERE status IN ('running','reserved')").fetchall()
        for row in pending:
            ident = row["id"]
            item = items.get(ident, {})
            if ident in jobs:
                self.video(jobs[ident])
            elif row["status"] == "reserved":
                if item.get("status") != "waiting":
                    self.finish(ident, "cancelled", "未派发，已释放预留。")
            else:
                self.finish(ident, "done" if item.get("status") == "done" else "unknown", "服务重启后恢复。")

    def run(self, user, model, operation, execute, attempt, key, authorize):
        """只在准备发出首个生成请求时预留。目录、参数检查和本地操作不占额度。"""
        ident = attempt or secrets.token_hex(12)
        payer = "shared" if model["id"].startswith("shared-") else "personal"
        row = entry(ident, model["category"], model, 1, payer, operation, key=key)
        started, code, tokens = False, None, None

        def meter(response, data):
            nonlocal started, code, tokens
            if response is None:
                code = None  # 新路径若断线，不能沿用上次明确拒绝的状态码。
                if not started:         # 换协议再试时仍是同一单
                    self.begin(authorize(), row)
                    started = True
            else:
                code, tokens = response, token_count(data)

        try:
            result = execute({**model, "_meter": meter})
        except Exception as exc:
            if started:
                rejected = code in (400, 401, 402, 403, 404, 422, 429)
                reason = exc.message if isinstance(exc, Fail) else "请求中断，请核实扣费。"
                self.finish(ident, "failed" if rejected else "unknown", reason, tokens)
                if not rejected and isinstance(exc, Fail):
                    exc.uncertain = True
            raise
        if started:
            self.finish(ident, "done", tokens=tokens)
        return result

    def reconcile(self, user, ident, body):
        currency, amount = price(body.get("currency"), body.get("actual"))
        if not amount or body.get("result") not in ("done", "failed") or (
                body["result"] == "failed" and Decimal(amount) != 0):
            raise Fail(400, "请输入核实金额，未受理的请求金额应为零。")
        with self.db(True) as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (ident,)).fetchone()
            if not row or (row["payer"] == "personal" and row["owner"] != user.name) or (
                    row["payer"] == "shared" and not user.admin) or row["payer"] == "gpu":
                raise Fail(403, "仅付款方可核对该记录。")
            if (row["status"] not in ("done","unknown") or row["actual"] is not None or
                    row["currency"] != currency or (row["status"] == "done" and body["result"] != "done")):
                raise Fail(409, "记录状态或币种不匹配，请刷新后核对。")
            db.execute("""UPDATE tasks SET actual=?,status=?,checked_by=?,checked_at=? WHERE id=?""",
                       (int(Decimal(amount)*SCALE), body["result"], user.name, time.time(), ident))
            return row["batch"]

    def report(self, user, everyone, filters, page):
        day = filters.get("day") or today()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise Fail(400, "请选择日期。")
        query, args = " FROM tasks WHERE day=?", [day]
        if not everyone:
            query += " AND owner=?"
            args.append(user.name)
        for field in ("category", "status", "owner", "payer"):
            if filters.get(field):
                query += " AND " + field + "=?"
                args.append(filters[field])
        if filters.get("model"):
            query += " AND instr(lower(model),lower(?))>0"
            args.append(filters["model"])
        with self.db(True) as db:
            self._expire(db)
            count = db.execute("SELECT count(*)" + query, args).fetchone()[0]
            pages = max(1, (count + 29)//30)
            page = min(max(page, 1), pages)
            rows = db.execute("""SELECT id,owner,category,model,payer,quantity,currency,estimate,actual,tokens,
                              status,reason,operation,created,started,finished,checked_at,counted""" + query +
                              " ORDER BY created DESC,id DESC LIMIT 30 OFFSET ?", [*args, (page-1)*30]).fetchall()
            totals = db.execute("""SELECT payer,category,currency,sum(quantity) quantity,sum(tokens) tokens,
                                sum(estimate) estimate,sum(actual) actual,
                                sum(CASE WHEN actual IS NULL AND estimate IS NULL THEN 1 ELSE 0 END) unknown,
                                sum(CASE WHEN actual IS NULL THEN 1 ELSE 0 END) unverified""" + query +
                                " AND status NOT IN ('cancelled','failed') GROUP BY payer,category,currency", args).fetchall()
        return dict(day=day, items=[dict(r) for r in rows], totals=[dict(r) for r in totals],
                    page=page, pages=pages, count=count, scale=SCALE)
