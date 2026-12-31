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
      ? `## Transcript (machine draft, not edited)\n\nSaved exactly as \`${r.model}\` wrote it. It may be wrong.` : "## My transcript";
    $("markdown").textContent = `# Journal entry\n\n[Original signed video](original${r.video.slice(r.video.lastIndexOf("."))})\n\n${heading}\n\n${$("text").value || "_Not written yet._"}\n\n## Machine transcript (unedited)\n\nMachine-made by \`${r.model}\`, Sign-Speak API, ${r.completed}. It may be wrong.\n\n${r.text.split("\n").map((l) => "> " + l).join("\n")}\n`;
  };
  $("text").oninput = markdown;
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
    markdown();
  };
}
