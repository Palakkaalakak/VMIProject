import { api } from "../api.js";
import { $, esc } from "../ui.js";

export async function render(root) {
  const result = await api.members();
  const workspaceOptions = ["admin", ...result.members.map((m) => m.username)]
    .map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join("");
  root.innerHTML = `<section class="card"><h3>Administration</h3>
    <p>Manage member access or open a workspace to review and edit its data.</p>
    <form id="admin-signup" class="inline">
      <label><input type="checkbox" name="enabled" ${result.signup_enabled ? "checked" : ""} ${result.signup_locked_locally ? "disabled" : ""}> Allow new account registration</label>
      <button type="submit" class="secondary" ${result.signup_locked_locally ? "disabled" : ""}>Save registration setting</button>
    </form>
    <p class="small muted">${result.signup_locked_locally ? "Registration is disabled by this server’s configuration." : "Turning this off closes registration on connected installations. Existing accounts can still sign in."}</p>
    <p id="admin-signup-status" role="status"></p>
    <div id="admin-members">${result.members.map(({ username, enabled }) => `<form class="inline admin-row" data-user="${esc(username)}">
      <strong>${esc(username)}</strong><span class="muted">${enabled == null ? "On GitHub" : enabled ? "Enabled" : "Disabled"}</span>
      <button type="button" class="secondary" data-action="open">Open workspace</button>
      <button type="button" class="secondary" data-action="toggle">${enabled === false ? "Enable" : "Disable"}</button>
      <input name="password" type="password" placeholder="New password" minlength="8" maxlength="128" autocomplete="new-password" required>
      <button class="secondary">Reset password</button></form>`).join("") || "<p>No member accounts yet.</p>"}</div>
    <button id="admin-home" class="secondary">Open administrator workspace</button>
    <p id="admin-status" role="status"></p></section>
    <section class="card"><h3>Copy workspace</h3>
      <p>Replace the destination’s portfolios, trades, plans and other workspace data. Its login and access settings stay the same. Copied paper automation remains configured as in the source.</p>
      <form id="admin-copy" class="grid">
        <label>Copy from <select name="source" required>${workspaceOptions}</select></label>
        <label>Replace <select name="destination" required><option value="">Choose destination</option>${workspaceOptions}</select></label>
        <label>Type destination username <input name="confirm_destination" maxlength="32" autocomplete="off" required></label>
        <label>Reason <input name="reason" maxlength="500" required></label>
        <button class="danger">Replace destination data</button>
      </form><p id="admin-copy-status" role="status"></p>
    </section>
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
  $("#admin-signup", root).onsubmit = async (event) => {
    event.preventDefault();
    const checkbox = event.currentTarget.elements.enabled, button = event.submitter;
    const feedback = $("#admin-signup-status", root);
    button.disabled = true;
    try {
      const { signup_enabled } = await api.setSignupEnabled(checkbox.checked);
      checkbox.checked = signup_enabled;
      feedback.textContent = signup_enabled ? "New registrations are open." : "Registration is closed. Existing accounts are unchanged.";
    } catch (error) { feedback.textContent = error.message; }
    finally { button.disabled = false; }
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
  $("#admin-copy", root).onsubmit = async (e) => {
    e.preventDefault();
    const form = e.currentTarget, button = e.submitter, result = $("#admin-copy-status", root);
    button.disabled = true;
    result.textContent = "Copying…";
    try {
      const { operation } = await api.copyWorkspace(Object.fromEntries(new FormData(form)));
      form.reset();
      result.textContent = `Workspace copied. Local recovery checkpoint: ${operation}. Reopen the workspace to see its new data.`;
    } catch (error) { result.textContent = error.message; }
    finally { button.disabled = false; }
  };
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
