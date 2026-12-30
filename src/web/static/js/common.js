"use strict";
// 单张页和画布页共用。
const $ = (id) => document.getElementById(id);
const TYPES = ["image/jpeg", "image/png", "image/webp"];
const MAX_SIDE = 2688;      // 和网关存底图的尺寸一致，再大也用不上

let state = null;           // 最近一次 /api/state
let stateAt = 0;            // 收到它的时刻，用来在两次轮询之间走秒
let tier = "standard";
let secs = 5;               // 视频多长
let engine = null;          // 只使用已授权的视频接口
let enginePicked = false;   // 自己选过出片方式，就不再替他选

// ---------- 小工具 ----------

function el(tag, props = {}, ...kids) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids);
  return node;
}

const iconSheet = document.querySelector('use[href^="/static/icons.svg"]')?.getAttribute("href").split("#")[0] || "/static/icons.svg";

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", `${iconSheet}#${name}`);
  svg.append(use);
  return svg;
}

const swapIcon = (node, name) => node.querySelector("use").setAttribute("href", `${iconSheet}#${name}`);
const calmly = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// 顶栏的今日额度。按“份”算：5 秒 1 份，10 秒 2 份。
function showToday(node) {
  const { used, limit } = state.today;
  node.textContent = limit === null ? `今天做了 ${used} 条视频` : `今日视频额度剩 ${Math.max(0, limit - used)} 份`;
  node.title = limit === null ? "" : `每天 ${limit} 份，每 5 秒算 1 份；失败和取消的不计`;
}

function span(seconds, exact) {
  let s = Math.max(1, Math.round(seconds));
  if (!exact) s = s < 60 ? Math.ceil(s / 5) * 5 : Math.round(s / 10) * 10;
  if (s < 60) return `${s} 秒`;
  if (s >= 600) return `${Math.round(s / 60)} 分钟`;
  return s % 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s / 60} 分钟`;
}

// 画布和分镜拼出来的要求以「角色」「场景」开头，几条看着都一样，标题里改用动作那一行
function brief(prompt) {
  if (!/^(角色|场景|道具|景别|动作) /.test(prompt)) return prompt;
  const lines = prompt.split("\n");
  return lines.find((l) => l.startsWith("动作 "))?.slice(3) ||
    lines.find((l) => !/^(角色|场景|道具|景别|运镜|对白|声音|补充要求|风格|构图比例|避免) /.test(l)) || prompt;
}

function clock(ms) {
  return new Date(ms).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
}

function day(ms) {
  const d = new Date(ms);
  const today = d.toDateString() === new Date().toDateString();
  return (today ? "今天 " : `${d.getMonth() + 1} 月 ${d.getDate()} 日 `) + clock(ms);
}

// 点第一下先问一句，4 秒内再点一下才算数。返回真就是可以做了；连点两下不算确认
function tally(box, note) {      // 快到上限才报字数；超了就说超多少，不偷偷截掉
  const max = state?.limits.prompt || 5000, n = [...box.value.trim()].length;
  box.classList.toggle("tall", n > 60);
  note.hidden = n < max * 0.8;
  note.classList.toggle("much", n > max);
  note.textContent = n > max ? `超了 ${n - max} 字，最多 ${max} 字，删掉一些再提交` : `已写 ${n} 字，最多 ${max} 字`;
  return n <= max;
}

function sure(node, ask) {
  if (node.disarm) {
    if (performance.now() - node.armedAt < 350) return false;
    node.disarm();
    return true;
  }
  const kids = [...node.childNodes], { ariaLabel, title } = node;
  node.disarm = () => {
    clearTimeout(timer);
    node.disarm = null;
    node.classList.remove("armed");
    node.replaceChildren(...kids);
    Object.assign(node, { ariaLabel, title });
  };
  const timer = setTimeout(() => node.disarm?.(), 4000);
  node.armedAt = performance.now();
  node.classList.add("armed");
  node.replaceChildren(ask);
  Object.assign(node, { ariaLabel: null, title: "" });
  return false;
}

const left = (seconds) => seconds - (performance.now() - stateAt) / 1000;
const active = (job) => job.status === "running";
function initialState() {
  const node = $("initial");
  if (!node) return null;
  node.remove();
  return JSON.parse(node.textContent);
}
const media = (job, kind) => `/api/jobs/${job.id}/${kind}`;

// ---------- 和网关通信 ----------

// 会扣费的请求带一个编号。没等到明确答复（断网、超时、服务器出错）时记住它，
// 同样的内容再点一次仍用原编号，服务器认得出是同一单，不会重复下单。
const KEEP_KEY = 30 * 60 * 1000;
function heldKeys() {
  try {
    const all = JSON.parse(sessionStorage.getItem("held-keys") || "{}");
    return Object.fromEntries(Object.entries(all).filter(([, v]) => Date.now() - v.at < KEEP_KEY));
  } catch { return {}; }
}
function holdKey(mark, id) {
  const all = heldKeys();
  if (id) all[mark] = { id, at: Date.now() };
  else delete all[mark];
  try { sessionStorage.setItem("held-keys", JSON.stringify(all)); } catch { /* 存不了就只在这次有效 */ }
}
function fingerprint(path, body) {
  const text = path + (body instanceof FormData ?
    JSON.stringify([...body].map(([k, v]) => (typeof v === "string" ? [k, v] : [k, v.size, v.type]))) : JSON.stringify(body || null));
  let hash = 2166136261;
  for (let i = 0; i < text.length; i++) hash = Math.imul(hash ^ text.charCodeAt(i), 16777619);
  return `${text.length}-${hash >>> 0}`;
}
const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

function send(path, body, onProgress) {    // body 是表单，或会转成 JSON 的普通对象
  // 用 XHR 是为了拿上传进度
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", path);
    x.setRequestHeader("X-CSRF-Token", state.me.csrf);
    const generating = path.endsWith("/script") || path.endsWith("/shot-video") || path.endsWith("/render") || path === "/api/create/content" || path === "/api/create/assist" || (path.startsWith("/api/pictures/") && path.endsWith("/edit"));
    let mark = "";
    if (generating || path === "/api/jobs") {
      mark = fingerprint(path, body);
      const id = heldKeys()[mark]?.id || newKey();
      holdKey(mark, id);
      x.setRequestHeader("Idempotency-Key", id);
    }
    x.timeout = generating ? 390000 : 95000;
    x.responseType = "json";
    if (onProgress) x.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    x.onload = () => {
      // 本站给出了明确答复，下次算新的一单。代理超时和本站崩溃时说不准收到没有，编号先留着
      if (mark && (x.status < 500 || (x.status !== 500 && x.response?.error))) holdKey(mark, "");
      if (x.status === 401) return location.replace("/login");
      if (x.status < 300) return resolve(x.response || {});
      reject(Object.assign(new Error((x.response && x.response.error) || "服务没有正常回应，请稍后重试。"), { status: x.status }));
    };
    x.onerror = () => reject(new Error(mark ? "连接断了，不确定服务器收到没有。网络恢复后直接再点一次，不会重复下单。" : "连不上服务，请检查网络后重试。"));
    x.ontimeout = () => reject(new Error(generating ? "响应超时，请先核对服务商记录，避免重复扣费。" :
      mark ? "提交超时。直接再点一次不会重复下单；图片很大时请换小一点的。" : "上传太慢，超时了，请换小一点的图。"));
    if (body && !(body instanceof FormData)) {
      x.setRequestHeader("Content-Type", "application/json");
      body = JSON.stringify(body);
    }
    x.send(body || null);
  });
}

// ---------- 草稿 ----------

// 没提交的内容存在这台浏览器里（含图片），刷新或误关页面后还在。退出登录时清掉。
const Drafts = (() => {
  let opening = null;
  const open = () => opening ??= new Promise((resolve, reject) => {
    const request = indexedDB.open("canvas-drafts", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("kv");
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  const run = async (mode, action) => {
    try {
      const store = (await open()).transaction("kv", mode).objectStore("kv");
      return await new Promise((resolve, reject) => {
        const request = action(store);
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
    } catch { return undefined; }     // 无痕模式等存不了时，页面照常用
  };
  const key = (name) => `${state.me.name}\n${name}`;
  return {
    get: (name) => run("readonly", (s) => s.get(key(name))),
    set: (name, value) => run("readwrite", (s) => s.put(value, key(name))),
    remove: (name) => run("readwrite", (s) => s.delete(key(name))),
    clear: () => run("readwrite", (s) => s.clear()),
  };
})();

async function signOut() {
  await send("/api/logout");
  await Drafts.clear();
  try { sessionStorage.clear(); } catch { /* 忽略 */ }
  location.replace("/login");
}

// ---------- 图片 ----------

function shapeFor(ratio, id = tier) {
  // 和 h3core.pick_canvas 相同：选裁得最少的画布
  const t = state && state.tiers.find((x) => x.id === id);
  if (!t) return null;
  const off = (s) => Math.abs(Math.log(s.width / s.height) - Math.log(ratio));
  return t.shapes.reduce((a, b) => (off(b) < off(a) ? b : a));
}

function videoProtocol(kind) {
  return ({
    "media-task": { example: "例如 MiniMax-H3", note: "使用 /v1/media/generations 提交，按任务号读取成片。" },
    "videos-json": { example: "例如 grok-imagine-video 或 minimax-h3-time", note: "服务商要求 POST /v1/videos 时选此项。支持首帧和任务内容下载，模型未列出时可手填 ID。" },
    grok: { example: "例如 grok-imagine-video", note: "用于 /v1/videos/generations 的 xAI 协议。中转若要求 /v1/videos，请改选「视频任务」。" },
    seedance: { example: "模型 ID 或 ep- 接入点 ID", note: "方舟或 ModelArk 接口。可填写模型 ID 或接入点 ID。" }
  })[kind];
}
function videoFeatures(m) {
  const c = m?.inputs;
  if (!c || c.provisional) return "图生视频";
  return [c.text && "文生视频", c.pair ? "首尾帧" : "图生视频",
    c.videos && c.audios ? "全能参考" : c.images > 1 && "多图参考"].filter(Boolean).join(" / ");
}
const lengths = (id = engine) => {
  const c = channelList().find((x) => x.id === id);
  if (c && c.kind !== "simple" && c.min_s && c.max_s) {
    const lo = Math.ceil(c.min_s), hi = Math.floor(c.max_s);
    if (hi >= lo) return Array.from({ length: hi - lo + 1 }, (_, i) => lo + i);
  }
  return state?.limits.lengths || [5];
};
const canDo = (s) => (lengths().includes(s) ? s : lengths()[0]);

function lengthNote(count = 1) {  // 长的占几份额度，只有限额的人才用知道
  const each = Math.ceil(secs / (state.limits.seconds || 5));
  return (personalEngine(engine) && state.limits.count_personal === false) || state.today.limit === null || each === 1 ? "" : `${count > 1 ? "每条" : "这条"}占 ${each} 份额度`;
}

const channelList = () => (state && state.channels) || [];
const usingApi = () => !!engine;
// 交给接口的任务：对方只报个进度
const API_STEPS = [["preparing", "提交图片和要求"], ["remote", "服务商生成中"], ["fetching", "取回成片"]];
function ratioValue(text) {
  const [a, b] = String(text).split(":").map(Number);
  return a > 0 && b > 0 ? a / b : 1;
}
function linesOf(text) {
  const t = String(text).toLowerCase();
  return t === "2k" ? 1440 : t === "4k" ? 2160 : parseInt(t, 10) || 0;
}
let pictureSize = "";

function sizeList(id = engine) {
  const c = channelList().find((x) => x.id === id);
  return c?.kind !== "simple" && c?.resolutions?.length ? c.resolutions : [];
}
function pickedSize(id = engine, preferred = pictureSize) {
  const list = sizeList(id);
  if (!list.length) return "";
  if (list.includes(preferred)) return preferred;
  return list.includes("768p") ? "768p" : list.includes("720p") ? "720p" : list[0];
}
function appendSize(form) {
  const s = pickedSize();
  if (s) form.append("resolution", s);
}
function outputLook(ratio = 16 / 9) {
  const c = channelList().find((x) => x.id === engine);
  if (videoProtocol(c?.kind)) return pickedSize();
  if (!c || c.kind !== "gateway") return "";
  const ratios = c.ratios?.length ? c.ratios : ["16:9", "9:16", "1:1"];
  // 网关收到的是先裁到画布尺寸的首帧，和服务端 gateway_plan 使用同一比例。
  const frame = shapeFor(ratio);
  const shape = frame ? frame.width / frame.height : ratio || 16 / 9;
  const ratioPick = ratios.reduce((a, b) => Math.abs(Math.log(ratioValue(b)) - Math.log(shape)) < Math.abs(Math.log(ratioValue(a)) - Math.log(shape)) ? b : a);
  const size = pickedSize();
  return size ? `${ratioPick} · ${size}` : ratioPick;
}
// 谁付钱要说清楚：共享的由站点付，自己配的从自己账户扣
const isShared = (m) => !!m && (m.shared || (m.category === "video" && !personalEngine(m.id)));
const payNote = (m) => (isShared(m) ? "费用由站点承担" : "服务商从你的账户扣费");
function modelFee(m) {
  if (!m) return "";
  const unit = { text: "次", image: "张", video: "秒" }[m.category];
  return m.price ? `预估 ${m.currency} ${m.price}/${unit}` : isShared(m) ? "" : "未填单价";
}
// 名称里已经带了模型 ID 就不再重复一遍
const fullName = (m) => [m.name, !(m.name || "").includes(m.model) && m.model].filter(Boolean).join(" · ");
const modelLine = (m) => [fullName(m), modelFee(m)].filter(Boolean).join(" · ");

function videoCost(c, size, seconds) {
  if (!personalEngine(c.id) && !state.me.admin) return "";
  if (c.price) return `预估 ${c.currency} ${+(Number(c.price) * seconds).toFixed(6)}`;
  const rate = c.prices?.[size];
  return rate != null ? `参考价约 $${(rate * seconds).toFixed(2)}` : "";
}

function billNote(ratio) {
  if (!usingApi()) return "";
  const c = channelList().find((x) => x.id === engine);
  if (!c) return "";
  const mine = personalEngine(c.id);
  // 出片方式不止一个时，上面的选项已经写了名字
  return [channelList().length < 2 && c.name, outputLook(ratio), mine ? "从你的账户付费" : "费用由站点承担",
    videoCost(c, pickedSize(), secs)].filter(Boolean).join(" · ");
}

// 等得久的操作，把已经等了多久写出来。返回停止函数
function ticking(node, text) {
  const from = Date.now();
  const paint = () => { node.textContent = `${text}已用 ${Math.round((Date.now() - from) / 1000)} 秒`; };
  paint();
  const timer = setInterval(paint, 1000);
  return () => clearInterval(timer);
}

const personalEngine = (id) => id === "personal" || id?.startsWith("model-");

function validEngine(id) {
  return channelList().some((c) => c.id === id);
}

function defaultEngine() {
  if (state.needs_choice) return null;
  if (state.default_channel != null) return validEngine(state.default_channel) ? state.default_channel : null;
  return channelList().length === 1 ? channelList()[0].id : null;
}

let lastDefault;
function syncEngine() {
  if (!state) return;
  if (lastDefault !== state.default_channel && !(typeof BoardFlow !== "undefined" && BoardFlow.pinnedEngine())) enginePicked = false;
  lastDefault = state.default_channel;
  if (!enginePicked) engine = defaultEngine();
  else if (!validEngine(engine)) engine = null;
}

function canSubmit() {
  return validEngine(engine);
}

function routeNotice(node, lost) {
  syncEngine();
  const missing = state && !validEngine(engine);
  const message = lost ? "连不上服务，正在自动重连。" : !state ? "" :
    missing ? (channelList().length ? "请选择可用的视频接口。" : state.offline_reason || "还没有可用的视频接口。") : "";
  node.hidden = !message;
  node.replaceChildren(message || "");
  if (!lost && state && (missing || (!engine && !state.online))) {
    node.append(el("a", { href: "/my-config", textContent: "前往我的配置" }));
    if (state.me.admin && !channelList().length) node.append("，或", el("a", { href: "/admin", textContent: "在管理里添加共享接口" }));
  }
}

function appendEngine(form, id = engine) {
  if (!validEngine(id)) throw new Error("请先选择可用的出片方式。");
  form.append("channel", id);
  const revision = channelList().find((c) => c.id === id)?.revision;
  if (revision) form.append("revision", revision);
}

function retryOptions(form, job) {
  const id = job.channel || "";
  const target = channelList().find((c) => c.id === id);
  if (!validEngine(id) || (personalEngine(id) && (!job.mine || job.revision !== target.revision))) {
    throw new Error("原来的出片方式已变更，请重新选择后生成。");
  }
  appendEngine(form, id);
  form.append("seconds", job.seconds);
  if (job.resolution) form.append("resolution", job.resolution);
}

function markAdmin() {
  const show = !!(state && state.me && state.me.admin);
  document.querySelectorAll("[data-admin]").forEach((node) => { node.hidden = !show; });
}

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = reject;
    img.src = url;
  });
}

async function slim(file, img, side = MAX_SIDE) {
  // 大图先在浏览器里缩小，省得慢网络上传超时
  const k = side / Math.max(img.naturalWidth, img.naturalHeight);
  if (file.size < 3 * 2 ** 20 && k > 0.5) return file;
  const canvas = el("canvas", {
    width: Math.round(img.naturalWidth * Math.min(1, k)), height: Math.round(img.naturalHeight * Math.min(1, k)),
  });
  const pen = canvas.getContext("2d");
  pen.fillStyle = "#fff";
  pen.fillRect(0, 0, canvas.width, canvas.height);
  pen.drawImage(img, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.94));
  return blob || file;
}

async function refsOf(job) {      // 取回那条作品用过的参考图，再做一条时一起交上去
  return Promise.all(Array.from({ length: job.refs || 0 }, async (_, i) => {
    const reply = await fetch(media(job, `ref/${i + 1}`));
    if (!reply.ok) throw new Error("原来的参考图没取到，请重新放。");
    return reply.blob();
  }));
}

// ---------- 创作页和画布共用的生成设置 ----------

const modeNotes = { standard: "画面大", fast: "画面小，先看效果" };

function drawModes(ratio, onPick) {
  const box = $("modes"), api = channelList().find((c) => c.id === engine);
  // 视频网关直接选分辨率，简易接口通过画布尺寸选择输出画质。
  const tiers = !api ? [] : state.tiers.filter((t) => api.tiers.includes(t.id) && (api.kind === "simple" || t.id === "standard"));
  if (tiers.length && !tiers.some((t) => t.id === tier)) tier = tiers[0].id;
  box.hidden = tiers.length < 2;
  if (box.hidden) return;

  const key = tiers.map((t) => t.id).join();
  if (box.dataset.ids !== key) {
    box.dataset.ids = key;
    const cards = el("fieldset", { className: "tiers", ariaLabel: "输出画质" });
    for (const t of tiers) {
      const radio = el("input", { type: "radio", name: "tier", value: t.id });
      radio.addEventListener("change", () => onPick(t.id));
      cards.append(el("label", { className: "tier", title: t.note }, radio,
        el("strong", {}, t.label), el("span", {}, modeNotes[t.id] || t.note)));
    }
    box.replaceChildren(el("div", { className: "mode-head" }, el("strong", {}, "输出画质")), cards);
  }
  box.querySelectorAll("input").forEach((r) => { r.checked = r.value === tier; });
}

function goText() {
  if (!validEngine(engine)) return "生成视频";
  return "生成 " + secs + " 秒视频";
}

function generationNote(ratio, copies = 1) {
  const notes = [lengthNote(copies)];
  if (usingApi()) notes.push(billNote(ratio));
  return notes.filter(Boolean).join(" · ");
}

// ---------- 播放器 ----------

let loud = false;           // 用户开过声音，后面的作品就带声音放

const validDuration = (n) => Number.isFinite(n) && n > 0;
const clipTime = (s) => `${Number(s.toFixed(2))} 秒`;
const playedPercent = (v) => validDuration(v.duration) ? Math.min(100, v.currentTime / v.duration * 100) : 0;

function player(src, poster, { silent, origin, once, wait, preload = "auto" } = {}) {
  const video = el("video", { src, poster, loop: !once, playsInline: true, preload, muted: !loud || !!silent });
  const box = el("div", { className: "player still" }, video);
  const play = el("button", { type: "button" }, icon("play"));
  const mute = el("button", { type: "button" }, icon("mute"));
  const full = el("button", { type: "button", ariaLabel: "全屏", title: "全屏" }, icon("full"));
  const seek = el("input", { type: "range", className: "seek", min: 0, max: 100, step: 0.1, value: 0, ariaLabel: "播放位置" });
  const time = el("time");
  const hear = el("button", { type: "button", className: "hear" }, icon("sound"), "听声音");
  const toggle = () => (video.paused ? video.play().catch(() => {}) : video.pause());
  const sound = (on) => { loud = on; video.muted = !on; };
  const paint = () => {
    const at = playedPercent(video);
    seek.disabled = !validDuration(video.duration);
    seek.value = at;
    seek.style.setProperty("--at", at);
    time.textContent = `${video.currentTime.toFixed(1)} / ${seek.disabled ? "--" : video.duration.toFixed(1)} 秒`;
  };
  const dress = () => {
    box.classList.toggle("still", video.paused);
    swapIcon(play, video.paused ? "play" : "pause");
    play.ariaLabel = play.title = video.paused ? "播放（空格）" : "暂停（空格）";
    swapIcon(mute, video.muted ? "mute" : "sound");
    mute.ariaLabel = mute.title = video.muted ? "打开声音" : "静音";
    hear.hidden = !video.muted || !!silent;
  };
  for (const kind of ["timeupdate", "loadedmetadata", "durationchange", "emptied"]) video.addEventListener(kind, paint);
  for (const kind of ["play", "pause", "volumechange"]) video.addEventListener(kind, dress);
  video.addEventListener("click", toggle);
  play.addEventListener("click", toggle);
  mute.addEventListener("click", () => sound(video.muted));
  hear.addEventListener("click", () => { sound(true); video.currentTime = 0; video.play().catch(() => {}); });
  full.addEventListener("click", () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else if (box.requestFullscreen) box.requestFullscreen().catch(() => {});
    else video.webkitEnterFullscreen?.();       // 苹果手机只能让视频自己全屏
  });
  seek.addEventListener("input", () => {
    if (validDuration(video.duration)) video.currentTime = (seek.value / 100) * video.duration;
  });
  if (origin) box.append(el("figure", { className: "origin" }, el("img", { src: poster, alt: "" }), el("figcaption", { textContent: "原来只是这张照片" })));
  box.append(hear, el("div", { className: "controls" }, play, seek, time, mute, full));
  dress();
  paint();
  if (!calmly() && !wait) video.play().catch(() => { video.muted = true; video.play().catch(() => {}); });
  return box;
}

function previewOnHover(node, holder, src) {    // 悬停一会儿才静音预览，扫过去不加载
  let wait = 0;
  node.addEventListener("pointerenter", (e) => {
    if (e.pointerType !== "mouse" || calmly()) return;
    wait = setTimeout(() => {
      const clip = el("video", { src, muted: true, loop: true, playsInline: true });
      holder.querySelector("img").after(clip);
      clip.play().catch(() => clip.remove());
    }, 200);
  });
  node.addEventListener("pointerleave", () => {
    clearTimeout(wait);
    holder.querySelector("video")?.remove();
  });
}
