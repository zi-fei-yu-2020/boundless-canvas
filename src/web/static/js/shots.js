"use strict";

// 视图只维护当前选择和滚动位置。候选与采用版均使用同一项目内的卡片编号。
const Shots = (() => {
  // 画布脚本在此模块之后加载，事件触发时再取公共错误处理函数。
  const guarded = (fn) => (...args) => guard(fn)(...args);
  const desk = $("shot-desk"), dialog = $("sh-dialog"), body = $("sh-body");
  const all = () => board.shots;
  const active = () => !desk.hidden;
  const shot = () => all().find((s) => s.id === current);
  const number = (i) => String(i + 1).padStart(2, "0");
  const index = () => all().indexOf(shot());
  const done = (id) => !!card(id) && ready(card(id));
  const caption = (s) => s.name.trim() || "未命名镜头";
  const opt = (value, textContent) => el("option", { value, textContent });
  const label = (text, child) => el("label", {}, text, child);
  const muted = (text) => el("p", { className: "sh-note", textContent: text });
  const root = () => "/api/boards/" + board.id;
  let current = "", rendered = "", lastList = "", lastStage = "", lastTimeline = "", lastExport = "";
  const making = (id) => BoardFlow.running().filter((d) => d.shot === id).length;      // 这个镜头正在生图的张数
  let selected = null, shotFilm = null, busy = false, blocked = false, draggingId = "";

  function status() {
    const text = blocked ? "保存冲突" : saveFailed ? "没保存上" : dirty || saving ? "正在保存…" : "已保存";
    for (const id of ["sh-saved", "board-saved"]) {
      if ($(id).textContent !== text) $(id).textContent = text;
      $(id).classList.toggle("bad", blocked || saveFailed);
    }
  }

  function reset(keep) {
    blocked = false;
    $("sh-conflict")?.remove();
    if (!keep) {
      current = "";
      selected = null;
      switchView(false);
    }
    invalidate();
  }
  function invalidate() {
    rendered = lastList = lastStage = lastTimeline = lastExport = "";
  }
  function switchView(on) {
    if (!board) return;
    if (!on) desk.querySelectorAll("video").forEach((v) => v.pause());
    desk.hidden = !on;
    document.body.classList.toggle("in-shots", on);
    $("free-mode").setAttribute("aria-pressed", String(!on));
    $("shot-mode").setAttribute("aria-pressed", String(on));
    if (on) draw();
    else placeDock();
  }
  function clean() {
    for (const s of all()) {
      for (const key of ["images", "videos", "inputs"]) s[key] = s[key].filter(card);
      for (const key of ["image", "video"]) if (!card(s[key])) s[key] = null;
      for (const id of Object.keys(s.bridges)) if (!s.images.includes(id)) delete s.bridges[id];
    }
  }
  async function flush() {
    const original = board;
    await save();
    if (original !== board || blocked || dirty || saving) throw new Error("请先完成保存，核对画布后再试。");
  }
  function conflict() {
    blocked = true;
    status();
    if ($("sh-conflict")) return;
    const bar = el("div", { id: "sh-conflict", role: "alert" }, "另一窗口已修改画布。本窗口的草稿尚未保存。",
      button("另存为新画布", async () => {
        const copy = { ...board, schema: 2, rev: 1, name: Array.from(board.name).slice(0, 34).join("") + " 副本" };
        const { id } = await send("/api/boards", { name: copy.name });
        await send("/api/boards/" + id + "?format=2", copy);
        await openBoard(id, true);
      }), button("放弃本地修改", async () => {
        if (confirm("放弃本窗口未保存的画布修改并加载最新版本？")) {
          past = [];
          await Drafts.remove(backupName(board.id));
          await openBoard(board.id, true);
        }
      }));
    document.body.append(bar);
  }
  function modal(title, ...nodes) {
    $("sh-title").textContent = title;
    $("sh-error").hidden = true;
    body.replaceChildren(...nodes);
    if (!dialog.open) dialog.showModal();
  }
  const action = (text, run, cls = "calm") => {
    const btn = el("button", { type: "button", textContent: text, className: cls });
    btn.onclick = async () => {
      if (busy) return;
      busy = btn.disabled = $("sh-close").disabled = true;
      $("sh-error").hidden = true;
      try { await run(); }
      catch (e) {
        if (!dialog.open) toast(e.message);
        else { $("sh-error").hidden = false; $("sh-error").textContent = e.message; }
      } finally { busy = btn.disabled = $("sh-close").disabled = false; }
    };
    return btn;
  };
  dialog.oncancel = (e) => { if (busy) e.preventDefault(); };
  $("sh-close").onclick = () => dialog.close();
  // 加入候选。镜头还没有采用版，或采用的那条没做成，就直接采用
  const spent = (id) => {
    const c = card(id), j = c?.type === "video" && jobOf(c);
    return !c || (c.type === "video" && !!j && (["failed", "cancelled"].includes(j.status) || (j.status === "done" && !j.video)));
  };
  function join(s, c) {
    const kind = c.type, ids = s[kind + "s"];
    if (!ids.includes(c.id)) ids.push(c.id);
    if (s[kind] && !spent(s[kind])) return false;
    s[kind] = c.id;
    return true;
  }
  function blank() {
    return { id: newId(), name: "", group: shot()?.group || "", seconds: 5, config: {}, inputs: [], images: [], videos: [],
      image: null, video: null, bridges: {}, framing: "", camera: "", action: "", dialogue: "", audio: "", props: "",
      imagePrompt: "", videoPrompt: "" };
  }
  function select(id) {
    current = id;
    selected = null;
    draw();
    $("sh-rows").querySelector('[aria-current="true"]')?.scrollIntoView({ block: "nearest" });
    $("sh-reel").querySelector('[aria-current="true"]')?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  function add(copy = false, initial = null) {
    if (all().length >= 40) throw new Error("每张画布最多 40 个分镜。");
    const s = copy ? { ...structuredClone(shot()), id: newId(), name: Array.from(caption(shot())).slice(0, 74).join("") + " 副本" } : blank();
    const where = copy ? index() + 1 : all().length;
    if (initial) join(s, initial);
    change(() => { all().splice(where, 0, s); });
    select(s.id);
    $("sh-name")?.focus();
  }
  function move(from, to) {
    if (from === to || from < 0 || to < 0 || to >= all().length) return;
    change(() => all().splice(to, 0, ...all().splice(from, 1)));
    select(current);
  }
  function attach(c) {
    const pick = el("select", { id: "sh-assign" }, ...all().map((s, i) => opt(s.id, number(i) + " · " + caption(s))),
      opt("", "＋ 新建分镜"));
    pick.value = current || "";
    modal("加入分镜", label("目标镜头", pick), muted("镜头还没有采用版时直接采用，已有的保持不变。"),
      action("加入候选", () => {
        if (pick.value) {
          const s = all().find((row) => row.id === pick.value);
          if (!s || !card(c.id)) throw new Error("卡片或镜头已变化，请重新选择。");
          change(() => join(s, c));
          select(s.id);
        } else add(false, c);
        dialog.close();
        switchView(true);
      }, "main"));
  }
  $("free-mode").onclick = () => switchView(false);
  $("shot-mode").onclick = () => switchView(true);
  $("sh-project").onclick = () => BoardFlow.settings();
  $("sh-add").onclick = guarded(() => add());
  $("sh-copy").onclick = guarded(() => add(true));
  $("sh-up").onclick = () => move(index(), index() - 1);
  $("sh-down").onclick = () => move(index(), index() + 1);
  $("sh-remove").onclick = () => {
    if (!shot() || !confirm("只删除这个分镜？画布卡片、作品和自由故事条都会保留。")) return;
    const i = index();
    change(() => { all().splice(i, 1); current = all()[i]?.id || all().at(-1)?.id || ""; selected = null; });
  };
  $("sh-undo").onclick = () => { invalidate(); undo(); };

  function needsReview(s, i) {
    const bridge = s.bridges[card(s.video)?.from] || s.bridges[s.image];
    if (!bridge) return false;
    const prev = all()[i - 1];
    return !prev || prev.id !== bridge.shot || !done(prev.video) || card(prev.video).job !== bridge.job;
  }
  function list() {
    const rows = all();
    const key = JSON.stringify([current, rows.map((s, i) => [s.id, s.name, s.group, s.seconds, s.image, s.video, s.images.length, s.videos.length,
      making(s.id), s.video && jobOf(card(s.video))?.status, done(s.video), needsReview(s, i)])]);
    if (key === lastList) return;
    lastList = key;
    $("sh-count").textContent = rows.length;
    const children = [];
    rows.forEach((s, i) => {
      if (s.group && s.group !== rows[i - 1]?.group) children.push(el("h3", { textContent: s.group }));
      const line = el("button", { type: "button", className: "sh-row", draggable: true },
        el("strong", {}, number(i)), el("span", {}, el("b", { textContent: caption(s) }),
          el("small", {}, s.seconds + " 秒 · " + (making(s.id) ? "正在生图" : needsReview(s, i) ? "请复核衔接" :
            done(s.video) ? "视频已采用" : s.video && !spent(s.video) ? "视频制作中" : s.videos.length ? "视频待采用" : s.image ? "首帧已采用" : s.images.length ? "首帧待采用" : "还没有首帧"))));
      line.setAttribute("aria-current", String(s.id === current));
      line.onclick = () => select(s.id);
      line.ondragstart = (e) => { draggingId = s.id; e.dataTransfer.setData("text/plain", s.id); };
      line.ondragover = (e) => { if (draggingId) e.preventDefault(); };
      line.ondrop = (e) => { e.preventDefault(); move(rows.findIndex((v) => v.id === draggingId), i); draggingId = ""; };
      line.ondragend = () => { draggingId = ""; };
      children.push(line);
    });
    $("sh-rows").replaceChildren(...children);
    $("sh-up").disabled = index() <= 0;
    $("sh-down").disabled = index() === rows.length - 1;
    $("sh-copy").disabled = $("sh-remove").disabled = !shot();
    $("sh-heading").textContent = shot() ? number(index()) + " · " + caption(shot()) : "分镜工作台";
  }

  function modelRows(kind) {
    if (kind === "video") return channelList();
    return (state.models?.models || []).filter((m) => m.category === kind);
  }
  const modelName = (m) => m ? fullName(m) : "未配置或已停用";
  function fallback(kind) {
    if (board.settings[kind + "Model"]) return board.settings[kind + "Model"];
    if (kind === "video") return defaultEngine();
    return state.models?.defaults[kind];
  }
  function fields(s) {
    const key = JSON.stringify([s?.id, s?.inputs, board.cast, board.settings, state.models, channelList().map((m) => m.id), state.default_channel]);
    if (rendered === key) return;
    rendered = key;
    const area = $("sh-fields");
    const scroll = area.dataset.shot === s?.id ? area.scrollTop : 0;
    area.dataset.shot = s?.id || "";
    area.replaceChildren();
    if (!s) return;
    const pair = (...kids) => el("div", { className: "sh-pair" }, ...kids);
    function field(k, title, max, lines = 0, placeholder = "", obj = s) {
      const input = el(lines ? "textarea" : "input", { id: "sh-" + k, value: obj[k] || "", maxLength: max, placeholder });
      if (lines) input.rows = lines;
      input.oninput = () => {
        if (s !== shot()) return;
        if (input.value || obj === s) obj[k] = input.value;
        else delete obj[k];
        markDirty();
        list(); timeline();
      };
      return label(title, input);
    }
    const seconds = el("input", { id: "sh-seconds", type: "number", min: 1, max: 60, step: 1, value: s.seconds });
    seconds.onchange = () => {
      if (!seconds.value || !seconds.checkValidity()) { seconds.value = s.seconds; return toast("时长需为 1 到 60 的整数。"); }
      change(() => { s.seconds = Number(seconds.value); });
    };
    const prompts = ["image", "video"].map((kind) => {
      const node = field(kind + "Prompt", kind === "image" ? "图片提示词" : "视频提示词", 5000, 3, "补充这个镜头的要求");
      if (Creative.available()) node.append(button("提示词助手", () => Creative.open(node.querySelector("textarea"), {
        task: kind === "video" ? "motion" : "polish", preferred: s.config.textModel || board.settings.textModel,
        source: s.image ? { url: picture(card(s.image)), asset: card(s.image).asset } : null
      }), "", "quiet"));
      return node;
    });
    const configs = el("details", {}, el("summary", {}, "模型、风格与继承"));
    for (const [kind, title] of [["image", "图片"], ["video", "视频"], ["text", "文字"]]) {
      const name = kind + "Model", rows = modelRows(kind);
      const origin = board.settings[name] ? "项目" : "默认配置";
      const picker = el("select", { id: "sh-" + name }, opt("", origin + " · " + modelName(rows.find((m) => m.id === fallback(kind)))),
        ...(kind === "video" ? VideoInputs.options(rows) : groupedOptions(rows, modelTitle)));
      if (s.config[name] && !rows.some((m) => m.id === s.config[name])) picker.append(opt(s.config[name], "已停用，请重新选择"));
      picker.value = s.config[name] || "";
      configs.append(label(title + "模型", picker));
      const size = kind === "video" && el("select", { id: "sh-videoSize" });
      const paint = () => size && VideoInputs.sizeSetting(size, picker.value || fallback("video"), s.config.videoSize, board.settings.videoSize);
      picker.onchange = () => { change(() => { if (picker.value) s.config[name] = picker.value; else delete s.config[name]; }); paint(); };
      if (!size) continue;
      paint();
      size.onchange = () => change(() => { if (size.value) s.config.videoSize = size.value; else delete s.config.videoSize; });
      configs.append(label("视频清晰度", size));
    }
    const ratio = el("select", { id: "sh-ratio" }, opt("", "继承 · " + (board.settings.ratio || "自动")),
      ...["1:1", "16:9", "9:16", "4:3", "3:4"].map((r) => opt(r, r)));
    ratio.value = s.config.ratio || "";
    ratio.onchange = () => change(() => { if (ratio.value) s.config.ratio = ratio.value; else delete s.config.ratio; });
    configs.append(label("构图比例", ratio), field("style", "风格", 200, 0, board.settings.style || "继承项目", s.config),
      field("prompt", "补充要求", 2000, 2, board.settings.prompt || "继承项目", s.config),
      field("negative", "负面提示词", 1000, 2, board.settings.negative || "继承项目", s.config),
      button("恢复项目设置", () => { rendered = ""; change(() => { s.config = {}; }); }, "", "quiet"));
    const inputs = el("div", { className: "sh-inputs" });
    for (const id of [...new Set([...board.cast, ...s.inputs])]) {
      const c = card(id);
      const title = profileCards[id]?.name || c.text?.slice(0, 16) || "参考图";
      inputs.append(button(title + (board.cast.includes(id) ? " · 全局" : " ×"), () => {
        if (board.cast.includes(id)) return toast("全局输入请到项目设置中调整。");
        change(() => { s.inputs = s.inputs.filter((k) => k !== id); });
      }, "", "quiet"));
    }
    area.append(field("name", "镜头名称", 80), pair(field("group", "分组", 48), label("时长（秒）", seconds)),
      pair(field("framing", "景别", 80, 0, "近景、全景"), field("camera", "运镜", 300, 0, "推近、跟拍")),
      field("action", "动作", 1000, 2), field("props", "道具", 500), field("dialogue", "对白", 1000, 2),
      field("audio", "声音", 500), el("strong", {}, "角色、场景与参考图"), inputs,
      button("选择输入", () => pick("inputs")), ...prompts, configs);
    area.scrollTop = scroll;
  }

  function stage(s) {
    const versions = $("sh-versions"), visual = $("sh-visual");
    const ids = s ? [...s.images, ...s.videos] : [];
    if (!ids.includes(selected)) selected = s?.video || s?.image || ids[0] || null;
    const prev = all()[index() - 1];
    const warning = !!s && needsReview(s, index());
    const key = JSON.stringify([current, selected, warning, s?.image, s?.video, prev?.video, done(prev?.video), ids.map((id) =>
      [id, card(id)?.job, jobOf(card(id))?.status, done(id)])]);
    if (key === lastStage) return;
    lastStage = key;
    visual.replaceChildren();
    versions.replaceChildren();
    $("sh-actions").hidden = $("sh-detail").hidden = !s;
    $("sh-warning").hidden = !warning;
    $("sh-warning").textContent = "上一镜顺序或采用版已变化。当前首帧和成片已保留，请复核衔接。";
    $("sh-tail").disabled = !prev || !done(prev.video);
    $("sh-time").disabled = !done(selected);
    if (!s) {
      const strip = el("div", { className: "sh-example", ariaHidden: "true" });
      for (const crop of ["v1", "v4", "v3"]) {
        strip.append(el("div", { className: "shot " + crop }, el("img", { src: "/static/sample/lianfeng.jpg", alt: "" })));
      }
      visual.append(el("div", { className: "sh-placeholder" }, strip,
        el("h2", {}, "从第一个镜头开始"),
        el("p", {}, "写下画面描述，或从画布选取素材。分镜和自由故事条分别保存。"),
        button("＋ 新增第一个镜头", () => add(), "", "main")));
      return;
    }
    if (!selected) {
      visual.append(el("div", { className: "sh-placeholder" }, el("h2", {}, "写下镜头内容或添加首帧"),
        el("p", {}, "使用支持文生视频的模型时，可以直接预览生视频。")));
    } else {
      const c = card(selected);
      const image = c.type === "image";
      if (done(c.id)) visual.append(el("video", { src: clip(c), poster: picture(c), controls: true, playsInline: true, preload: "metadata", id: "sh-player" }));
      else visual.append(el("img", { src: picture(c, true), alt: image ? "候选图" : "视频封面" }));
      const job = jobOf(c);
      const title = image ? "首帧" : "视频";
      const toolbar = el("div", { className: "sh-over" });
      const adopted = s[c.type] === c.id;
      if (image || ready(c)) {
        toolbar.append(button(adopted ? "取消采用" : "采用为" + title, () => {
          rendered = "";
          change(() => { s[c.type] = adopted ? null : c.id; });
        }, "", adopted ? "calm" : "main"));
        toolbar.append(button("放大预览", () => look([c], true)));
      } else toolbar.append(el("span", {}, job?.error || "视频处理中…"));
      toolbar.append(button("移出候选", () => {
        if (adopted && !confirm("移出后将取消采用，保留原卡片。继续吗？")) return;
        rendered = "";
        change(() => {
          s[c.type + "s"] = s[c.type + "s"].filter((id) => id !== c.id);
          if (adopted) s[c.type] = null;
          delete s.bridges[c.id];
        });
      }));
      visual.append(toolbar);
    }
    for (const [kind, name] of [["image", "首帧"], ["video", "视频"]]) {
      const items = s[kind + "s"];
      const line = el("div", { className: "sh-strip" }, el("strong", {}, name + " " + items.length));
      if (!items.length) line.append(muted("还没有候选版本"));
      items.forEach((id, i) => {
        const c = card(id);
        const node = el("button", { type: "button", className: "sh-take", title: name + "版本 " + (i + 1) },
          el("img", { src: picture(c), alt: name + "版本 " + (i + 1) }),
          el("span", {}, kind === "video" && !done(id) ? (spent(id) ? "没做成" : "制作中") : s[kind] === id ? "✓ 采用" : "V" + (i + 1)));
        node.setAttribute("aria-pressed", String(id === selected));
        node.onclick = () => { selected = id; stage(s); };
        line.append(node);
      });
      versions.append(line);
    }
  }

  function pick(type) {
    const s = shot(), inputs = type === "inputs";
    const pool = board.cards.filter((c) => inputs ? ["character", "scene", "image", "text"].includes(c.type) :
      c.type === "image" || ready(c));
    const cards = el("div", { className: "sh-picker" });
    for (const c of pool) {
      const media = ["image", "video"].includes(c.type);
      const already = (inputs ? [...s.inputs, ...board.cast] : s[c.type + "s"]).includes(c.id);
      const name = { video: "视频", image: "图片", text: "文本", scene: "场景", character: "角色" }[c.type];
      const btn = action((already ? "已加入 · " : "") + name, () => {
        if (s !== shot() || !card(c.id)) throw new Error("请重新选择分镜。");
        change(() => {
          if (inputs) s.inputs.push(c.id);
          else { join(s, c); selected = c.id; }
        });
        dialog.close();
      }, "sh-pick");
      btn.disabled = already;
      if (media) btn.prepend(el("img", { src: picture(c), alt: name }));
      else btn.prepend(el("strong", { textContent: profileCards[c.id]?.name || c.text?.slice(0, 60) || name }));
      cards.append(btn);
    }
    modal(inputs ? "选择角色、场景或参考图" : "选择画布候选版本", pool.length ? cards : muted("当前画布暂无可用卡片。"),
      button("回到自由画布添加素材", () => { dialog.close(); switchView(false); }));
  }

  function append(s, c, bridge = null) {
    if (!all().includes(s) || board.cards.length >= 200) throw new Error("未加入分镜，请在素材库中查看结果或检查画布容量。");
    const parent = card(c.from);
    let adopted = false;
    change(() => {
      if (parent) placeAfter(c, parent);
      else freeSpot(c, 0, 0);
      board.cards.push(c);
      adopted = join(s, c);
      if (bridge) s.bridges[c.id] = bridge;
      if (s === shot()) selected = c.id;
    });
    return adopted;
  }
  function appendImage(s, asset, from = null, bridge = null) {
    sizes.set(asset.id, [asset.width, asset.height]);
    return append(s, { id: newId(), type: "image", x: 0, y: 0, asset: asset.id, from }, bridge);
  }

  async function extract(previous) {
    const s = shot(), prior = all()[index() - 1];
    const src = card(previous ? prior?.video : selected);
    if (!src || !ready(src)) throw new Error("请先选一条已完成的视频。");
    const at = previous ? null : $("sh-player").currentTime;
    const link = previous ? { shot: prior.id, job: src.job } : null;
    const asset = await send("/api/assets/from-job", { job: src.job, at });
    toast(appendImage(s, asset, src.id, link) ? "已取出这一帧，并设为本镜首帧。" : "已提取为候选图，点击「采用为首帧」即可使用。");
  }
  $("sh-pick").onclick = () => pick("versions");
  $("sh-upload").onclick = () => $("sh-file").click();
  $("sh-file").onchange = guarded(async () => {
    const file = $("sh-file").files[0], s = shot();
    $("sh-file").value = "";
    if (!file || !s) return;
    const form = new FormData();
    form.append("image", file);
    appendImage(s, await send("/api/assets?original=true", form));
  });
  for (const [id, previous] of [["sh-tail", true], ["sh-time", false]]) {
    $(id).onclick = guarded(async () => {
      $(id).disabled = true;
      try { await extract(previous); }
      finally { lastStage = ""; stage(shot()); }
    });
  }

  // 后台做好的图放进对应镜头
  function receive(sid, asset) {
    const s = all().find((row) => row.id === sid);
    if (!s || board.cards.length >= 200) return false;
    const adopted = appendImage(s, asset);
    toast(`第 ${number(all().indexOf(s))} 镜的图片做好了，${adopted ? "已设为首帧。" : "在候选里。"}`);
    return true;
  }

  async function review(operation) {
    const s = shot(), image = operation === "image";
    if (!s) return;
    if (board.cards.length >= 200) throw new Error("请先移除不用的画布节点。");
    await flush();
    const request = { rev: board.rev, shot: s.id, operation };
    const path = root();
    const plan = await send(path + "/plan", request);
    if (s !== shot() || board.rev !== plan.revision || dirty || saving) throw new Error("分镜已变化，请重新预览。");
    const id = plan.model || fallback(operation);
    const model = modelRows(operation).find((m) => m.id === id);
    const max = model?.max_refs ?? 0;
    const n = VideoInputs.counts(!!plan.first, [], plan.sources.length);
    const project = s.config.ratio || board.settings.ratio || "";
    let use = VideoInputs.mode(n, "", model), frame = null;
    const toggle = el("div", { className: "frame-choice", hidden: true });
    const warn = el("div", { className: "input-warning", hidden: true });
    const ratio = el("select", { className: "film-ratio", ariaLabel: "画幅比例", hidden: true });
    const size = el("select", { className: "film-ratio", ariaLabel: "清晰度", hidden: true });
    const heading = el("strong");
    const origin = s.config[operation + "Model"] ? "分镜" : board.settings[operation + "Model"] ? "项目" : "默认配置";
    const bill = () => {
      heading.textContent = [origin, modelName(model), model && (image ? modelFee(model) : videoCost(model, size.value, s.seconds))].filter(Boolean).join(" · ");
    };
    size.onchange = bill;
    const refs = el("div", { className: "flow-refs" });
    if (plan.first) refs.append(el("figure", {}, el("img", { src: "/api/assets/" + plan.first, alt: "首帧" }), el("figcaption", {}, "首帧")));
    plan.sources.forEach((aid, i) => refs.append(el("figure", {}, el("img", { src: "/api/assets/" + aid, alt: "" }),
      el("figcaption", {}, "参考图 " + (i + 1)))));
    const update = choice => {
      use = choice;
      VideoInputs.toggle(toggle, n, use, update, model);
      refs.querySelectorAll("figcaption").forEach((v, i) => { v.textContent = use === "reference" ? "参考图 " + (i + 1) :
        i || use === "last" ? "尾帧" : "首帧"; });
      VideoInputs.ratioPicker(ratio, model, use, frame ?? (use === "text" ? project : ""), (v) => { frame = v; });
      VideoInputs.sizePicker(size, model, use, size.value || plan.size);
      bill();
    };
    if (!image && model) update(use);
    else bill();
    const error = !model ? "请先选择有效的模型。" : !plan.prompt ? "请补充画面或动作描述。" :
      !image ? VideoInputs.problem(model, n, use, s.seconds) :
      plan.sources.length > max ? "参考图数量超过当前模型上限 " + max + " 张。" : "";
    // 改一处设置后，用新的设置重新核对
    const redo = (edit) => guarded(async () => {
      if (s !== shot() || board.rev !== request.rev) throw new Error("分镜已变化，请重新预览。");
      dialog.close();
      rendered = "";
      change(edit);
      await review("video");
    })();
    if (!image && error && plan.prompt) {
      const times = model ? VideoInputs.choices(model, use).times : [];
      const near = fitTime(times, s.seconds), actions = [];
      if (times.length && near !== s.seconds) actions.push(["把这个镜头改成 " + near + " 秒", () => redo(() => { s.seconds = near; })]);
      const canDraw = use === "text" && model && !model.inputs?.text && modelRows("image").length;
      VideoInputs.suggest(warn, error, n, use, (m) => redo(() => { s.config.videoModel = m.id; }),
        { seconds: s.seconds, actions, draw: canDraw && (() => { dialog.close(); guarded(review)("image"); }) });
    }
    const confirm = action(image ? "生成一张图片" : "生成 " + s.seconds + " 秒视频", async () => {
      if (s !== shot() || board.rev !== request.rev || dirty || saving || blocked) throw new Error("分镜已变化，请重新预览。");
      const live = modelRows(operation).find((m) => m.id === id);
      if (!live || live.revision !== model.revision) throw new Error("模型配置已变更，请重新预览。");
      const text = confirm.textContent;
      confirm.textContent = "正在提交…";
      try {
        if (image) {
          await BoardFlow.draw(path + "/render", { ...request, id, revision: model.revision || "" });
          dialog.close();
          return;
        }
        const response = await send(path + "/shot-video", { ...request, id, mode: use, ratio: ratio.value, size: size.value, revision: model.revision || "" });
        const adopted = append(s, { type: "video", id: newId(), job: response.id, from: s.image, x: 0, y: 0 });
        dialog.close();
        await save();
        await poll();
        toast(adopted ? "已提交，做好后直接用在这个镜头。" : "已加入候选列表，原采用版保留。");
      } finally { confirm.textContent = text; }
    }, "main");
    confirm.id = "sh-confirm";
    confirm.disabled = !!error;
    modal("分镜 " + number(index()) + (image ? " · 生图预览" : " · 视频预览"),
      heading, el("p", { id: "sh-composed", textContent: plan.prompt }), refs,
      ...(!image ? [toggle, el("div", { className: "sh-options" }, size, ratio), warn] : []),
      muted(error ? (warn.hidden ? error : "") :
        (!image && model.inputs?.provisional && use !== "first" ? VideoInputs.unsure : "") +
        "确认后把以上内容发给所选模型。" + payNote({ ...model, category: operation }) + "。"), confirm);
  }
  $("sh-image").onclick = guarded(() => review("image"));
  $("sh-video").onclick = guarded(() => review("video"));

  function timeline() {
    const items = all(), clips = items.map((s) => card(s.video));
    const gaps = items.flatMap((s, i) => done(s.video) ? [] : [number(i)]);
    const key = JSON.stringify([current, items.map((s) => [s.id, s.video, s.seconds, done(s.video), card(s.video)?.job])]);
    const readyAll = !!items.length && !gaps.length;
    const time = items.reduce((sum, s) => sum + (done(s.video) ? lengthOf(card(s.video)) || s.seconds : s.seconds), 0);
    const target = items.reduce((sum, s) => sum + s.seconds, 0);
    const measured = readyAll && clips.every((c) => jobOf(c)?.actual_seconds > 0);
    $("sh-duration").textContent = !items.length ? "按采用版顺序拼接" :
      items.length + " 镜 · 设定 " + clipTime(target) + "\n" + (gaps.length ? "待补 " + gaps.join("、") :
        (measured ? "实际片长 " : "预计片长 ") + clipTime(time));
    if (key !== lastTimeline) {
      lastTimeline = key;
      $("sh-reel").replaceChildren(...items.map((s, i) => {
        const btn = el("button", { type: "button", title: caption(s) }, el("b", {}, number(i)));
        btn.setAttribute("aria-current", String(s.id === current));
        if (done(s.video)) btn.append(el("img", { src: picture(clips[i]), alt: caption(s) }));
        else btn.append(el("small", {}, "缺片"));
        btn.onclick = () => select(s.id);
        return btn;
      }));
    }
    const same = readyAll && shotFilm?.jobs.join() === clips.map((c) => c.job).join();
    const exportKey = JSON.stringify([key, same, shotFilm?.id, shotFilm?.status, shotFilm?.done, film?.status]);
    if (exportKey === lastExport) return;
    lastExport = exportKey;
    const play = button("连播分镜", () => watchStory(clips, "分镜时间线 · 连播"));
    play.disabled = !readyAll;
    const bar = $("sh-export");
    bar.replaceChildren(play);
    if (same && shotFilm.status === "done") {
      bar.append(el("a", { className: "main", href: "/api/films/" + shotFilm.id + "/video?download=1",
        download: shotFilm.name, textContent: "下载分镜成片" }));
    } else {
      const running = shotFilm?.status === "running" || film?.status === "running";
      const go = button(running ? "正在导出…" : "导出分镜", async () => {
        await flush();
        const rev = board.rev;
        const review = items.flatMap((s, i) => needsReview(s, i) ? [number(i)] : []);
        const warning = review.length ? "第 " + review.join("、") + " 镜的前镜已变更。确认保留当前衔接后再导出。" : "";
        modal("导出分镜时间线", ...(warning ? [muted(warning)] : []), muted("按镜头顺序拼接 " + items.length + " 段采用版，不改动自由故事条。"),
          action(review.length ? "已复核，保留并导出" : "确认导出", async () => {
            if (dirty || blocked || rev !== board.rev) throw new Error("请重新核对时间线。");
            await send(root() + "/film?timeline=shots&rev=" + rev + (review.length ? "&reviewed=true" : ""));
            dialog.close();
            await poll();
          }, "main"));
      }, "", "main");
      go.disabled = !readyAll || running;
      bar.append(go);
      if (same && shotFilm.status === "failed") bar.append(muted(shotFilm.error));
    }
  }
  function draw() {
    if (!board) return;
    const badges = new Map();
    all().forEach((s, i) => {
      for (const id of [s.image, s.video].filter(Boolean)) {
        if (!badges.has(id)) badges.set(id, []);
        badges.get(id).push(number(i));
      }
    });
    for (const [id, node] of nodes) {
      const badge = node.querySelector(".sh-badge");
      if (badges.has(id)) {
        const title = "采用 · " + badges.get(id).join(" / ");
        if (!badge) node.append(el("span", { className: "sh-badge", textContent: title, title }));
        else if (badge.title !== title) badge.textContent = badge.title = title;
      } else badge?.remove();
    }
    if (!active()) return;
    if (!shot()) { current = all()[0]?.id || ""; selected = null; }
    status();
    $("sh-undo").disabled = !past.length;
    desk.classList.toggle("sh-empty", !all().length);
    list();
    fields(shot());
    stage(shot());
    timeline();
  }
  return { reset, active, clean, draw, select, modelRows, modelName, fallback, conflict, flush, blocked: () => blocked, status, switchView, add, attach, receive,
    film: (item) => { shotFilm = item; }, exporting: () => shotFilm?.status === "running" };
})();
