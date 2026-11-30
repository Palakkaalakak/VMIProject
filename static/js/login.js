import { api } from "./api.js";
import { $ } from "./ui.js";

export function loginForm(root, onLogin, initialError = "") {
  root.innerHTML = `<section class="card login-card"><h2>Sign in to VMI</h2>
    <p class="muted">Your portfolios, watchlists and scans stay in your workspace.</p>
    <form id="login-form">
      <label>Username <input name="username" maxlength="32" autocomplete="username" required></label>
      <label>Password <input type="password" name="password" maxlength="128" autocomplete="current-password" required></label>
      <label id="login-second" hidden>Second admin password <input type="password" name="second" maxlength="128" autocomplete="off"></label>
      <div class="inline"><button type="submit" class="primary">Sign in</button>
        <button type="submit" class="secondary" value="register">Create account</button></div>
      <p id="login-status" role="status"></p>
    </form></section>`;
  const form = $("#login-form", root), status = $("#login-status", root), fields = form.elements;
  const [signIn, register] = form.querySelectorAll("button");
  let challenge, primed = false, busy = false;
  try { fields.username.value = localStorage.getItem("vmi.username") || ""; } catch { /* storage is optional */ }
  status.textContent = initialError;
  (fields.username.value ? fields.password : fields.username).focus();
  form.addEventListener("input", (event) => {
    if (event.target === fields.second) return;
    challenge = undefined; primed = false;
    fields.second.value = "";
    fields.second.required = false;
    fields.password.required = true;
    $("#login-second", root).hidden = true;
  });
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (busy) return;
    const username = fields.username.value.trim().toLowerCase(), password = fields.password.value;
    if (username === "admin" && event.submitter !== register && !primed) {
      status.textContent = "Press Enter again to unlock the second admin password field.";
      primed = true;
      fields.password.focus();
      return;
    }
    busy = signIn.disabled = register.disabled = true;
    status.textContent = "Working…";
    try {
      if (username === "admin" && event.submitter !== register && !challenge) {
        ({ challenge } = await api.adminChallenge(password));
        fields.password.value = "";
        fields.password.required = false;
        $("#login-second", root).hidden = false;
        fields.second.required = true;
        fields.second.focus();
        status.textContent = "Enter the second password to finish signing in.";
        return;
      }
      const account = challenge ? await api.adminLogin(challenge, fields.second.value)
        : await (event.submitter === register ? api.register : api.login)(username, password);
      try { localStorage.setItem("vmi.username", account.username); } catch { /* storage is optional */ }
      fields.password.value = fields.second.value = "";
      await onLogin(account);
    } catch (error) {
      status.textContent = error.message;
      if (challenge) {
        challenge = undefined; primed = false;
        fields.second.required = false;
        fields.second.value = "";
        $("#login-second", root).hidden = true;
        fields.password.required = true;
        fields.password.focus();
      }
    } finally { busy = signIn.disabled = register.disabled = false; }
  };
}
