"use strict";
// 画布页。公共函数在 common.js。
//
// board.cards 里每张卡片：{id, type: "image" | "video", asset | job, from, x, y}。
// from 是来历：视频来自哪张图，或图取自哪条视频。连线和「排整齐」都靠它。

const AREA = 52000;         // 每张卡片的画面面积，横竖图看起来一样大
const TEXT = 56;            // 视频卡片下面的帧尺和两行要求

let profileCards = {};
let board = null;           // {id, name, rev, cards, story}
let film = null;
const jobs = new Map();     // 任务号 -> 最近状态
const sizes = new Map();    // 图片号 -> [宽, 高]
const nodes = new Map();    // 卡片号 -> 元素
const view = { x: 0, y: 0, k: 1 };
let chosen = new Set();
let generationCard = null;  // 选中图片只用于操作卡片，生成面板需单独打开。
let past = [];              // 撤销用的快照
let future = [];            // 重做用的快照
let saveFailed = false;
let lastReply = "";         // 上一次收到的内容，没变就不重画
let misses = 0;
let timer = 0;
let saveTimer = 0;
let saving = null;
let dirty = false;
const drafts = new Map();   // 图片卡片号 -> 还没提交的要求
const batches = new Set();      // 同一张图一次生成多个版本时，只自动打开一次

const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => b.toString(16).padStart(2, "0")).join("");
const card = (id) => board.cards.find((c) => c.id === id);
const jobOf = (c) => jobs.get(c.job);
const ready = (c) => c.type === "video" && jobOf(c)?.status === "done" && jobOf(c).video;
const kids = (id) => board.cards.filter((c) => c.from === id);
const chosenCards = () => board.cards.filter((c) => chosen.has(c.id));

function ratioOf(c) {
  if (c.type === "image") { const s = sizes.get(c.asset) || [1, 1]; return s[0] / s[1]; }
  const j = jobOf(c);
  return j ? j.width / j.height : 1;
}
function boxOf(c) {
  if (BoardFlow.special(c)) return { w: 252, h: 174 };
  const r = Math.min(3, Math.max(1 / 3, ratioOf(c)));
  return { w: Math.sqrt(AREA * r), h: Math.sqrt(AREA / r) + (c.type === "video" ? TEXT : 0) };
}
const picture = (c, full) => (c.type === "image" ? `/api/assets/${c.asset}${full ? "?full=1" : ""}` : `/api/jobs/${c.job}/frame`);
const clip = (c) => `/api/jobs/${c.job}/video`;

let toastTimer = 0;
function toast(text, stay) {
  clearTimeout(toastTimer);
  $("toast").textContent = text;
  $("toast").hidden = !text;
  if (text && !stay) toastTimer = setTimeout(() => { $("toast").hidden = true; }, 5000);
}
const guard = (action) => async (...args) => { try { return await action(...args); } catch (e) { toast(e.message); } };

function button(text, action, name, cls = "calm") {
  const node = el("button", { type: "button", className: cls }, ...(name ? [icon(name)] : []), text);
  node.addEventListener("click", async () => { node.disabled = true; await guard(action)(); node.disabled = false; });
  return node;
}

// ---------- 读写 ----------

async function get(path) {
  const reply = await fetch(path, { signal: AbortSignal.timeout(15000) });
  if (reply.status === 401) { location.replace("/login"); throw new Error("请先登录。"); }
  if (!reply.ok) throw Object.assign(new Error((await reply.json().catch(() => ({}))).error || "服务没有正常回应。"), { status: reply.status });
  return reply.json();
}

function absorb(live) {
  live.jobs.forEach((j) => (j.gone ? jobs.delete(j.id) : jobs.set(j.id, j)));
  film = live.film;
  Shots.film(live.shotFilm);
}

async function openBoard(id, keepView, initial) {
  const full = initial || await get(`/api/boards/${id}`);
  for (const [k, v] of Object.entries(full.assets)) sizes.set(k, v);
  absorb(full);
  profileCards = full.profiles || {};
  board = { id: full.id, name: full.name, rev: full.rev, cards: full.cards, story: full.story,
    settings: full.settings || {}, links: full.links || [], cast: full.cast || [], shots: full.shots || [] };
  saveFailed = false;
  lastReply = "";
  BoardFlow.reset();
  Shots.reset(keepView);
  if (!keepView) {
    chosen.clear(); past = []; drafts.clear(); batches.clear();
    for (const group of cardRefs.values()) group.forEach(r => URL.revokeObjectURL(r.url));
    cardRefs.clear(); cardModes.clear(); cardRatios.clear(); cardPicks.clear();
  }
  if (!past.length) future = [];
  chosen = new Set([...chosen].filter(card));
  dirty = false;
  history.replaceState(null, "", `#${id}`);
  render();
  if (!keepView) { fitAll(); await recover(); BoardFlow.settle(); }
}

// ---------- 本机备份 ----------
// 改动先记在这台浏览器里，服务器确认保存后才删。断网、误关页面后再打开能找回。
const backupName = (id) => "board:" + id;
const boardBody = (b = board) => ({ schema: 2, rev: b.rev, name: b.name, cards: b.cards, story: b.story,
  settings: b.settings, links: b.links, cast: b.cast, shots: b.shots });

// 比较画布内容是否一样。服务器会把坐标取到一位小数、调整字段顺序，这里忽略这些差别
const canon = (v) => (Array.isArray(v) ? v.map(canon) : v && typeof v === "object" ?
  Object.fromEntries(Object.keys(v).sort().filter((k) => v[k] != null).map((k) => [k, canon(v[k])])) :
  typeof v === "number" ? Math.round(v) : v);
const contentOf = (b) => JSON.stringify(canon([b.name, b.cards, b.story, b.settings, b.links, b.cast, b.shots]));
let unconfirmed = null;     // {id, content}：发出去了、还没收到答复的那次保存
const keepBackup = (b) => Drafts.set(backupName(b.id), { ...boardBody(b), sent: unconfirmed?.id === b.id ? unconfirmed.content : null });

// 版本对不上时，看看是不是自己上一次其实已经存上了（关页面时发出的、或答复丢在路上的）
async function mine(target, body) {
  const full = await get("/api/boards/" + target.id).catch(() => null);
  if (!full) return false;
  const have = contentOf(full), latest = have === contentOf(body);
  if (!latest && !(unconfirmed?.id === target.id && unconfirmed.content === have)) return false;
  target.rev = full.rev;
  if (!latest) dirty = true;
  return true;
}

function markDirty() {
  dirty = true;
  keepBackup(board);
  clearTimeout(saveTimer);
  saveTimer = setTimeout(save, 500);
  Shots.status();
}

async function recover() {
  const id = board.id, kept = await Drafts.get(backupName(id));
  if (!kept || board.id !== id || dirty) return;
  const have = contentOf(boardBody());
  if (contentOf(kept) === have) return Drafts.remove(backupName(id));
  if (kept.rev === board.rev || kept.sent === have) {
    if (kept.sent) unconfirmed = { id, content: kept.sent };
    const { rev, schema, sent, ...content } = kept;
    Object.assign(board, content);
    markDirty();
    render();
    return toast("已找回上次没保存上的修改。");
  }
  if (confirm(`「${board.name}」有一份没保存上的修改，但画布后来在别处改过。要把那份修改另存为新画布吗？点“取消”会丢掉它。`)) {
    const name = Array.from(kept.name).slice(0, 34).join("") + " 找回";
    const made = await send("/api/boards", { name });
    const { sent, ...content } = kept;
    await send(`/api/boards/${made.id}?format=2`, { ...content, name, rev: 1 });
    await Drafts.remove(backupName(id));
    return openBoard(made.id);
  }
  await Drafts.remove(backupName(id));
}

function change(edit, undoable = true) {
  // 所有对画布的修改都从这里走：先留快照，再改，再保存
  if (undoable) {
    past.push(BoardFlow.snapshot());
    if (past.length > 60) past.shift();
    future = [];
  }
  edit();
  board.story = board.story.filter((id) => card(id));
  board.links = board.links.filter(([a, b]) => card(a) && card(b));
  board.cast = board.cast.filter(card);
  Shots.clean();
  chosen = new Set([...chosen].filter(card));
  render();
  markDirty();
}

async function save(keepalive = false) {
  // 一次只发一个保存；发送期间又改了，就接着再存一次
  clearTimeout(saveTimer);
  while (saving) await saving;
  if (!dirty || Shots.blocked()) return;
  const target = board;
  dirty = false;
  const path = "/api/boards/" + target.id + "?format=2";
  const text = JSON.stringify(boardBody(target)), body = JSON.parse(text);
  const before = unconfirmed;
  if (!before || before.id !== target.id) unconfirmed = { id: target.id, content: contentOf(body) };
  keepBackup(target);
  // 关页面时用的发送方式有 64 KB 上限，超过的只能靠本机备份和离开提醒
  const request = keepalive === true && new Blob([text]).size < 60000 ? fetch(path, { method: "POST", keepalive: true,
    headers: { "Content-Type": "application/json", "X-CSRF-Token": state.me.csrf }, body: text })
    .then(async (r) => {
      const data = await r.json();
      if (!r.ok) throw Object.assign(new Error(data.error || "画布保存失败。"), { status: r.status });
      return data;
    }) : send(path, body);
  saving = request
    .then((r) => {
      target.rev = r.rev;
      saveFailed = false;
      unconfirmed = null;
      if (!dirty) return Drafts.remove(backupName(target.id));
      keepBackup(target);
    })
    .catch(async (e) => {
      if (/别的窗口/.test(e.message) && await mine(target, body)) {
        saveFailed = false;
        unconfirmed = null;
        if (dirty) saveTimer = setTimeout(save, 200);
        else Drafts.remove(backupName(target.id));
        return;
      }
      dirty = true;
      saveFailed = true;
      toast(e.message);
      if (/别的窗口/.test(e.message) && target === board) Shots.conflict();
      else if (!e.status || e.status >= 500) saveTimer = setTimeout(save, 4000);
    })
    .finally(() => { saving = null; Shots.status(); });
  Shots.status();
  await saving;
}

function travel(from, to) {
  const step = from.pop();
  if (!step) return;
  to.push(BoardFlow.snapshot());
  change(() => {
    [board.cards, board.story, board.links, board.settings, board.cast, profileCards, board.name, board.shots] = JSON.parse(step);
    $("dock").dataset.key = "";
    board.cards = board.cards.filter((c) => c.type !== "video" || jobOf(c));
  }, false);
}
const undo = () => travel(past, future);
const redo = () => travel(future, past);

async function poll() {
  clearTimeout(timer);
  const asked = board?.id;
  let same = false;
  try {
    const next = initialState() || await get("/api/state?summary=1" + (asked ? `&board=${asked}` : ""));
    state = next;
    stateAt = performance.now();
    misses = 0;
    const reply = JSON.stringify(next);
    same = reply === lastReply;
    lastReply = reply;
    if (asked && asked === board.id) {
      absorb(next.board);
      if (next.board.rev > board.rev && !dirty && !saving && !Shots.blocked()) {
        const original = board;
        const full = await get("/api/boards/" + asked);
        if (board === original && full.rev > board.rev && !dirty && !saving) {
          past = [];
          await openBoard(asked, true, full);
        }
      }
    }
  } catch (e) {
    if (e.status === 404 && asked) { location.hash = ""; return location.reload(); }     // 这张画布在别处删掉了
    misses++;
  }
  if (board) {
    if (!same || misses) render();
    if (!misses && asked === board.id) { showCompleted(); BoardFlow.settle(); }
  }
  clearTimeout(timer);
  const busy = [...jobs.values()].some(active) || film?.status === "running" || Shots.exporting() || BoardFlow.running().length > 0;
  timer = setTimeout(poll, document.hidden ? (busy ? 8000 : 30000) : busy || misses ? 2500 : 10000);
}

// ---------- 视野 ----------

function applyView() {
  const gap = 28 * view.k * (view.k < 0.3 ? 4 : view.k < 0.6 ? 2 : 1);
  $("space").style.backgroundSize = `${gap}px ${gap}px`;
  $("space").style.backgroundPosition = `${view.x}px ${view.y}px`;
  $("world").style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.k})`;
  $("world").classList.toggle("far", view.k < 0.62);      // 太小就看不清，干脆不显示
  $("world").style.setProperty("--steady", Math.min(3.2, Math.max(1, 1 / view.k)));     // 标签不跟着缩小
  $("zoom").textContent = `${Math.round(view.k * 100)}%`;
  placeDock();
}
function toWorld(px, py) {
  const r = $("space").getBoundingClientRect();
  return { x: (px - r.left - view.x) / view.k, y: (py - r.top - view.y) / view.k };
}
function zoomAt(px, py, k) {
  const at = toWorld(px, py), r = $("space").getBoundingClientRect();
  view.k = Math.min(2.5, Math.max(0.12, k));
  view.x = px - r.left - at.x * view.k;
  view.y = py - r.top - at.y * view.k;
  applyView();
}
function zoomBy(times) {
  const r = $("space").getBoundingClientRect();
  zoomAt(r.left + r.width / 2, r.top + (r.height - $("story").offsetHeight) / 2, times ? view.k * times : 1);
}
function bounds(cards) {
  const b = { l: Infinity, t: Infinity, r: -Infinity, b: -Infinity };
  for (const c of cards) {
    const s = boxOf(c);
    b.l = Math.min(b.l, c.x); b.t = Math.min(b.t, c.y); b.r = Math.max(b.r, c.x + s.w); b.b = Math.max(b.b, c.y + s.h);
  }
  return b;
}
function room() {
  // 工具那一行和故事台面之间，真正能放卡片的地方；作品抽屉开着就让出左边
  const r = $("space").getBoundingClientRect(), rail = $("tools").getBoundingClientRect().bottom;
  const foot = $("offline").hidden ? $("story").getBoundingClientRect().top : $("offline").getBoundingClientRect().top;
  return { l: $("works").hidden ? 32 : $("works").getBoundingClientRect().right + 24, t: rail + 20 + (innerWidth < 1200 ? 48 : 0), r: r.width - 32, b: foot - 16 };
}
function fitAll(cards = board.cards) {
  const r = $("space").getBoundingClientRect();
  if (!cards.length) { Object.assign(view, { x: r.width / 2, y: r.height / 2, k: 1 }); return applyView(); }
  const b = bounds(cards), o = room();
  if (cards.some((c) => c.group)) {
    b.t -= 42; b.b += 24; b.l -= 24; b.r += 24;
  }
  view.k = Math.min(1.4, Math.max(0.12, Math.min((o.r - o.l) / (b.r - b.l), (o.b - o.t) / (b.b - b.t))));
  view.x = (o.l + o.r - (b.r + b.l) * view.k) / 2;
  view.y = (o.t + o.b - (b.b + b.t) * view.k) / 2;
  applyView();
}
function reveal(...cards) {
  // 新卡片跑到屏幕外时把视野挪过去；放不下才缩小
  const b = bounds(cards), o = room();
  if ((b.r - b.l) * view.k > o.r - o.l || (b.b - b.t) * view.k > o.b - o.t) return fitAll(cards);
  const l = b.l * view.k + view.x, t = b.t * view.k + view.y;
  const dx = l < o.l ? o.l - l : Math.min(0, o.r - (b.r * view.k + view.x));
  const dy = t < o.t ? o.t - t : Math.min(0, o.b - (b.b * view.k + view.y));
  view.x += dx; view.y += dy;
  applyView();
}

// ---------- 摆放 ----------

const hits = (a, b, gap) => a.x < b.x + b.w + gap && b.x < a.x + a.w + gap && a.y < b.y + b.h + gap && b.y < a.y + a.h + gap;

function freeSpot(c, x, y) {
  // 从 (x, y) 往下找第一个不压到别人的位置
  const s = boxOf(c), others = board.cards.filter((o) => o !== c).map((o) => ({ x: o.x, y: o.y, ...boxOf(o) }));
  for (let i = 0; i < 400; i++) {
    const hit = others.find((o) => hits({ x, y, ...s }, o, 16));
    if (!hit) break;
    y = hit.y + hit.h + 28;
  }
  c.x = x; c.y = y;
}
function placeAfter(c, parent) {
  freeSpot(c, parent.x + boxOf(parent).w + 90, parent.y);
}
function row(cards, x, y, width) {
  let cx = x, tall = 0;
  for (const c of cards) {
    const s = boxOf(c);
    if (cx > x && cx + s.w > x + width) { cx = x; y += tall + 28; tall = 0; }
    c.x = cx; c.y = y; cx += s.w + 28; tall = Math.max(tall, s.h);
  }
  return y + tall;
}
function tidy() {
  if (board.links.length) return BoardFlow.arrange();
  const roots = board.cards.filter((c) => !c.from).sort((a, b) => a.y - b.y || a.x - b.x);
  const place = (c, x, y, seen) => {
    // 返回这一支占到的底边
    seen.add(c.id);
    const s = boxOf(c);
    c.x = x; c.y = y;
    let foot = y;
    const next = kids(c.id).filter((k) => !seen.has(k.id)).sort((a, b) => a.y - b.y || a.x - b.x);
    for (const k of next.filter((k) => kids(k.id).length)) foot = place(k, x + s.w + 90, foot, seen) + 28;
    // 没有下文的版本每列最多三个，免得排成一长条
    const ends = next.filter((k) => !kids(k.id).length), cols = Math.ceil(ends.length / 3);
    ends.forEach((k) => seen.add(k.id));
    if (cols) foot = row(ends, x + s.w + 90, foot, cols * (Math.max(...ends.map((k) => boxOf(k).w)) + 28)) + 28;
    return Math.max(y + s.h, foot - 28);
  };
  // 每张原图和它的后续是一块，先各自排好，再照屏幕的宽高比一行行铺开
  const seen = new Set(), blocks = [];
  for (const c of [...roots.filter((c) => kids(c.id).length), ...board.cards.filter((c) => c.from)]) {
    if (seen.has(c.id)) continue;
    const before = new Set(seen);
    place(c, 0, 0, seen);
    blocks.push(board.cards.filter((k) => seen.has(k.id) && !before.has(k.id)));
  }
  const alone = board.cards.filter((c) => !seen.has(c.id));
  if (alone.length) { row(alone, 0, 0, Math.max(700, Math.sqrt(alone.length * AREA * 2.4))); blocks.push(alone); }
  const boxes = blocks.map((cards) => { const b = bounds(cards); return { cards, w: b.r - b.l + 80, h: b.b - b.t + 60 }; });
  const o = room();
  const lay = (wide, put) => {      // 返回照这个宽度换行时，全部放进窗口能有多大
    let x = 0, y = 0, tall = 0, far = 0;
    for (const { cards, w, h } of boxes) {
      if (x && x + w > wide) { x = 0; y += tall; tall = 0; }
      if (put) for (const c of cards) { c.x += x; c.y += y; }
      x += w; tall = Math.max(tall, h); far = Math.max(far, x);
    }
    return Math.min((o.r - o.l) / far, (o.b - o.t) / (y + tall));
  };
  let sum = 0;
  const wide = boxes.map((b) => (sum += b.w)).reduce((a, b) => (lay(b) > lay(a) ? b : a), Math.max(...boxes.map((b) => b.w)));
  lay(wide, true);
}

// ---------- 画卡片 ----------

function render() {
  const lost = misses > 1;
  routeNotice($("offline"), lost);
  if (state) {
    $("me").textContent = state.me.name;
    markAdmin();
    showToday($("today"));
  }
  $("board-name").textContent = board.name;
  document.title = `${board.name} - 无界画布`;
  $("undo").disabled = !past.length;
  $("redo").disabled = !future.length;
  $("tidy").disabled = $("fit").disabled = !board.cards.length;
  $("start").hidden = board.cards.length > 0;
  for (const [id, node] of nodes) if (!card(id)) { node.remove(); nodes.delete(id); }
  board.cards.forEach(drawCard);
  Shots.draw();
  drawEdges();
  drawDock();
  drawStory();
  drawWorks();
  drawSmall();
  Shots.status();
}

function drawCard(c) {
  const j = c.type === "video" ? jobOf(c) : null;
  const key = j ? j.status + " " + j.video : BoardFlow.special(c) ? JSON.stringify([c.type, c.text, c.profile, c.profile_rev]) : c.asset || "";
  let node = nodes.get(c.id);
  if (!node || node.dataset.key !== key) {
    const fresh = buildCard(c, j);
    BoardFlow.ports(fresh, c);
    fresh.dataset.key = key;
    if (node) { const had = node === document.activeElement; node.replaceWith(fresh); if (had) fresh.focus({ preventScroll: true }); }
    else $("world").append(fresh);
    nodes.set(c.id, node = fresh);
  }
  const s = boxOf(c);
  node.style.width = `${s.w}px`;
  node.style.transform = `translate(${c.x}px, ${c.y}px)`;
  node.firstChild.style.height = `${s.h - (c.type === "video" ? TEXT : 0)}px`;
  node.setAttribute("aria-selected", chosen.has(c.id));
  BoardFlow.badge(node, c);
  if (!j) return;
  const wait = left(j.remaining_s || 0);
  if (j.status === "running") {
    node.firstChild.classList.toggle("idle", !j.step);
    node.style.setProperty("--pace", "2.5s");
    node.style.setProperty("--done", j.step || 0);
  }
  const mark = j.status === "running" ? (j.stopping ? "正在取消" : j.remaining_s ? `预计还要 ${span(wait)}` : j.step ? `生成中 ${j.step}%` : "生成中") :
    j.status === "failed" ? (j.refetch ? "没取到" : "没做成") : j.status === "cancelled" ? "已取消" : !j.video ? "文件不在了" : j.silent ? "没声音" : "";
  const tag = node.querySelector(".mark");
  tag.textContent = mark;
  tag.hidden = !mark;
  const at = board.story.indexOf(c.id), order = node.querySelector(".order");
  if (order.dataset.at !== String(at)) {      // 缩得很小时只留数字，和故事里的编号一样
    order.dataset.at = at;
    order.replaceChildren(el("i", { textContent: "第 " }), String(at + 1), el("i", { textContent: " 段" }));
  }
  order.hidden = at < 0;
}

function buildCard(c, j) {
  const face = el("div", { className: "face" });
  const node = el("div", { className: "card", tabIndex: 0 }, face);
  node.dataset.id = c.id;
  node.setAttribute("role", "option");
  const img = (cls) => el("img", { src: picture(c), alt: "", className: cls, draggable: false });
  if (BoardFlow.special(c)) BoardFlow.face(c, node, face);
  else if (c.type === "image") {
    face.append(img(""));
    node.classList.add("photo");
    node.setAttribute("aria-label", "图片");
    node.title = "点一下选中，拖动可移动，双击放大";
  } else {
    const pale = !j || j.status !== "done";
    face.append(img(pale ? "dim" : ""));
    if (j && active(j)) {
      face.classList.add("lit");
      face.append(img("color"), el("div", { className: "beam" }));
      node.classList.add("making");
      node.style.setProperty("--done", j.step || 0);
    }
    node.append(el("span", { className: "mark", hidden: true }), el("span", { className: "order", hidden: true }),
      el("div", { className: "ruler" }), el("p", { className: "text", textContent: j ? brief(j.prompt) : "这条作品已经不在了" }));
    node.setAttribute("aria-label", `视频：${j ? brief(j.prompt).slice(0, 40) : "已不在"}`);
    if (ready(c)) {
      previewOnHover(node, face, clip(c));
      const at = (done, pace) => { node.style.setProperty("--pace", pace); node.style.setProperty("--done", done); };
      face.addEventListener("timeupdate", ({ target: v }) => {      // 预览放到哪，帧尺就走到哪
        if (v.isConnected && v.duration) at(playedPercent(v), v.currentTime < 0.3 ? "0s" : "250ms");
      }, true);
      node.addEventListener("pointerleave", () => at(0, "0s"));
    }
  }
  node.addEventListener("focus", () => {
    // 只有按 Tab 走过来才跟着选中；关掉弹窗时焦点回到卡片，不该改动选择
    if (tabbing && !chosen.has(c.id)) { chosen = new Set([c.id]); render(); }
  });
  return node;
}

function drawEdges() {
  const svg = $("edges"), ns = "http://www.w3.org/2000/svg";
  const shape = (tag, props, cls) => {
    const node = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(props)) node.setAttribute(k, v);
    if (cls) node.setAttribute("class", cls);
    return node;
  };
  // 图分出视频是实线，从视频里取一帧接着拍是点线
  svg.replaceChildren(...board.cards.filter((c) => c.from && card(c.from)).flatMap((c) => {
    const p = card(c.from), a = boxOf(p), b = boxOf(c);
    const x1 = p.x + a.w, y1 = p.y + (a.h - (p.type === "video" ? TEXT : 0)) / 2;
    const x2 = c.x, y2 = c.y + (b.h - (c.type === "video" ? TEXT : 0)) / 2;
    const bend = Math.max(40, Math.abs(x2 - x1) / 2);
    const on = chosen.has(c.id) || chosen.has(p.id) ? "on" : "";
    return [shape("path", { d: `M${x1} ${y1} C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}` }, `${on}${p.type === "video" ? " cut" : ""}`.trim()),
      shape("circle", { cx: x1, cy: y1, r: 6 }, on), shape("circle", { cx: x2, cy: y2, r: 6 }, on)];
  }));
  BoardFlow.edges(svg, shape);
}

// ---------- 选中后的操作 ----------

function drawDock() {
  const dock = $("dock"), cards = chosenCards();
  const only = cards.length === 1 ? cards[0] : null;
  if (only?.id !== generationCard) generationCard = null;
  const closed = !cards.length;
  dock.hidden = closed || dragging;
  if (closed) {
    dock.dataset.key = "";
    dock.replaceChildren();
    return;
  }
  const key = generationCard + cards.map((c) => `${c.id}${c.type === "video" ? `${jobOf(c)?.status}${jobOf(c)?.refetch || ""}${jobOf(c)?.stopping || ""}${jobOf(c)?.sent || ""}` : ""}${board.story.includes(c.id)}`).join() +
    (only?.type === "image" ? `${state?.tiers.map((t) => t.id).join()}|${channelList().map((c) => c.id + c.name).join()}` : "");
  if (dock.dataset.key !== key) {
    dock.dataset.key = key;
    dock.className = "dock";
    dock.replaceChildren();
    if (!only) dockMany(dock, cards);
    else if (only.type === "text" && generationCard) { BoardFlow.engineFor(only); dockWrite(dock, only); }
    else if (BoardFlow.special(only)) BoardFlow.dock(dock, only);
    else if (only.type === "image") {
      if (generationCard) { BoardFlow.engineFor(only); dockWrite(dock, only); }
      else dockImage(dock, only);
    }
    else dockVideo(dock, only);
  }
  if (only && generationCard) dockEstimate(only);
  placeDock();
}

function dockImage(dock, c) {
  dock.append(button("生成视频", () => choose([c.id], true), "film", "calm key"),
    button("放大看", () => look([c]), "full"), button("加入分镜", () => Shots.attach(c)), el("hr"),
    button("移出画布", () => drop([c]), "x"));
}

function placeDock() {
  const dock = $("dock");
  if (dock.hidden) return;
  const write = dock.classList.contains("write");
  const w = dock.offsetWidth;
  // 视频和多选工具栏仍固定在顶部。
  if (!write) {
    dock.style.maxHeight = "";
    const rail = $("tools").getBoundingClientRect(), from = $("adders").getBoundingClientRect().right + 12, to = rail.left - 12, mid = (innerWidth - w) / 2;
    const [x, y] = to - from >= w ? [Math.min(to - w, Math.max(from, mid)), rail.top] : [mid, rail.bottom + 8];
    dock.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
    return;
  }
  // 生成面板覆盖原图，靠近边缘时只调整面板，不移动或缩放画布。
  const o = room(), b = bounds(chosenCards());
  dock.style.maxHeight = `${Math.floor(o.b - o.t)}px`;
  const h = dock.offsetHeight;
  const cx = (b.l + b.r) / 2 * view.k + view.x;
  const cy = (b.t + b.b) / 2 * view.k + view.y;
  const x = Math.max(o.l, Math.min(cx - w / 2, o.r - w));
  const y = Math.max(o.t, Math.min(cy - h / 2, o.b - h));
  dock.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
}

function refStrip(c) {
  const box = el("div", { className: "ref-mini" });
  const paint = () => {
    const list = cardRefs.get(c.id) || [];
    const add = el("button", { type: "button", className: "quiet", textContent: "＋ 添加素材" });
    add.addEventListener("click", () => $("refs").click());
    box.replaceChildren(...list.map((r, i) => {
      const name = r.kind === "video" ? "视频" : r.kind === "audio" ? "音频" : "图片";
      const img = el("button", { type: "button", title: "移除" + name, ariaLabel: "移除" + name + (i + 1) },
        name === "图片" ? el("img", { src: r.url, alt: name }) : name, el("span", {}, "×"));
      img.addEventListener("click", () => {
        const next = [...(cardRefs.get(c.id) || [])];
        URL.revokeObjectURL(next[i].url);
        next.splice(i, 1);
        cardModes.delete(c.id);
        if (next.length) cardRefs.set(c.id, next);
        else cardRefs.delete(c.id);
        paint();
        dockEstimate(c);
      });
      return img;
    }), add);
  };
  $("refs").onchange = async () => {
    const files = [...$("refs").files];
    $("refs").value = "";
    const next = [...(cardRefs.get(c.id) || [])];
    const bid = board.id;
    const go = $("go");
    if (go) go.disabled = true;
    for (const file of files) {
      const kind = VideoInputs.kind(file);
      if (!kind) { toast("请添加图片、MP4 视频或 MP3、M4A、WAV 音频。"); continue; }
      const n = VideoInputs.counts(!!c.asset, next);
      if (n[kind + "s"] >= (kind === "image" ? 14 : 3)) { toast("素材已达上限。"); break; }
      const url = URL.createObjectURL(file);
      try {
        const blob = kind === "image" ? await slim(file, await loadImage(url), 1536) : file;
        if (next.reduce((s, r) => s + r.blob.size, blob.size) > 30 * 1024 * 1024) {
          URL.revokeObjectURL(url); toast("素材合计不能超过 30 MB。"); break;
        }
        next.push({ url, blob, kind });
      } catch { URL.revokeObjectURL(url); toast("有张参考图打不开。"); }
    }
    if (bid !== board.id || !card(c.id)) {
      next.forEach(r => URL.revokeObjectURL(r.url));
      return;
    }
    cardModes.delete(c.id);
    cardRefs.set(c.id, next);
    paint();
    dockEstimate(c);
  };
  paint();
  return box;
}

function dockWrite(dock, c) {
  dock.classList.add("write");
  const ask = el("textarea", { id: "ask", rows: 3, value: drafts.get(c.id) ?? (c.type === "text" ? c.text : ""),
    placeholder: "想让画面怎么动？比如，风吹起女孩的发丝，镜头慢慢推近，白猫轻轻叫了一声。" });
  ask.setAttribute("aria-label", "想让它怎么动");
  const much = el("p", { className: "tally", hidden: true });
  ask.addEventListener("input", () => {
    for (const batch of batches) if (batch.source === c.id) batch.edited = true;
    drafts.set(c.id, ask.value); tally(ask, much); placeDock();
  });
  tally(ask, much);
  const modes = el("section", { id: "modes", className: "modes" });
  const engines = el("select", { id: "dock-engines", className: "video-select", ariaLabel: "视频模型" });
  const refs = refStrip(c);
  const seg = el("fieldset", { className: "seg" }, el("legend", { className: "sr", textContent: "出几条" }), ...[1, 2, 3].map((n) => {
    const radio = el("input", { type: "radio", name: "copies", checked: n === copies });
    radio.addEventListener("change", () => { copies = n; dockEstimate(c); });
    return el("label", {}, radio, `${n} 条`);
  }));
  const go = button("生成", () => (tally(ask, much) ? generate(c, ask.value.trim(), copies) : ask.focus()), "", "main");
  go.id = "go";
  go.title = "快捷键 Ctrl+Enter";
  const close = el("button", { type: "button", className: "dock-close", ariaLabel: "关闭生成面板", title: "收起（Esc）" }, icon("x"));
  close.addEventListener("click", () => {
    choose([]);
    tabbing = false;
    nodes.get(c.id)?.focus({ preventScroll: true });
  });
  const extras = [button("生成图片", () => BoardFlow.review(c, "image", ask.value), "", "quiet"),
    button("放大 2 倍", () => BoardFlow.upscale(c), "", "quiet"), button("节点设置", () => BoardFlow.settings(c), "", "quiet")];
  extras.push(button("加入分镜", () => Shots.attach(c), "", "quiet"));
  if (c.type === "text") extras.length = 0;
  if (profileCards[c.id]) {
    const profile = profileCards[c.id];
    extras.push(button("带入设定 · " + profile.name, () => {
      const text = [ask.value, profile.name, profile.description].filter(Boolean).join("\n");
      if (text.length > 5000) throw new Error("合并后超过 5000 字。");
      ask.value = text;
      ask.dispatchEvent(new Event("input"));
    }, "", "quiet"));
  }
  if (Creative.available()) extras.push(button("提示词助手", () => Creative.open(ask, {
    source: c.asset ? { asset: c.asset, url: picture(c) } : null, preferred: BoardFlow.value(c, "textModel")
  }), "", "quiet"));
  dock.append(el("div", { className: "setting" }, engines, close),
    ask, much, ...BoardFlow.inputs(c), ...(extras.length ? [el("div", { className: "ct-line" }, ...extras)] : []), refs,
    el("div", { id: "dock-choice", className: "frame-choice", hidden: true }),
    el("div", { className: "film-options" },
      el("select", { id: "dock-ratio", ariaLabel: "画幅比例", hidden: true }),
      el("select", { id: "dock-size", ariaLabel: "分辨率", hidden: true }),
      el("select", { id: "dock-length", ariaLabel: "视频时长" })), modes,
    el("div", { id: "dock-warning", className: "input-warning", hidden: true }),
    el("p", { className: "cost", id: "cost" }), el("div", { className: "row" }, seg, go),
    el("p", { className: "cost" }, "请不要用他人照片做冒充或违法的内容。"),
    el("div", { className: "row foot" }, ...(c.asset ? [button("放大看这张图", () => look([c]), "", "quiet")] : []), button("移出画布", () => drop([c]), "", "quiet")));
}
let copies = 1;             // 一次出几条
const cardModes = new Map(), cardRatios = new Map();
const cardPicks = new Map();    // 卡片上自己选过的模型、时长和清晰度
const keepPick = (c) => cardPicks.set(c.id, { engine, seconds: wantedSecs, size: wantedSize });
const pickFrom = (j) => ({ engine: j.channel, seconds: j.seconds, size: j.resolution });
// 没有首帧定画幅时，沿用项目里的构图比例
const frameRatio = (c, use) => cardRatios.get(c.id) ?? (use === "text" ? BoardFlow.value(c, "ratio") : "");
const cardRefs = new Map(); // 画布上某张图带着的参考图 [{url, blob}]

function dockEstimate(c) {
  if (!state || !$("cost") || generationCard !== c.id) return;
  routeNotice($("offline"), misses > 1);
  const ratio = c.asset ? ratioOf(c) : 16 / 9, refresh = () => { keepPick(c); dockEstimate(c); };
  drawModes(ratio, (id) => { tier = id; refresh(); });
  VideoInputs.modelSelect($("dock-engines"), refresh);
  const model = VideoInputs.current(), n = VideoInputs.counts(!!c.asset, cardRefs.get(c.id) || []);
  const use = VideoInputs.mode(n, cardModes.get(c.id));
  const moved = VideoInputs.params($("dock-length"), $("dock-size"), model, use, refresh);
  const unsupported = model && VideoInputs.problem(model, n, use);
  VideoInputs.toggle($("dock-choice"), n, use, v => { cardModes.set(c.id, v); refresh(); });
  VideoInputs.ratioPicker($("dock-ratio"), model, use, frameRatio(c, use), v => { cardRatios.set(c.id, v); refresh(); });
  const canDraw = use === "text" && c.type === "text" && state.models?.models.some((m) => m.category === "image" && !m.requires_image);
  VideoInputs.suggest($("dock-warning"), unsupported, n, use, m => {
    engine = m.id; enginePicked = true; refresh();
  }, { draw: canDraw && guard(() => BoardFlow.sketch(card(c.id))) });
  $("go").textContent = goText();
  $("go").disabled = unsupported || misses > 1 || !canSubmit() || [...batches].some((b) => b.sending && b.source === c.id);
  if (!validEngine(engine)) {
    $("cost").replaceChildren(el("a", { href: "/my-config", textContent: "前往我的配置，选择出片方式" }));
    return;
  }
  $("cost").textContent = unsupported || misses > 1 ? "" : [generationNote(ratio, copies),
    n.videos && "参考视频可能额外计费", model.inputs?.provisional && use !== "first" && VideoInputs.unsure, moved].filter(Boolean).join(" · ");
  placeDock();
}

function dockVideo(dock, c) {
  const j = jobOf(c);
  if (ready(c)) {
    dock.append(button("加入分镜", () => Shots.attach(c)));
    dock.append(button("接着拍", () => goOn(c, null), "next", "calm key"), button("换个版本", () => another(c), "branch"), storyButton([c]), el("hr"),
      button("放大看", () => look([c]), "full"), el("a", { className: "calm", href: clip(c) + "?download=1", download: j.filename }, icon("down"), "下载"));
  } else if (j?.status === "running") {
    if (j.stopping) dock.append(el("p", { className: "count", textContent: "正在取消，还没发给服务商，不会扣费" }));
    else if (j.sent) dock.append(el("p", { className: "count", textContent: "已经发给服务商，不能取消；离开页面也会继续" }));
    else {
      const quit = button("取消制作", async () => { if (sure(quit, "确定取消？")) { await send(`/api/jobs/${c.job}/cancel`); await poll(); } }, "x");
      dock.append(quit);
    }
  } else if (j?.status === "failed" || j?.status === "cancelled") {
    dock.append(el("p", { className: "why", textContent: j.error || "这条取消了" }));
    if (j.refetch) dock.append(button("重新取片（不另扣费）", () => refetch(c), "down", "calm key"));
    const redo = button("重新生成", () => { if (sure(redo, "会另外计费，确定？")) return retry(c); }, "again");
    dock.append(redo, button("换个版本", () => another(c), "branch"));
  }
  dock.append(button("移出画布", () => drop([c]), "x"));
  if (j && !active(j)) {
    const bin = button("删除视频", async () => {
      if (!sure(bin, "删了找不回来，确定？")) return;
      await Shots.flush();
      await send("/api/jobs/" + c.job + "/delete");
      jobs.delete(c.job);
      await openBoard(board.id, true);      // 画布和故事里的那一格，服务器已经一起拿走
    }, "bin");
    dock.append(bin);
  }
}

function dockMany(dock, cards) {
  dock.append(el("p", { className: "count", textContent: `选中 ${cards.length} 张` }));
  if (cards.length <= 12 && cards.every((c) => !BoardFlow.special(c))) dock.append(button("对比看", () => look(cards), "compare", "calm key"));
  dock.append(button("排成一排", () => change(() => {
    const b = bounds(cards);
    row([...cards].sort((p, q) => p.x - q.x || p.y - q.y), b.l, b.t, 1600);
  }), "row"));
  const clips = cards.filter(ready);
  if (clips.length) dock.append(storyButton(clips));
  dock.append(button("复制", BoardFlow.duplicate), button(cards.every((c) => c.group && c.group === cards[0].group) ? "取消分组" : "编组", BoardFlow.group),
    el("hr"), button("移出画布", () => drop(cards), "x"));
}

function storyButton(cards) {
  const inside = cards.every((c) => board.story.includes(c.id));
  return button(inside ? "移出故事" : "加进故事", () => (inside
    ? change(() => { board.story = board.story.filter((id) => !cards.some((c) => c.id === id)); }) : addToStory(cards)), "film");
}
function addToStory(cards) {
  const extra = [...cards].filter((c) => !board.story.includes(c.id)).sort((p, q) => p.x - q.x || p.y - q.y).map((c) => c.id);
  if (extra.length) change(() => board.story.push(...extra));
}

function drop(cards, undoable = true) {
  const ids = new Set(cards.map((c) => c.id));
  const affected = board.shots.filter((s) => [...s.images, ...s.videos, ...s.inputs].some((id) => ids.has(id)));
  if (undoable && affected.length && !confirm("移出卡片会同时解除 " + affected.length + " 个分镜的引用，保留作品。继续吗？")) return;
  change(() => { board.cards = board.cards.filter((c) => !ids.has(c.id)).map((c) => (ids.has(c.from) ? { ...c, from: null } : c)); }, undoable);
  if (undoable) toast("已移出画布，作品还在，可以撤销。");
}

// ---------- 生成 ----------

function choose(ids, openGeneration = false) {
  chosen = new Set(ids);
  generationCard = openGeneration ? ids[0] : null;
  render();
  if (openGeneration) $("ask")?.focus({ preventScroll: true });
}

async function addVideo(id, from, boardId) {
  // 先拿到任务的尺寸再摆，卡片大小才对
  const got = await get("/api/state?page=1&watch=" + id);
  if (board.id !== boardId || !card(from.id)) return null;
  const j = got.jobs.find((x) => x.id === id);
  if (j) jobs.set(id, j);
  const c = { id: newId(), type: "video", job: id, from: from?.id || null, x: 0, y: 0 };
  change(() => { board.cards.push(c); if (from) placeAfter(c, from); });
  return c;
}

function showCompleted() {
  for (const batch of batches) {
    if (batch.sending) continue;
    const clips = batch.ids.map(card).filter(Boolean);
    if (clips.some((c) => jobOf(c) && active(jobOf(c)))) continue;
    batches.delete(batch);
    const result = clips.find(ready);
    if (!result) continue;
    if (batch.source && !batch.edited && drafts.get(batch.source)?.trim() === batch.prompt) {
      drafts.delete(batch.source);
      if (chosen.size === 1 && chosen.has(batch.source) && $("ask")) {
        $("ask").value = "";
        $("ask").dispatchEvent(new Event("input"));
      }
    }
    if (!Shots.active() && !document.querySelector("dialog[open]")) look([result], true);
  }
}

async function generate(c, prompt, count, prepared = null) {
  if (!prepared && BoardFlow.hasContext(c)) return BoardFlow.review(c, "video", prompt, count);
  if (!prompt) { $("ask").focus(); throw new Error("请写一句想让它怎么动。"); }
  const go = $("go");
  const boardId = board.id;
  const form = new FormData();
  const files = [...(prepared?.files || []).map(blob => ({ kind: "image", blob })), ...(cardRefs.get(c.id) || [])];
  const n = VideoInputs.counts(!!c.asset, files);
  const use = prepared?.mode || VideoInputs.mode(n, cardModes.get(c.id));
  const issue = VideoInputs.problem(VideoInputs.current(), n, use);
  if (issue) throw new Error(issue);
  VideoInputs.fit(VideoInputs.current(), use);
  if (!prepared && !VideoInputs.confirmFit()) return;
  const ratio = VideoInputs.usableRatio(VideoInputs.current(), use, frameRatio(c, use));
  if (c.asset) form.append("from_asset", c.asset);
  else if (n.images) {
    const [first] = files.splice(files.findIndex(r => r.kind === "image"), 1);
    form.append("image", first.blob, "image");
  }
  form.append("prompt", prompt);
  form.append("tier", tier);
  form.append("seconds", secs);
  appendEngine(form);
  appendSize(form);
  VideoInputs.append(form, files, use, ratio);
  const made = [];
  const batch = { source: c.id, prompt: prepared?.draft ?? prompt, ids: [], sending: true };
  batches.add(batch);
  for (let i = 0; i < count; i++) {
    try {
      const { id } = await send("/api/jobs", form);
      // 只收起提交时的面板，保留等待响应期间新打开的面板和草稿。
      if (!i && go === $("go") && !batch.edited) choose([]);
      if (!i) prepared?.accepted();
      const added = await addVideo(id, c, boardId);
      if (!added) {
        batches.delete(batch);
        toast("任务已提交，完成后可从「加作品」中选择。");
        return;
      }
      made.push(added);
    } catch (e) {
      if (!i) { batches.delete(batch); throw e; }
      toast(`只提交了 ${i} 个版本：${e.message}`);
      break;
    }
  }
  batch.ids = made.map((m) => m.id);
  batch.sending = false;
  if (!chosen.size && made.every((m) => card(m.id)) && card(c.id)) reveal(card(c.id), ...made);
  await poll();
}

async function retry(c) {
  const j = jobOf(c), form = new FormData();
  if (!sameModel(j)) {
    await another(c);
    return toast("原来的模型已经变更，请确认模型后再生成。");
  }
  VideoInputs.retry(form, j);
  form.append("prompt", j.prompt);
  form.append("tier", state.tiers.some((t) => t.id === j.tier) ? j.tier : state.tiers[0].id);
  retryOptions(form, j);
  const { id } = await send("/api/jobs", form);
  const fresh = (await get("/api/state?page=1&watch=" + id)).jobs.find((x) => x.id === id);
  jobs.set(id, fresh || { ...j, id, status: "running", step: 0, sent: false, error: null, refetch: false });
  change(() => { card(c.id).job = id; }, false);
  batches.add({ ids: [c.id] });
  await poll();
}

async function refetch(c) {      // 用原任务号再取一次成片，不另外下单
  await send(`/api/jobs/${c.job}/refetch`);
  jobs.set(c.job, { ...jobOf(c), status: "running", step: 0, sent: true, error: null, refetch: false });
  batches.add({ ids: [c.id] });
  $("dock").dataset.key = "";
  await poll();
}

async function assetFrom(c, at) {
  const a = await send("/api/assets/from-job", { job: c.job, at });
  sizes.set(a.id, [a.width, a.height]);
  return { id: newId(), type: "image", asset: a.id, from: null, x: 0, y: 0 };
}

async function goOn(c, at) {
  // 取一帧当下一段的开头；at 为空取最后一帧
  const next = await assetFrom(c, at);
  next.from = c.id;
  cardPicks.set(next.id, pickFrom(jobOf(c)));
  change(() => { board.cards.push(next); placeAfter(next, c); });
  choose([next.id], true);
  reveal(c, next);
  toast("已取出这一帧，写下一段怎么动。");
}

async function another(c) {
  // 回到这条视频用的那张图，带上原来的要求，改几个字再出一版
  let source = card(c.from);
  const j = jobOf(c);
  const blobs = await VideoInputs.restore(j);
  if (j.has_image === false) {
    source = { type: "text", text: j.prompt, id: newId(), x: c.x, y: c.y };
    change(() => { board.cards.push(source); freeSpot(source, c.x - 350, c.y); });
  } else if (source?.type !== "image") {
    const made = await assetFrom(c, "source");
    change(() => {
      board.cards.push(made);
      freeSpot(made, c.x - boxOf(made).w - 90, c.y);
      card(c.id).from = made.id;
    });
    source = made;
  }
  drafts.set(source.id, jobOf(c).prompt);
  for (const r of cardRefs.get(source.id) || []) URL.revokeObjectURL(r.url);
  cardRefs.set(source.id, blobs.map(blob => ({ url: URL.createObjectURL(blob), blob, kind: VideoInputs.kind(blob) })));
  cardModes.set(source.id, j.mode || "");
  cardRatios.set(source.id, j.ratio || "");
  cardPicks.set(source.id, pickFrom(j));
  if (state.tiers.some((t) => t.id === jobOf(c).tier)) tier = jobOf(c).tier;
  $("dock").dataset.key = "";
  choose([source.id], true);
  reveal(source);
}

// ---------- 加图片和作品 ----------

async function addFiles(files, at) {
  const list = [...files].filter((f) => TYPES.includes(f.type));
  if (!list.length) return toast("这种文件用不了，请换成 JPG、PNG 或 WebP 图片。");
  const r = $("space").getBoundingClientRect();
  at = at || toWorld(r.left + r.width / 2, r.top + r.height / 2);
  const made = [], bad = [];
  for (const [i, file] of list.entries()) {
    toast(`正在上传 ${i + 1} / ${list.length}`, true);
    const url = URL.createObjectURL(file);
    try {
      const form = new FormData();
      const img = await loadImage(url).catch(() => { throw new Error("这张图打不开。"); });
      form.append("image", await slim(file, img), "image");
      const a = await send("/api/assets", form);
      sizes.set(a.id, [a.width, a.height]);
      made.push({ id: newId(), type: "image", asset: a.id, from: null, x: 0, y: 0 });
    } catch (e) { bad.push(e.message); }
    URL.revokeObjectURL(url);
  }
  toast(bad.length ? `有 ${bad.length} 张没放进来：${bad[0]}` : "");
  if (!made.length) return;
  change(() => {
    const first = !board.cards.length;
    const s = boxOf(made[0]), wide = Math.min(1400, made.length * 300);
    row(made, at.x - (made.length > 1 ? wide / 2 : s.w / 2), at.y - s.h / 2, wide);
    if (!first) {
      // 整批一起往下挪，直到不压住已有的卡片
      const others = board.cards.map((o) => ({ x: o.x, y: o.y, ...boxOf(o) }));
      for (let i = 0; i < 400; i++) {
        const b = bounds(made), hit = others.find((o) => hits({ x: b.l, y: b.t, w: b.r - b.l, h: b.b - b.t }, o, 16));
        if (!hit) break;
        const down = hit.y + hit.h + 28 - b.t;
        made.forEach((c) => { c.y += down; });
      }
    }
    board.cards.push(...made);
  });
  choose(made.map((c) => c.id));
  if (board.cards.length === made.length) fitAll(); else reveal(...made);
}

let worksData = null, worksQuery = "", worksTicket = 0;

async function loadWorks(page = worksData?.page || 1) {
  const ticket = ++worksTicket;
  const data = await get(`/api/works?page=${page}&q=${encodeURIComponent(worksQuery)}`);
  if (ticket !== worksTicket) return;
  worksData = data;
  drawWorks();
}

function drawWorks() {
  if ($("works").hidden || !worksData) return;
  const used = new Set(board.cards.map((c) => c.job));
  const { jobs: list, page, pages, total } = worksData;
  const key = `${page}/${pages}/${total}/` + list.map((j) => `${j.id}${used.has(j.id)}`).join();
  if ($("works-list").dataset.key === key) return;
  $("works-list").dataset.key = key;
  $("works-pages").hidden = pages < 2;
  $("works-page").textContent = `${page} / ${pages}`;
  $("works-prev").disabled = page <= 1;
  $("works-next").disabled = page >= pages;
  $("works-list").replaceChildren(...(list.length ? list.map((j) => {
    const there = used.has(j.id);
    const node = el("button", { type: "button", title: there ? "已经在画布里了" : j.prompt, disabled: there },
      el("img", { src: media(j, "frame"), alt: j.prompt.slice(0, 60) }), ...(there ? [el("span", { textContent: "已在画布" })] : []));
    node.style.setProperty("--ratio", j.width / j.height);
    node.addEventListener("click", () => {
      toggleWorks(false);
      jobs.set(j.id, j);
      const r = $("space").getBoundingClientRect(), at = toWorld(r.left + r.width / 2, r.top + r.height / 3);
      const c = { id: newId(), type: "video", job: j.id, from: null, x: 0, y: 0 };
      change(() => { board.cards.push(c); freeSpot(c, at.x - boxOf(c).w / 2, at.y); });
      reveal(c);
      const added = nodes.get(c.id);
      added.classList.add("just-added");
      setTimeout(() => added.classList.remove("just-added"), 1400);
    });
    return node;
  }) : [el("p", { textContent: worksQuery ? "没有找到带这些字的视频。" : "还没有做好的视频。" })]));
}

// ---------- 手机上只读查看 ----------

const narrowView = matchMedia("(max-width: 899px)");
let smallKey = "", smallBoards = null;

async function drawSmall() {
  if (!narrowView.matches || !board) return;
  const clips = (board.story.length ? board.story.map(card) : board.cards).filter(ready);
  const key = [board.id, board.name, film?.id, film?.status, ...clips.map((c) => c.id)].join();
  if (key === smallKey) return;
  smallKey = key;
  smallBoards ??= (await get("/api/boards")).boards;
  const pick = el("select", { ariaLabel: "换一张画布" }, ...smallBoards.map((b) => el("option", { value: b.id, textContent: b.name })));
  pick.value = board.id;
  pick.onchange = guard(() => openBoard(pick.value));
  const thumbs = el("div", { className: "small-clips" }, ...clips.map((c) => {
    const caption = brief(jobOf(c).prompt) || "视频作品";
    const node = el("button", { type: "button", ariaLabel: "看：" + caption.slice(0, 40) },
      el("span", { textContent: caption }), icon("play"), el("img", { src: picture(c), alt: "" }));
    node.onclick = () => look([c]);
    return node;
  }));
  const acts = el("div", { className: "small-acts" });
  if (clips.length > 1) acts.append(button("连起来看", () => watchStory(clips), "play"));
  if (film?.status === "done") acts.append(el("a", { className: "calm", href: `/api/films/${film.id}/video?download=1`, download: film.name }, icon("down"), "下载成片"));
  $("small-boards").replaceChildren(pick, clips.length ? thumbs : el("p", { textContent: "这张画布里还没有做好的视频。" }), acts);
}
narrowView.addEventListener("change", () => { smallKey = ""; if (board) drawSmall(); });

// ---------- 故事 ----------

let filmSeen = "", told = 0;
function lengthOf(c) {
  const job = jobOf(c);
  if (validDuration(job?.actual_seconds)) return job.actual_seconds;
  return !ready(c) ? job?.seconds : null;
}

function startOf(lengths, i) {
  let total = 0;
  for (let n = 0; n < i; n++) {
    if (!validDuration(lengths[n])) return "--";
    total += lengths[n];
  }
  return i ? clipTime(total) : "0";
}
function drawStory() {
  const clips = board.story.map(card), reel = $("reel"), acts = $("story-acts"), long = clips.map(lengthOf);
  const waiting = clips.filter((c) => !ready(c)).length, blank = !board.cards.length;
  const same = film && film.jobs.join() === clips.map((c) => c.job).join();
  $("story-note").textContent = blank ? "每段时长由所选视频模型决定。单段也可以导出。" :
    !clips.length ? "把视频拖到这里，或选中后点「加进故事」，再连成一条。" :
    film?.status === "running" ? `正在拼第 ${Math.min(film.done + 1, film.jobs.length)} 段，共 ${film.jobs.length} 段` :
    same && film.status === "failed" ? film.error :
    waiting ? `共 ${clips.length} 段，其中 ${waiting} 段还没做好` :
    `共 ${clips.length} 段，${long.every(validDuration) ? "约 " + startOf(long, long.length) : "时长待获取"}` + (film?.status === "done" && !same ? "，改动后还没重新导出" : "");
  const key = clips.map((c, i) => `${c.id}${ready(c)}/${long[i]}`).join() + film?.id + film?.status + same + blank + Shots.exporting();
  if (reel.dataset.key !== key) {
    const focus = document.activeElement?.closest?.("#reel li[data-id]") && [document.activeElement.closest("li").dataset.id, document.activeElement.dataset.do];
    reel.dataset.key = key;
    const start = (i) => el("time", { textContent: clips.length ? startOf(long, i) : "" });
    reel.replaceChildren(...clips.map((c, i) => reelItem(c, i, start(i))), ...spare(clips.length, start));
    if (focus) reel.querySelector(`li[data-id="${focus[0]}"] [data-do="${focus[1]}"]`)?.focus();
    if (clips.length > told) reel.scrollLeft = reel.scrollWidth;      // 新加的一段在最后，让它露出来
    told = clips.length;
    acts.replaceChildren();
    if (clips.length) acts.append(button("连起来看", () => watchStory(clips.filter(ready)), "play"));
    if (clips.length) {
      if (same && film.status === "done") {
        acts.append(el("a", { className: "main", href: `/api/films/${film.id}/video?download=1`, download: film.name }, icon("down"), "下载成片"));
      } else {
        const go = button(film?.status === "running" ? "正在导出" : "导出成一条", async () => { await Shots.flush(); await send("/api/boards/" + board.id + "/film?rev=" + board.rev); await poll(); }, "", "main");
        go.disabled = waiting > 0 || film?.status === "running" || Shots.exporting();
        acts.append(go);
      }
    }
  }
  reel.querySelectorAll("li[data-id]").forEach((li, i) => {
    li.classList.toggle("on", chosen.has(li.dataset.id));
    li.querySelector(".ruler").style.setProperty("--done", film?.status === "running" && i < film.done ? 100 : 0);      // 导出时拼好一段，尺子就走过一段
  });
  if (film?.status === "done" && filmSeen === `${film.id}running`) toast("成片导出好了，可以下载。");
  filmSeen = film ? film.id + film.status : "";
}

const ruler = () => el("div", { className: "ruler" });
function spare(n, start) {     // 后面空着的位置：看得出还能接，也能把一段拖到最后
  return Array.from({ length: n ? 1 : 4 }, (_, i) => {
    const item = el("li", { className: i ? "empty faint" : "empty" }, start(n + i), ruler(), el("div", { className: "shot" }, i ? "" : n ? "接第 " + (n + 1) + " 段" : "拖到这里"));
    if (n) takeDrop(item, (id) => { board.story = [...board.story.filter((x) => x !== id), id]; });
    return item;
  });
}
function takeDrop(item, place, self) {
  item.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("text/x-clip")) { e.preventDefault(); item.classList.add("before"); } });
  item.addEventListener("dragleave", () => item.classList.remove("before"));
  item.addEventListener("drop", (e) => {
    const id = e.dataTransfer.getData("text/x-clip");
    item.classList.remove("before");
    if (!id || id === self) return;
    e.preventDefault();
    e.stopPropagation();
    change(() => place(id));
  });
}

function reelItem(c, i, start) {
  const move = (step) => change(() => {
    const to = i + step;
    if (to < 0 || to >= board.story.length) return;
    [board.story[i], board.story[to]] = [board.story[to], board.story[i]];
  });
  const small = (name, label, what, action) => {
    const b = el("button", { type: "button", title: label }, icon(name));
    b.setAttribute("aria-label", `${label}，第 ${i + 1} 段`);
    b.dataset.do = what;
    b.addEventListener("click", (e) => { e.stopPropagation(); action(); });
    return b;
  };
  // 每段一样宽；竖的画面窄，就像胶片一样多铺几格
  const frames = Array.from({ length: Math.max(1, Math.round(16 / 9 / ratioOf(c))) }, () => el("img", { src: picture(c), alt: "", draggable: false }));
  const item = el("li", { draggable: true, title: jobOf(c)?.prompt || "", className: ready(c) ? "" : "wait" }, start, ruler(), el("div", { className: "shot" }, ...frames, el("b", { textContent: i + 1 }), el("div", {}, small("left", "往前移", "prev", () => move(-1)), small("right", "往后移", "next", () => move(1)),
      small("x", "移出故事", "out", () => change(() => board.story.splice(i, 1))))));
  item.dataset.id = c.id;
  item.addEventListener("click", () => { choose([c.id]); reveal(c); });
  item.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/x-clip", c.id); e.dataTransfer.effectAllowed = "move"; item.classList.add("held"); });
  item.addEventListener("dragend", () => item.classList.remove("held"));
  takeDrop(item, (id) => { const rest = board.story.filter((x) => x !== id); rest.splice(rest.indexOf(c.id), 0, id); board.story = rest; }, c.id);
  return item;
}

// ---------- 放大、对比、连播 ----------

function openViewer(title, figures, cols, bar) {
  $("viewer-title").textContent = title;
  $("viewer-grid").style.setProperty("--cols", cols);
  $("viewer-grid").replaceChildren(...figures);
  $("viewer-bar").replaceChildren(...bar);
  if (!$("viewer").open) $("viewer").showModal();
}
function figure(c, props) {      // props.plain 是一起放的画面，否则是带进度条的播放器
  const box = c.type === "image" ? el("div", {}, el("img", { src: picture(c, true), alt: "图片" })) :
    props.plain ? el("div", {}, el("video", { src: clip(c), poster: picture(c), playsInline: true, loop: true, muted: true, preload: "auto" })) :
      player(clip(c), picture(c), { silent: jobOf(c).silent, ...props });
  box.classList.add("fit");
  box.style.setProperty("--ratio", ratioOf(c));
  const name = c.type === "image" ? "图片" : jobOf(c).prompt;
  return el("figure", {}, el("div", { className: "pane" }, box), el("figcaption", { textContent: brief(name), title: name }));
}

function look(cards, wait = false) {
  cards = cards.filter((c) => c.type === "image" || ready(c));
  if (!cards.length) throw new Error("选中的视频还没做好。");
  if (cards.length === 1) {
    const c = cards[0], fig = figure(c, { wait });
    const v = fig.querySelector("video");
    return openViewer(v ? "放大看" : "原图", [fig], 1, v && !narrowView.matches ? [el("p", { textContent: "暂停在喜欢的画面，可以从那一帧接着拍。" }),
      button("从这一帧接着拍", async () => { v.pause(); await goOn(c, v.currentTime); $("viewer").close(); $("ask")?.focus(); }, "next", "main")] : []);
  }
  const figs = cards.map((c) => figure(c, { plain: true }));
  const clips = figs.map((f) => f.querySelector("video")).filter(Boolean);
  const hear = (fig) => figs.forEach((f) => {
    const v = f.querySelector("video");
    if (v) v.muted = f !== fig;
    f.classList.toggle("heard", f === fig && !!v);
  });
  figs.filter((f) => f.querySelector("video")).forEach((f) => f.classList.add("pickable"));
  figs.forEach((f) => f.addEventListener("click", () => hear(f.classList.contains("heard") ? null : f)));
  const play = () => clips.forEach((v) => v.play().catch(() => {}));
  const bar = [el("p", { textContent: clips.length ? "同时播放。点其中一个，听它的声音。" : "" })];
  if (clips.length) {
    const stop = button("暂停", () => {
      const on = clips.some((v) => !v.paused);
      if (on) clips.forEach((v) => v.pause()); else play();
      stop.replaceChildren(icon(on ? "play" : "pause"), on ? "播放" : "暂停");
    }, "pause");
    bar.push(stop, button("从头放", () => { clips.forEach((v) => { v.currentTime = 0; }); play(); stop.replaceChildren(icon("pause"), "暂停"); }, "again"));
  }
  // 选能让每个画面最大的列数
  const shape = cards.map(ratioOf).sort((a, b) => a - b)[Math.floor(cards.length / 2)];
  const W = innerWidth - 56, H = innerHeight - 160;
  const fits = (n) => { const w = W / n, h = H / Math.ceil(cards.length / n) - 34; return Math.min(w, h * shape); };
  const cols = cards.map((_, i) => i + 1).reduce((a, b) => (fits(b) > fits(a) + 1 ? b : a));
  openViewer(`对比 ${cards.length} 张`, figs, cols, bar);
  play();
}

function watchStory(cards, title = "自由故事条 · 连播") {
  if (!cards.length) throw new Error("故事里的片段还没做好。");
  // 片段多时不一次全下载，只备好正在放的和下一段
  const figs = cards.map((c) => figure(c, { once: true, wait: true, preload: "none" }));
  const note = el("p");
  const long = cards.map(lengthOf);
  const steps = figs.map((f, i) => {
    const step = el("button", { type: "button", title: `从第 ${i + 1} 段放起` }, ruler(), startOf(long, i));
    step.addEventListener("click", () => show(i));
    f.querySelector("video").addEventListener("timeupdate", ({ target: v }) => { if (!f.classList.contains("off")) step.firstChild.style.setProperty("--done", playedPercent(v)); });
    return step;
  });
  const show = (n) => {
    steps.forEach((s, i) => { s.setAttribute("aria-current", i === n); s.firstChild.style.setProperty("--done", i < n ? 100 : 0); });
    figs.forEach((f, i) => { f.classList.toggle("off", i !== n); if (i !== n) f.querySelector("video").pause(); });
    const v = figs[n].querySelector("video");
    const after = figs[n + 1]?.querySelector("video");
    v.preload = "auto";
    if (after) after.preload = "auto";
    v.currentTime = 0;
    v.muted = !loud;
    v.play().catch(() => {});
    note.textContent = `第 ${n + 1} 段，共 ${figs.length} 段`;
  };
  figs.forEach((f, i) => f.querySelector("video").addEventListener("ended", () => { if (i + 1 < figs.length) show(i + 1); }));
  openViewer(title, figs, 1, [el("div", { className: "run" }, ...steps), note, button("从头放", () => show(0), "again")]);
  show(0);
}
$("viewer-close").addEventListener("click", () => $("viewer").close());
$("viewer").addEventListener("close", () => { if (!$("viewer").open) $("viewer-grid").replaceChildren(); });

// ---------- 鼠标和触摸 ----------

const space = $("space");
const fingers = new Map();
let dragging = false;
let act = null;             // 当前手势：{kind: "pan" | "cards" | "lasso" | "pinch", ...}
let tabbing = false;
let held = false;           // 按住空格时拖动只移动视野

space.addEventListener("contextmenu", (e) => {
  const node = e.target.closest(".card.photo");
  if (!node || e.target.closest(".flow-port, .flow-group") || Shots.active()) return;
  e.preventDefault();
  if (!act) choose([node.dataset.id], true);
});

space.addEventListener("pointerdown", (e) => {
  if (e.target.closest(".adders, .tools, .dock, .works-box, .start button, .flow-port, .flow-group")) return;
  if (e.button === 2) return;
  if (generationCard) {
    generationCard = null;
    drawDock();
  }
  fingers.set(e.pointerId, e);
  space.setPointerCapture(e.pointerId);
  if (fingers.size === 2) {
    const [a, b] = [...fingers.values()];
    if (act?.kind === "cards" && act.moved) endCards(e, true);
    act = { kind: "pinch", gap: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY), k: view.k };
    return;
  }
  const node = e.target.closest(".card"), start = { px: e.clientX, py: e.clientY };
  if (e.button === 1 || held) { e.preventDefault(); act = { kind: "pan", ...start, x: view.x, y: view.y }; }
  else if (node) {
    const id = node.dataset.id, many = e.shiftKey || e.ctrlKey || e.metaKey;
    const was = chosen.has(id);
    if (many) was ? chosen.delete(id) : chosen.add(id);
    else if (!was) chosen = new Set([id]);
    act = { kind: "cards", ...start, id, single: was && !many, from: new Map(chosenCards().map((c) => [c.id, [c.x, c.y]])), moved: false };
    render();
    node.focus({ preventScroll: true });
  } else if (e.shiftKey) act = { kind: "lasso", ...start, keep: new Set(chosen) };
  else act = { kind: "pan", ...start, x: view.x, y: view.y, blank: true };
  space.classList.toggle("pan", act.kind === "pan");
});

space.addEventListener("pointermove", (e) => {
  if (!fingers.has(e.pointerId) || !act) return;
  fingers.set(e.pointerId, e);
  const dx = e.clientX - act.px, dy = e.clientY - act.py;
  if (act.kind === "pinch") {
    if (fingers.size < 2) return;
    const [a, b] = [...fingers.values()];
    zoomAt((a.clientX + b.clientX) / 2, (a.clientY + b.clientY) / 2, act.k * Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) / act.gap);
  } else if (act.kind === "pan") {
    if (Math.hypot(dx, dy) > 3) act.moved = true;
    view.x = act.x + dx; view.y = act.y + dy;
    applyView();
  } else if (act.kind === "cards") {
    if (!act.moved && Math.hypot(dx, dy) < 5) return;
    if (!act.moved) { act.moved = dragging = true; act.before = BoardFlow.snapshot(); }
    for (const [id, [x, y]] of act.from) { const c = card(id); if (c) { c.x = x + dx / view.k; c.y = y + dy / view.k; drawCard(c); } }
    drawEdges();
    $("dock").hidden = true;
    $("story").classList.toggle("over", overStory(e) && chosenCards().some((c) => c.type === "video"));
  } else if (act.kind === "lasso") {
    const r = space.getBoundingClientRect(), box = $("lasso");
    const [l, t] = [Math.min(e.clientX, act.px), Math.min(e.clientY, act.py)];
    box.hidden = false;
    box.style.left = `${l - r.left}px`; box.style.top = `${t - r.top}px`;
    box.style.width = `${Math.abs(dx)}px`; box.style.height = `${Math.abs(dy)}px`;
    const a = toWorld(l, t), area = { x: a.x, y: a.y, w: Math.abs(dx) / view.k, h: Math.abs(dy) / view.k };
    chosen = new Set([...act.keep, ...board.cards.filter((c) => hits({ x: c.x, y: c.y, ...boxOf(c) }, area, 0)).map((c) => c.id)]);
    board.cards.forEach(drawCard);
  }
});

function overStory(e) {
  const r = $("story").getBoundingClientRect();
  return e.clientY >= r.top && e.clientX >= r.left && e.clientX <= r.right;
}

function endCards(e, cancelled) {
  const { from, before } = act;
  dragging = false;
  $("story").classList.remove("over");
  const back = () => { for (const [id, [x, y]] of from) { const c = card(id); if (c) { c.x = x; c.y = y; } } };
  if (cancelled) { back(); return render(); }
  if (overStory(e)) {
    // 拖到故事条上：加进故事，卡片回原位
    back();
    const clips = chosenCards().filter((c) => c.type === "video");
    if (clips.length) addToStory(clips);
    return render();
  }
  past.push(before);
  change(() => {}, false);
}

function release(e) {
  if (!fingers.delete(e.pointerId)) return;
  space.classList.remove("pan");
  const done = act;
  if (done?.kind === "pinch") { if (!fingers.size) act = null; return; }
  if (!done) return;
  if (done.kind === "cards" && done.moved) endCards(e, e.type === "pointercancel");
  else if (done.kind === "cards" && done.single && chosen.size > 1) choose([done.id]);
  else if (done.kind === "lasso") { $("lasso").hidden = true; render(); }
  else if (done.kind === "pan" && done.blank && !done.moved && chosen.size) choose([]);
  act = null;
}
space.addEventListener("pointerup", release);
space.addEventListener("pointercancel", release);

space.addEventListener("dblclick", guard((e) => {
  const at = document.elementsFromPoint(e.clientX, e.clientY).find((n) => n.closest?.(".card"))?.closest(".card");
  if (e.target.closest(".dock, .tools, .adders, .works-box, .flow-port, button")) return;
  if (!at) BoardFlow.menu(toWorld(e.clientX, e.clientY));
  else if (BoardFlow.special(card(at.dataset.id))) choose([at.dataset.id]);
  else look([card(at.dataset.id)]);
}));
space.addEventListener("wheel", (e) => {
  if (e.target.closest(".dock, .works-box, .sheet")) return;
  e.preventDefault();
  zoomAt(e.clientX, e.clientY, view.k * Math.exp(-Math.max(-100, Math.min(100, e.deltaY)) * (e.ctrlKey ? 0.01 : 0.0018)));
}, { passive: false });

const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); space.classList.add("over"); } });
addEventListener("dragleave", (e) => { if (!e.relatedTarget) space.classList.remove("over"); });
addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  space.classList.remove("over");
  if (board && !Shots.active() && !document.querySelector("dialog[open]")) guard(addFiles)(e.dataTransfer.files, toWorld(e.clientX, e.clientY));
});
addEventListener("paste", (e) => {
  const files = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
  if (files.length && board && !Shots.active() && !document.querySelector("dialog[open]")) { e.preventDefault(); guard(addFiles)(files); }
});

// ---------- 键盘 ----------

addEventListener("keydown", (e) => { tabbing = e.key === "Tab"; }, true);
addEventListener("pointerdown", (e) => {
  tabbing = false;
  if (!$("works").hidden && !e.target.closest("#works, #open-works, #start-works")) toggleWorks(false);
  for (const id of ["menu", "keys"]) if (!$(id).contains(e.target)) $(id).open = false;      // 点别处就收起
}, true);
addEventListener("keydown", (e) => {
  if (!board || Shots.active() || document.querySelector("dialog[open]")) return;
  const at = document.activeElement, typing = at.matches?.("input, textarea, select");
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); return $("go")?.click(); }
  if (e.key === "Escape") {
    if (!$("works").hidden) return toggleWorks(false);
    $("menu").open = $("keys").open = false;
    if (typing) at.blur();
    return choose([]);
  }
  if (typing) return;
  if (e.ctrlKey || e.metaKey) {
    if (e.key.toLowerCase() === "d" && chosen.size) { e.preventDefault(); return BoardFlow.duplicate(); }
    if (e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? redo() : undo(); }
    if (e.key.toLowerCase() === "y") { e.preventDefault(); redo(); }
    if (e.key.toLowerCase() === "a") { e.preventDefault(); choose(board.cards.map((c) => c.id)); }
    return;
  }
  const free = at === document.body || at.closest(".space") && !at.matches("button, a");
  if (e.key === " " && free) { e.preventDefault(); held = true; return; }
  if (e.key.toLowerCase() === "f") return fitAll();
  if (!free || !chosen.size) return;
  if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); return drop(chosenCards()); }
  if (e.key === "Enter") { e.preventDefault(); if (chosen.size === 1 && BoardFlow.special(chosenCards()[0])) return $("flow-text")?.focus(); return guard(look)(chosenCards()); }
  const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
  if (step) {
    e.preventDefault();
    const far = e.shiftKey ? 80 : 16;
    change(() => chosenCards().forEach((c) => { c.x += step[0] * far; c.y += step[1] * far; }), !e.repeat);
  }
});
addEventListener("keyup", (e) => { if (e.key === " ") held = false; });

// ---------- 工具条和画布切换 ----------

$("open-library").onclick = guard(async () => {
  if (!board) return;
  await save();
  if (dirty || saving) throw new Error("请等待画布保存后再试。");
  const id = board.id;
  Materials.open({ board: { id, node: BoardFlow.profile, reload: async () => {
    if (id !== board.id) return;
    await openBoard(id, true);
    fitAll();
  } } });
});
function toggleWorks(open) {
  $("works").hidden = !open;
  $("open-works").setAttribute("aria-expanded", open);
  $("works-list").dataset.key = "";
  if (open) { chosen.clear(); render(); guard(loadWorks)(1); }
}
let worksTimer = 0;
$("works-search").addEventListener("input", () => {
  clearTimeout(worksTimer);
  worksTimer = setTimeout(() => { worksQuery = $("works-search").value.trim(); guard(loadWorks)(1); }, 300);
});
$("works-prev").addEventListener("click", () => guard(loadWorks)(worksData.page - 1));
$("works-next").addEventListener("click", () => guard(loadWorks)(worksData.page + 1));
$("works-close").addEventListener("click", () => { toggleWorks(false); $("open-works").focus(); });
$("start-works").addEventListener("click", () => toggleWorks($("works").hidden));
$("zoom-in").addEventListener("click", () => zoomBy(1.25));
$("zoom-out").addEventListener("click", () => zoomBy(0.8));
$("zoom").addEventListener("click", () => zoomBy(0));
$("reel").addEventListener("wheel", (e) => {      // 段数多了，滚轮就能左右翻
  if (!e.deltaX && $("reel").scrollWidth > $("reel").clientWidth) { e.preventDefault(); $("reel").scrollLeft += e.deltaY; }
}, { passive: false });
$("add").addEventListener("click", () => $("file").click());
$("start-add").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", async () => { const files = [...$("file").files]; $("file").value = ""; await guard(addFiles)(files); });
$("open-works").addEventListener("click", () => toggleWorks($("works").hidden));
$("tidy").addEventListener("click", () => { change(tidy); fitAll(); });
$("fit").addEventListener("click", () => fitAll());
$("undo").addEventListener("click", undo);
$("redo").addEventListener("click", redo);

$("menu").addEventListener("toggle", guard(async () => {
  if (!$("menu").open) return;
  $("board-switch").hidden = true;
  $("rename").value = board.name;
  await save();
  const { boards } = await get("/api/boards");
  const others = boards.filter(b => b.id !== board.id);
  $("board-switch").hidden = !others.length;
  $("board-list").replaceChildren(...others.map((b) => {
    const node = button("", async () => { await Shots.flush(); await openBoard(b.id); $("menu").open = false; }, "", "");
    node.append(el("span", { textContent: b.name }), el("span", { textContent: `${b.count} 张卡片` }));
    return node;
  }));
}));
async function createBoard(boards) {
  if (!boards) boards = (await get("/api/boards")).boards;
  let n = boards.length + 1;
  while (boards.some((b) => b.name === `画布 ${n}`)) n++;
  return (await send("/api/boards", { name: `画布 ${n}` })).id;
}
$("board-new").addEventListener("click", guard(async () => { await Shots.flush(); await openBoard(await createBoard()); $("menu").open = false; }));
$("rename").addEventListener("change", () => {
  const name = $("rename").value.trim();
  if (name && name !== board.name) change(() => { board.name = name; }, false);
});
$("rename").addEventListener("keydown", (e) => { if (e.key === "Enter") { $("rename").blur(); $("menu").open = false; } });
$("board-delete").addEventListener("click", guard(async () => {
  await Shots.flush();
  if (!confirm(`删掉「${board.name}」？分镜、卡片布局和故事顺序都会删除。图片和视频作品仍然保留。`)) return;
  clearTimeout(saveTimer);
  dirty = false;
  await send(`/api/boards/${board.id}/delete`);
  await Drafts.remove(backupName(board.id));
  smallBoards = null;
  $("menu").open = false;
  await firstBoard();
}));

async function firstBoard(wanted) {
  if ("first_board" in state) {
    const full = state.first_board;
    delete state.first_board;
    if (!full) return openBoard(await createBoard([]));
    if (!wanted || wanted === full.id) return openBoard(full.id, false, full);
  }
  const { boards } = await get("/api/boards");
  await openBoard(boards.find((b) => b.id === wanted)?.id || boards[0]?.id || await createBoard(boards));
}

$("logout").addEventListener("click", guard(async () => { await Shots.flush(); await signOut(); }));
addEventListener("resize", placeDock);
matchMedia("(min-width: 900px)").addEventListener("change", (e) => { if (e.matches && board) fitAll(); });      // 窄屏时画布是藏着的，露出来要重新量
// 页面离开和隐藏可能连续触发，交给同一套版本检查，避免重复保存。
document.addEventListener("visibilitychange", () => { if (document.hidden) { if (dirty) save(true); } else poll(); });
addEventListener("pagehide", () => { if (dirty && state) save(true); });
addEventListener("beforeunload", (e) => {       // 关页时的发送救不回来的情况才问一句
  if (!board || (!dirty && !saving)) return;
  if (!saveFailed && new Blob([JSON.stringify(boardBody())]).size < 60000) return;
  e.preventDefault();
  e.returnValue = "";
});
setInterval(() => { if (board && !document.hidden) BoardFlow.tick(); }, 1000);
setInterval(() => { if (board && !document.hidden && !dragging) board.cards.filter((c) => c.type === "video" && jobOf(c)?.status === "running").forEach(drawCard); }, 1000);

(async function start() {
  await poll();
  try {
    if (!state) throw new Error();
    await firstBoard(location.hash.slice(1));
  } catch { toast("连不上服务，正在重试。", true); return setTimeout(start, 3000); }
  if ($("toast").textContent === "连不上服务，正在重试。") toast("");
})();
