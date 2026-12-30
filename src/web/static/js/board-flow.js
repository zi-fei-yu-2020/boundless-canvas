"use strict";

// 画布中可编辑的输入线独立于作品来源线。只有确认运行才会调用生成接口。
const BoardFlow = (() => {
  const modal = $("flow-dialog"), body = $("flow-body");
  const labels = { text: "文本", generate: "生成图片", character: "角色", scene: "场景", image: "图片", video: "视频" };
  const prof = (c) => c && ["character", "scene"].includes(c.type);
  const special = (c) => !!c && (prof(c) || ["text", "generate"].includes(c.type));
  const target = (c) => c && ["generate", "image"].includes(c.type);
  const value = (c, k) => c?.config?.[k] || board.settings[k] || "";
  const origin = (c, k) => c?.config?.[k] ? "节点" : board.settings[k] ? "项目" : "默认配置";
  const snapshot = () => JSON.stringify([board.cards, board.story, board.links, board.settings, board.cast, profileCards, board.name, board.shots]);
  const option = (v, text) => el("option", { value: v, textContent: text });
  const note = (text) => el("p", { className: "flow-hint", textContent: text });
  const label = (text, field) => el("label", {}, text, field);
  const title = (c) => profileCards[c.id]?.name || c.text?.trim().slice(0, 32) || labels[c.type];
  let mouse = null, pending = false, drawing = null;
  function reset() {
    mouse = drawing = null;
    enginePicked = false;
    $("dock").dataset.key = "";
    if (modal.open && !pending) modal.close();
  }
  function open(name, ...children) {
    $("flow-title").textContent = name;
    $("flow-error").hidden = true;
    body.replaceChildren(...children);
    if (!modal.open) modal.showModal();
    modal.querySelector(".ct-body").scrollTop = 0;
  }
  function action(text, run, cls = "calm") {
    const btn = el("button", { type: "button", textContent: text, className: cls });
    btn.onclick = async () => {
      if (pending) return;
      pending = btn.disabled = $("flow-close").disabled = true;
      $("flow-error").hidden = true;
      try { await run(); }
      catch (e) {
        if (!modal.open) return toast(e.message);
        $("flow-error").hidden = false;
        $("flow-error").textContent = e.message;
      } finally { pending = btn.disabled = $("flow-close").disabled = false; }
    };
    return btn;
  }
  modal.oncancel = (e) => { if (pending) e.preventDefault(); };
  $("flow-close").onclick = () => modal.close();

  function place(item, point) {
    if (board.cards.length >= 200) throw new Error("每张画布最多 200 个节点。");
    const pos = point || toWorld(innerWidth / 2, (room().t + room().b) / 2);
    const c = { id: newId(), from: null, ...item };
    const size = boxOf(c);
    change(() => {
      freeSpot(c, pos.x - size.w / 2, pos.y - size.h / 2);
      board.cards.push(c);
    });
    reveal(c);
    choose([]);
    return c;
  }

  function profile(row, point = null) {
    const c = place({ type: row.kind, profile: row.id, profile_rev: row.rev }, point);
    profileCards[c.id] = { name: row.name, description: row.description, refs: row.refs };
    nodes.get(c.id).dataset.key = "";
    render();
  }

  function menu(point) {
    if (!board) return;
    const options = [
      ["shot", "分镜", "在工作台新增镜头"],
      ["text", "文本", "提示词或创意"],
      ["generate", "生成图片", "连接文字和参考图"],
      ["character", "角色", "选择角色和参考图"],
      ["scene", "场景", "引用场景设定"],
      ["upload", "上传图片", "从本机选择"],
      ["image", "图片素材", "浏览已保存的图片"],
      ["video", "视频作品", "复用已有视频"]
    ];
    const panel = el("div", { className: "flow-menu" });
    for (const [type, name, help] of options) {
      const item = action(name, async () => {
        modal.close();
        if (type === "shot") { Shots.switchView(true); Shots.add(); }
        else if (type === "text" || type === "generate") {
          const c = place({ type, text: "" }, point);
          if (type === "text") choose([c.id]);
        } else if (type === "upload") {
          const picker = el("input", { type: "file", accept: TYPES.join(","), multiple: true });
          picker.onchange = guard(() => addFiles(picker.files, point));
          picker.click();
        } else {
          const id = board.id;
          await save();
          if (dirty || id !== board.id) throw new Error("请先完成画布保存。");
          Materials.open({ category: type, board: { id, node: (r) => profile(r, point),
            reload: async () => { await openBoard(id, true); fitAll(); } } });
        }
      }, "flow-choice");
      item.dataset.type = type;
      item.append(el("small", { textContent: help }));
      panel.append(item);
    }
    open("添加节点", panel, note("将节点右侧的圆点拖到生图节点或图片上。按住 Shift 多选后可编组。"));
  }
  $("flow-new").onclick = $("flow-start").onclick = () => menu(null);
  $("flow-project").onclick = () => settings();

  function face(c, node, box) {
    node.classList.add("flow-card", "flow-" + c.type);
    const data = profileCards[c.id];
    const heading = data ? labels[c.type] + " · " + data.name : labels[c.type];
    box.append(el("strong", { textContent: heading }));
    if (data?.refs?.length) {
      box.append(el("div", { className: "flow-thumbs" }, ...data.refs.slice(0, 4).map((id) =>
        el("img", { src: "/api/assets/" + id, alt: "", draggable: false }))));
    }
    box.append(el("p", { textContent: data?.description || c.text || (c.type === "generate" ?
      "把文本或图片右侧的圆点拖到这里，再点开生成" : "点击编辑文字") }));
    node.setAttribute("aria-label", heading);
  }

  function validLink(a, b) {
    if (board.links.length >= 800) return "画布已达到连线上限。";
    if (!target(card(b))) return "请连接到生图节点或图片。";
    if (board.links.some(([x, y]) => x === a && y === b)) return "已经连接过了。";
    if (board.links.filter(([, y]) => y === b).length >= 16) return "最多连接 16 个输入。";
    const seen = new Set(), stack = [a];
    while (stack.length) {
      const id = stack.pop();
      if (id === b) return "这条连线会形成循环。";
      if (seen.has(id)) continue;
      seen.add(id);
      if (card(id)?.from) stack.push(card(id).from);
      for (const [x, y] of board.links) if (y === id) stack.push(x);
    }
    return "";
  }
  function ports(node, c) {
    if (target(c)) node.append(el("span", { className: "flow-port input", title: "接收文字和参考图" }));
    if (c.type === "video" || c.type === "generate") return;
    const port = el("button", { type: "button", className: "flow-port output", ariaLabel: "连接" + labels[c.type],
      title: "拖到生图节点或图片" });
    port.onpointerdown = (e) => {
      if (e.button || drawing) return;
      e.preventDefault();
      e.stopPropagation();
      port.setPointerCapture(e.pointerId);
      drawing = c.id;
      mouse = toWorld(e.clientX, e.clientY);
      choose([]);
      $("world").classList.add("flow-wiring");
    };
    port.onpointermove = (e) => {
      if (drawing !== c.id) return;
      mouse = toWorld(e.clientX, e.clientY);
      drawEdges();
    };
    port.onlostpointercapture = port.onpointercancel = port.onpointerup = (e) => {
      if (drawing !== c.id) return;
      drawing = mouse = null;
      $("world").classList.remove("flow-wiring");
      drawEdges();
      if (e.type !== "pointerup") return;
      const id = document.elementFromPoint(e.clientX, e.clientY)?.closest(".card")?.dataset.id;
      const problem = validLink(c.id, id);
      if (problem) return toast(problem);
      $("dock").dataset.key = "";
      change(() => board.links.push([c.id, id]));
      toast(card(id).type === "image" ? "已连接。选中图片后点「生成视频」可查看或断开输入。" : "已连接，点击目标节点可查看或断开输入。");
    };
    node.append(port);
  }

  function edges(svg, shape) {
    const groups = new Map();
    for (const c of board.cards) {
      const node = nodes.get(c.id);
      node.querySelector(".flow-group")?.remove();
      if (c.group) {
        if (!groups.has(c.group)) groups.set(c.group, []);
        groups.get(c.group).push(c);
      }
    }
    for (const list of groups.values()) {
      if (list.length < 2) continue;
      const b = bounds(list);
      svg.prepend(shape("rect", { x: b.l - 22, y: b.t - 38, width: b.r - b.l + 44, height: b.b - b.t + 60, rx: 20 }, "flow-bound"));
      const first = list.reduce((p, c) => p.y < c.y ? p : c);
      const handle = el("button", { type: "button", className: "flow-group", textContent: "整组 · " + list.length });
      handle.onclick = () => choose(list.map((c) => c.id));
      nodes.get(first.id).append(handle);
    }
    for (const [a, b] of [...board.links, ...(drawing ? [[drawing, null]] : [])]) {
      const src = card(a), dest = card(b);
      if (!src || (!dest && b)) continue;
      const x = src.x + boxOf(src).w, y = src.y + boxOf(src).h / 2;
      const u = dest ? dest.x : mouse.x, v = dest ? dest.y + boxOf(dest).h / 2 : mouse.y;
      const bend = Math.max(52, Math.abs(x - u) * .45);
      svg.append(shape("path", { d: ["M", x, y, "C", x + bend, y, u - bend, v, u, v].join(" ") },
        "flow-wire" + ((!dest || chosen.has(a) || chosen.has(b)) ? " on" : "")));
    }
  }

  function inputs(c) {
    const ids = [...new Set([...board.cast, ...board.links.filter(([, b]) => b === c.id).map(([a]) => a)])];
    if (!ids.length) return [];
    const list = el("div", { className: "flow-inputs" });
    for (const id of ids) {
      const item = card(id), linked = board.links.some(([a, b]) => a === id && b === c.id);
      const name = labels[item.type] + " · " + title(item) + (board.cast.includes(id) ? "（全局）" : "");
      const row = el("div", {}, el("span", { textContent: name, title: name }));
      if (linked) row.append(button("断开", () => {
        $("dock").dataset.key = "";
        change(() => { board.links = board.links.filter(([a, b]) => a !== id || b !== c.id); });
      }, "", "quiet"));
      list.append(row);
    }
    return [list];
  }
  function arrange() {
    // 有手动输入时按最长依赖路径分列，保留同列原有的上下顺序。
    const depths = new Map();
    function depth(c) {
      if (depths.has(c.id)) return depths.get(c.id);
      depths.set(c.id, 0);
      const parents = board.links.filter(([, b]) => b === c.id).map(([a]) => card(a));
      if (c.from && card(c.from)) parents.push(card(c.from));
      const n = parents.length ? 1 + Math.max(...parents.map(depth)) : 0;
      depths.set(c.id, n);
      return n;
    }
    const columns = [];
    for (const c of board.cards) (columns[depth(c)] ??= []).push(c);
    let x = 0;
    for (const col of columns) {
      col.sort((a, b) => a.y - b.y || a.x - b.x);
      const width = Math.max(...col.map((c) => boxOf(c).w));
      let y = -(col.reduce((h, c) => h + boxOf(c).h, 0) + (col.length - 1) * 56) / 2;
      for (const c of col) {
        const s = boxOf(c);
        c.x = x + (width - s.w) / 2;
        c.y = y;
        y += s.h + 56;
      }
      x += width + 128;
    }
  }
  function group() {
    const cards = chosenCards();
    const remove = cards[0]?.group && cards.every((c) => c.group === cards[0].group);
    const groupId = newId();
    $("dock").dataset.key = "";
    change(() => { for (const c of cards) { if (remove) delete c.group; else c.group = groupId; } });
    if (!remove) toast("点击组标签可选中整组，再拖动任一成员。");
  }
  function duplicate() {
    const list = chosenCards();
    if (!list.length) return;
    if (board.cards.length + list.length > 200) return toast("每张画布最多 200 个节点。");
    const mapping = new Map(list.map((c) => [c.id, newId()]));
    const links = board.links.filter(([, b]) => mapping.has(b)).map(([a, b]) => [mapping.get(a) || a, mapping.get(b)]);
    if (links.length + board.links.length > 800) return toast("连线数量超限。");
    const groups = new Map(), box = bounds(list);
    const copies = list.map((c) => {
      const next = { ...c, id: mapping.get(c.id), from: mapping.get(c.from) || c.from, y: c.y + box.b - box.t + 60 };
      if (next.group) {
        if (!groups.has(c.group)) groups.set(c.group, newId());
        next.group = groups.get(c.group);
      }
      return next;
    });
    change(() => {
      list.forEach((c, i) => { if (profileCards[c.id]) profileCards[copies[i].id] = profileCards[c.id]; });
      board.cards.push(...copies);
      board.links.push(...links);
    });
    choose([]);
    reveal(...copies);
  }

  function dock(panel, c) {
    panel.classList.add("write");
    const heading = el("div", { className: "setting" }, el("strong", { textContent: labels[c.type] }),
      button("收起", () => choose([]), "", "quiet"));
    panel.append(heading, ...inputs(c));
    if (prof(c)) {
      const data = profileCards[c.id];
      panel.append(el("strong", { textContent: data.name + " · 版本 " + c.profile_rev }),
        note(data.description || "已关联参考图"), note(data.refs.length + " 张参考图"));
    } else {
      const text = el("textarea", { id: "flow-text", value: c.text, maxLength: 5000,
        ariaLabel: labels[c.type] + "内容", placeholder: c.type === "text" ? "写下创意，拖动右侧圆点连接到目标…" : "可补充画面要求，或连接文本节点" });
      let typing = false;       // 一次连续输入算一步撤销
      text.onfocus = () => { typing = false; };
      text.oninput = () => {
        if (!card(c.id)) return;
        if (!typing) { typing = true; past.push(snapshot()); future = []; }
        change(() => { card(c.id).text = text.value; }, false);
      };
      panel.append(text);
      const tools = el("div", { className: "ct-line" });
      if (Creative.available()) tools.append(button("提示词助手", () => Creative.open(text, { preferred: value(c, "textModel") }), "", "quiet"));
      tools.append(button("节点设置", () => settings(c), "", "quiet"));
      if (c.type === "text") tools.append(button("生成视频", () => {
        drafts.set(c.id, text.value);
        choose([c.id], true);
      }, "film", "calm key"));
      panel.append(tools);
      if (c.type === "generate") {
        panel.append(note("图片模型 · " + origin(c, "imageModel") + " · " + modelName(c, "image")),
          button("预览并生成图片", () => review(c, "image", text.value), "", "main"));
      }
    }
    panel.append(el("div", { className: "row foot" }, button("复制节点", duplicate, "", "quiet"),
      button("移出画布", () => drop([c]), "", "quiet")));
  }

  function models(kind) {
    if (kind === "video") return channelList();
    return (state.models?.models || []).filter((m) => m.category === kind);
  }
  const personal = (kind) => kind === "video" ? (defaultEngine()) : state.models?.defaults[kind];
  const format = (m) => m ? fullName(m) : "未配置或不可用";
  function modelName(c, kind) {
    return format(models(kind).find((m) => m.id === (value(c, kind + "Model") || personal(kind))));
  }

  function settings(c = null) {
    const targetBoard = board, initial = c?.config || (c ? {} : board.settings);
    const controls = {}, sections = [];
    const name = el("input", { maxLength: 40, value: board.name });
    if (!c) sections.push(label("项目名称", name));
    const pair = el("div", { className: "ct-pair" });
    const ratio = el("select", { id: "flow-ratio" }, option("", c ? "继承 · " + (board.settings.ratio || "自动") : "自动"),
      ...["1:1", "16:9", "9:16", "4:3", "3:4"].map((r) => option(r, r)));
    ratio.value = initial.ratio || "";
    controls.ratio = ratio;
    pair.append(label("构图比例", ratio));
    controls.style = el("input", { id: "flow-style", value: initial.style || "", maxLength: 200,
      placeholder: c ? board.settings.style || "继承项目" : "例如 低饱和水彩" });
    pair.append(label("画面风格", controls.style));
    if (c?.type !== "text") sections.push(pair);
    for (const [kind, title] of [["text", "文字"], ["image", "图片"], ["video", "视频"]]) {
      if (c?.type === "text" && kind !== "text") continue;
      const key = kind + "Model";
      const inherited = c && board.settings[key] ? "项目" : "默认配置";
      const list = models(kind);
      const current = c && board.settings[key] || personal(kind);
      const pick = el("select", { id: "flow-" + key }, option("", inherited + " · " + format(list.find((m) => m.id === current))),
        ...list.map((m) => option(m.id, kind === "video" ? VideoInputs.label(m) : format(m))));
      if (initial[key] && !list.some((m) => m.id === initial[key])) pick.append(option(initial[key], "原选择已停用，请更换"));
      pick.value = initial[key] || "";
      controls[key] = pick;
      sections.push(label(title + "模型", pick));
    }
    for (const [key, title] of [["prompt", "补充提示词"], ["negative", "负面提示词"]]) {
      controls[key] = el("textarea", { id: "flow-" + key, rows: 2, maxLength: key === "prompt" ? 2000 : 1000,
        value: initial[key] || "", placeholder: c ? board.settings[key] || "留空继承项目设置" : "选填" });
      if (c?.type !== "text") sections.push(label(title, controls[key]));
    }
    const cast = el("div", { className: "flow-cast" });
    if (!c) {
      for (const item of board.cards.filter(prof)) {
        const input = el("input", { type: "checkbox", value: item.id, checked: board.cast.includes(item.id) });
        cast.append(el("label", {}, input, labels[item.type] + " · " + title(item)));
      }
      sections.push(el("strong", {}, "全局角色与场景"), cast.childElementCount ? cast : note("先从素材库添加角色或场景节点，再设为全局输入。"));
    }
    const saveSettings = action("保存设置", async () => {
      if (targetBoard !== board) throw new Error("画布已变更，请重新打开。");
      if (!name.value.trim()) throw new Error("请填写项目名称。");
      const config = Object.fromEntries(Object.entries(controls).map(([k, input]) => [k, input.value.trim()]).filter(([, v]) => v));
      $("dock").dataset.key = "";
      change(() => {
        if (c) card(c.id).config = config;
        else {
          board.name = name.value.trim();
          board.settings = config;
          board.cast = [...cast.querySelectorAll("input:checked")].map((input) => input.value);
        }
      });
      await flush();
      modal.close();
      toast("已保存，仅影响之后的生成。");
    }, "main");
    saveSettings.id = "flow-save";
    const footer = el("div", { className: "ct-line" });
    if (c) footer.append(action("恢复继承", () => { for (const field of Object.values(controls)) field.value = ""; }));
    footer.append(saveSettings);
    open(c ? "节点设置" : "项目设置", ...sections, note(c?.type === "text" ? "文字助手优先使用这个模型。" :
      "比例、风格和负面提示词将写入描述。输出尺寸以模型为准。节点留空时沿用项目设置。"), footer);
  }
  function pinnedEngine() {
    return !!(board && chosen.size === 1 && value(chosenCards()[0], "videoModel"));
  }
  function engineFor(c) {
    const id = value(c, "videoModel");
    enginePicked = !!id;
    engine = id || defaultEngine();
    if (!validEngine(engine)) engine = null;
  }
  function hasContext(c) {
    return !!(board.cast.length || board.links.some(([, b]) => b === c.id) ||
      ["style", "negative", "prompt", "videoModel"].some((k) => value(c, k)));
  }
  async function flush() {
    const before = board;
    await save();
    if (dirty || saving || before !== board) throw new Error("画布发生变化或保存未完成，请重新确认。");
  }

  // 正在后台生图的节点：卡片号 -> {from, n}
  const drawings = new Map();
  function badge(node, c) {
    const now = drawings.get(c.id);
    let tag = node.querySelector(".busy-tag");
    if (!now) return tag?.remove();
    if (!tag) node.append(tag = el("span", { className: "busy-tag" }));
    tag.textContent = `正在生图${now.n > 1 ? ` ${now.n} 张` : ""}，已用 ${Math.round((Date.now() - now.from) / 1000)} 秒`;
  }
  function tick() {
    for (const id of drawings.keys()) if (card(id) && nodes.get(id)) badge(nodes.get(id), card(id));
  }
  async function drawImage(original, nodeId, path, args) {
    const now = drawings.get(nodeId) || { from: Date.now(), n: 0 };
    now.n++;
    drawings.set(nodeId, now);
    choose([]);
    tick();
    toast("正在后台生图，通常要半分钟到两分钟，可以接着做别的。");
    try {
      const { asset } = await send(path, args);
      now.n--;
      if (!now.n) drawings.delete(nodeId);
      branch(original, nodeId, asset);
    } catch (e) {
      now.n--;
      if (!now.n) drawings.delete(nodeId);
      toast("图片没有生成：" + e.message, true);
    } finally { if (nodes.get(nodeId) && card(nodeId)) badge(nodes.get(nodeId), card(nodeId)); }
  }

  function branch(original, nodeId, asset) {
    if (board.id !== original.id || !card(nodeId) || board.cards.length >= 200)
      return toast("图片已存入作品，可从素材库重新加入画布。");
    const source = card(nodeId);
    const stillSelected = chosen.size === 1 && chosen.has(nodeId);
    sizes.set(asset.id, [asset.width, asset.height]);
    const next = { id: newId(), type: "image", asset: asset.id, from: nodeId, x: 0, y: 0 };
    change(() => {
      placeAfter(next, source);
      board.cards.push(next);
    });
    if (stillSelected) { choose([]); reveal(source, next); }
    toast("已生成新版本，原节点保留。");
  }
  async function upscale(c) {
    const original = board;
    const form = new FormData();
    form.append("operation", "upscale");
    form.append("factor", "2");
    const { asset } = await send("/api/pictures/" + c.asset + "/edit", form);
    branch(original, c.id, asset);
  }

  async function review(c, operation, draft, count = 1) {
    if (modal.open) return;
    await flush();
    const original = board, image = operation === "image";
    if (board.cards.length + count > 200) throw new Error("画布节点数将超过 200，请先移除不用的节点。");
    const args = { rev: board.rev, node: c.id, operation, draft };
    const root = "/api/boards/" + board.id;
    const plan = await send(root + "/plan", args);
    if (original !== board || dirty || board.rev !== plan.revision) throw new Error("画布已变化，请重新确认。");
    const id = image ? plan.model || personal("image") : engine;
    const row = models(operation).find((m) => m.id === id);
    const extras = image ? [] : [...(cardRefs.get(c.id) || [])];
    const videoOnly = image && cardRefs.get(c.id)?.length;
    const max = row?.max_refs ?? 0;
    const thumbnails = el("div", { className: "flow-refs" });
    const urls = plan.sources.map((aid) => "/api/assets/" + aid);
    const n = VideoInputs.counts(true, extras, urls.length);
    let use = VideoInputs.mode(n, cardModes.get(c.id), row);
    const toggle = el("div", { className: "frame-choice", hidden: true });
    const warning = el("div", { className: "input-warning", hidden: true });
    for (const [i, url] of [...urls, ...extras.map((r) => r.url)].entries()) {
      const kind = extras[i - urls.length]?.kind || "image";
      if (kind !== "image") {
        thumbnails.append(el("span", { textContent: kind === "audio" ? "音频参考" : "视频参考" }));
        continue;
      }
      thumbnails.append(el("figure", {}, el("img", { src: url, alt: "参考图 " + (i + 1) }),
        el("figcaption", {}, "参考 " + (i + 1))));
    }
    if (!image) thumbnails.prepend(el("figure", {}, el("img", { src: picture(c), alt: "首帧" }), el("figcaption", {}, "首帧")));
    const update = v => {
      use = v;
      VideoInputs.toggle(toggle, n, v, update, row);
      thumbnails.querySelectorAll("figcaption").forEach((b, i) => {
        b.textContent = v === "reference" ? "参考图 " + (i + 1) : i || v === "last" ? "尾帧" : "首帧";
      });
    };
    if (!image) update(use);
    const error = !row ? "没有可用模型，请在节点设置或我的配置中选择。" :
      !plan.prompt ? "请先填写提示词或连接文本。" :
      !image ? VideoInputs.problem(row, n, use, cardRatios.get(c.id), secs, pickedSize()) :
      urls.length + extras.length > max ? "参考图超出上限，当前最多 " + max + " 张。请调整输入或更换模型。" : "";
    if (!image && error && plan.prompt) VideoInputs.suggest(warning, error, n, use, m => {
      modal.close(); engine = m.id; enginePicked = true; dockEstimate(c);
      guard(review)(c, operation, draft, count);
    }, secs, cardRatios.get(c.id));
    const doing = image ? "生成一张图片" : `生成 ${count} 条 ${secs} 秒视频`;
    const commit = action(doing, async () => {
      const check = () => {
        if (original !== board || board.rev !== plan.revision || dirty || saving || !card(c.id))
          throw new Error("画布已变化，请关闭并重新预览。");
        const fresh = models(operation).find((m) => m.id === id);
        if (!fresh || fresh.revision !== row.revision || (!image && (engine) !== id))
          throw new Error("生成接口已变更，请重新确认。");
      };
      check();
      if (image) {
        modal.close();
        drawImage(original, c.id, root + "/render", { ...args, id, revision: row.revision });
        return;
      }
      commit.textContent = "正在提交…";
      try {
        {
          const files = [];
          for (const url of urls) {
            const res = await fetch(url + "?full=1");
            if (!res.ok) throw new Error("参考图无法读取。");
            const blob = await res.blob(), tmp = URL.createObjectURL(blob);
            try { files.push(await slim(blob, await loadImage(tmp), 1536)); }
            finally { URL.revokeObjectURL(tmp); }
          }
          check();
          await generate(c, plan.prompt, count, { files, draft, mode: use, accepted: () => modal.close() });
        }
      } finally { commit.textContent = doing; }
    }, "main");
    commit.id = "flow-confirm";
    commit.disabled = !!error;
    const source = !image && id !== (plan.model || personal("video")) ? "本次选择" : origin(c, operation + "Model");
    const heading = el("strong", {}, [source, format(row), row && modelFee({ ...row, category: operation })].filter(Boolean).join(" · "));
    const pay =
      "确认后把" + (thumbnails.childElementCount ? "文字和上方素材" : "文字") + "发给所选模型。" + (row ? payNote({ ...row, category: operation }) + "。" : "");
    open(image ? "确认生图输入" : "确认视频输入", heading,
      el("p", { id: "flow-composed", textContent: plan.prompt }), thumbnails,
      ...(videoOnly ? [note("视频面板临时上传的素材仅用于视频。生图请使用画布连线添加参考图。")] : []),
      toggle, warning, ...(error ? (warning.hidden ? [el("p", { className: "flow-bad", textContent: error })] : []) : [note(pay)]), commit);
  }
  return { badge, tick, snapshot, reset, arrange, special, group, duplicate, menu, profile, face, ports, edges, dock,
    inputs, engineFor, pinnedEngine, settings, hasContext, review, upscale, value };
})();
