// Shared workspace assistant for the standalone tab and portfolio history.
import { api } from "../api.js";
import { $, answerMarkdown } from "../ui.js";

const drafts = new Map();
globalThis.window?.addEventListener("vmi:session-expired", () => drafts.clear());
let view;
export function render(root) {
  root.innerHTML = '<section class="card" id="assistant-panel"></section>';
  view = mountAssistant($("#assistant-panel", root));
}
export function destroy() { view?.destroy(); view = undefined; }

export function mountAssistant(root, { portfolioId, context, suggestions = () => [
  "Run the VMI analysis for Microsoft and Alphabet. Compare valuation and the weakest checks.",
  "Run a valuation what-if for AAPL with 8% growth and a 10% discount rate, without saving assumptions.",
  "Find the portfolios in my workspace and compare their concentration.",
  "Run the flexible cash-secured put scanner for AAPL and explain the filters and results.",
]} = {}) {
  const scope = JSON.stringify([document.body.dataset.user, document.body.dataset.workspace, portfolioId]);
  const state = drafts.get(scope) || { turns: [], saved: null, pending: null, dirty: false, message: "" };
  drafts.set(scope, state);
  root.innerHTML = `<h3>${portfolioId ? "Ask local AI about this portfolio" : "VMI AI Assistant"}</h3>
    <p class="small muted">Run company analyses, compare stocks, test valuations, screen options and review your workspace using the VMI course. No orders are placed or settings changed.</p>
    <div class="inline ph-tools">
      <button type="button" class="secondary" data-new>New chat</button>
      <button type="button" class="secondary" data-save>Save to GitHub</button>
      <button type="button" class="secondary" data-copy hidden>Save as copy</button>
      <label>Saved chats <select data-library><option value="">Choose a chat</option></select></label>
      <button type="button" class="secondary" data-open>Open</button>
      <button type="button" class="secondary" data-refresh>Refresh list</button>
      <button type="button" class="secondary" data-remove hidden>Remove saved chat</button>
    </div>
    <p class="small muted">Only saved chats sync. GitHub stores encrypted copies; removed chats may remain encrypted in Git history.</p>
    <p data-save-status class="small" aria-live="polite"></p>
    <div id="ph-conversation" role="log" aria-label="AI conversation"></div>
    <div id="ph-suggestions" class="inline" aria-label="Suggested questions"></div>
    <form id="ph-ai">
      <div class="inline"><label class="grow">Question <textarea name="question" rows="3" required placeholder="What would you like the AI to look into?"></textarea></label>
      <button class="secondary" data-ask>Ask</button><a href="#/ai-settings" class="small">AI Settings</a></div>
      <div class="ph-ai-options">
        <label><input type="checkbox" name="app_data" checked> Use app data &amp; tools</label>
        <label><input type="checkbox" name="start_scans"> Allow one background stock scan</label>
        <label><input type="checkbox" name="web_research"> Web research</label>
        <label><input type="checkbox" name="deep_research"> Deep analysis</label>
      </div>
      <p data-public class="small muted" hidden>Search providers receive model-written queries. The model is instructed to keep private details out of searches. Leave this off for no public web searches.</p>
    </form>
    <p data-reply-status class="small" aria-live="polite" style="white-space:pre-line"></p>`;
  const el = (key) => $(`[data-${key}]`, root);
  const form = $("form", root), input = form.elements.question, chatLog = $("#ph-conversation", root);
  const choose = el("library");
  let alive = true, listBusy = false, library = [];
  function suggest() {
    const prompts = state.turns.length ? ["Show the app inputs and evidence behind that.", "What changes under a more conservative assumption?"] : suggestions();
    $("#ph-suggestions", root).replaceChildren(...prompts.map((prompt) => {
      const button = document.createElement("button");
      button.type = "button"; button.className = "secondary small"; button.textContent = prompt;
      button.onclick = () => { input.value = prompt; input.focus(); };
      return button;
    }));
  }
  const chatMessage = (label, text, reply) => {
    const panel = document.createElement("article");
    panel.className = "ph-chat-message";
    const title = document.createElement("strong"); title.textContent = label; panel.append(title);
    const body = document.createElement("div");
    body.className = reply ? "ph-answer ph-chat-response" : "ph-answer";
    if (reply) body.innerHTML = answerMarkdown(text);
    else body.textContent = text;
    panel.append(body);
    if (reply?.research || reply?.lookups) {
      const sources = document.createElement("details"), title = document.createElement("summary"), content = document.createElement("p");
      title.textContent = "Sources and app lookups"; content.className = "ph-answer small";
      const research = reply.research?.map(({ query, url, excerpts }) => `${url ? `Source read: ${url}` : `Public search: ${query}`}\n${excerpts}`);
      const lookups = reply.lookups?.map(({ section, status, ...args }) =>
        `${section} (${status})${Object.keys(args).length ? ` · ${JSON.stringify(args)}` : ""}`);
      content.textContent = [research && (research.join("\n\n") || "No public searches used."),
        lookups && `App lookups:\n${lookups.join("\n") || "None used."}`].filter(Boolean).join("\n\n");
      sources.append(title, content); panel.append(sources);
    }
    return panel;
  };

  function renderChat() {
    if (!alive) return;
    const busy = state.working || Boolean(state.pending);
    const turns = state.turns.flatMap((turn) => [chatMessage("You", turn.question), chatMessage(`Local AI${turn.model ? ` · ${turn.model}` : ""}`, turn.answer, turn)]);
    if (state.pending) turns.push(chatMessage("You", state.pending.question));
    chatLog.replaceChildren(...turns);
    for (const key of ["new", "save", "copy", "open", "remove", "ask"]) el(key).disabled = busy;
    el("save").disabled ||= !state.turns.length || !state.dirty;
    el("copy").hidden = !state.saved || !state.dirty;
    el("open").disabled ||= !choose.value;
    el("remove").hidden = !state.saved;
    el("ask").textContent = state.turns.length ? "Send follow-up" : "Ask";
    el("reply-status").textContent = state.pending ? state.pending.progress || "Sending your question…" : state.message;
    suggest();
  }
  function updateLibrary() {
    const selected = choose.value || state.saved?.id;
    const rows = portfolioId ? library.filter((chat) => chat.portfolio_id === portfolioId) : library;
    choose.replaceChildren(new Option("Choose a chat", ""), ...rows.map((chat) =>
      new Option(`${chat.portfolio_id && !portfolioId ? `Portfolio ${chat.portfolio_id} · ` : ""}${chat.title}`, chat.id)));
    choose.value = rows.some((chat) => chat.id === selected) ? selected : "";
  }
  async function refresh() {
    if (listBusy) return;
    listBusy = true; el("refresh").disabled = true;
    try { library = await api.aiChats(); if (alive) updateLibrary(); }
    catch (error) { if (alive) el("save-status").textContent = `Could not fetch saved chats: ${error.message}`; }
    finally { listBusy = false; if (alive) { el("refresh").disabled = false; renderChat(); } }
  }
  function setChat(chat) {
    state.turns = chat?.turns || []; state.saved = chat || null;
    state.dirty = false; state.message = ""; input.value = "";
  }
  async function operation(fn) {
    if (state.working || state.pending) return;
    state.working = true; renderChat();
    try { el("save-status").textContent = await fn(); }
    catch (error) { el("save-status").textContent = error.message; }
    finally { state.working = false; state.redraw?.(); }
  }
  function save(copy = false) {
    return operation(async () => {
      const chat = await api.saveAiChat(copy ? null : state.saved, { turns: state.turns }, portfolioId ?? state.saved?.portfolio_id);
      state.saved = chat; state.dirty = false; state.message = "";
      library = [chat, ...library.filter((row) => row.id !== chat.id)]; updateLibrary(); choose.value = chat.id;
      return "Saved to GitHub. Reopen this chat on another connected installation.";
    });
  }
  const canDiscard = () => !state.dirty || window.confirm("Discard the unsaved messages in this chat?");
  el("new").onclick = () => {
    if (!canDiscard()) return;
    setChat(null); choose.value = ""; el("save-status").textContent = "New unsaved chat."; renderChat(); input.focus();
  };
  el("save").onclick = () => save();
  el("copy").onclick = () => save(true);
  el("refresh").onclick = refresh;
  choose.onchange = renderChat;
  el("open").onclick = () => {
    if (!choose.value || !canDiscard()) return;
    const id = choose.value;
    operation(async () => {
      const chat = await api.aiChat(id);
      setChat(chat); updateLibrary(); return "Opened saved chat.";
    });
  };
  el("remove").onclick = () => {
    if (!window.confirm("Remove this saved chat from the library? Encrypted copies may remain in Git history.")) return;
    operation(async () => {
      const chat = state.saved;
      await api.deleteAiChat(chat);
      state.saved = null; state.dirty = true;
      library = library.filter((row) => row.id !== chat.id); updateLibrary(); return "Removed. The open transcript remains an unsaved draft.";
    });
  };
  form.onchange = () => {
    el("public").hidden = !form.elements.web_research.checked;
    form.elements.start_scans.disabled = !form.elements.app_data.checked;
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question || state.pending || state.working) return;
    const f = form.elements, deep = f.deep_research.checked;
    state.pending = { question, deep }; state.message = ""; input.value = ""; renderChat();
    try {
      const body = { question, use_app_data: f.app_data.checked, use_web_research: f.web_research.checked,
        deep_research: deep, start_scans: f.app_data.checked && f.start_scans.checked,
        conversation: state.turns.map(({ question, answer }) => ({ question, answer })) };
      f.start_scans.checked = false;
      if (context) body.context = JSON.stringify(context(question));
      const progress = (text) => { if (state.pending) { state.pending.progress = text; state.tick?.(); } };
      const reply = await (portfolioId ? api.portfolioAsk(portfolioId, body, progress) : api.askAi(body, progress));
      state.turns.push({ question, answer: reply.answer, model: reply.model, research: reply.public_research, lookups: reply.app_lookups });
      state.dirty = true; state.message = "Unsaved messages. Use Save to GitHub to keep this chat.";
    } catch (error) {
      state.message = error.message;
      if (alive && !input.value) input.value = question;
    } finally { state.pending = null; state.redraw?.(); }
  };
  state.redraw = renderChat;
  state.tick = () => { el("reply-status").textContent = state.pending?.progress || ""; };
  renderChat(); refresh();
  return { suggest, destroy() { alive = false; if (state.redraw === renderChat) delete state.redraw; } };
}
