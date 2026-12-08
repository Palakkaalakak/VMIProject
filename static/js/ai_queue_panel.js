// Small floating list of queued AI runs with cancel buttons.
import { api } from "./api.js";
import { esc } from "./ui.js";

const box = document.createElement("details");
box.className = "card";
box.style.cssText = "position:fixed;right:1rem;bottom:1rem;max-width:24rem;max-height:50vh;overflow:auto;z-index:50";
box.hidden = true;
document.body.append(box);
box.addEventListener("click", (e) => {
  const id = e.target.dataset?.cancel;
  if (id !== undefined) api.aiCancel(id).then(draw);
});

let last = "";
function draw({ jobs, paused, resume_at }) {
  const open = jobs.filter((j) => j.status === "queued" || j.status === "running");
  const shown = [...open, ...jobs.filter((j) => !open.includes(j)).slice(-5).reverse()];
  box.hidden = !shown.length;
  const wait = paused ? `<p class="neg small">Paused: ${esc(paused)}. Retries ${new Date(resume_at * 1000).toLocaleTimeString()}.</p>` : "";
  const html = `<summary>AI queue (${open.length})</summary>${wait}${shown.map((j) => `<div class="small">${esc(j.label)}: ${esc(j.status)}${j.status === "running" && j.steps?.length ? ` - ${esc(j.steps.at(-1))}` : ""}
    ${j.status === "failed" ? `<span class="neg">${esc(j.error)}</span>` : ""}${open.includes(j) ? ` <button data-cancel="${esc(j.id)}">Cancel</button>` : ""}</div>`).join("")}
    ${open.length ? '<button data-cancel="">Cancel all</button>' : ""}`;
  if (html !== last) box.innerHTML = last = html;
}

setInterval(() => {
  if (!document.getElementById("app-header")?.hidden) api.aiQueue().then(draw).catch(() => {});
  else box.hidden = true;
}, 3000);
