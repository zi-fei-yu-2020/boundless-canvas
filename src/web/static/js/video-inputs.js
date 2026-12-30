"use strict";
// 创作、画布、分镜和重试共用。只有明确选定模型后才会交给服务端。
const VideoInputs = (() => {
  const current = () => channelList().find(c => c.id === engine);
  const title = { first: "首帧", last: "尾帧", pair: "首尾帧", reference: "参考素材", text: "文生视频" };
  function label(m) {
    return fullName(m) + "  ·  " + videoFeatures(m);
  }
  function modelSelect(select, refresh) {
    const rows = channelList();
    const key = JSON.stringify(rows.map(c => [c.id, label(c)]));
    if (select.dataset.options !== key) {
      select.dataset.options = key;
      select.replaceChildren(new Option("选择视频模型", ""), ...rows.map(m => new Option(label(m), m.id)));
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
    if (n.videos || n.audios || n.images > 2) return "reference";
    if (n.images === 2) return ["pair", "reference"].includes(choice) ? choice : model?.inputs?.pair ? "pair" : "reference";
    if (n.images) return choice === "last" ? "last" : "first";
    return "text";
  }
  function problem(m, n, use, ratio = "", duration = 0, size = "") {
    if (!m) return "请先选择视频模型。";
    const caps = m.inputs || {};
    if (n.videos > caps.videos) return caps.videos ? "最多添加 " + caps.videos + " 段视频。" : "当前模型不能使用视频参考。";
    if (n.audios > caps.audios) return caps.audios ? "最多添加 " + caps.audios + " 段音频。" : "当前模型不能使用音频参考。";
    if (caps.audio_needs_visual && n.audios && !n.images && !n.videos) return "该模型的音频需要搭配图片或视频。";
    if (n.images > caps.images) return "当前模型最多使用 " + caps.images + " 张图片。";
    if (use === "text" && !caps.text) return "当前模型需要一张图片。";
    if (use === "last" && !caps.last) return "当前模型不支持单独使用尾帧。";
    if (use === "pair" && !caps.pair) return "当前模型不支持首尾帧。";
    if (ratio && !ratios(m, use).includes(ratio)) return "当前输入不支持 " + ratio + " 画幅。";
    if (duration && !lengths(m.id).includes(duration)) return "当前模型不支持 " + duration + " 秒视频。";
    if (size && !sizeList(m.id).includes(size)) return "当前模型不支持 " + size + "。";
    if (["pair", "reference", "last"].includes(use)) {
      if (duration > caps.ref_max_s) return "使用参考素材时最长 " + caps.ref_max_s + " 秒。";
      if (size && caps.ref_sizes && !caps.ref_sizes.includes(size)) return "使用参考素材时请选择 " + caps.ref_sizes.join(" 或 ") + "。";
    }
    return "";
  }
  function ratios(m, use) {
    const caps = m?.inputs;
    return (use === "text" ? caps?.text_ratios : use !== "first" && caps?.ref_ratios) || caps?.ratios || [];
  }
  function suggest(box, reason, n, use, refresh, duration = 0, ratio = "", size = "") {
    const candidates = reason ? channelList().filter(m => !m.inputs?.provisional &&
      !problem(m, n, use, ratio, duration)) : [];
    box.hidden = !reason;
    box.replaceChildren();
    if (!reason) return;
    box.append(el("span", { textContent: reason + (candidates.length ? "" : "请调整素材、参数或更换模型。") }));
    for (const m of candidates) {
      const valid = choices(m, use).sizes;
      const next = valid.includes(size) ? size : valid.includes("720p") ? "720p" : valid[0];
      const note = size && next && size !== next ? " · 改用 " + next : "";
      const btn = el("button", { type: "button", textContent: "切换到 " + fullName(m) + note + (personalEngine(m.id) ? " · 个人付费" : " · 站点付费") });
      btn.onclick = () => refresh(m);
      box.append(btn);
    }
  }
  function toggle(box, n, use, change, model = current()) {
    const c = model?.inputs;
    const modes = n.videos || n.audios ? [] : n.images === 2 && (c?.pair || use === "pair") ? ["pair", "reference"] :
      n.images === 1 && (c?.last || use === "last") ? ["first", "last"] : [];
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
    const options = ratios(model, use);
    const key = JSON.stringify([options, value]);
    if (pick.dataset.key !== key) {
      pick.dataset.key = key;
      pick.replaceChildren(new Option("自动画幅", ""), ...options.map(r => new Option(r, r)));
      if (value && !options.includes(value)) pick.add(new Option(value + " 不可用", value));
      pick.value = value;
    }
    pick.hidden = !options.length && !value;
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

  function options(length, size, model, use, change) {
    const { sizes, times } = choices(model, use);
    if (!times.includes(secs)) secs = times.includes(5) ? 5 : times[0];
    pictureSize = sizes.includes(pickedSize()) ? pickedSize() : sizes[0] || "";
    updateOptions(length, times, secs, " 秒");
    updateOptions(size, sizes, pictureSize);
    length.onchange = e => { secs = +e.target.value; change(); };
    size.onchange = e => { pictureSize = e.target.value; change(); };
  }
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
  async function retry(form, j) {
    if (j.has_image !== false) form.append("from_job", j.id);
    append(form, (await restore(j)).map(blob => ({ blob, kind: kind(blob) })), j.mode, j.ratio);
  }
  return { current, title, label, modelSelect, choices, options, counts, original, mode, problem, suggest, toggle, ratioPicker, kind, append, restore, retry };
})();
