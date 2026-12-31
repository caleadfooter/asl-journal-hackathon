"use strict";
const $ = (id) => document.getElementById(id);
const BUILD = 14; // must match server.py
const drafts = new Map(); // entry id -> words not saved yet: { title, text, base, parents }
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
let boxRev = ""; // the saved version the title and text boxes were filled from
let base = null; // the model whose draft the text box started from
let added = []; // results put at the end of words that were already there
let asking = ""; // the result whose "replace my journal entry?" question is open
let config = { models: [], max_video: 0 };
let current = null; // the entry on screen; replies for any other entry never touch the screen
let shownVideo = ""; // the video file the entry page is laid out for
let sending = false; // a new video is on its way to the server
let camera = null, recorder = null, pending = null, clock = null, session = 0;

async function api(path, options) {
  let res;
  try { res = await fetch(path, options); } catch { throw Object.assign(new Error("The journal server is not running. Start it, then try again."), { status: 0 }); }
  const data = await res.json().catch(() => ({}));
  if (res.status === 423) showLock();
  if (!res.ok) throw Object.assign(new Error(data.error || "Something went wrong."), { status: res.status });
  return data;
}
function post(path, value) {
  const body = JSON.stringify(value);
  // keepalive lets a small save finish while the page closes; browsers limit its size
  return api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body, keepalive: body.length < 20000 });
}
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
let entries = [];
async function refreshList() {
  const mine = refreshList.count = (refreshList.count || 0) + 1;
  const found = await take(null, () => api("/api/entries"));
  if (mine !== refreshList.count) return; // a newer reply is coming
  entries = found;
  renderList();
}

// Search works here in the page, on this computer. Every word must be found somewhere in the entry.
const fold = (text) => text.normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[\u2018\u2019]/g, "'").replace(/[\u201c\u201d]/g, '"').toLowerCase();
function dates(iso) {
  const d = new Date(iso);
  const day = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  return [when(iso), d.toLocaleDateString([], { dateStyle: "full" }), d.toLocaleDateString(), day].join("\n");
}
let tagFilter = "";
const hasTag = (e) => !tagFilter || e.tags.some((t) => t.toLowerCase() === tagFilter.toLowerCase());
const searchTerms = () => fold($("search").value.trim()).split(/\s+/).filter(Boolean);
const shownEntries = () => entries.filter((e) => hasTag(e) && matches(e, searchTerms()));
function matches(e, terms) {
  const draft = drafts.get(e.id) || e;
  const all = fold([draft.title, draft.text || "", e.translation || "", ...e.tags, ...e.tags.map((t) => "#" + t), dates(e.date), e.title ? "" : "Untitled entry"].join("\n"));
  return terms.every((t) => all.includes(t));
}

// One entry in the list: its date, title, first words, tags and a picture from its video.
function entryCard(e) {
  const draft = drafts.get(e.id), shown = draft || e, d = new Date(e.date);
  const status = problems.has(e.id) ? "Not saved, open to see why" : draft ? "Unsaved changes" : e.saved ? ""
    : !e.video ? "Nothing written yet" : e.translated ? "Translated, not saved" : "Video only";
  const words = (shown.text || "").trim().replace(/\s+/g, " ");
  const button = el("button", { type: "button", onclick: () => openEntry(e.id) },
    el("span", { className: "tile" }, el("span", { textContent: d.toLocaleDateString([], { weekday: "short" }) }), " ", el("strong", { textContent: d.getDate() })),
    el("span", { className: "about" },
      el("strong", { className: "card-title", textContent: shown.title || "Untitled entry" }),
      el("span", { className: "small muted", textContent: [d.toLocaleTimeString([], { timeStyle: "short" }), e.video ? "Signed" : "Written", status].filter(Boolean).join(" · ") }),
      words ? el("span", { className: "excerpt", textContent: words.slice(0, 240) }) : "",
      e.tags.length ? el("span", { className: "small card-tags", textContent: e.tags.map((t) => "#" + t).join("  ") }) : ""));
  button.dataset.id = e.id;
  if (e.video) button.append(thumb(e.id));
  return el("li", {}, button);
}

/* Pictures for the list. One video at a time is opened, one frame is kept, and the file is let go:
   Windows cannot move a file that is still being read, so an open one would stop Delete. */
const thumbs = new Map(); // entry id -> { box, state: "" | "busy" | "done" }
let loading = null;
function thumb(id) {
  if (!thumbs.has(id)) {
    const box = el("span", { className: "thumb" });
    box.setAttribute("aria-hidden", "true");
    thumbs.set(id, { box, state: "" });
  }
  return thumbs.get(id).box;
}
function drawThumbs() {
  if (loading || $("home-view").hidden) return;
  const next = [...thumbs].find(([, t]) => !t.state && t.box.isConnected);
  if (!next) return;
  const [id, t] = next, video = el("video", { muted: true, preload: "auto" });
  const stop = (state) => {
    if (loading !== stop) return;
    clearTimeout(timer);
    loading = null;
    t.state = state;
    video.onloadeddata = video.onseeked = video.onerror = null;
    video.removeAttribute("src");
    video.load();
    if (state) drawThumbs();
  };
  const timer = setTimeout(() => stop("done"), 8000); // no picture: the plain box stays
  loading = stop;
  t.state = "busy";
  video.onloadeddata = () => { video.currentTime = Number.isFinite(video.duration) ? Math.min(1, video.duration / 3) : 0.5; };
  video.onseeked = () => {
    const canvas = el("canvas", { width: 320, height: Math.round(320 * video.videoHeight / video.videoWidth) || 180 });
    canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
    t.box.replaceChildren(canvas);
    stop("done");
  };
  video.onerror = () => stop("done");
  video.src = "/video/" + id;
}

function renderList() {
  const typed = $("search").value.trim(), found = shownEntries();
  $("btn-clear-tag").hidden = !tagFilter;
  setText("btn-clear-tag", `Tag: ${tagFilter} ✕`);
  $("btn-clear-tag").setAttribute("aria-label", `Stop showing only the tag ${tagFilter}`);
  const focused = document.activeElement.closest && document.activeElement.closest("#entries button");
  $("no-entries").hidden = entries.length > 0;
  $("search-box").hidden = !entries.length;
  $("btn-clear-search").hidden = !typed;
  setText("search-status", !typed && !tagFilter ? "" : found.length ? `${found.length} of ${entries.length} entries match` : typed ? `No matches for “${typed}”.` : "No entries have this tag.");
  $("nav-alert").hidden = !problems.size;
  const months = [];
  for (const e of found) {
    const name = new Date(e.date).toLocaleDateString([], { month: "long", year: "numeric" });
    if (!months.length || months[months.length - 1].name !== name) months.push({ name, cards: [] });
    months[months.length - 1].cards.push(entryCard(e));
  }
  $("entries").replaceChildren(...months.map((m) => el("section", {}, el("h2", { textContent: m.name }), el("ul", { className: "cards" }, ...m.cards))));
  drawThumbs();
  if (!$("calendar-view").hidden) renderCalendar();
  if (!$("tags-view").hidden) renderAllTags();
  if (focused) { const same = $("entries").querySelector(`[data-id="${focused.dataset.id}"]`); if (same) same.focus(); }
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
  if (sending) return;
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

// Saves the reviewed video as a new entry, or into the open entry when it was recorded there.
async function keepVideo() {
  if (sending || !pending) return;
  const id = $("entry-view").hidden ? null : current.id;
  const controls = [...$("recorder").querySelectorAll("button"), $("btn-add-cancel")];
  sending = true;
  controls.forEach((b) => { b.disabled = true; });
  say("Saving the video on this computer…");
  const upload = () => api(id ? `/api/entries/${id}/video` : "/api/entries", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: pending });
  try {
    const entry = id ? await take(id, upload) : await upload();
    sending = false;
    resetStage();
    if (id) {
      update(entry);
      refreshList().catch(() => {});
      $("video-card").scrollIntoView({ block: "nearest" });
      $("video").focus({ preventScroll: true });
      say("Video added. Nothing was sent to Sign-Speak.");
    } else {
      show(entry);
      say("Video saved.");
    }
  } catch (error) {
    say(`${error.message} Your video is still here to try again.`, "rose");
  } finally {
    sending = false;
    controls.forEach((b) => { b.disabled = false; });
  }
}

function okToLeave() {
  if (sending) { say("Wait until the video is saved.", "rose"); return false; }
  if (recording()) { say("Stop the recording first.", "rose"); return false; }
  if (pending) { say("Use or discard this video first.", "rose"); return false; }
  return true;
}
function view(name) {
  const changed = $(name).hidden;
  if (name === "new-view") $("new-view").insertBefore($("recorder"), $("write-row"));
  for (const id of ["home-view", "new-view", "entry-view", "trash-view", "export-view", "calendar-view", "tags-view", "settings-view"]) $(id).hidden = id !== name;
  if (name !== "home-view" && loading) loading("");
  const pages = { "btn-home": ["home-view", "entry-view"], "btn-calendar": ["calendar-view"], "btn-tags": ["tags-view"], "btn-trash": ["trash-view"], "btn-export-all": ["export-view"], "btn-settings": ["settings-view"] };
  for (const [button, names] of Object.entries(pages)) {
    if (names.includes(name)) $(button).setAttribute("aria-current", name === "entry-view" ? "true" : "page"); else $(button).removeAttribute("aria-current");
  }
  if (changed) window.scrollTo(0, 0);
}
function newEntry() {
  if (!okToLeave()) return;
  leave();
  $("video").pause();
  resetStage();
  say("");
  view("new-view");
  $("main").focus({ preventScroll: true });
  refreshList().catch((e) => say(e.message, "rose"));
}

/* ---------- One entry ---------- */
async function writeEntry() {
  if (!okToLeave()) return;
  $("btn-write").disabled = true;
  try {
    const entry = await post("/api/written-entries", {});
    $("search").value = tagFilter = "";
    resetStage();
    say("");
    show(entry);
    $("title").focus();
  } catch (error) { say(error.message, "rose"); } finally { $("btn-write").disabled = false; }
}

// Leaving an entry saves it in the background. Its words stay in drafts until the server has them.
function leave() {
  if (current && !problems.has(current.id)) flush(current.id);
  current = null;
}

// A reply that was read before a save finished is out of date, so ask again.
async function take(id, request) {
  while (true) {
    const mark = savesDone;
    const reply = await request();
    if (mark === savesDone) return reply;
    request = () => api(id ? "/api/entries/" + id : "/api/entries");
  }
}
const savedElsewhere = (entry) => !drafts.has(entry.id) && entry.rev !== boxRev;
function update(entry, refill = false) {
  refill = refill || savedElsewhere(entry); // never leave older words in the box as if they were current
  current = entry;
  render(refill);
}

async function openEntry(id) {
  if (!okToLeave()) return;
  const mine = ++openEntry.count;
  try {
    const entry = await take(id, () => api("/api/entries/" + id));
    if (mine !== openEntry.count) return;
    if (current && current.id !== id) leave();
    resetStage();
    say("");
    show(entry);
  } catch (error) { say(error.message, "rose"); }
}
openEntry.count = 0;

function show(entry) {
  const changed = !current || current.id !== entry.id;
  const moved = !changed && savedElsewhere(entry);
  current = entry;
  view("entry-view");
  if (changed) {
    layOutVideo();
    $("main").focus({ preventScroll: true });
  }
  render(changed || moved);
  refreshList().catch(() => {});
  if (entry.job && entry.job.state === "running") poll(entry.id);
}

// An entry with a video shows it and the translation; one without offers to add a video.
function layOutVideo() {
  const e = current;
  shownVideo = e.video || "";
  $("video-problem").hidden = true;
  $("video-card").hidden = $("translation-card").hidden = !e.video;
  $("add-video").hidden = Boolean(e.video);
  $("video-added").hidden = !e.video_added;
  if (e.video_added) $("video-added").textContent = `Added ${when(e.video_added)}`;
  $("text").placeholder = e.video ? "Write your journal entry, or translate your video and the English appears here." : "Write your journal entry.";
  if (e.video) $("video").src = "/video/" + e.id;
  else { $("video").removeAttribute("src"); $("video").load(); }
  setSpeed(1);
  openRecorder(false);
}

function openRecorder(open) {
  $("btn-add-video").hidden = $("add-about").hidden = open;
  $("add-slot").hidden = !open;
  $("columns").classList.toggle("solo", !current.video && !open);
  if (!open) return;
  $("add-slot").insertBefore($("recorder"), $("btn-add-cancel"));
  stageState("empty");
  $("add-video").scrollIntoView({ block: "nearest" });
  $("btn-camera").focus({ preventScroll: true });
}
function cancelAddVideo() {
  if (!okToLeave()) return;
  resetStage();
  openRecorder(false);
  say("");
  $("btn-add-video").focus();
}

function render(refill) {
  const e = current;
  const running = Boolean(e.job && e.job.state === "running");
  $("entry-stand-in").hidden = !e.stand_in || !e.video;
  $("path").textContent = `${config.stand_in ? "data/stand-in" : "data"}/entries/${e.id}/entry.md`;
  if (refill) {
    const draft = drafts.get(e.id);
    $("title").value = draft ? draft.title : e.title;
    $("text").value = draft ? draft.text : e.transcript || "";
    base = draft ? draft.base : e.base || null;
    added = [...((draft || e).added || [])];
    boxRev = e.rev;
    asking = "";
    if (!draft) e.machine.forEach((m) => offered.delete(e.id + m.requested)); // nobody has cleared it here
  }
  fillFromMachine();
  if (refill) { saveResult(""); $("delete-box").hidden = $("date-box").hidden = $("tag-error").hidden = true; }
  renderDate();
  renderTags();
  $("btn-delete").disabled = running;
  if (running) $("delete-box").hidden = true;

  const chosen = $("model").value;
  $("model").replaceChildren(...config.models.map((m) => el("option", { value: m, textContent: m })));
  const free = config.models;
  // A stopped job comes first: the same model checks that job instead of starting a new one.
  const unfinished = (e.unfinished || []).find((m) => free.includes(m));
  const stopped = e.job && e.job.state === "failed" && free.includes(e.job.model) ? e.job.model : "";
  $("model").value = running ? e.job.model : refill && (unfinished || stopped) ? unfinished || stopped : free.includes(chosen) ? chosen : free.includes("iris.5.glance") ? "iris.5.glance" : free[0] || "";
  $("model").disabled = running;
  renderTranslateButton();

  renderProgress(running, unfinished);

  $("machine").replaceChildren(...newestFirst(e.machine).map((m) => {
    const box = el("div", { className: "result" + (m.stand_in ? " fake" : "") });
    box.append(el("p", { className: "small muted", textContent: `${m.stand_in ? "STAND-IN, not from Sign-Speak" : "Sign-Speak"} · ${m.model} · ${m.completed ? when(m.completed) : ""} · May be wrong` }));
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
  renderWords();
}

// Everything that changes when words are typed or saved. Leaves the rest of the page, and the focus, alone.
function renderWords() {
  $("markdown").textContent = current.markdown;
  // Another window may have added the video. Leave a recording under way alone.
  if ((current.video || "") !== shownVideo && !pending && !recording() && !sending) layOutVideo();
  renderSaveState();
  renderProblem();
  renderDraftNote();
}

const newestFirst = (results) => [...results].sort((a, b) => Date.parse(b.completed) - Date.parse(a.completed));

// Puts a finished translation in the text box, but never over words that are already there.
function fillFromMachine() {
  const e = current;
  const newest = newestFirst(e.machine)[0];
  if (!newest || !newest.text || offered.has(e.id + newest.requested)) return;
  if (e.transcript !== null && !arrived.has(e.id)) return;
  if (drafts.has(e.id) && base && !arrived.has(e.id)) return; // a draft that was cleared on purpose
  arrived.delete(e.id);
  offered.add(e.id + newest.requested);
  if ($("text").value.trim()) return;
  $("text").value = newest.text;
  base = newest.requested;
  if (drafts.has(e.id) || e.transcript !== null) keepDraft();
}

/* The date shown for an entry. The creation time is kept beside it. */
function renderDate() {
  setText("entry-date", new Date(current.date).toLocaleString([], { dateStyle: "full", timeStyle: "short" }));
  $("entry-created").hidden = current.date === current.created;
  setText("entry-created", `Created ${when(current.created)}`);
}
function askDate() {
  $("date-input").value = localMinute(current.date);
  $("date-error").hidden = true;
  $("btn-date-original").hidden = current.date === current.created;
  $("date-box").hidden = false;
  $("date-input").focus();
}
function localMinute(iso) {
  const d = new Date(iso), two = (n) => String(n).padStart(2, "0");
  return `${String(d.getFullYear()).padStart(4, "0")}-${two(d.getMonth() + 1)}-${two(d.getDate())}T${two(d.getHours())}:${two(d.getMinutes())}`;
}
function closeDate() {
  $("date-box").hidden = true;
  $("btn-date").focus();
}
async function saveDate(date) {
  const id = current.id;
  try {
    if (date === "") throw new Error("Enter a full date and time.");
    const entry = await take(id, () => post(`/api/entries/${id}/date`, { date }));
    if (current && current.id === id) { update(entry); closeDate(); say("Date changed."); }
    refreshList().catch(() => {});
  } catch (error) { $("date-error").textContent = "✕ " + error.message; $("date-error").hidden = false; }
}

// The machine copy is read-only; this puts it in the text box, asking first if other words are there.
function editButtons(m) {
  const put = (text, from, also) => {
    $("text").value = text;
    base = from;
    added = also;
    asking = "";
    edited();
    render(false);
    focusText();
  };
  const button = (label, onclick, kind = "btn-secondary") => el("button", { type: "button", className: "btn " + kind, textContent: label, onclick });
  if (asking === m.requested) {
    const row = el("div", { className: "row" },
      button("Replace my journal entry", () => put(m.text, m.requested, []), "btn-danger"),
      button("Add to my journal entry", () => addResult(m)),
      button("Cancel", () => { asking = ""; render(false); focusText(); }, "btn-ghost"));
    return [el("p", { className: "small", textContent: "My journal entry already has other words. What should happen to them?" }), row];
  }
  return [button("Edit this translation", () => {
    if (!$("text").value.trim()) return put(m.text, m.requested, []);
    if (base === m.requested || words(m.text) === words($("text").value)) { base = m.requested; return focusText(); }
    asking = m.requested;
    render(false);
    document.querySelector("#machine .btn-danger").focus();
  }), addButton(m)];
}

// Optional: puts a translation after words written by hand. Never replaces them.
function addResult(m) {
  $("text").value = $("text").value.trimEnd() + "\n\n" + m.text;
  added = [...added.filter((a) => a !== m.requested), m.requested];
  asking = "";
  edited();
  render(false);
  focusText();
}
const isIn = (m) => ` ${words($("text").value)} `.includes(` ${words(m.text)} `);
function addButton(m) {
  const box = el("span", { className: "add-result" });
  box.dataset.result = m.requested;
  box.append(el("button", { type: "button", className: "btn btn-primary", textContent: "Add to my journal entry", onclick: () => addResult(m) }),
    el("span", { className: "small muted", textContent: "✓ In my journal entry" }));
  return box;
}
// Offered when the text was written by hand. Doing nothing leaves that text alone.
function renderAddButtons() {
  document.querySelectorAll(".add-result").forEach((box) => {
    const m = current.machine.find((r) => r.requested === box.dataset.result);
    const own = Boolean(m && !base && $("text").value.trim());
    box.hidden = !own;
    if (!own) return;
    const [button, note] = box.children;
    button.hidden = isIn(m);
    note.hidden = !button.hidden;
  });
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
  setText("changes-count", `Compared with ${current.stand_in ? "the stand-in translation" : "Sign-Speak's translation"} by ${c.model}${c.completed ? ` from ${when(c.completed)}` : ""}: ${same ? "No changes" : `${n(c.removed)} removed, ${n(c.added)} added`}.` + (drafts.has(current.id) ? " This is from your last save. It updates when your changes are saved." : ""));
  $("changes-text").hidden = $("changes-key").hidden = same;
  $("changes-text").replaceChildren(...c.parts.flatMap(([op, text]) => [el({ removed: "del", added: "ins" }[op] || "span", { textContent: text }), " "]));
}

const words = (text) => text.trim().split(/\s+/).join(" ");
// Words written by hand (no base) are never called a draft, even if a translation says the same.
const machineDraft = () => base && $("text").value.trim() && [...current.machine].sort((a, b) => (b.requested === base) - (a.requested === base)).find((m) => words(m.text) === words($("text").value));

function renderDraftNote() {
  const draft = machineDraft();
  $("draft-note").hidden = !draft;
  renderAddButtons();
  const parts = draft ? [] : current.machine.filter((m) => added.includes(m.requested) && isIn(m));
  if (parts.length) $("draft-note").hidden = false;
  if (parts.length) setText("draft-note", `Part of this text is ${parts[0].stand_in ? "a STAND-IN translation, not from Sign-Speak" : `Sign-Speak's translation (${parts.map((m) => m.model).join(", ")})`}, not edited. It may be wrong. Check it against your video.`);
  else setText("draft-note", draft ? `${draft.stand_in ? "STAND-IN draft, not from Sign-Speak." : `This is Sign-Speak's draft (${draft.model}).`} It may be wrong. Check it against your video, then make it your journal entry.` : "");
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
      : "Your journal entry was kept as it is. The new translation is below. " + (base ? "To add it to your journal entry, press Edit this translation." : "If you want it there too, press Add to my journal entry."));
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

function saveResult(text, kind = "", look = true) {
  $("save-result").className = "banner " + kind;
  $("save-result").textContent = text;
  $("save-result").hidden = !text;
  if (text && look) $("save-result").scrollIntoView({ block: "nearest" });
}

const clockTime = (date) => date.toLocaleTimeString([], { timeStyle: "short" });
function renderSaveState() {
  const id = current.id, dirty = drafts.has(id), at = current.edited && new Date(current.edited);
  const saved = !dirty && (at || current.transcript !== null) && (current.transcript || "") === $("text").value;
  setText("save-state", problems.has(id) ? "Not saved" : saving.has(id) ? "Saving…" : dirty ? "Unsaved changes" : !saved ? "Not saved yet"
    : !at ? "Saved" : `Saved at ${at.toDateString() === new Date().toDateString() ? clockTime(at) : when(at)}`);
  $("save-state").className = "badge " + (problems.has(id) ? "rose" : saved ? "green" : "amber");
}
function renderProblem() {
  const problem = problems.get(current.id), theirs = problem && problem.theirs;
  if (problem) saveResult(problem.text, "rose", false);
  else if ($("save-result").classList.contains("rose")) saveResult("");
  $("conflict").hidden = !theirs;
  if (theirs) {
    setText("conflict-title", theirs.title || "Untitled entry");
    setText("conflict-text", theirs.transcript || "(no text)");
  }
}
function renderTranslateButton() {
  const running = Boolean(current && current.job && current.job.state === "running");
  const model = $("model").value;
  setText("model-about", MODEL_ABOUT[model] ? `${MODEL_ABOUT[model]} (Sign-Speak's description)` : "");
  const check = isCheck();
  const again = Boolean(current && current.machine.length), same = resultsFrom(model) > 0;
  $("btn-translate").textContent = running ? "Translating…" : check ? "Check translation"
    : same ? "Translate again with this model" : again ? "Translate with this model too" : "Translate to English";
  $("btn-translate").disabled = running || Date.now() < pauseUntil || !(config.stand_in || config.key);
  // Pressing the button is the agreement, so this stays in view beside it.
  setText("notice-what", check ? "This only checks the job Sign-Speak already has. It does not send the video again."
    : same ? "You already have a translation from this model. Pressing this runs a new one and uses Sign-Speak credit again. Your earlier translation is kept. If they no longer have a copy of the video, it is sent again."
    : again ? "Pressing this has Sign-Speak translate this video with this model too, which uses more credit. If they no longer have a copy of the video, it is sent again."
    : "Pressing this sends this video to Sign-Speak.");
  setText("notice-terms", (check ? "They may keep the video already sent and train AI on it permanently, and this cannot be undone."
    : "They may keep it and train AI on it permanently, and this cannot be undone. By pressing, you confirm that you and everyone in the video agree."));
}
/* ---------- Automatic saving ----------
   Unsaved words are in drafts and in the browser's storage until the server confirms them.
   Each save names the versions it may replace, so older words never replace newer ones. */
const SAVE_AFTER = 1000, RETRY_AFTER = 5000; // milliseconds
const STORE = "asl-journal-draft/", tab = crypto.randomUUID(); // one copy per window
const saving = new Map(); // entry id -> the save under way
const problems = new Map(); // entry id -> { text, theirs }, why the last save failed
const unkept = new Set(); // drafts the browser's storage refused
const timers = new Map();
let savesDone = 0;

function store(id) {
  const draft = drafts.get(id);
  unkept.delete(id);
  try {
    if (draft) localStorage.setItem(`${STORE}${id}/${tab}`, JSON.stringify({ ...draft, at: Date.now() }));
    else localStorage.removeItem(`${STORE}${id}/${tab}`);
  } catch { if (draft) unkept.add(id); }
}

// Brings back words that an earlier page could not save. Only for entries that are here now.
function adoptStored(ids) {
  try {
    const found = Object.keys(localStorage).filter((k) => k.startsWith(STORE)).flatMap((key) => {
      try { return [{ key, id: key.split("/")[1], ...JSON.parse(localStorage.getItem(key)) }]; } catch { return []; }
    }).sort((a, b) => b.at - a.at);
    for (const { key, id, title, text, base: from, added: more, parents } of found) {
      if (!ids.has(id) || drafts.has(id) || typeof title !== "string" || typeof text !== "string" || !Array.isArray(parents)) continue;
      drafts.set(id, { title, text, base: from || null, added: Array.isArray(more) ? more : [], parents });
      store(id);
      if (!unkept.has(id) && !key.endsWith(tab)) localStorage.removeItem(key);
    }
  } catch { /* no storage: nothing to bring back */ }
}

function keepDraft() {
  const id = current.id, old = drafts.get(id);
  drafts.set(id, { title: $("title").value, text: $("text").value, base, added, parents: old ? old.parents : [boxRev] });
  store(id);
  saveSoon(id, SAVE_AFTER);
}
function saveSoon(id, wait) {
  clearTimeout(timers.get(id));
  timers.set(id, setTimeout(() => flush(id), wait));
}

function edited() {
  if (!current) return;
  keepDraft();
  if (!problems.has(current.id)) saveResult("");
  renderSaveState();
  renderDraftNote();
}

// Saves one entry, one request at a time. Resolves when there is nothing left to send or it failed.
async function flush(id) {
  clearTimeout(timers.get(id));
  if (saving.has(id)) {
    await saving.get(id);
    return drafts.has(id) && !problems.has(id) ? flush(id) : undefined;
  }
  const waiting = problems.get(id);
  if (!drafts.has(id) || (waiting && waiting.theirs)) return;
  const work = send(id);
  saving.set(id, work);
  if (current && current.id === id) renderSaveState();
  await work;
}

async function send(id) {
  const draft = drafts.get(id), rev = crypto.randomUUID();
  const sent = { title: draft.title, text: draft.text, base: draft.base, added: draft.added };
  const parents = [...draft.parents];
  draft.parents.push(rev); // if no answer comes, this save may still have worked
  store(id);
  let entry = null, problem = null;
  try {
    entry = await post(`/api/entries/${id}/save`, { ...sent, parents, rev });
  } catch (error) {
    // Only a refusal is certain. A server error can come after the words were written.
    if (error.status && error.status < 500) draft.parents.splice(draft.parents.indexOf(rev), 1);
    problem = { text: `✕ Not saved. ${error.message} ` + (unkept.has(id) ? "Your words are still on this page. Do not close it."
      : "Your words are kept in this browser" + (error.status && error.status < 500 ? "." : ", and saving is tried again every few seconds.")) };
    if (error.status === 412) {
      problem.theirs = await api("/api/entries/" + id).catch(() => null);
      problem.text = "✕ Not saved. This entry was changed in another window or outside the app. Nothing was replaced. Choose what to keep below.";
    } else if (error.status === 423) problem.text = "✕ Not saved. The journal is locked. Your words are kept in this browser and saved when you unlock it.";
    else if (error.status === 404) problem.text = "✕ Not saved. This entry was deleted or moved. Your words are kept in this browser. Restore the entry from Deleted entries to save them.";
    if (!error.status || error.status >= 500 || (error.status === 412 && !problem.theirs)) saveSoon(id, RETRY_AFTER);
  }
  saving.delete(id);
  const here = current && current.id === id, now = drafts.get(id);
  if (entry) {
    savesDone++;
    problems.delete(id);
    if (now.title === sent.title && now.text === sent.text && now.base === sent.base && now.added === sent.added) drafts.delete(id);
    else { now.parents = [entry.rev]; saveSoon(id, SAVE_AFTER); } // typed meanwhile
    store(id);
    if (here) { current = { ...current, ...entry, job: current.job }; boxRev = entry.rev; }
    const item = entries.find((e) => e.id === id);
    if (item) Object.assign(item, { title: entry.title, text: entry.transcript || "", saved: entry.transcript !== null });
  } else {
    const before = problems.get(id);
    problems.set(id, problem);
    if (!here && (!before || before.text !== problem.text)) say(problem.text, "rose");
  }
  if (here) renderWords();
  renderList();
}

function resolveConflict(choice) {
  const id = current.id, theirs = problems.get(id).theirs;
  problems.delete(id);
  if (choice === "saved") {
    drafts.delete(id);
    store(id);
    update(theirs, true);
  } else {
    if (choice === "both") $("text").value = $("text").value.trimEnd() + "\n\n" + (theirs.transcript || "");
    drafts.get(id).parents = [theirs.rev];
    keepDraft();
    flush(id);
    renderWords();
  }
  renderList();
  focusText();
}

// The Save button: saves at once, and also saves a machine draft nobody has edited.
async function save() {
  if (!current || $("btn-save").disabled) return;
  const id = current.id;
  if (problems.has(id) && problems.get(id).theirs) return $("conflict").scrollIntoView({ block: "nearest" });
  $("btn-save").disabled = true;
  say("");
  keepDraft();
  try {
    await flush(id);
    if (current && current.id === id && !problems.has(id))
      saveResult(`✓ Journal entry saved at ${clockTime(new Date())} in ${$("path").textContent}${machineDraft() ? `. It is marked: ${current.stand_in ? "stand-in" : "Sign-Speak"} draft, not edited.` : ""}`, "green");
    else if (current && current.id === id) $("save-result").scrollIntoView({ block: "nearest" });
  } finally { $("btn-save").disabled = false; }
}

const resultsFrom = (model) => (current ? current.machine.filter((m) => m.chosen === model).length : 0);
const isCheck = () => Boolean(current && (current.unfinished || []).includes($("model").value));
let pauseUntil = 0; // a click meant for the old button must not start another translation

async function translate(event) {
  if (event && event.detail > 1) return; // the second half of a double-click
  const id = current.id;
  if ($("btn-translate").disabled) return;
  $("btn-translate").disabled = true;
  say("");
  try {
    const entry = await take(id, () => post(`/api/entries/${id}/translate`, { model: $("model").value, consent: !$("notice").hidden, check: isCheck(), stand_in: config.stand_in, seen: resultsFrom($("model").value) }));
    startedAt.delete(id);
    if (current && current.id === id) {
      update(entry);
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
      const entry = await take(id, () => api("/api/entries/" + id));
      misses = 0;
      const running = entry.job && entry.job.state === "running";
      if (current && current.id === id) {
        if (!running && entry.job && entry.job.state === "done") arrived.add(id);
        if (!running) { pauseUntil = Date.now() + 1500; setTimeout(renderTranslateButton, 1600); }
        update(entry, !running && entry.job && entry.job.state === "failed" && !drafts.has(id));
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

/* ---------- Delete an entry: moved to the trash folder, so it can be undone ---------- */
const titleOf = (e) => `“${e.title || "Untitled entry"}”`;
const dataFolder = () => (config.stand_in ? "data/stand-in" : "data");

function askDelete() {
  if (!okToLeave()) return;
  const e = current;
  $("delete-title").textContent = `Delete ${titleOf(e)} from ${when(e.date)}?`;
  $("delete-what").textContent = "This removes " + (e.video ? "the video" + (e.machine.length ? `, ${e.stand_in ? "the stand-in translation" : "Sign-Speak's translation"}` : "") + " and " : "")
    + `your journal text from your entries. The entry's folder moves to ${dataFolder()}/trash, so you can bring it back${config.trash_days ? ` within ${config.trash_days} days` : ""}.`;
  $("delete-remote").hidden = !e.video;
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
  if (!okToLeave()) return;
  const e = current;
  const buttons = ["btn-delete-both", "btn-delete-here", "btn-delete-cancel"];
  buttons.forEach((b) => { $(b).disabled = true; });
  try {
    await flush(e.id); // so the trash folder has the latest words
    if (drafts.has(e.id)) throw new Error("Your latest words could not be saved, so nothing was deleted.");
    $("video").removeAttribute("src"); // Windows cannot move a file that is playing
    $("video").load();
    const result = await post(`/api/entries/${e.id}/delete`, { at_sign_speak: atSignSpeak });
    if (current && current.id === e.id) openPage("home-view");
    say(`${titleOf(e)} was deleted from your entries. ` + (atSignSpeak ? "Sign-Speak confirmed its copy is deleted; they say the stored file is purged within 14 days. "
      : result.still_at_sign_speak ? "Sign-Speak still has its copy of the video. To delete that too, bring the entry back, then choose Delete here and at Sign-Speak. " : "")
      + `You can bring it back from Deleted entries. The entry is in ${dataFolder()}/trash/${e.id}. To remove it for good, use Empty trash there. `, "green");
    $("message").append(el("button", { type: "button", className: "btn btn-secondary", textContent: "Undo", onclick: () => undoDelete(e.id) }));
    refreshList().catch(() => {});
  } catch (error) {
    if (current && current.id === e.id) {
      if (e.video && !$("video").getAttribute("src")) $("video").src = "/video/" + e.id;
      if (atSignSpeak) { // that copy may be gone even though the entry could not be moved
        const now = await api("/api/entries/" + e.id).catch(() => null);
        if (now && current && current.id === e.id && now.uploaded !== current.uploaded) { current.uploaded = now.uploaded; render(false); askDelete(); }
      }
      $("delete-error").textContent = "✕ " + error.message;
      $("delete-error").hidden = false;
    } else say(error.message, "rose");
  } finally { buttons.forEach((b) => { $(b).disabled = false; }); }
}

async function undoDelete(id) {
  if (!okToLeave()) return;
  try {
    const entry = await post(`/api/entries/${id}/restore`, {});
    back(id);
    if (current && current.id !== id) leave();
    resetStage();
    show(entry);
    say("The entry is back.");
  } catch (error) { say(error.message, "rose"); }
}

// Words that were still unsaved when the entry was deleted elsewhere can be saved again now.
function back(id) {
  problems.delete(id);
  adoptStored(new Set([id]));
  flush(id);
}

/* ---------- Deleted entries: what is in the trash folder ---------- */
async function openTrash() {
  if (!okToLeave()) return;
  leave();
  $("video").pause();
  resetStage();
  say("");
  $("trash-folder").textContent = `${dataFolder()}/trash`;
  view("trash-view");
  $("main").focus({ preventScroll: true });
  trashBox("");
  $("trash-result").hidden = true;
  try { showTrash(await post("/api/trash/sweep", {})); refreshList(); } catch (error) { say(error.message, "rose"); }
}

async function refreshTrash() {
  showTrash(await api("/api/trash"));
}

let trash = { entries: [], days: 0 }; // what this page lists; only these can be emptied from here
const count = (n) => `${n} ${n === 1 ? "entry" : "entries"}`;
const day = (iso) => new Date(iso).toLocaleDateString([], { dateStyle: "medium" });

function showTrash(state) {
  trash = state;
  config.trash_days = state.days;
  $("trash-days").value = state.days;
  $("btn-empty").disabled = !state.entries.length;
  const notes = [];
  if ((state.removed || []).length) {
    state.removed.forEach(forgetDraft);
    notes.push(`${count(state.removed.length)} removed for good.` + (state.left_at_sign_speak ? ` Sign-Speak still has ${state.left_at_sign_speak === 1 ? "a copy of 1 video" : `copies of ${state.left_at_sign_speak} videos`}.` : ""));
  }
  (state.kept || []).forEach((k) => notes.push(`Kept in the trash: ${titleOf(k)}. ${k.reason}`));
  if (state.leftovers) notes.push(`Some files of ${count(state.leftovers)} could not be removed, probably because they are open in another program. Close them and open Deleted entries again. The app will finish removing them.`);
  if (state.unreadable) notes.push(`${state.unreadable === 1 ? "1 folder" : `${state.unreadable} folders`} in ${dataFolder()}/trash could not be read as an entry, so the app leaves it alone.`);
  if (notes.length) {
    $("trash-result").replaceChildren(...notes.map((text) => el("p", { textContent: text })));
    $("trash-result").className = "banner " + ((state.kept || []).length || state.leftovers || state.unreadable ? "amber" : "green");
    $("trash-result").hidden = false;
  }
  $("no-trash").hidden = state.entries.length > 0;
  $("trash").replaceChildren(...state.entries.map((e) => el("li", {},
    el("div", {}, e.title || "Untitled entry",
      el("span", { className: "small muted", textContent: `From ${when(e.date)} · ${e.video ? "Video" : "Written, no video"}` }),
      el("span", { className: "small muted", textContent: (e.deleted ? `Deleted ${when(e.deleted)}` : "Deletion date not recorded")
        + (!e.remove_on ? "" : e.uploaded ? " · Not removed automatically: a copy is still recorded at Sign-Speak" : ` · To be removed on ${day(e.remove_on)}`) })),
    el("button", { type: "button", className: "btn btn-secondary", textContent: "Restore", ariaLabel: `Restore ${titleOf(e)} from ${when(e.date)}`, onclick: (event) => restore(e, event.target) }))));
}

// Words of a removed entry must not stay behind in this browser either.
function forgetDraft(id) {
  clearTimeout(timers.get(id));
  drafts.delete(id);
  problems.delete(id);
  unkept.delete(id);
  try { Object.keys(localStorage).filter((k) => k.startsWith(`${STORE}${id}/`)).forEach((k) => localStorage.removeItem(k)); } catch { /* no storage */ }
}

// One confirmation box for both kinds of permanent removal. No title hides it.
function trashBox(title, lines = [], buttons = []) {
  $("trash-box").hidden = !title;
  if (!title) return;
  $("trash-box-title").textContent = title;
  $("trash-box-text").replaceChildren(...lines.map((text) => el("p", { textContent: text })));
  $("trash-box-buttons").replaceChildren(
    ...buttons.map(([textContent, onclick]) => el("button", { type: "button", className: "btn btn-danger", textContent, onclick })),
    el("button", { type: "button", id: "btn-trash-cancel", className: "btn btn-secondary", textContent: "Cancel", onclick: cancelTrashBox }));
  $("trash-box").scrollIntoView({ block: "nearest" });
  $("btn-trash-cancel").focus();
}
function cancelTrashBox() {
  const back = $(trashBox.from);
  trashBox("");
  $("trash-days").value = trash.days;
  back.focus();
}

const shown = (entries) => entries.map(({ id, deleted }) => ({ id, deleted }));
const whatGoes = (entries) => {
  const videos = entries.filter((e) => e.video).length;
  return `${videos ? `${videos === 1 ? "1 video" : `${videos} videos`} and all the text and translations` : "All the text"} in ${entries.length === 1 ? "this entry" : "these entries"} will be removed from this computer. This cannot be undone.`;
};

function askEmpty() {
  const { entries } = trash, there = entries.filter((e) => e.uploaded).length;
  trashBox.from = "btn-empty";
  const lines = [whatGoes(entries)];
  if (there) lines.push(`${count(there)} still ${there === 1 ? "has" : "have"} a copy recorded at Sign-Speak. If they do not confirm that a copy is deleted, that entry stays in the trash. If you remove here only, their copy stays, and this app can no longer delete it.`);
  trashBox(`Remove ${count(entries.length)} for good?`, lines, there
    ? [["Remove here and at Sign-Speak", () => changeTrash("/api/trash/empty", { listed: shown(entries), sign_speak: "delete" })],
      ["Remove here only", () => changeTrash("/api/trash/empty", { listed: shown(entries), sign_speak: "leave" })]]
    : [["Remove for good", () => changeTrash("/api/trash/empty", { listed: shown(entries), sign_speak: null })]]);
}

async function changeTrash(path, body) {
  const controls = [...$("trash-view").querySelectorAll("button, select")];
  controls.forEach((c) => { c.disabled = true; });
  $("trash-result").hidden = true;
  let next = body.days === undefined ? "trash-title" : "trash-days";
  try {
    const state = await post(path, body);
    trashBox("");
    showTrash(state);
    if (state.confirm) {
      $("trash-days").value = body.days;
      trashBox.from = "trash-days";
      trashBox(`Remove ${count(state.confirm.length)} for good now?`,
        [`${state.confirm.length === 1 ? "This entry was" : "These entries were"} deleted more than ${body.days} days ago: ${state.confirm.map(titleOf).join(", ")}.`, whatGoes(state.confirm)],
        [["Turn on and remove now", () => changeTrash(path, { days: body.days, confirmed: shown(state.confirm) })]]);
      next = "btn-trash-cancel";
    }
  } catch (error) {
    say(error.message, "rose");
    trashBox("");
    $("trash-days").value = trash.days;
  } finally {
    controls.forEach((c) => { c.disabled = false; });
    $("btn-empty").disabled = !trash.entries.length;
    $(next).focus();
  }
}

async function restore(e, button) {
  trashBox("");
  $("trash-days").value = trash.days;
  button.disabled = true;
  try {
    await post(`/api/entries/${e.id}/restore`, {});
    back(e.id);
    say(`${titleOf(e)} is back in your entries. `, "green");
    $("message").append(el("button", { type: "button", className: "btn btn-secondary", textContent: "Open it", onclick: () => openEntry(e.id) }));
    await Promise.all([refreshTrash(), refreshList()]);
    ($("trash").querySelector("button") || $("trash-title")).focus();
  } catch (error) { button.disabled = false; say(error.message, "rose"); }
}

/* ---------- Pages beside an entry ---------- */
function openPage(name) {
  if (!okToLeave()) return false;
  leave();
  $("video").pause();
  resetStage();
  say("");
  view(name);
  $("main").focus({ preventScroll: true });
  renderList();
  refreshList().catch((e) => say(e.message, "rose"));
  return true;
}

/* ---------- Password lock: the server refuses everything while locked; this covers the page ---------- */
const others = "BroadcastChannel" in window ? new BroadcastChannel("asl-journal-lock") : null; // this journal's other windows
if (others) others.onmessage = () => showLock();
const lockFile = () => `${dataFolder()}/lock.json`;

function showLock() {
  if (!$("lock-screen").hidden) return;
  // Nothing here is unsaved: load an empty page, so no words stay in it.
  if (!config.locked && !drafts.size && !pending && !recording() && !sending) { config.locked = true; return location.reload(); }
  config.locked = true;
  $("app").hidden = $("btn-new").hidden = $("message").hidden = true;
  $("video").pause();
  $("lock-file").textContent = lockFile();
  $("lock-screen").hidden = false;
  $("unlock-password").focus();
}
async function unlock() {
  const password = $("unlock-password").value;
  if (!password || $("btn-unlock").disabled) return;
  $("btn-unlock").disabled = true;
  $("unlock-error").hidden = true;
  try {
    await post("/api/unlock", { password });
    $("lock-screen").hidden = true;
    $("app").hidden = $("btn-new").hidden = false;
    await start();
    $("main").focus({ preventScroll: true });
  } catch (error) { $("unlock-error").textContent = "✕ " + error.message; $("unlock-error").hidden = false; }
  $("unlock-password").value = "";
  $("btn-unlock").disabled = false;
  if (!$("lock-screen").hidden) $("unlock-password").focus();
}
async function lockNow() {
  if (!okToLeave()) return;
  try {
    await Promise.all([...drafts.keys()].map((id) => flush(id)));
    if (drafts.size) throw new Error("Not locked yet: some words are not saved. Open the entry marked as not saved first.");
    await post("/api/lock", {});
    if (others) others.postMessage("locked");
    location.reload();
  } catch (error) { passwordResult("✕ " + error.message, "rose"); }
}
function passwordResult(text, kind) {
  $("password-result").textContent = text;
  $("password-result").className = "banner " + kind;
  $("password-result").hidden = !text;
}
function renderSettings() {
  const on = config.password;
  $("password-state").textContent = on ? "On" : "Off";
  $("password-state").className = "badge " + (on ? "green" : "");
  $("lock-row").hidden = $("current-row").hidden = $("password-remove").hidden = !on;
  $("password-form-title").textContent = on ? "Change the password" : "Turn the lock on";
  $("btn-password-set").textContent = on ? "Change password" : "Set password";
  $("settings-lock-file").textContent = lockFile();
}
async function changePassword(remove) {
  const now = $(remove ? "password-off" : "password-current").value, next = $("password-new").value;
  const buttons = [$("btn-password-set"), $("btn-password-off")];
  if (!remove && next !== $("password-again").value) return passwordResult("✕ The two new passwords are not the same. Nothing was changed.", "rose");
  const was = config.password;
  buttons.forEach((b) => { b.disabled = true; });
  try {
    await post("/api/password", remove ? { remove: true, current: now } : { new: next, current: was ? now : null });
    config.password = !remove;
    ["password-off", "password-current", "password-new", "password-again"].forEach((id) => { $(id).value = ""; });
    passwordResult(remove ? "✓ The password is removed. The journal opens without one." : was ? "✓ Password changed." : "✓ The lock is on. The journal stays open here until you lock it or restart the app.", "green");
    renderSettings();
  } catch (error) { passwordResult("✕ " + error.message, "rose"); }
  buttons.forEach((b) => { b.disabled = false; });
}

/* ---------- Tags ---------- */
// Every tag with how many entries have it. Differences in capitals do not count.
function tagCounts() {
  const counts = new Map();
  for (const t of entries.flatMap((e) => e.tags)) {
    const key = t.toLowerCase(), have = counts.get(key);
    counts.set(key, { name: have ? have.name : t, count: (have ? have.count : 0) + 1 });
  }
  return [...counts.values()].sort((a, b) => a.name.localeCompare(b.name));
}
function renderTags() {
  $("tags").replaceChildren(...current.tags.map((t) => el("li", {}, el("span", { textContent: t }),
    el("button", { type: "button", ariaLabel: `Remove the tag ${t}`, title: "Remove", textContent: "✕", onclick: () => changeTag({ remove: t }) }))));
  $("tag-names").replaceChildren(...tagCounts().map((t) => el("option", { value: t.name })));
}
async function changeTag(change) {
  const id = current.id;
  $("tag-error").hidden = true;
  try {
    const entry = await take(id, () => post(`/api/entries/${id}/tags`, change));
    if (current && current.id === id) { if (change.add) $("tag-input").value = ""; update(entry); $("tag-input").focus(); }
    await refreshList();
    if (current && current.id === id) renderTags();
  } catch (error) { $("tag-error").textContent = "✕ " + error.message; $("tag-error").hidden = false; }
}
const addTag = () => { if ($("tag-input").value.trim()) changeTag({ add: $("tag-input").value }); };
function renderAllTags() {
  const all = tagCounts();
  $("no-tags").hidden = all.length > 0;
  $("all-tags").replaceChildren(...all.map((t) => el("li", {}, el("button", { type: "button", onclick: () => showTag(t.name),
    ariaLabel: `${t.name}, ${count(t.count)}` }, t.name, el("span", { textContent: t.count })))));
}
function showTag(name) {
  if (!openPage("home-view")) return;
  tagFilter = name;
  $("search").value = "";
  renderList();
  const first = $("entries").querySelector("button");
  if (first) first.focus();
}

/* ---------- Calendar: one month, with the entries of the chosen day below it ---------- */
let month = null, chosenDay = ""; // the first of the month shown, and a day like 2026-12-31
const dayKey = (d) => localMinute(d).slice(0, 10);
const firstWeekday = () => { try { const l = new Intl.Locale(navigator.language); return ((l.getWeekInfo ? l.getWeekInfo() : l.weekInfo).firstDay) % 7; } catch { return 0; } };

function openCalendar() {
  if (!month) goToday(false);
  if (openPage("calendar-view")) renderCalendar();
}
function goToday(render = true) {
  const now = new Date();
  month = new Date(now.getFullYear(), now.getMonth(), 1);
  chosenDay = dayKey(now);
  if (render) renderCalendar();
}
function moveMonth(by) {
  month = new Date(month.getFullYear(), month.getMonth() + by, 1);
  chosenDay = "";
  renderCalendar();
}
function renderCalendar() {
  const byDay = new Map();
  for (const e of shownEntries()) { const key = dayKey(e.date); byDay.set(key, [...(byDay.get(key) || []), e]); }
  const filters = [tagFilter && `the tag “${tagFilter}”`, $("search").value.trim() && `“${$("search").value.trim()}”`].filter(Boolean);
  $("calendar-filter").hidden = !filters.length;
  $("calendar-filter-text").textContent = `Only entries that match ${filters.join(" and ")}.`;
  setText("month-name", month.toLocaleDateString([], { month: "long", year: "numeric" }));
  const start = firstWeekday(), at = new Date(month);
  at.setDate(1 - ((month.getDay() - start + 7) % 7));
  $("month").tHead.replaceChildren(el("tr", {}, ...[...Array(7)].map((_, i) => {
    const d = new Date(2023, 0, 1 + start + i); // January 1, 2023 was a Sunday
    return el("th", { scope: "col", abbr: d.toLocaleDateString([], { weekday: "long" }), textContent: d.toLocaleDateString([], { weekday: "short" }) });
  })));
  const focused = document.activeElement.dataset.day, rows = [], today = dayKey(new Date());
  do {
    rows.push(el("tr", {}, ...[...Array(7)].map(() => {
      const key = dayKey(at), found = byDay.get(key) || [], number = at.getDate(), inside = at.getMonth() === month.getMonth();
      const name = at.toLocaleDateString([], { dateStyle: "full" });
      at.setDate(number + 1);
      const cell = el("td", { className: [inside ? "" : "outside", key === today ? "today" : ""].join(" ").trim() });
      if (!inside) return cell;
      if (!found.length) { cell.append(el("span", { className: "day", textContent: number })); return cell; }
      const b = el("button", { type: "button", className: "day", ariaLabel: `${name}, ${count(found.length)}`, onclick: () => { chosenDay = key; renderCalendar(); } },
        String(number), el("span", { className: "dots", textContent: "●".repeat(Math.min(found.length, 3)) }));
      b.dataset.day = key;
      b.setAttribute("aria-pressed", String(key === chosenDay));
      cell.append(b);
      return cell;
    })));
  } while (at.getMonth() === month.getMonth() && rows.length < 6);
  $("month").tBodies[0].replaceChildren(...rows);
  if (focused) { const same = $("month").querySelector(`[data-day="${focused}"]`); if (same) same.focus(); }
  const found = byDay.get(chosenDay) || [];
  setText("day-name", chosenDay ? new Date(chosenDay + "T12:00").toLocaleDateString([], { dateStyle: "full" }) : byDay.size ? "Choose a day to see its entries." : "");
  $("day-entries").replaceChildren(...(chosenDay && !found.length ? [el("li", { className: "muted", textContent: "No entries on this day." })] : found.map((e) => el("li", {},
    el("button", { type: "button", onclick: () => openEntry(e.id) }, e.title || "Untitled entry",
      el("span", { textContent: new Date(e.date).toLocaleTimeString([], { timeStyle: "short" }) + (e.tags.length ? ` · ${e.tags.join(", ")}` : "") }))))));
}

/* ---------- Export and print ---------- */
let exporting = null; // the entry this was opened from, if any
const radio = (name) => document.querySelector(`input[name="${name}"]:checked`).value;

function openExport(entry) {
  if (!okToLeave()) return;
  exporting = entry && { id: entry.id, title: entry.title, date: entry.date };
  leave();
  $("video").pause();
  resetStage();
  say("");
  $("scope-one").hidden = !exporting;
  if (exporting) $("scope-one-name").textContent = `Only ${titleOf(exporting)}, ${when(exporting.date)}`;
  $("scope-all-name").textContent = `All entries (${entries.length})`;
  document.querySelector(`input[name="scope"][value="${exporting ? "one" : "all"}"]`).checked = true;
  $("export-result").hidden = true;
  $("btn-export-back").hidden = !exporting;
  renderExport();
  view("export-view");
  $("main").focus({ preventScroll: true });
  renderList();
}
function renderExport() { $("export-note").hidden = radio("kind") !== "complete"; }
function exportResult(kind, ...children) {
  $("export-result").className = "banner " + kind;
  $("export-result").replaceChildren(...children);
  $("export-result").hidden = false;
  $("export-result").scrollIntoView({ block: "nearest" });
}
// Exports what is saved, so the latest words are saved first.
async function exportIds() {
  const ids = radio("scope") === "one" ? [exporting.id] : null;
  await Promise.all([...drafts.keys()].map((id) => flush(id)));
  if (ids ? drafts.has(ids[0]) : drafts.size) throw new Error("Some words are not saved yet, so nothing was exported. Open the entry marked as not saved.");
  return ids;
}
async function runExport(work) {
  const buttons = [$("btn-export"), $("btn-print"), $("export-scope"), $("export-kind")];
  buttons.forEach((b) => { b.disabled = true; });
  exportResult("", "Preparing…");
  try { await work(await exportIds()); } catch (error) { exportResult("rose", "✕ " + error.message); } finally { buttons.forEach((b) => { b.disabled = false; }); }
}
const fileSize = (n) => n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.ceil(n / 1000)} KB`;
function closeExportResult() {
  $("export-result").hidden = true;
  $("btn-export").focus();
}
// Complete data can be very large, so nothing is built until the person continues.
const askExport = () => radio("kind") === "text" ? buildExport("text") : runExport(async (ids) => {
  const opened = exporting, about = await post("/api/export/size", { ids });
  if (opened !== exporting || $("export-view").hidden) return;
  const cancel = el("button", { type: "button", className: "btn btn-ghost", textContent: "Cancel", onclick: closeExportResult });
  exportResult("amber", el("p", {}, el("strong", { textContent: "Complete data can be very large." })),
    el("p", { textContent: `This download is about ${fileSize(about.size)}, with ${count(about.entries)} and ${about.videos || "no"} ${about.videos === 1 ? "video" : "videos"}.${about.videos ? " It can take a while. This computer needs free space for the file being prepared and for your download." : ""}` }),
    el("button", { type: "button", className: "btn btn-primary", textContent: "Continue", onclick: () => buildExport("complete", ids) }), " ", cancel);
  cancel.focus();
});
const buildExport = (kind, chosen) => runExport(async (ids) => {
  const file = await post("/api/export", { ids: chosen === undefined ? ids : chosen, kind });
  const size = fileSize(file.size);
  const download = () => {
    const link = el("a", { href: "/export/" + file.token, download: file.name });
    link.click();
    exportResult("green", `✓ ${file.name} (${size}) was handed to your browser. Look in its downloads.`);
  };
  if (!file.uncleaned.length) return download();
  exportResult("amber", el("p", { textContent: `The app could not clean ${file.uncleaned.length === 1 ? "this video" : "these videos"}, so the copy may contain location details: ${file.uncleaned.map((t) => `“${t}”`).join(", ")}.` }),
    el("button", { type: "button", className: "btn btn-secondary", textContent: "Download anyway", onclick: download }), " ",
    el("button", { type: "button", className: "btn btn-ghost", textContent: "Cancel", onclick: closeExportResult }));
});
const printText = () => runExport(async (ids) => {
  const texts = await post("/api/export/text", { ids });
  if (!texts.length) throw new Error("There are no entries to print.");
  $("print-area").replaceChildren(...texts.map((e) => el("article", {}, el("h1", { textContent: e.title }),
    el("p", { className: "print-date", textContent: new Date(e.date).toLocaleString([], { dateStyle: "full", timeStyle: "short" }) }),
    ...(e.tags.length ? [el("p", { className: "print-note", textContent: `Tags: ${e.tags.join(", ")}` })] : []),
    el("div", { className: "print-text", textContent: e.text }), ...e.notes.map((textContent) => el("p", { className: "print-note", textContent })))));
  document.body.classList.add("printing");
  $("export-result").hidden = true;
  window.print();
});
window.addEventListener("afterprint", () => { document.body.classList.remove("printing"); $("print-area").replaceChildren(); });

function setSpeed(value) {
  $("video").defaultPlaybackRate = $("video").playbackRate = value;
  document.querySelectorAll(".speed").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.speed) === value)));
}

/* ---------- Wiring ---------- */
$("btn-new").onclick = $("btn-first").onclick = newEntry;
$("btn-home").onclick = () => openPage("home-view");
$("btn-calendar-all").onclick = () => { $("search").value = tagFilter = ""; renderList(); $("btn-today").focus(); };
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
$("btn-date").onclick = askDate;
$("btn-date-save").onclick = () => saveDate($("date-input").value);
$("btn-date-original").onclick = () => saveDate(null);
$("btn-date-cancel").onclick = closeDate;
$("date-box").onkeydown = (e) => { if (e.key === "Escape") closeDate(); else if (e.key === "Enter" && e.target.id === "date-input") saveDate($("date-input").value); };
$("btn-delete").onclick = askDelete;
$("btn-trash").onclick = openTrash;
$("btn-calendar").onclick = openCalendar;
$("btn-month-back").onclick = () => moveMonth(-1);
$("btn-month-next").onclick = () => moveMonth(1);
$("btn-today").onclick = () => goToday();
$("calendar-view").onkeydown = (e) => { if (e.key === "PageUp" || e.key === "PageDown") { e.preventDefault(); moveMonth(e.key === "PageUp" ? -1 : 1); $("btn-month-back").focus(); } };
$("btn-tags").onclick = () => { if (openPage("tags-view")) renderAllTags(); };
$("btn-clear-tag").onclick = () => { tagFilter = ""; renderList(); $("search").focus(); };
$("btn-settings").onclick = () => { if (openPage("settings-view")) { passwordResult("", ""); renderSettings(); } };
$("btn-unlock").onclick = unlock;
$("btn-lock").onclick = lockNow;
$("btn-password-set").onclick = () => changePassword(false);
$("btn-password-off").onclick = () => changePassword(true);
const onEnter = (id, act) => { $(id).onkeydown = (e) => { if (e.key === "Enter") act(); }; };
onEnter("unlock-password", unlock);
onEnter("password-again", () => changePassword(false));
onEnter("password-off", () => changePassword(true));
$("btn-tag").onclick = addTag;
$("tag-input").onkeydown = (e) => { if (e.key === "Enter") addTag(); };
$("btn-export-all").onclick = () => openExport(null);
$("btn-export-entry").onclick = () => openExport(current);
$("btn-export-back").onclick = () => openEntry(exporting.id);
$("btn-export").onclick = askExport;
$("btn-print").onclick = printText;
$("export-kind").onchange = $("export-scope").onchange = () => { $("export-result").hidden = true; renderExport(); }; // a warning belongs to one choice
$("btn-empty").onclick = askEmpty;
$("trash-days").onchange = () => changeTrash("/api/trash/days", { days: Number($("trash-days").value), confirmed: [] });
$("trash-box").onkeydown = (e) => { if (e.key === "Escape") cancelTrashBox(); };
$("btn-write").onclick = writeEntry;
$("btn-add-video").onclick = () => openRecorder(true);
$("btn-add-cancel").onclick = cancelAddVideo;
$("search").oninput = renderList;
$("btn-clear-search").onclick = () => { $("search").value = ""; renderList(); $("search").focus(); };
$("btn-use-both").onclick = () => resolveConflict("both");
$("btn-use-mine").onclick = () => resolveConflict("mine");
$("btn-use-saved").onclick = () => resolveConflict("saved");
$("btn-delete-cancel").onclick = cancelDelete;
$("btn-delete-here").onclick = () => deleteEntry(false);
$("btn-delete-both").onclick = () => deleteEntry(true);
$("delete-box").onkeydown = (e) => { if (e.key === "Escape") cancelDelete(); };
$("title").oninput = $("text").oninput = edited;
$("btn-save").onclick = save;
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); save(); }
});
// Unsaved words are kept in the browser, so leaving is safe unless the browser refused to keep them.
window.addEventListener("beforeunload", (e) => { if (unkept.size || pending || recording()) e.preventDefault(); });
document.addEventListener("visibilitychange", () => { if (document.hidden) for (const id of drafts.keys()) if (!problems.has(id)) flush(id); });
window.addEventListener("pagehide", () => { for (const id of drafts.keys()) if (!problems.has(id)) flush(id); });
window.addEventListener("focus", async () => { // another window may have saved this entry
  const id = current && current.id;
  refreshList().catch(() => {});
  if (!id || drafts.has(id)) return;
  const entry = await take(id, () => api("/api/entries/" + id)).catch(() => null);
  if (entry && current && current.id === id && (savedElsewhere(entry) || entry.video !== current.video)) update(entry);
});

async function start() {
  try {
    config = await api("/api/config");
    $("mode").textContent = config.stand_in ? "STAND-IN MODE" : "Uses the Sign-Speak API";
    $("mode").classList.toggle("amber", config.stand_in);
    $("stand-in-banner").hidden = !config.stand_in;
    const old = config.build !== BUILD; // this page and that server do not understand each other
    $("old-server").hidden = !old;
    if (old) { $("app").hidden = $("btn-new").hidden = true; return; }
    if (config.locked) return showLock();
    $("key-banner").hidden = config.stand_in || config.key;
    $("notice").hidden = config.stand_in;
    await refreshList();
    adoptStored(new Set(entries.map((e) => e.id)));
    renderList();
    for (const id of drafts.keys()) {
      if (problems.has(id) && !problems.get(id).theirs) problems.delete(id); // it may only have been locked
      flush(id);
    }
  } catch (error) { say(error.message, "rose"); }
}
stageState("empty");
start();
