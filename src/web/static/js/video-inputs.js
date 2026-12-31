"use strict";
// 创作、画布、分镜和重试共用。只有明确选定模型后才会交给服务端。
const VideoInputs = (() => {
  const current = () => channelList().find(c => c.id === engine);
  const title = { first: "首帧", last: "尾帧", pair: "首尾帧", reference: "参考素材", text: "文生视频" };
  // 供应商做分组标题，窄屏先显示模型名，同名保留服务商标识，后面附可用方式
  function label(m) {
    const name = m.short || m.name || m.model;
    const twin = channelList().some((c) => c.id !== m.id && (c.short || c.name) === name);
    return name + (twin && m.supplier_name ? "（" + m.supplier_name + "）" : "") + " · " + videoFeatures(m);
  }
  const options = (rows, value) => groupedOptions(rows, label, value);
  function modelSelect(select, refresh) {
    const rows = channelList();
    const key = JSON.stringify(rows.map(c => [c.id, label(c), groupName(c)]));
    if (select.dataset.options !== key) {
      select.dataset.options = key;
      select.replaceChildren(new Option("选择视频模型", ""), ...options(rows));
      select.options[0].disabled = true;
    }
    select.value = engine || "";
    select.title = select.selectedOptions[0]?.textContent || "";
    select.onchange = () => { engine = select.value; enginePicked = true; refresh(); };
  }
  function counts(hasImage, extras, connected = 0) {
    const n = { images: Number(hasImage) + connected, videos: 0, audios: 0 };
    for (const r of extras) n[(r.kind || "image") + "s"]++;
    return n;
  }
  const original = j => ({ images: Number(j.has_image !== false) + j.refs, videos: j.videos || 0, audios: j.audios || 0 });
  function mode(n, choice, model = current()) {
    const c = model?.inputs || {}, many = c.reference ?? c.images > 1;
    if (n.videos || n.audios || n.images > 2) return "reference";
    if (n.images === 2) return c.pair && (choice !== "reference" || !many) ? "pair" : "reference";
    if (n.images) return choice === "last" && c.last ? "last" : c.first === false && many ? "reference" : "first";
    return "text";
  }
  // 只有素材本身不合适才算问题。画幅、清晰度和时长会自动落到能用的值
  function problem(m, n, use, duration = 0) {
    if (!m) return "请先选择视频模型。";
    const caps = m.inputs || {}, many = caps.reference ?? caps.images > 1;
    if (n.videos > caps.videos) return caps.videos ? "这个模型最多用 " + caps.videos + " 段视频。" : "这个模型不能参考视频。";
    if (n.audios > caps.audios) return caps.audios ? "这个模型最多用 " + caps.audios + " 段音频。" : "这个模型不能参考音频。";
    if (caps.need_video && !n.videos) return "这个模型需要一段参考视频。";
    if (caps.audio_needs_visual && n.audios && !n.images && !n.videos) return "音频需要搭配图片或视频。";
    if (n.images && !caps.images) return "这个模型只用文字，不能放图片。";
    if (n.images > caps.images || (use === "reference" && n.images > 1 && !many)) return "这个模型最多用 " + Math.max(1, caps.images) + " 张图片。";
    if (use === "text" && !caps.text) return "这个模型需要先有一张图片。";
    const { times } = choices(m, use);
    if (duration && !times.includes(duration)) return "这个模型做不了 " + duration + " 秒，可选 " +
      (times.length > 6 ? times[0] + " 到 " + times.at(-1) : times.join("、")) + " 秒。";
    return "";
  }
  function ratios(m, use) {
    const caps = m?.inputs;
    return (use === "text" ? caps?.text_ratios : use !== "first" && caps?.ref_ratios) || caps?.ratios || [];
  }
  const usableRatio = (m, use, wanted) => ratios(m, use).includes(wanted) ? wanted : "";
  // 素材和模型对不上时，直接给能点的办法，不让用户自己猜
  function suggest(box, reason, n, choice, change, { draw, seconds = 0, actions = [] } = {}) {
    const fits = reason ? channelList().filter(m => !problem(m, n, mode(n, choice, m), seconds))
      .sort((a, b) => !!a.inputs?.provisional - !!b.inputs?.provisional).slice(0, 4) : [];
    box.hidden = !reason;
    box.replaceChildren();
    if (!reason) return;
    box.append(el("span", { textContent: reason + (fits.length || draw || actions.length ? "可以这样继续：" : "请调整素材，或到「我的配置」添加合适的模型。") }));
    if (draw) box.append(el("button", { type: "button", textContent: "先画一张首帧图", onclick: draw }));
    for (const [textContent, onclick] of actions) box.append(el("button", { type: "button", textContent, onclick }));
    for (const m of fits) {
      box.append(el("button", { type: "button", textContent: "改用 " + label(m) + (personalEngine(m.id) ? "，个人付费" : "，站点付费"), onclick: () => change(m) }));
    }
  }
  function toggle(box, n, use, change, model = current()) {
    const c = model?.inputs;
    const modes = n.videos || n.audios ? [] : n.images === 2 && c?.pair && c.reference ? ["pair", "reference"] :
      n.images === 1 && c?.last ? ["first", "last"] : [];
    box.hidden = !modes.length;
    const key = modes.join();
    if (box.dataset.key !== key) {
      box.dataset.key = key;
      box.replaceChildren(...modes.map(id => el("button", { type: "button", value: id, textContent: id === "reference" ? "参考图" : title[id] })));
    }
    for (const b of box.children) {
      b.setAttribute("aria-pressed", String(b.value === use));
      b.onclick = () => change(b.value);
    }
  }
  function ratioPicker(pick, model, use, value, change) {
    const list = ratios(model, use), shown = usableRatio(model, use, value);
    const key = JSON.stringify(list);
    if (pick.dataset.key !== key) {
      pick.dataset.key = key;
      pick.replaceChildren(new Option("自动画幅", ""), ...list.map(r => new Option(r, r)));
    }
    pick.value = shown;
    pick.hidden = !list.length;
    pick.onchange = () => change(pick.value);
  }
  function updateOptions(node, values, active, suffix = "") {
    const key = values.join();
    node.hidden = !values.length;
    if (node.dataset.key !== key) {
      node.dataset.key = key;
      node.replaceChildren(...values.map(v => new Option(v + suffix, v)));
    }
    node.value = String(active);
  }

  function choices(model, use) {
    const limited = ["pair", "last", "reference"].includes(use);
    const sizes = sizeList(model?.id).filter(v => !limited || !model?.inputs?.ref_sizes || model.inputs.ref_sizes.includes(v));
    const times = lengths(model?.id).filter(v => !limited || !(v > model?.inputs?.ref_max_s));
    return { sizes, times };
  }

  // 把时长和清晰度落到这个模型、这种用法能做的值上
  function fit(model, use) {
    const { sizes, times } = choices(model, use);
    secs = fitTime(times, wantedSecs);
    pictureSize = sizes.includes(wantedSize) ? wantedSize : bestSize(sizes, model?.size);
    return { sizes, times };
  }
  // 返回一句说明：哪些参数因为当前模型或素材自动调整过
  function params(length, size, model, use, change) {
    const { sizes, times } = fit(model, use);
    updateOptions(length, times, secs, " 秒");
    updateOptions(size, sizes, pictureSize);
    length.onchange = e => { wantedSecs = secs = +e.target.value; change(); };
    size.onchange = e => { wantedSize = pictureSize = e.target.value; change(); };
    const moved = [wantedSize && wantedSize !== pictureSize && pictureSize, secs !== wantedSecs && secs + " 秒"].filter(Boolean);
    return model && moved.length ? "已按当前模型和素材调整为 " + moved.join("、") + "。" : "";
  }
  // 首次提交前确认会改变用户所选规格的调整，保留素材和草稿。
  function confirmFit() {
    const changes = [];
    if (wantedSize && pictureSize && wantedSize !== pictureSize) changes.push(wantedSize + " → " + pictureSize);
    if (wantedSecs && wantedSecs !== secs) changes.push(wantedSecs + " 秒 → " + secs + " 秒");
    if (!changes.length) return true;
    if (!confirm("当前模型或素材需要调整参数。\n" + changes.join("，") + "\n确定按新参数生成并计费吗？")) return false;
    wantedSize = pictureSize;
    wantedSecs = secs;
    return true;
  }
  function sizePicker(select, model, use, value) {
    const { sizes } = choices(model, use);
    updateOptions(select, sizes, sizes.includes(value) ? value : bestSize(sizes, model.size));
  }
  // 设置里的清晰度。换了模型没有原来那档时，生成会自动用最接近的
  function sizeSetting(select, id, value, inherited = "") {
    const list = id ? sizeList(id) : [], best = bestSize(list, channelList().find(c => c.id === id)?.size);
    select.replaceChildren(new Option(inherited ? "继承 · " + inherited : "随模型" + (best ? " · " + best : ""), ""), ...list.map(v => new Option(v, v)));
    if (value && !list.includes(value)) select.add(new Option(value + " · 当前模型没有，会自动换", value));
    select.value = value || "";
  }
  const unsure = "服务商没有公布是否支持这种用法，不支持时会退回。";
  function kind(file) {
    if (file.type === "video/mp4") return "video";
    if (["audio/mp4", "audio/x-m4a", "audio/mpeg", "audio/wav", "audio/x-wav"].includes(file.type)) return "audio";
    if (TYPES.includes(file.type)) return "image";
    return "";
  }
  function append(form, list, use, ratio) {
    if (use) form.append("mode", use);
    if (ratio) form.append("ratio", ratio);
    for (const r of list) form.append(!r.kind || r.kind === "image" ? "ref" : r.kind, r.blob, "input");
  }
  async function restore(job) {
    const blobs = await refsOf(job);
    for (const kind of ["video", "audio"]) {
      for (let i = 1; i <= job[kind + "s"]; i++) {
        const res = await fetch(media(job, "input/" + kind + "/" + i));
        if (!res.ok) throw new Error("原始素材已不可用，请重新添加。");
        blobs.push(await res.blob());
      }
    }
    return blobs;
  }
  // 素材还在服务器上，再做一条时不用下载再传回去
  const retry = (form, j) => form.append("reuse", j.id);
  return { current, title, label, options, modelSelect, choices, fit, params, confirmFit, sizePicker, sizeSetting, unsure, counts, original, mode, problem, suggest, toggle, ratioPicker, usableRatio,
    kind, append, restore, retry };
})();
