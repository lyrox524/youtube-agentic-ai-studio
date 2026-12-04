/* Daily idea selection and the persistent character bible. */
const ideaCard = $("#selected-idea");
function renderSelectedIdea(payload) {
  if (!payload) { ideaCard.innerHTML = ""; return; }
  const selected = payload.selected || payload.selected?.idea || {};
  const idea = selected.idea || selected;
  const evaluation = payload.evaluation || selected.evaluation || {};
  ideaCard.innerHTML = `<div class="card" style="background:var(--card-2);padding:18px;border-radius:12px;color:var(--on-card)">
    <div class="card-label" style="color:var(--green)">Gemini selected · production automatic</div>
    <h3 style="font-size:22px;margin:8px 0">${esc(idea.title || "Selected idea")}</h3>
    <p style="color:var(--on-card-2);margin-bottom:10px">${esc(idea.concept || "")}</p>
    <div style="display:grid;gap:8px"><div><b>Opening hook:</b> ${esc(idea.hook || "")}</div><div><b>Conflict:</b> ${esc(idea.conflict || "")}</div><div><b>Story arc:</b> ${esc(idea.story_arc || "")}</div><div><b>Ending:</b> ${esc(idea.ending || "")}</div></div>
    <p style="color:var(--on-card-2);font-size:12px;margin-top:12px">Gemini: ${esc(evaluation.reason || "Selected as the strongest concept")}</p>
  </div>`;
}
async function loadCharacter() {
  const r = await api("/api/creative/character");
  const c = r.character || {};
  $("#character-name").value = c.name || "Main Character";
  $("#character-description").value = c.description || "";
  $("#character-reference").value = c.reference_path || "";
}
async function loadLatestIdea() {
  const r = await api("/api/creative/latest");
  if (r.run) renderSelectedIdea({run_id:r.run.id, selected:r.run.selected, evaluation:r.run.selected.evaluation});
  if (r.run) $("#idea-status").textContent = `Last generated ${new Date(r.run.created_at).toLocaleString()} · ${r.run.status}`;
}
$("#generate-ideas-btn").addEventListener("click", async e => {
  const btn = e.currentTarget; busy(btn, true, "Gemini is working…");
  $("#idea-status").textContent = "Gemini is generating 10 ideas and selecting the strongest one…";
  try {
    const r = await api("/api/creative/generate-ideas", {});
    renderSelectedIdea(r); $("#idea-status").textContent = "Gemini selected an idea. Production starts automatically.";
    toast("Daily idea is ready", "ok");
  } catch (err) { $("#idea-status").textContent = err.message; toast(err.message, "err"); }
  finally { busy(btn, false); }
});
$("#save-character").addEventListener("click", async () => {
  const btn = $("#save-character"); busy(btn, true, "Saving…");
  try { await api("/api/creative/character", {name:$("#character-name").value, description:$("#character-description").value, reference_path:$("#character-reference").value}); $("#character-status").textContent = "Saved to the local SQL character database."; toast("Character bible saved", "ok"); }
  catch (e) { $("#character-status").textContent = e.message; toast(e.message, "err"); }
  finally { busy(btn, false); }
});
loadLatestIdea().catch(() => {});

setInterval(() => loadLatestIdea().catch(() => {}), 60000);
