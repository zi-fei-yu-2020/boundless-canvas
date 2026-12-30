"use strict";

const ImageEditor = (() => {
  const dialog = $("editor"), mask = $("ed-mask"), ctx = mask.getContext("2d");
  const art = $("ed-art"), source = $("ed-original"), result = $("ed-result");
  const viewport = $("ed-scroll"), model = $("ed-model");
  const actions = [...$("ed-modes").querySelectorAll("button")];
  let asset, preferred, finish, op, layout, pointer, output;
  let zoom = 1, position = [.5, .5], comparing = false, running = false, rubber = false;
  let strokes = [], future = [], pan = false;
  const painting = () => op === "inpaint" || op === "erase";
  const local = () => op === "erase" || op === "upscale";
  const eligible = () => (state.models?.models || []).filter((row) =>
    row.category === "image" && (row.tools || "").split(",").includes(op));
  const message = (text, error = false) => {
    $("ed-status").textContent = text;
    $("ed-status").classList.toggle("bad", error);
  };
  const instructions = {
    inpaint: "涂亮需要重绘的区域。橡皮可以撤掉局部选区，其他区域保留原图。",
    outpaint: "拖动原图决定位置。棋盘格标出要补全的区域，原图像素将原样保留。",
    upscale: "使用 Lanczos 插值和锐化，保留透明通道。适合调整输出尺寸，无法恢复缺失的真实细节。",
    cutout: "由模型识别主体并移除背景。请检查成片边缘，下载为透明 PNG。",
    erase: "涂亮要去掉的背景。橡皮可恢复误选区域，保存时选区变透明。"
  };
  const modes = { inpaint: "重绘选区", outpaint: "生成扩展画面", upscale: "放大并保存", cutout: "移除背景", erase: "擦除并保存" };

  function geometry() {
    const { width: w, height: h } = asset;
    if (op === "upscale") {
      const factor = Number($("ed-factor").value);
      return [w * factor, h * factor, 0, 0];
    }
    if (op !== "outpaint") return [w, h, 0, 0];
    const [a, b] = $("ed-ratio").value.split(":").map(Number);
    const ratio = a / b || w / h;
    const extra = Number($("ed-padding").value);
    $("ed-percent").textContent = extra + "%";
    const factor = 1 + extra / 100;
    const width = Math.round(Math.max(w, h * ratio) * factor);
    const height = Math.round(Math.max(h, w / ratio) * factor);
    return [width, height, Math.round((width - w) * position[0]), Math.round((height - h) * position[1])];
  }

  function fit() {
    if (!dialog.open) return;
    layout = geometry();
    const [w, h, x, y] = layout;
    const scale = Math.min((viewport.clientWidth - 32) / w, (viewport.clientHeight - 32) / h) * zoom;
    art.style.width = Math.max(1, w * scale) + "px";
    art.style.height = Math.max(1, h * scale) + "px";
    const expand = op === "outpaint";
    Object.assign(source.style, { width: expand ? 100 * asset.width / w + "%" : "100%",
      height: expand ? 100 * asset.height / h + "%" : "100%", left: 100 * x / w + "%", top: 100 * y / h + "%" });
    $("ed-size").textContent = asset.width + " × " + asset.height + (w !== asset.width || h !== asset.height ? " → " + w + " × " + h : "");
    $("ed-fit").textContent = Math.round(zoom * 100) + "%";
    $("ed-pan").hidden = zoom <= 1;
    if (zoom <= 1 && pan) setPan(false);
    $("ed-less").disabled = zoom <= 1;
    $("ed-more").disabled = zoom >= 4;
    const tooBig = w * h > 40000000;
    const unchanged = expand && w === asset.width && h === asset.height;
    $("ed-help").textContent = tooBig ? "输出超过 4000 万像素，请调低倍数或扩展范围。" :
      unchanged ? "请扩大画布或选择不同的比例。" : instructions[op];
    $("ed-help").classList.toggle("bad", tooBig || unchanged);
    $("ed-run").disabled = running || !!output || tooBig || unchanged || (!local() && !model.value);
  }

  function compare(show) {
    comparing = show;
    $("ed-compare").textContent = show ? "返回编辑图" : "查看原图";
    $("ed-compare").setAttribute("aria-pressed", String(show));
    mask.hidden = !painting() || !!output || show;
    result.hidden = !output || show;
    source.hidden = !result.hidden;
    art.dataset.tool = pan ? "pan" : show || output || running ? "view" : op;
  }

  function setPan(on) {
    pan = on;
    $("ed-pan").setAttribute("aria-pressed", String(on));
    compare(comparing);
  }

  function selectMode(name) {
    pointer = null;
    op = name;
    setPan(false);
    const background = op === "erase" || op === "cutout";
    for (const btn of actions) btn.setAttribute("aria-pressed", String(btn.dataset.op === (background ? "cutout" : op)));
    $("ed-background").hidden = !background;
    $("ed-provider").hidden = local();
    $("ed-brushes").hidden = !painting();
    $("ed-expand").hidden = op !== "outpaint";
    $("ed-upscale").hidden = op !== "upscale";
    $("ed-description").hidden = background || op === "upscale";
    $("ed-prompt").required = !$("ed-description").hidden;
    $("ed-prompt").placeholder = op === "outpaint" ? "例如，向两侧延伸山谷与晨雾" : "描述希望在选区里出现的内容";
    const rows = eligible();
    const options = groupedOptions(rows, modelTitle);
    const match = rows.find((r) => r.id === preferred?.id && r.revision === preferred.revision);
    if (!match) options.unshift(el("option", { value: "", textContent: rows.length ? "请选择付费模型" : "暂无可用模型" }));
    model.replaceChildren(...options);
    model.value = match?.id || "";
    model.disabled = !rows.length;
    showCost();
    $("ed-run").textContent = modes[op];
    message(!local() && !rows.length ? "还没有能做这一步的图片模型。请在「我的配置」编辑图片模型，勾选对应的编辑能力。" : "");
    compare(false);
    fit();
  }

  function setBrush(erase) {
    rubber = erase;
    $("ed-pen").setAttribute("aria-pressed", String(!erase));
    $("ed-rubber").setAttribute("aria-pressed", String(erase));
  }
  function draw(stroke, from, to) {
    ctx.globalCompositeOperation = stroke.erase ? "destination-out" : "source-over";
    ctx.fillStyle = ctx.strokeStyle = "#fe582d";
    ctx.lineWidth = stroke.width;
    ctx.lineCap = "round";
    ctx.beginPath();
    if (!from) {
      ctx.arc(to[0], to[1], stroke.width / 2, 0, Math.PI * 2);
      ctx.fill();
    } else {
      ctx.moveTo(...from);
      ctx.lineTo(...to);
      ctx.stroke();
    }
  }
  function historyButtons() {
    $("ed-undo").disabled = $("ed-clear").disabled = !strokes.length;
    $("ed-redo").disabled = !future.length;
  }
  function redraw() {
    ctx.clearRect(0, 0, mask.width, mask.height);
    for (const s of strokes) {
      if (s.clear) ctx.clearRect(0, 0, mask.width, mask.height);
      else s.points.forEach((p, i) => draw(s, s.points[i - 1], p));
    }
    historyButtons();
  }
  function point(event) {
    const rect = art.getBoundingClientRect();
    return [(event.clientX - rect.left) * mask.width / rect.width,
            (event.clientY - rect.top) * mask.height / rect.height];
  }
  art.onpointerdown = (e) => {
    if (pointer || e.button !== 0 || (!pan && (running || output || comparing || !(painting() || op === "outpaint")))) return;
    e.preventDefault();
    art.setPointerCapture(e.pointerId);
    pointer = { id: e.pointerId, x: e.clientX, y: e.clientY, start: position };
    if (pan) {
      pointer.scroll = [viewport.scrollLeft, viewport.scrollTop];
      return;
    }
    if (painting()) {
      const p = point(e);
      const stroke = { points: [p], erase: rubber, width: Number($("ed-width").value) * mask.width / asset.width };
      strokes.push(stroke);
      future = [];
      draw(stroke, null, p);
      historyButtons();
    }
  };
  art.onpointermove = (e) => {
    if (!pointer || pointer.id !== e.pointerId) return;
    if (pointer.scroll) {
      viewport.scrollTo(pointer.scroll[0] + pointer.x - e.clientX, pointer.scroll[1] + pointer.y - e.clientY);
      return;
    }
    if (painting()) {
      const s = strokes.at(-1), p = point(e);
      draw(s, s.points.at(-1), p);
      s.points.push(p);
    } else {
      const rect = art.getBoundingClientRect();
      const room = [rect.width * (1 - asset.width / layout[0]), rect.height * (1 - asset.height / layout[1])];
      position = [e.clientX - pointer.x, e.clientY - pointer.y].map((delta, i) =>
        room[i] ? Math.min(1, Math.max(0, pointer.start[i] + delta / room[i])) : .5);
      fit();
    }
  };
  art.onlostpointercapture = (e) => { if (pointer?.id === e.pointerId) pointer = null; };
  $("ed-pen").onclick = () => setBrush(false);
  $("ed-rubber").onclick = () => setBrush(true);
  $("ed-undo").onclick = () => { if (!pointer && strokes.length) { future.push(strokes.pop()); redraw(); } };
  $("ed-redo").onclick = () => { if (!pointer && future.length) { strokes.push(future.pop()); redraw(); } };
  $("ed-clear").onclick = () => { if (!pointer) { strokes.push({ clear: true }); future = []; redraw(); } };
  $("ed-width").oninput = () => { $("ed-px").textContent = $("ed-width").value + " px"; };
  $("ed-pan").onclick = () => setPan(!pan);
  $("ed-compare").onclick = () => compare(!comparing);
  $("ed-less").onclick = () => { zoom = Math.max(1, zoom / 2); fit(); };
  $("ed-more").onclick = () => { zoom = Math.min(4, zoom * 2); fit(); };
  $("ed-fit").onclick = () => { zoom = 1; fit(); };
  $("ed-ratio").onchange = $("ed-padding").oninput = $("ed-factor").onchange = fit;
  $("ed-center").onclick = () => { position = [.5, .5]; fit(); };
  function showCost() {
    const row = eligible().find((m) => m.id === model.value);
    $("ed-cost").textContent = local() ? "在本站处理，不调用付费接口。原图保留。" :
      "原图和编辑要求会发给所选模型。" + (row ? payNote(row) + "。" : "");
  }
  model.onchange = () => { preferred = eligible().find((m) => m.id === model.value); showCost(); fit(); };
  $("ed-method").onchange = () => selectMode($("ed-method").value);
  for (const btn of actions) btn.onclick = () => selectMode(btn.dataset.op === "cutout" ? $("ed-method").value : btn.dataset.op);
  new ResizeObserver(fit).observe(viewport);

  function open(row, modelRow, onDone) {
    asset = row;
    preferred = modelRow;
    finish = onDone;
    output = null;
    running = false;
    zoom = 1;
    position = [.5, .5];
    strokes = [];
    future = [];
    $("ed-form").reset();
    $("ed-controls").disabled = false;
    $("ed-done").hidden = true;
    $("ed-run").hidden = false;
    source.src = Pictures.url(asset);
    result.removeAttribute("src");
    const scale = Math.min(1, 2048 / Math.max(asset.width, asset.height));
    mask.width = Math.max(1, Math.round(asset.width * scale));
    mask.height = Math.max(1, Math.round(asset.height * scale));
    $("ed-width").max = Math.max(20, Math.round(Math.min(asset.width, asset.height) / 2));
    $("ed-width").value = Math.max(4, Math.round(Math.min(asset.width, asset.height) / 14));
    $("ed-width").oninput();
    setBrush(false);
    historyButtons();
    dialog.showModal();
    if (!state.models?.models.some((row) => row.category === "image" && row.tools?.includes("cutout"))) {
      $("ed-method").value = "erase";
    }
    selectMode(state.models?.models.some((row) => row.category === "image" && row.tools?.includes("inpaint"))
      ? "inpaint" : "upscale");
    $("ed-form").scrollTop = 0;
  }
  function close() {
    if (running) return;
    dialog.close();
    if (output) finish(output);
  }
  $("ed-close").onclick = $("ed-done").onclick = close;
  dialog.oncancel = (e) => { e.preventDefault(); close(); };
  dialog.onkeydown = (event) => {
    if (running || output || !painting() || event.target.matches("input,textarea,select")) return;
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "z") {
      event.preventDefault();
      $(event.shiftKey ? "ed-redo" : "ed-undo").click();
    }
  };
  $("ed-form").onsubmit = async (event) => {
    event.preventDefault();
    if (running || output || pointer || $("ed-run").disabled) return;
    const body = new FormData();
    body.append("operation", op);
    if (!local()) {
      const row = eligible().find((r) => r.id === model.value);
      if (!row || row.revision !== preferred?.revision) return message("模型配置已变化，请重新打开编辑器。", true);
      body.append("id", row.id);
      body.append("revision", row.revision);
    }
    if (op === "upscale") body.append("factor", $("ed-factor").value);
    if (op === "outpaint") body.append("bounds", JSON.stringify(layout));
    if (!$("ed-description").hidden) body.append("prompt", $("ed-prompt").value.trim());
    running = true;
    $("ed-controls").disabled = $("ed-close").disabled = true;
    $("ed-form").scrollTop = $("ed-form").scrollHeight;
    $("ed-run").disabled = true;
    compare(false);
    const stop = local() ? message("正在处理…") : ticking($("ed-status"), "正在处理，通常要半分钟到两分钟。");
    $("ed-status").classList.remove("bad");
    try {
      if (painting()) {
        const blob = await new Promise((resolve) => mask.toBlob(resolve, "image/png"));
        if (!blob) throw new Error("选区导出失败，请重试。");
        body.append("image", blob, "mask.png");
      }
      const response = await send("/api/pictures/" + asset.id + "/edit", body);
      output = response.asset;
      result.src = Pictures.url(output);
      $("ed-run").hidden = true;
      $("ed-done").hidden = false;
      $("ed-cost").textContent = "";
      stop?.();
      message(response.note || "已保存新版本。可切换原图检查效果。");
    } catch (e) { stop?.(); message(e.message, true); }
    finally {
      running = $("ed-close").disabled = false;
      $("ed-controls").disabled = !!output;
      $("ed-form").scrollTop = $("ed-form").scrollHeight;
      compare(false);
      fit();
    }
  };
  return { open };
})();
