"use strict";
// Shows a saved result from result.js. Makes no network requests of its own.
const $ = (id) => document.getElementById(id);
const r = window.DEMO_RESULT;
if (r) {
  const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
  $("missing").hidden = true;
  $("demo").hidden = false;
  $("date").textContent = new Date(r.completed).toLocaleString([], { dateStyle: "long", timeStyle: "short" });
  $("model").textContent = r.model;
  $("video").src = r.video;
  const markdown = () => {
    const heading = $("text").value.trim() === r.text.trim()
      ? `## Journal entry (machine draft, not edited)\n\nSaved exactly as \`${r.model}\` wrote it. It may be wrong.` : "## My journal entry";
    $("markdown").textContent = `# Journal entry\n\n[Original signed video](original${r.video.slice(r.video.lastIndexOf("."))})\n\n${heading}\n\n${$("text").value || "_Not written yet._"}\n\n## Sign-Speak's translation (machine-made, unchanged)\n\nMachine-made by \`${r.model}\`, Sign-Speak API, ${r.completed}. It may be wrong.\n\n${r.text.split("\n").map((l) => "> " + l).join("\n")}\n`;
  };
  // Word-level difference from the machine draft (longest common subsequence).
  const diff = (a, b) => {
    const t = Array.from({ length: a.length + 1 }, () => new Array(b.length + 1).fill(0));
    for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--) t[i][j] = a[i] === b[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
    const out = [];
    for (let i = 0, j = 0; i < a.length || j < b.length;) {
      if (i < a.length && j < b.length && a[i] === b[j]) { out.push(["span", a[i++]]); j++; }
      else if (i < a.length && (j === b.length || t[i + 1][j] >= t[i][j + 1])) out.push(["del", a[i++]]);
      else out.push(["ins", b[j++]]);
    }
    return out;
  };
  const split = (text) => text.split(/\s+/).filter(Boolean).slice(0, 2000);
  const changes = () => {
    const parts = diff(split(r.text), split($("text").value));
    const count = (tag) => { const n = parts.filter((p) => p[0] === tag).length; return `${n} word${n === 1 ? "" : "s"}`; };
    const same = parts.every((p) => p[0] === "span");
    $("changes").hidden = !$("text").value.trim();
    $("changes-count").textContent = same ? "No changes yet. Edit the text above to see them here." : `Compared with Sign-Speak's translation: ${count("del")} removed, ${count("ins")} added.`;
    $("changes-text").replaceChildren(...parts.flatMap(([tag, text]) => {
      const node = document.createElement(tag);
      node.textContent = text;
      return [node, " "];
    }));
  };
  const update = () => { markdown(); changes(); };
  $("text").oninput = update;
  markdown();
  $("replay").onclick = () => {
    const parts = r.segments.length ? r.segments : [{ start: 0, end: 0, text: r.text }];
    const list = document.createElement("ul");
    list.className = "segments";
    for (const s of parts) {
      const b = document.createElement("button");
      const time = document.createElement("span");
      time.className = "time";
      time.textContent = mmss(s.start);
      const words = document.createElement("span");
      words.textContent = s.text;
      b.type = "button";
      b.title = "Go to this part of the video";
      b.append(time, words);
      b.onclick = () => { $("video").currentTime = s.start; };
      const li = document.createElement("li");
      li.append(b);
      list.append(li);
    }
    $("machine").replaceChildren(list);
    $("machine").hidden = false;
    if (!$("text").value) $("text").value = r.text;
    update();
  };
}
