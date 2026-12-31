"use strict";
const $ = (id) => document.getElementById(id);
const BUILD = 4; // must match server.py
const drafts = new Map(); // entry id -> unsaved { title, text, base }
const polling = new Set();
const arrived = new Set(); // entries whose translation finished while this page was open
const offered = new Set(); // results already put in the box, so clearing it stays cleared
// From https://docs.sign-speak.com/ (Choosing a recognition model). Claims are Sign-Speak's, not ours.
const MODEL_ABOUT = {
  "iris.5.glimpse": "Glimpse: the fastest.",
  "iris.5.glance": "Glance: a good balance of speed and accuracy.",
  "iris.5.view": "View: slower than Glance, but more accurate on long video.",
  "iris.5.gaze": "Gaze: the slowest, but the most accurate on long video.",
};
let base = null; // the model whose draft the text box started from
let asking = ""; // the result whose "replace my journal entry?" question is open
let config = { models: [], max_video: 0 };
let current = null; // the entry on screen; replies for any other entry never touch the screen
let camera = null, recorder = null, pending = null, clock = null, session = 0;

async function api(path, options) {
  let res;
  try { res = await fetch(path, options); } catch { throw new Error("The journal server is not running. Start it, then try again."); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}
const post = (path, value) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(value) });
const when = (iso) => new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

function say(text, kind = "") {
  $("message").textContent = text;
  $("message").className = "banner " + kind;
  $("message").hidden = !text;
  clearTimeout(say.timer); // it floats over the page, so only errors stay
  if (text && !kind) say.timer = setTimeout(() => { $("message").hidden = true; }, 5000);
  if (kind === "rose") $("message").scrollIntoView({ block: "nearest" });
}
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

// Browser recordings often have no length in the file, so the seek bar is stuck. Seeking far ahead fixes it.
function fixDuration(video) {
  video.addEventListener("loadedmetadata", () => {
    if (video.duration !== Infinity) return;
    video.addEventListener("timeupdate", () => { video.currentTime = 0; }, { once: true });
    video.currentTime = 1e7;
  });
}
fixDuration($("video"));
fixDuration($("preview"));

/* ---------- Entry list ---------- */
async function refreshList() {
  const entries = await api("/api/entries");
  $("no-entries").hidden = entries.length > 0;
  $("entries").replaceChildren(...entries.map((e) => {
    const status = drafts.has(e.id) ? "Unsaved changes" : e.saved ? "Saved" : e.translated ? "Translated, not saved" : "Video only";
    const button = el("button", { type: "button", onclick: () => openEntry(e.id) },
      e.title || "Untitled entry", el("span", { textContent: `${when(e.created)} · ${status}` }));
    if (current && current.id === e.id) button.setAttribute("aria-current", "true");
    return el("li", {}, button);
  }));
}

/* ---------- New entry: record or import ---------- */
const recording = () => recorder && recorder.state === "recording";

function stageState(name) {
  $("btn-camera").hidden = name !== "empty";
  $("btn-record").hidden = name !== "camera";
  $("btn-stop").hidden = name !== "recording";
  $("btn-keep").hidden = $("btn-again").hidden = $("btn-discard").hidden = name !== "preview";
  $("btn-import").hidden = name === "recording" || name === "counting";
  $("camera").hidden = !["camera", "counting", "recording"].includes(name);
  $("preview").hidden = name !== "preview";
  $("stage-empty").hidden = name !== "empty";
  $("countdown").hidden = name !== "counting";
  $("rec-badge").hidden = name !== "recording";
  $("stage").classList.toggle("recording", name === "recording");
}

function stopCamera() {
  session++;
  clearInterval(clock);
  if (camera) camera.getTracks().forEach((t) => t.stop());
  camera = null;
  $("camera").srcObject = null;
}
function clearPending() {
  if (pending) URL.revokeObjectURL($("preview").src);
  pending = null;
  $("preview").removeAttribute("src");
  $("preview").load();
}
function resetStage() {
  stopCamera();
  clearPending();
  stageState("empty");
}

function showPending(blob) {
  stopCamera();
  clearPending();
  if (!blob.size) { stageState("empty"); return say("That video is empty.", "rose"); }
  if (blob.size > config.max_video) { stageState("empty"); return say("That video is larger than 500 MB.", "rose"); }
  pending = blob;
  $("preview").src = URL.createObjectURL(blob);
  stageState("preview");
  $("btn-keep").focus();
}

async function startCamera() {
  const mine = ++session;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { width: { ideal: 640 }, height: { ideal: 480 }, frameRate: { ideal: 30 } } });
    if (mine !== session) return stream.getTracks().forEach((t) => t.stop());
    camera = stream;
  } catch {
    return say("The camera could not start. Allow camera access in the browser, or upload a video.", "rose");
  }
  say("");
  $("camera").srcObject = camera;
  $("camera").play().catch(() => {});
  stageState("camera");
  $("btn-record").focus();
}

async function startRecording() {
  const mine = session;
  stageState("counting");
  for (const n of [3, 2, 1]) {
    $("countdown").textContent = n;
    await new Promise((r) => setTimeout(r, 1000));
    if (mine !== session) return;
  }
  const type = ["video/mp4;codecs=avc1.42E01E", "video/mp4", "video/webm;codecs=vp9", "video/webm"].find((t) => MediaRecorder.isTypeSupported(t));
  const chunks = [];
  const thisRecorder = recorder = new MediaRecorder(camera, { mimeType: type, videoBitsPerSecond: 2500000 });
  thisRecorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
  thisRecorder.onstop = () => { if (mine === session) showPending(new Blob(chunks, { type })); };
  thisRecorder.start(1000);
  const started = Date.now();
  $("rec-time").textContent = "0:00";
  clock = setInterval(() => { $("rec-time").textContent = mmss((Date.now() - started) / 1000); }, 250);
  stageState("recording");
  $("btn-stop").focus();
}

async function keepVideo() {
  $("btn-keep").disabled = true;
  say("Saving the video on this computer…");
  try {
    const entry = await api("/api/entries", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: pending });
    resetStage();
    show(entry);
    say("Video saved.");
  } catch (error) {
    say(error.message, "rose");
  } finally {
    $("btn-keep").disabled = false;
  }
}

function okToLeave() {
  if (recording()) { say("Stop the recording first.", "rose"); return false; }
  if (pending) { say("Use or discard this video first.", "rose"); return false; }
  return true;
}
function newEntry() {
  if (!$("new-view").hidden && !okToLeave()) return;
  current = null;
  $("video").pause();
  resetStage();
  say("");
  $("entry-view").hidden = true;
  $("new-view").hidden = false;
  $("main").focus();
  refreshList().catch((e) => say(e.message, "rose"));
}

/* ---------- One entry ---------- */
async function openEntry(id) {
  if (!$("new-view").hidden && !okToLeave()) return;
  const mine = ++openEntry.count;
  try {
    const entry = await api("/api/entries/" + id);
    if (mine !== openEntry.count) return;
    resetStage();
    say("");
    show(entry);
  } catch (error) { say(error.message, "rose"); }
}
openEntry.count = 0;

function show(entry) {
  const changed = !current || current.id !== entry.id;
  current = entry;
  $("new-view").hidden = true;
  $("entry-view").hidden = false;
  if (changed) {
    $("video-problem").hidden = true;
    $("video").src = "/video/" + entry.id;
    setSpeed(1);
    $("main").focus();
  }
  render(changed);
  refreshList().catch(() => {});
  if (entry.job && entry.job.state === "running") poll(entry.id);
}

function render(refill) {
  const e = current;
  const running = Boolean(e.job && e.job.state === "running");
  $("entry-stand-in").hidden = !e.stand_in;
  $("path").textContent = `${config.stand_in ? "data/stand-in" : "data"}/entries/${e.id}/entry.md`;
  $("markdown").textContent = e.markdown;

  if (refill) {
    const draft = drafts.get(e.id);
    $("title").value = draft ? draft.title : e.title;
    $("text").value = draft ? draft.text : e.transcript || "";
    base = draft ? draft.base : e.base || null;
    asking = "";
  }
  fillFromMachine();
  if (refill) { saveResult(""); $("delete-box").hidden = true; }
  $("btn-delete").disabled = running;
  if (running) $("delete-box").hidden = true;
  renderSaveState();

  const ran = new Set(e.machine.map((m) => m.requested));
  const chosen = $("model").value;
  $("model").replaceChildren(...config.models.map((m) => el("option", { value: m, textContent: m + (ran.has(m) ? " (done)" : ""), disabled: ran.has(m) })));
  const free = config.models.filter((m) => !ran.has(m));
  // A stopped job comes first: the same model checks that job instead of starting a new one.
  const unfinished = (e.unfinished || []).find((m) => free.includes(m));
  const stopped = e.job && e.job.state === "failed" && free.includes(e.job.model) ? e.job.model : "";
  $("model").value = running ? e.job.model : refill && (unfinished || stopped) ? unfinished || stopped : free.includes(chosen) ? chosen : free.includes("iris.5.glance") ? "iris.5.glance" : free[0] || "";
  $("translate-box").hidden = !running && !free.length;
  $("model").disabled = running;
  renderTranslateButton();

  renderProgress(running, unfinished);
  $("btn-delete-upload").hidden = !e.uploaded || running;

  $("machine").replaceChildren(...e.machine.map((m) => {
    const box = el("div", { className: "result" + (m.stand_in ? " fake" : "") });
    box.append(el("p", { className: "small muted", textContent: `${m.stand_in ? "STAND-IN, not from Sign-Speak" : "Machine-made by Sign-Speak"} · ${m.model} · ${m.completed ? when(m.completed) : ""} · May be wrong` }));
    if (!m.text) box.append(el("p", { textContent: "No signing was found in this video." }));
    else if (m.segments.length) {
      box.append(el("ul", { className: "segments" }, ...m.segments.map((s) => {
        const b = el("button", { type: "button", title: "Go to this part of the video", onclick: () => { $("video").currentTime = s.start; } },
          el("span", { className: "time", textContent: mmss(s.start) }), el("span", { textContent: s.text }));
        b.dataset.start = s.start;
        b.dataset.end = s.end;
        return el("li", {}, b);
      })));
    } else box.append(el("p", { textContent: m.text }));
    if (m.text) box.append(...editButtons(m));
    return box;
  }));
  renderDraftNote();
}

// Puts a finished translation in the text box, but never over words that are already there.
function fillFromMachine() {
  const e = current;
  const newest = [...e.machine].sort((a, b) => Date.parse(b.completed) - Date.parse(a.completed))[0];
  if (!newest || !newest.text || offered.has(e.id + newest.requested)) return;
  if (e.transcript !== null && !arrived.has(e.id)) return;
  offered.add(e.id + newest.requested);
  if ($("text").value.trim()) return;
  $("text").value = newest.text;
  base = newest.requested;
  if (drafts.has(e.id) || e.transcript !== null) drafts.set(e.id, { title: $("title").value, text: newest.text, base });
}

// The machine copy is read-only; this puts it in the text box, asking first if other words are there.
function editButtons(m) {
  const put = (text, from) => {
    $("text").value = text;
    base = from;
    asking = "";
    edited();
    render(false);
    focusText();
  };
  const button = (label, onclick, kind = "btn-secondary") => el("button", { type: "button", className: "btn " + kind, textContent: label, onclick });
  if (asking === m.requested) {
    const row = el("div", { className: "row" },
      button("Replace my journal entry", () => put(m.text, m.requested), "btn-danger"),
      button("Add to my journal entry", () => put($("text").value.trimEnd() + "\n\n" + m.text, base)),
      button("Cancel", () => { asking = ""; render(false); focusText(); }, "btn-ghost"));
    return [el("p", { className: "small", textContent: "My journal entry already has other words. What should happen to them?" }), row];
  }
  return [button("Edit this translation", () => {
    if (!$("text").value.trim()) return put(m.text, m.requested);
    if (base === m.requested || words(m.text) === words($("text").value)) { base = m.requested; return focusText(); }
    asking = m.requested;
    render(false);
    document.querySelector("#machine .btn-danger").focus();
  })];
}

function focusText() {
  $("text").focus({ preventScroll: true });
  $("text").scrollIntoView({ block: "center" });
}

// The difference as last saved, worked out by the server from the untouched machine text.
function renderChanges() {
  const c = current.changes;
  $("changes").hidden = !c;
  if (!c) return;
  const n = (count) => `${count} word${count === 1 ? "" : "s"}`;
  const same = !c.removed && !c.added;
  setText("changes-count", `Compared with ${current.stand_in ? "the stand-in translation" : "Sign-Speak's translation"} by ${c.model}: ${same ? "No changes" : `${n(c.removed)} removed, ${n(c.added)} added`}.` + (drafts.has(current.id) ? " This is from your last save. Save again to update it." : ""));
  $("changes-text").hidden = $("changes-key").hidden = same;
  $("changes-text").replaceChildren(...c.parts.flatMap(([op, text]) => [el({ removed: "del", added: "ins" }[op] || "span", { textContent: text }), " "]));
}

const words = (text) => text.trim().split(/\s+/).join(" ");
const machineDraft = () => $("text").value.trim() && current.machine.find((m) => words(m.text) === words($("text").value));

function renderDraftNote() {
  const draft = machineDraft();
  $("draft-note").hidden = !draft;
  setText("draft-note", draft ? `${draft.stand_in ? "STAND-IN draft, not from Sign-Speak." : `This is Sign-Speak's machine draft (${draft.model}).`} It may be wrong. Check it against your video, make it your journal entry, then save.` : "");
  $("machine-note").hidden = !current.machine.length;
  renderChanges();
}

/* ---------- Progress: directly under the Translate button, visual only ---------- */
const STEP_TEXT = { starting: "Starting…", uploading: "Sending your video to Sign-Speak…", checking: "Sign-Speak is checking the video…", translating: "Sign-Speak is translating your signing…" };
const startedAt = new Map(); // used only if the server does not report a start time

function setText(id, text) { if ($(id).textContent !== text) $(id).textContent = text; } // no repeated announcements

function renderProgress(running, unfinished) {
  const job = current.job;
  const state = running ? "running" : job ? job.state : unfinished ? "unfinished" : "";
  $("progress").hidden = !state || (running && job.step === "deleting");
  $("progress").className = "progress " + state;
  $("steps").hidden = !running;
  $("spinner").hidden = !running;
  if (running) {
    setText("progress-text", (current.stand_in ? "STAND-IN: " : "") + (STEP_TEXT[job.step] || STEP_TEXT.starting));
    setText("progress-note", "This can take a few minutes. Your video is saved, and you can keep writing while you wait.");
    const items = [...$("steps").children];
    const at = items.findIndex((li) => li.dataset.step === job.step);
    items.forEach((li, i) => { li.className = i < at ? "done" : i === at ? "now" : ""; });
  } else if (state === "done") {
    setText("progress-text", "✓ Translation finished");
    setText("progress-note", machineDraft() ? "The English is in My journal entry. Check it against your video."
      : "Your journal entry was kept as it is. The new translation is below, with its own Edit this translation button.");
  } else if (state === "failed") {
    setText("progress-text", "✕ The translation did not finish");
    setText("progress-note", `${job.error} Your video is safe. ` + (unfinished
      ? `Sign-Speak already has this job. Keep the model ${unfinished} and press Check translation. That does not start a new job.`
      : "To try again, press Translate to English."));
  } else if (state === "unfinished") {
    setText("progress-text", "A translation was started but not collected");
    setText("progress-note", `Keep the model ${unfinished} and press Check translation. That does not start a new job.`);
  }
  tick();
}

function tick() {
  const job = current && current.job;
  if (!job || job.step === "deleting") return setText("elapsed", "");
  if (job.state === "running" && !startedAt.has(current.id)) startedAt.set(current.id, Date.now() / 1000);
  const from = job.started || startedAt.get(current.id);
  const to = job.state === "running" ? Date.now() / 1000 : job.ended;
  setText("elapsed", from && to ? mmss(Math.max(0, to - from)) : "");
}
setInterval(tick, 500);

function saveResult(text, kind = "") {
  $("save-result").className = "banner " + kind;
  $("save-result").textContent = text;
  $("save-result").hidden = !text;
  if (text) $("save-result").scrollIntoView({ block: "nearest" });
}

function renderSaveState() {
  const dirty = drafts.has(current.id), saved = current.transcript !== null;
  $("save-state").textContent = dirty ? "Unsaved changes" : saved ? "Saved ✓" : "Not saved yet";
  $("save-state").className = "badge " + (!dirty && saved ? "green" : "amber");
}
function renderTranslateButton() {
  const running = Boolean(current && current.job && current.job.state === "running");
  const model = $("model").value;
  setText("model-about", MODEL_ABOUT[model] ? `${MODEL_ABOUT[model]} (Sign-Speak's description)` : "");
  const check = isCheck();
  const again = Boolean(current && current.machine.length);
  $("btn-translate").textContent = running ? "Translating…" : check ? "Check translation"
    : again ? "Translate again with this model" : "Translate to English";
  $("btn-translate").disabled = running || Date.now() < pauseUntil || !(config.stand_in || config.key);
  // Pressing the button is the agreement, so this stays in view beside it.
  setText("notice-what", check ? "This only checks the job Sign-Speak already has. It does not send the video again."
    : again ? "Pressing this has Sign-Speak translate this video again with this model. If they no longer have a copy, it is sent again."
    : "Pressing this sends this video to Sign-Speak.");
  setText("notice-terms", (check ? "They may keep the video already sent and train AI on it permanently, and this cannot be undone."
    : "They may keep it and train AI on it permanently, and this cannot be undone. By pressing, you confirm that you and everyone in the video agree."));
}
function edited() {
  if (!current) return;
  drafts.set(current.id, { title: $("title").value, text: $("text").value, base });
  saveResult("");
  renderSaveState();
  renderDraftNote();
}

async function save() {
  if (!current || $("btn-save").disabled) return;
  const id = current.id;
  const sent = { title: $("title").value, text: $("text").value, base };
  $("btn-save").disabled = true;
  say("");
  saveResult("Saving…");
  try {
    const entry = await post(`/api/entries/${id}/save`, sent);
    const draft = drafts.get(id);
    if (draft && draft.title === sent.title && draft.text === sent.text && draft.base === sent.base) drafts.delete(id); // keep anything typed meanwhile
    if (current && current.id === id) { current = entry; render(false); saveResult(`✓ Journal entry saved at ${new Date().toLocaleTimeString([], { timeStyle: "short" })} in ${$("path").textContent}${machineDraft() ? ". It is marked as an unedited machine draft." : ""}`, "green"); }
    refreshList().catch(() => {});
  } catch (error) {
    const text = `✕ Not saved. ${error.message} Your journal entry is still on this page.`;
    if (current && current.id === id) saveResult(text, "rose"); else say(text, "rose");
  } finally { $("btn-save").disabled = false; }
}

const isCheck = () => Boolean(current && (current.unfinished || []).includes($("model").value));
let pauseUntil = 0; // a click meant for the old button must not start another translation

async function translate(event) {
  if (event && event.detail > 1) return; // the second half of a double-click
  const id = current.id;
  if ($("btn-translate").disabled) return;
  $("btn-translate").disabled = true;
  say("");
  try {
    const entry = await post(`/api/entries/${id}/translate`, { model: $("model").value, consent: !$("notice").hidden, check: isCheck(), stand_in: config.stand_in });
    startedAt.delete(id);
    if (current && current.id === id) {
      current = entry;
      render(false);
      $("progress").scrollIntoView({ block: "nearest" });
    }
    poll(id);
  } catch (error) { say(error.message, "rose"); renderTranslateButton(); }
}

async function poll(id) {
  if (polling.has(id)) return;
  polling.add(id);
  let misses = 0;
  while (true) {
    await new Promise((r) => setTimeout(r, 700));
    try {
      const entry = await api("/api/entries/" + id);
      misses = 0;
      const running = entry.job && entry.job.state === "running";
      if (current && current.id === id) {
        current = entry;
        if (!running && entry.job && entry.job.state === "done") arrived.add(id);
        if (!running) { pauseUntil = Date.now() + 1500; setTimeout(renderTranslateButton, 1600); }
        render(!running && entry.job && entry.job.state === "failed" && !drafts.has(id));
        if (!running) {
          $("progress").scrollIntoView({ block: "nearest" });
          if (machineDraft()) $("draft-note").scrollIntoView({ block: "nearest" });
        }
      }
      if (!running) break;
    } catch (error) {
      if (++misses === 5) { say(error.message, "rose"); break; }
    }
  }
  polling.delete(id);
  refreshList().catch(() => {});
}

async function deleteUpload() {
  const id = current.id;
  $("btn-delete-upload").disabled = true;
  try {
    const entry = await post(`/api/entries/${id}/delete-upload`, {});
    if (current && current.id === id) { current = entry; render(false); say("Deleted at Sign-Speak. They say stored bytes are purged within 14 days. Your local video is unchanged."); }
  } catch (error) { say(error.message, "rose"); } finally { $("btn-delete-upload").disabled = false; }
}

/* ---------- Delete an entry: moved to the trash folder, so it can be undone ---------- */
const titleOf = (e) => `“${e.title || "Untitled entry"}”`;
const dataFolder = () => (config.stand_in ? "data/stand-in" : "data");

function askDelete() {
  const e = current;
  $("delete-title").textContent = `Delete ${titleOf(e)} from ${when(e.created)}?`;
  $("delete-what").textContent = "This removes the video" + (e.machine.length ? `, ${e.stand_in ? "the stand-in translation" : "Sign-Speak's translation"}` : "")
    + " and your journal text from your entries. " + (drafts.has(e.id) ? "Changes you have not saved will be lost. " : "")
    + `The entry's folder moves to ${dataFolder()}/trash, so you can undo this.`;
  $("delete-remote").textContent = e.uploaded ? "Sign-Speak still has a copy of this video. You can delete that copy too, which cannot be undone."
    : e.consent ? "This app has no record of a copy still at Sign-Speak." : "This video was never sent to Sign-Speak.";
  $("btn-delete-both").hidden = !e.uploaded;
  $("btn-delete-here").textContent = e.uploaded ? "Delete here only" : "Delete entry";
  $("delete-error").hidden = true;
  $("delete-box").hidden = false;
  $("delete-box").scrollIntoView({ block: "nearest" });
  $("btn-delete-cancel").focus();
}

function cancelDelete() {
  $("delete-box").hidden = true;
  $("btn-delete").focus();
}

async function deleteEntry(atSignSpeak) {
  const e = current;
  const buttons = ["btn-delete-both", "btn-delete-here", "btn-delete-cancel"];
  buttons.forEach((b) => { $(b).disabled = true; });
  $("video").removeAttribute("src"); // Windows cannot move a file that is playing
  $("video").load();
  try {
    const result = await post(`/api/entries/${e.id}/delete`, { at_sign_speak: atSignSpeak });
    drafts.delete(e.id);
    if (current && current.id === e.id) newEntry();
    say(`${titleOf(e)} was deleted from your entries. ` + (atSignSpeak ? "Sign-Speak confirmed its copy is deleted; they say the stored file is purged within 14 days. "
      : result.still_at_sign_speak ? "Sign-Speak still has its copy of the video. " : "")
      + `The entry is in ${dataFolder()}/trash/${e.id}. To remove it for good, delete that folder. `, "green");
    $("message").append(el("button", { type: "button", className: "btn btn-secondary", textContent: "Undo", onclick: () => undoDelete(e.id) }));
    refreshList().catch(() => {});
  } catch (error) {
    if (current && current.id === e.id) {
      $("video").src = "/video/" + e.id;
      if (atSignSpeak) { // that copy may be gone even though the entry could not be moved
        const now = await api("/api/entries/" + e.id).catch(() => null);
        if (now && current === e && now.uploaded !== e.uploaded) { e.uploaded = now.uploaded; render(false); askDelete(); }
      }
      $("delete-error").textContent = "✕ " + error.message;
      $("delete-error").hidden = false;
    } else say(error.message, "rose");
  } finally { buttons.forEach((b) => { $(b).disabled = false; }); }
}

async function undoDelete(id) {
  if (!$("new-view").hidden && !okToLeave()) return;
  try {
    const entry = await post(`/api/entries/${id}/restore`, {});
    resetStage();
    show(entry);
    say("The entry is back.");
  } catch (error) { say(error.message, "rose"); }
}

function setSpeed(value) {
  $("video").defaultPlaybackRate = $("video").playbackRate = value;
  document.querySelectorAll(".speed").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.speed) === value)));
}

/* ---------- Wiring ---------- */
$("btn-new").onclick = newEntry;
$("btn-camera").onclick = startCamera;
$("btn-record").onclick = startRecording;
$("btn-stop").onclick = () => { if (recording()) recorder.stop(); };
$("btn-keep").onclick = keepVideo;
$("btn-again").onclick = () => { resetStage(); startCamera(); };
$("btn-discard").onclick = () => { resetStage(); say(""); $("btn-camera").focus(); };
$("btn-import").onclick = () => $("file").click();
$("file").onchange = () => { if ($("file").files[0]) showPending($("file").files[0]); $("file").value = ""; };
$("stage").ondragover = (e) => { e.preventDefault(); $("stage").classList.add("drop"); };
$("stage").ondragleave = () => $("stage").classList.remove("drop");
$("stage").ondrop = (e) => {
  e.preventDefault();
  $("stage").classList.remove("drop");
  if (!recording() && e.dataTransfer.files[0]) showPending(e.dataTransfer.files[0]);
};
$("preview").onerror = () => { if (pending) say("This browser cannot preview this video. You can still use it."); };
$("video").onerror = () => {
  if (!$("video").getAttribute("src")) return; $("video-problem").hidden = false; };
$("video").ontimeupdate = () => document.querySelectorAll(".segments button").forEach((b) =>
  b.classList.toggle("now", $("video").currentTime >= Number(b.dataset.start) && $("video").currentTime < Number(b.dataset.end)));
document.querySelectorAll(".speed").forEach((b) => { b.onclick = () => setSpeed(Number(b.dataset.speed)); });
$("model").onchange = renderTranslateButton;
$("btn-translate").onclick = translate;
$("btn-delete-upload").onclick = deleteUpload;
$("btn-delete").onclick = askDelete;
$("btn-delete-cancel").onclick = cancelDelete;
$("btn-delete-here").onclick = () => deleteEntry(false);
$("btn-delete-both").onclick = () => deleteEntry(true);
$("delete-box").onkeydown = (e) => { if (e.key === "Escape") cancelDelete(); };
$("title").oninput = $("text").oninput = edited;
$("btn-save").onclick = save;
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); save(); }
});
window.addEventListener("beforeunload", (e) => { if (drafts.size || pending || recording()) e.preventDefault(); });

(async () => {
  stageState("empty");
  try {
    config = await api("/api/config");
    $("mode").textContent = config.stand_in ? "STAND-IN MODE" : "Uses the Sign-Speak API";
    $("mode").classList.toggle("amber", config.stand_in);
    $("stand-in-banner").hidden = !config.stand_in;
    $("old-server").hidden = config.build === BUILD;
    $("key-banner").hidden = config.stand_in || config.key;
    $("notice").hidden = config.stand_in;
    await refreshList();
  } catch (error) { say(error.message, "rose"); }
})();
