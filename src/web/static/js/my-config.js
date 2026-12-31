"use strict";

let loading = false, ticket = 0;
const directory = modelDirectory({
  data: () => state.models, rows, refresh, invalidate() { ticket++; loading = false; }
});
const { report, run } = directory;

function rows() {
  // 旧版 personal 和共享视频也通过这里显示，始终保留接口返回的名称、模型和版本。
  const models = (state.models?.models || []).map((m) =>
    m.shared ? { ...m, name: (m.name || "").replace(/^共享 · /, "") } : m);
  const ids = new Set(models.map((m) => m.id));
  for (const c of channelList()) {
    if (!ids.has(c.id)) models.push({ ...c, category: "video", shared: !personalEngine(c.id),
      protocol: c.kind, name: c.name || c.model || "视频接口" });
  }
  // 共享名称由服务端单独提供，模型别名本身也可能包含「·」。
  return models.map((m) => {
    const prefix = m.supplier_name && m.supplier_name + " · ";
    return m.shared && prefix && m.name.startsWith(prefix) ? { ...m, name: m.name.slice(prefix.length) } : m;
  });
}

function draw() {
  const personal = state.access.personal;
  markAdmin();
  $("me").textContent = state.me.name;
  showToday($("today"));
  $("change-password").hidden = state.me.admin;
  $("account-note").textContent = state.me.admin ? "管理员的密码在服务器的 config.json 里修改。" :
    "忘记密码请联系管理员重置，重置会清除你保存的个人接口。";
  $("personal-directory").hidden = !personal;
  $("banner").hidden = !personal;
  directory.draw();
  const permissions = personal ? "" : "管理员已关闭个人配置，仅可使用授权的共享模型。";
  const available = state.shared_channels;
  const status = !available.configured ? "管理员尚未配置共享视频接口。" : !available.enabled ? "共享视频接口暂未启用。" :
    !state.access.shared ? "共享视频接口未授权。" : "";
  const hasShared = $("shared-list").childElementCount > 0;
  $("shared-directory").hidden = personal && !hasShared;
  $("access-note").textContent = permissions + (hasShared ? status : "暂无可用的共享模型，请联系管理员授权。");
  $("notice").textContent = !channelList().length ?
    (personal ? "添加视频模型后即可生成视频。" : "暂无视频模型，请联系管理员授权。") :
    !validEngine(defaultEngine()) ? "请选择默认视频模型。" : "切换后自动保存，下次创作时生效。";
}

async function refresh(force = false) {
  if (!force && (directory.busy || loading || document.hidden)) return;
  const seq = ++ticket;
  loading = true;
  try {
    let live = initialState();
    if (!live) {
      const reply = await fetch("/api/my-config/state", { signal: AbortSignal.timeout(15000), cache: "no-store" });
      if (reply.status === 401) return location.replace("/login");
      if (!reply.ok) throw new Error("暂时无法刷新配置，请稍后重试。");
      live = await reply.json();
    }
    if (seq !== ticket || (!force && directory.busy)) return;
    if (state && state.me.name !== live.me.name) return location.reload();
    if (!live.access.personal) {
      $("supplier-dialog").close();
      $("model-dialog").close();
    }
    const signature = (s) => JSON.stringify([s.access,s.today,s.channels,s.models,s.shared_channels,s.default_channel,s.needs_choice]);
    if (force || !state || signature(live) !== signature(state)) {
      state = live;
      draw();
    }
  } finally { if (seq === ticket) loading = false; }
}

$("logout").onclick = () => run(signOut);
$("change-password").onclick = () => {
  $("password-form").reset();
  report("password-error");
  $("password-dialog").showModal();
};
$("password-dialog").onclose = () => $("password-form").reset();
$("password-form").onsubmit = (e) => {
  e.preventDefault();
  const old = $("password-old").value, next = $("password-new").value;
  if (next !== $("password-again").value) return report("password-error", "两次输入的新密码不一样。");
  run(async () => {
    await send("/api/account/password", { old, new: next });
    $("password-dialog").close();
    await refresh(true);
    $("account-note").textContent = "密码已修改，其他设备需要重新登录。";
  }, "password");
};
const syncAccess = () => refresh().catch(() => {});
document.addEventListener("visibilitychange", syncAccess);
setInterval(syncAccess, 12000);
refresh(true).catch((e) => report("problem", e.message));
