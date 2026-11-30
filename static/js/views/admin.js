import { api } from "../api.js";
import { $, esc } from "../ui.js";

export async function render(root) {
  const result = await api.members();
  root.innerHTML = `<section class="card"><h3>Administration</h3>
    <p>Manage member access or open a workspace to review and edit its data.</p>
    <div id="admin-members">${result.members.map(({ username, enabled }) => `<form class="inline admin-row" data-user="${esc(username)}">
      <strong>${esc(username)}</strong><span class="muted">${enabled == null ? "On GitHub" : enabled ? "Enabled" : "Disabled"}</span>
      <button type="button" class="secondary" data-action="open">Open workspace</button>
      <button type="button" class="secondary" data-action="toggle">${enabled === false ? "Enable" : "Disable"}</button>
      <input name="password" type="password" placeholder="New password" minlength="8" maxlength="128" autocomplete="new-password" required>
      <button class="secondary">Reset password</button></form>`).join("") || "<p>No member accounts yet.</p>"}</div>
    <button id="admin-home" class="secondary">Open administrator workspace</button>
    <p id="admin-status" role="status"></p></section>
    <section class="card"><h3>GitHub backup &amp; shared fundamentals</h3>
      <p id="admin-sync-status" role="status"></p>
      <button id="admin-sync" class="secondary" ${result.backup_enabled ? "" : "disabled"}>Sync now</button>
    </section>`;
  const status = $("#admin-status", root);
  const switchWorkspace = async (name) => {
    await api.openWorkspace(name);
    history.replaceState(null, "", "#/portfolios");
    location.reload();
  };
  const run = async (button, action) => {
    button.disabled = true;
    status.textContent = "";
    try { await action(); } catch (e) { status.textContent = e.message; } finally { button.disabled = false; }
  };
  for (const form of root.querySelectorAll("[data-user]")) {
    const name = form.dataset.user;
    const member = result.members.find((row) => row.username === name);
    $("[data-action=open]", form).onclick = (e) => run(e.currentTarget, () => switchWorkspace(name));
    $("[data-action=toggle]", form).onclick = (e) => run(e.currentTarget, async () => {
      await api.updateMember(name, { enabled: member.enabled === false });
      await render(root);
    });
    form.onsubmit = (e) => {
      e.preventDefault();
      run(e.submitter, async () => {
        await api.updateMember(name, { password: form.elements.password.value });
        form.reset();
        status.textContent = `Password reset for ${name}; existing sessions were signed out.`;
      });
    };
  }
  $("#admin-home", root).onclick = (e) => run(e.currentTarget, () => switchWorkspace("admin"));
  const syncStatus = $("#admin-sync-status", root);
  const showSync = (data) => {
    syncStatus.textContent = !data.backup_enabled ? "Not configured. Data is only being saved on this machine."
      : data.sync_error || (data.last_sync ? `Last synced: ${new Date(data.last_sync * 1000).toLocaleString()}` : "Waiting for the first successful sync.");
  };
  showSync(result);
  $("#admin-sync", root).onclick = (e) => run(e.currentTarget, async () => {
    syncStatus.textContent = "Syncing…";
    showSync(await api.syncAccounts());
  });
}
