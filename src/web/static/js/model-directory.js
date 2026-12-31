"use strict";

// 个人配置和管理员共享配置共用列表、默认选择及两个弹窗。两端只通过各自的接口读取凭据。
function modelDirectory({ site = false, data, rows, refresh, invalidate }) {
  const root = site ? "/api/admin" : "/api/my-config";
  const protocols = {
    text: { chat: "Chat Completions", responses: "Responses", messages: "Anthropic Messages", gemini: "Gemini 原生" },
    image: { "images-multi": "Images · 生成与编辑", "chat-image": "对话接口出图 · /v1/chat/completions", gemini: "Gemini 原生生图", "wan-image": "万相 · 图片生成与编辑", "job-draw": "任务式视频站 · 自带画图" },
    video: { "job-api": "任务式视频站 · /api/v1/jobs", "video-generations": "视频任务 · /v1/video/generations", "openai-video": "OpenAI Videos · 表单上传", "media-task": "媒体任务 · /v1/media/generations", "videos-json": "视频任务 · /v1/videos JSON", gateway: "视频网关 · 上传素材", grok: "Grok Imagine · xAI", seedance: "Seedance · 方舟 / ModelArk", "fastai-video": "FastAI 视频网关", simple: "简易视频接口" }
  };
  const categories = { text: "文字", image: "图片", video: "视频" };
  const grokIds = ["grok-imagine-video-1.5", "grok-imagine-video-1.5-lite", "grok-imagine-video"];
  const miniIds = ["minimax-h3-time", "minimax-h3"];
  const suggestions = {
    "videos-json": [...grokIds, "minimax-h3-time"], grok: grokIds, gateway: miniIds, "fastai-video": miniIds
  };
  const option = (value, textContent) => el("option", { value, textContent });
  const button = (textContent, onclick, className = "link") => el("button", { type: "button", textContent, onclick, className });
  const suppliers = () => data()?.suppliers || [];
  const supplierById = (id) => suppliers().find((s) => s.id === id);
  const selected = (category) => !site && category === "video" ? defaultEngine() : data()?.defaults?.[category];
  const displayId = (id) => {
    const grok = /^(?:(?:grok|xai)\/)?grok-imagine-video(?:-(1\.5)(-lite)?)?$/i.exec(id);
    return grok ? "Grok Imagine Video" + (grok[1] ? " 1.5" : "") + (grok[2] ? " Lite" : "") : id;
  };
  const titleOf = (m) => m.name && m.name !== m.model ? m.name : displayId(m.model) || m.name || categories[m.category];
  const kindIcon = { text: "edit", image: "image", video: "film" };
  let editingSupplier = null, editingModel = null, nextCategory = "auto", modelSuppliers = [];
  let busy = false, catalog = [], catalogTicket = 0, filter = "", catalogMessage = "";

  function report(id, message = "") {
    $(id).textContent = message;
    $(id).hidden = !message;
  }
  const statusNames = { verified: "已验证", identified: "已识别", pending: "待确认", unavailable: "不可用" };
  const statusNotes = {
    verified: "已实际生成成功。具体支持的参数以本次输入和服务商限制为准。",
    identified: "目录中已找到这个模型，尚未验证实际生成。",
    pending: "暂未在目录中确认，可以刷新列表或手动核对完整模型名。",
    unavailable: "请检查密钥、权限及模型名称，修正后重新检测。"
  };
  const events = { verified: "生成成功", matched: "目录匹配", unlisted: "目录未列出", unknown: "目录暂不可读",
    denied: "访问被拒绝", missing: "模型未找到", failed: "生成失败", uncertain: "请核对服务商记录",
    limit: "参数受限", route: "此路径未受理" };
  const checkBody = (m) => ({ id: m.id, revision: m.revision, shared: site });
  const proof = $("inspection");
  let inspected, quote = null;
  function seal(item, clickable = false) {
    const state = item.inspection?.state || "pending";
    const node = clickable ? button(statusNames[state], () => showProof(item), "model-seal") :
      el("span", { className: "model-seal", textContent: statusNames[state] });
    node.dataset.state = state;
    if (clickable) {
      node.ariaLabel = "查看模型能力 " + titleOf(item) + "，" + statusNames[state];
      node.title = "查看能力与检测记录";
      node.append(icon("right"));
    }
    return node;
  }
  function resetQuote() {
    quote = null;
    $("trial-quote").hidden = $("trial-cancel").hidden = true;
    $("proof-check").hidden = inspected.shared;
    $("trial-start").hidden = inspected.shared || inspected.enabled === false;
    $("trial-start").textContent = "实际生成测试";
  }
  function showProof(item) {
    inspected = item;
    resetQuote();
    report("proof-status");
    const info = item.inspection || {};
    $("proof-name").textContent = titleOf(item);
    $("proof-heading").replaceChildren(el("span", {}, categories[item.category] + "模型"), seal(item));
    $("proof-detail").textContent = item.enabled === false ? "管理员已停用此模型。" : info.ambiguous ?
      "有多个同名渠道，请编辑并从目录中选择完整模型名。" : statusNotes[info.state || "pending"];
    const features = $("proof-features");
    features.replaceChildren(el("h4", {}, "可用功能与规格"),
      el("div", {}, ...(info.features || []).map(text => el("span", {}, text))),
      el("small", {}, "按供应商目录和模型规则显示，未逐项试用。"));
    const log = $("proof-history");
    log.replaceChildren();
    if (item.model && titleOf(item) !== item.model) log.append(el("p", {}, "模型 ID　" + item.model));
    if (!item.shared) {
      if (info.matched_id && info.matched_id !== item.model) log.append(el("p", {}, "目录中的完整名称　" + info.matched_id));
      if (site && info.path) log.append(el("p", {}, "已记录路径　" + (protocols[item.category][info.path] || info.path)));
      const history = [...(info.recent || [])];
      if (info.check && !history.some(e => e.at === info.check.at)) history.unshift(info.check);
      if (history.length) log.append(el("h4", {}, "最近记录"));
      for (const e of history.slice(0, 6)) {
        const field = { resolution: "清晰度", duration: "时长", aspect_ratio: "画幅", ratio: "画幅", image: "图片" };
        const extra = [field[e.field], e.seconds && e.seconds + " 秒", e.size, site && e.code && "HTTP " + e.code, site && e.protocol].filter(Boolean);
        log.append(el("div", {}, el("time", {}, day(e.at * 1000)), el("span", {}, [events[e.status], ...extra].join(" · "))));
      }
      log.append(el("small", {}, "重新检测只读取目录，不会提交生成任务。"));
    }
    proof.querySelector("footer").hidden = !!item.shared;
    if (!proof.open) proof.showModal();
    proof.scrollTop = 0;
  }
  function inspecting(action) {
    const item = inspected;
    if (busy || !proof.open) return;
    busy = true;
    proof.querySelector("footer").inert = true;
    proof.querySelector(".close").disabled = true;
    Promise.resolve().then(() => action(item)).catch(e => {
      resetQuote();
      report("proof-status", e.message);
    }).finally(() => {
      busy = false;
      proof.querySelector("footer").inert = false;
      proof.querySelector(".close").disabled = false;
    });
  }
  $("proof-check").onclick = () => inspecting(async item => {
    report("proof-status", "正在读取目录…");
    const result = await checkModel(item);
    const updated = (site ? data().models : rows()).find(m => m.id === item.id && m.revision === item.revision);
    if (!updated) { proof.close(); return; }
    showProof(updated);
    report("proof-status", !site && result.status >= 400 ? "暂时无法验证，请检查接口和权限。" : result.detail);
  });
  $("trial-cancel").onclick = () => { resetQuote(); report("proof-status"); };
  $("trial-start").onclick = () => inspecting(async item => {
    if (!quote) {
      report("proof-status", "正在核对测试参数…");
      quote = await send("/api/model-check/quote", checkBody(item));
      report("proof-status");
      const spec = quote.category === "video" ?
        [quote.mode === "text" ? "文生视频" : "合成首帧", quote.seconds + " 秒", quote.size, "在创作页查看结果"].filter(Boolean).join(" · ") :
        quote.category === "image" ? "生成一张测试图，仅检查能否出图，不保存图片。" : "生成一条简短回复，仅检查能否返回文字。";
      $("trial-spec").textContent = quote.model + "　" + spec;
      $("trial-cost").textContent = (site ? "站点付费" : "个人账户付费") + " · " +
        (quote.cost == null ? "未填写单价，费用未知" : "预计 " + quote.currency + " " + quote.cost / quote.scale) +
        "。将提交一次真实任务，费用以服务商账单为准。";
      $("trial-quote").hidden = $("trial-cancel").hidden = false;
      $("proof-check").hidden = true;
      $("trial-start").textContent = "确认付费测试";
      $("trial-quote").scrollIntoView({ block: "nearest" });
      $("trial-cancel").focus();
      return;
    }
    const ticket = quote.ticket;
    resetQuote();
    report("proof-status", "正在测试，请勿重复提交…");
    const result = await send("/api/model-check/confirm", { ...checkBody(item), ticket });
    await refresh(true);
    const updated = (site ? data().models : rows()).find(m => m.id === item.id);
    if (updated) showProof(updated);
    report("proof-status", result.job ? "测试已提交，请在创作页查看进度。成功后会自动更新验证状态。" : "实际生成成功，已更新验证状态。");
  });
  function diagnostics(item) {
    const box = el("div", { className: "check-line" }, seal(item, true));
    if (checks.get(item.id)?.pending) box.append(el("small", {}, "正在读取目录…"));
    return box;
  }

  // 按用户和页面记住折叠状态。禁用本地存储时仍保留本页的选择。
  let folded, foldKey;
  function setFolded(id, closed) {
    if (closed) folded.add(id);
    else folded.delete(id);
    try { localStorage.setItem(foldKey, JSON.stringify([...folded])); } catch { /* 仅在本页生效 */ }
  }

  function vendorCard(group, tools, index) {
    const count = group.items.length;
    const summary = site ? "已启用 " + group.items.filter((m) => m.enabled).length + " / " + count : count + " 个模型";
    const details = group.shared ? el("small", {}, "由管理员维护，按授权使用") :
      el("small", { className: "supplier-origin" },
        el("span", { textContent: new URL(group.base_url).host, title: group.base_url }),
        el("span", { textContent: group.masked }));
    const body = el("div", { className: "vendor-models", id: "vendor-models-" + index, hidden: folded.has(group.id) });
    const toggle = button("", () => {
      body.hidden = !body.hidden;
      toggle.setAttribute("aria-expanded", String(!body.hidden));
      setFolded(group.id, body.hidden);
    }, "vendor-toggle");
    toggle.setAttribute("aria-controls", body.id);
    toggle.setAttribute("aria-expanded", String(!body.hidden));
    toggle.append(icon("right"),
      el("span", { className: "monogram", ariaHidden: "true", textContent: group.shared ? "管" : Array.from(group.name)[0].toUpperCase() }),
      el("span", { className: "vendor-info" },
        el("span", { className: "vendor-title" }, el("strong", { textContent: group.name }), el("small", { textContent: summary })), details));
    const card = el("section", { className: group.shared ? "vendor shared" : "vendor" },
      el("header", {}, el("h3", {}, toggle), tools), body);
    if (!count) body.append(button("暂无模型，点击添加", () => openModel(group, "auto"), "link empty-models"));
    return { card, body };
  }

  function draw() {
    const key = "canvas:folded:" + root + ":" + state.me.name;
    if (key !== foldKey) {
      foldKey = key;
      try { folded = new Set(JSON.parse(localStorage.getItem(key) || "[]")); }
      catch { folded = new Set(); }
    }
    const canEdit = site || state.access.personal;
    const all = site ? data().models : rows();
    const groups = suppliers().map((s) => ({ ...s, items: all.filter((m) => !m.shared && m.supplier === s.id) }));
    const shared = new Map();
    for (const m of all.filter((item) => item.shared)) {
      const label = m.supplier_name || "";
      if (!shared.has(label)) shared.set(label, { id: "shared:" + label, name: label || "共享模型", items: [], shared: true });
      shared.get(label).items.push(m);
    }
    groups.push(...shared.values());
    const picks = [], list = [], sharedList = [];
    let count = 0;
    for (const [kind, label] of Object.entries(categories)) {
      const current = all.find((m) => m.category === kind && selected(kind) === m.id);
      const select = el("select", { id: "pick-" + kind, ariaLabel: label + "默认模型" });
      for (const group of groups) {
        const items = group.items.filter((m) => m.category === kind && m.enabled !== false);
        if (!items.length) continue;
        const source = group.shared ? (group.name === "共享模型" ? "站点共享" : "站点共享 · " + group.name) : group.name;
        const section = el("optgroup", { label: source });
        for (const m of items) {
          const title = m.name || m.model || label;
          const duplicate = items.some((other) => other.id !== m.id && (other.name || other.model) === title);
          const route = kind === "video" && channelList().find(c => c.id === m.id);
          const detail = [duplicate ? title + " · " + m.model : titleOf(m), route && videoFeatures(route)].filter(Boolean).join(" · ");
          section.append(option(m.id, detail));
        }
        select.append(section);
      }
      const empty = !select.options.length;
      if (current) count++;
      else select.prepend(el("option", { textContent: empty ? "未配置" : "请选择模型", value: "", disabled: true }));
      select.value = current?.id || "";
      select.disabled = empty;
      select.title = select.selectedOptions[0]?.textContent || "";
      select.onchange = () => makeDefault(all.find((m) => m.id === select.value));
      const header = el("label", { htmlFor: select.id }, icon(kindIcon[kind]), label);
      if (canEdit && empty) header.append(button("＋ 添加", (e) => {
        e.preventDefault();
        suppliers().length ? openModel(suppliers()[0], kind) : openSupplier(null, kind);
      }));
      picks.push(el("div", { className: "pick" }, header, select));
    }
    if (!site) $("chosen").textContent = count + " / 3 已配置";
    $("model-picks").replaceChildren(...picks);
    for (const [index, group] of groups.entries()) {
      const tools = el("div", { className: "actions" });
      if (!group.shared) {
        const edit = button("", () => openSupplier(group), "quiet");
        edit.title = edit.ariaLabel = "编辑供应商 " + group.name;
        edit.append(icon("edit"));
        const remove = button("", () => removeSupplier(group), "quiet remove");
        remove.title = remove.ariaLabel = "删除供应商 " + group.name;
        remove.append(icon("bin"));
        tools.append(button("＋ 添加模型", () => openModel(group, "auto"), "link"), edit, remove);
      }
      const { card, body } = vendorCard(group, tools, index);
      for (const item of group.items) {
        const current = selected(item.category) === item.id;
        const tools = el("div", { className: "actions" });
        if (item.enabled !== false) tools.append(current ?
          el("span", { className: "current" }, icon("check"), "默认") : button("设为默认", () => makeDefault(item)));
        if (!group.shared) {
          const edit = button("编辑", () => openModel(group, item.category, item), "quiet");
          edit.ariaLabel = "编辑配置 " + titleOf(item);
          const remove = button("删除", () => removeModel(item), "quiet remove");
          remove.ariaLabel = "删除模型 " + titleOf(item);
          tools.append(edit, remove);
        }
        const extra = [];
        const route = item.category === "video" ? channelList().find(c => c.id === item.id) : null;
        const facts = [item.inspection?.features?.slice(0, 4).join(" / ") || (route ? videoFeatures(route) : item.automatic && "自动适配"),
          item.price && modelFee(item), Object.keys(item.size_prices || {}).length > 0 && "按清晰度计价"];
        if (site) {
          const toggle = el("input", { type: "checkbox", role: "switch", checked: item.enabled,
            ariaLabel: "启用 " + titleOf(item) });
          toggle.onchange = () => run(async () => {
            await send("/api/admin/directory/toggle", { id: item.id, revision: item.revision });
            await refresh(true);
          });
          tools.append(el("label", { className: "switch" }, toggle, item.enabled ? "已启用" : "已停用"));
          if (item.category === "video") {
            if (item.balance != null && !item.checked?.detail?.includes("余额")) facts.push("余额 " + item.balance);
            if (item.learned) facts.push("平时约 " + span(item.typical_s));
          }
          extra.push(diagnostics(item));
        }
        const note = facts.filter(Boolean).join(" · ");
        body.append(el("div", { className: "binding" },
          el("span", { className: "kind " + item.category, textContent: categories[item.category] }),
          el("div", {}, el("div", { className: "binding-heading" }, el("strong", { textContent: titleOf(item) }),
            ...(!site ? [seal(item, true)] : [])), el("small", { textContent: note })), ...extra, tools));
      }
      (group.shared ? sharedList : list).push(card);
    }
    if (canEdit && !list.length) list.push(el("p", { className: "directory-empty",
      textContent: "点击「添加供应商」保存接口地址和密钥，再为它添加模型。" }));
    $("supplier-list").replaceChildren(...list);
    if (!site) $("shared-list").replaceChildren(...sharedList);
    if (site) $("notice").textContent = "用户已选择的默认模型优先。";
  }

  async function run(action, dialog = "") {
    if (busy) return;
    busy = true;
    invalidate();
    const err = dialog ? dialog + "-error" : "problem";
    report(err);
    const form = dialog && $(dialog + "-dialog");
    const area = form || document.querySelector(site ? ".channels" : ".config-page");
    area.inert = true;
    try { await action(); }
    catch (error) {
      if (!dialog) draw();
      const target = form?.open ? err : "problem";
      report(target, error.message);
      $(target).scrollIntoView({ block: "nearest" });
    } finally {
      area.inert = false;
      busy = false;
    }
  }
  const checks = new Map();
  async function checkModel(item) {
    const { id, revision } = item;
    checks.set(id, { pending: true });
    try {
      const reply = await send(site ? "/api/admin/directory/test" : "/api/model-check/inspect", { id, revision });
      checks.delete(id);
      await refresh(true);
      return reply;
    } finally { checks.delete(id); }
  }

  function makeDefault(m) {
    if (!m) return;
    run(async () => {
      if (site) await send("/api/admin/directory/default", { id: m.id, revision: m.revision });
      else if (m.category === "video" && m.shared) await send("/api/my-config/default", { channel: m.id });
      else await send("/api/my-config/connections/default", { id: m.id, revision: m.revision });
      await refresh(true);
      $("notice").textContent = categories[m.category] + "默认模型已更新。";
      requestAnimationFrame(() => $("pick-" + m.category)?.focus({ preventScroll: true }));
    });
  }

  function openSupplier(row = null, kind = "auto") {
    editingSupplier = row;
    nextCategory = kind;
    $("supplier-form").reset();
    $("supplier-title").textContent = (row ? "编辑" : "添加") + (site ? "共享供应商" : "供应商");
    if (site) $("endpoint-hint").textContent = "文字和图片需公网 HTTPS 地址。自建视频接口也支持 HTTP。";
    $("supplier-name").value = row?.name || "";
    $("supplier-name").placeholder = "默认使用接口域名";
    $("endpoint").value = row?.base_url || "";
    $("secret").required = !row;
    $("secret").placeholder = row ? "留空保留现有密钥 " + row.masked : "粘贴服务商提供的密钥";
    $("secret-note").textContent = row ? "留空沿用现有密钥。地址和密钥的修改对该供应商下所有模型生效。" :
      "密钥加密保存，同一供应商的模型共用这把密钥。";
    $("remove-supplier").hidden = !row;
    $("save-supplier").textContent = row ? "保存修改" : "保存并读取模型";
    report("supplier-error");
    $("supplier-dialog").showModal();
    $("supplier-dialog").scrollTop = 0;
    $(row ? "supplier-name" : "endpoint").focus();
  }
  const asUrl = (text) => new URL(/^[a-z]+:[/][/]/i.test(text.trim()) ? text.trim() : "https://" + text.trim());
  $("endpoint").oninput = () => {
    try {
      $("supplier-name").placeholder = asUrl($("endpoint").value).hostname.replace(/^www[.]/, "");
    } catch { $("supplier-name").placeholder = "默认使用接口域名"; }
  };
  function submitSupplier(action, old = editingSupplier) {
    const body = { id: old?.id || "", revision: old?.revision || "" };
    if (action === "delete") body.cascade = "1";
    if (action === "save") {
      Object.assign(body, { name: $("supplier-name").value.trim(), base_url: $("endpoint").value.trim(), api_key: $("secret").value.trim() });
      if (old && !body.api_key) {
        const from = new URL(old.base_url), to = asUrl(body.base_url);
        if (from.origin !== to.origin) {
          const warning = to.protocol === "http:" ? "新地址使用 HTTP，密钥将以明文传输。\n" : "";
          if (!confirm(`接口地址将从 ${from.origin} 改为 ${to.origin}。\n${warning}确认允许新地址使用现有密钥吗？`)) return;
          body.confirm_reuse_url = body.base_url;
        }
      }
    }
    run(async () => {
      const { id } = await send(root + "/suppliers/" + action, body);
      if (action === "delete") setFolded(old.id, false);
      $("supplier-dialog").close();
      await refresh(true);
      const saved = supplierById(id);
      if (!old && saved) openModel(saved, nextCategory);
      else if (action === "save" && saved && (body.api_key || old.base_url !== saved.base_url)) {
        $("notice").textContent = "已保存，正在重新读取模型…";
        try {
          const result = await send(root + "/suppliers/discover", { supplier_id: id, supplier_revision: saved.revision });
          await refresh(true);
          $("notice").textContent = "已更新连接，读取到 " + result.models.length + " 个模型。";
        } catch { $("notice").textContent = "已保存，暂时读不到目录，请检查接口和密钥。"; }
      }
    }, $("supplier-dialog").open ? "supplier" : "");
  }
  $("new-supplier").onclick = () => openSupplier();
  $("supplier-form").onsubmit = (e) => { e.preventDefault(); submitSupplier("save"); };
  $("supplier-dialog").onclose = () => { $("secret").value = ""; };
  function removeSupplier(group) {
    const count = (site ? data().models : rows()).filter((m) => !m.shared && m.supplier === group.id).length;
    const text = "确认删除供应商「" + group.name + "」" + (count ? "和它下面的 " + count + " 个模型" : "") + "？密钥会一起删除，已有作品会保留。";
    if (confirm(text)) submitSupplier("delete", group);
  }
  $("remove-supplier").onclick = () => removeSupplier(editingSupplier);

  // 添加时可以一次勾选多个；编辑时只有一个，写在输入框里
  const picked = new Map();
  let shownKind = null, toolsTouched = false;
  const toolBoxes = () => [...document.querySelectorAll("#text-tools input, #image-tools input")];
  function setTools(tools) {
    for (const input of toolBoxes()) input.checked = (tools || "").split(",").includes(input.value);
  }
  function openModel(supplier, kind, row = null) {
    editingModel = row;
    $("connection").reset();
    picked.clear();
    shownKind = null;
    toolsTouched = false;
    modelSuppliers = suppliers();
    $("supplier").replaceChildren(...modelSuppliers.map((s) => option(s.id, s.name)));
    $("supplier").value = supplier.id;
    $("category").value = kind;
    filter = kind === "auto" ? "" : kind;
    $("model-title").textContent = (row ? "编辑" : "添加") + (site ? "共享模型" : "模型");
    $("model-id").value = row?.model || "";
    $("model-label").textContent = row ? "模型" : "选择模型，可以一次勾选多个";
    $("nickname").value = row?.name === row?.model ? "" : row?.name || "";
    $("remove-model").hidden = !row;
    $("default-line").hidden = !!row;
    $("unit-price").value = row?.price || "";
    $("currency").value = row?.currency || "CNY";
    $("size-prices").replaceChildren();
    $("size-prices").dataset.key = "";
    $("connection").querySelector("details").open = false;
    setTools(row?.tools);
    catalog = [];
    catalogMessage = "";
    const automatic = !row || row.automatic || (row.automatic == null && row.protocol === "grok") || (row.automatic == null &&
      ["www.moxing.pro", "moxing.pro", "api.moxing.pro"].includes(new URL(supplier.base_url).hostname) &&
      row.category === "video" && /^minimax-h3(?:-std|-turbo)?$/i.test(row.model));
    categoryChanged(automatic ? null : row);
    $("model-dialog").showModal();
    $("model-dialog").scrollTop = 0;
    loadCatalog();
    if (!row && matchMedia("(pointer: fine)").matches) $("model-id").focus({ preventScroll: true });
  }
  // 当前表单说的是哪个模型。勾了多个时没有单独的一个
  const modelValue = () => picked.size === 1 ? [...picked.keys()][0] : picked.size ? "" : $("model-id").value.trim();
  function currentChoice() {
    const id = modelValue();
    return picked.get(id) || catalog.find((m) => m.id === id);
  }
  function savedChoice() {
    return editingModel?.supplier === $("supplier").value &&
      editingModel.model === $("model-id").value.trim() ? editingModel : null;
  }
  function activeKind() {
    const choice = currentChoice();
    if (!editingModel && choice?.category) return choice.category;
    return $("category").value === "auto" ? choice?.category : $("category").value;
  }
  function categoryChanged(row) {
    const kind = shownKind = activeKind();
    const options = protocols[kind] || {};
    $("protocol").replaceChildren(option("auto", "自动识别"),
      ...Object.entries(options).map(([id, title]) => option(id, title)));
    $("protocol").value = row?.protocol || "auto";
    $("scheme").value = row?.auth || "auto";
    $("price-title").textContent = kind ? "预估单价 · 每" + ({ text: "次", image: "张", video: "秒" })[kind] : "预估单价";
    protocolChanged();
  }
  const choiceChanged = () => activeKind() !== shownKind ? categoryChanged() : protocolChanged();
  function protocolChanged() {
    const kind = activeKind(), automatic = $("protocol").value === "auto";
    const match = currentChoice();
    const previous = savedChoice();
    const p = automatic ? (match?.category === kind && match?.protocol || previous?.protocol) : $("protocol").value;
    const simple = site && p === "simple", several = picked.size > 1;
    $("model-id").required = !simple && !picked.size;
    $("model-id").placeholder = simple ? "可留空，使用服务端默认模型" : "搜索模型或输入完整 ID";
    $("nickname").closest(".field").hidden = $("connection").querySelector("details").hidden = several;
    $("text-tools").hidden = several || kind !== "text";
    $("image-tools").hidden = p !== "images-multi";
    $("scheme").querySelector('[value="x-goog-api-key"]').hidden = p !== "gemini";
    if (p !== "gemini" && $("scheme").value === "x-goog-api-key") $("scheme").value = "auto";
    $("scheme-name").textContent = automatic && $("scheme").value === "auto" ? "一般不用改" : "手动设置";
    const note = ({
      "media-task": "通过 /v1/media/generations 创建视频任务，按任务号查询结果。",
      "fastai-video": "使用此供应商的密钥访问 video.fastaitoken.com。",
      gateway: "使用素材上传接口和 /v1/videos/generations。",
      "job-api": "向 /api/v1/jobs 提交，画质档位当作清晰度。只写文字时先用它自己的画图接口画一张首帧。",
      simple: "使用本站约定的 /v1/videos 格式。",
      gemini: "原生 Gemini 接口将自动补全 /v1beta。",
      "images-multi": "根据参考图数量自动选择文生图、单图或多图编辑。"
    })[p] || "";
    const title = protocols[kind]?.[p];
    $("address-note").textContent = automatic ? (title ? "自动适配 · " + title : "选择模型后自动匹配。") : note;
    $("save-model").textContent = editingModel ? "保存修改" : several ? "添加 " + picked.size + " 个模型" : "添加模型";
    drawSizePrices(kind === "video" ? sizesOf(match) : []);
  }
  function sizesOf(match) {
    const route = editingModel && channelList().find((c) => c.id === editingModel.id);
    const sizes = match?.sizes?.length ? match.sizes : route?.resolutions || [];
    return [...new Set([...sizes, ...Object.keys(savedChoice()?.size_prices || {})])];
  }
  // 不同清晰度价钱不一样的，可以分别填
  function drawSizePrices(sizes) {
    const box = $("size-prices"), key = sizes.length > 1 || Object.keys(savedChoice()?.size_prices || {}).length
      ? JSON.stringify([modelValue(), sizes]) : "";
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    box.replaceChildren();
    if (!key) return;
    box.append(el("small", { textContent: "各清晰度价钱不同时分别填，留空的按上面的单价算。" }),
      el("div", { className: "size-grid" }, ...sizes.map((size) => {
        const input = el("input", { inputMode: "decimal", maxLength: 15, placeholder: "同上", value: savedChoice()?.size_prices?.[size] || "" });
        input.dataset.size = size;
        return el("label", {}, size, input);
      })));
  }

  function providerBody() {
    const provider = modelSuppliers.find((s) => s.id === $("supplier").value);
    if (!provider || supplierById(provider.id)?.revision !== provider.revision) {
      throw new Error("供应商已变更，请重新打开配置。");
    }
    return { supplier_id: provider.id, supplier_revision: provider.revision };
  }
  async function loadCatalog() {
    const ticket = ++catalogTicket;
    const automatic = $("protocol").value === "auto" && $("scheme").value === "auto";
    $("catalog").disabled = true;
    catalog = [];
    catalogMessage = "正在读取可用模型…";
    renderCatalog();
    try {
      const response = automatic ? await send(root + "/suppliers/discover", providerBody()) :
        await send(site ? "/api/admin/directory/catalog" : "/api/my-config/catalog", modelBody());
      if (ticket !== catalogTicket) return;
      catalog = response.models.map((m) => typeof m === "string" ? { id: m, category: activeKind() } : m);
      catalogMessage = response.partial ? "已读取部分目录，请核对完整模型名。" : catalog.length ? "" : "供应商未返回模型，可手动输入完整 ID。";
      // 整站就几个模型的，直接替用户勾上
      const fresh = catalog.filter((m) => m.category && !added(m.id) && (!filter || m.category === filter));
      if (!editingModel && catalog.length <= 3 && !picked.size && !$("model-id").value.trim()) for (const m of fresh) picked.set(m.id, m);
    } catch (error) {
      if (ticket !== catalogTicket) return;
      catalogMessage = error.message + " 也可以手动填写模型 ID。";
    } finally {
      if (ticket === catalogTicket) {
        $("catalog").disabled = false;
        if ($("protocol").value === "auto") choiceChanged();
        else protocolChanged();
        if (!editingModel && !toolsTouched) setTools(currentChoice()?.tools);
        renderCatalog();
      }
    }
  }
  const added = (id) => (site ? data().models : rows()).some((m) => !m.shared && m.supplier === $("supplier").value && m.model === id);
  function pickModel(item) {
    if (editingModel) $("model-id").value = item.id;
    else if (picked.has(item.id)) picked.delete(item.id);
    else {
      picked.set(item.id, { ...item, category: item.category || filter });
      if (!catalog.some((m) => m.id === item.id)) $("model-id").value = "";      // 手输的已经收进来了
    }
    toolsTouched = false;
    if (currentChoice()) setTools(currentChoice().tools);
    choiceChanged();
    report("model-error");
    const top = $("catalog-list").scrollTop;
    renderCatalog();
    $("catalog-list").scrollTop = top;
    if (editingModel && !matchMedia("(pointer: fine)").matches) $("model-id").blur();
  }
  function renderCatalog() {
    const simplify = (s) => s.toLowerCase().replace(/[ _-]+/g, "");
    const value = $("model-id").value.trim();
    const query = simplify(value);
    const choice = currentChoice();
    const matches = catalog.filter((m) => simplify(m.id).includes(query) &&
      (!filter || !m.category || m.category === filter));
    const filters = $("model-filters");
    filters.hidden = !!editingModel;
    $("picked-models").hidden = !picked.size;
    $("picked-models").replaceChildren(...[...picked.values()].map((m) => {
      const chip = button(m.id, () => pickModel(m), "preset");
      chip.title = chip.ariaLabel = "取消选择 " + m.id;
      chip.append(icon("x"));
      return chip;
    }));
    filters.replaceChildren(...Object.entries({ "": "全部", ...categories }).map(([id, label]) => {
      const tab = button(label, () => {
        if (filter === id) return;
        filter = id;
        $("category").value = id || "auto";
        choiceChanged();
        renderCatalog();
      }, "model-filter");
      if (catalog.length) tab.append(el("span", { className: "filter-count" }, String(id ? catalog.filter(m => m.category === id).length : catalog.length)));
      tab.setAttribute("aria-pressed", String(filter === id));
      return tab;
    }));
    const list = $("catalog-list");
    const manual = !editingModel && value && !catalog.some((m) => m.id === value) && !picked.has(value);
    list.hidden = !matches.length && !manual;
    const items = matches.slice(0, 100).map((m) => {
      const btn = button("", () => pickModel(m), "catalog-item"), had = !editingModel && added(m.id);
      const on = editingModel ? m.id === value : picked.has(m.id);
      const facts = had ? "已添加" : m.category === "video" && m.inputs ? videoFeatures(m) : (m.tools || "").includes("vision") ? "能看图" : "";
      btn.append(el("span", { className: "kind " + (m.category || ""), textContent: categories[m.category] || "其他" }),
        el("span", {}, displayId(m.id), ...(displayId(m.id) !== m.id ? [el("small", {}, m.id)] : []),
          ...(facts ? [el("small", {}, facts)] : [])));
      btn.disabled = had;
      btn.setAttribute("aria-pressed", String(on));
      if (on) btn.append(icon("check"));
      return btn;
    });
    if (manual) {
      const btn = button("", () => pickModel({ id: value, category: filter }), "catalog-item");
      btn.append(el("span", { className: "kind", textContent: "手填" }), el("span", { textContent: "使用「" + value + "」" }));
      items.push(btn);
    }
    list.replaceChildren(...items);
    list.scrollTop = 0;
    const p = $("protocol").value;
    const presets = (suggestions[p] || []).filter((id) =>
      !catalog.some((m) => m.id === id || m.id === "grok/" + id) && simplify(id).includes(query));
    $("suggestions").replaceChildren(el("small", { textContent: "常用 ID" }), ...presets.map((id) =>
      button(id, () => pickModel({ id, category: "video" }), "preset")));
    $("suggestions").hidden = !presets.length;
    let note = matches.length > 100 ? "匹配 " + matches.length + " 个，显示前 100 个，可继续搜索。" :
      matches.length ? "可选 " + matches.length + " 个模型，也可手动输入完整 ID。" : "列表里没有匹配的，可手动输入完整 ID。";
    if (choice && !choice.category && !activeKind()) note = "模型未标明用途，请选择文字、图片或视频。";
    if (/^minimax-h3-(std|turbo)$/i.test(value) && choice?.protocol === "media-task") note = "添加素材后，服务商会通过临时链接读取本次使用的素材。";
    $("catalog-note").textContent = catalogMessage || note;
  }
  function modelBody() {
    const model = modelValue();
    const choice = currentChoice();
    const category = activeKind() || "auto";
    const automatic = $("protocol").value === "auto";
    // 目录暂时不可用时，保留已有模型上一次保存的匹配结果。
    const previous = editingModel?.automatic ? savedChoice() : null;
    const match = choice?.category === category && choice.protocol ? choice : previous;
    const matched = automatic && match?.protocol;
    const protocol = matched || $("protocol").value;
    const auth = $("scheme").value === "auto" && matched ? match.auth : $("scheme").value;
    const body = { id: editingModel?.id || "", revision: editingModel?.revision || "", ...providerBody(), category,
      protocol, auth, automatic: automatic && $("scheme").value === "auto" ? "1" : "0",
      model, name: $("nickname").value.trim() || Array.from(displayId(model)).slice(0,40).join(""),
      price: $("unit-price").value.trim(), currency: $("currency").value };
    if (category === "video") body.size_prices = [...$("size-prices").querySelectorAll("input")]
      .filter((x) => x.value.trim()).map((x) => x.dataset.size + "=" + x.value.trim()).join(";");
    // 手填的模型没有能力说明，没动过勾选就交给服务端按名字判断
    if (editingModel || toolsTouched || choice?.tools != null) body.tools =
      [...document.querySelectorAll("#image-tools:not([hidden]) input:checked, #text-tools:not([hidden]) input:checked")].map((x) => x.value).join(",");
    if (toolsTouched) body.manual_tools = "1";
    return body;
  }
  // 勾了多个时，每个都用自动识别出的方式
  const quickBody = (m) => ({ id: "", revision: "", ...providerBody(), category: m.category || "auto", protocol: m.protocol || "auto",
    auth: m.auth || "auto", automatic: "1", model: m.id, name: Array.from(displayId(m.id)).slice(0, 40).join(""), price: "", currency: "CNY",
    ...(m.tools != null ? { tools: m.tools } : {}) });
  const modelPath = site ? "/api/admin/directory/" : "/api/my-config/connections/";
  function removeModel(item) {
    const warning = selected(item.category) === item.id ? "当前默认模型将被移除。" : "";
    if (!confirm("确认删除" + (site ? "共享" : "") + "模型「" + titleOf(item) + "」？" + warning + "已有作品会保留。")) return;
    run(async () => {
      await send(modelPath + "delete", { id: item.id, revision: item.revision, supplier_id: item.supplier });
      checks.delete(item.id);
      $("model-dialog").close();
      await refresh(true);
    }, $("model-dialog").open ? "model" : "");
  }
  function submitModel() {
    run(async () => {
      const bodies = picked.size > 1 ? [...picked.values()].map(quickBody) : [modelBody()];
      const first = new Set(), saved = [], failed = [];
      for (const [i, body] of bodies.entries()) {
        if (["auto", "video"].includes(body.category) && !currentChoice()) {
          const canonical = grokIds.find((id) => id.replaceAll("-", " ") === body.model.toLowerCase());
          if (canonical && (body.protocol === "auto" || (suggestions[body.protocol] || []).includes(canonical))) body.model = canonical;
        }
        // 每种用途只有第一个当默认
        if (!editingModel) body.default = $("make-default").checked && !first.has(body.category) ? "1" : "0";
        first.add(body.category);
        if (bodies.length > 1) $("save-model").textContent = `正在添加 ${i + 1} / ${bodies.length}`;
        try {
          saved.push(await send(modelPath + "save", body));
          picked.delete(body.model);
        } catch (e) {
          if (bodies.length === 1) throw e;
          failed.push(body.model + "：" + e.message);
        }
      }
      if (saved.length) {
        setFolded($("supplier").value, false);
        await refresh(true);
      }
      if (saved.length && bodies.length === 1) {
        const item = (site ? data().models : rows()).find(m => !m.shared && m.supplier === bodies[0].supplier_id &&
          (m.id === saved[0].id || m.model === bodies[0].model));
        if (item?.inspection?.state === "pending") checkModel(item).catch(() => {});
      }
      if (failed.length) {
        choiceChanged();
        renderCatalog();
        throw new Error((saved.length ? "已添加 " + saved.length + " 个。" : "") + "没加上的：" + failed.join("；"));
      }
      $("model-dialog").close();
      if (!editingModel) $("notice").textContent = saved.length > 1 ? "已添加 " + saved.length + " 个模型。" : "模型已添加，可以去创作了。";
    }, "model").finally(() => { if ($("model-dialog").open) protocolChanged(); });
  }
  $("supplier").onchange = () => {
    catalog = [];
    picked.clear();
    categoryChanged();
    loadCatalog();
  };
  $("protocol").onchange = () => {
    report("model-error");
    $("scheme").value = "auto";
    protocolChanged();
    renderCatalog();
  };
  $("scheme").onchange = () => protocolChanged();
  $("model-id").oninput = () => {
    report("model-error");
    choiceChanged();
    if (!editingModel && !toolsTouched && !picked.size) setTools(currentChoice()?.tools);
    renderCatalog();
  };
  for (const input of toolBoxes()) input.addEventListener("change", () => { toolsTouched = true; });
  $("catalog").onclick = loadCatalog;
  $("model-dialog").addEventListener("close", () => { catalogTicket++; });
  $("connection").onsubmit = (e) => { e.preventDefault(); submitModel(); };
  $("remove-model").onclick = () => removeModel(editingModel);
  for (const d of document.querySelectorAll("dialog")) {
    for (const btn of d.querySelectorAll(".close")) btn.onclick = () => d.close();
    d.oncancel = (e) => { if (busy) e.preventDefault(); };
  }

  return { draw, run, report, get busy() { return busy; } };
}
