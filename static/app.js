"use strict";
const $ = (id) => document.getElementById(id);
const drafts = new Map(); // entry id -> unsaved { title, text }
const polling = new Set();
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
    $("consent").checked = false;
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

  // Never replace something the person typed or saved.
  const draft = drafts.get(e.id);
  const newest = e.machine[e.machine.length - 1];
  const prefill = !draft && e.transcript === null && newest;
  if (refill || (prefill && !$("text").value)) {
    $("title").value = draft ? draft.title : e.title;
    $("text").value = draft ? draft.text : e.transcript !== null ? e.transcript : newest ? newest.text : "";
  }
  $("prefilled").hidden = !prefill;
  renderSaveState();

  const ran = new Set(e.machine.map((m) => m.requested));
  const chosen = $("model").value;
  $("model").replaceChildren(...config.models.map((m) => el("option", { value: m, textContent: m + (ran.has(m) ? " (done)" : ""), disabled: ran.has(m) })));
  const free = config.models.filter((m) => !ran.has(m));
  $("model").value = free.includes(chosen) ? chosen : free.includes("iris.5.glance") ? "iris.5.glance" : free[0] || "";
  $("translate-box").hidden = running || !free.length;
  renderTranslateButton();

  $("steps").hidden = !running || e.job.step === "deleting";
  if (running) {
    const items = [...$("steps").children];
    const at = items.findIndex((li) => li.dataset.step === e.job.step);
    items.forEach((li, i) => { li.className = i < at ? "done" : i === at ? "now" : ""; });
  }
  const failed = e.job && e.job.state === "failed";
  $("job-error").hidden = !failed;
  $("job-error").textContent = failed ? e.job.error : "";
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
    if (m.text) box.append(el("button", { type: "button", className: "btn btn-secondary", textContent: "Add to my transcript", onclick: () => {
      const old = $("text").value.trimEnd();
      $("text").value = old ? old + "\n\n" + m.text : m.text;
      edited();
      $("text").focus();
    } }));
    return box;
  }));
}

function renderSaveState() {
  const dirty = drafts.has(current.id), saved = current.transcript !== null;
  $("save-state").textContent = dirty ? "Unsaved changes" : saved ? "Saved ✓" : "Not saved yet";
  $("save-state").className = "badge " + (!dirty && saved ? "green" : "amber");
}
function renderTranslateButton() {
  $("btn-translate").disabled = !(config.stand_in || (config.key && $("consent").checked));
}
function edited() {
  if (!current) return;
  drafts.set(current.id, { title: $("title").value, text: $("text").value });
  renderSaveState();
}

async function save() {
  if (!current || $("btn-save").disabled) return;
  const id = current.id;
  const sent = { title: $("title").value, text: $("text").value };
  $("btn-save").disabled = true;
  try {
    const entry = await post(`/api/entries/${id}/save`, sent);
    const draft = drafts.get(id);
    if (draft && draft.title === sent.title && draft.text === sent.text) drafts.delete(id); // keep anything typed meanwhile
    if (current && current.id === id) { current = entry; render(false); say("Entry saved."); }
    refreshList().catch(() => {});
  } catch (error) { say(error.message, "rose"); } finally { $("btn-save").disabled = false; }
}

async function translate() {
  const id = current.id;
  $("btn-translate").disabled = true;
  try {
    const entry = await post(`/api/entries/${id}/translate`, { model: $("model").value, consent: $("consent").checked, stand_in: config.stand_in });
    if (current && current.id === id) { current = entry; render(false); }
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
        render(false);
        if (!running) say(entry.job && entry.job.state === "failed" ? "The translation did not finish. Your video is safe." : "Translation finished.", entry.job && entry.job.state === "failed" ? "rose" : "");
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
$("video").onerror = () => { $("video-problem").hidden = false; };
$("video").ontimeupdate = () => document.querySelectorAll(".segments button").forEach((b) =>
  b.classList.toggle("now", $("video").currentTime >= Number(b.dataset.start) && $("video").currentTime < Number(b.dataset.end)));
document.querySelectorAll(".speed").forEach((b) => { b.onclick = () => setSpeed(Number(b.dataset.speed)); });
$("consent").onchange = renderTranslateButton;
$("btn-translate").onclick = translate;
$("btn-delete-upload").onclick = deleteUpload;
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
    $("key-banner").hidden = config.stand_in || config.key;
    $("consent-label").hidden = config.stand_in;
    await refreshList();
  } catch (error) { say(error.message, "rose"); }
})();
