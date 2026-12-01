import { api } from "./api.js";
import { $ } from "./ui.js";

export function loginForm(root, onLogin, initialError = "", { signup_enabled = true, onSetup } = {}) {
  root.innerHTML = `<section class="card login-card"><h2>Sign in to VMI</h2>
    <p class="muted">Your portfolios, watchlists and scans stay in your workspace.</p>
    <form id="login-form">
      <label>Username <input name="username" maxlength="32" autocomplete="username" required></label>
      <label>Password <input type="password" name="password" maxlength="128" autocomplete="current-password" required></label>
      <label id="login-second" hidden>Second admin password <input type="password" name="second" maxlength="128" autocomplete="off"></label>
      <div class="inline"><button type="submit" class="primary">Sign in</button>
        <button type="submit" class="secondary" value="register">Create account</button></div>
      <p id="login-status" role="status"></p>
    </form>
    ${onSetup ? '<button id="login-connect" type="button" class="secondary small">Reconnect GitHub</button>' : ""}</section>`;
  const form = $("#login-form", root), status = $("#login-status", root), fields = form.elements;
  const [signIn, register] = form.querySelectorAll("button");
  register.hidden = !signup_enabled;
  if (onSetup) $("#login-connect", root).onclick = onSetup;
  let challenge, enterTimer, busy = false;
  try { fields.username.value = localStorage.getItem("vmi.username") || ""; } catch { /* storage is optional */ }
  status.textContent = initialError;
  (fields.username.value ? fields.password : fields.username).focus();
  const clearEnter = () => { clearTimeout(enterTimer); enterTimer = undefined; };
  const secondField = (show) => {
    $("#login-second", root).hidden = !show;
    fields.second.required = show;
    fields.password.required = !show;
    fields.username.readOnly = fields.password.readOnly = show;
    register.disabled = show || busy;
    if (!show) fields.second.value = "";
  };
  form.addEventListener("input", clearEnter);
  form.addEventListener("keydown", (event) => {
    if (challenge || event.isComposing || event.key !== "Enter" ||
        ![fields.password, fields.username].includes(event.target)) return;
    event.preventDefault();
    if (event.repeat || busy) return;
    if (enterTimer !== undefined) {
      clearEnter();
      if (fields.password.reportValidity()) submit("challenge");
    } else {
      // Give the second distinct keypress a chance to arrive before normal form submission.
      enterTimer = setTimeout(() => {
        clearEnter();
        if (form.isConnected) form.requestSubmit(signIn);
      }, 500);
    }
  });
  form.onsubmit = (event) => {
    event.preventDefault();
    clearEnter();
    submit(event.submitter === register ? "register" : challenge ? "verify" : "login");
  };
  async function submit(action) {
    if (busy) return;
    const username = fields.username.value.trim().toLowerCase(), password = fields.password.value;
    busy = signIn.disabled = register.disabled = true;
    status.textContent = "Working…";
    try {
      if (action === "challenge") {
        ({ challenge } = await api.adminChallenge(username || "admin", password));
        fields.username.value = username || "admin";
        fields.password.value = "";
        secondField(true);
        fields.second.focus();
        status.textContent = "Enter the second password to finish signing in.";
        return;
      }
      const account = action === "verify" ? await api.adminLogin(challenge, fields.second.value)
        : await (action === "register" ? api.register : api.login)(username, password);
      rememberUsername(account.workspace);
      fields.password.value = fields.second.value = "";
      await onLogin(account);
    } catch (error) {
      status.textContent = error.message;
      if (challenge) {
        challenge = undefined;
        secondField(false);
        fields.password.focus();
      }
    } finally {
      busy = signIn.disabled = false;
      register.disabled = Boolean(challenge);
    }
  }
}

function newRecoveryKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...bytes)).replaceAll("+", "-").replaceAll("/", "_");
}

export function setupForm(root, options, { onConnected, onLogin, onCancel }) {
  root.innerHTML = `<section class="card login-card"><h2>Connect VMI to your team</h2>
    <p class="muted">A one-time connection on this computer. Normal sign-in only needs a VMI username and password.</p>
    <p>In <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener noreferrer">GitHub token settings</a>, create a fine-grained access token for <strong>Palakkaalakak/VMIProject</strong> with <strong>Contents: Read and write</strong>.</p>
    <p id="vmi-token-hint" class="small muted">Paste the full token starting with <code>github_pat_</code>, without quotes or a <code>Bearer</code> prefix.</p>
    <form id="vmi-connect">
      <label>GitHub token <input name="token" type="password" autocomplete="off" aria-describedby="vmi-token-hint" required></label>
      <button class="primary" type="submit">Check repository</button>
    </form><div id="vmi-setup-next"></div>
    <p id="vmi-setup-status" role="status"></p>
    ${onCancel ? '<button id="vmi-setup-cancel" class="secondary">Back to sign-in</button>' : ""}</section>`;
  const check = $("#vmi-connect", root), next = $("#vmi-setup-next", root), status = $("#vmi-setup-status", root);
  const cancel = $("#vmi-setup-cancel", root);
  if (cancel) cancel.onclick = onCancel;
  const act = async (button, work) => {
    button.disabled = true;
    status.textContent = "Working…";
    try { await work(); }
    catch (e) { status.textContent = e.message; }
    finally { button.disabled = false; }
  };
  check.onsubmit = (e) => {
    e.preventDefault();
    next.replaceChildren();
    const token = check.elements.token.value.trim();
    act(e.submitter, async () => {
      const { admin_exists } = await api.checkSetup(token);
      if (!root.contains(check)) return;
      status.textContent = "";
      if (!admin_exists && options.connected) {
        status.textContent = "The shared administrator record is missing. Restore it in GitHub before reconnecting.";
        return;
      }
      next.innerHTML = admin_exists ? `<form><h3>Connect to existing accounts</h3>
        <label>Team recovery key <input name="key" type="password" autocomplete="off" required></label>
        <button class="primary">Connect this installation</button></form>` : `<form><h3>Set up the first administrator</h3>
        <p>These two passwords will apply to the <strong>admin</strong> account on every installation.</p>
        <label>First admin password <input name="first" type="password" autocomplete="new-password" minlength="8" maxlength="128" required></label>
        <label>Second admin password <input name="second" type="password" autocomplete="new-password" minlength="8" maxlength="128" required></label>
        <label>Team recovery key <input name="key" readonly></label>
        <p class="small muted">Save this key privately before continuing. A new installation needs it once, in addition to its GitHub token. It is not a sign-in password.</p>
        <label class="login-check"><input type="checkbox" name="saved" required> I saved the recovery key.</label>
        ${options.has_legacy_workspace ? '<label class="login-check"><input type="checkbox" name="legacy"> Copy my existing local portfolios and watchlists into the admin workspace</label>' : ""}
        <button class="primary">Create administrator and sign in</button></form>`;
      const form = $("form", next), fields = form.elements;
      if (!admin_exists) fields.key.value = newRecoveryKey();
      form.onsubmit = (event) => {
        event.preventDefault();
        act(event.submitter, async () => {
          const recovery_key = fields.key.value.trim();
          if (admin_exists) {
            await api.joinSetup({ token, recovery_key });
            onConnected();
          } else {
            const user = await api.enrollAdmin({ token, recovery_key, password: fields.first.value,
              second_password: fields.second.value, import_legacy: fields.legacy?.checked || false });
            rememberUsername(user.username);
            await onLogin(user);
          }
        });
      };
      $(admin_exists ? "[name=key]" : "[name=first]", form).focus();
    });
  };
  check.elements.token.addEventListener("input", () => next.replaceChildren());
}

function rememberUsername(username) {
  try { localStorage.setItem("vmi.username", username); } catch { /* storage is optional */ }
}
