"use strict";
// FlowCards page. Talks to flowcards.py over /api/*.

const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

let board = null;            // /api/board
let view = "board";          // "board" or a state name
let card = null;             // /api/card for the open card
// A FlowCards server started before an update serves the new page without the data it now expects.
// Fill in what is missing and say once that the server needs restarting, instead of failing.
let staleWarned = false;
function fillOld(c) {
  if (c && !Array.isArray(c.thread)) {
    c.thread = []; c.thread_new_from = 0;
    if (!staleWarned) { staleWarned = true; toast("FlowCards was updated: close its window and start it again to get everything.", { err: true }); }
  }
  return c;
}

let mode = "annotate";       // "annotate" | "edit"
let showDelta = false;
let delta = null;
let sel = null;              // {start, end} selected lines while annotating
let editingAnn = null;       // annotation id being edited
let checked = new Set();     // rows ticked in a state view
let dragging = false;
const timers = {};
const drafts = {};           // card id -> unsent thread post
const RESPONSES = "__responses";   // the "Unread responses" view
let responsesKeep = new Set();     // rows shown in that view last time

async function api(path, body) {
  const opt = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(j.error || r.statusText); e.status = r.status; throw e; }
  return j;
}

function toast(msg, opts = {}) {
  const t = document.createElement("div");
  t.className = "toast" + (opts.err ? " err" : "");
  t.innerHTML = `<span>${esc(msg)}</span>`;
  $("#toasts").appendChild(t);
  if (opts.undo) {
    let left = opts.seconds;
    const b = document.createElement("button");
    const label = () => (b.textContent = `Undo (${left})`);
    label();
    t.appendChild(b);
    const iv = setInterval(() => { left--; label(); if (left <= 0) { clearInterval(iv); t.remove(); } }, 1000);
    b.onclick = async () => {
      clearInterval(iv); t.remove();
      try {
        const r = await api("/api/undo", { move_id: opts.undo });
        const bad = r.results.filter(x => !x.ok);
        bad.length ? bad.forEach(x => toast(`Undo failed: ${x.error}`, { err: true })) : toast("Moved back.");
      } catch (e) { toast(e.message, { err: true }); }
      await refresh(true);
    };
  } else {
    setTimeout(() => t.remove(), opts.err ? 9000 : 3500);
  }
}

// ------------------------------------------------------------ board and state views

const visibleStates = () => board.states.filter(s => !s.hidden);
const stateOf = id => { for (const s of board.states) if (s.cards.some(c => c.id === id)) return s.name; return null; };
const label = name => (board.states.find(s => s.name === name) || { label: name }).label;
// Cards the user read that changed afterwards, or with a reply the user hasn't seen. Each card once, in board order.
const responseCards = () => {
  const seen = new Set(), out = [];
  for (const s of board.states) for (const c of s.cards)
    if (c.unread_response && !seen.has(c.id)) { seen.add(c.id); out.push({ ...c, state: s.name }); }
  return out;
};

function rowHtml(c, withBox, withState) {
  const badges = [];
  if (withState) badges.push(`<span class="badge" title="State">${esc(label(c.state))}</span>`);
  if (c.new_replies) badges.push(`<span class="badge reply" title="Replies you haven't seen">${c.new_replies} new ${c.new_replies === 1 ? "reply" : "replies"}</span>`);
  if (c.changed_unseen) badges.push(`<span class="badge changed" title="Lines changed after you read the card">${c.changed_unseen} changed</span>`);
  if (c.open_questions) badges.push(`<span class="badge q" title="Unanswered questions">${c.open_questions}?</span>`);
  if (c.unread) badges.push(`<span class="badge" title="Unread lines">${c.unread} unread</span>`);
  if (c.feedback) badges.push(`<span class="badge" title="Has feedback Claude has not applied yet">✎</span>`);
  return `<div class="row ${c.unread ? "unread" : ""} ${card && card.id === c.id ? "open" : ""}" draggable="true"
    data-id="${c.id}" title="${esc(c.path)}">${withBox ? `<input type="checkbox" ${checked.has(c.id) ? "checked" : ""}>` : ""}
    <span class="dot"></span><span class="subject">${esc(c.subject)}</span>${badges.join("")}</div>`;
}

function renderTabs() {
  const tabs = [`<button data-view="board" class="${view === "board" ? "on" : ""}">Board</button>`];
  for (const s of visibleStates())
    tabs.push(`<button data-view="${esc(s.name)}" class="${view === s.name ? "on" : ""}">${esc(s.label)}<span class="n">${s.cards.length}</span></button>`);
  const nr = responseCards().length;
  tabs.push(`<button data-view="${RESPONSES}" class="responses ${view === RESPONSES ? "on" : ""} ${nr ? "has" : ""}"
    title="Cards that changed after you read them, or have a reply you haven't seen">Unread responses<span class="n">${nr}</span></button>`);
  $("#tabs").innerHTML = tabs.join("");
  $("#title").textContent = board.title;
  document.title = board.title + " · FlowCards";
}

function renderList() {
  const el = $("#list");
  const scroll = el.scrollTop;
  if (view === "board") {
    el.innerHTML = `<div class="columns">${visibleStates().map(s => `
      <div class="col" data-state="${esc(s.name)}"><h3 data-view="${esc(s.name)}" title="Open this state">${esc(s.label)} · ${s.cards.length}</h3>
      <div class="rows">${s.cards.map(c => rowHtml(c, false)).join("") || `<div class="empty">No cards</div>`}</div></div>`).join("")}</div>`;
  } else if (view === RESPONSES) {
    // Rows stay listed while their card is open, so opening one doesn't make the list jump.
    const rows = responseCards();
    if (card && !rows.some(c => c.id === card.id) && responsesKeep.has(card.id)) {
      const r = board.states.flatMap(s => s.cards.map(c => ({ ...c, state: s.name }))).find(c => c.id === card.id);
      if (r) rows.push(r);
    }
    responsesKeep = new Set(rows.map(c => c.id));
    el.innerHTML = `<div class="statebar"><span>Cards that changed after you read them, or have a reply you haven't seen.</span></div>
      <div class="rows">${rows.map(c => rowHtml(c, false, true)).join("") || `<div class="empty">No unread responses</div>`}</div>`;
  } else {
    const s = board.states.find(x => x.name === view);
    if (!s) { view = "board"; return renderAll(); }
    for (const id of [...checked]) if (!s.cards.some(c => c.id === id)) checked.delete(id);
    const n = checked.size;
    el.innerHTML = `<div class="statebar"><label><input type="checkbox" id="all" ${n && n === s.cards.length ? "checked" : ""}> ${n ? n + " selected" : "Select"}</label>
      ${n ? `<span class="sep"></span>${sendControls(s.name, "bulk")}` : ""}</div>
      <div class="rows">${s.cards.map(c => rowHtml(c, true)).join("") || `<div class="empty">No cards in ${esc(s.label)}</div>`}</div>`;
  }
  el.scrollTop = scroll;
}

// Send buttons for every other state when there are few states, otherwise a "Send to..." menu.
function sendControls(from, scope) {
  const targets = visibleStates().filter(s => s.name !== from);
  let html = "";
  if (visibleStates().length < board.send_buttons_below) {
    html = targets.map(s => `<button class="primary" data-send="${esc(s.name)}" data-scope="${scope}">→ ${esc(s.label)}</button>`).join("");
  } else {
    html = `<select data-sendmenu data-scope="${scope}"><option value="">Send to...</option>${targets.map(s =>
      `<option value="${esc(s.name)}">${esc(s.label)}</option>`).join("")}</select>`;
  }
  if (board.reject_state && from !== board.reject_state)
    html += `<button class="danger" data-send="${esc(board.reject_state)}" data-scope="${scope}">Reject</button>`;
  return html;
}

async function send(ids, to) {
  if (!ids.length) return;
  try {
    const r = await api("/api/send", { ids, to });
    const ok = r.results.filter(x => x.ok), bad = r.results.filter(x => !x.ok);
    bad.forEach(x => toast(`Not moved: ${x.error}`, { err: true }));
    if (ok.length) toast(`${ok.length === 1 ? "Card" : ok.length + " cards"} sent to ${label(to)}.`,
      { undo: r.move_id, seconds: r.undo_seconds });
    ok.forEach(x => checked.delete(x.id));
  } catch (e) { toast(e.message, { err: true }); }
  await refresh(true);
}

// ------------------------------------------------------------ card view

async function openCard(id) {
  if (card && card.id !== id) { sel = null; editingAnn = null; showDelta = false; delta = null; mode = "annotate"; }
  // seen=1: the thread is on screen now, so its posts count as seen.
  try { card = fillOld(await api("/api/card?seen=1&id=" + id)); } catch (e) { toast(e.message, { err: true }); return; }
  if (showDelta) delta = await api("/api/delta?id=" + id);
  renderCard();
  renderList();
  const row = board.states.flatMap(s => s.cards).find(c => c.id === id);
  if (row && row.new_replies) refresh(true);   // update the badges and the Unread responses count
}

function closeCard() { card = null; $("#card").hidden = true; renderList(); }

function renderCard() {
  const el = $("#card");
  if (!card) { el.hidden = true; return; }
  el.hidden = false;
  const state = stateOf(card.id) || card.state;
  card.shownState = stateOf(card.id);
  const head = `<div class="card-head">
    <div style="float:right"><button data-act="close" title="Close (Esc)">✕</button></div>
    <h2>${esc(card.subject)}</h2>
    <div class="meta">${esc(card.path)} · ${esc(label(state) || "not listed")} · ${card.unread ? card.unread + " unread line(s)" : "all read"}</div>
    <div class="toolbar">
      <button data-act="markread" title="Mark every line read and reset the changes (r)">Mark read</button>
      <button data-act="delta" class="${showDelta ? "on" : ""}" title="Changes since you last pressed Mark read">${showDelta ? "Hide changes" : "Show changes"}</button>
      <span class="sep"></span>
      <span class="seg"><button data-act="annotate" class="${mode === "annotate" ? "on" : ""}">Annotate</button><button data-act="edit" class="${mode === "edit" ? "on" : ""}">Edit</button></span>
      <span class="sep"></span>
      ${state ? sendControls(state, "card") : ""}
    </div></div>`;
  let body;
  if (mode === "edit") {
    body = `<div class="section edit-area"><textarea id="edittext">${esc(card.lines.map(l => l.text).join("\n"))}</textarea>
      <div class="toolbar"><button class="primary" data-act="save">Save to card</button><button data-act="cancel">Cancel</button></div></div>`;
  } else if (showDelta && delta) {
    const same = delta.rows.every(r => r.op === "same");
    body = `<div class="hint">${same ? "No changes since you last pressed Mark read." : "Changes since you last pressed Mark read. Struck lines were removed, blue lines are new or changed."}</div>
      <div class="lines">${delta.rows.map(r => {
        const read = r.line !== null && card.lines[r.line] && card.lines[r.line].read;
        const cls = r.op === "same" ? (read ? "read" : "") : r.op;
        return `<div class="line ${cls}"><span class="ln">${r.line === null ? "" : r.line + 1}</span><span class="tx">${esc(r.text)}</span></div>`;
      }).join("")}</div>`;
  } else {
    body = `<div class="hint">Click a line number to mark that line read or unread. Click or select text to comment on lines.</div>
      <div class="lines annotate">${linesHtml()}</div>`;
  }
  const orphans = card.orphan_answers.length ? `<h4>Answers to questions no longer on the card</h4>${card.orphan_answers.map(a =>
    `<div class="ann"><div class="who">${esc(a.question)}</div>${esc(a.answer)}</div>`).join("")}` : "";
  // The whole-card comment box from before threads, kept only for cards that still have one.
  const note = card.note.trim() ? `<h4>Earlier comment on the whole card</h4>
    <textarea id="note" rows="3" placeholder="Feedback for the whole card">${esc(card.note)}</textarea>` : "";
  const foot = mode === "edit" ? "" : `<div class="section thread"><h4>Thread</h4>${threadHtml()}${note}${orphans}</div>`;
  const keep = el.scrollTop;
  el.innerHTML = head + body + foot;
  el.scrollTop = keep;
  const c = $("#compose textarea", el);
  if (c) c.focus();
}

function threadHtml() {
  const posts = card.thread.map((p, i) => {
    const isNew = p.by === "agent" && i >= card.thread_new_from;
    return `<div class="post ${p.by === "user" ? "user" : "agent"} ${isNew ? "new" : ""}">
      <div class="who">${esc(p.name)} · ${esc(p.time.replace("T", " "))}${isNew ? ` <span class="newtag">new</span>` : ""}</div>
      <div class="body">${esc(p.text)}</div></div>`;
  }).join("");
  return `${posts || `<div class="hint nopad">No posts yet. Comment on the whole card here; your agent can reply.</div>`}
    <div class="post-compose"><textarea id="post" rows="3" placeholder="Write a post for the whole card (Ctrl+Enter posts)">${esc(drafts[card.id] || "")}</textarea>
    <div class="acts"><button class="primary" data-act="post">Post</button></div></div>`;
}

async function sendPost() {
  const id = card.id, text = $("#post").value;
  if (!text.trim()) return;
  try { card = await api("/api/post", { id, text }); } catch (e) { return toast(e.message, { err: true }); }
  delete drafts[id];
  renderCard(); refresh(true);
}

function linesHtml() {
  const anns = {}; const annotated = new Set();
  for (const a of card.annotations) {
    (anns[a.end] = anns[a.end] || []).push(a);
    for (let i = a.start; i <= a.end; i++) annotated.add(i);
  }
  const qs = {}; for (const q of card.questions) qs[q.end] = q;
  return card.lines.map((l, i) => {
    const s = sel && i >= sel.start && i <= sel.end;
    let h = `<div class="line ${l.read ? "read" : ""} ${s ? "sel" : ""} ${annotated.has(i) ? "annotated" : ""}" data-i="${i}">
      <span class="ln" data-read="${i}" title="${l.read ? "Read: click to mark unread" : "Click to mark read"}">${i + 1}</span><span class="tx">${esc(l.text)}</span></div>`;
    for (const a of anns[i] || []) {
      if (editingAnn === a.id) h += composeHtml(a.text, a.id);
      else h += `<div class="ann"><span class="acts"><button data-ann-edit="${a.id}">Edit</button><button data-ann-del="${a.id}">Delete</button></span>
        <div class="who">${a.start === a.end ? "Line " + (a.start + 1) : "Lines " + (a.start + 1) + "–" + (a.end + 1)}</div>${esc(a.text).replace(/\n/g, "<br>")}</div>`;
    }
    if (sel && !editingAnn && sel.end === i) h += composeHtml("", "");
    if (qs[i]) h += `<div class="answer"><label>Answer<span class="saved" id="saved-q${i}"></span></label>
      <textarea rows="2" data-q="${i}" placeholder="Your answer">${esc(qs[i].answer)}</textarea></div>`;
    return h;
  }).join("");
}

function composeHtml(text, annId) {
  return `<div class="compose" id="compose"><textarea rows="3" placeholder="Comment on ${sel && !annId ? (sel.start === sel.end ? "line " + (sel.start + 1) : "lines " + (sel.start + 1) + "–" + (sel.end + 1)) : "these lines"} (Ctrl+Enter saves)">${esc(text)}</textarea>
    <div class="acts"><button class="primary" data-act="ann-save" data-ann="${annId}">Save comment</button><button data-act="ann-cancel">Cancel</button></div></div>`;
}

async function saveAnnotation(annId) {
  const t = $("#compose textarea").value;
  try {
    card = annId ? await api("/api/annotate", { id: card.id, ann_id: annId, text: t })
                 : await api("/api/annotate", { id: card.id, start: sel.start, end: sel.end, text: t });
  } catch (e) { return toast(e.message, { err: true }); }
  sel = null; editingAnn = null; renderCard(); refresh(true);
}

function debounce(key, fn, ms = 600) { clearTimeout(timers[key]); timers[key] = setTimeout(fn, ms); }

// ------------------------------------------------------------ events

document.addEventListener("click", async ev => {
  const t = ev.target;
  const v = t.closest("[data-view]");
  if (v) { view = v.dataset.view; checked.clear(); return renderAll(); }
  const sendBtn = t.closest("[data-send]");
  if (sendBtn) {
    const ids = sendBtn.dataset.scope === "bulk" ? [...checked] : [card.id];
    return send(ids, sendBtn.dataset.send);
  }
  if (t.id === "all") {
    const s = board.states.find(x => x.name === view);
    checked = t.checked ? new Set(s.cards.map(c => c.id)) : new Set();
    return renderList();
  }
  const row = t.closest(".row");
  if (row) {
    if (t.matches("input[type=checkbox]")) { t.checked ? checked.add(row.dataset.id) : checked.delete(row.dataset.id); return renderList(); }
    return openCard(row.dataset.id);
  }
  const rd = t.closest("[data-read]");
  if (rd) {
    const i = +rd.dataset.read;
    card = await api("/api/read", { id: card.id, lines: [i], read: !card.lines[i].read });
    renderCard(); return refresh(true);
  }
  if (t.dataset.annEdit) { editingAnn = t.dataset.annEdit; sel = null; return renderCard(); }
  if (t.dataset.annDel) {
    card = await api("/api/annotate", { id: card.id, ann_id: t.dataset.annDel, text: "" });
    renderCard(); return refresh(true);
  }
  const act = t.closest("[data-act]");
  if (act) {
    switch (act.dataset.act) {
      case "close": return closeCard();
      case "markread": card = await api("/api/read", { id: card.id }); delta = showDelta ? await api("/api/delta?id=" + card.id) : null;
        renderCard(); return refresh(true);
      case "delta": showDelta = !showDelta; mode = "annotate";
        delta = showDelta ? await api("/api/delta?id=" + card.id) : null; return renderCard();
      case "annotate": mode = "annotate"; return renderCard();
      case "edit": mode = "edit"; showDelta = false; sel = null; return renderCard();
      case "cancel": mode = "annotate"; return renderCard();
      case "save":
        try { card = await api("/api/edit", { id: card.id, base_hash: card.hash, text: $("#edittext").value }); mode = "annotate"; toast("Saved to the card file."); }
        catch (e) {
          toast(e.message, { err: true });
          if (e.status === 409) { const mine = $("#edittext").value; card = fillOld(await api("/api/card?id=" + card.id)); renderCard(); $("#edittext").value = mine; return; }
        }
        renderCard(); return refresh(true);
      case "post": return sendPost();
      case "ann-save": return saveAnnotation(act.dataset.ann);
      case "ann-cancel": sel = null; editingAnn = null; return renderCard();
    }
  }
});

// Clicking or selecting text in a line starts a comment on those lines.
document.addEventListener("mouseup", ev => {
  if (!card || mode !== "annotate" || showDelta) return;
  const tx = ev.target.closest && ev.target.closest(".lines .tx");
  if (!tx) return;
  const s = window.getSelection();
  let a = +tx.parentElement.dataset.i, b = a;
  if (s && !s.isCollapsed) {
    const la = s.anchorNode && s.anchorNode.parentElement && s.anchorNode.parentElement.closest(".line");
    const lb = s.focusNode && s.focusNode.parentElement && s.focusNode.parentElement.closest(".line");
    if (la && lb && la.dataset.i !== undefined && lb.dataset.i !== undefined) { a = +la.dataset.i; b = +lb.dataset.i; }
  } else if (ev.shiftKey && sel) {
    a = Math.min(sel.start, a); b = Math.max(sel.end, b);
  }
  sel = { start: Math.min(a, b), end: Math.max(a, b) };
  editingAnn = null;
  renderCard();
});

document.addEventListener("input", ev => {
  const t = ev.target;
  if (!card) return;
  if (t.id === "post") {
    drafts[card.id] = t.value;
  } else if (t.id === "note") {
    const id = card.id, text = t.value;
    debounce("note" + id, async () => { await api("/api/note", { id, text }); refresh(true); });
  } else if (t.dataset.q !== undefined) {
    const id = card.id, i = +t.dataset.q, q = card.questions.find(x => x.end === i), text = t.value;
    q.answer = text;
    debounce("q" + id + i, async () => {
      await api("/api/answer", { id, question: q.text, text });
      const m = document.getElementById("saved-q" + i); if (m) m.textContent = "saved";
      refresh(true);
    });
  }
});

document.addEventListener("change", ev => {
  const t = ev.target;
  if (t.dataset.sendmenu !== undefined && t.value) {
    const ids = t.dataset.scope === "bulk" ? [...checked] : [card.id];
    send(ids, t.value);
  }
});

document.addEventListener("keydown", ev => {
  if (ev.target.matches("textarea, input, select")) {
    if (ev.target.closest("#compose") && ev.key === "Enter" && (ev.ctrlKey || ev.metaKey))
      saveAnnotation($("#compose [data-ann]").dataset.ann);
    if (ev.target.id === "post" && ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); sendPost(); }
    if (ev.key === "Escape" && ev.target.closest("#compose")) { sel = null; editingAnn = null; renderCard(); }
    return;
  }
  if (ev.key === "Escape") { if (sel) { sel = null; renderCard(); } else if (card) closeCard(); }
  if (!card) return;
  if (ev.key === "r") $("[data-act=markread]").click();
  if (ev.key === "j" || ev.key === "k") {
    const ids = [...document.querySelectorAll("#list .row")].map(r => r.dataset.id);
    const i = ids.indexOf(card.id) + (ev.key === "j" ? 1 : -1);
    if (i >= 0 && i < ids.length) openCard(ids[i]);
  }
});

// Drag a row onto a column (board) or a state tab to send it there.
document.addEventListener("dragstart", ev => {
  const row = ev.target.closest && ev.target.closest(".row");
  if (!row) return;
  dragging = true;
  ev.dataTransfer.setData("text/plain", row.dataset.id);
  ev.dataTransfer.effectAllowed = "move";
});
document.addEventListener("dragend", () => { dragging = false; document.querySelectorAll(".drop").forEach(e => e.classList.remove("drop")); });
document.addEventListener("dragover", ev => {
  const tgt = ev.target.closest && ev.target.closest(".col, #tabs [data-view]");
  if (!tgt || tgt.dataset.view === "board" || tgt.dataset.view === RESPONSES) return;
  ev.preventDefault();
  document.querySelectorAll(".drop").forEach(e => e !== tgt && e.classList.remove("drop"));
  tgt.classList.add("drop");
});
document.addEventListener("drop", ev => {
  const tgt = ev.target.closest && ev.target.closest(".col, #tabs [data-view]");
  if (!tgt) return;
  ev.preventDefault();
  dragging = false;
  const id = ev.dataTransfer.getData("text/plain");
  const to = tgt.dataset.state || tgt.dataset.view;
  const ids = checked.has(id) ? [...checked] : [id];
  if (to && to !== "board" && to !== RESPONSES && stateOf(id) !== to) send(ids, to);
});

// ------------------------------------------------------------ refresh loop

function renderAll() { renderTabs(); renderList(); renderCard(); }

let refreshing = false;
async function refresh(force) {
  if (refreshing || (dragging && !force)) return;
  refreshing = true;
  let again = false;
  try {
    board = await api("/api/board");
    $("#status").textContent = "";
    renderTabs();
    renderList();
    if (card) {
      const row = board.states.flatMap(s => s.cards).find(c => c.id === card.id);
      const typing = document.activeElement && document.activeElement.matches("textarea");
      const newPosts = row && row.posts !== undefined && row.posts !== card.thread.length;
      if (row && (row.hash !== card.hash || newPosts) && mode !== "edit" && !typing) {
        const shownFrom = card.thread_new_from, id = card.id;
        card = fillOld(await api("/api/card?seen=1&id=" + id));   // the open card shows its new posts, so they are seen
        if (newPosts) {
          card.thread_new_from = Math.min(card.thread_new_from, shownFrom);
          again = true;   // the board's badges still count those posts as unseen
        }
        if (showDelta) delta = await api("/api/delta?id=" + card.id);
        renderCard();
      } else if (row && !typing && mode !== "edit" && stateOf(card.id) !== card.shownState) {
        renderCard();   // the card moved to another state
      }
    }
  } catch (e) {
    $("#status").textContent = "Can't reach FlowCards: " + e.message;
  } finally { refreshing = false; }
  if (again) refresh(true);
}

// In its own window (flowcards.py window), FlowCards stops once no page is open: say when this one opens and closes.
const pageId = Math.random().toString(36).slice(2);
fetch("/api/page", {method: "POST", body: JSON.stringify({page: pageId, open: true})}).catch(() => {});
window.addEventListener("pagehide", () =>
  navigator.sendBeacon("/api/page", JSON.stringify({page: pageId, open: false})));
window.addEventListener("pageshow", e => {
  if (e.persisted) fetch("/api/page", {method: "POST", body: JSON.stringify({page: pageId, open: true})}).catch(() => {});
});

(async () => {
  await refresh(true);
  setInterval(refresh, ((board && board.poll_seconds) || 4) * 1000);
  window.addEventListener("focus", () => refresh());
})();
