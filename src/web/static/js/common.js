"use strict";
// 单张页和画布页共用。
const $ = (id) => document.getElementById(id);
const TYPES = ["image/jpeg", "image/png", "image/webp"];
const MAX_SIDE = 2688;      // 和网关存底图的尺寸一致，再大也用不上

let state = null;           // 最近一次 /api/state
let stateAt = 0;            // 收到它的时刻，用来在两次轮询之间走秒
let tier = "standard";
let secs = 5;               // 视频多长，总在当前模型能做的范围里
let wantedSecs = 5;         // 用户想要的时长。换模型时先顺着能做的来，条件允许了自动恢复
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
    const generating = path === "/api/model-check/confirm" || path.endsWith("/script") || path.endsWith("/shot-video") || path.endsWith("/render") || path === "/api/create/content" || path === "/api/create/assist" || (path.startsWith("/api/pictures/") && path.endsWith("/edit"));
    const patience = generating && !body?.background ? 390000 : 95000;
    let mark = "";
    if (generating || path === "/api/jobs") {
      mark = fingerprint(path, body);
      const id = heldKeys()[mark]?.id || newKey();
      holdKey(mark, id);
      x.setRequestHeader("Idempotency-Key", id);
    }
    x.responseType = "json";
    // 上传按“有没有在动”判断，传得慢不算超时；传完以后再限时等答复
    let idle = 0, late = false;
    const watch = (ms) => { clearTimeout(idle); idle = setTimeout(() => { late = true; x.abort(); }, ms); };
    watch(60000);
    x.upload.onprogress = (e) => {
      watch(60000);
      if (onProgress && e.lengthComputable) onProgress(e.loaded / e.total);
    };
    x.upload.onload = () => watch(patience);
    x.onloadend = () => clearTimeout(idle);
    x.onload = () => {
      // 本站给出了明确答复，下次算新的一单。代理超时和本站崩溃时说不准收到没有，编号先留着
      if (mark && (x.status < 500 || (x.status !== 500 && x.response?.error))) holdKey(mark, "");
      if (x.status === 401) return location.replace("/login");
      if (x.status < 300) return resolve(x.response || {});
      reject(Object.assign(new Error((x.response && x.response.error) || "服务没有正常回应，请稍后重试。"), { status: x.status }));
    };
    x.onerror = () => reject(new Error(mark ? "连接断了，不确定服务器收到没有。网络恢复后直接再点一次，不会重复下单。" : "连不上服务，请检查网络后重试。"));
    x.onabort = () => late && reject(new Error(patience > 95000 ? "响应超时，请先核对服务商记录，避免重复扣费。" :
      mark ? "网络太慢，提交没有完成。直接再点一次，不会重复下单。" : "网络太慢，没有传完，请再试一次。"));
    if (body && !(body instanceof FormData)) {
      x.setRequestHeader("Content-Type", "application/json");
      body = JSON.stringify(body);
    }
    x.send(body || null);
  });
}

// ---------- 后台生图 ----------

const pause = (ms) => new Promise((done) => setTimeout(done, ms));
const drawingSeen = (id) => send(`/api/drawings/${id}/seen`, {}).catch(() => {});
const watchedDrawings = new Set();      // 弹窗里正等着的那张，作品区不重复显示
// 提交一张图并等它做完。页面关了也会继续做，结果在图片作品里
async function drawAndWait(path, args, stopped = () => false) {
  const { drawing } = await send(path, { ...args, background: true });
  watchedDrawings.add(drawing.id);
  for (;;) {
    await pause(2000);
    if (stopped()) { watchedDrawings.delete(drawing.id); return null; }
    let row;
    try {
      const reply = await fetch("/api/drawings", { signal: AbortSignal.timeout(15000) });
      if (!reply.ok) continue;
      row = (await reply.json()).drawings.find((d) => d.id === drawing.id);
    } catch { continue; }       // 断一下网不算失败，后台还在做
    if (row?.status === "running") continue;
    if (row) drawingSeen(row.id);
    if (row?.status === "done") return row.asset;
    throw new Error(row?.error || "没有查到这张图的结果，请先看看图片作品。");
  }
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
  // 和服务端 media.pick_canvas 相同：选裁得最少的画布
  const t = state && state.tiers.find((x) => x.id === id);
  if (!t) return null;
  const off = (s) => Math.abs(Math.log(s.width / s.height) - Math.log(ratio));
  return t.shapes.reduce((a, b) => (off(b) < off(a) ? b : a));
}

function imageProblem(model, count, ratio = "") {
  if (!model) return "请先选择图片模型。";
  if (model.requires_image && !count) return "这个模型需要参考图，请先添加图片。";
  if (count > model.max_refs) return "当前模型最多支持 " + model.max_refs + " 张参考图，请移除多余图片或切换模型。";
  if (ratio && model.image_ratios?.length && !model.image_ratios.includes(ratio)) return "当前模型不支持此画幅，请调整画幅或切换模型。";
  return "";
}

function videoFeatures(m) {
  const c = m?.inputs;
  if (!c) return "视频";
  return [c.text && "文生", c.first !== false && "图生", c.pair && "首尾帧",
    c.videos || c.audios ? "多素材参考" : c.reference && c.images > 2 && "多图参考"].filter(Boolean).join(" / ") || "视频";
}
const lengths = (id = engine) => {
  const c = channelList().find((x) => x.id === id);
  return c?.lengths?.length ? c.lengths : state?.limits.lengths || [5];
};
// 做不了这个时长时，取够长的里最短的，没有就取最长的
const fitTime = (list, want) => list.includes(want) ? want : list.find((v) => v >= want) ?? list.at(-1);

function lengthNote(count = 1) {  // 长的占几份额度，只有限额的人才用知道
  const each = Math.ceil(secs / (state.limits.seconds || 5));
  return (personalEngine(engine) && state.limits.count_personal === false) || state.today.limit === null || each === 1 ? "" : `${count > 1 ? "每条" : "这条"}占 ${each} 份额度`;
}

const channelList = () => (state && state.channels) || [];
const usingApi = () => !!engine;
// 交给接口的任务：对方只报个进度
const API_STEPS = [["preparing", "提交素材和要求"], ["remote", "服务商生成中"], ["fetching", "取回成片"]];
function ratioValue(text) {
  const [a, b] = String(text).split(":").map(Number);
  return a > 0 && b > 0 ? a / b : 1;
}
function linesOf(text) {
  const t = String(text).toLowerCase(), k = t.match(/\b([248])k\b/), pair = t.match(/(\d{3,4})\s*[x×*]\s*(\d{3,4})/);
  if (pair) return Math.min(+pair[1], +pair[2]);
  return k ? { 2: 1440, 4: 2160, 8: 4320 }[k[1]] : +(t.match(/\d{3,4}/)?.[0] || 0);
}
// 和服务端 abilities.best_size 相同：对方推荐的，否则最接近 720p 的
function bestSize(list, preferred = "") {
  if (list.includes(preferred)) return preferred;
  const known = list.filter(linesOf), off = (s) => Math.abs(linesOf(s) - 720);
  return known.length ? known.reduce((a, b) => off(b) < off(a) || (off(b) === off(a) && linesOf(b) > linesOf(a)) ? b : a) : list[0] || "";
}
let pictureSize = "";       // 实际会用的清晰度
let wantedSize = "";        // 用户自己选过的，空着表示随模型
function wantParams(seconds, size) {
  wantedSecs = seconds || wantedSecs;
  wantedSize = size || "";
  secs = fitTime(lengths(), wantedSecs);
  pictureSize = pickedSize(engine, wantedSize);
}

function sizeList(id = engine) {
  const c = channelList().find((x) => x.id === id);
  return c?.kind !== "simple" && c?.resolutions?.length ? c.resolutions : [];
}
function pickedSize(id = engine, preferred = pictureSize) {
  const list = sizeList(id);
  if (!list.length) return "";
  return list.includes(preferred) ? preferred : bestSize(list, channelList().find((x) => x.id === id)?.size);
}
function appendSize(form) {
  const s = pickedSize();
  if (s) form.append("resolution", s);
}
function outputLook(ratio = 16 / 9) {
  const c = channelList().find((x) => x.id === engine);
  if (!c || c.kind === "simple") return "";
  if (c.kind !== "gateway") return pickedSize();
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
// 模型下拉：供应商做分组标题，选项里先写名字和用途，窄屏也看得全
const groupName = (m) => ((m.category && m.category !== "video" ? m.shared : !personalEngine(m.id)) ? "站点共享" : "我的") +
  (m.supplier_name ? " · " + m.supplier_name : "");
function groupedOptions(rows, text, value) {
  const groups = new Map();
  for (const m of rows) {
    const key = groupName(m);
    if (!groups.has(key)) groups.set(key, el("optgroup", { label: key }));
    groups.get(key).append(new Option(text(m), m.id, false, m.id === value));
  }
  return groups.size > 1 ? [...groups.values()] : [...groups.values()].flatMap((g) => [...g.children]);
}
const modelTitle = (m) => [(m.short || m.name || m.model || "").replace(/^共享 · /, ""),
  m.category === "image" && m.max_refs === 0 && "仅文生图", m.price && modelFee(m)].filter(Boolean).join(" · ");
// 名称里已经带了模型 ID 就不再重复一遍
const fullName = (m) => [m.name, !(m.name || "").includes(m.model) && m.model].filter(Boolean).join(" · ");
const modelLine = (m) => [fullName(m), modelFee(m)].filter(Boolean).join(" · ");

function videoCost(c, size, seconds) {
  if (!personalEngine(c.id) && !state.me.admin) return "";
  const each = c.size_prices?.[size] || c.price;
  if (each) return `预估 ${c.currency} ${+(Number(each) * seconds).toFixed(6)}`;
  const rate = c.prices?.[size];
  return rate != null ? `参考价约 $${(rate * seconds).toFixed(2)}` : "";
}

function billNote(ratio) {
  if (!usingApi()) return "";
  const c = channelList().find((x) => x.id === engine);
  if (!c) return "";
  const mine = personalEngine(c.id);
  return [outputLook(ratio), mine ? "从你的账户付费" : "费用由站点承担",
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

// 原来的模型还在、配置也没换过，才能不问就照原样再做一条
function sameModel(job) {
  const target = channelList().find((c) => c.id === job.channel);
  return !!target && !job.channel_changed && (!personalEngine(target.id) || (job.mine && job.revision === target.revision));
}
function retryOptions(form, job) {
  if (!sameModel(job)) throw new Error("原来的模型已经变更，请重新选择后生成。");
  appendEngine(form, job.channel);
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
