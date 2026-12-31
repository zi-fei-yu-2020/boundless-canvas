"use strict";
// 创作页。公共函数在 common.js。桌面创作台在作品右侧，窄屏优先显示创作表单。
let picked = null;          // {url, ratio, file} 或 {url, ratio, from}
let refs = [];              // 参考图 [{url, blob}]，顺序就是编号
let frameChoice = "", videoRatio = "", reading = 0;
const inputCounts = () => VideoInputs.counts(!!picked, refs);
const inputMode = () => VideoInputs.mode(inputCounts(), frameChoice);
let opened = "";            // 大图里正在看哪条
let wanted = decodeURIComponent(location.hash.slice(1));    // 地址里带来的作品编号，第一次拿到数据后处理
let misses = 0;
let busy = false;
let timer = 0;
let watching = "";          // 上次还在做的那条，用来在标签页标题上提示结果
let query = "";             // 作品搜索词
let lastReply = "";         // 上一次收到的内容，没变就不重画
let doing = null;           // 上次还没做完的编号，用来认出刚做好的
const fresh = new Set();    // 这次打开网页后做好、还没点开看过的
const submitted = new Set();   // 只跟踪当前页面提交的任务，避免打开历史作品或其他窗口的任务
let draftVersion = 0;
let lastOrder = null;       // 上一次提交的内容，用来拦手滑的重复提交

const IDEAS = [
  ["转头看镜头", "慢慢转过头看向镜头，镜头轻轻推近，能听到窗外的雨声。"],
  ["起风了", "一阵风吹过来，头发和衣角轻轻飘动，镜头慢慢环绕，能听到风声。"],
  ["镜头拉远", "主体保持不动，镜头缓缓拉远，露出周围的环境，能听到远处的鸟叫。"],
  ["商品转一圈", "产品在桌面上缓缓转动，一束光从左边扫过，背景安静，只有轻柔的音乐。"],
];

const PARTS = [
  ["动作", "谁在动，怎么动", ["慢慢转过头，露出微笑", "头发和衣角被风轻轻吹起", "水面泛起波纹，倒影晃动", "抬起手，朝镜头挥一挥"]],
  ["镜头", "画面怎么移动", ["镜头轻轻推近", "镜头缓缓拉远，露出周围", "镜头慢慢环绕一圈", "镜头固定不动"]],
  ["声音", "想听到什么", ["能听到窗外的雨声", "能听到风声和远处的鸟叫", "轻柔的钢琴声", "热闹的街道声，没有人说话"]],
];

const narrow = () => matchMedia("(max-width: 960px)").matches;
const glide = (node) => node.scrollIntoView({ block: "start", behavior: calmly() ? "auto" : "smooth" });

function say(text) {
  $("problem").textContent = text || "";
  $("problem").hidden = !text;
  $("rule").hidden = !!text;
  if (text && narrow()) $("problem").scrollIntoView({ block: "center" });
}

// ---------- 轮询 ----------

let requestId = 0;
async function poll({ page = state?.gallery.page || 1, focus = opened || wanted, preview, flip = false } = {}) {
  const request = ++requestId;
  clearTimeout(timer);
  $("works").ariaBusy = String(flip);
  try {
    let next = initialState();
    if (!next || (focus && !next.jobs.some((j) => j.id === focus))) {
      const params = new URLSearchParams({ page });
      if (focus) params.set("focus", focus);
      if (query) params.set("q", query);
      if (submitted.size) params.set("watch", [...submitted].join());
      const reply = await fetch("/api/state?" + params, { signal: AbortSignal.timeout(15000) });
      if (reply.status === 401) return location.replace("/login");
      if (!reply.ok) throw new Error(reply.status);
      next = await reply.json();
      // 翻页时保留原来的卡片，给新封面一点解码时间，慢网时不一直等图。
      if (flip && request === requestId) {
        const covers = next.gallery.ids.map((id) => {
          const img = new Image();
          img.src = media({ id }, "frame");
          return img.decode();
        });
        await Promise.race([Promise.allSettled(covers), new Promise((resolve) => setTimeout(resolve, 220))]);
      }
    }
    if (request !== requestId) return;
    if (state && next.me.name !== state.me.name) return location.reload();
    state = next;
    stateAt = performance.now();
    misses = 0;
    $("page-error").hidden = true;
    if (preview && next.gallery.ids.includes(focus) && preview.from === opened) {
      opened = focus;
      fresh.delete(focus);
      if (!$("view").open) $("view").showModal();
      $("view").focus();
    }
    syncAddress();
  } catch {
    if (request !== requestId) return;
    misses++;
    if (flip) $("page-error").hidden = false;
  }
  $("works").ariaBusy = "false";
  const reply = misses ? "" : JSON.stringify(state);
  if (reply && reply === lastReply && !preview && !flip && !wanted) return schedule();
  lastReply = reply;
  render(preview?.wait);
  if (flip && !misses && !$("works").hidden && $("works").getBoundingClientRect().top < 0) {
    $("works").scrollIntoView({ block: "start" });
  }
  if (request !== requestId) return;
  schedule();
}

function schedule() {     // 有任务在做才勤问，空闲时放慢
  const working = state && (state.jobs.some(active) || state.drawings?.some(active));
  clearTimeout(timer);
  timer = setTimeout(poll, document.hidden ? (working ? 8000 : 30000) : working || misses ? 2500 : 10000);
}

// ---------- 草稿 ----------

let draftTimer = 0, draftReady = false;
let clearCount = 0;  // 清空后，忽略之前还在读取的图片。
function updateVideoClear() {
  $("clear-video").disabled = !draftReady || !(picked || refs.length || $("prompt").value);
}

function keepDraft() {
  updateVideoClear();
  if (!draftReady) return;
  clearTimeout(draftTimer);
  draftTimer = setTimeout(() => Drafts.set("video", {
    prompt: $("prompt").value, secs: wantedSecs, tier, frameChoice, videoRatio, size: wantedSize,
    selected: enginePicked ? engine : null, defaultAtSave: defaultEngine(), refs: refs.map((r) => r.blob),
    picked: picked && { ratio: picked.ratio, file: picked.file, from: picked.from, asset: picked.asset },
  }), 300);
}

async function restoreDraft() {
  const draft = await Drafts.get("video");
  if (draft?.refs) draft.refs = draft.refs.filter((r) => r instanceof Blob);
  // 读草稿期间已经动手写了，就以现在的为准
  if (draft && !picked && !refs.length && !$("prompt").value) {
    // 旧草稿没有默认模型记录。需要重新选择付费接口时，不能靠恢复草稿替用户选。
    const sameDefault = draft.defaultAtSave === undefined || draft.defaultAtSave === defaultEngine();
    if (!enginePicked && !state.needs_choice && sameDefault && draft.selected && validEngine(draft.selected)) {
      enginePicked = true;
      engine = draft.selected;
    }
    const kept = draft.picked;
    if (kept) {
      const url = kept.file ? URL.createObjectURL(kept.file) : kept.asset ? `/api/assets/${kept.asset}?full=1` : media({ id: kept.from }, "image");
      try { await loadImage(url); setPicked({ ...kept, url }); } catch { /* 原图已经删了 */ }
    }
    if (draft.refs?.length) {
      const remaining = [...draft.refs];
      const first = remaining.findIndex(blob => VideoInputs.kind(blob) === "image");
      if (!picked && first >= 0) await choose(remaining.splice(first, 1)[0]);
      setRefs(remaining);
    }
    frameChoice = draft.frameChoice ?? (draft.refs?.length ? "reference" : "");
    videoRatio = draft.videoRatio || "";
    wantParams(draft.secs, draft.size);
    if (draft.prompt) $("prompt").value = draft.prompt;
    if (draft.tier) tier = draft.tier;
  }
  draftReady = true;
  updateVideoClear();
  if (state) render();
}

// 清空只作用于当前编辑区，保留生成参数和已经提交的任务。
function clearVideoDraft() {
  clearCount++;
  $("submit").disarm?.();
  $("prompt").value = "";
  tally($("prompt"), $("tally"));
  $("ref-file").value = "";
  frameChoice = "";
  setRefs([]);
  setPicked(null);
  say("");
  clearTimeout(draftTimer);
  Drafts.set("video", { secs: wantedSecs, tier, videoRatio, size: wantedSize });
  $("slot").focus({ preventScroll: true });
}

function confirmClear(video) {
  const dialog = $("clear-dialog");
  $("clear-title").textContent = video ? "清空视频草稿？" : "清空图片草稿？";
  const inputs = video ? "本次添加的素材和提示词" : "原图、参考图和画面描述";
  $("clear-description").textContent = "将移除" + inputs + "。模型和参数会保留，已提交的任务和作品不受影响。";
  $("clear-confirm").onclick = () => {
    dialog.close();
    if (video) clearVideoDraft();
    else Pictures.clearDraft();
  };
  dialog.showModal();
}

$("clear-video").onclick = () => confirmClear(true);
$("clear-picture").onclick = () => confirmClear(false);
$("clear-cancel").onclick = () => $("clear-dialog").close();

// ---------- 放图 ----------

async function choose(file, before = clearCount) {
  say("");
  if (!file) return false;
  if (!TYPES.includes(file.type)) return say("这种文件用不了，请换成 JPG、PNG 或 WebP 图片。");
  const url = URL.createObjectURL(file);
  try {
    const img = await loadImage(url);
    if (Math.min(img.naturalWidth, img.naturalHeight) < 128) throw new Error("图片太小了，短边至少 128 像素。");
    const source = await slim(file, img);
    if (before !== clearCount) { URL.revokeObjectURL(url); return false; }
    setPicked({ url, ratio: img.naturalWidth / img.naturalHeight, file: source });
    if (!$("prompt").value) $("prompt").focus();
    return true;
  } catch (e) {
    URL.revokeObjectURL(url);
    say(e instanceof Error && e.message ? e.message : "这张图打不开，请换一张。");
  }
  return false;
}

function setPicked(next) {
  if (picked && picked.url.startsWith("blob:")) URL.revokeObjectURL(picked.url);
  picked = next;
  draftVersion++;
  $("photo").classList.toggle("has", !!next);
  $("drop").hidden = !next;
  $("file").value = "";
  if (next) {
    const box = el("span", { className: "fit" }, el("img", { src: next.url, alt: "你选的图片" }), el("span", { className: "keep" }));
    box.style.setProperty("--ratio", next.ratio);
    $("shot").replaceChildren(box);
  } else {
    $("shot").replaceChildren();
  }
  drawCrop();
  drawEstimate();
  keepDraft();
}

function drawCrop() {
  const use = inputMode(), model = VideoInputs.current(), n = inputCounts();
  const linked = n.images === 2 && !n.videos && !n.audios;
  const anchored = model?.inputs?.anchored;
  $("photo").parentElement.classList.toggle("two-frames", linked);
  $("first-role").hidden = !picked;
  $("first-role").textContent = use === "last" ? "尾帧" : use === "reference" && !anchored ? "参考 1" : "首帧";
  $("refs").hidden = !picked && !refs.length;
  $("ref-add").textContent = linked ? "＋ 继续添加素材" : refs.length ? "＋" : "＋ 添加素材";
  $("ref-row").querySelectorAll(".image b").forEach((b, i) => {
    b.textContent = use === "pair" ? "尾帧" : "参考 " + (i + (anchored ? 1 : 2));
  });
  const mask = $("shot").querySelector(".keep");
  if (mask) mask.hidden = !anchored;
  if (mask && anchored && state) {
    const shape = shapeFor(picked.ratio);
    if (shape) {
      const want = shape.width / shape.height;
      mask.style.setProperty("--cut-x", Math.max(0, 1 - want / picked.ratio) * 50 + "%");
      mask.style.setProperty("--cut-y", Math.max(0, 1 - picked.ratio / want) * 50 + "%");
    }
  }
  $("crop").textContent = !picked && !refs.length ? (model?.inputs?.text ? "也可以直接写提示词生成视频" : "添加一张图片作为起始画面") :
    use === "pair" ? "从左图过渡到右图" : use === "reference" ? (anchored ? "第一张为首帧，其余作参考" : "素材共同引导画面") :
    use === "last" ? "视频以这张图结束" : anchored ? "变暗的部分会被裁切" : "视频从这张图开始";
}

function setRefs(blobs) {
  refs.forEach(r => URL.revokeObjectURL(r.url));
  refs = blobs.map(blob => ({ blob, url: URL.createObjectURL(blob), kind: VideoInputs.kind(blob) }));
  drawRefs();
}

function drawRefs() {
  draftVersion++;
  $("ref-row").replaceChildren(...refs.map((r, i) => {
    const name = r.blob.name || ({ image: "图片", audio: "音频", video: "视频" }[r.kind] + (i + 1));
    const off = el("button", { type: "button", ariaLabel: "移除" + name, title: "移除" + name }, icon("x"));
    off.onclick = () => {
      URL.revokeObjectURL(r.url);
      refs = refs.filter(x => x !== r);
      frameChoice = "";
      drawRefs();
      ($("ref-row").children[Math.min(i, refs.length - 1)]?.querySelector("button") || $("ref-add")).focus();
    };
    const image = r.kind === "image";
    return el("div", { className: "ref " + r.kind, title: name },
      image ? el("img", { src: r.url, alt: name }) : el("span", { textContent: name }),
      el("b", { textContent: image ? "" : r.kind === "audio" ? "音频" : "视频" }), off);
  }));
  drawCrop();
  drawEstimate();
  keepDraft();
}

function drawAssistant() {
  $("polish").hidden = $("image-polish").hidden = !Creative.available();
  $("illustrate").hidden = !state.models?.models.some((m) => m.category === "image" && !m.requires_image);
}
$("polish").onclick = () => Creative.open($("prompt"), { source: picked });
$("illustrate").onclick = () => Creative.open($("prompt"), { image: true });
$("open-library").onclick = () => Materials.open({ use: async (ids, text) => {
  const prompt = [$("prompt").value, text].filter(Boolean).join("\n");
  if (prompt.length > 5000) throw new Error("合并后的提示词超过 5000 字，请先精简原稿。");
  if (ids.length + inputCounts().images > 14) throw new Error("参考图过多，请先移除部分图片。");
  const files = await Promise.all(ids.map(async (id) => {
    const response = await fetch("/api/assets/" + id + "?full=1");
    if (!response.ok) throw new Error("无法读取参考图。");
    return response.blob();
  }));
  if (files.length) await take(files);
  if (text) put(prompt);
} });

// ---------- 写要求 ----------

function put(text) {        // 走输入法那条路，填错了可以 Ctrl+Z 找回原来写的
  const box = $("prompt");
  box.focus({ preventScroll: true });
  box.select();
  if (!document.execCommand("insertText", false, text)) {
    box.value = text;
    draftVersion++;
  }
  tally(box, $("tally"));
  keepDraft();
}

function addPart(text) {
  const now = $("prompt").value.trim();
  if (now.includes(text)) return $("prompt").focus();
  put(now ? `${now.replace(/[，。,.；;、\s]+$/, "")}，${text}。` : `${text}。`);
}

// ---------- 画质和出片方式 ----------

function useTier(id) {
  tier = id;
  drawEstimate();
  drawCrop();
  keepDraft();
}

function drawEngines() {
  syncEngine();
  $("engine-box").hidden = !channelList().length;
  VideoInputs.modelSelect($("engines"), () => { draftVersion++; drawEstimate(); keepDraft(); });
}

function drawEstimate() {
  if (!state) return;
  drawEngines();
  drawCrop();
  routeNotice($("offline"), misses > 1);
  const ratio = picked ? picked.ratio : 16 / 9;
  const model = VideoInputs.current(), n = inputCounts(), use = inputMode();
  const change = () => { draftVersion++; drawEstimate(); keepDraft(); };
  VideoInputs.toggle($("frame-choice"), n, use, choice => { frameChoice = choice; change(); });
  VideoInputs.ratioPicker($("video-ratio"), model, use, videoRatio, v => { videoRatio = v; change(); });
  const moved = VideoInputs.params($("lengths"), $("sizes"), model, use, change);
  const error = model ? VideoInputs.problem(model, n, use) : "";
  const visible = error && (use !== "text" || $("prompt").value.trim());
  const canDraw = use === "text" && state.models?.models.some((m) => m.category === "image" && !m.requires_image);
  const alert = $("video-warning");
  const key = JSON.stringify([visible && error, n, use, canDraw, engine, $("engines").dataset.options]);
  if (alert.dataset.key !== key) {
    alert.dataset.key = key;
    VideoInputs.suggest(alert, visible ? error : "", n, use, m => {
      engine = m.id; enginePicked = true; change();
    }, { draw: canDraw && (() => Creative.open($("prompt"), { image: true })) });
  }
  const notes = error ? [] : [moved];
  if (!error && model?.inputs?.provisional && use !== "first" && (n.images || n.audios || n.videos || $("prompt").value.trim())) notes.push(VideoInputs.unsure);
  if (n.videos) notes.push("参考视频可能按输入时长额外计费。");
  if (n.images > 5) notes.push("多张参考图可能额外计费。");
  $("ref-note").textContent = notes.join("");
  $("ref-note").hidden = !$("ref-note").textContent;
  drawModes(ratio, useTier);
  if (!busy && (!$("submit").disarm || error)) {
    $("submit").disabled = misses > 1 || !canSubmit() || !!error || !!reading;
    $("submit").textContent = goText();
  }
  if (!validEngine(engine)) {
    $("estimate").replaceChildren(el("a", { href: "/my-config", textContent: channelList().length ? "请选择视频模型" : "还没有可用的视频模型，先去配置" }));
    return;
  }
  const note = misses > 1 ? "" : generationNote(ratio);
  if ($("estimate").textContent !== note) $("estimate").textContent = note;
}

// ---------- 对一条作品能做的事 ----------

function button(text, action, { main, name, oops, ask } = {}) {
  const node = el("button", { type: "button", className: main ? "main" : "calm" }, ...(name ? [icon(name)] : []), text);
  node.addEventListener("click", async () => {
    if (ask && !sure(node, typeof ask === "function" ? ask() : ask)) return;
    node.disabled = true;
    if (oops) oops.textContent = "";
    try { await action(); } catch (e) { if (oops) oops.textContent = e.message; else say(e.message); }
    node.disabled = false;
  });
  return node;
}

function reveal(id) {       // 让刚排上的那条进到视线里
  const node = document.querySelector(`#run [data-id="${CSS.escape(id)}"]`);
  if (!node) return;
  if (narrow()) glide($("live"));
  else scrollTo({ top: 0, behavior: calmly() ? "auto" : "smooth" });
  node.classList.add("flash");
  node.addEventListener("animationend", () => node.classList.remove("flash"), { once: true });
}

// 重新下单前展示当前可用的参数。重新取片仍使用原任务号。
let retryJob = null, retryTarget = null;
function retryError(text = "") {
  $("retry-error").textContent = text;
  $("retry-error").hidden = !text;
}

function retryBill() {
  const model = retryTarget;
  if (!model) { $("retry-bill").textContent = ""; return; }
  const cost = videoCost(model, $("retry-size").value, +$("retry-seconds").value);
  const action = retryJob.status === "failed" && retryJob.mine
    ? "重试会重新提交，作品列表只显示最新结果" : "将提交一条新任务";
  $("retry-bill").textContent = [action, payNote({ ...model, category: "video" }), cost].filter(Boolean).join("，") + "。";
}

function retryFields() {
  const job = retryJob;
  const model = retryTarget = channelList().find((c) => c.id === $("retry-model").value);
  const notes = [];
  const inputs = VideoInputs.original(job);
  const use = VideoInputs.mode(inputs, job.mode, model);
  const { sizes, times: durations } = model ? VideoInputs.choices(model, use) : { sizes: [], times: [] };
  const duration = fitTime(durations, job.seconds);
  const size = sizes.includes(job.resolution) ? job.resolution : bestSize(sizes, model?.size);
  $("retry-seconds").replaceChildren(...durations.map((s) => new Option(s + " 秒", String(s), false, s === duration)));
  $("retry-size").replaceChildren(...sizes.map((s) => new Option(s, s, false, s === size)));
  $("retry-size-label").hidden = !sizes.length;
  $("retry-seconds").disabled = !model;
  $("retry-model").disabled = !model;
  $("retry-config").hidden = !!model;
  retryError();
  if (!model) {
    notes.push("当前没有可用的视频模型，请先在「我的配置」中选择。");
  } else {
    if (!validEngine(job.channel)) notes.push("原模型已停用或不可用。");
    else if (model.id !== job.channel) notes.push("将改用所选模型。");
    else if (job.channel_changed || (personalEngine(model.id) && job.revision !== model.revision)) {
      notes.push("原接口的配置已更新。");
    }
    const changed = [];
    if (duration !== job.seconds) changed.push(job.seconds + " 秒");
    if (job.resolution && size !== job.resolution) changed.push(job.resolution);
    if (changed.length) notes.push("当前模型不支持原参数（" + changed.join("、") + "），已调整为可用选项。");
    if (job.refetch) notes.push("可先用「重新取片」免费查询原任务。");
    if (job.uncertain) notes.push("原任务可能已受理，请先核对服务商记录，避免重复扣费。");
    const reason = VideoInputs.problem(model, inputs, use);
    if (reason) retryError(reason + "请换模型或用「改一改」调整。");
  }
  $("retry-note").textContent = notes.join("");
  $("retry-submit").disabled = !model || !$("retry-error").hidden;
  retryBill();
}

function openRetry(job) {
  retryJob = state.jobs.find((j) => j.id === job.id) || job;
  const models = channelList();
  const preferred = enginePicked && validEngine(engine) ? engine :
    validEngine(job.channel) ? job.channel : defaultEngine() || models[0]?.id;
  const choices = VideoInputs.options(models, preferred);
  $("retry-model").replaceChildren(...(choices.length ? choices : [new Option("暂无可用模型", "")]));
  $("retry-frame").src = media(job, "frame");
  $("retry-prompt").textContent = job.prompt;
  $("retry-source-label").textContent = job.mode === "text" ? "沿用提示词" :
    "沿用原素材和提示词 · " + (VideoInputs.title[job.mode] || "图生视频");
  retryFields();
  $("retry-dialog").showModal();
  $("retry-dialog").scrollTop = 0;
}

$("retry-close").onclick = $("retry-cancel").onclick = () => $("retry-dialog").close();
$("retry-dialog").oncancel = (e) => { if ($("retry-form").inert) e.preventDefault(); };
$("retry-model").onchange = retryFields;
$("retry-seconds").onchange = $("retry-size").onchange = retryBill;
$("retry-form").onsubmit = async (event) => {
  event.preventDefault();
  const form = $("retry-form"), go = $("retry-submit");
  if (form.inert || go.disabled || !retryTarget) return;
  const target = channelList().find((m) => m.id === retryTarget.id);
  if (!target || target.revision !== retryTarget.revision) {
    $("retry-dialog").close();
    openRetry(retryJob);
    retryError("模型配置已变化，请重新确认。");
    return;
  }
  const job = retryJob;
  const options = { channel: target.id, revision: target.revision,
    mode: VideoInputs.mode(VideoInputs.original(job), job.mode, target), seconds: +$("retry-seconds").value,
    resolution: $("retry-size").value, tier: target.tiers.includes(job.tier) ? job.tier : target.tiers[0] };
  form.inert = true;
  go.textContent = "正在提交…";
  retryError();
  try {
    await again(job, options);
  } catch (e) {
    retryError(e.message);
  } finally {
    form.inert = false;
    go.textContent = "确认重新生成";
  }
};

async function again(job, options = null) {
  // 原来的模型换过或停用了，就打开确认框另选，不让人对着报错发愣
  if (!options && !sameModel(job)) return openRetry(job);
  const form = new FormData();
  VideoInputs.retry(form, job);
  form.append("prompt", job.prompt);
  if (options) {
    for (const [field, value] of Object.entries(options)) if (value) form.append(field, value);
  } else {
    form.append("tier", state.tiers.some((t) => t.id === job.tier) ? job.tier : state.tiers[0].id);
    retryOptions(form, job);
  }
  const made = await send("/api/jobs", form);
  submitted.add(made.id);
  say("");
  if (options) $("retry-dialog").close();
  $("view").close();
  await poll({ page: 1, focus: "" });
  reveal(made.id);
}

async function refetch(job) {      // 用原任务号再取一次成片，不另外下单
  await send(`/api/jobs/${job.id}/refetch`);
  submitted.add(job.id);
  say("");
  $("view").close();
  await poll();
  reveal(job.id);
}

async function erase(job) {
  const all = works(), i = all.findIndex((j) => j.id === job.id), next = all[i + 1] || all[i - 1];
  await send(`/api/jobs/${job.id}/delete`);
  if (picked?.from === job.id) await removePicked();
  if (opened === job.id) next ? look(next.id) : $("view").close();
  await poll();
}

async function revise(job, text = job.prompt) {
  const before = clearCount;
  const url = media(job, "image");
  let img;
  if (job.has_image !== false) {
    try { img = await loadImage(url); } catch { throw new Error("原来的图片已经不在了，请重新上传。"); }
  }
  const old = await VideoInputs.restore(job);
  if (before !== clearCount) return;
  tier = job.tier;          // 模型、清晰度和时长都照原来那条来
  if (validEngine(job.channel)) { engine = job.channel; enginePicked = true; }
  wantParams(job.seconds, job.resolution);
  say("");
  frameChoice = job.mode || (job.refs ? "reference" : "");
  videoRatio = job.ratio || "";
  setPicked(img ? { url, ratio: img.naturalWidth / img.naturalHeight, from: job.id } : null);
  setRefs(old);
  $("view").close();
  if (narrow()) glide($("composer"));
  put(text);
}

const madeAt = (job) => day(job.created * 1000);
const works = () => state.jobs.filter((j) => state.gallery.ids.includes(j.id));

// 按编号和状态复用已有的节点：没变的不动，正在播放的预览和焦点就不会被轮询打断
function sync(box, jobs, make) {
  const keyOf = (j) => `${j.id} ${j.status} ${j.video} ${j.refetch} ${j.finished}`;
  const keep = new Set(jobs.map(keyOf));
  const had = box.contains(document.activeElement) && document.activeElement.closest("[data-id]")?.dataset.id;
  const old = new Map();
  for (const node of [...box.querySelectorAll(":scope > [data-key]")]) {
    if (keep.has(node.dataset.key)) old.set(node.dataset.key, node);
    else node.remove();
  }
  let at = box.firstElementChild;
  for (const job of jobs) {
    const node = old.get(keyOf(job)) || make(job);
    node.dataset.key = keyOf(job);
    node.dataset.id = job.id;
    if (node === at) at = at.nextElementSibling;
    else box.insertBefore(node, at);
  }
  if (had && !box.contains(document.activeElement)) box.querySelector(`[data-id="${CSS.escape(had)}"] button`)?.focus({ preventScroll: true });
}

// 空闲时只回顾本页可播放的作品。轮询保留手动选择，翻页或新增作品时重新选取。
let highlightKey = "", highlightIndex = 0;
function drawSpotlight(next = false) {
  const area = $("idle-preview");
  area.hidden = !$("live").hidden;
  if (area.hidden) return;
  const all = works(), playable = all.filter((j) => j.status === "done" && j.video);
  const samples = $("examples").querySelectorAll("[data-src]");
  const count = playable.length || samples.length;
  const key = JSON.stringify(playable.map((j) => [all.indexOf(j), j.id, j.actual_seconds]));
  if (key !== highlightKey) highlightIndex = 0;
  else if (next) highlightIndex = (highlightIndex + 1) % count;
  else return;
  highlightKey = key;
  $("idle-next").hidden = count < 2;
  const job = playable[highlightIndex], sample = samples[highlightIndex];
  const open = job ? () => look(job.id, true) : () => sample.click();
  const title = job ? "预览作品" : "使用示例";
  const position = job ? all.indexOf(job) : highlightIndex;
  $("idle-index").textContent = "Nº " + String(position + 1).padStart(2, "0");
  $("idle-title").textContent = job ? "作品回顾" : "灵感示例";
  $("idle-cover").classList.toggle("playable", !!job);
  $("idle-cover").ariaLabel = title;
  $("idle-cover").onclick = open;
  $("idle-image").src = job ? media(job, "frame") : sample.dataset.src;
  // 横屏的框跟着作品比例走，画面铺满；方形和竖屏保留全貌，两侧用同一张图虚化垫底
  const ratio = job ? job.width / job.height : 16 / 9, tall = ratio < 1.2;
  $("idle-cover").classList.toggle("tall", tall);
  $("idle-cover").style.setProperty("--ratio", tall ? 16 / 9 : ratio);
  $("idle-cover").style.backgroundImage = tall ? `url("${media(job, "frame")}")` : "";
  $("idle-duration").textContent = !job ? "示例图片" : validDuration(job.actual_seconds) ?
    clipTime(job.actual_seconds) : `设定 ${job.seconds} 秒`;
  $("idle-meta").textContent = job ? [job.out_label || job.resolution || job.tier_label, madeAt(job)].filter(Boolean).join("  ·  ") :
    sample.querySelector("img").alt;
  $("idle-words").textContent = job ? brief(job.prompt) : sample.nextElementSibling.textContent;
  $("idle-actions").replaceChildren(button(title, open, { name: job ? "film" : "image" }));
  if (job) $("idle-actions").append(button("改一改", () => revise(job), { name: "edit" }));
}
$("idle-next").onclick = () => drawSpotlight(true);

// ---------- 正在做 ----------

const stalled = () => misses > 1;

function drawLive() {
  const running = state.jobs.filter((j) => j.status === "running");
  $("live").hidden = !running.length;
  $("live-count").textContent = running.length > 1 ? `${running.length} 条` : "";
  sync($("run"), running, buildRun);
  running.forEach((job, i) => drawRun($("run").children[i], job));
}

const spec = (job) => `${job.mine ? "" : `${job.owner}，`}${job.channel_name ? `${job.channel_name}，` : ""}${job.out_label || job.tier_label}，${job.seconds} 秒${job.mode === "pair" ? "，首尾帧" : job.refs ? `，参考图 ${job.refs} 张` : ""}`;

function buildRun(job) {
  const src = media(job, "frame"), oops = el("p", { className: "oops", role: "alert" });
  const quit = button("取消制作", async () => { await send(`/api/jobs/${job.id}/cancel`); await poll(); }, { oops, ask: "确定取消？" });
  const lit = el("div", { className: "fit lit" }, el("img", { className: "dim", src, alt: "" }),
    el("img", { className: "color", src, alt: "" }), el("div", { className: "beam" }));
  const node = el("article", { className: "run" }, lit,
    el("div", { className: "tell" }, el("p", { className: "label" }), el("p", { className: "big" }), el("p", { className: "meta" }),
      el("p", { className: "words", textContent: job.prompt }), el("div", { className: "foot" }, el("p", { className: "made", textContent: `${spec(job)}，${madeAt(job)} 提交` }), quit), oops),
    el("div", { className: "track" }, el("div", { className: "ruler" }), el("ol", { className: "phases" })));
  node.style.setProperty("--ratio", job.width / job.height);
  const ruler = node.querySelector(".ruler");
  for (const [name, value] of [["role", "progressbar"], ["aria-label", "生成进度"], ["aria-valuemin", "0"], ["aria-valuemax", "100"]]) ruler.setAttribute(name, value);
  for (const n of [lit, ruler]) n.style.setProperty("--done", job.step || 0);
  return node;
}

function waited(job) {
  const s = Math.round(Date.now() / 1000 - job.created);
  return s > 4 && s < 86400 ? `已经等了 ${span(s, true)}。` : "";
}

function drawRun(node, job) {
  const [label, big, meta] = [".label", ".big", ".meta"].map((s) => node.querySelector(s));
  const wait = job.remaining_s ? Math.max(1, left(job.remaining_s)) : 0;
  node.querySelector(".foot button").hidden = !!job.stopping || !!job.sent;
  const locked = "已经发给服务商，不能取消；离开页面也会继续";
  if (stalled()) {
    label.textContent = "暂时收不到进度";
    big.textContent = "稍等";
    meta.textContent = "恢复后会自动接着显示";
  } else if (job.stopping) {
    label.textContent = "不做这条了";
    big.textContent = "正在取消";
    meta.textContent = "还没发给服务商，不会扣费";
  } else if (job.phase === "waiting") {
    label.textContent = "服务商正忙";
    big.textContent = "排队中";
    meta.textContent = `${waited(job)}有空位就自动提交，不用守着`;
  } else if (job.phase === "drawing") {
    label.textContent = "没有放图片";
    big.textContent = "先画首帧";
    meta.textContent = `${waited(job)}画好后自动接着做视频`;
  } else if (job.phase === "fetching") {
    label.textContent = "服务商已经做好";
    big.textContent = "正在下载";
    meta.textContent = "取到本站后就能看";
  } else if (!wait) {       // 没有以往记录或比平时慢，不编一个时间，只报进度和已经等了多久
    label.textContent = job.sent ? "服务商生成中" : "正在提交";
    if (job.step) big.replaceChildren(String(job.step), el("small", { textContent: "%" }));
    else big.textContent = job.sent ? "已开始" : "请稍候";
    meta.textContent = job.sent ? `${waited(job)}${locked}` : `${Date.now() / 1000 - job.created > 15 ? waited(job) + "正在上传素材，网络慢时会久一点" : "素材和要求马上发出"}`;
  } else {
    label.textContent = "预计还要";
    big.replaceChildren(...figures(wait, wait < 600));
    meta.textContent = `${waited(job)}${job.sent ? locked : ""}`;
  }

  const lit = node.querySelector(".lit"), ruler = node.querySelector(".ruler");
  const percent = job.step || 0;
  lit.classList.toggle("idle", !percent);
  ruler.setAttribute("aria-valuenow", percent);
  for (const n of [lit, ruler]) {
    n.style.setProperty("--pace", percent ? "2.5s" : "0s");
    n.style.setProperty("--done", percent);
  }
  const at = Math.max(0, API_STEPS.findIndex(([k]) => k === (job.phase === "preparing" && job.sent ? "remote" : job.phase)));
  const list = node.querySelector(".phases");
  if (list.dataset.key !== String(at)) {
    list.dataset.key = String(at);
    list.replaceChildren(...API_STEPS.map(([k, text], i) => {
      const row = el("li", { className: i < at ? "past" : i === at ? "now" : "" }, ...(i < at ? [icon("check")] : []), text, ...(k === "remote" ? [el("b")] : []));
      if (i === at) row.setAttribute("aria-current", "step");
      return row;
    }));
  }
  list.querySelector("b").textContent = percent && job.phase === "remote" ? `${percent}%` : "";
}

function figures(seconds, exact) {      // 数字大、单位小
  return span(seconds, exact).split(/(\d+)/).filter((p) => p.trim())
    .map((p) => (/\d/.test(p) ? p : el("small", { textContent: p.trim() })));
}

// ---------- 作品墙 ----------

function syncAddress() {
  const url = new URL(location.href);
  if (state.gallery.page > 1) url.searchParams.set("page", state.gallery.page);
  else url.searchParams.delete("page");
  url.hash = opened || wanted;
  if (url.href !== location.href) history.replaceState(null, "", url);
}

function flipPage(by) {
  if ($("works").ariaBusy !== "true") poll({ page: state.gallery.page + by, flip: true });
}
$("page-prev").onclick = () => flipPage(-1);
$("page-next").onclick = () => flipPage(1);

function drawWall() {
  const wall = $("wall"), all = works();
  const { page, pages, total } = state.gallery;
  $("count").textContent = query ? `找到 ${total} 条` : `${total} 条`;
  $("works-none").hidden = !query || !!total;
  $("pager").hidden = pages < 2;
  $("page-prev").disabled = page === 1;
  $("page-next").disabled = page === pages;
  const text = `${page} / ${pages}`;
  if ($("page-number").textContent !== text) $("page-number").textContent = text;
  sync(wall, all, tile);
  all.forEach((job, i) => {
    const node = wall.children[i], tag = node.querySelector(".tag");
    const mark = job.status === "failed" ? (job.refetch ? "没取到" : "没做成") : !job.video ? "文件已不在" : job.silent ? "没声音" : fresh.has(job.id) ? "刚做好" : "";
    node.classList.toggle("fresh", mark === "刚做好");
    tag.textContent = mark;
    tag.hidden = !mark;
  });
  // 作品少时在列表下方补上同一张图的新写法。
  const seed = all.find((j) => j.status === "done" && j.mine);
  const spare = !!seed && total < 4 && !query;
  const card = wall.querySelector(".retake");
  if (card && (!spare || card.dataset.from !== seed.id)) card.remove();
  if (spare && !wall.querySelector(".retake")) wall.append(retake(seed));
}

function retake(job) {
  const card = el("aside", { className: "retake" }, el("h3", { textContent: "同一张图，换个动法" }), ...IDEAS.map(([name, text]) => {
    const node = el("button", { type: "button", title: text }, el("strong", { textContent: name }), el("span", { textContent: text }));
    node.addEventListener("click", () => revise(job, text).catch((e) => say(e.message)));
    return node;
  }));
  card.dataset.from = job.id;
  return card;
}

function tile(job) {
  const open = el("button", { type: "button", className: "open", ariaLabel: `打开：${brief(job.prompt).slice(0, 60)}` },
    el("img", { src: media(job, "frame"), alt: "", loading: "lazy" }));
  open.addEventListener("click", () => look(job.id));
  const what = job.refetch ? "重新取片（不另扣费）" : job.status === "failed" ? "重试（重新计费）" : "再来一条（另外计费）";
  const redo = el("button", { type: "button", ariaLabel: what, title: what }, icon(job.refetch ? "down" : "again"));
  redo.addEventListener("click", async () => {
    if (job.status === "failed" && !job.refetch) return openRetry(job);
    if (!job.refetch && !sure(redo, "另外计费，再做？")) return;
    redo.disabled = true;
    say("");
    try { await (job.refetch ? refetch(job) : again(job)); } catch (e) { say(e.message); }
    redo.disabled = false;
  });
  const bin = el("button", { type: "button", className: "bin", ariaLabel: "删除", title: "删除" }, icon("bin"));
  bin.addEventListener("click", async () => {
    if (!sure(bin, "确定删除？")) return;
    bin.disabled = true;
    say("");
    try { await erase(job); } catch (e) { say(e.message); }
    bin.disabled = false;
  });
  const over = el("div", { className: "over" }, bin, redo);
  const frame = el("div", { className: "frame" }, open, over, el("span", { className: "tag" }));
  const playable = job.status === "done" && job.video;
  const node = el("article", { className: `tile${playable ? "" : " pale"}${job.status === "failed" ? " failed" : ""}` }, frame,
    el("div", { className: "cap" }, el("p", { textContent: brief(job.prompt), title: job.prompt }),
      el("p", job.status === "failed" ? { textContent: job.error || "没做成", title: job.error || "" } :
        { textContent: [!job.mine && job.owner, madeAt(job), job.out_label || job.tier_label, validDuration(job.actual_seconds) ? clipTime(job.actual_seconds) : `设定 ${job.seconds} 秒`].filter(Boolean).join(" · ") })));
  node.style.setProperty("--ratio", job.width / job.height);
  if (playable) {
    const ruler = el("div", { className: "ruler" });
    over.append(el("a", { href: media(job, "video") + "?download=1", download: job.filename, ariaLabel: "下载", title: "下载" }, icon("down")), ruler);
    previewOnHover(frame, open, media(job, "video"));
    frame.addEventListener("timeupdate", (e) => ruler.style.setProperty("--done", playedPercent(e.target)), true);
    frame.addEventListener("pointerleave", () => ruler.style.setProperty("--done", 0));
  }
  return node;
}

// ---------- 大图查看 ----------

function look(id, wait = false) {
  if (!state.gallery.ids.includes(id)) {
    return poll({ focus: id, preview: { from: opened, wait } });
  }
  opened = id;
  fresh.delete(id);
  syncAddress();
  if (!$("view").open) $("view").showModal();
  $("view").focus();
  drawView(wait);
}

function turn(by) {
  const all = works(), next = all[all.findIndex((j) => j.id === opened) + by];
  const id = next?.id || (by < 0 ? state.gallery.prev : state.gallery.next);
  if (id) look(id);
}

function drawView(wait = false) {
  if (!$("view").open) return;
  const all = works(), i = all.findIndex((j) => j.id === opened), job = all[i];
  if (!job) return $("view").close();
  const { start, total } = state.gallery;
  $("place").textContent = `第 ${start + i + 1} 条，共 ${total} 条`;
  $("prev").disabled = start + i === 0;
  $("next").disabled = start + i === total - 1;
  // 只有换了作品或状态变了才重建，否则正在播放的视频会被打断
  const key = `${job.id} ${job.status} ${job.video} ${job.refetch} ${job.finished}`;
  if ($("mat").dataset.key === key) {
    const star = $("video-favorite");
    if (star && !star.disabled) star.textContent = job.favorite ? "★ 已收藏" : "☆ 收藏";
    return;
  }
  $("mat").dataset.key = key;
  buildView(job, wait);
  const from = Math.max(0, Math.min(i - 2, all.length - 6));
  $("near").replaceChildren(...(all.length < 2 ? [] : all.slice(from, from + 6)).map((j) => {
    const node = el("button", { type: "button", ariaLabel: `看：${brief(j.prompt).slice(0, 40)}`, title: j.prompt, className: j.status === "done" && j.video ? "" : "pale" }, el("img", { src: media(j, "frame"), alt: "" }));
    if (j === job) node.setAttribute("aria-current", "true");
    node.addEventListener("click", () => look(j.id));
    return node;
  }));
}

function buildView(job, wait) {
  const frame = media(job, "frame"), failed = job.status === "failed", playable = job.status === "done" && job.video;
  const oops = el("p", { className: "oops", role: "alert" });
  const words = el("p", { className: job.prompt.length < 90 && playable ? "words title" : "words", textContent: job.prompt });
  const show = playable ? player(media(job, "video"), frame, { silent: job.silent, wait }) : el("div", {}, el("img", { className: "dim", src: frame, alt: "" }));
  show.classList.add("fit");
  show.style.setProperty("--ratio", job.width / job.height);
  $("spill").src = frame;
  $("mat").replaceChildren(show);

  const actual = el("span", { textContent: validDuration(job.actual_seconds) ? clipTime(job.actual_seconds) : "待获取" });
  if (playable && !validDuration(job.actual_seconds)) {
    const video = show.querySelector("video");
    video.addEventListener("durationchange", () => {
      if (validDuration(video.duration)) actual.textContent = clipTime(video.duration);
    });
  }
  const size = el("span", { textContent: "读取中" });
  if (playable) {
    const video = show.querySelector("video");
    video.addEventListener("loadedmetadata", () => {
      if (!video.videoWidth) return;
      size.textContent = `${video.videoWidth}×${video.videoHeight}`;
      show.style.setProperty("--ratio", video.videoWidth / video.videoHeight);      // 按成片真实比例撑满，不露黑边
    });
  }
  const facts = [["输出", job.out_label || job.tier_label], ["实际尺寸", playable && size],
    ["设定时长", clipTime(job.seconds)], ["实际时长", playable && actual],
    ["生成耗时", job.took_s != null && span(job.took_s, true)], ["提交时间", madeAt(job)],
    ["谁做的", !job.mine && job.owner]].filter(([, v]) => v);
  if (job.mode) facts.splice(1, 0, ["生成方式", VideoInputs.title[job.mode]]);
  if (job.audios || job.videos) facts.splice(2, 0, ["参考素材",
    [job.videos && job.videos + " 段视频", job.audios && job.audios + " 段音频"].filter(Boolean).join("、")]);
  if (job.refs) facts.splice(Math.min(2, facts.length), 0, [job.mode === "pair" ? "尾帧" : "参考图", el("span", { className: "used" }, ...Array.from({ length: job.refs }, (_, i) =>
    el("img", { src: media(job, `ref/${i + 1}`), alt: `参考图${i + 1}`, title: `参考图${i + 1}` })))]);
  const acts = el("div", { className: "acts" });
  if (playable && job.mine) {
    const star = el("button", { id: "video-favorite", type: "button", className: "quiet", textContent: job.favorite ? "★ 已收藏" : "☆ 收藏" });
    star.onclick = async () => {
      star.disabled = true;
      try {
        const current = state.jobs.find((j) => j.id === job.id) || job;
        const item = await send("/api/library/save", { kind: "video", id: current.id, rev: current.meta_rev, favorite: !current.favorite });
        current.favorite = item.favorite;
        current.meta_rev = item.rev;
        star.textContent = item.favorite ? "★ 已收藏" : "☆ 收藏";
      } catch (e) { oops.textContent = e.message; }
      finally { star.disabled = false; }
    };
    acts.append(star);
  }
  if (playable && job.mine) acts.append(button("用作参考视频", async () => {
    const res = await fetch(media(job, "video"));
    if (!res.ok) throw new Error("未能读取这段视频。");
    if (Number(res.headers.get("Content-Length")) > 30 * 1024 * 1024) throw new Error("参考视频过大，请先裁短至 30 MB 以内。");
    await take([await res.blob()]);
    if (narrow()) glide($("composer"));
  }, { oops }));
  if (playable) acts.append(el("a", { className: "main", href: media(job, "video") + "?download=1", download: job.filename }, icon("down"), "下载视频"));
  if (job.refetch) acts.append(button("重新取片（不另扣费）", () => refetch(job), { main: true, name: "down", oops }));
  acts.append(button(failed ? "重新生成" : "再来一条", () => failed ? openRetry(job) : again(job), { main: failed && !job.refetch, name: "again", oops: failed ? null : oops,
    ask: failed ? null : "会另外计费，确定再做？" }),
    button("改一改", () => revise(job), { name: "edit", oops }), button("删除", () => erase(job), { name: "bin", oops, ask: "删了找不回来，确定删除？" }));
  acts.lastChild.className = "quiet";
  if (failed) oops.textContent = job.error || "";
  else if (playable && job.silent) oops.textContent = "这条几乎没有声音，可以再来一条。";
  $("side").replaceChildren(...(playable ? [] : [el("h2", { textContent: failed ? "这条没做成" : "视频文件已经不在了" })]), ...(failed ? [oops] : []), words,
    el("dl", {}, ...facts.flatMap(([k, v]) => [el("dt", { textContent: k }), el("dd", {}, v)])), ...(failed ? [] : [oops]), acts);
}

$("view").addEventListener("close", () => {
  const node = opened && $("wall").querySelector(`[data-id="${CSS.escape(opened)}"] .open`);
  opened = "";
  delete $("mat").dataset.key;
  $("mat").replaceChildren();         // 停掉声音
  syncAddress();
  node?.focus({ preventScroll: true });
  node?.scrollIntoView({ block: "nearest" });
  if (state) render();
});
$("shut").addEventListener("click", () => $("view").close());
$("prev").addEventListener("click", () => turn(-1));
$("next").addEventListener("click", () => turn(1));

function follow() {         // 地址里的 #作品编号
  const id = wanted;
  wanted = "";
  const job = state.jobs.find((j) => j.id === id);
  if (!job) return;
  if (active(job)) reveal(id);
  else look(id);
}
addEventListener("hashchange", () => {
  wanted = decodeURIComponent(location.hash.slice(1));
  if (!state || !wanted || wanted === opened) return;
  if (state.jobs.some((j) => j.id === wanted)) follow();
  else poll({ focus: wanted });
});

// ---------- 整页 ----------

function showCompleted() {
  if (!submitted.size || misses) return;
  let preview;
  for (const job of state.jobs) {
    if (!submitted.has(job.id) || active(job)) continue;
    submitted.delete(job.id);
    if (job.mine && job.status === "failed") say(job.error || "生成失败，请查看作品详情。");
    if (!job.mine || job.status !== "done" || !job.video) continue;
    preview ??= job.id;
  }
  // 取消的任务会从列表消失。不要让后台完成的另一条打断正在看的作品。
  for (const id of doing || []) {
    if (!state.jobs.some((j) => j.id === id)) submitted.delete(id);
  }
  if (preview && !$("video-desk").hidden && !opened && !document.querySelector("dialog[open]")) look(preview, true);
}

function render(wait = false) {
  if (!state) return routeNotice($("offline"), misses > 1);
  syncEngine();
  $("me").textContent = state.me.name;
  markAdmin();
  drawAssistant();
  Pictures.sync();
  showToday($("today"));
  tally($("prompt"), $("tally"));

  for (const job of state.jobs) if (doing?.has(job.id) && job.status === "done") fresh.add(job.id);

  drawEstimate();
  drawCrop();
  drawLive();
  drawSpotlight();
  drawWall();
  drawView(wait);
  const all = works(), empty = !state.jobs.length && !state.gallery.all;
  $("works").hidden = !state.gallery.all;
  $("guide").hidden = state.gallery.all > 3;
  $("hello").hidden = !empty;
  const wordsOnly = VideoInputs.current()?.inputs?.text !== false;
  $("guide-title").textContent = wordsOnly ? "从一句话开始创作" : "从一张图片开始创作";
  $("guide-note").textContent = wordsOnly ? "写一句话就能出片，也可以添加自己的素材。做好的作品会留在这里。" :
    "当前模型需要一张图片来开头，可以上传，也可以点下面的示例。做好的作品会留在这里。";
  const showExamples = !empty && (!$("live").hidden || all.some((j) => j.status === "done" && j.video));
  $("more").hidden = $("examples").hidden = !showExamples;
  if (wanted) follow();
  showCompleted();
  doing = new Set(state.jobs.filter(active).map((j) => j.id));

  const running = state.jobs.find((j) => j.mine && active(j));
  const ended = watching && !running && state.jobs.find((j) => j.id === watching);
  if (running) {
    watching = running.id;
    document.title = running.phase === "fetching" ? "正在取片" : running.step ? `${running.step}% 生成中` : "生成中";
  } else if (ended) {
    document.title = ended.status === "done" ? "做好了 - 无界画布" : "没做成 - 无界画布";
    if (!document.hidden) watching = "";
  } else {
    document.title = "无界画布";
  }
}

$("composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy || !state || $("submit").disabled) return;
  say("");
  const prompt = $("prompt").value.trim();
  const version = draftVersion;
  const use = inputMode();
  const issue = VideoInputs.problem(VideoInputs.current(), inputCounts(), use);
  if (issue || reading) return say(issue || "素材正在读取，请稍候。");
  if (!prompt) { say("请写下你想生成的画面。"); return $("prompt").focus(); }
  if (!tally($("prompt"), $("tally"))) return $("prompt").focus();
  // 同样的内容还在做，多半是手滑又点了一次
  const ratio = VideoInputs.usableRatio(VideoInputs.current(), use, videoRatio);
  if (!VideoInputs.confirmFit()) return;
  const mark = JSON.stringify([version, picked?.url, use, ratio, secs, pickedSize(), tier, engine]);
  if (lastOrder?.mark === mark && state.jobs.some((j) => j.id === lastOrder.id && active(j)) &&
    !sure($("submit"), "同样的正在做，再做一条？")) return;
  const form = new FormData();
  if (picked?.asset) form.append("from_asset", picked.asset);
  else if (picked?.from) form.append("from_job", picked.from);
  else if (picked) form.append("image", picked.file, "image");
  form.append("prompt", prompt);
  form.append("tier", tier);
  form.append("seconds", secs);
  appendEngine(form);
  appendSize(form);
  VideoInputs.append(form, refs, use, ratio);
  const go = $("submit");
  busy = go.disabled = true;
  go.textContent = "正在提交";
  try {
    const made = await send("/api/jobs", form, (part) => {
      go.textContent = part < 1 ? `上传 ${Math.round(part * 100)}%` : "正在提交";
    });
    submitted.add(made.id);
    lastOrder = { mark, id: made.id };
    await poll();
    reveal(made.id);
  } catch (e) {
    say(e.message);
  }
  busy = false;
  drawEstimate();
  go.textContent = goText();
});

$("prompt").addEventListener("input", () => {
  draftVersion++;
  drawEstimate();
  tally($("prompt"), $("tally"));
  keepDraft();
});
let searchTimer = 0;
$("works-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { query = $("works-search").value.trim(); poll({ page: 1, focus: "" }); }, 300);
});
$("slot").addEventListener("click", () => $("file").click());
async function removePicked() {
  const next = refs.find(r => r.kind === "image");
  frameChoice = "";
  if (next) {
    if (!await choose(next.blob)) return;
    refs = refs.filter(r => r !== next);
    URL.revokeObjectURL(next.url);
    drawRefs();
  } else setPicked(null);
  $("slot").focus();
}
$("drop").addEventListener("click", removePicked);
$("file").addEventListener("change", () => take([...$("file").files], !!picked));
$("ref-add").addEventListener("click", () => $("ref-file").click());
$("ref-file").addEventListener("change", () => take([...$("ref-file").files]));

$("ideas").append(...IDEAS.map(([name, text]) => {
  const node = el("button", { type: "button", title: text, textContent: name });
  node.addEventListener("click", () => put(text));
  return node;
}));
$("parts").append(...PARTS.map(([name, note, lines]) => el("div", { className: "part" }, el("h3", { textContent: name }), el("p", { textContent: note }),
  ...lines.map((text) => {
    const node = el("button", { type: "button", textContent: text });
    node.addEventListener("click", () => addPart(text));
    return node;
  }))));
$("examples").addEventListener("click", async (event) => {
  const node = event.target.closest("[data-src]");
  if (!node) return;
  const before = clearCount;
  try {
    const reply = await fetch(node.dataset.src);
    if (!reply.ok) throw new Error();
    if (!await choose(await reply.blob(), before)) return;
  } catch { return say("示例图片没取到，请再点一次。"); }
  if (narrow()) glide($("composer"));
  put(node.nextElementSibling.textContent);
});

let depth = 0;      // dragenter/leave 会在子元素上反复触发，用计数判断是否真的离开
const dragging = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
const hover = (n) => { depth = Math.max(0, n); $("dropzone").hidden = !depth; };
// 拖入、粘贴、素材库统一追加。只有明确点击“换图”才替换。
async function take(files, replace = false) {
  $("view").close();
  const before = clearCount;
  $("file").value = $("ref-file").value = "";
  if (!files.length) return;
  reading++;
  drawEstimate();
  say("");
  try {
    let total = (picked?.file?.size || 0) + refs.reduce((v, r) => v + r.blob.size, 0);
    for (const file of files) {
      if (before !== clearCount) return;
      const kind = VideoInputs.kind(file);
      if (!kind) throw new Error("请添加 JPG、PNG、WebP 图片，MP4 视频或 MP3、M4A、WAV 音频。");
      if (kind === "image" && (!picked || replace)) {
        const old = picked?.file?.size || 0;
        if (!await choose(file, before)) return;
        total += picked.file.size - old;
        replace = false;
        continue;
      }
      const count = inputCounts()[kind + "s"];
      if (count >= (kind === "image" ? 14 : 3)) throw new Error("最多添加 14 张图片、3 段视频和 3 段音频。");
      let blob = file;
      if (kind === "image") {
        const url = URL.createObjectURL(file);
        try {
          const img = await loadImage(url);
          if (Math.min(img.naturalWidth, img.naturalHeight) < 128) throw new Error("图片短边至少需要 128 像素。");
          blob = await slim(file, img, 1536);
        } finally { URL.revokeObjectURL(url); }
      }
      if (before !== clearCount) return;
      if (total + blob.size > 30 * 1024 * 1024) throw new Error("素材合计不能超过 30 MB，请缩小文件后再添加。");
      total += blob.size;
      refs.push({ kind, blob, url: URL.createObjectURL(blob) });
      frameChoice = "";
    }
  } catch (e) { say(e.message || "素材无法读取，请重新选择。"); }
  finally { reading--; drawRefs(); }
}
addEventListener("dragenter", (e) => {
  if (!dragging(e) || $("clear-dialog").open || $("editor").open || $("picture-view").open) return;
  $("dropzone").classList.remove("two");
  $("dropzone").firstElementChild.textContent = $("video-desk").hidden ? "松开添加到图片参考" : "松开添加素材";
  hover(depth + 1);
});
addEventListener("dragleave", (e) => { if (dragging(e)) hover(depth - 1); });
addEventListener("dragover", (e) => {
  if (!dragging(e)) return;
  e.preventDefault();

});
addEventListener("drop", (e) => {
  if (!dragging(e)) return;
  e.preventDefault();
  hover(0);
  if (document.querySelector(".ct[open], #clear-dialog[open]")) return;
  if ($("video-desk").hidden) return Pictures.upload([...e.dataTransfer.files]);
  if (e.dataTransfer.files.length) take([...e.dataTransfer.files]);
});
addEventListener("paste", (e) => {
  const files = [...(e.clipboardData?.files || [])].filter(f => VideoInputs.kind(f));
  if (!files.length || document.querySelector(".ct[open], #clear-dialog[open]")) return;
  e.preventDefault();
  if ($("video-desk").hidden) return Pictures.upload(files);
  take(files);
});

addEventListener("keydown", (e) => {
  const viewing = $("view").open;
  if (document.querySelector("dialog[open]:not(#view)")) return;     // 别的面板开着
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
    if (viewing) return;
    e.preventDefault();
    return $($("video-desk").hidden ? "picture-form" : "composer").requestSubmit();
  }
  if (e.ctrlKey || e.metaKey || e.altKey || !state || $("video-desk").hidden) return;
  const at = document.activeElement;
  const by = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
  if (viewing) {
    const video = $("mat").querySelector("video");
    if (e.key === " " && at === $("view") && video) {
      e.preventDefault();
      return video.paused ? video.play().catch(() => {}) : video.pause();
    }
    if (!by || at.matches("input")) return;
    e.preventDefault();
    return turn(by);
  }
  if (!by || (at !== document.body && !at.closest(".tile"))) return;
  const doors = [...$("wall").querySelectorAll(".open")];
  const now = at === document.body ? -1 : doors.indexOf(at.closest(".tile").querySelector(".open"));
  const next = now < 0 ? doors[0] : doors[now + by];
  if (!next) return;
  e.preventDefault();
  next.focus();
});
$("logout").addEventListener("click", async () => {
  try { await signOut(); } catch (e) { say(e.message); }
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
setInterval(() => { if (state && !document.hidden && state.jobs.some(active)) drawLive(); }, 1000);
poll().then(() => { if (state) restoreDraft(); });
