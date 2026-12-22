// APEX remote. Every value from the laptop is put on the page as text (textContent), never as HTML.
"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const KEY = "apex-phone-token";
  let token = localStorage.getItem(KEY) || "";
  let openJob = null, since = 0, timer = null;

  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  // A QR code from the laptop carries the code after #pair= (never sent to any server); fill it in.
  const fromQr = /^#pair=([A-Za-z0-9-]{4,12})$/.exec(location.hash);
  if (fromQr) { $("pair-code").value = fromQr[1].toUpperCase(); history.replaceState(null, "", "/"); }

  async function api(path, body) {
    const opts = {method: body === undefined ? "GET" : "POST", headers: {}};
    if (token) opts.headers.Authorization = "Bearer " + token;
    if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    let res;
    try { res = await fetch(path, opts); } catch (e) { $("net").hidden = false; throw new Error("Can't reach APEX on the laptop."); }
    $("net").hidden = true;
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && path !== "/api/pair") { unpaired(); throw new Error("This phone needs pairing again."); }
    if (!res.ok) throw new Error(data.error || data.detail || ("Error " + res.status));
    return data;
  }

  function show(id) {
    for (const s of ["pair", "home", "job"]) $(s).hidden = s !== id;
    $("forget").hidden = id === "pair";
  }

  function unpaired() {
    token = ""; localStorage.removeItem(KEY); openJob = null; clearTimeout(timer); show("pair");
  }

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  const STATUS = {running: "Running", asking: "Needs your answer", done: "Done", failed: "Stopped with an error",
                  stopped: "Stopped"};

  // ── pairing ──
  $("pair-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("pair-error").textContent = "";
    try {
      const got = await api("/api/pair", {code: $("pair-code").value, name: $("pair-name").value});
      token = got.token; localStorage.setItem(KEY, token);
      $("pair-code").value = "";
      home();
    } catch (err) { $("pair-error").textContent = err.message; }
  });

  // ── jobs ──
  let modesLoaded = false;
  async function refreshJobs() {
    if (openJob || $("home").hidden) return;
    try {
      const data = await api("/api/jobs");
      if (!modesLoaded) {
        for (const m of data.modes) { const o = el("option", "", m.label); o.value = m.key; $("mode").append(o); }
        modesLoaded = true;
      }
      const list = $("jobs");
      list.replaceChildren();
      for (const j of data.jobs) {
        const li = el("li", j.status);
        li.append(el("div", "t", j.title), el("span", "chip " + j.status, STATUS[j.status] || j.status));
        li.append(el("div", "l", j.question ? "Asks: " + j.question.text : j.last));
        li.addEventListener("click", () => openDetail(j.id));
        list.append(li);
      }
      $("no-jobs").hidden = data.jobs.length > 0;
    } catch (err) { /* the banner says it */ }
    clearTimeout(timer); timer = setTimeout(refreshJobs, 2000);
  }

  $("task-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("task-error").textContent = "";
    try {
      const j = await api("/api/jobs", {task: $("task").value, mode: $("mode").value || null});
      $("task").value = "";
      openDetail(j.id);
    } catch (err) { $("task-error").textContent = err.message; }
  });

  async function openDetail(id) {
    openJob = id; since = 0;
    $("events").replaceChildren(); $("reply").hidden = true; $("question").hidden = true;
    show("job");
    pollDetail();
  }

  async function pollDetail() {
    if (!openJob) return;
    const id = openJob;
    try {
      const j = await api("/api/jobs/" + encodeURIComponent(id) + "?since=" + since);
      if (openJob !== id) return;
      $("job-title").textContent = j.title;
      $("job-status").textContent = STATUS[j.status] || j.status;
      $("job-status").className = "chip " + j.status;
      for (const ev of j.events) {
        const li = el("li"); li.append(el("b", "", ev.agent), document.createTextNode(ev.text)); $("events").append(li);
      }
      since = j.next;
      const q = j.question;
      $("question").hidden = !q;
      if (q) {
        $("q-text").textContent = q.text;
        $("q-confirm").hidden = q.kind !== "confirm";
        $("q-ask").hidden = q.kind === "confirm";
      }
      const over = !["running", "asking"].includes(j.status);
      $("stop").hidden = over;
      if (over) { $("reply").hidden = !j.reply; $("reply").textContent = j.reply; return; }
    } catch (err) { /* the banner says it */ }
    clearTimeout(timer); timer = setTimeout(pollDetail, 1500);
  }

  async function answer(text) {
    try { await api("/api/jobs/" + encodeURIComponent(openJob) + "/answer", {answer: text}); $("question").hidden = true; }
    catch (err) { alert(err.message); }
  }
  $("q-yes").addEventListener("click", () => answer("yes"));
  $("q-no").addEventListener("click", () => answer("no"));
  $("q-ask").addEventListener("submit", (e) => { e.preventDefault(); answer($("q-input").value); $("q-input").value = ""; });
  $("stop").addEventListener("click", async () => {
    if (!confirm("Stop this job?")) return;
    try { await api("/api/jobs/" + encodeURIComponent(openJob) + "/stop", {}); } catch (err) { alert(err.message); }
  });
  $("back").addEventListener("click", () => { openJob = null; home(); });

  // ── brief ──
  async function loadBrief(fresh) {
    const box = $("brief");
    box.replaceChildren(el("p", "muted", "Loading…"));
    try {
      const b = await api("/api/brief" + (fresh ? "?fresh=1" : ""));
      box.replaceChildren(el("p", "muted", "Made " + new Date(b.made * 1000).toLocaleString()));
      if (!b.sections.length) box.append(el("p", "", "Nothing scheduled and nothing waiting for you."));
      for (const s of b.sections) {
        box.append(el("h3", "", s.title));
        const ul = el("ul");
        for (const item of s.items) ul.append(el("li", "", item));
        box.append(ul);
      }
    } catch (err) { box.replaceChildren(el("p", "error", err.message)); }
  }
  $("brief-fresh").addEventListener("click", () => loadBrief(true));

  for (const t of document.querySelectorAll(".tab")) {
    t.addEventListener("click", () => {
      for (const o of document.querySelectorAll(".tab")) { o.classList.toggle("on", o === t); o.setAttribute("aria-selected", o === t); }
      $("tab-jobs").hidden = t.dataset.tab !== "jobs";
      $("tab-brief").hidden = t.dataset.tab !== "brief";
      if (t.dataset.tab === "brief") loadBrief(false);
    });
  }

  $("forget").addEventListener("click", async () => {
    if (!confirm("Unpair this phone? You'll need a new code from the laptop.")) return;
    try { await api("/api/forget", {}); } catch (err) { /* forget locally anyway */ }
    unpaired();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden || !token) return;
    if (openJob) pollDetail(); else refreshJobs();
  });

  function home() { show("home"); refreshJobs(); }
  if (token) home(); else show("pair");
})();
