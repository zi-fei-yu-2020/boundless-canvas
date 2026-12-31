"use strict";

const directory = "/api/admin/users";
const editor = $("editor");
let roster = [], selected = null, deleting = false, requestId = 0;

function feedback(text, bad = false) {
  $("feedback").hidden = !text;
  $("feedback").textContent = text;
  $("feedback").classList.toggle("problem", bad);
}

function displayGate(open) {
  $("registration").checked = open;
  $("gate-label").textContent = open ? "已开放" : "已关闭";
  $("policy").textContent = open ? "新用户可自行注册，注册后自动获得下方的默认权限。" : "仅管理员可以添加用户。已有账号可正常登录。";
}

function accountRow(user) {
  const { name, admin, disabled, shared, daily, today, seen } = user;
  const initial = Array.from(name)[0];
  const hue = admin ? "boss" : "tone" + (Array.from(name).reduce((sum, c) => sum + c.codePointAt(0), 0) % 4);
  const avatar = el("span", { className: "avatar " + hue, ariaHidden: "true" }, initial.toUpperCase());
  const identity = el("div", { className: "identity" }, avatar, el("div", {},
    el("strong", { textContent: name }), el("small", { textContent: admin ? "管理员" : "普通用户" })));
  if (!admin) {
    const box = el("input", {type:"checkbox", className:"pick-user", value:user.id, ariaLabel:"选择 " + name});
    box.onchange = () => {
      if (box.checked) chosen.add(user.id);
      else chosen.delete(user.id);
      showSelection();
    };
    identity.prepend(box);
  } else identity.classList.add("protected");
  const status = el("span", { className: "status" }, disabled ? "已停用" : "已启用");
  const rights = el("div", { className: "grants", ariaLabel: "站内授权" });
  for (const [key, title] of Object.entries(grants)) {
    if (user[key]) rights.append(el("span", {}, title));
  }
  if (!shared && !user.shared_text && !user.shared_image) rights.append(el("small", {}, "未授权站内资源"));
  const quota = el("div", { className: "usage" }, el("span", { className: "mobile" }, "今日额度 "),
    String(today), el("small", {}, " / " + (daily ?? "不限")));
  if (daily) quota.append(el("progress", { max: daily, value: today, ariaLabel: "今日已用额度" }));
  const activity = el("small", { className: "activity" },
    seen ? (Date.now() / 1000 - seen < 75 && !disabled ? "刚刚" : day(seen * 1000)) : "暂无记录");
  const actions = el("div", { className: "actions" });
  if (admin) actions.append(el("small", {}, "配置文件管理"));
  else {
    const edit = el("button", { className: "quiet edit", ariaLabel: "编辑 " + name }, "编辑");
    const remove = el("button", { className: "quiet remove", title: "删除用户", ariaLabel: "删除 " + name }, icon("bin"));
    edit.onclick = () => showEditor(user);
    remove.onclick = () => showEditor(user, true);
    actions.append(edit, remove);
  }
  return el("article", { className: "line" + (disabled ? " disabled" : ""), ariaLabel: name }, identity, status, rights, quota, activity, actions);
}

const grants = {shared_text: "文字", shared_image: "图片", shared: "视频"};
const quotas = {daily: "视频份数", text_daily: "文字次数", image_daily: "图片张数", video_daily: "视频秒数", budget_cny: "人民币（元）", budget_usd: "美元"};
const unassigned = u => !u.shared_text && !u.shared_image && !u.shared;
const chosen = new Set();
let page = 1, matches = [], visible = [], defaults = {}, editingDefaults = false;

function describeDefaults() {
  const d = defaults;
  const amount = (n, unit) => n == null ? "不限" : n + " " + unit;
  const item = (name, value, on) => el("div", {className: on ? "available" : ""},
    el("span", {}, name), el("strong", {}, on ? value : "未开放"));
  const budget = [d.budget_cny != null && "¥" + d.budget_cny, d.budget_usd != null && "$" + d.budget_usd].filter(Boolean);
  $("default-summary").replaceChildren(
    item("共享文字", amount(d.text_daily, "次"), d.shared_text),
    item("共享图片", amount(d.image_daily, "张"), d.shared_image),
    item("共享视频", (d.daily == null ? "份数不限" : d.daily + " 份") + (d.video_daily == null ? "" : " · " + d.video_daily + " 秒"), d.shared),
    item("每日预算", budget.join(" / ") || "不限", true));
  $("default-note").textContent = "仅用于新注册和新建的账号，额度按天计算。" + (d.count_personal ? "个人接口计入额度。" : "个人接口不计入额度。");
  $("edit-defaults").disabled = false;
  $("apply-defaults").disabled = !roster.some(u => !u.admin);
}

function showSelection() {
  const eligible = matches.filter(u => !u.admin);
  const local = visible.filter(u => !u.admin);
  const n = local.filter(u => chosen.has(u.id)).length;
  Object.assign($("select-page"), {disabled: !local.length, checked: !!n && n === local.length, indeterminate: n > 0 && n < local.length});
  const all = $("select-all");
  all.textContent = ($("filter").value === "all" && !$("search").value.trim() ? "全选普通用户" : "全选筛选结果") + "（" + eligible.length + "）";
  all.hidden = !eligible.length || eligible.every(u => chosen.has(u.id));
  $("selected-count").textContent = chosen.size ? "已选 " + chosen.size + " 人" : "";
  $("clear-selection").hidden = $("batch-actions").hidden = !chosen.size;
  $("selection").classList.toggle("active", !!chosen.size);
  for (const box of $("list").querySelectorAll(".pick-user")) box.checked = chosen.has(box.value);
}

function paginate(pages) {
  function go(n, text) {
    const button = el("button", {type:"button", className:"quiet", disabled:n < 1 || n > pages}, text);
    if (n === page) button.setAttribute("aria-current", "page");
    button.onclick = () => {
      page = n;
      drawUsers();
      document.querySelector(".directory").scrollIntoView({block:"start"});
    };
    return button;
  }
  const start = Math.max(1, Math.min(page - 1, pages - 2));
  const buttons = [go(page - 1, "上一页")];
  for (let n = start; n <= Math.min(pages, start + 2); n++) buttons.push(go(n, String(n)));
  buttons.push(go(page + 1, "下一页"));
  $("page-buttons").replaceChildren(...buttons);
  $("page-buttons").hidden = pages <= 1;
  $("pager").hidden = matches.length <= 20 && $("page-size").value === "20";
}

function drawUsers() {
  const query = $("search").value.normalize("NFKC").trim().toLowerCase();
  const key = $("filter").value;
  matches = roster.filter(u => u.name.normalize("NFKC").toLowerCase().includes(query) &&
    (key === "all" || (key === "enabled" && !u.disabled) || (key === "unassigned" && unassigned(u)) || u[key] === true));
  const eligible = new Set(matches.filter(u => !u.admin).map(u => u.id));
  for (const id of chosen) if (!eligible.has(id)) chosen.delete(id);
  const size = Number($("page-size").value), pages = Math.max(1, Math.ceil(matches.length / size));
  page = Math.min(page, pages);
  visible = matches.slice((page - 1) * size, page * size);
  $("count").textContent = matches.length === roster.length ? roster.length : matches.length + " / " + roster.length;
  $("empty").hidden = !!matches.length;
  $("list").replaceChildren(...visible.map(accountRow));
  showSelection();
  paginate(pages);
}

$("select-page").onchange = e => {
  for (const u of visible) {
    if (u.admin) continue;
    if (e.target.checked) chosen.add(u.id);
    else chosen.delete(u.id);
  }
  showSelection();
};
$("select-all").onclick = () => {
  for (const u of matches) if (!u.admin) chosen.add(u.id);
  showSelection();
};
$("clear-selection").onclick = () => { chosen.clear(); showSelection(); };
$("page-size").onchange = () => { page = 1; drawUsers(); };
$("search").oninput = $("filter").onchange = () => { chosen.clear(); page = 1; drawUsers(); };

async function read(url) {
  const res = await fetch(url, { signal: AbortSignal.timeout(15000) });
  if (res.status === 401) location.replace("/login");
  if (res.status === 403) location.replace("/");
  if (!res.ok) throw new Error();
  return res.json();
}

async function refresh(initial) {
  const current = ++requestId;
  const info = initial || await read(directory);
  if (current !== requestId) return;
  defaults = info.defaults;
  roster = info.users.sort((a, b) => b.admin - a.admin || a.disabled - b.disabled || (b.joined || 0) - (a.joined || 0));
  describeDefaults();
  displayGate(info.registration);
  drawUsers();
  $("add").disabled = $("registration").disabled = false;
}

const caps = Object.keys(quotas).filter(key => key !== "daily");
function showEditor(user, remove = false, policy = false) {
  editingDefaults = policy;
  const values = user || defaults;
  selected = user;
  deleting = remove;
  $("account").reset();
  $("title").textContent = policy ? "新用户默认权限" : user ? (remove ? "删除「" : "编辑「") + user.name + "」" : "添加用户";
  $("fields").hidden = $("fields").disabled = remove;
  $("warning").hidden = !remove;
  $("error").hidden = true;
  $("name-row").hidden = $("username").disabled = !!user || policy;
  $("defaults-help").hidden = !policy;
  $("password-row").hidden = $("password").disabled = policy;
  $("password-label").textContent = user ? "重置密码" : "登录密码";
  $("password").placeholder = user ? "留空保留原密码" : "至少 8 个字符";
  $("password").required = !user && !policy;
  $("reset-note").hidden = $("enabled-row").hidden = !user;
  $("daily").value = values.daily ?? "";
  for (const key of [...Object.keys(grants), "count_personal"]) $(key).checked = values[key];
  $("caps").open = policy;
  if (policy) $("fields").prepend(editor.querySelector(".rights"));
  else $("fields").append(editor.querySelector(".rights"));
  for (const key of caps) Object.assign($(key), { value: values[key] ?? "", min: 0, max: 100000000, placeholder:"不限" });
  $("enabled").checked = !user?.disabled;
  $("save").textContent = policy ? "保存默认权限" : remove ? "确认删除" : user ? "保存修改" : "添加用户";
  editor.showModal();
  const first = policy ? $("shared_text") : user ? $("daily") : $("username");
  (remove ? editor.querySelector("footer .close") : first).focus();
}

$("account").onsubmit = async (event) => {
  event.preventDefault();
  if ($("save").disabled) return;
  let path = directory;
  if (editingDefaults) path += "/defaults";
  else if (selected) path += "/" + selected.id + (deleting ? "/delete" : "");
  const data = {};
  if (!deleting) {
    if (!selected && !editingDefaults) data.name = $("username").value.trim();
    if (!editingDefaults && $("password").value) data.password = $("password").value;
    const values = {};
    if (!editingDefaults) values.disabled = !$("enabled").checked;
    for (const key of [...Object.keys(grants), "count_personal"]) values[key] = $(key).checked;
    for (const key of Object.keys(quotas)) values[key] = $(key).value === "" ? null : Number($(key).value);
    for (const [key, value] of Object.entries(values)) {
      if ((editingDefaults ? defaults : selected)?.[key] !== value) data[key] = value;
    }
    if (!Object.keys(data).length) return editor.close();
  }
  $("error").hidden = true;
  $("save").disabled = true;
  try {
    const result = await send(path, data);
    const name = selected?.name || result.name;
    editor.close();
    if (!selected && !editingDefaults) {
      $("search").value = "";
      $("filter").value = "all";
      chosen.clear();
      page = 1;
    }
    feedback(editingDefaults ? "默认权限已保存，已有用户的设置未变。" : (deleting ? "已删除" : selected ? "已更新" : "已添加") + "「" + name + "」。");
    await refresh().catch(() => feedback("操作已完成，列表未能更新，请刷新页面。", true));
  } catch (err) {
    $("error").textContent = err.message;
    $("error").hidden = false;
  } finally {
    $("save").disabled = false;
  }
};

editor.oncancel = (e) => { if ($("save").disabled) e.preventDefault(); };
editor.onclose = () => { $("password").value = ""; };
editor.querySelectorAll(".close").forEach((btn) => { btn.onclick = () => { if (!$("save").disabled) editor.close(); }; });
$("add").onclick = () => showEditor(null);
$("edit-defaults").onclick = () => showEditor(null, false, true);
$("registration").onchange = async (event) => {
  const toggle = event.target, enabled = toggle.checked;
  requestId++;
  toggle.disabled = true;
  try {
    const result = await send("/api/admin/registration", { enabled });
    displayGate(result.enabled);
    feedback("");
  } catch (err) {
    displayGate(!enabled);
    feedback(err.message, true);
  } finally {
    toggle.disabled = false;
  }
};
$("logout").onclick = async () => {
  try { await signOut(); } catch (err) { feedback(err.message, true); }
};

// 批量操作只提交明确修改的字段。跨页选择保留，切换筛选时清空选择。
const batch = $("batch");
const operations = {
  grant: ["批量授权", "共享接口由站点付费。只修改选定的资源，保留每个人的额度。", "确认授权变更"],
  quota: ["调整额度", "只调整指定的每日上限。分类额度填 0 表示不可用，视频同时受份数和秒数限制。", "确认调整"],
  enable: ["批量启用", "这些用户可以重新登录，原有权限和额度不变。", "确认启用"],
  disable: ["批量停用", "这些用户会立即退出，停用期间不能登录。作品、接口和额度设置都会保留。", "确认停用"],
  apply: ["应用默认权限", "将覆盖所选范围内的共享权限、每日额度、预算和个人接口计入方式。账号启用状态不变。", "确认应用"]
};
function openBatch(mode) {
  const fields = $("batch-fields"), save = $("batch-save");
  const [title, help, action] = operations[mode];
  $("batch-title").textContent = title;
  $("batch-help").textContent = help;
  save.textContent = action;
  $("batch-error").hidden = true;
  fields.disabled = false;
  fields.replaceChildren();
  const members = roster.filter(u => !u.admin);
  const scopes = { unassigned: members.filter(unassigned), all: members, selected: members.filter(u => chosen.has(u.id)) };
  const patch = {};
  let scope = mode === "apply" ? "unassigned" : "selected";
  let payload;
  function preview() {
    const users = scopes[scope];
    const expected = users.filter(u => Object.entries(patch).some(([k,v]) => u[k] !== v)).length;
    payload = {ids: users.map(u => u.id), changes: patch, expected};
    if (mode === "apply") payload.apply = scope;
    $("impact").textContent = "共 " + users.length + " 人，将修改 " + expected + " 人。";
    save.disabled = !expected || !!fields.querySelector("input:invalid");
  }
  function toggle(key, name) {
    const control = el("select", {name:key}, new Option("保持不变", ""), new Option("开启", "on"), new Option("关闭", "off"));
    control.onchange = () => {
      if (control.value) patch[key] = control.value === "on";
      else delete patch[key];
      preview();
    };
    fields.append(el("label", {}, name, control));
  }
  if (mode === "apply") {
    Object.assign(patch, defaults);
    const names = {unassigned:"仅未授权用户", all:"所有普通用户", selected:"已选择的用户"};
    for (const [key,label] of Object.entries(names)) {
      const radio = el("input", {type:"radio", name:"scope", value:key, checked:key === scope, disabled:key === "selected" && !chosen.size});
      radio.onchange = () => { scope = key; preview(); };
      fields.append(el("label", {className:"scope"}, radio, label, el("small", {}, scopes[key].length + " 人")));
    }
    const namesOn = Object.keys(grants).filter(k => defaults[k]).map(k => grants[k]);
    const limits = Object.entries(quotas).map(([k,name]) => name + " " + (defaults[k] ?? "不限"));
    fields.append(el("div", {className:"policy-preview"},
      el("strong", {}, namesOn.length ? "开放共享" + namesOn.join("、") : "关闭所有共享权限"),
      el("p", {}, limits.join(" · ")), el("p", {}, defaults.count_personal ? "个人接口计入额度" : "个人接口不计入额度")));
  } else if (mode === "grant") {
    for (const [key,name] of Object.entries(grants)) toggle(key, "共享" + name);
  } else if (mode === "quota") {
    for (const [key,name] of Object.entries(quotas)) {
      const choice = el("select", {ariaLabel:name, name:key}, new Option("保持不变", ""), new Option("设置为", "set"), new Option("不限", "clear"));
      const input = el("input", {type:"number", ariaLabel:name + "上限", min:key === "daily" ? 1 : 0, max:key === "daily" ? 100 : 100000000, required:true, disabled:true, hidden:true, placeholder:"填写数值"});
      const update = () => {
        if (choice.value === "clear") patch[key] = null;
        else if (choice.value === "set" && input.validity.valid) patch[key] = input.valueAsNumber;
        else delete patch[key];
        preview();
      };
      choice.onchange = () => {
        input.hidden = input.disabled = choice.value !== "set";
        if (!input.disabled) {
          input.focus();
          input.scrollIntoView({block:"nearest"});
        }
        update();
      };
      input.oninput = update;
      fields.append(el("div", {className:"limit-field"}, el("span", {}, name), choice, input));
    }
    toggle("count_personal", "个人接口计入额度");
    fields.append(el("small", {}, "设置预算后，同币种未填单价的接口会暂停调用。"));
  } else patch.disabled = mode === "disable";
  preview();
  let busy = false;
  batch.oncancel = e => { if (busy) e.preventDefault(); };
  for (const btn of batch.querySelectorAll(".close")) btn.onclick = () => { if (!busy) batch.close(); };
  $("batch-form").onsubmit = async event => {
    event.preventDefault();
    if (busy || save.disabled) return;
    busy = fields.disabled = save.disabled = true;
    $("batch-error").hidden = true;
    try {
      const result = await send(directory + "/batch", payload);
      batch.close();
      chosen.clear();
      showSelection();
      feedback(title + "完成，已更新 " + result.updated + " 位用户。");
      await refresh().catch(() => feedback("操作已完成，列表未能更新，请刷新页面。", true));
    } catch (error) {
      $("batch-error").textContent = error.message;
      $("batch-error").hidden = false;
    } finally {
      if (batch.open) busy = fields.disabled = save.disabled = false;
    }
  };
  batch.showModal();
  batch.querySelector(".batch-scroll").scrollTop = 0;
}
$("apply-defaults").onclick = () => openBatch("apply");
for (const btn of $("batch-actions").children) btn.onclick = () => openBatch(btn.dataset.mode);

async function init() {
  state = initialState() || await read("/api/state?summary=1");
  $("me").textContent = state.me.name;
  await refresh(state.directory);
  delete state.directory;
  // 从其他页面回来时更新刚注册的用户，保留正在填写的表单。
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !editor.open && !batch.open && !$("registration").disabled) {
      refresh().catch(() => feedback("暂时无法更新用户列表，请刷新页面。", true));
    }
  });
}

init().catch(() => feedback("用户列表加载失败，请刷新页面重试。", true));
