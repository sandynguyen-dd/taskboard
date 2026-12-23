const $ = (id) => document.getElementById(id);
let filter = "";

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).error || msg; } catch (_) {}
    throw new Error(`${res.status} ${msg}`);
  }
  return res.status === 204 ? null : res.json();
}

function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), 3500);
}

async function guard(fn) {
  try { await fn(); } catch (e) { toast(e.message); }
}

async function refresh() {
  const [tasks, stats] = await Promise.all([
    api("/api/tasks" + (filter ? `?status=${filter}` : "")),
    api("/api/stats"),
  ]);
  const ul = $("tasks");
  ul.replaceChildren(...tasks.map(renderTask));
  $("empty").hidden = tasks.length > 0;
  $("stats").textContent = `${stats.open} open · ${stats.done} done`;
}

function renderTask(t) {
  const li = document.createElement("li");
  li.className = t.done ? "done" : "";
  const cb = document.createElement("input");
  cb.type = "checkbox";
  cb.checked = t.done;
  cb.onchange = () => guard(async () => {
    await api(`/api/tasks/${t.id}`, { method: "PATCH", body: JSON.stringify({ done: cb.checked }) });
    await refresh();
  });
  const span = document.createElement("span");
  span.textContent = t.title;  // textContent: no HTML injection
  const del = document.createElement("button");
  del.className = "del";
  del.title = "Delete";
  del.textContent = "×";
  del.onclick = () => guard(async () => {
    await api(`/api/tasks/${t.id}`, { method: "DELETE" });
    await refresh();
  });
  li.append(cb, span, del);
  return li;
}

$("add-form").onsubmit = (e) => {
  e.preventDefault();
  guard(async () => {
    const title = $("title").value.trim();
    if (!title) return;
    await api("/api/tasks", { method: "POST", body: JSON.stringify({ title }) });
    $("title").value = "";
    await refresh();
  });
};

$("filters").onclick = (e) => {
  if (!e.target.dataset || e.target.dataset.filter === undefined) return;
  filter = e.target.dataset.filter;
  document.querySelectorAll("#filters button").forEach((b) => b.classList.toggle("active", b === e.target));
  guard(refresh);
};

document.querySelectorAll("[data-chaos]").forEach((btn) => {
  btn.onclick = async () => {
    const out = $("chaos-out");
    const started = performance.now();
    out.textContent = `GET ${btn.dataset.chaos} …`;
    try {
      const data = await api(btn.dataset.chaos);
      out.textContent = `200 in ${Math.round(performance.now() - started)}ms → ${JSON.stringify(data)}`;
    } catch (e) {
      out.textContent = `${e.message} after ${Math.round(performance.now() - started)}ms`;
    }
  };
});

guard(async () => {
  const info = await api("/api/info");
  $("served-by").textContent = `${info.service} v${info.version} · pod ${info.pod}`;
  await refresh();
});
