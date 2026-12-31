"use strict";

// 图片和视频各自保留输入。生成结果、参考图、画布和视频共用素材编号。
const Pictures = (() => {
  const desk = $("picture-desk"), modal = $("picture-view"), select = $("picture-model");
  const sources = [];
  let pendingRefresh = false;
  let gallery = { page: 1, pages: 1, items: [] }, favorites = false, current = null;
  let models = [], signature = "", saving = false, ticket = 0, previewTicket = 0, started = false;
  const url = (asset) => "/api/assets/" + asset.id + "?full=1";
  const thumb = (id) => "/api/assets/" + id;
  const selected = () => models.find((m) => m.id === select.value);
  const limit = () => selected()?.max_refs ?? 0;
  const report = (message, error = false, node = modal.open ? $("picture-info") : $("picture-status")) => {
    node.textContent = message;
    node.classList.toggle("bad", error);
  };
  const failed = (e) => report(e.message || "暂时无法加载，请重试。", true);
  async function get(path) {
    const response = await fetch(path, { signal: AbortSignal.timeout(15000) });
    if (response.status === 401) location.replace("/login");
    const body = await response.json();
    if (!response.ok) throw new Error(body.error);
    return body;
  }

  function mode(pictures) {
    desk.hidden = !pictures;
    $("video-desk").hidden = pictures;
    const address = new URL(location.href);
    if (pictures) address.searchParams.set("mode", "image");
    else address.searchParams.delete("mode");
    history.replaceState(null, "", address);
    if (pictures) {
      if (pendingRefresh) changed();
      else load(gallery.page).catch(failed);
    }
    window.scrollTo(0, 0);
  }

  function sync() {
    const next = (state.models?.models || []).filter((m) => m.category === "image");
    const preferred = state.models?.defaults.image;
    $("picture-config").hidden = $("ed-config").hidden = !state.access.personal;
    const key = JSON.stringify([next, preferred]);
    if (key !== signature) {
      models = next;
      signature = key;
      const choices = groupedOptions(next, modelTitle);
      const kept = next.some((m) => m.id === select.value) ? select.value : preferred;
      if (!kept) choices.unshift(el("option", { value: "", textContent: choices.length ? "请选择模型" : "未配置图片模型" }));
      select.replaceChildren(...choices);
      select.value = kept || "";
      updateForm();
    }
    if (!started) {
      started = true;
      restore();
      if (new URL(location.href).searchParams.get("mode") === "image") mode(true);
    }
    drawLive();
  }

  function updateForm() {
    const cap = limit();
    $("picture-cap").textContent = !selected() ? "请选择可用模型，已有作品仍可查看。" :
      (cap ? "直接写描述即可生图，添加图片后自动切换为编辑。" : "当前模型只支持文生图。") + (selected().price ? modelFee(selected()) + "。" : "");
    $("picture-mode").textContent = sources.length > 1 ? "多图编辑" : sources.length ? "图生图" : "文生图";
    $("source-count").textContent = cap ? sources.length + " / " + cap : "";
    $("add-source").disabled = saving || sources.length >= cap;
    $("import-picture").disabled = saving;
    const picker = $("picture-ratio"), ratios = selected()?.image_ratios || [];
    for (const option of picker.options) {
      option.disabled = option.hidden = !!(option.value && ratios.length && !ratios.includes(option.value));
    }
    const problem = imageProblem(selected(), sources.length, picker.value);
    $("picture-run").disabled = saving || !!problem;
    if (selected() && problem) $("picture-cap").textContent = problem;
    else if (selected()?.requires_image) $("picture-cap").textContent = "当前模型需要参考图，最多可使用 " + cap + " 张。";
    if (!$("picture-run").disarm) $("picture-run").textContent = uploading ? "正在上传…" : saving ? "正在提交…" : sources.length ? "生成新版本" : "生成一张图片";
    select.disabled = saving || !models.length;
    $("picture-bill").textContent = !selected() ? "" : selected().shared ?
      "使用管理员提供的接口，费用由站点承担。" : "使用你自己配置的接口，服务商从你的账户扣费。";
    keep();
    $("sources").replaceChildren(...sources.map((item, i) => {
      const move = el("button", { type: "button", textContent: "前移", disabled: saving || !i });
      move.onclick = () => { sources.splice(i - 1, 0, ...sources.splice(i, 1)); updateForm(); };
      const remove = el("button", { type: "button", textContent: "移除", disabled: saving });
      remove.onclick = () => { sources.splice(i, 1); updateForm(); };
      return el("div", { className: "picture-source" }, el("img", { src: thumb(item.id), alt: "" }),
        el("span", { textContent: i ? "参考图 " + i : "原图" }), move, remove);
    }));
  }

  let draftReady = false, draftTimer = 0, uploading = false;
  function clearDraft() {
    sources.length = 0;
    $("picture-prompt").value = "";
    $("source-files").value = "";
    if (!saving) report("");
    updateForm();
    clearTimeout(draftTimer);
    Drafts.set("picture", { ratio: $("picture-ratio").value });
    $("picture-prompt").focus({ preventScroll: true });
  }
  function keep() {
    $("clear-picture").disabled = !draftReady || uploading || !(sources.length || $("picture-prompt").value);
    if (!draftReady) return;
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => Drafts.set("picture", { prompt: $("picture-prompt").value, sources: sources.map((s) => s.id), ratio: $("picture-ratio").value }), 300);
  }
  async function restore() {
    const draft = await Drafts.get("picture");
    if (draft && !$("picture-prompt").value && !sources.length) {
      $("picture-prompt").value = draft.prompt || "";
      $("picture-ratio").value = draft.ratio || "";
      for (const id of draft.sources || []) {
        try { await get("/api/pictures/" + id); sources.push({ id }); } catch { /* 图片已经删了 */ }
      }
    }
    draftReady = true;
    updateForm();
  }
  $("picture-prompt").addEventListener("input", keep);
  $("picture-ratio").addEventListener("change", () => { updateForm(); keep(); });

  async function upload(files, importOnly = false) {
    if (saving || !files.length || modal.open) return;
    if (!importOnly && sources.length + files.length > limit()) return report("请先选择支持相应参考图数量的图片模型。", true);
    uploading = saving = true;
    updateForm();
    try {
      for (const file of files) {
        if (!TYPES.includes(file.type)) throw new Error("请上传 JPG、PNG 或 WebP 图片。");
        const data = new FormData();
        data.append("image", file);
        const saved = await send("/api/assets?original=true", data);
        if (!importOnly) sources.push(saved);
      }
      report(importOnly ? "已导入图片作品。" : "已保存到图片作品，可调整参考图顺序。");
    } catch (e) { failed(e); }
    finally {
      $("import-file").value = $("source-files").value = "";
      uploading = saving = false;
      updateForm();
      changed();
    }
  }

  // 图片在后台做：提交后可以接着写下一张，刷新或离开页面也会继续。对方不报百分比，只显示已用时间。
  const cards = new Map(), handled = new Set();
  const mine = () => (state.drawings || []).filter((d) => !d.board && !handled.has(d.id) && !watchedDrawings.has(d.id));
  function buildCard(row) {
    const node = $("picture-card").content.firstElementChild.cloneNode(true), find = (s) => node.querySelector(s);
    find(".sketch").toggleAttribute("hidden", !!row.sources.length);
    find(".inputs").hidden = !row.sources.length;
    find(".inputs").replaceChildren(...row.sources.map((id, i) => el("img", { src: thumb(id), alt: i ? "参考图 " + i : "原图" })));
    find(".words").textContent = row.prompt;
    find(".meta").textContent = [row.model, row.ratio || "自动比例"].join(" · ");
    return node;
  }
  function tick() {
    for (const { node, row } of cards.values()) {
      const seconds = Math.max(0, Math.floor(Date.now() / 1000 - row.created));
      node.querySelector(".big").replaceChildren(...(seconds ? figures(seconds, true) : ["0", el("small", { textContent: "秒" })]));
    }
  }
  function dismiss(row) {
    handled.add(row.id);
    drawingSeen(row.id);
  }
  function drawLive() {
    const rows = mine(), running = rows.filter(active), broken = rows.filter((d) => d.status === "failed");
    const done = rows.filter((d) => d.status === "done");
    done.forEach(dismiss);
    for (const [id, card] of cards) if (!running.some((d) => d.id === id)) { card.node.remove(); cards.delete(id); }
    for (const row of running) {
      if (cards.has(row.id)) continue;
      const node = buildCard(row);
      cards.set(row.id, { node, row });
      $("picture-running").append(node);
    }
    tick();
    $("picture-live-count").textContent = running.length > 1 ? running.length + " 张" : "";
    $("picture-live-title").textContent = running.length ? "正在做" : "没做成";
    $("picture-live").hidden = !running.length && !broken.length;
    $("to-pictures").textContent = running.length ? `图片 · ${running.length} 张在做` : "图片";
    const key = broken.map((d) => d.id).join();
    if ($("picture-failed").dataset.key !== key) {
      $("picture-failed").dataset.key = key;
      $("picture-failed").replaceChildren(...broken.map((row) => el("div", { className: "picture-fail" },
        el("p", {}, row.error || "图片没有生成。", el("small", { textContent: brief(row.prompt).slice(0, 60) })),
        el("button", { type: "button", textContent: "按原样填回", onclick: () => refill(row) }),
        el("button", { type: "button", textContent: "知道了", onclick: () => { dismiss(row); drawLive(); } }))));
    }
    if (done.length) {
      const last = done.at(-1).asset;
      report(done.length > 1 ? done.length + " 张图片都做好了。" : "做好了，" + last.width + " × " + last.height + "。", false, $("picture-status"));
      changed();
    }
  }
  function refill(row) {
    dismiss(row);
    $("picture-prompt").value = row.prompt;
    $("picture-ratio").value = row.ratio || "";
    sources.splice(0, sources.length, ...row.sources.map((id) => ({ id })));
    updateForm();
    drawLive();
    $("picture-prompt").focus();
  }
  setInterval(() => { if (!desk.hidden && !document.hidden) tick(); }, 1000);

  $("picture-form").onsubmit = async (event) => {
    event.preventDefault();
    const row = selected(), prompt = $("picture-prompt").value.trim(), ratio = $("picture-ratio").value;
    if (saving || imageProblem(row, sources.length, ratio)) return;
    if (!prompt) return report("请填写画面描述。", true);
    const ids = sources.map((s) => s.id);
    // 同样的内容还在做，多半是手滑又点了一次
    if (mine().some((d) => active(d) && d.prompt === prompt && d.ratio === ratio && d.sources.join() === ids.join()) &&
      !sure($("picture-run"), "同样的正在画，再画一张？")) return;
    saving = true;
    updateForm();
    report("");
    try {
      const { drawing } = await send("/api/create/content", { category: "image", id: row.id,
        revision: row.revision, prompt, sources: ids, ratio, background: true });
      if (!(state.drawings ||= []).some((d) => d.id === drawing.id)) state.drawings.push(drawing);
      drawLive();
      report("已经开始画，可以接着写下一张。", false, $("picture-status"));
      const live = $("picture-live");
      if (narrow() || live.getBoundingClientRect().top < 68) glide(live);
      poll();
    } catch (e) {
      report(e.message || "生成失败，请稍后重试。", true, $("picture-status"));
    } finally {
      saving = false;
      updateForm();
    }
  };

  const kind = (row) => ({ inpaint: "局部重绘", outpaint: "扩图", upscale: "放大尺寸", cutout: "移除背景",
    erase: "手动去背景", upload: "上传", edit: "图生图", generate: "文生图" })[row.operation] || "素材";
  function draw() {
    const { page, pages, items, total } = gallery;
    $("picture-total").textContent = total + " 张";
    $("picture-total").title = gallery.limit ? `含画布和素材库在内，已存 ${gallery.stored} 张，最多 ${gallery.limit} 张` : "";
    if (gallery.stored > gallery.limit * 0.8) $("picture-total").textContent += `，素材已存 ${gallery.stored}/${gallery.limit}`;
    $("picture-empty").hidden = !!items.length;
    $("picture-empty").textContent = favorites ? "还没有收藏，打开图片即可收藏。" : "用一句描述生成第一张图，或上传原图开始修改。";
    $("picture-grid").replaceChildren(...items.map((row) => {
      const button = el("button", { type: "button", className: "picture-tile" },
        el("img", { src: thumb(row.id), alt: row.prompt || "上传的图片" }),
        el("span", { className: "tag", textContent: (row.favorite ? "★ " : "") + kind(row) }),
        el("strong", { textContent: brief(row.prompt || "") || "上传的原图" }),
        el("small", {}, row.width + " × " + row.height, el("span", {}, " · " + day(row.created * 1000))));
      button.onclick = () => preview(row);
      return button;
    }));
    $("picture-pager").hidden = pages < 2;
    $("picture-page").textContent = page + " / " + pages;
    $("picture-prev").disabled = page <= 1;
    $("picture-next").disabled = page >= pages;
    $("picture-all").setAttribute("aria-pressed", String(!favorites));
    $("picture-favorites").setAttribute("aria-pressed", String(favorites));
  }

  async function load(page, starred = favorites) {
    const seq = ++ticket;
    const data = await get("/api/pictures?page=" + page + "&favorites=" + starred);
    if (seq !== ticket) return false;
    gallery = data;
    favorites = starred;
    draw();
    return true;
  }
  function changed() {
    pendingRefresh = desk.hidden || modal.open;
    if (!pendingRefresh) load(1, false).catch(failed);
  }
  modal.onclose = () => {
    previewTicket++;
    if (pendingRefresh) changed();
  };
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !desk.hidden && !modal.open) load(gallery.page).catch(failed);
  });
  function useFrame(row) {
    if (modal.open) modal.close();
    mode(false);
    frameChoice = "";
    setPicked({ asset: row.id, url: url(row), ratio: row.width / row.height });
    $("photo").scrollIntoView({ block: "center" });
  }

  function preview(row) {
    modal.querySelector(".picture-details").scrollTop = 0;
    $("picture-remove").disarm?.();
    const seq = ++previewTicket;
    current = row;
    const index = gallery.items.findIndex((item) => item.id === row.id);
    $("picture-back").disabled = index < 0 || (!index && gallery.page === 1);
    $("picture-forward").disabled = index < 0 || (index === gallery.items.length - 1 && gallery.page === gallery.pages);
    $("picture-caption").textContent = kind(row);
    $("picture-reverse").hidden = !Creative.available();
    $("picture-large").src = url(row);
    $("picture-save").href = url(row);
    $("picture-save").download = "无界画布-" + row.id.slice(0, 8) + (row.png ? ".png" : ".jpg");
    $("picture-description").textContent = row.prompt || "";
    $("picture-spec").textContent = [row.model, row.width + " × " + row.height, day(row.created * 1000)].filter(Boolean).join(" · ");
    $("picture-star").textContent = row.favorite ? "★ 已收藏" : "☆ 收藏";
    $("picture-star").hidden = !row.operation;
    $("picture-parents").replaceChildren(...(row.sources || []).map((id, i) => {
      const btn = el("button", { type: "button" }, el("img", { src: thumb(id), alt: "" }), i ? "参考 " + i : "查看原图");
      btn.onclick = async () => {
        try {
          const parent = await get("/api/pictures/" + id);
          if (seq === previewTicket && modal.open) preview(parent);
        } catch (e) { failed(e); }
      };
      return btn;
    }));
    $("picture-info").textContent = "";
    $("picture-open-board").hidden = true;
    $("picture-place").disabled = true;
    $("picture-board").replaceChildren(el("option", { textContent: "正在读取画布…" }));
    $("picture-board-name").hidden = true;
    if (!modal.open) modal.showModal();
    get("/api/boards").then(({ boards }) => {
      if (seq !== previewTicket) return;
      $("picture-board").replaceChildren(...boards.map((b) => el("option", { value: b.id, textContent: b.name })),
        el("option", { value: "", textContent: "＋ 新建画布" }));
      $("picture-board-name").value = "画布 " + (boards.length + 1);
      $("picture-board-name").hidden = !!boards.length;
      $("picture-place").disabled = false;
    }).catch(failed);
  }
  async function step(direction) {
    const index = gallery.items.findIndex((r) => r.id === current.id);
    if (index < 0 || (direction < 0 ? $("picture-back") : $("picture-forward")).disabled) return;
    const adjacent = gallery.items[index + direction];
    if (adjacent) return preview(adjacent);
    try {
      if (await load(gallery.page + direction) && modal.open && gallery.items.length)
        preview(gallery.items.at(direction > 0 ? 0 : -1));
    } catch (e) { failed(e); }
  }
  function addCurrent(replace) {
    if (saving) return report("请等待当前操作结束。", true);
    if (limit() < (replace ? 1 : sources.length + 1))
      return report("请先选择支持相应数量参考图的编辑模型。", true);
    if (!replace && sources.some((r) => r.id === current.id)) return report("这张图已经在参考图中。");
    if (replace) sources.length = 0;
    sources.push(current);
    modal.close();
    updateForm();
    $("picture-prompt").focus();
  }
  $("picture-board").onchange = () => {
    $("picture-board-name").hidden = !!$("picture-board").value;
    $("picture-place").disabled = false;
    $("picture-open-board").hidden = true;
    report("");
  };
  $("picture-place").onclick = async () => {
    const seq = previewTicket;
    $("picture-place").disabled = true;
    $("picture-board").disabled = true;
    try {
      const board = $("picture-board").value, name = $("picture-board-name").value.trim();
      if (!board && !name) throw new Error("请输入新画布名称。");
      const { id } = await send("/api/pictures/" + current.id + "/board", { board, name });
      if (seq !== previewTicket) return;
      $("picture-open-board").href = "/board#" + id;
      $("picture-open-board").hidden = false;
      report("已加入画布。");
    } catch (e) { if (seq === previewTicket) { failed(e); $("picture-place").disabled = false; } }
    finally { $("picture-board").disabled = false; }
  };
  $("picture-star").onclick = async () => {
    const row = current;
    $("picture-star").disabled = true;
    try {
      const saved = await send("/api/pictures/" + row.id + "/favorite", { favorite: !row.favorite });
      if (current.id === row.id) {
        current = saved;
        $("picture-star").textContent = saved.favorite ? "★ 已收藏" : "☆ 收藏";
      }
      await load(gallery.page);
      if (favorites && !saved.favorite && current.id === saved.id) modal.close();
    } catch (e) { failed(e); }
    finally { $("picture-star").disabled = false; }
  };
  $("picture-editor").onclick = () => {
    if (!saving) ImageEditor.open(current, selected(), async (result) => {
      try { await load(1, false); } catch (e) { failed(e); }
      if (modal.open) preview(result);
    });
    else report("请等待当前操作完成。", true);
  };
  $("picture-remove").onclick = async () => {
    const row = current, node = $("picture-remove");
    if (saving) return report("请等待当前操作结束。", true);
    if (!sure(node, "删了找不回来，确定删除？")) return;
    node.disabled = true;
    try {
      await send("/api/library/delete", { kind: "image", id: row.id, rev: row.meta_rev || 0 });
      const at = sources.findIndex((s) => s.id === row.id);
      if (at >= 0) sources.splice(at, 1);
      if (picked?.asset === row.id) await removePicked();
      modal.close();
      updateForm();
      await load(gallery.page);
      report("图片已删除。");
    } catch (e) { failed(e); }
    finally { node.disabled = false; }
  };
  $("picture-frame").onclick = () => useFrame(current);
  $("picture-reference").onclick = () => addCurrent(false);
  $("picture-edit").onclick = () => addCurrent(true);
  $("picture-close").onclick = () => modal.close();
  $("picture-back").onclick = () => step(-1);
  $("picture-forward").onclick = () => step(1);
  modal.onkeydown = (e) => {
    if (e.target.matches("select, input")) return;
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") step(e.key === "ArrowRight" ? 1 : -1);
  };
  $("picture-all").onclick = () => load(1, false).catch(failed);
  $("picture-favorites").onclick = () => load(1, true).catch(failed);
  for (const [id, dir] of [["picture-prev", -1], ["picture-next", 1]]) {
    $(id).onclick = () => load(gallery.page + dir).then(() => $("picture-grid").scrollIntoView({ block: "start" })).catch(failed);
  }
  $("import-picture").onclick = () => $("import-file").click();
  $("import-file").onchange = () => upload([...$("import-file").files], true);
  $("add-source").onclick = () => $("source-files").click();
  $("source-files").onchange = () => upload([...$("source-files").files]);
  $("to-pictures").onclick = () => mode(true);
  $("to-video").onclick = () => mode(false);
  select.onchange = updateForm;
  $("image-polish").onclick = () => Creative.open($("picture-prompt"), {
    source: sources.length ? { asset: sources[0].id, url: thumb(sources[0].id) } : null
  });
  $("picture-reverse").onclick = () => Creative.open($("picture-prompt"), { task: "reverse",
    source: { asset: current.id, url: thumb(current.id) }, adopt: () => modal.close() });
  $("picture-collect").onclick = () => Materials.open({ asset: current.id });
  $("picture-library").onclick = () => Materials.open({ use: (ids, text) => {
    if (saving) throw new Error("请等待当前任务结束。");
    const prompt = [$("picture-prompt").value, text].filter(Boolean).join("\n");
    const extra = ids.filter((id) => !sources.some((r) => r.id === id));
    if (extra.length && sources.length + extra.length > limit())
      throw new Error("当前模型可用参考图数量不足，可选择「仅用文字」。");
    if (prompt.length > 5000) throw new Error("合并后超过 5000 字，请先精简画面描述。");
    sources.push(...extra.map((id) => ({ id })));
    if (text) $("picture-prompt").value = prompt;
    updateForm();
  } });
  async function refresh() {
    if (desk.hidden) return;
    try {
      await load(gallery.page);
      if (modal.open && current) {
        const id = current.id;
        const fresh = await get("/api/pictures/" + id);
        if (modal.open && current.id === id) {
          current = fresh;
          $("picture-star").textContent = current.favorite ? "★ 已收藏" : "☆ 收藏";
        }
      }
    } catch (e) { failed(e); }
  }
  return { sync, url, useFrame, changed, upload, refresh, clearDraft };
})();
