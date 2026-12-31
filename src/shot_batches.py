"""单机分镜批次。每次派发先持久化意图，收取结果与采用版本分开。"""
import copy
import secrets
import threading
import time

import board_shots
import channels
import media
import providers
import usage
import video_protocols as video
from basics import Fail
from boards import MAX_CARDS
from screenplay import check, digest

TTL = 600                   # 预览出的计划和报价，多久内可以确认
RUN_TTL = 12 * 3600         # 确认以后，衔接镜头和排队项多久内可以继续
PARALLEL = 3                # 同一个人的批量任务最多同时进行几项，避免触发服务商限流
ACTIVE = ("waiting", "pending", "sending", "running")
CATEGORIES = {"text": "文字", "image": "图片", "video": "视频"}


def channel_stamp(row):
    return digest({k: row.get(k) for k in ("id", "model", "base_url", "kind", "api_key", "auth", "resolutions")})


def find_shot(b, sid):
    for i, shot in enumerate(b.get("shots", [])):
        if shot["id"] == sid:
            return i, shot
    raise Fail(409, "分镜已移除，请重新制定计划。")


def selected_job(b, shot, jobs=None):
    """采用版对应的任务。给了 jobs 时只认已经做好的，还在做的不能拿来取尾帧。"""
    found = next((c["job"] for c in b["cards"] if c["id"] == shot["video"]), None)
    return found if jobs is None or found in jobs and jobs[found].status == "done" else None


class Batches:
    def __init__(self, boards, generate, video):
        self.boards, self.studio = boards, boards.studio
        self.generate, self.video = generate, video
        self.rows = boards._load("batches")
        self.lock = boards.lock
        self.plans = {}
        for batch in self.rows.values():
            interrupted = False
            for item in batch["items"]:
                if item["status"] == "sending":
                    interrupted = True
                    job = self.studio.jobs.get(item["attempt"])
                    if job and job.owner == batch["owner"]:
                        item.update(status="running", job=job.id)
                    else:
                        asset = next((a for a in boards.assets.values() if a["owner"] == batch["owner"]
                                      and a.get("board_input", {}).get("attempt") == item["attempt"]), None)
                        if asset:
                            item.update(status="done", asset=asset["id"])
                        else:
                            item.update(status="unknown", reason="服务中断，请先核对服务商记录。")
                elif item["status"] == "pending":
                    interrupted = True
                    item.update(status="failed", reason="服务重启，尚未派发。")
            if interrupted:
                self.save(batch)
            self.sync(batch)

    def save(self, batch):
        self.boards._save("batches", batch)

    def sync(self, batch):
        changed = False
        for item in batch["items"]:
            retired = item.get("model", {}).get("id") == "gpu"
            if item["status"] == "waiting" and (retired or batch["expires"] <= time.time() or batch["board"] not in self.boards.boards):
                self.studio.usage.finish(item["attempt"], "cancelled", "计划失效，未派发", reserved_only=True)
                item.update(status="cancelled", reason="计划失效，已释放预留，请重新预览")
                changed = True
            # 「待核实」的视频可能后来重新取片成功了，跟着更新
            if item["status"] == "unknown" and item.get("job"):
                job = self.studio.jobs.get(item["job"])
                if job and not job.deleted and job.status in ("running", "done"):
                    item.update(status=job.status, reason="")
                    changed = True
            if item["status"] != "running":
                continue
            job = self.studio.jobs.get(item["job"])
            if not job or job.deleted or job.owner != batch["owner"]:
                item.update(status="unknown", reason="任务记录已不可用，请核对作品。")
            elif job.status == "done":
                item.update(status="done")
            elif job.status in ("failed", "cancelled"):
                definite = not job.channel or job.rejected or not (job.sent or job.remote)
                item.update(status="failed" if definite else "unknown",
                            reason=job.error if definite else "接收或扣费状态待核实，请检查服务商记录。")
            else:
                continue
            changed = True
        if changed:
            self.save(batch)

    def owned(self, bid, user):
        self.boards.board(bid, user)
        return [b for b in self.rows.values() if b["board"] == bid and b["owner"] == user.name]

    def get(self, bid, user, key):
        batch = next((r for r in self.owned(bid, user) if r["id"] == key), None)
        if not batch:
            raise Fail(404, "批次不存在。")
        self.sync(batch)
        return batch

    def model(self, user, b, s, op, fallback):
        with self.studio.cond:
            user = self.studio.latest_user(user)
            field = op + "Model"
            ident = s["config"].get(field) or b.get("settings", {}).get(field) or fallback
            if not isinstance(ident, str) or not ident:
                raise Fail(409, "请先选择" + CATEGORIES[op] + "模型。")
            if op == "video" and ident == "gpu":
                raise Fail(409, "原出片方式已下线，请在分镜或项目设置中重新选择视频接口。")
            if op == "video":
                row = self.studio._channel(user, ident)
                if row and not channels.seconds_ok(row, s["seconds"]):
                    raise Fail(400, "视频模型不支持该时长。")
            else:
                row = self.studio.content_model(user, ident)
                if row and row["category"] != op:
                    row = None
            if not row:
                raise Fail(409, "模型已停用，请重新选择。")
            personal = providers.is_personal(ident)
            # 共享网关有内置参考价格。实际折扣、币种和中转费率不能由模型名称推出。
            rates = channels.prices_for(row.get("model")) if not personal else {}
            prices = [round(rate * s["seconds"], 2) for size, rate in rates.items()
                      if not video.limits(row)["resolutions"] or size in video.limits(row)["resolutions"]]
            size = b.get("settings", {}).get("videoSize") if op == "video" else ""
            size = s["config"].get("videoSize") or size
            options = video.limits(row) if op == "video" else {}
            size = size if size in options.get("resolutions", []) else options.get("size", "")
            currency, estimate = usage.quote(row, s["seconds"] if op == "video" else 1, size)
            return dict(id=ident, revision=row.get("revision", ""), name=row.get("name") or "我的接口",
                        currency=currency, price=row.get("price", ""), size=size, size_prices=row.get("size_prices") or {},
                        **(video.options(row) if op == "video" else providers.image_options(row) if op == "image" else {"max_refs": 0}),
                        reference=[min(prices), max(prices)] if prices else None,
                        model=row.get("model", ""), protocol=row.get("protocol", ""), cost=estimate,
                        payer="个人接口" if personal else "共享接口",
                        stamp=channel_stamp(row) if not personal else row["revision"])

    def describe(self, user, b, sid, op, fallback, tail):
        index, s = find_shot(b, sid)
        base = dict(shot=sid, number=index + 1, name=s["name"], seconds=s["seconds"])
        if op != "text" and (s[op] or s[op + "s"]):
            return dict(base, status="skip", reason="已有采用版或候选")
        if tail:
            check(index and op == "video" and not s["image"], "衔接需要上一镜，且当前镜头尚未采用首帧。")
            prev = b["shots"][index - 1]
            base.update(depends=prev["id"], upstream=selected_job(b, prev, self.studio.jobs))
            # 预览期间仅用虚拟首帧，不提取文件。
            b = {**b, "cards": [*b["cards"], dict(id="@tail", type="image", asset="@tail")],
                 "shots": [{**t, "image": "@tail"} if t is s else t for t in b["shots"]]}
        model = self.model(user, b, s, op, fallback)
        plan = board_shots.plan(b, self.boards.profiles, sid, "image" if op == "text" else op)
        if op == "video" and not plan["first"] and not model["inputs"]["text"]:
            return dict(base, status="skip", reason="当前模型需要首帧")
        if op == "text":
            plan["sources"] = []
            base["original"] = s["imagePrompt"]
        elif op == "image":
            base["ratio"] = plan["ratio"]
            check(not model.get("requires_image") or plan["sources"], "此模型需要参考图。")
            check(not plan["ratio"] or not model.get("image_ratios") or plan["ratio"] in model["image_ratios"],
                  "图片模型不支持此画幅。")
        if not plan["prompt"]:
            raise Fail(400, "请先填写动作或提示词。")
        limit = model.get("max_refs", media.REFS_MAX)
        check(len(plan["sources"]) <= limit, "参考图数量超过模型支持范围。")
        if op == "video":
            count = int(bool(plan["first"])) + len(plan["sources"])
            base["mode"] = video.plan_inputs(model["inputs"], count, seconds=s["seconds"])
            sizes = model["inputs"].get("ref_sizes")
            if sizes and base["mode"] in ("pair", "last", "reference") and model["size"] not in sizes:
                model["size"] = video.best_size(sizes)
                model["currency"], model["cost"] = usage.quote(model, s["seconds"], model["size"])
            ratio = s["config"].get("ratio") or b.get("settings", {}).get("ratio")
            if base["mode"] == "text" and ratio in (model["inputs"].get("text_ratios") or model["inputs"]["ratios"]):
                base["ratio"] = ratio       # 没有首帧定画幅，沿用项目里的比例
        return dict(base, model=model, prompt=plan["prompt"], sources=plan["sources"], first=plan["first"],
                    status="waiting" if tail and not base["upstream"] else "pending")

    def build(self, bid, user, args):
        b = self.boards.board(bid, user)
        if b["rev"] != args.get("rev"):
            raise Fail(409, "项目已更新，请重新预览。")
        op, ids, tails = args.get("operation"), args.get("shots"), args.get("tails", [])
        check(op in tuple(CATEGORIES) and isinstance(ids, list) and 1 <= len(ids) <= 40 and
              all(isinstance(s, str) for s in ids) and len(ids) == len(set(ids)) and isinstance(tails, list)
              and all(t in ids for t in tails) and (not tails or op == "video"), "请核对批量范围和衔接设置。")
        if args.get("retry"):
            old = self.get(bid, user, args["retry"])
            retried = {i["shot"] for r in self.owned(bid, user) if r["args"].get("retry") == old["id"]
                       for i in r["items"] if i["status"] != "skip"}
            failed = {i["shot"] for i in old["items"] if i["status"] == "failed"} - retried
            check(old["operation"] == op and set(ids) <= failed, "仅可重试明确失败的镜头。")
        busy = {}
        for batch in self.owned(bid, user):
            if batch["operation"] == op:
                self.sync(batch)
                for item in batch["items"]:
                    status = item["status"]
                    if status in ACTIVE or status == "unknown" or status == "done" and not item.get("collected"):
                        busy[item["shot"]] = "已有任务待核实" if status == "unknown" else "已有任务或待收取结果"
        rows = []
        for sid in ids:
            index, s = find_shot(b, sid)
            if sid in busy:
                rows.append(dict(shot=sid, name=s["name"], number=index+1, seconds=s["seconds"],
                                 status="skip", reason=busy[sid]))
                continue
            try:
                rows.append(self.describe(user, b, sid, op, args.get("fallback"), sid in tails))
            except Fail as e:
                raise Fail(e.status, f"第 {index+1:02} 镜 · {e.message}") from None
        todo = [r for r in rows if r["status"] != "skip"]
        if op != "text":
            needed = len(todo) + sum("depends" in i for i in todo)
            check(len(b["cards"]) + needed <= MAX_CARDS, f"生成结果需要 {needed} 个卡片位置，请先整理画布。")
        totals = {}
        for item in todo:
            model = item["model"]
            if model["cost"] is not None:
                key = model["payer"] + " · " + model["currency"]
                totals[key] = totals.get(key, 0) + model["cost"]
        return dict(operation=op, items=rows, count=len(todo), seconds=sum(i["seconds"] for i in todo),
                    unknown=sum(i["model"]["cost"] is None for i in todo),
                    known=totals, scale=usage.SCALE)

    def preview(self, bid, user, args):
        with self.lock:
            now = time.time()
            self.plans = {k: v for k, v in self.plans.items() if v["expires"] > now}
            if len(self.plans) >= 256:
                self.plans.pop(next(iter(self.plans)))
            args = {k: args[k] for k in ("operation", "shots", "rev", "fallback", "tails", "retry") if k in args}
            check(args.get("fallback") is None or isinstance(args.get("fallback"), str), "默认模型格式不正确。")
            plan = dict(self.build(bid, user, args), id=secrets.token_hex(12), board=bid, owner=user.name,
                        expires=now + TTL, args=args)
            self.plans[plan["id"]] = plan
            return self.view(plan)

    def view(self, batch):
        result = copy.deepcopy({k: v for k, v in batch.items() if k not in ("owner", "args", "public_origin")})
        for item in result["items"]:
            item.get("model", {}).pop("stamp", None)
            if item["status"] == "waiting":
                prev = next((i for i in result["items"] if i["shot"] == item["depends"]), {})
                item["reason"] = ("前镜失败或状态不明，请先处理并采用视频" if prev.get("status") in ("failed", "unknown")
                                  else "请先采用上一镜视频，再继续衔接")
        return result

    def history(self, bid, user):
        with self.lock:
            rows = sorted(self.owned(bid, user), key=lambda b: -b["confirmed"])
            for batch in rows:
                self.sync(batch)
            retried = {(r["args"].get("retry"), i["shot"]) for r in rows for i in r["items"] if i["status"] != "skip"}
            result = [self.view(r) for r in rows]
            for batch in result:
                for item in batch["items"]:
                    if (batch["id"], item["shot"]) in retried:
                        item["retried"] = True
            return result

    def confirm(self, bid, user, key, public_origin=""):
        with self.lock:
            if key in self.rows:
                return self.view(self.get(bid, user, key))
            plan = self.plans.get(key)
            if not plan or plan["owner"] != user.name or plan["board"] != bid or time.time() >= plan["expires"]:
                raise Fail(409, "计划已过期，请重新预览。")
            check(plan["count"], "没有可执行的镜头。")
            current = self.build(bid, user, plan["args"])
            if any(plan[k] != v for k, v in current.items()):
                raise Fail(409, "模型、费用或任务范围发生变化，请重新确认。")
            batch = dict(plan, public_origin=public_origin, confirmed=time.time(), expires=time.time() + RUN_TTL)
            for item in batch["items"]:
                item["attempt"] = secrets.token_hex(12)
            holds = []
            for item in batch["items"]:
                if item["status"] == "skip":
                    continue
                m = item["model"]
                payer = "personal" if providers.is_personal(m["id"]) else "shared"
                op = batch["operation"]
                holds.append(usage.entry(item["attempt"], op, m, item["seconds"] if op == "video" else 1,
                                         payer, "batch-" + op, batch=key, size=m.get("size", "")))
            with self.studio.cond:
                current = self.studio.latest_user(user)
                if batch["operation"] == "video":
                    shares = sum((h["quantity"]+4)//5 for h in holds if current.count_personal or h["payer"] != "personal")
                    if shares:
                        self.studio.check_limits(current, shares, force=True)
                self.studio.usage.reserve(current, holds, batch["expires"])
            try:
                self.save(batch)
            except Exception:
                for hold in holds:
                    self.studio.usage.finish(hold["id"], "cancelled", reserved_only=True)
                raise
            self.rows[key] = batch
            del self.plans[key]
            self.launch(batch, user)
            return self.view(batch)

    def launch(self, batch, user):
        threading.Thread(target=self._drain, args=(batch, user), daemon=True).start()

    def _in_flight(self, owner):
        """调用方拿着 lock。提交中的，加上还在制作的视频。"""
        count = 0
        for batch in self.rows.values():
            if batch["owner"] != owner:
                continue
            for item in batch["items"]:
                if item["status"] == "sending":
                    count += 1
                elif item["status"] == "running":
                    job = self.studio.jobs.get(item.get("job"))
                    count += bool(job and job.status == "running")
        return count

    def _drain(self, batch, user):
        """按镜头顺序派发，有空位才发下一项。等待中的项目可以随时取消。"""
        for item in batch["items"]:
            while not self.studio.stopping:
                with self.lock:
                    if item["status"] != "pending":
                        break
                    if self._in_flight(batch["owner"]) < PARALLEL:
                        self.dispatch(batch, item, user, claim=True)
                        break
                time.sleep(0.2)

    def verify(self, batch, item, user):
        b = self.boards.board(batch["board"], user)
        current = self.describe(user, b, item["shot"], batch["operation"], batch["args"].get("fallback"), "depends" in item)
        if any(item.get(k) != v for k, v in current.items() if k != "status") or current["status"] == "skip":
            raise Fail(409, "输入或模型已变更，请重新规划。")
        return b

    def control(self, bid, user, key, action, rev):
        with self.lock:
            batch = self.get(bid, user, key)
            if action == "cancel":
                for item in batch["items"]:
                    if item["status"] in ("pending", "waiting"):
                        self.studio.usage.finish(item["attempt"], "cancelled", "未派发", reserved_only=True)
                        item.update(status="cancelled", reason="未派发")
            elif action == "resume":
                b = self.boards.board(bid, user)
                if b["rev"] != rev or time.time() >= batch["expires"]:
                    raise Fail(409, "项目已更新或报价已过期，请取消未派发项并重新规划。")
                updates = []
                for item in batch["items"]:
                    if item["status"] != "waiting":
                        continue
                    job = selected_job(b, find_shot(b, item["depends"])[1], self.studio.jobs)
                    if job:
                        self.verify(batch, {**item, "upstream": job}, user)
                        updates.append((item, job))
                check(updates, "请先收取并采用上一镜视频。")
                for item, job in updates:
                    item.update(status="pending", upstream=job)
            else:
                raise Fail(400, "不支持该操作。")
            self.save(batch)
            if action == "resume":
                self.launch(batch, user)
            return self.view(batch)

    def dispatch(self, batch, item, user, *, claim):
        """调用方拿着 lock：先核对并占住名额，慢的部分放到单独线程。"""
        op, bid = batch["operation"], batch["board"]
        try:
            b = self.verify(batch, item, user)
            item["status"] = "sending"
            self.save(batch)
        except Fail as e:
            return self._settle(batch, item, dict(status="failed", reason=e.message))
        except Exception:
            return self._settle(batch, item, dict(status="unknown", reason="未能确定受理状态，请先检查服务商记录。"))
        model = item["model"]
        params = dict(id=model["id"], revision=model["revision"], prompt=item["prompt"],
                      sources=item["sources"], category=op, ratio=item.get("ratio", ""))
        plan = dict(board=bid, shot=item["shot"], attempt=item["attempt"], revision=b["rev"])
        threading.Thread(target=self._send, args=(batch, item, user, params, plan), daemon=True).start()

    def _send(self, batch, item, user, params, plan):
        op, sent = batch["operation"], False
        try:
            if op == "video":
                params.update(mode=item.get("mode", ""), ratio=item.get("ratio", ""), size=item["model"].get("size", ""))
                first = item["first"]
                if item.get("upstream"):
                    job = self.studio.jobs.get(item["upstream"])
                    check(job and job.owner == user.name and not job.deleted and job.status == "done", "上一镜视频不可用。")
                    first = self.boards.asset_from_job(user, job, None)["id"]
                    with self.lock:
                        self.verify(batch, item, user)
                        item["tail"] = first
                        self.save(batch)
                result = self.video(user, params, {**plan, **params, "first": first, "seconds": item["seconds"]},
                                    item["attempt"], item["model"].get("stamp"), public_origin=batch.get("public_origin", ""))
                update = dict(status="running", job=result["id"])
            else:
                sent = True
                result = self.generate(user, params, plan)
                update = dict(status="done", asset=result["asset"]["id"]) if op == "image" else dict(status="done", text=result["text"])
        except Fail as e:
            update = dict(status="unknown" if getattr(e, "uncertain", False) or sent and e.status >= 500 else "failed", reason=e.message)
        except Exception:
            update = dict(status="unknown", reason="未能确定受理状态，请先检查服务商记录。")
        with self.lock:
            self._settle(batch, item, update)

    def _settle(self, batch, item, update):
        if update["status"] in ("failed", "unknown"):
            self.studio.usage.finish(item["attempt"], update["status"], update["reason"], reserved_only=True)
        item.update(update)
        self.save(batch)

    def mark_rejected(self, key, ident):
        with self.lock:
            batch = self.rows.get(key)
            if batch:
                self.sync(batch)
                for item in batch["items"]:
                    if item["attempt"] == ident and item["status"] == "unknown":
                        item.update(status="failed", reason="付款方已核实未受理。")
                        self.save(batch)

    def collect(self, bid, user, key, rev, adopt=False):
        """adopt 为真时，还没有采用版的镜头直接采用这次的结果；已经选过的不动。"""
        with self.lock:
            batch = self.get(bid, user, key)
            b = self.boards.board(bid, user)
            todo = [i for i in batch["items"] if i["status"] == "done" and not i.get("collected")]
            if not todo:
                return self.view(batch)
            if b["rev"] != rev:
                raise Fail(409, "项目已更新，请重新核对。")
            copy_board = {**b, "shots": copy.deepcopy(b["shots"]), "cards": list(b["cards"])}
            cards = copy_board["cards"]
            x = max((c["x"] for c in cards), default=-360) + 360
            op = batch["operation"]
            for n, item in enumerate(todo):
                i, s = find_shot(copy_board, item["shot"])
                if item["attempt"] in b.get("receipts", {}):
                    continue
                if op == "text":
                    check(s["imagePrompt"] == item["original"], f"第 {i+1:02} 镜已改稿，请手工复制建议。")
                    check(len(item["text"]) <= 5000, "建议超过 5000 字，请精简。")
                    s["imagePrompt"] = item["text"]
                    continue
                source = next((c["id"] for c in cards if op == "video" and item["first"] and c.get("asset") == item["first"]), None)
                if item.get("tail"):
                    source = secrets.token_hex(6)
                    cards.append(dict(id=source, type="image", asset=item["tail"], x=x, y=n*340))
                    s["images"].append(source)
                    s["bridges"][source] = dict(shot=item["depends"], job=item["upstream"])
                cid = secrets.token_hex(6)
                field = "job" if op == "video" else "asset"
                cards.append({"id": cid, "type": op, "x": x+360 if source else x, "y": n*340, field: item[field], "from": source})
                s[op+"s"].append(cid)
                if adopt and not s[op]:
                    s[op] = cid
            receipts = {i["attempt"]: True for i in todo}
            self.boards.save(bid, user, copy_board, receipts=receipts)
            for item in todo:
                item["collected"] = True
            self.save(batch)
            return self.view(batch)
