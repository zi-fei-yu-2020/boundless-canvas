"""视频任务：提交、跟进、取回、删除，以及页面需要的状态。"""
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime

from PIL import Image

import channels
import job_site
import media
import personal
import providers
import suppliers
import usage
import video_protocols as video
from abilities import BOOK
from basics import BEIJING, Fail, file_words, save_backup, write_json
from drawings import Drawings
from friends import CAPS
from settings import OLD_TIERS, TIERS
from shared_models import Shared
from shot_batches import channel_stamp

log = logging.getLogger("h3")

SECONDS = 5                 # 默认时长，每天的额度也按它折算：10 秒算 2 份
LENGTHS = (5, 10)           # 简单接口能选的时长
PROMPT_MAX = 5000
HISTORY = 60
PAGE_SIZE = 6               # 创作页每页作品数
ADMIN_PAGE = 30             # 后台每页任务数
WORKS_PAGE = 24             # 画布“加作品”每页个数
CANCELLED_KEEP = 7 * 86400  # 取消的任务，图片留这么久方便重试，之后清掉
CLEAN_EVERY = 6 * 3600


class Stopped(RuntimeError):
    """这条被取消了。"""


def friendly(error):
    """给用户看的失败原因，细节只进日志。"""
    if getattr(error, "user_message", None):    # 接口层自己写好的说明
        return error.user_message
    if isinstance(error, (OSError, json.JSONDecodeError)):
        return "生成服务中途断开了，请稍后重试。"
    return "生成时出错了，请重试；如果一直失败，换一张图或改一下要求。"


@dataclass
class Job:
    id: str
    owner: str
    prompt: str
    tier: str
    width: int
    height: int
    seed: int
    created: float
    status: str = "queued"      # running done failed cancelled（queued 只出现在旧记录里）
    started: float = None
    finished: float = None
    took_s: float = None
    error: str = None
    silent: bool = False
    backup: str = None          # ok 或 failed
    seconds: int = SECONDS      # 用户设定值，重试和计费仍用此值
    actual_seconds: float = None  # MP4 的实测播放时长
    refs: int = 0               # 放了几张参考图
    deleted: float = None       # 删掉的时间。文件和要求都清掉，只留一条空记录算每天的额度
    channel: str = ""           # personal 和 model-* 为个人接口，其余为共享接口；空是下线的旧方式
    quota_exempt: bool = False
    rejected: bool = False      # 服务商明确拒单或终态失败
    channel_stamp: str = ""
    personal_revision: str = ""
    sent: bool = False          # 生成请求已经发出，对方可能已受理
    remote: str = ""            # 接口给的任务号。重启或重新取片靠它接着问，不重新下单
    out_label: str = ""         # 接口实际会出的比例和分辨率，例如 16:9 · 768p
    library: dict = field(default_factory=dict)
    mode: str = ""              # 旧任务为空，默认沿用原图与参考图
    ratio: str = ""
    has_image: bool = True
    videos: list = field(default_factory=list)
    audios: list = field(default_factory=list)
    resolution: str = ""        # 实际用的分辨率，例如 768p
    route: str = ""             # 自动适配时实际走通的协议，重启后照着它接着问
    retry_of: str = ""          # 本次重试替代的失败任务。各次提交仍独立记账。

    @property
    def share(self):
        """占几份每天的额度。"""
        return max(1, (self.seconds + SECONDS - 1) // SECONDS)

    @property
    def filename(self):
        words = file_words(self.prompt) or "视频"
        return f"{datetime.fromtimestamp(self.created, BEIJING):%m%d-%H%M} {words}.mp4"


@dataclass
class Live:
    """正在生成的那条的实时进度，不落盘。"""
    start: float
    step: int = 0               # 0 到 100
    step_at: float = 0
    phase: str = None
    stop: bool = False          # 有人点了取消，正在停
    sealed: bool = False        # 成片已经收下，来不及取消了
    links: dict = field(default_factory=dict)
    eta: tuple = None           # 服务商自己估的剩余秒数，和收到它的时刻
    resumed: bool = False       # 接着问或重新取片，耗时不代表平时


class Studio:
    def __init__(self, settings, config, runner=None):
        """runner 负责提交并取回一条视频，签名同 channels.run；测试时替换。"""
        self.s, self.config, self.runner = settings, config, runner or channels.run
        self.dirs = {k: settings.data / k for k in ("jobs", "images", "frames")}
        for d in (*self.dirs.values(), settings.output):
            d.mkdir(parents=True, exist_ok=True)
        self.cond = threading.Condition(threading.RLock())
        self.jobs, self.lives = {}, {}
        self.seen = {}          # 每个人最近一次来是什么时候，只在内存里
        self.personal = personal.Settings(settings.data)
        BOOK.open(settings.data / "abilities.json")
        self.drawings = Drawings(settings.data)
        self.shared_models = Shared(settings.data, self.personal.cipher)
        self.channels = self.shared_models.videos
        self.usage = usage.Usage(settings.data)
        self.personal_http = personal.PublicHttp()
        self.prefs = channels.Prefs(settings.data / "site.json")
        self.http = channels.Http()
        self._resume = []       # 重启前已经拿到任务号的，启动后接着问
        self._balanced = 0.0
        self._stop = threading.Event()
        self.decoding = threading.Semaphore(2)
        self.timings_path = settings.data / "timings.json"      # 各接口在各种清晰度、时长下平时做一条多久
        try:
            self.timings = json.loads(self.timings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.timings = {}
        self._restore()

    @property
    def stopping(self):
        return self._stop.is_set()

    def _restore(self):
        for path in self.dirs["jobs"].glob("*.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                job = Job(**{f.name: raw[f.name] for f in fields(Job) if f.name in raw})
                if "sent" not in raw:       # 旧版本没记这一项，按“可能已经发出”处理，免得引导用户重复下单
                    job.sent = True
            except (OSError, ValueError, TypeError) as e:
                log.error("任务记录读不出来，跳过 %s：%s", path.name, e)
                continue
            if job.status == "done" and not job.deleted and job.actual_seconds is None:
                job.actual_seconds = media.media_seconds(self.video_path(job))
            self.jobs[job.id] = job
        for job in sorted(self.jobs.values(), key=lambda j: j.created):
            if job.status not in ("running", "queued"):
                continue
            if not job.channel:
                job.status, job.finished = "cancelled", time.time()
                job.error = "原出片方式已下线，未转交付费接口。"
            elif job.status == "running" and job.remote:
                gone = max(0, time.time() - (job.started or job.created))
                self.lives[job.id] = Live(time.monotonic() - gone, step_at=0, phase="remote", resumed=True)
                self._resume.append(job)
                continue
            else:
                job.status, job.finished = "failed", time.time()
                job.error = ("服务重启时这条正在提交，服务商可能已经受理。请先核对服务商记录，再决定要不要重做。"
                             if job.sent else "服务重启，这条被打断了，还没有提交给服务商，可以重试。")
            self._save(job)

    def _save(self, job):
        write_json(self.dirs["jobs"] / f"{job.id}.json", asdict(job))
        self.usage.video(job)

    def image_path(self, job):
        return self.dirs["images"] / f"{job.id}.jpg"

    def ref_paths(self, job):
        return [self.dirs["images"] / f"{job.id}.r{i}.jpg" for i in range(1, job.refs + 1)]

    def input_paths(self, job):
        return {"image": ([self.image_path(job)] if job.has_image else []) + self.ref_paths(job),
                **{kind: [self.dirs["images"] / f"{job.id}.{kind}{n}.{ext}"
                          for n, ext in enumerate(getattr(job, kind + "s")) if ext in ("mp4", "mp3", "m4a", "wav")]
                   for kind in ("video", "audio")}}

    def frame_path(self, job):
        return self.dirs["frames"] / f"{job.id}.jpg"

    def poster_path(self, job):
        return self.dirs["frames"] / f"{job.id}.poster.jpg"

    def video_path(self, job):
        return self.s.output / f"{job.id}.mp4"

    # --- 提交 ---

    def used_today(self, owner):
        """今天做了的，返回 (几条, 折算成几份额度)。"""
        today = datetime.now(BEIJING).date()
        rows = [0 if j.quota_exempt else j.share for j in self.jobs.values() if j.owner == owner and j.status not in ("failed", "cancelled")
                and datetime.fromtimestamp(j.created, BEIJING).date() == today]
        return len(rows), sum(rows)

    def owners(self):
        with self.cond:
            return {j.owner for j in self.jobs.values()}

    def user_list(self):
        """一次遍历统计所有人的今日额度，和生成时的计费规则保持一致。"""
        with self.cond:
            users = self.config.users
            today = datetime.now(BEIJING).date()
            used = dict.fromkeys(users, 0)
            for job in self.jobs.values():
                if (job.owner in users and job.status not in ("failed", "cancelled")
                        and datetime.fromtimestamp(job.created, BEIJING).date() == today):
                    used[job.owner] += 0 if job.quota_exempt else job.share
            return [{"id": u.id, "name": u.name, "joined": u.joined, "admin": u.admin, "disabled": u.disabled,
                     "daily": u.daily, "shared": u.shared, "today": used[u.name],
                     "shared_text": u.admin or u.shared_text, "shared_image": u.admin or u.shared_image,
                     "count_personal": u.count_personal, **{k: getattr(u, k) for k in CAPS},
                     "seen": self.seen.get(u.name)} for u in users.values()]

    def _limits(self, user, share, channel=None, attempt=None):
        """调用方要拿着 cond。"""
        if user.daily is None or not (user.count_personal or not providers.is_personal(channel)):
            return
        rest = user.daily - self.used_today(user.name)[1] - self.usage.held_shares(user.name, attempt)
        if rest <= 0:
            raise Fail(429, f"今天的 {user.daily} 份视频额度已经用完，明天再来。")
        if share > rest:
            raise Fail(429, f"{share * SECONDS} 秒的视频算 {share} 份额度，今天只剩 {rest} 份了，换成短一点的。")

    def check_limits(self, user, share=1, force=False):
        # 图片尚未读取，先检查额度。个人接口不计额度的账号等确定出片方式后再查。
        with self.cond:
            if force or user.count_personal:
                self._limits(user, share)

    def latest_user(self, user):
        latest = self.config.users.get(user.name)
        if (not latest or latest.disabled or latest.id != user.id or latest.credential_hash != user.credential_hash
                or latest.epoch != user.epoch):
            raise Fail(401, "账号状态已变更，请重新登录。")
        return latest

    def check_room(self, user, share, channel, attempt=None):
        with self.cond:
            user = self.latest_user(user)
            if not self._channel(user, channel):
                raise Fail(400, "这个接口不存在，或已经停用。")
            self._limits(user, share, channel, attempt)

    def submit(self, user, prompt, tier, data=None, source=None, seconds=SECONDS, refs=(), channel="", resolution="", revision="",
               attempt=None, stamp=None, meter_key=None, public_origin="", *, mode="", ratio="", videos=(), audios=(), reuse=None):
        """data 是刚上传的图片内容；source 是已经存好的底图路径，两者给一个。refs 是参考图内容。
        网页明确提交出片方式。旧客户端未选时按账户默认设置。"""
        if reuse:       # 再做一条：直接用服务器上存着的原素材，不用下载再传回来
            paths = self.input_paths(reuse)
            if not all(p.is_file() for group in paths.values() for p in group):
                raise Fail(410, "原来的素材已经不在了，请重新添加。")
            source = self.image_path(reuse) if reuse.has_image else None
            refs, videos, audios = ([p.read_bytes() for p in group] for group in (self.ref_paths(reuse), paths["video"], paths["audio"]))
            mode, ratio = mode or reuse.mode, ratio or reuse.ratio
        channel = (channel or "").strip()
        prompt = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", prompt.replace("\r\n", "\n")).strip()
        retry = reuse and reuse.status == "failed" and reuse.owner == user.name and reuse.prompt == prompt
        if not prompt:
            raise Fail(400, "请先写一句要求。")
        if len(prompt) > PROMPT_MAX:
            raise Fail(400, f"要求太长了，最多 {PROMPT_MAX} 字。")
        if tier not in self.config.tiers:
            raise Fail(400, "没有这个档位。")
        if not isinstance(seconds, int) or not 1 <= seconds <= 60:
            raise Fail(400, "不能做这个时长。")
        if len(refs) >= media.VIDEO_IMAGES_MAX:
            raise Fail(400, f"视频一次最多使用 {media.VIDEO_IMAGES_MAX} 张图片。")
        channel = self._resolve_channel(user, channel)
        row = self._channel(user, channel)
        if not row:
            raise Fail(400, "这个接口不存在，或已经停用。")
        if revision and revision != row.get("revision"):
            raise Fail(409, "接口已变更，请刷新再提交。")
        has_image = source is not None or data is not None
        if reuse and ratio == reuse.ratio and ratio not in video.usable_ratios(row, mode):
            ratio = ""      # 换了模型，原来的画幅做不了就交给模型自己定
        if refs and not has_image:
            raise Fail(400, "第一张图片缺失，请重新添加素材。")
        mode = video.input_mode(row, int(has_image) + len(refs), len(videos), len(audios), mode, ratio,
                                seconds, resolution)
        origin = ""
        if video.needs_public_frame(row) and (has_image or videos or audios):
            try:
                origin = personal.clean_url(self.s.public_url or public_origin)
            except Fail:
                raise Fail(400, "该模型需要通过公网 HTTPS 读取素材。请使用站点域名，或联系管理员配置 CANVAS_PUBLIC_URL。") from None
        if not channels.seconds_ok(row, seconds):
            lo, hi = channels.span(row)
            if channels.kind_of(row) == "simple":
                raise Fail(400, "不能做这个时长。")
            raise Fail(400, f"这个接口只能做 {lo:g} 到 {hi:g} 秒。" if lo != hi else f"这个接口只能做 {lo:g} 秒。")
        resolution = str(resolution or "").strip()
        options = video.limits(row)
        if resolution and resolution not in options["resolutions"]:
            raise Fail(400, "这个接口没有这个分辨率。")
        if tier not in channels.offers(row):
            tier = "standard"       # 接口没有这一档，照实记成标准
        if not resolution and tier == "standard":
            resolution = options["size"]        # 页面显示、报价和实际下单用同一个
        self.check_room(user, max(1, (seconds + SECONDS - 1) // SECONDS), channel, attempt)
        with self.decoding:
            if source:
                try:
                    with Image.open(source) as original:
                        scale = min(1, media.SOURCE_MAX_SIDE / max(original.size))
                        img = media.fit_image(original, tuple(max(1, round(s * scale)) for s in original.size))
                except OSError:
                    raise Fail(410, "原来的图片已经不在了，请重新上传。") from None
            else:
                img = media.read_image(data) if has_image else None
            clips = [media.check_reference(v, "video") for v in videos]
            sounds = [media.check_reference(a, "audio") for a in audios]
            extra = []
            for i, ref in enumerate(refs, 1):
                try:
                    small = media.read_image(ref)
                except Fail as e:
                    raise Fail(e.status, f"参考图 {i}：{e.message}") from None
                small.thumbnail((media.REF_MAX_SIDE, media.REF_MAX_SIDE))
                extra.append(small)
            width, height = media.pick_canvas(*(img.size if img else (16, 9)), TIERS[tier]["canvas"])
            if ratio:
                x, y = map(int, ratio.split(":"))
                width, height = x * 64, y * 64
            label = channels.look(row, width, height, resolution, mode, ratio)
            job = Job(attempt or secrets.token_hex(12), user.name, prompt, tier, width, height,
                      secrets.randbelow(2**48), time.time(), seconds=seconds, refs=len(extra),
                      channel=channel, retry_of=reuse.id if retry else "",
                      out_label=label if label.startswith(ratio) else f"{ratio} · {label}", resolution=resolution,
                      mode=mode, ratio=ratio, has_image=has_image, videos=clips, audios=sounds,
                      personal_revision=row["revision"] if providers.is_personal(channel) else "",
                      channel_stamp="" if providers.is_personal(channel) else channel_stamp(row))
            try:
                for small, path, raw in zip(extra, self.ref_paths(job), refs):
                    if reuse:
                        path.write_bytes(raw)
                    else:
                        small.save(path, "JPEG", quality=92, subsampling=0)
                paths = self.input_paths(job)
                for kind, blobs in (("video", videos), ("audio", audios)):
                    for path, blob in zip(paths[kind], blobs):
                        path.write_bytes(blob)
                if reuse and source:
                    # 复用时保留原始 JPEG，避免连续重试反复压缩。
                    self.image_path(job).write_bytes(source.read_bytes())
                elif img:
                    img.save(self.image_path(job), "JPEG", quality=95, subsampling=0)
                preview = img or Image.new("RGB", (width, height), "#14312d")
                media.fit_image(preview, (width // 2, height // 2)).save(self.frame_path(job), "JPEG", quality=86)
                links = {}
                if origin:
                    for group in paths.values():
                        for path in group:
                            url = origin + "/api/media-frame/" + secrets.token_urlsafe(32) + path.suffix
                            links[url] = path
                with self.cond:
                    self.check_room(user, job.share, channel, attempt)   # 解码期间别人可能已经占了位置
                    if retry and (reuse.deleted or reuse.status != "failed" or reuse.id in self._replaced()):
                        raise Fail(409, "这条作品已更新，请刷新后查看最新结果。")
                    if providers.is_personal(channel) and not self.personal.for_job(job):
                        raise Fail(409, "接口已变更，请刷新再提交。")
                    current = self.latest_user(user)
                    if job.channel_stamp and (channel_stamp(self._channel(current, channel) or {}) != job.channel_stamp or
                                              stamp and stamp != job.channel_stamp):
                        raise Fail(409, "共享接口已变更，请重新确认。")
                    payer = "personal" if providers.is_personal(channel) else "shared"
                    job.quota_exempt = payer == "personal" and not current.count_personal
                    self.usage.begin(current, usage.entry(job.id, "video", {**row, "id": channel}, seconds, payer, "video",
                                                          key=meter_key, size=resolution))
                    job.status, job.started = "running", time.time()
                    try:
                        self._save(job)
                    except Exception:
                        self.usage.finish(job.id, "failed", "未能保存任务，未派发。")
                        raise
                    self.jobs[job.id] = job
                    self.lives[job.id] = Live(time.monotonic(), links=links)
            except BaseException:
                for path in [self.frame_path(job), *(p for group in self.input_paths(job).values() for p in group)]:
                    path.unlink(missing_ok=True)
                raise
        self._spawn(job)
        log.info("任务 %s 开始：%s，接口 %s", job.id, user.name,
                 "个人接口" if providers.is_personal(job.channel) else self._channel_label(job))
        return job

    def can_personal(self, user):
        return user.admin or self.prefs.allow_personal

    def require_personal(self, user):
        if not self.can_personal(user):
            raise Fail(403, "管理员已关闭个人接口，请使用已授权的共享接口。")

    def content_model(self, user, ident):
        user = self.latest_user(user)
        if not isinstance(ident, str):
            raise Fail(400, "请选择模型。")
        if ident.startswith("shared-"):
            row = self.shared_models.resolve(user, ident)
        else:
            self.require_personal(user)
            row = providers.resolve(self.personal.read(user), ident)
        if row and row["category"] in ("image", "text"):
            row["tools"] = providers.tool_list(row)
        return row

    def model_view(self, user, editor=False):
        settings = self.personal.read(user)
        if editor and self.can_personal(user):
            settings = suppliers.workspace(settings)
        return self.shared_models.view(user, settings, self.can_personal(user), editor)

    def invoke(self, user, row, operation, execute, attempt=None, key=None):
        def authorize():
            with self.cond:
                current = self.latest_user(user)
                if self.content_model(current, row["id"]) != row:
                    raise Fail(409, "模型已变更，请重新确认。")
                return current
        try:
            result = self.usage.run(user, row, operation, execute, attempt, key, authorize)
        except Fail as exc:
            if exc.status != 429:
                BOOK.record(row, "uncertain" if getattr(exc, "uncertain", False) else "failed", operation=operation)
            raise
        BOOK.record(row, "verified", operation=operation)
        return result

    def _resolve_channel(self, user, channel):
        if channel == "gpu":
            raise Fail(409, "原出片方式已下线，请重新选择视频接口。")
        if channel:
            return channel
        settings = self.personal.read(user)
        chosen = settings.get("default")
        if chosen in ("", "gpu"):
            raise Fail(409, "原出片方式已下线，请在「我的配置」选择视频接口。")
        if chosen is not None:
            return chosen
        if settings.get("video_choice_required"):
            raise Fail(409, "原来的模型已经删除，请重新选择出片方式。")
        enabled = self.channels.public() if user.shared else []
        default = self.shared_models.video_default(enabled)
        if default:
            return default
        if len(enabled) == 1:
            return enabled[0]["id"]
        if not enabled:
            if not self.can_personal(user):
                raise Fail(403, "暂无可用的出片方式，请联系管理员授权共享视频接口。")
            raise Fail(400, "还没有可用的视频接口，请到「我的配置」添加自己的接口。")
        raise Fail(400, "请选择用哪个接口。")

    def _channel(self, user, channel):
        if channel.startswith("model-"):
            self.require_personal(user)
            row = providers.resolve(self.personal.read(user), channel)
            return row if row and row["category"] == "video" else None
        if channel == "personal":
            self.require_personal(user)
            return self.personal.read(user).get("channel")
        if not user.shared:
            raise Fail(403, "管理员尚未为你开放共享接口。")
        row = self.channels.get(channel)
        return row if row and row.get("enabled") else None

    def _job_channel(self, job):
        return self.personal.for_job(job) if providers.is_personal(job.channel) else self.channels.get(job.channel)

    def _channel_label(self, job):
        if not job.channel:
            return "历史任务"
        if providers.is_personal(job.channel):
            return (self.personal.for_job(job) or {}).get("name") or "我的接口"
        return self.channels.label(job.channel)

    # --- 取消、重新取片、删除 ---

    def cancel(self, job):
        """生成请求发出之前才能取消：发出以后对方照样会做、照样扣费，不能说成取消了。"""
        with self.cond:
            live = self.lives.get(job.id)
            if job.status != "running" or not live or live.sealed:
                raise Fail(409, "这条已经做完或停下了，不用取消。")
            if job.sent or job.remote:
                raise Fail(409, "已经提交给服务商，不能中断。离开页面也会做完。")
            if not live.stop:
                live.stop = True
                log.info("任务 %s 正在取消", job.id)

    def refetchable(self, job):
        """对方接过单、但这边没拿到成片，而且原接口没换过：可以用原任务号再取一次，不另外下单。"""
        if job.status != "failed" or not job.remote or not job.channel or job.rejected or job.deleted:
            return False
        row = self._job_channel(job)
        return bool(row) and (not job.channel_stamp or channel_stamp(row) == job.channel_stamp)

    def refetch(self, job, user):
        with self.cond:
            if providers.is_personal(job.channel) and job.owner != user.name:
                raise Fail(403, "个人接口的作品只能由本人重新取片。")
            if not self.refetchable(job):
                raise Fail(409, "这条不能重新取片：原接口可能已修改或停用，请核对服务商记录。")
            self.usage.reopen(job.id)
            job.status, job.started, job.finished, job.error, job.took_s = "running", time.time(), None, None, None
            self.lives[job.id] = Live(time.monotonic(), phase="remote", resumed=True)
            self._save(job)
        self._spawn(job)
        log.info("任务 %s 重新取片，操作人 %s", job.id, user.name)

    def delete(self, job, by):
        """删掉做完的作品，找不回来。记录留着，不然删一条就能多做一条。"""
        with self.cond:
            if job.status in ("queued", "running"):
                raise Fail(409, "这条还没做完，不能删。")
            files = [self.frame_path(job), self.poster_path(job), self.video_path(job), *(p for group in self.input_paths(job).values() for p in group)]
            if self.s.backup and job.backup:
                files.append(self.s.backup / self._backup_name(job))
            job.deleted, job.prompt, job.error = time.time(), "", None
            job.library = {}
            self._save(job)
        for path in files:
            path.unlink(missing_ok=True)
        log.info("作品 %s 已删除，做的人 %s，删的人 %s", job.id, job.owner, by.name)

    # --- 状态 ---

    def _typical(self, job):
        """同一接口、同样清晰度和时长平时要多少秒。没有实际记录就返回 None，不拿别的规格冒充。"""
        return self.timings.get(self._pace(job))

    def _pace(self, job):
        if providers.is_personal(job.channel):
            source = job.personal_revision
        else:
            source = f"{job.channel}:{(self.channels.get(job.channel) or {}).get('model', '')}"
        return f"{source}|{job.resolution or job.tier}|{job.seconds}"

    def _learn(self, job, seconds):
        key = self._pace(job)
        self.timings[key] = round(self.timings.get(key, seconds) * 0.7 + seconds * 0.3, 1)
        while len(self.timings) > 500:
            del self.timings[next(iter(self.timings))]
        try:
            write_json(self.timings_path, self.timings)
        except OSError as e:
            log.warning("耗时记录没存上：%s", e)

    def _remaining(self, job, live):
        typical, now = self._typical(job), time.monotonic()
        if live.eta and now - live.eta[1] < 60 and live.phase == "remote":      # 服务商自己报的最准
            left = live.eta[0] - (now - live.eta[1])
            return round(left) if left > 5 else None
        # 进度停住超过一分半，或已经超出平时耗时，就不再编一个剩余时间
        if not typical or live.resumed or live.phase == "fetching" or now - (live.step_at or live.start) > 90:
            return None
        left = typical - (now - live.start)
        return round(left) if left > 15 else None

    def view(self, job, user):
        if job.deleted:
            return {"id": job.id, "gone": True}
        out = {"id": job.id, "status": job.status, "prompt": job.prompt, "tier": job.tier,
               "tier_label": TIERS.get(job.tier, {}).get("label") or OLD_TIERS.get(job.tier, ""),
               "width": job.width, "height": job.height, "created": job.created,
               "mode": job.mode, "ratio": job.ratio, "has_image": job.has_image,
               "videos": len(job.videos), "audios": len(job.audios),
               "seconds": job.seconds, "refs": job.refs, "out_label": job.out_label, "finished": job.finished,
               "took_s": job.took_s, "error": job.error, "silent": job.silent,
               "mine": job.owner == user.name, "owner": job.owner}
        if out["mine"]:
            out["favorite"] = job.library.get("favorite", False)
            out["meta_rev"] = job.library.get("rev", 0)
        if job.channel:
            out["channel"] = job.channel
            out["channel_name"] = self._channel_label(job)
            if providers.is_personal(job.channel):
                if out["mine"]:
                    out["revision"] = job.personal_revision
                else:
                    out["channel_name"] = "个人接口"
                    if job.error:
                        out["error"] = "个人接口生成失败。"
            out["resolution"] = job.resolution
        if job.status == "done":
            out["video"] = self.video_path(job).is_file()
            out["filename"] = job.filename
            out["actual_seconds"] = job.actual_seconds
        elif job.status == "running":
            live = self.lives.get(job.id)
            if live:
                out.update(phase=live.phase or "preparing", step=live.step, steps=100, stopping=live.stop,
                           sent=job.sent or bool(job.remote), remaining_s=self._remaining(job, live))
        elif job.status == "failed" and (out["mine"] or not providers.is_personal(job.channel)):
            out["refetch"] = self.refetchable(job)
            if job.channel_stamp:
                out["channel_changed"] = channel_stamp(self._job_channel(job) or {}) != job.channel_stamp
            if job.sent and not job.rejected and not out["refetch"]:
                out["uncertain"] = True
        return out

    def views(self, ids, user):
        with self.cond:
            return [self.view(self.jobs[i], user) for i in ids if i in self.jobs]

    def _replaced(self):
        """取消重试时恢复原卡。删除最新作品后，旧失败记录也不应重新出现。"""
        return {j.retry_of for j in self.jobs.values() if j.retry_of and j.status != "cancelled"}

    def state(self, user, everyone, *, page=0, focus="", watch=(), summary=False, query=""):
        with self.cond:
            shown = [] if summary else [j for j in self.jobs.values() if (everyone or j.owner == user.name) and j.status != "cancelled" and not j.deleted]
            shown.sort(key=lambda j: j.created, reverse=True)
            gallery = {}
            if page:
                # 进行中的任务始终可见，不占用作品页的六个位置。
                replaced = self._replaced()
                finished = [j for j in shown if j.status == "done" or (j.status == "failed" and j.id not in replaced)]
                query = query.strip().casefold()[:100]
                ids = [j.id for j in finished if not query or query in j.prompt.casefold()]
                pages = max(1, (len(ids) + PAGE_SIZE - 1) // PAGE_SIZE)
                page = ids.index(focus) // PAGE_SIZE + 1 if focus in ids else min(pages, max(1, page))
                start = (page - 1) * PAGE_SIZE
                visible = ids[start:start + PAGE_SIZE]
                gallery["gallery"] = {"page": page, "pages": pages, "start": start, "total": len(ids),
                                      "all": len(finished), "query": query,
                                      "ids": visible, "prev": ids[start - 1] if start else None,
                                      "next": ids[start + PAGE_SIZE] if page < pages else None}
                needed = set(visible).union(watch)
                shown = [j for j in shown if j.id in needed or j.status == "running"]
            else:
                shown = shown[:HISTORY]
            prefs = self.personal.read(user)
            available = self.channels.public() if user.shared else []
            default = prefs.get("default")
            if default is None:
                default = self.shared_models.video_default(available)
            for item in available:
                row = self.channels.get(item["id"])
                if row:
                    item["short"], item["supplier_name"] = item["name"], suppliers.public_name(self.shared_models.settings, row)
                    item["name"] = suppliers.display_name(self.shared_models.settings, row, item["name"])
            allow_personal = self.can_personal(user)
            needs_choice = bool(prefs.get("default") in ("", "gpu") or prefs.get("video_choice_required") or
                                (not allow_personal and providers.is_personal(prefs.get("default"))))
            if allow_personal:
                available.extend(providers.video_options(prefs))
            if allow_personal and prefs.get("channel"):
                legacy = personal.public(prefs["channel"])
                legacy["short"] = prefs["channel"].get("name") or legacy["model"]
                legacy["supplier_name"] = suppliers.public_name(prefs, prefs["channel"])
                legacy["name"] = suppliers.display_name(prefs, prefs["channel"],
                                                       prefs["channel"].get("name") or legacy["model"])
                available.append(legacy)
            reason = None if available else ("还没有可用的视频接口。" if allow_personal else
                                             "暂无可用的出片方式，请联系管理员授权共享视频接口。")
            return {"online": bool(available), "offline_reason": reason,
                    "access": {"shared": user.shared, "personal": allow_personal, "personal_enabled": self.prefs.allow_personal},
                    **gallery, "jobs": [self.view(j, user) for j in shown],
                    "channels": available, "default_channel": None if needs_choice else default,
                    "needs_choice": needs_choice,
                    "models": self.model_view(user),
                    "shared_channels": self.channels.availability(),
                    "tiers": [self._tier(t) for t in self.config.tiers],
                    "today": {"used": self.used_today(user.name)[user.daily is not None], "limit": user.daily}}

    def works(self, user, page=1, query=""):
        """画布的“加作品”：自己做好的视频，可翻页和搜索。"""
        query = query.strip().casefold()[:100]
        with self.cond:
            rows = sorted((j for j in self.jobs.values() if j.owner == user.name and j.status == "done" and not j.deleted
                           and (not query or query in j.prompt.casefold()) and self.video_path(j).is_file()),
                          key=lambda j: j.created, reverse=True)
            pages = max(1, (len(rows) + WORKS_PAGE - 1) // WORKS_PAGE)
            page = min(pages, max(1, page))
            return {"jobs": [self.view(j, user) for j in rows[(page - 1) * WORKS_PAGE:page * WORKS_PAGE]],
                    "page": page, "pages": pages, "total": len(rows)}

    def listing(self, user, page=1, show="all", owner=""):
        """后台的任务列表：可翻页，能按状态和人筛选。"""
        match = {"all": lambda j: True, "active": lambda j: j.status == "running",
                 "done": lambda j: j.status == "done", "failed": lambda j: j.status == "failed"}
        if show not in match:
            raise Fail(400, "请选择任务状态。")
        with self.cond:
            rows = [j for j in self.jobs.values() if not j.deleted and j.status != "cancelled"]
            midnight = datetime.now(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            today = [j for j in rows if j.created >= midnight]
            mine = [j for j in rows if not owner or j.owner == owner]
            picked = sorted((j for j in mine if match[show](j)), key=lambda j: j.created, reverse=True)
            pages = max(1, (len(picked) + ADMIN_PAGE - 1) // ADMIN_PAGE)
            page = min(pages, max(1, page))
            return {"jobs": [self.view(j, user) for j in picked[(page - 1) * ADMIN_PAGE:page * ADMIN_PAGE]],
                    "page": page, "pages": pages, "owners": sorted({j.owner for j in rows}),
                    "counts": {key: sum(map(test, mine)) for key, test in match.items()},
                    "today": {"total": len(today), "done": sum(map(match["done"], today)),
                              "failed": sum(map(match["failed"], today))},
                    "running": sum(map(match["active"], rows))}

    def _tier(self, name):
        tier = TIERS[name]
        return {"id": name, "label": tier["label"], "note": tier["note"], "preview": tier["preview"],
                "shapes": [{"width": w, "height": h} for w, h in media.shapes(tier["canvas"])]}

    # --- 后台线程 ---

    def _spawn(self, job):
        threading.Thread(target=self._work, args=(job, self.lives[job.id]), daemon=True, name="h3-api").start()

    def start(self):
        for job in self._resume:
            log.info("任务 %s 接着等接口的结果", job.id)
            self._spawn(job)
        self._resume = []
        threading.Thread(target=self._housekeeping, daemon=True, name="h3-clean").start()

    def stop(self):
        self._stop.set()

    def refresh_abilities(self, rows=None):
        """重新读一遍各服务商公布的能力。对方新开的功能会自动出现，不用重新配置。"""
        done = set()
        periodic = rows is None
        if periodic:
            with self.cond:
                rows = [(r, self.http) for r in self.channels.rows if r.get("enabled")]
                shared = self.shared_models.settings
                rows += [(providers.resolve(shared, mid), self.personal_http)
                         for mid, m in shared.get("bindings", {}).items() if m.get("enabled")]
                for name in list(self.personal.rows):
                    user = self.config.users.get(name)
                    prefs = self.personal.read(user) if user and not user.disabled and self.can_personal(user) else {}
                    rows += [({**r, "api_key": prefs["credentials"][r["credential"]]}, self.personal_http)
                             for r in prefs.get("bindings", {}).values() if r.get("enabled", True)]
                    if prefs.get("channel"):
                        rows.append((prefs["channel"], self.personal_http))
        for row, http in rows:
            if self.stopping:
                break
            kind = channels.kind_of(row) if row.get("category", "video") == "video" else "content"
            identity = BOOK.scope(row)
            try:
                if kind == "gateway" and ("gateway", identity) not in done:
                    done.add(("gateway", identity))
                    channels.models(row["base_url"], http, True)
                elif kind == job_site.KIND:
                    channels.probe(row, http)
                if periodic and kind != "simple" and identity not in done:
                    done.add(identity)
                    credential = row.get("credential") or "channel-" + row.get("id", "")
                    providers.discover((row["base_url"], row["api_key"], credential), http)
            except Exception:
                log.warning("供应商目录暂不可用，保留上次读取的能力。")

    def _housekeeping(self):
        self._stop.wait(3)
        while not self._stop.is_set():
            self.refresh_abilities()
            try:
                self.clean_up()
            except Exception:
                log.exception("清理临时文件时出错")
            self._stop.wait(CLEAN_EVERY)

    def clean_up(self, now=None):
        """清掉取消很久的任务图片和中断留下的半截下载。缩略图很小，画布上还要显示，保留。"""
        now = now or time.time()
        with self.cond:
            stale = [p for j in self.jobs.values() if j.status == "cancelled" and now - (j.finished or j.created) > CANCELLED_KEEP
                     for group in self.input_paths(j).values() for p in group]
            busy = set(self.lives)
        stale += [p for p in self.s.output.glob("*.part") if p.stem not in busy and now - p.stat().st_mtime > 86400]
        for path in stale:
            path.unlink(missing_ok=True)

    def _pull_balances(self):
        """问一次余额。测连接本来就不花钱，做完一条再问，页面上的数字才会变。"""
        for brief in self.channels.admin():
            if not brief.get("enabled") or brief.get("kind") != "gateway":
                continue
            row = self.channels.get(brief["id"])
            if not row:
                continue
            try:
                self.channels.note_check(row, channels.probe(row, self.http))
            except Exception:
                log.warning("余额没更新：%s", brief.get("name"))

    def _maybe_balances(self):
        if time.monotonic() - self._balanced < 45:
            return
        self._balanced = time.monotonic()
        threading.Thread(target=self._pull_balances, daemon=True, name="h3-balance").start()

    def _work(self, job, live):
        out = self.video_path(job)
        part = out.with_suffix(".part")

        def on_step(value, total, elapsed):
            with self.cond:
                live.step, live.step_at = value, time.monotonic()

        def on_phase(key):
            with self.cond:
                live.phase = key

        def on_send():
            """发出生成请求前的最后一步。和取消互斥：要么取消成功、不发请求，要么发出后不能再取消。"""
            with self.cond:
                if live.stop:
                    raise Stopped
                job.sent = True
                self._save(job)

        def on_unsent():
            """对方明确没受理，这时又可以取消了。"""
            with self.cond:
                job.sent = False
                self._save(job)

        def on_route(kind):
            with self.cond:
                job.route = kind

        def on_eta(seconds):
            with self.cond:
                live.eta = (seconds, time.monotonic())

        def on_task(number):
            with self.cond:
                job.remote = number
                self._save(job)

        failure = row = None
        completed = False
        try:
            row = self._job_channel(job)
            if job.channel_stamp and (not row or channel_stamp(row) != job.channel_stamp):
                raise channels.Rejected("共享接口已变更，请核对原接口记录。")
            if not row or not (row.get("enabled") or job.remote):      # 已经交出去的照样取回来
                raise channels.ApiFail("这个接口已经停用。")
            spec = {"id": job.id, "image": self.image_path(job), "refs": self.ref_paths(job), "prompt": job.prompt,
                    "width": job.width, "height": job.height, "seed": job.seed, "seconds": job.seconds,
                    "timeout": channels.TIMEOUT, "stop": lambda: live.stop, "task": job.remote,
                    "on_send": on_send, "on_task": on_task, "paused": lambda: self.stopping, "on_unsent": on_unsent,
                    "on_route": on_route, "on_eta": on_eta, "tier": job.tier}
            spec.update(mode=job.mode, ratio=job.ratio)
            if job.remote and job.route:
                spec["route"] = job.route
            if not job.has_image:
                spec["image"] = None
            if channels.kind_of(row) in ("seedance", "gateway") and not job.remote:
                paths = self.input_paths(job)
                spec.update(video_paths=paths["video"], audio_paths=paths["audio"])
            if live.links:
                urls = {path: url for url, path in live.links.items()}
                for kind, group in self.input_paths(job).items():
                    spec[kind + "_urls"] = [urls[p] for p in group]
                if job.has_image:
                    spec["frame_url"] = spec["image_urls"][0]
            if job.resolution:
                spec["resolution"] = job.resolution
            http = self.personal_http if providers.is_personal(job.channel) else self.http
            self.runner(row, spec, part, on_step, on_phase, http)
            took = time.monotonic() - live.start
            with self.cond:
                if live.stop:       # 停晚了一步，已经做完也不要
                    raise Stopped
                live.sealed = True
            if not part.is_file() or not part.stat().st_size:
                raise RuntimeError("接口没有产出文件")
            os.replace(part, out)
            duration = media.media_seconds(out)
            if job.mode in ("text", "last", "reference"):
                job.width, job.height = media.poster(out, self.poster_path(job)) or (job.width, job.height)
            try:
                peak = media.audio_peak(out)
            except Exception as e:
                log.warning("任务 %s 的声音没检测成：%s", job.id, e)
                peak = None
            completed = True
        except channels.Paused:
            log.info("任务 %s 先放着，重启后接着等", job.id)
        except Exception as exc:
            failure = exc
            part.unlink(missing_ok=True)
        finally:
            # 在同一把锁里发布终态、保存任务并更新用量，防止客户端看到尚未落盘的结果。
            with self.cond:
                try:
                    if failure is not None:
                        e = failure
                        if live.stop:
                            log.info("任务 %s 已取消", job.id)
                            job.status, job.finished = "cancelled", time.time()
                        elif job.status != "done":
                            if providers.is_personal(job.channel):
                                log.warning("个人接口任务 %s 失败，%s", job.id, type(e).__name__)
                            elif isinstance(e, channels.ApiFail):       # 对方说的原因就够了，不用整段堆栈
                                log.warning("任务 %s 失败：%s", job.id, e.user_message)
                            else:
                                log.error("任务 %s 失败", job.id, exc_info=e)
                            job.rejected = isinstance(e, channels.Rejected) and not (job.remote and job.channel_stamp and
                                           channel_stamp(self._job_channel(job) or {}) != job.channel_stamp)
                            if row:
                                BOOK.record(row, "uncertain" if job.sent and not job.rejected else "failed",
                                            mode=job.mode, seconds=job.seconds, size=job.resolution)
                            reason = friendly(e)
                            if providers.is_personal(job.channel):      # 自己的接口自己管，不用找管理员
                                reason = reason.replace("请管理员", "请")
                            job.status, job.finished, job.error = "failed", time.time(), reason
                    elif completed:
                        BOOK.record(row, "verified", mode=job.mode, seconds=job.seconds, size=job.resolution)
                        job.status, job.finished = "done", time.time()
                        job.took_s = None if live.resumed else round(took, 1)
                        job.actual_seconds = duration
                        job.silent = peak is not None and peak < media.SILENT_PEAK
                        if not providers.is_personal(job.channel):
                            self.channels.learn(job.channel, None if live.resumed else took, used=row)
                        if not live.resumed:
                            self._learn(job, took)
                finally:
                    self.lives.pop(job.id, None)
                    self._save(job)
        if job.status == "done":
            log.info("任务 %s 完成，用时 %.1f 秒%s", job.id, took, "，几乎没有声音" if job.silent else "")
            if not providers.is_personal(job.channel):
                self._maybe_balances()
            if self.s.backup:
                threading.Thread(target=self._backup, args=(job, out), daemon=True).start()

    @staticmethod
    def _backup_name(job):
        return f"{job.filename.removesuffix('.mp4')} {file_words(job.owner)} {job.id[:6]}.mp4"

    def _backup(self, job, out):
        try:
            save_backup(self.s.backup, self._backup_name(job), out)
            job.backup = "ok"
        except Exception as e:
            job.backup = "failed"
            log.error("任务 %s 备份失败：%s", job.id, e)
        with self.cond:
            self._save(job)
