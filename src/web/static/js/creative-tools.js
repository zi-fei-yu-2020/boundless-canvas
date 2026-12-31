"use strict";

// 创作页、设定编辑和画布共同使用。生成建议与采用建议是两个独立动作。
const Creative = (() => {
  const dialog = $("prompt-studio"), task = $("assist-task"), model = $("assist-model");
  const labels = { polish: "优化提示词", expand: "扩写创意", style: "转换风格", motion: "动作与运镜",
    describe: "看图描述", reverse: "反推提示词", character: "角色设定", turnaround: "角色三视图", scene: "场景设定" };
  const visual = () => ["describe", "reverse"].includes(task.value);
  const textModels = () => (state?.models?.models || []).filter((m) => m.category === "text");
  const option = (value, textContent) => el("option", { value, textContent });
  let context, original, active = 0, output = null, offered = [];
  function notice(text = "") {
    $("assist-status").hidden = !text;
    $("assist-status").textContent = text;
  }
  function configure() {
    const image = context.image, vision = visual() && !image;
    const rows = (state.models?.models || []).filter((m) => m.category === (image ? "image" : "text")
      && (!image || !m.requires_image) && (!vision || (m.tools || "").split(",").includes("vision")));
    offered = rows;
    const id = rows.some((m) => m.id === model.value) ? model.value : context.preferred || state.models?.defaults[image ? "image" : "text"];
    model.replaceChildren(...groupedOptions(rows, modelTitle));
    if (!rows.some((m) => m.id === id)) model.prepend(option("", rows.length ? "请选择付费模型" : "暂无可用模型"));
    model.value = id || "";
    model.disabled = !rows.length;
    $("style-label").hidden = task.value !== "style";
    $("visual-label").hidden = !vision;
    $("assist-run").disabled = !model.value;
    $("assist-run").textContent = image ? "生成一张图片" : "生成建议稿";
    noteCost();
    $("ratio-label").hidden = !image;
    $("assist-input-title").textContent = image ? "画面描述" : "原稿与要求";
    $("assist-result").hidden = true;
    notice(!rows.length && vision ? "还没有能看图的文字模型。请在「我的配置」编辑文字模型，勾选「能看图」。" : "");
  }
  function noteCost() {
    const row = offered.find((m) => m.id === model.value);
    $("assist-note").textContent = [visual() && !context.image ? "图片会压缩后发送" : "只发送文字", row && payNote(row)].filter(Boolean).join("，") + "。";
  }
  function open(target, options = {}) {
    if (!state || dialog.open) return;
    context = { target, ...options };
    active = 0;
    model.disabled = $("assist-run").disabled = $("assist-close").disabled = false;
    $("assist-input").readOnly = $("assist-style").readOnly = false;
    original = target.value;
    output = null;
    $("ct-title").textContent = options.image ? "生成视频首帧" : "提示词助手";
    $("assist-input").value = original || options.seed || "";
    $("assist-style").value = "";
    $("assist-title").textContent = options.image ? "图片模型" : "文字模型";
    $("task-label").hidden = !!options.image;
    task.replaceChildren(...Object.entries(labels).filter(([k]) => options.source || !["reverse", "describe"].includes(k))
      .map(([k, v]) => option(k, v)));
    task.value = options.task || "polish";
    task.disabled = false;
    model.replaceChildren();
    if (options.source) $("assist-ref").src = options.source.url;
    else $("assist-ref").removeAttribute("src");
    configure();
    dialog.showModal();
    dialog.querySelector(".ct-body").scrollTop = 0;
  }
  task.onchange = configure;
  model.onchange = () => {
    $("assist-run").disabled = !model.value;
    $("assist-result").hidden = true;
    noteCost();
    notice();
  };
  $("assist-run").onclick = async () => {
    const row = offered.find((m) => m.id === model.value);
    if (!row || active) return;
    if (!state.models?.models.some((m) => m.id === row.id && m.revision === row.revision))
      return notice("模型配置已变化，请重新打开助手。");
    const text = $("assist-input").value.trim();
    const image = context.image, opened = context;
    if (!text && !visual()) return notice("请先写下创意或设定。");
    const style = $("assist-style").value.trim();
    if (task.value === "style" && !style) return notice("请填写目标风格。");
    active = 1;
    model.disabled = task.disabled = $("assist-run").disabled = true;
    $("assist-close").disabled = !image;      // 画图在后台做，关掉窗口也不会丢
    $("assist-input").readOnly = $("assist-style").readOnly = true;
    $("assist-result").hidden = true;
    notice(" ");
    const stop = ticking($("assist-status"), image ? "正在生成图片，通常要半分钟到两分钟。关掉窗口也会继续，做好后在图片作品里。" : "正在生成。");
    try {
      if (image) {
        const made = await drawAndWait("/api/create/content", { category: "image", id: row.id, revision: row.revision, prompt: text, ratio: $("assist-ratio").value },
          () => !dialog.open || context !== opened);
        if (!made) return;
        output = made;
        $("image-result").src = Pictures.url(output);
        $("assist-download").href = Pictures.url(output);
        Pictures.changed();
      } else {
        const form = new FormData();
        for (const [k, v] of Object.entries({ id: row.id, revision: row.revision, task: task.value, prompt: text, style }))
          form.append(k, v);
        if (visual()) {
          const src = context.source;
          if (src.asset) form.append("asset", src.asset);
          else if (src.from) form.append("job", src.from);
          else if (src.file) form.append("image", src.file, "input.jpg");
          else throw new Error("请重新选择图片。");
        }
        const reply = await send("/api/create/assist", form);
        $("draft-result").value = reply.text;
      }
      $("draft-label").hidden = !!image;
      $("image-result").hidden = $("assist-download").hidden = !image;
      $("assist-apply").textContent = image ? "用作视频首帧" : "采用提示词";
      $("assist-run").textContent = "重新生成";
      $("assist-discard").textContent = image ? "先不用" : "放弃";
      $("assist-result").hidden = false;
      stop();
      notice(image ? "已保存到图片作品。" : "可编辑建议稿，采用后才会替换原文。");
      $("assist-apply").scrollIntoView({ block: "nearest" });
    } catch (e) { stop(); if (context === opened) notice(e.message); }
    finally {
      stop();
      if (context !== opened) return;
      active = 0;
      model.disabled = task.disabled = $("assist-run").disabled = $("assist-close").disabled = false;
      $("assist-input").readOnly = $("assist-style").readOnly = false;
    }
  };
  $("assist-apply").onclick = () => {
    if (active) return;
    if (context.image) Pictures.useFrame(output);
    else {
      const text = $("draft-result").value.trim(), target = context.target;
      if (!text || text.length > 5000) return notice("请将建议稿调整为 1 至 5000 字。");
      if (!target.isConnected) return notice("原来的输入框已关闭，请先复制建议稿。");
      if (target.value !== original && !confirm("原稿已经修改，确认用建议稿替换吗？")) return;
      target.value = text;
      target.dispatchEvent(new Event("input", { bubbles: true }));
    }
    dialog.close();
    context.adopt?.();
  };
  const locked = () => active && !context.image;
  $("assist-close").onclick = $("assist-discard").onclick = () => { if (!locked()) dialog.close(); };
  dialog.oncancel = (e) => { if (locked()) e.preventDefault(); };
  return { open, available: () => textModels().length > 0 };
})();

const Materials = (() => {
  const dialog = $("materials"), form = $("lib-form"), browser = $("lib-browser");
  const kinds = { "": "全部", image: "图片", video: "视频", character: "角色", scene: "场景" };
  const option = (value, textContent) => el("option", { value, textContent });
  const mediaUrl = (r) => r.kind === "video" ? media(r, "frame") :
    r.refs && !r.refs.length ? "" : "/api/assets/" + (r.refs?.[0] || r.id);
  const boardPage = !!$("space");
  let page = 1, category = "", marked = false, sequence = 0, timer, editing, selecting, savedFilter;
  let projects = [], refs = [], changed = false, wait = false, onUse, boardContext;
  function message(text = "", bad = false) {
    $("lib-status").textContent = text;
    $("lib-status").classList.toggle("bad", bad);
  }
  const fail = (e) => message(e.message, true);
  function fill(select, choices, label) {
    const before = select.value;
    select.replaceChildren(option("", label), ...choices.map((c) => option(c.id, c.name)));
    if (choices.some((c) => c.id === before)) select.value = before;
  }
  function listMode() {
    form.hidden = true;
    browser.hidden = false;
    $("lib-video").pause();
    $("lib-grid").replaceChildren();
    $("lib-title").textContent = selecting ? "选择参考图" : "素材库";
    $("lib-create").textContent = selecting ? "完成选择" : "＋ 新建设定";
    $("lib-tabs").hidden = !!selecting;
    dialog.querySelector(".ct-body").scrollTop = 0;
  }
  function card(r) {
    const title = r.name || r.description || brief(r.prompt || "") || (r.kind === "image" ? "画布里的图片" : "未命名");
    const cover = mediaUrl(r);
    const art = cover ? el("img", { src: cover, alt: "", loading: "lazy" }) : el("span", { className: "lib-letter", textContent: title.slice(0, 1) });
    const selected = selecting && refs.includes(r.id);
    const open = el("button", { type: "button", className: "lib-open", title },
      art, el("span", { className: "lib-type", textContent: selected ? "已选择" : kinds[r.kind] }),
      el("strong", { textContent: title }), el("small", { textContent: [r.folder, ...(r.tags || []), r.refs ? r.refs.length + " 张参考图" : day(r.created * 1000)].filter(Boolean).join(" · ") }));
    open.onclick = () => {
      if (!selecting) return edit(r);
      if (refs.includes(r.id)) refs.splice(refs.indexOf(r.id), 1);
      else if (refs.length < 8) refs.push(r.id);
      else return message("最多 8 张参考图。", true);
      changed = true;
      open.querySelector(".lib-type").textContent = refs.includes(r.id) ? "已选择" : "图片";
      message("已选择 " + refs.length + " 张。");
    };
    const star = el("button", { type: "button", className: "lib-star", textContent: r.favorite ? "★" : "☆",
      ariaLabel: (r.favorite ? "取消收藏 " : "收藏 ") + title });
    star.onclick = async () => {
      star.disabled = true;
      try {
        await send("/api/library/save", { id: r.id, kind: r.kind, rev: r.rev, favorite: !r.favorite });
        await load(page);
      } catch (e) { fail(e); star.disabled = false; }
    };
    return el("div", { className: "lib-item" }, open, ...(selecting ? [] : [star]));
  }
  async function load(n = 1) {
    clearTimeout(timer);
    const ticket = ++sequence;
    const params = new URLSearchParams({ page: n, q: $("lib-search").value.trim(), kind: selecting ? "image" : category,
      folder: $("lib-folder").value, project: $("lib-project").value, favorite: marked });
    for (const button of $("lib-tabs").children) button.setAttribute("aria-pressed", String(button.dataset.kind === category));
    $("lib-starred").setAttribute("aria-pressed", String(marked));
    try {
      const response = await fetch("/api/library?" + params, { signal: AbortSignal.timeout(15000) });
      if (response.status === 401) return location.replace("/login");
      const data = await response.json();
      if (ticket !== sequence || !dialog.open) return;
      if (!response.ok) throw new Error(data.error);
      projects = data.projects;
      fill($("lib-folder"), data.folders.map((name) => ({ id: name, name })), "全部文件夹");
      fill($("lib-project"), projects, "全部画布");
      $("lib-folders").replaceChildren(...data.folders.map((v) => option(v, v)));
      if (!browser.hidden) {
        page = data.page;
        $("lib-grid").replaceChildren(...data.items.map(card));
        $("lib-count").textContent = data.total ? data.total + " 项" : "没有匹配的素材。试试其他筛选条件，或在图片创作页导入图片。";
        $("lib-pages").hidden = data.pages <= 1;
        $("lib-page").textContent = page + " / " + data.pages;
        $("lib-prev").disabled = page === 1;
        $("lib-next").disabled = page === data.pages;
      }
    } catch (e) { if (ticket === sequence) fail(e); }
  }
  function showRefs() {
    $("lib-refs").replaceChildren(...refs.map((id, i) => {
      const remove = el("button", { type: "button", ariaLabel: "移除参考图 " + (i + 1), textContent: "×" });
      remove.onclick = () => { refs.splice(i, 1); changed = true; showRefs(); };
      const first = el("button", { type: "button", title: "设为封面", textContent: i ? "设为封面" : "封面", disabled: !i });
      first.onclick = () => { refs.unshift(...refs.splice(i, 1)); changed = true; showRefs(); };
      return el("div", {}, el("img", { src: "/api/assets/" + id, alt: "" }), remove, first);
    }));
  }
  function controls() {
    const type = $("lib-kind").value;
    $("lib-turn").hidden = type !== "character";
    $("lib-writing").hidden = !editing.refs || !Creative.available();
    $("lib-use").hidden = $("lib-text").hidden = !onUse || editing.kind === "video";
    $("lib-delete").hidden = !editing.id || editing.kind === "video";      // 视频在作品列表里删
    $("lib-send").hidden = !editing.id || (editing.refs && !editing.refs.length && !boardContext?.node);
    $("lib-link").hidden = true;
    $("lib-place").disabled = false;
  }
  function edit(row) {
    message();
    $("lib-delete").disarm?.();
    editing = row;
    changed = false;
    selecting = false;
    const profile = !!row.refs;
    browser.hidden = true;
    form.hidden = false;
    $("lib-title").textContent = profile ? (row.id ? kinds[row.kind] + "设定 · 版本 " + row.rev : "新建设定") : "整理" + kinds[row.kind];
    $("lib-kind-label").hidden = $("lib-description-label").hidden = $("lib-add-ref").hidden = $("lib-ref-hint").hidden = !profile;
    $("lib-kind").disabled = !!row.id;
    $("lib-kind").value = row.kind;
    $("lib-name").required = profile;
    $("lib-name").value = row.name || "";
    $("lib-directory").value = row.folder || "";
    $("lib-tags").value = (row.tags || []).join("，");
    $("lib-description").value = row.description || "";
    $("lib-origin").textContent = row.prompt || "";
    $("lib-image").hidden = row.kind !== "image";
    $("lib-video").hidden = row.kind !== "video";
    if (row.kind === "video") $("lib-video").src = media(row, "video");
    if (row.kind === "image") $("lib-image").src = mediaUrl(row) + "?full=1";
    refs = [...(row.refs || [])];
    showRefs();
    fill($("lib-target"), projects, "新建画布");
    $("lib-target").value = boardContext?.id || projects[0]?.id || "";
    controls();
    dialog.querySelector(".ct-body").scrollTop = 0;
  }
  function draft() {
    return { kind: editing.refs ? $("lib-kind").value : editing.kind, id: editing.id || "", rev: editing.rev || 0,
      name: $("lib-name").value.trim(), description: $("lib-description").value.trim(), refs,
      tags: $("lib-tags").value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
      folder: $("lib-directory").value.trim(), favorite: !!editing.favorite };
  }
  function back() {
    if (wait || (changed && !confirm("放弃尚未保存的修改？"))) return;
    changed = false;
    message();
    listMode();
    load(page);
  }
  function close() {
    if (wait) return;
    if (selecting) return finishSelection();
    if (changed && !confirm("放弃尚未保存的修改？")) return;
    dialog.close();
  }
  async function open(options = {}) {
    if (!state || dialog.open) return;
    selecting = changed = marked = false;
    category = options.category || "";
    onUse = options.use;
    boardContext = options.board;
    $("lib-search").value = $("lib-folder").value = $("lib-project").value = "";
    message();
    listMode();
    dialog.showModal();
    if (options.asset) edit({ kind: "character", refs: [options.asset] });
    await load();
  }
  function finishSelection() {
    selecting = false;
    form.hidden = false;
    browser.hidden = true;
    page = savedFilter.page;
    marked = savedFilter.marked;
    $("lib-search").value = savedFilter.q;
    $("lib-project").value = savedFilter.project;
    $("lib-folder").value = savedFilter.folder;
    $("lib-title").textContent = savedFilter.title;
    showRefs();
    message();
  }
  for (const [key, label] of Object.entries(kinds)) {
    const btn = el("button", { type: "button", textContent: label });
    btn.dataset.kind = key;
    btn.onclick = () => { category = key; load(); };
    $("lib-tabs").append(btn);
  }
  $("lib-add-ref").onclick = () => {
    selecting = true;
    savedFilter = { page, marked, title: $("lib-title").textContent, q: $("lib-search").value,
      project: $("lib-project").value, folder: $("lib-folder").value };
    $("lib-search").value = $("lib-folder").value = $("lib-project").value = "";
    marked = false;
    listMode();
    load();
  };
  $("lib-kind").onchange = controls;
  $("lib-create").onclick = () => selecting ? finishSelection() : edit({ kind: category === "scene" ? "scene" : "character", refs: [] });
  $("lib-assist").onclick = () => Creative.open($("lib-description"), { task: $("lib-kind").value, seed: $("lib-name").value });
  $("lib-turn").onclick = () => Creative.open($("lib-description"), { task: "turnaround", seed: $("lib-name").value });
  $("lib-close").onclick = close;
  $("lib-back").onclick = back;
  dialog.oncancel = (event) => { event.preventDefault(); close(); };
  dialog.onclose = () => {
    sequence++;
    $("lib-video").pause();
    $("lib-video").removeAttribute("src");
    if (!boardPage) { Pictures.refresh(); poll(); }
  };
  $("lib-prev").onclick = () => load(page - 1);
  $("lib-next").onclick = () => load(page + 1);
  $("lib-search").oninput = () => { clearTimeout(timer); timer = setTimeout(load, 220); };
  $("lib-folder").onchange = $("lib-project").onchange = () => load();
  $("lib-starred").onclick = () => { marked = !marked; load(); };
  form.oninput = (event) => { if (event.target.id !== "lib-target") changed = true; };
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (wait) return;
    wait = true;
    form.inert = true;
    try {
      const row = await send("/api/library/save", draft());
      edit(row);
      message("已保存。");
    } catch (e) { fail(e); }
    finally { wait = false; form.inert = false; }
  };
  $("lib-target").onchange = () => { $("lib-link").hidden = true; $("lib-place").disabled = false; };
  $("lib-place").onclick = async () => {
    if (wait) return;
    if (changed) return message("请先保存修改。", true);
    wait = true;
    try {
      const target = $("lib-target").value;
      if (boardContext?.node && target === boardContext.id && editing.refs) {
        boardContext.node(editing);
        dialog.close();
        return;
      }
      const reply = await send("/api/library/board", { kind: editing.kind, id: editing.id, rev: editing.rev,
        board: target, name: [...editing.name].slice(0, 40).join("") || "画布 " + (projects.length + 1) });
      $("lib-place").disabled = true;
      if (reply.id === boardContext?.id) {
        await boardContext.reload();
        dialog.close();
      } else {
        $("lib-link").href = "/board#" + reply.id;
        if (boardPage) $("lib-link").target = "_blank";
        $("lib-link").rel = "noopener";
        $("lib-link").hidden = false;
        message(reply.added ? "已加入画布。" : "画布里已经有这份素材。");
      }
    } catch (e) { fail(e); }
    finally { wait = false; }
  };
  async function apply(textOnly) {
    if (wait || !onUse) return;
    if (changed || !editing.id) return message("请先保存修改。", true);
    wait = true;
    try {
      const ids = textOnly ? [] : editing.refs || [editing.id];
      const text = editing.refs ? [editing.name, editing.description].filter(Boolean).join("，") : textOnly ? editing.prompt || editing.name : "";
      if (!ids.length && !text) throw new Error("没有可带入的内容。");
      await onUse(ids, text);
      dialog.close();
    } catch (e) { fail(e); }
    finally { wait = false; }
  }
  $("lib-delete").onclick = async () => {
    if (wait || !editing.id) return;
    if (!sure($("lib-delete"), "删了找不回来，确定删除？")) return;
    wait = true;
    try {
      await send("/api/library/delete", { kind: editing.kind, id: editing.id, rev: editing.rev });
      changed = false;
      listMode();
      await load(page);
      message("已删除。");
    } catch (e) { fail(e); }
    finally { wait = false; }
  };
  $("lib-use").onclick = () => apply(false);
  $("lib-text").onclick = () => apply(true);
  return { open };
})();
