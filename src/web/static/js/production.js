"use strict";

// 草稿留在当前标签页。工作台只在明确应用、收取时回读项目。
(() => {
  const dialog = $("production"), content = $("pr-content"), footer = $("pr-footer"), error = $("pr-error");
  const root = () => "/api/boards/" + bid;
  const storage = () => "script:" + bid;
  const group = (className, ...kids) => el("div", { className }, ...kids);
  const line = (...kids) => group("pr-line", ...kids);
  const label = (text, child) => el("label", {}, text, child);
  const note = (text) => el("p", { className: "pr-note", textContent: text });
  const num = (i) => String(i).padStart(2, "0");
  const option = (id, text) => el("option", { value: id, textContent: text });
  const opNames = { text: "优化图片提示词", image: "生成首帧", video: "生成视频" };
  const states = { skip: "跳过", pending: "排队待发", sending: "提交中", running: "制作中", done: "完成",
    waiting: "等待衔接", cancelled: "已取消", failed: "失败", unknown: "待核实" };
  let bid, draft, busy = false, timer, screen = 0, selected, operation, tails;
  const close = () => dialog.close();
  const showError = (e) => { error.hidden = false; error.textContent = e.message; };
  function btn(text, fn, className = "calm", id = "") {
    const button = el("button", { type: "button", textContent: text, className, id });
    button.onclick = async () => {
      if (busy) return;
      error.hidden = true;
      busy = true;
      content.inert = footer.inert = $("pr-close").disabled = true;
      const old = button.textContent;
      const stop = ticking(button, id === "pr-ai" ? "AI 正在写，" : "处理中，");
      try { await fn(); }
      catch (e) { showError(e); }
      finally {
        stop();
        busy = content.inert = footer.inert = $("pr-close").disabled = false;
        button.textContent = old;
      }
    };
    return button;
  }
  function show(title, subtitle, body, ...actions) {
    screen++;
    clearTimeout(timer);
    error.hidden = true;
    $("pr-title").textContent = title;
    $("pr-sub").textContent = subtitle;
    content.replaceChildren(body);
    content.scrollTop = 0;
    footer.replaceChildren(...actions);
    if (!dialog.open) dialog.showModal();
  }
  dialog.oncancel = (e) => { if (busy) e.preventDefault(); };
  dialog.onclose = () => { clearTimeout(timer); screen++; };
  $("pr-close").onclick = close;
  function bind(id, fn) {
    $(id).onclick = () => guard(async () => {
      await Shots.flush();
      bid = board.id;
      await fn();
    })();
  }
  async function flush() {
    await Shots.flush();
    if (board.id !== bid) throw new Error("当前画布已切换，请重新打开。");
    return board.rev;
  }
  async function refresh() {
    past = [];
    await openBoard(bid, true);
    Shots.switchView(true);
  }
  function remember() {
    try { sessionStorage.setItem(storage(), JSON.stringify(draft)); }
    catch { showError(new Error("此标签页无法保存草稿，请先复制内容。")); }
  }
  function input(obj, key, placeholder, maxLength, rows = 0, type = "text") {
    const field = el(rows ? "textarea" : "input", { placeholder, maxLength, value: obj[key] ?? "", ariaLabel: placeholder });
    if (rows) field.rows = rows;
    else field.type = type;
    field.oninput = () => {
      obj[key] = type === "number" ? Number(field.value) : field.value;
      remember();
      if (key === "seconds" && draft.step === 2) meter();
    };
    return field;
  }
  function select(pairs, value, change) {
    const node = el("select", {}, ...pairs.map(([v, text]) => option(v, text)));
    node.value = value;
    node.onchange = () => change(node.value);
    return node;
  }
  function check(text, checked, change) {
    const box = el("input", { type: "checkbox", checked });
    box.onchange = () => change(box.checked);
    return el("label", { className: "pr-check" }, box, text);
  }
  function openScript(mode = "idea", fresh = false) {
    draft = fresh ? null : JSON.parse(sessionStorage.getItem(storage()) || "null");
    if (!draft) draft = { mode, token: newId(), step: 0, idea: "", story: "", style: board.settings.style || "",
      ratio: board.settings.ratio || "16:9", seconds: 15, count: 0, id: Shots.fallback("text") || "", assets: [], shots: [] };
    scriptPage();
  }
  function scriptPage() {
    const d = draft, step = d.step;
    const pages = ["剧本草稿", "素材清单", "分镜草稿"];
    const models = Shots.modelRows("text");
    const picker = select([["", "手工编写"], ...models.map((m) => [m.id, Shots.modelName(m)])], d.id,
      (id) => { d.id = id; scriptPage(); });
    if (!picker.value) { d.id = ""; picker.value = ""; }
    picker.id = "pr-model";
    const rail = group("pr-rail", ...pages.map((title, i) =>
      group(i === step ? "current" : "", el("b", {}, num(i + 1)), title)),
      label("文字模型", picker), note(d.id ? "点带 AI 的按钮才会调用模型，" + payNote(models.find((m) => m.id === d.id)) + "。" : "可全程手工填写。"),
      btn("清空草稿", () => { if (confirm("清空当前标签页里的剧本草稿？")) openScript("idea", true); }, "quiet"));
    const body = group("pr-page");
    const nav = (i) => { d.step = i; scriptPage(); };
    const ai = (text, stage) => {
      const node = btn(text, async () => {
        if (d[stage].length && !confirm("重新生成会替换本步内容，继续吗？")) return;
        const revision = models.find((m) => m.id === d.id)?.revision;
        const result = await send(root() + "/script", { ...d, revision, stage });
        d[stage] = result[stage];
        scriptPage();
      }, d[stage].length ? "calm" : "main", "pr-ai");
      node.disabled = !d.id;
      return node;
    };
    if (step === 0) {
      const modes = ["idea", "import", "manual"].map((mode, i) => {
        const button = btn(["从创意生成", "导入剧本", "手工拆镜"][i], () => { d.mode = mode; scriptPage(); }, "quiet");
        button.setAttribute("aria-pressed", String(d.mode === mode));
        return button;
      });
      body.append(group("pr-modes", ...modes));
      if (d.mode === "idea") {
        body.append(input(d, "idea", "写一句创意，例如，末班列车穿过雨中的山谷", 20000, 2), ai("AI 写剧本", "story"));
      }
      if (d.mode === "import") {
        const file = el("input", { type: "file", accept: ".txt,.md,.markdown", ariaLabel: "选择 UTF-8 剧本文件" });
        file.onchange = async () => {
          const entry = file.files[0];
          if (!entry) return;
          try {
            if (entry.size > 80000 || !/\.(txt|md|markdown)$/i.test(entry.name)) throw new Error("请选择 80 KB 内的 TXT 或 Markdown。");
            const text = new TextDecoder("utf-8", { fatal: true }).decode(await entry.arrayBuffer());
            if (text.length > 20000) throw new Error("最多导入 20000 字。");
            if (!d.story || confirm("用文件内容替换当前剧本？")) { d.story = text; scriptPage(); }
          } catch (e) { showError(e instanceof TypeError ? new Error("请使用 UTF-8 编码的文件。") : e); }
        };
        body.append(label("上传 TXT 或 Markdown，也可以直接粘贴", file));
      }
      const ratio = select(["16:9","9:16","1:1","4:3","3:4"].map((r) => [r,r]), d.ratio, (v) => { d.ratio = v; remember(); });
      body.append(label("剧本正文", input(d, "story", "在这里写作或修改剧本，手工拆镜可留空", 20000, 6)),
        group("pr-spec", label("风格", input(d,"style","如，水墨",200)), label("比例", ratio),
          label("目标秒数", input(d,"seconds","目标秒数",4,0,"number")), label("镜头数 · 0 自动", input(d,"count","镜头数",2,0,"number"))));
    } else if (step === 1) {
      body.append(line(ai("AI 提取清单", "assets"), btn("＋ 添加素材", () => {
        d.assets.push({ kind: "character", name: "", description: "" }); scriptPage();
      })), note("可关联当前画布上的素材。未关联的设定会创建为文本卡片，在下一步按镜头引用。"));
      d.assets.forEach((a, i) => {
        const kind = select([["character","角色"],["scene","场景"],["prop","道具"]], a.kind,
          (v) => { a.kind = v; a.card = ""; scriptPage(); });
        const links = board.cards.filter((c) => [a.kind, "text", "image"].includes(c.type))
          .map((c) => [c.id, profileCards[c.id]?.name || c.text?.slice(0,20) || "图片 · " + c.id.slice(-5)]);
        const link = select([["", "创建文本卡片"], ...links], a.card || "", (v) => { a.card = v; remember(); });
        const name = input(a, "name", "名称", 80);
        let old = a.name;
        name.onchange = () => {
          if (old) for (const s of d.shots) s.refs = s.refs.map((v) => v === old ? a.name.trim() : v);
          old = a.name.trim(); remember();
        };
        body.append(group("pr-block", line(kind, name, link, btn("移除", () => {
          d.assets.splice(i,1);
          for (const s of d.shots) s.refs = s.refs.filter((v) => v !== a.name.trim());
          scriptPage();
        }, "quiet")), input(a, "description", "外观、服装或布景", 1000, 2)));
      });
    } else {
      body.append(line(ai("AI 自动拆镜", "shots"), btn("＋ 添加镜头", () => {
        d.shots.push({ name: "", seconds: 5, action: "", refs: [] });
        scriptPage(); content.scrollTop = content.scrollHeight;
      }), el("strong", { id: "pr-total" })), group("pr-meter"));
      d.shots.forEach((s, i) => {
        const more = el("details", {}, el("summary", {}, "景别、运镜、对白与提示词"));
        for (const [key, title, max] of [["framing","景别",80],["camera","运镜",300],["group","分组",48],["props","道具",500],
          ["dialogue","对白",1000],["audio","声音",500],["imagePrompt","图片提示词",5000],["videoPrompt","视频提示词",5000]]) {
          more.append(label(title, input(s,key,title,max,max > 500 ? 2 : 0)));
        }
        const refs = d.assets.map((a) => a.name.trim()).filter(Boolean).map((name) =>
          check(name, s.refs.includes(name), (yes) => { s.refs = yes ? [...s.refs, name] : s.refs.filter((n) => n !== name); remember(); }));
        body.append(group("pr-block", line(el("b", {}, num(i+1)), input(s,"name","镜头名称",80), input(s,"seconds","镜头秒数",2,0,"number"), "秒",
          btn("移除", () => { d.shots.splice(i,1); scriptPage(); }, "quiet")), input(s,"action","画面动作",1000,2), line(...refs), more));
      });
    }
    show("剧本拆镜", board.name, group("pr-layout", rail, body),
      step ? btn("上一步", () => nav(step - 1)) : btn("暂存并关闭", close),
      note(step === 2 ? "只追加分镜和素材，不生成图片或视频。" : "草稿保留在当前标签页"),
      btn(["确认剧本", "确认清单", "追加到分镜"][step], async () => {
        if (step < 2) {
          if (!Number.isInteger(d.seconds) || d.seconds < 1 || d.seconds > 2400 || !Number.isInteger(d.count) ||
              d.count < 0 || d.count > 40 || (d.count && (d.seconds < d.count || d.seconds > d.count*60))) throw new Error("请检查镜头数和目标时长，每镜 1 到 60 整秒，最多 40 镜。");
          const names = d.assets.map((a) => a.name.trim());
          if (step && (names.includes("") || new Set(names).size !== names.length)) throw new Error("请填写不重复的素材名称。");
          nav(step+1); return;
        }
        const result = await send(root()+"/script", { ...d, rev: await flush(), stage: "apply" });
        sessionStorage.removeItem(storage());
        await refresh();
        Shots.select(result.first);
        close();
      }, "main", "pr-next"));
    if (step === 2) meter();
    remember();
  }
  function meter() {
    const sum = draft.shots.reduce((total,s) => total + s.seconds, 0);
    $("pr-total").textContent = draft.shots.length + " 镜 · " + sum + " / " + draft.seconds + " 秒";
    $("pr-total").classList.toggle("over", sum !== draft.seconds);
    const bar = content.querySelector(".pr-meter");
    bar.replaceChildren(...draft.shots.map((s,i) => {
      const node = el("span", { title: s.name + " · " + s.seconds + " 秒" }, num(i+1));
      node.style.flexGrow = Math.max(0,s.seconds);
      return node;
    }));
  }

  function range(reset = false) {
    const rows = board.shots;
    if (reset) {
      operation = "image";
      selected = new Set(rows.map((s) => s.id));
      tails = new Set();
    }
    const body = group("pr-page", group("pr-modes", ...Object.entries(opNames).map(([key, title]) => {
      const node = btn(title, () => { operation = key; range(); }, "quiet");
      node.setAttribute("aria-pressed", String(operation === key));
      return node;
    })), note("沿用每镜、项目和个人默认模型。已有图片或视频候选的镜头会跳过。"));
    if (!rows.length) body.append(note("请先在分镜工作台添加镜头。"));
    rows.forEach((s,i) => {
      const row = line(check(num(i+1) + "   " + (s.name || "未命名"), selected.has(s.id), (v) => v ? selected.add(s.id) : selected.delete(s.id)),
        note(s.seconds + " 秒"));
      if (operation === "video" && i && !s.image && !s.videos.length) {
        row.append(check("接上一镜尾帧", tails.has(s.id), (v) => v ? tails.add(s.id) : tails.delete(s.id)));
      }
      body.append(group("pr-entry", row));
    });
    show("批量生成", board.name, body, btn("批次记录", () => historyPage()), note("预览不扣费"),
      btn("预览计划", () => preview(operation, [...selected], operation === "video" ? [...tails].filter((s) => selected.has(s)) : []), "main", "pr-preview"));
  }
  async function preview(op, shots, dependencies, retry) {
    if (!shots.length) throw new Error("请先选择镜头。");
    const plan = await send(root()+"/batches/preview", { rev: await flush(), operation: op,
      shots, tails: dependencies, fallback: Shots.fallback(op), retry });
    const confirm = btn("开始" + { text: `优化 ${plan.count} 条提示词`, image: `生成 ${plan.count} 张图片`, video: `生成 ${plan.count} 条视频` }[op], async () => {
      await send(root()+"/batches/confirm", { id: plan.id });
      await historyPage(plan.id);
    }, "main", "pr-confirm");
    confirm.disabled = !plan.count;
    show("核对生成计划", opNames[op], report(plan, true), btn("返回", () => retry ? historyPage(retry) : range()),
      note("请在 10 分钟内确认。按镜头顺序发出，同时最多 3 项"), confirm);
  }
  function report(plan, preview = false) {
    const costs = Object.entries(plan.scale ? plan.known : {}).map(([k,v]) => k.replace("共享接口 · ", "站点承担 ").replace("个人接口 · ", "从你的账户扣 ") + " " + v / plan.scale);
    const models = plan.items.filter((i) => i.model && i.status !== "skip").map((i) => i.model);
    const mine = models.filter((m) => m.cost == null && m.payer === "个人接口").length;
    if (mine) costs.push(mine + " 项从你的账户扣费，未填单价");
    if (models.some((m) => m.cost == null && m.payer !== "个人接口")) costs.push("费用由站点承担");
    const amount = plan.count + ({ text: " 条提示词", image: " 张图片" }[plan.operation] || ` 条视频 · 共 ${plan.seconds} 秒`);
    const body = group("pr-page", group("pr-summary", el("strong", {}, amount),
      el("span", {}, plan.count ? costs.join(" / ") : "没有要执行的项目")));
    for (const item of plan.items) {
      const model = item.model;
      const details = el("details", {}, el("summary", {}, num(item.number) + "  " + (item.name || "未命名") + (plan.operation === "video" ? " · " + item.seconds + " 秒" : "")),
        note(item.prompt || item.reason));
      const status = el("strong", { className: "pr-" + item.status }, preview && item.status === "pending" ? "将生成" :
        item.collected ? "已收取" : item.retried ? "已重试" : states[item.status]);
      const cover = item.status !== "done" ? "" : item.asset ? "/api/assets/" + item.asset : item.job ? media({ id: item.job }, "frame") : "";
      const node = group("pr-entry", line(...(cover ? [el("img", { className: "pr-cover", src: cover, alt: "" })] : []), details, status));
      if (model) node.append(note([model.payer, Shots.modelName(model), model.cost == null ? "" : "预估 " + model.currency + " " + model.cost/plan.scale,
        model.reference && model.cost == null && (model.payer === "个人接口" || state.me.admin) ? "内置参考价 US$" + [...new Set(model.reference)].join("–") + "，非实际报价" : "",
        VideoInputs.title[item.mode], item.ratio, plan.operation === "video" && model.size, model.inputs?.provisional && item.mode !== "first" && VideoInputs.unsure, item.depends ? "接前镜尾帧" : ""].filter(Boolean).join(" · ")));
      if (item.reason) node.append(note(item.reason));
      if (item.text) node.append(el("p", {}, item.text));
      body.append(node);
    }
    return body;
  }
  async function historyPage(id) {
    const expected = screen;
    const { batches } = await get(root()+"/batches");
    if (expected !== screen || !dialog.open) return;
    const plan = batches.find((b) => b.id === id) || batches[0];
    if (!plan) return show("批次记录", board.name, note("还没有执行过批次。"), btn("返回", () => range(true)));
    const menu = select(batches.map((b) => [b.id, day(b.confirmed*1000) + " · " + opNames[b.operation] + " · " + b.id.slice(-5)]),
      plan.id, (v) => historyPage(v).catch(showError));
    const body = report(plan);
    body.prepend(menu);
    const actions = [btn("新计划", () => range(true))];
    const items = plan.items;
    // 前一镜已经做好、只差采用的衔接镜头
    const linked = items.some((i) => i.status === "waiting" && items.some((j) => j.shot === i.depends && j.status === "done" && !j.collected));
    const act = async (action, adopt = false) => {
      await send(root()+"/batches/"+action, { id: plan.id, rev: await flush(), adopt });
      if (action === "collect") {
        await refresh();
        // 采用后，等着接尾帧的镜头就能继续了
        if (adopt && items.some((i) => i.status === "waiting" && items.some((j) => j.shot === i.depends && j.status === "done")))
          await send(root()+"/batches/resume", { id: plan.id, rev: await flush() });
      }
      await historyPage(plan.id);
    };
    if (items.some((i) => ["waiting","pending"].includes(i.status))) {
      actions.push(btn("取消未派发", () => act("cancel"), "quiet"));
      body.append(note(linked ? "「等待衔接」的镜头要用上一镜的尾帧开头。收取并采用后，它会自动接着生成。" :
        items.some((i) => i.status === "waiting") ? "「等待衔接」的镜头要用上一镜的尾帧开头。上一镜做好并采用后才会开始。" : "取消只对还没发出的镜头有效，已发出的会照常完成并计费。"));
    }
    if (!linked && items.some((i) => i.status === "waiting") && !items.some((i) => ["pending", "sending", "running"].includes(i.status))) actions.push(btn("上一镜已采用，继续", () => act("resume")));
    const failed = items.filter((i) => i.status === "failed" && !i.retried);
    if (failed.length) actions.push(btn("仅重试失败项", () => preview(plan.operation, failed.map((i) => i.shot),
      failed.filter((i) => i.depends).map((i) => i.shot), plan.id)));
    if (items.some((i) => i.status === "done" && !i.collected)) {
      if (plan.operation === "text") actions.push(btn("应用已完成的建议", () => act("collect"), "main", "pr-collect"));
      else actions.push(btn("只放进候选", () => act("collect")), btn(linked ? "收取、采用并接着生成" : "收取并采用", () => act("collect", true), "main", "pr-collect"));
    }
    show("批次记录", board.name, body, ...actions);
    if (items.some((i) => ["pending","sending","running"].includes(i.status))) {
      const here = screen;
      const tick = async () => {
        if (here !== screen || !dialog.open) return;
        if (busy || document.activeElement === menu || content.querySelector("details[open]")) { timer = setTimeout(tick, 1000); return; }
        const top = content.scrollTop;
        try { await historyPage(plan.id); content.scrollTop = top; }
        catch (e) { showError(e); }
      };
      timer = setTimeout(tick, 1600);
    }
  }
  bind("sh-script", () => openScript());
  bind("start-script", () => openScript());
  bind("sh-batch", () => range(true));
  for (const mode of ["idea", "import"]) bind("new-" + mode, async () => {
    $("menu").open = false;
    await openBoard(await createBoard());
    bid = board.id;
    openScript(mode, true);
  });
})();
