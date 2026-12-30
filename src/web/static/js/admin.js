"use strict";
// 管理页：概况、共享供应商、接口权限、大家的任务。
let timer = 0, misses = 0, shared = null, directoryAt = -Infinity, members = null, membersAt = -Infinity;
let show = "all", owner = "", page = 1, tasks = null, tasksTicket = 0;
let directoryTicket = 0;
const directory = modelDirectory({
  site: true, data: () => shared, refresh: loadDirectory,
  invalidate() { directoryTicket++; }
});

function say(text) {        // 哪里出错都显示在最上面这一处
  const node = $("problem");
  node.textContent = text || "";
  node.hidden = !text;
  if (text) node.scrollIntoView({ block: "nearest" });
}

async function read(url) {
  const reply = await fetch(url, { signal: AbortSignal.timeout(15000) });
  if (reply.status === 401) location.replace("/login");
  if (reply.status === 403) location.replace("/");
  if (!reply.ok) throw new Error("没读到内容，请稍后再试。");
  return reply.json();
}

async function loadTasks() {
  const ticket = ++tasksTicket;
  const data = await read("/api/admin/jobs?" + new URLSearchParams({ page, show, owner }));
  if (ticket !== tasksTicket) return;
  tasks = data;
  page = data.page;
}

function reloadTasks() {
  loadTasks().then(() => { drawStats(); drawJobs(); }).catch(() => say("任务列表没读到，请稍后再试。"));
}

async function poll() {
  clearTimeout(timer);
  try {
    const first = initialState();
    state = first || await read("/api/state?summary=1");
    stateAt = performance.now();
    if (first) {
      shared = first.admin_directory;
      members = first.directory.users.filter((u) => !u.admin);
      tasks = first.tasks;
      directoryAt = membersAt = stateAt;
      directory.draw();
    } else {
      await loadTasks();
      if (!directory.busy && (!shared || performance.now() - directoryAt > 20000)) { await loadDirectory(); directoryAt = performance.now(); }
      if (performance.now() - membersAt > 15000) { members = (await read("/api/admin/users")).users.filter((u) => !u.admin); membersAt = performance.now(); }
    }
    misses = 0;
  } catch { misses++; }
  render();
  clearTimeout(timer);
  timer = setTimeout(poll, document.hidden ? 30000 : tasks?.running || misses ? 3000 : 10000);
}

function render() {
  const personal = state?.access.personal_enabled;
  const note = misses > 1 ? "连不上服务，正在重试。" : state && shared && !shared.models.some((c) => c.enabled && c.category === "video") ?
    (personal ? "尚未启用共享视频接口，用户可使用个人接口。" : "请添加共享视频接口并授权，或允许用户自配接口。") : "";
  $("offline").hidden = !note;
  $("offline").textContent = note;
  if (!state) return;
  if (!state.me.admin) return location.replace("/");
  $("me").textContent = state.me.name;
  const toggle = $("allow-personal");
  if (!toggle.dataset.saving) {
    toggle.checked = personal;
    toggle.disabled = false;
  }
  $("personal-note").textContent = personal ? "普通用户可在「我的配置」填写自己的地址和密钥，费用由个人承担。" :
    "普通用户只能使用已授权的共享接口。已保存的个人配置会保留。";
  drawStats();
  drawMembers();
  drawJobs();
}

function repaint(box, facts, make) {      // 内容没变就不动；正等着点第二下确认时也不动
  const key = JSON.stringify(facts);
  if (box.dataset.key === key || box.querySelector(".armed")) return;
  const all = [...box.querySelectorAll("button, a, input")], at = all.indexOf(document.activeElement);
  box.dataset.key = key;
  box.replaceChildren(...make());
  if (at >= 0) box.querySelectorAll("button, a, input")[at]?.focus({ preventScroll: true });
}

function press(text, action, ask) {
  const node = el("button", { type: "button", className: "quiet", textContent: text });
  node.addEventListener("click", async () => {
    if (ask && !sure(node, ask)) return;
    say("");
    node.disabled = true;
    try { await action(node); } catch (e) { say(e.message); }
    node.disabled = false;
  });
  return node;
}

// ---------- 概况 ----------

function drawStats() {
  if (!tasks) return;
  const on = (shared?.models || []).filter((c) => c.enabled).length, online = (members || []).filter((f) => !f.disabled && Date.now() / 1000 - (f.seen || 0) < 75).length;
  const rows = [["正在做", tasks.running, ""], ["今天做好", tasks.today.done, `共提交 ${tasks.today.total} 条`],
    ["今天没做成", tasks.today.failed, ""], ["已启用模型", on, `共 ${shared?.models.length || 0} 个`], ["用户在线", online, `共 ${(members || []).length} 人`]];
  repaint($("stats"), rows, () => rows.map(([name, value, more]) => el("div", {}, el("dt", { textContent: name }), el("dd", {}, String(value), el("small", { textContent: more })))));
}

// ---------- 用户 ----------

function drawMembers() {
  if (!members) return;
  const now = Date.now() / 1000, rows = [...members].sort((a, b) => a.disabled - b.disabled || (b.seen || 0) - (a.seen || 0)).slice(0, 6)
    .map((f) => ({ name: f.name, off: f.disabled, on: !f.disabled && now - (f.seen || 0) < 75, note: f.disabled ? "已停用" : f.daily == null ? `今天用了 ${f.today} 份` : `今天用了 ${f.today}/${f.daily} 份` }));
  repaint($("member-list"), [rows, members.length], () => (rows.length ? [
    el("ul", {}, ...rows.map((f) => el("li", { className: f.off ? "off" : f.on ? "on" : "" }, el("b", { textContent: f.name }), el("span", { textContent: f.on ? `在线，${f.note}` : f.note })))),
    ...(members.length > rows.length ? [el("p", { className: "fact", textContent: `还有 ${members.length - rows.length} 人` })] : []),
  ] : [el("p", { className: "fact", textContent: "暂无普通用户，可在用户管理中添加。" })]));
}

// ---------- 任务 ----------

const STATUS = { running: "正在做", done: "做好了", failed: "没做成", cancelled: "已取消" };
const FILTERS = [["all", "全部"], ["active", "进行中"], ["done", "做好了"], ["failed", "没做成"]];
const PHASES = { preparing: "正在提交", waiting: "服务商正忙，排队中", drawing: "先画首帧", remote: "服务商生成中", fetching: "正在取回成片" };

function progress(j) {
  if (j.stopping) return "正在取消";
  const rest = j.remaining_s ? `，预计还要 ${span(left(j.remaining_s))}` : "";
  return `${PHASES[j.phase] || "正在做"}${j.step ? ` ${j.step}%` : ""}${rest}`;
}

function taskRow(j) {
  const doing = j.status === "running";
  const how = el("div", { className: "how" }, el("span", { className: `pill ${j.status}`, textContent: STATUS[j.status] || j.status }));
  if (doing) {
    how.append(el("small", { className: "live", textContent: progress(j), title: progress(j) }), el("div", { className: "ruler" }));
    how.lastChild.style.setProperty("--done", j.step || 0);
  }
  if (j.status === "failed" && j.error) how.append(el("p", { className: "why", textContent: j.error, title: j.error }));
  if (j.status === "done") how.append(el("small", { textContent: [j.took_s && `用了 ${span(j.took_s, true)}`, j.silent && "没有声音"].filter(Boolean).join("，") }));
  const shot = el(j.video ? "a" : "div", { className: "shot" }, el("img", { src: media(j, "frame"), alt: "", loading: "lazy" }));
  if (j.video) Object.assign(shot, { href: media(j, "video"), target: "_blank", rel: "noopener", ariaLabel: "看这条" });
  const acts = el("div", { className: "acts" });
  if (j.video) acts.append(el("a", { className: "quiet", href: `${media(j, "video")}?download=1`, textContent: "下载" }));
  if (doing && j.sent) how.append(el("small", { textContent: "已经发给服务商，不能取消" }));
  else if (doing && !j.stopping) acts.append(press("取消", async () => { await send(`/api/jobs/${j.id}/cancel`); await poll(); }, "确定取消？"));
  if (j.refetch) acts.append(press("重新取片", async () => { await send(`/api/jobs/${j.id}/refetch`); await poll(); }));
  if (!doing) acts.append(press("删除", async () => { await send(`/api/jobs/${j.id}/delete`); await poll(); }, "确定删除？"));
  return el("article", {}, shot,
    el("div", {}, el("p", { className: "words", textContent: brief(j.prompt) || "（没有写要求）", title: j.prompt })),
    how, el("div", {}, el("strong", { textContent: j.owner }), el("small", { textContent: day(j.created * 1000) })),
    el("div", {}, el("span", { className: "sub", textContent: j.channel_name || "历史任务" }), el("small", { textContent: `${j.seconds} 秒，${j.out_label || j.tier_label}` })), acts);
}

function drawJobs() {
  if (!tasks) return;
  const rows = tasks.jobs;
  const filter = $("job-filter");
  if (!filter.querySelector("label")) {
    filter.append(...FILTERS.map(([id, name]) => {
      const radio = el("input", { type: "radio", name: "show", value: id, checked: id === show });
      radio.addEventListener("change", () => { show = id; page = 1; reloadTasks(); });
      return el("label", {}, radio, el("span", {}, name, el("b")));
    }));
  }
  filter.querySelectorAll("b").forEach((node, i) => { node.textContent = tasks.counts[FILTERS[i][0]]; });
  const pick = $("job-owner");
  if (pick !== document.activeElement) repaint(pick, tasks.owners, () => [el("option", { value: "", textContent: "所有人" }), ...tasks.owners.map((o) => el("option", { value: o, textContent: o }))]);
  pick.value = owner;
  const facts = rows.map((j) => [j.id, j.status, j.stopping, j.step, j.phase, j.error, j.sent, j.video, j.refetch, !!j.remaining_s]);
  const any = tasks.counts.all || owner;
  repaint($("jobs"), [show, owner, tasks.page, facts], () => (rows.length ? [
    el("div", { className: "head" }, ...["画面", "要求", "进展", "谁做的", "怎么做的", ""].map((t) => el("span", { textContent: t }))), ...rows.map(taskRow),
  ] : [el("div", { className: "empty" }, el("strong", { textContent: any ? "没有符合的任务" : "还没有任务" }), any ? "换一个筛选看看。" : "有人提交以后会出现在这里，能看进展、取消和下载。")]));
  const live = rows.filter(active);
  $("jobs").querySelectorAll(".live").forEach((node, i) => { if (live[i]) node.textContent = progress(live[i]); });
  $("task-pages").hidden = tasks.pages < 2;
  $("task-page").textContent = `${tasks.page} / ${tasks.pages}`;
  $("task-prev").disabled = tasks.page <= 1;
  $("task-next").disabled = tasks.page >= tasks.pages;
}

$("job-owner").addEventListener("change", (e) => { owner = e.target.value; page = 1; reloadTasks(); });
$("task-prev").addEventListener("click", () => { page = tasks.page - 1; reloadTasks(); });
$("task-next").addEventListener("click", () => { page = tasks.page + 1; reloadTasks(); });

async function loadDirectory() {
  const ticket = ++directoryTicket;
  const next = await read("/api/admin/directory");
  if (ticket !== directoryTicket) return;
  if (JSON.stringify(next) !== JSON.stringify(shared)) {
    shared = next;
    directory.draw();
  }
  render();
}

// ---------- 其他 ----------

{
  const id = "allow-personal", key = "allow_personal";
  $(id).addEventListener("change", async (event) => {
    const toggle = event.target;
    toggle.dataset.saving = "true";
    toggle.disabled = true;
    say("");
    try {
      const updated = await send("/api/admin/settings", { [key]: toggle.checked });
      state.access.personal_enabled = updated.allow_personal;
    } catch (err) {
      say(err.message);
    } finally {
      delete toggle.dataset.saving;
      render();
      await poll();
    }
  });
}
$("logout").addEventListener("click", async () => {
  try { await signOut(); } catch (e) { say(e.message); }
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
poll();
