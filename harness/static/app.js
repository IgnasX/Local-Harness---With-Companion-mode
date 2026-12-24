const $ = (id) => document.getElementById(id);

const state = {
  conversations: [],
  current: null,
  abort: null,
  genId: "",
  status: null,
  selectedModel: "",
  selectedBackend: "",
  selectedEndpoint: "",
  switching: false,
  fillingModels: false,
  pinBottom: true,
  pinning: false,
  userScroll: false,
  scrollRaf: 0,
  clockOffset: 0,
  pendingDelete: null,
  pendingAction: null,
  pendingRename: null,
  library: [],
  pendingAttachments: [],
};

function uid() {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
}

function loadStore() {
  try {
    return JSON.parse(localStorage.getItem("lh.conversations") || "[]");
  } catch {
    return [];
  }
}

function saveStore() {
  localStorage.setItem("lh.conversations", JSON.stringify(state.conversations));
}

function titleFrom(conv) {
  if (!conv) return "New chat";
  if (conv.title && String(conv.title).trim()) return String(conv.title).trim();
  const first = (conv.messages || []).find((m) => m.role === "user");
  if (!first) return "New chat";
  return messageText(first).trim().slice(0, 42) || "New chat";
}

function normalizeConv(conv) {
  const now = Date.now();
  return {
    id: conv.id || uid(),
    title: conv.title || "",
    created: conv.created || now,
    updated: conv.updated || now,
    messages: Array.isArray(conv.messages) ? conv.messages : [],
  };
}

async function persistChat(conv) {
  if (!conv || !conv.id) return;
  conv.updated = Date.now();
  try {
    await fetch("/api/library/" + encodeURIComponent(conv.id), {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(conv),
    });
  } catch {
    /* stay on localStorage if the archive is down */
  }
}

function ensureCurrent() {
  if (state.current) return state.current;
  const conv = normalizeConv({ id: uid(), messages: [] });
  state.conversations.unshift(conv);
  state.current = conv;
  saveStore();
  renderThreads();
  return conv;
}

function renderThreads() {
  const nav = $("threads");
  nav.innerHTML = "";
  const q = (($("channelFilter") && $("channelFilter").value) || "").toLowerCase().trim();
  const rows = q
    ? state.conversations.filter((c) => titleFrom(c).toLowerCase().includes(q))
    : state.conversations;
  if (!rows.length) {
    const empty = document.createElement("div");
    empty.className = "library-empty";
    empty.textContent = q ? "No matching channels." : "";
    if (q) nav.appendChild(empty);
  }
  for (const conv of rows) {
    const row = document.createElement("div");
    row.className = "thread-row";
    const b = document.createElement("button");
    b.type = "button";
    b.className = "thread-btn" + (state.current && conv.id === state.current.id ? " active" : "");
    b.textContent = titleFrom(conv);
    b.onclick = () => {
      state.current = conv;
      renderThreads();
      renderThread();
      $("sidebar").classList.remove("open");
    };
    const del = document.createElement("button");
    del.type = "button";
    del.className = "thread-del";
    del.setAttribute("aria-label", "Delete channel");
    del.title = "Delete";
    del.textContent = "×";
    del.onclick = (e) => {
      e.stopPropagation();
      askDelete(conv.id);
    };
    const ren = document.createElement("button");
    ren.type = "button";
    ren.className = "thread-ren";
    ren.setAttribute("aria-label", "Rename channel");
    ren.title = "Rename";
    ren.textContent = "✎";
    ren.onclick = (e) => {
      e.stopPropagation();
      askRename(conv.id);
    };
    row.appendChild(b);
    row.appendChild(ren);
    row.appendChild(del);
    nav.appendChild(row);
  }
}

function closeConfirm() {
  const act = state.pendingAction;
  const modal = $("confirmModal");
  if (modal) modal.hidden = true;
  state.pendingDelete = null;
  state.pendingAction = null;
  if (act && act.type === "bash") settleBash(act.id, false);
}

function openConfirm(opts) {
  $("confirmKicker").textContent = opts.kicker || "";
  $("confirmTitle").textContent = opts.title || "Confirm";
  $("confirmBody").textContent = opts.body || "";
  const code = $("confirmCode");
  if (code) {
    if (opts.code) {
      code.hidden = false;
      code.textContent = opts.code;
    } else {
      code.hidden = true;
      code.textContent = "";
    }
  }
  $("confirmYes").textContent = opts.yes || "OK";
  $("confirmYes").className = opts.danger ? "danger" : "new-chat";
  state.pendingAction = opts.action;
  $("confirmModal").hidden = false;
  $("confirmNo").focus();
}

function settleBash(id, allow) {
  if (!id) return;
  fetch("/api/bash/decide", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, allow: !!allow }),
  }).catch(() => {});
}

function askDelete(id) {
  const conv = state.conversations.find((c) => c.id === id);
  if (!conv) return;
  state.pendingDelete = id;
  openConfirm({
    kicker: "purge channel",
    title: "Delete this channel?",
    body: `Drop “${titleFrom(conv)}” from this machine. This cannot be undone.`,
    yes: "Delete",
    danger: true,
    action: { type: "delete", id },
  });
}

function askVault() {
  if (!state.current) return;
  openConfirm({
    kicker: "write vault",
    title: "Save this channel to the vault?",
    body: `Writes a markdown note under vault/chats/ on this computer so Obsidian can open it. Nothing is uploaded.`,
    yes: "Save",
    danger: false,
    action: { type: "vault" },
  });
}

function askPack() {
  openConfirm({
    kicker: "pack for USB",
    title: "Pack Traveller onto a zip?",
    body: "Builds a zip on this computer: saved channels, memory facts, config, and vault notes. Your browser then downloads that file locally so you can copy it to a stick. Nothing is sent to a server. On the other Linux box, click Unpack (or python3 -m harness unpack) then run init.",
    yes: "Pack",
    danger: false,
    action: { type: "pack" },
  });
}

function askUnpack() {
  openConfirm({
    kicker: "land the suitcase",
    title: "Unpack a Traveller zip?",
    body: "Restores saved channels, memory facts, and vault notes from a Pack zip onto this computer. Existing config.yaml is kept; a copy is written as config.from-pack.yaml. Nothing is uploaded. After that, run python3 -m harness init on a new machine.",
    yes: "Choose zip",
    danger: false,
    action: { type: "unpack" },
  });
}

async function runUnpack(file) {
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("could not read zip"));
    reader.readAsDataURL(file);
  });
  const b64 = String(dataUrl).split(",")[1] || "";
  if ($("mountHint")) $("mountHint").textContent = "unpacking…";
  const res = await fetch("/api/pack/unpack", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: file.name, data: b64 }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "unpack failed");
  try {
    const lib = await fetch("/api/library");
    const payload = await lib.json();
    for (const row of payload.chats || []) {
      if (state.conversations.some((c) => c.id === row.id)) continue;
      const one = await fetch("/api/library/" + encodeURIComponent(row.id));
      if (!one.ok) continue;
      state.conversations.push(normalizeConv(await one.json()));
    }
    state.conversations.sort((a, b) => (b.updated || 0) - (a.updated || 0));
    saveStore();
    renderThreads();
  } catch {
    /* local list still fine */
  }
  const bits = [
    `${data.chats || 0} channels`,
    `${data.memory || 0} memory`,
    `${data.vault || 0} notes`,
  ];
  if (data.config) bits.push("config kept aside");
  if ($("mountHint")) $("mountHint").textContent = "unpacked";
  openConfirm({
    kicker: "unpack landed",
    title: "Restored on this machine",
    body: bits.join(" · ") + ". On a new PC run python3 -m harness init so the endpoint matches that box.",
    yes: "OK",
    danger: false,
    action: { type: "noop" },
  });
}

async function runVaultExport() {
  if (!state.current) return;
  const res = await fetch("/api/vault/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(state.current),
  });
  const data = await res.json();
  if ($("mountHint")) $("mountHint").textContent = data.path ? "saved to vault" : (data.error || "vault fail");
}

function deleteChannel(id) {
  const conv = state.conversations.find((c) => c.id === id);
  if (!conv) return;
  if (state.abort && state.current && state.current.id === id) {
    state.abort.abort();
  }
  state.conversations = state.conversations.filter((c) => c.id !== id);
  if (state.current && state.current.id === id) {
    state.current = state.conversations[0] || null;
  }
  saveStore();
  fetch("/api/library/" + encodeURIComponent(id), { method: "DELETE" }).catch(() => {});
  closeConfirm();
  renderThreads();
  renderThread();
  if ($("libraryModal") && !$("libraryModal").hidden) openLibrary();
}

function closeRename() {
  const modal = $("renameModal");
  if (modal) modal.hidden = true;
  state.pendingRename = null;
}

function askRename(id) {
  const conv = state.conversations.find((c) => c.id === id);
  if (!conv) return;
  state.pendingRename = id;
  $("renameInput").value = conv.title || titleFrom(conv);
  $("renameModal").hidden = false;
  $("renameInput").focus();
  $("renameInput").select();
}

async function saveRename() {
  const id = state.pendingRename;
  if (!id) return;
  const title = ($("renameInput").value || "").trim().slice(0, 80);
  const conv = state.conversations.find((c) => c.id === id);
  if (conv) {
    conv.title = title;
    conv.updated = Date.now();
    saveStore();
    await persistChat(conv);
  } else {
    try {
      await fetch("/api/library/" + encodeURIComponent(id) + "/rename", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title }),
      });
    } catch {
      /* ignore */
    }
  }
  closeRename();
  renderThreads();
  if ($("libraryModal") && !$("libraryModal").hidden) openLibrary();
}

function formatWhen(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const y = d.getFullYear();
  const mo = String(d.getMonth() + 1).padStart(2, "0");
  const da = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${y}-${mo}-${da} ${hh}:${mm}`;
}

function formatBubbleTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const now = new Date(Date.now() - (state.clockOffset || 0));
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  if (d.toDateString() === now.toDateString()) return `${hh}:${mm}`;
  return formatWhen(ms);
}

function renderLibrary() {
  const list = $("libraryList");
  const q = (($("librarySearch") && $("librarySearch").value) || "").toLowerCase().trim();
  list.innerHTML = "";
  const rows = (state.library || []).filter((row) => {
    if (!q) return true;
    const blob = `${row.title || ""} ${row.preview || ""}`.toLowerCase();
    return blob.includes(q);
  });
  if (!rows.length) {
    const empty = document.createElement("div");
    empty.className = "library-empty";
    empty.textContent = q ? "No matching channels." : "No stored channels yet.";
    list.appendChild(empty);
    return;
  }
  for (const row of rows) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "library-item";
    const title = document.createElement("div");
    title.className = "lib-title";
    title.textContent = row.title || "New chat";
    const meta = document.createElement("div");
    meta.className = "lib-meta";
    meta.textContent = `${formatWhen(row.updated)} · ${row.count || 0} messages`;
    const preview = document.createElement("div");
    preview.className = "lib-preview";
    preview.textContent = row.preview || "Empty channel";
    b.appendChild(title);
    b.appendChild(meta);
    b.appendChild(preview);
    b.onclick = () => openFromLibrary(row.id);
    list.appendChild(b);
  }
}

async function openLibrary() {
  try {
    const res = await fetch("/api/library");
    const data = await res.json();
    state.library = data.chats || [];
  } catch {
    state.library = state.conversations.map((c) => ({
      id: c.id,
      title: titleFrom(c),
      updated: c.updated,
      count: (c.messages || []).length,
      preview: "",
    }));
  }
  $("libraryModal").hidden = false;
  renderLibrary();
  $("librarySearch").focus();
}

function closeLibrary() {
  $("libraryModal").hidden = true;
}

async function openFromLibrary(id) {
  let conv = state.conversations.find((c) => c.id === id);
  if (!conv) {
    try {
      const res = await fetch("/api/library/" + encodeURIComponent(id));
      if (!res.ok) return;
      conv = normalizeConv(await res.json());
      state.conversations.unshift(conv);
    } catch {
      return;
    }
  }
  state.current = conv;
  saveStore();
  closeLibrary();
  renderThreads();
  renderThread();
  $("sidebar").classList.remove("open");
}

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[c]));
}

function renderMd(src) {
  const fences = [];
  let text = String(src || "").replace(/```[^\n]*\n([\s\S]*?)```/g, (_, code) => {
    fences.push(`<pre><code>${escapeHtml(code)}</code></pre>`);
    return `\0F${fences.length - 1}\0`;
  });
  text = escapeHtml(text);
  text = text.replace(/^### (.+)$/gm, "<h3>$1</h3>");
  text = text.replace(/^## (.+)$/gm, "<h2>$1</h2>");
  text = text.replace(/^# (.+)$/gm, "<h1>$1</h1>");
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/(^|[^\w])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  text = text.replace(/`([^`]+)`/g, "<code>$1</code>");
  text = text.replace(/^\s*[-*] (.+)$/gm, "<li>$1</li>");
  text = text.replace(/(?:<li>.*<\/li>\n?)+/g, (m) => `<ul>${m}</ul>`);
  text = text.replace(/\n{2,}/g, "</p><p>");
  text = `<p>${text}</p>`;
  text = text.replace(/\0F(\d+)\0/g, (_, i) => fences[Number(i)] || "");
  return text;
}

function decorateCode(root) {
  if (!root) return;
  root.querySelectorAll("pre").forEach((pre) => {
    if (pre.parentElement && pre.parentElement.classList.contains("code-block")) return;
    const wrap = document.createElement("div");
    wrap.className = "code-block";
    pre.parentNode.insertBefore(wrap, pre);
    wrap.appendChild(pre);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "code-copy";
    btn.textContent = "Copy";
    btn.onclick = () => {
      navigator.clipboard.writeText(pre.innerText || "");
      btn.textContent = "Copied";
      setTimeout(() => {
        btn.textContent = "Copy";
      }, 1200);
    };
    wrap.appendChild(btn);
  });
}

function messageText(msg) {
  const c = msg && msg.content;
  if (typeof c === "string") return c;
  if (Array.isArray(c)) {
    return c.filter((p) => p && p.type === "text").map((p) => p.text || "").join("\n");
  }
  return "";
}

function catalogLabel(id) {
  if (!id) return "";
  const rows = catalogList(state.status || {});
  const hit = rows.find((m) => m.id === id && (!state.selectedBackend || m.provider === state.selectedBackend));
  if (hit && hit.label) return hit.label;
  const any = rows.find((m) => m.id === id);
  if (any && any.label) return any.label;
  return id;
}

function providerLabel(name) {
  return (
    {
      lmstudio: "LM Studio",
      bionic: "LM Studio Bionic",
      lemonade: "Lemonade",
      ollama: "Ollama",
      llamacpp: "llama.cpp",
      vllm: "vLLM",
    }[name] || name || "local"
  );
}

function backendRows(data) {
  const rows = data && data.backends;
  if (Array.isArray(rows) && rows.length) return rows;
  if (!data) return [];
  return [
    {
      provider: data.provider || "local",
      endpoint: data.endpoint,
      ok: data.ok,
      model: data.model,
      mounted: data.mounted,
      catalog: data.catalog || [],
      models: data.models || [],
    },
  ];
}

function formatTps(tps) {
  const n = Number(tps);
  if (!n || n <= 0) return "";
  return (n >= 100 ? n.toFixed(0) : n.toFixed(1)) + " tok/s";
}

function speedTitle(speed) {
  if (!speed) return "";
  const bits = [];
  if (speed.tokens) bits.push(speed.tokens + " tok");
  if (speed.elapsed_ms) bits.push((speed.elapsed_ms / 1000).toFixed(1) + " s");
  const tps = formatTps(speed.tps);
  if (tps) bits.push(tps);
  return bits.join(" · ");
}

function setMsgSpeed(wrap, speed) {
  if (!wrap) return;
  const label = formatTps(speed && speed.tps);
  const who = wrap.querySelector(".who");
  let el = who && who.querySelector(".who-speed");
  if (!label) {
    if (el) el.remove();
  } else if (who) {
    if (!el) {
      el = document.createElement("span");
      el.className = "who-speed";
      const time = who.querySelector(".who-time");
      who.insertBefore(el, time || null);
    }
    el.textContent = label;
    el.title = speedTitle(speed);
  }
  const bubbleEl = wrap.querySelector(".bubble");
  if (!bubbleEl) return;
  let foot = bubbleEl.querySelector(".msg-speed");
  if (!label) {
    if (foot) foot.remove();
    return;
  }
  if (!foot) {
    foot = document.createElement("div");
    foot.className = "msg-speed";
    const actions = bubbleEl.querySelector(".msg-actions");
    bubbleEl.insertBefore(foot, actions || null);
  }
  foot.textContent = speedTitle(speed);
  foot.title = "generation speed";
}

function setMsgModel(wrap, id) {
  if (!wrap) return;
  const who = wrap.querySelector(".who");
  if (!who) return;
  let el = who.querySelector(".who-model");
  if (!id) {
    if (el) el.remove();
    return;
  }
  if (!el) {
    el = document.createElement("span");
    el.className = "who-model";
    who.appendChild(el);
  }
  el.textContent = catalogLabel(id);
  el.title = id;
}

function realSteps(msg) {
  return ((msg && msg.steps) || []).filter((s) => s && s !== "thinking…");
}

function thinkLabelText(msg, live) {
  const steps = realSteps(msg);
  if (live) {
    if (steps.length) return steps[steps.length - 1];
    if (msg && msg.thinking) return "thinking…";
    return "thinking…";
  }
  if (steps.length && msg && msg.thinking) return `${steps.length} steps · thought`;
  if (steps.length === 1) return "1 step";
  if (steps.length) return `${steps.length} steps`;
  if (msg && msg.thinking) return "thought";
  return "thought";
}

function ensureThink(bubbleRoot, msg, live) {
  if (!bubbleRoot) return null;
  let box = bubbleRoot.querySelector(".think");
  if (!box) {
    box = document.createElement("details");
    box.className = "think";
    box.open = true;
    box.innerHTML = `<summary><span class="think-pulse" aria-hidden="true"></span><span class="think-label">thinking…</span></summary>
      <div class="think-body"><div class="think-text" hidden></div><ul class="timeline"></ul></div>`;
    box.querySelector("summary").addEventListener("click", () => {
      box.dataset.pinned = "1";
    });
    const md = bubbleRoot.querySelector(".md");
    bubbleRoot.insertBefore(box, md || bubbleRoot.firstChild);
  }
  box.classList.toggle("live", !!live);
  const label = box.querySelector(".think-label");
  if (label) label.textContent = thinkLabelText(msg, live);
  return box;
}

function fillThink(box, msg) {
  if (!box) return;
  const textEl = box.querySelector(".think-text");
  const thinking = (msg.thinking || "").trim();
  if (textEl) {
    textEl.hidden = !thinking;
    textEl.textContent = thinking;
  }
  const tl = box.querySelector(".timeline");
  if (tl) {
    tl.innerHTML = "";
    for (const step of realSteps(msg)) {
      const li = document.createElement("li");
      li.textContent = step;
      tl.appendChild(li);
    }
  }
  const label = box.querySelector(".think-label");
  if (label) label.textContent = thinkLabelText(msg, box.classList.contains("live"));
  if (box.classList.contains("live")) scrollThink(box);
}

function scrollThink(box) {
  if (!box) return;
  if (box.classList.contains("live") && !box.dataset.pinned) box.open = true;
  const body = box.querySelector(".think-body");
  const snap = () => {
    if (body) body.scrollTop = body.scrollHeight;
  };
  snap();
  requestAnimationFrame(snap);
}

function addThinkStep(box, msg, text) {
  if (!box || !text) return;
  if (text === "thinking…") {
    const label = box.querySelector(".think-label");
    if (label) label.textContent = "thinking…";
    scrollThink(box);
    return;
  }
  msg.steps = msg.steps || [];
  msg.steps.push(text);
  const tl = box.querySelector(".timeline");
  if (tl) {
    const li = document.createElement("li");
    li.textContent = text;
    tl.appendChild(li);
  }
  const label = box.querySelector(".think-label");
  if (label) label.textContent = text;
  scrollThink(box);
}

function addThinkText(box, msg, chunk) {
  if (!box || !chunk) return;
  msg.thinking = (msg.thinking || "") + chunk;
  const textEl = box.querySelector(".think-text");
  if (textEl) {
    textEl.hidden = false;
    textEl.textContent = msg.thinking;
  }
  const label = box.querySelector(".think-label");
  if (label && box.classList.contains("live")) label.textContent = "thinking…";
  scrollThink(box);
}

function finishThink(box, msg) {
  if (!box) return;
  box.classList.remove("live");
  const steps = realSteps(msg);
  const thinking = (msg.thinking || "").trim();
  if (!steps.length && !thinking) {
    box.remove();
    return;
  }
  const label = box.querySelector(".think-label");
  if (label) label.textContent = thinkLabelText(msg, false);
  if (!box.dataset.pinned) box.open = !messageText(msg);
}

function bubble(msg) {
  const role = msg.role;
  const text = messageText(msg);
  const extraClass = msg.error ? "error" : "";
  const attachments = msg.attachments;
  const wrap = document.createElement("article");
  wrap.className = "msg " + role + (extraClass ? " " + extraClass : "");
  wrap.innerHTML = `<div class="who"><span>${role === "user" ? "you" : "model"}</span></div>
    <div class="bubble ${extraClass || ""}"></div>`;
  if (role === "assistant") setMsgModel(wrap, msg.model);
  if (role === "assistant" && msg.speed) setMsgSpeed(wrap, msg.speed);
  if (msg.ts) {
    const t = document.createElement("span");
    t.className = "who-time";
    t.textContent = formatBubbleTime(msg.ts);
    t.title = formatWhen(msg.ts);
    wrap.querySelector(".who").appendChild(t);
  }
  const bubbleEl = wrap.querySelector(".bubble");
  if (attachments && attachments.length) {
    const files = document.createElement("div");
    files.className = "msg-files";
    for (const att of attachments) {
      if (att.images && att.images[0]) {
        const img = document.createElement("img");
        img.src = `data:${att.images[0].mime};base64,${att.images[0].data}`;
        img.alt = att.name || "attachment";
        files.appendChild(img);
      } else {
        const chip = document.createElement("span");
        chip.className = "pdf-chip";
        chip.textContent = att.name || "file";
        files.appendChild(chip);
      }
    }
    bubbleEl.appendChild(files);
  }
  const body = document.createElement("div");
  if (role === "assistant") {
    body.className = "md";
    body.innerHTML = renderMd(text || "");
    decorateCode(body);
  } else {
    body.textContent = text || "";
  }
  bubbleEl.appendChild(body);
  if (role === "assistant" && (realSteps(msg).length || (msg.thinking || "").trim())) {
    const box = ensureThink(bubbleEl, msg, false);
    fillThink(box, msg);
    box.open = false;
  }
  const actions = document.createElement("div");
  actions.className = "msg-actions";
  const copy = document.createElement("button");
  copy.type = "button";
  copy.textContent = "Copy";
  copy.onclick = () => navigator.clipboard.writeText(text || "");
  actions.appendChild(copy);
  if (role === "assistant") {
    const speak = document.createElement("button");
    speak.type = "button";
    speak.textContent = "Speak";
    speak.onclick = () => speakText(text || "");
    actions.appendChild(speak);
    const regen = document.createElement("button");
    regen.type = "button";
    regen.textContent = "Regen";
    regen.onclick = () => regenLast();
    actions.appendChild(regen);
  } else {
    const edit = document.createElement("button");
    edit.type = "button";
    edit.textContent = "Edit";
    edit.onclick = () => editLastUser();
    actions.appendChild(edit);
  }
  bubbleEl.appendChild(actions);
  return wrap;
}

function renderThread() {
  const root = $("thread");
  root.innerHTML = "";
  const conv = state.current;
  if (!conv || conv.messages.length === 0) {
    root.appendChild($("emptyTpl").content.cloneNode(true));
    return;
  }
  for (const msg of conv.messages) {
    root.appendChild(bubble(msg));
  }
  followThread(true);
  updateCtxMeter();
}

function nearBottom(el, slop) {
  return el.scrollHeight - el.scrollTop - el.clientHeight < (slop || 72);
}

function showJumpLatest(on) {
  const btn = $("jumpLatest");
  if (!btn) return;
  btn.hidden = !on;
}

function followThread(repin) {
  const el = $("thread");
  if (!el) return;
  if (repin) state.pinBottom = true;
  if (!state.pinBottom) {
    showJumpLatest(true);
    return;
  }
  showJumpLatest(false);
  state.pinning = true;
  const snap = () => {
    el.scrollTop = el.scrollHeight;
  };
  snap();
  if (state.scrollRaf) cancelAnimationFrame(state.scrollRaf);
  state.scrollRaf = requestAnimationFrame(() => {
    snap();
    state.scrollRaf = 0;
    state.pinning = false;
  });
}

function autosize() {
  const el = $("input");
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 180) + "px";
}

function catalogList(data) {
  const groups = backendRows(data);
  const out = [];
  for (const b of groups) {
    const rows = b.catalog && b.catalog.length
      ? b.catalog
      : (b.models || []).map((id) => ({ id, label: id, loaded: id === b.model }));
    for (const m of rows) {
      out.push({
        id: m.id || m,
        label: m.label || m.id || m,
        loaded: !!m.loaded,
        vision: !!m.vision,
        provider: b.provider,
        endpoint: b.endpoint,
      });
    }
  }
  if (out.length) return out;
  if (data && data.catalog && data.catalog.length) {
    return data.catalog.map((m) => ({
      id: m.id,
      label: m.label || m.id,
      loaded: !!m.loaded,
      vision: !!m.vision,
      provider: data.provider || "",
      endpoint: data.endpoint || "",
    }));
  }
  return ((data && data.models) || []).map((id) => ({ id, label: id, loaded: id === (data && data.model) }));
}

function modelValue() {
  return state.selectedModel || "";
}

function setModelDisabled(on) {
  const btn = $("modelBtn");
  if (btn) btn.disabled = on;
  if ($("backendBtn")) $("backendBtn").disabled = on;
  if ($("modelDd")) $("modelDd").classList.toggle("off", on);
  if ($("backendDd")) $("backendDd").classList.toggle("off", on);
  if (on) {
    closeModelList();
    closeBackendList();
  }
}

function closeModelList() {
  if ($("modelList")) $("modelList").hidden = true;
  if ($("modelDd")) $("modelDd").classList.remove("open");
}

function closeBackendList() {
  if ($("backendList")) $("backendList").hidden = true;
  if ($("backendDd")) $("backendDd").classList.remove("open");
}

function placeList(btn, list, minWidth) {
  const box = btn.getBoundingClientRect();
  list.style.left = Math.round(box.left) + "px";
  list.style.top = Math.round(box.bottom + 6) + "px";
  list.style.width = Math.round(Math.max(box.width, minWidth || 0)) + "px";
  list.hidden = false;
}

function openModelList() {
  const btn = $("modelBtn");
  const list = $("modelList");
  if (!btn || !list || state.switching) return;
  closeBackendList();
  placeList(btn, list, 280);
  $("modelDd").classList.add("open");
}

function openBackendList() {
  const btn = $("backendBtn");
  const list = $("backendList");
  if (!btn || !list || state.switching) return;
  closeModelList();
  placeList(btn, list, 160);
  $("backendDd").classList.add("open");
}

function pickModel(id, label, provider, endpoint) {
  state.selectedModel = id || "";
  if (provider) state.selectedBackend = provider;
  if (endpoint) state.selectedEndpoint = endpoint;
  if ($("modelBtn")) $("modelBtn").textContent = label || "— select —";
  if ($("backendBtn") && provider) $("backendBtn").textContent = providerLabel(provider);
  if ($("mountBtn")) $("mountBtn").disabled = !id || state.switching;
  closeModelList();
}

function pickBackend(provider, endpoint, { keepList } = {}) {
  state.selectedBackend = provider || "";
  state.selectedEndpoint = endpoint || "";
  if ($("backendBtn")) $("backendBtn").textContent = providerLabel(provider) || "backend";
  const rows = catalogList(state.status || {}).filter((m) => !provider || m.provider === provider);
  const mounted = rows.find((m) => m.loaded);
  const pick = mounted || rows[0];
  if (pick) pickModel(pick.id, pick.label, pick.provider, pick.endpoint);
  else pickModel("", "— select —", provider, endpoint);
  if (!keepList) closeBackendList();
}

async function switchBackend(provider, endpoint) {
  if (!provider || state.switching) return;
  pickBackend(provider, endpoint);
  state.switching = true;
  setModelDisabled(true);
  if ($("mountHint")) $("mountHint").textContent = "backend…";
  try {
    const res = await fetch("/api/backends/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, endpoint }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "backend switch failed");
    await refreshStatus();
  } catch (err) {
    if ($("mountHint")) $("mountHint").textContent = String(err.message || err);
  } finally {
    state.switching = false;
    setModelDisabled(false);
  }
}

function fillBackends(data) {
  const list = $("backendList");
  const btn = $("backendBtn");
  if (!list || !btn) return;
  const rows = backendRows(data);
  const current = state.selectedBackend || data.provider || (rows.find((b) => b.mounted) || rows[0] || {}).provider;
  list.innerHTML = "";
  if (!rows.length) {
    const empty = document.createElement("div");
    empty.className = "model-group";
    empty.textContent = "no backend up";
    list.appendChild(empty);
    btn.textContent = "backend";
    return;
  }
  for (const b of rows) {
    const opt = document.createElement("button");
    opt.type = "button";
    opt.className = "model-opt" + (b.provider === current ? " on" : "");
    opt.textContent = providerLabel(b.provider);
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = b.mounted ? `mounted ${b.model || ""}`.trim() : "idle";
    opt.appendChild(tag);
    opt.onclick = () => switchBackend(b.provider, b.endpoint);
    list.appendChild(opt);
  }
  if (!state.selectedBackend) {
    const hit = rows.find((b) => b.provider === current) || rows[0];
    state.selectedBackend = hit.provider;
    state.selectedEndpoint = hit.endpoint;
  }
  btn.textContent = providerLabel(state.selectedBackend || current);
}

function fillModels(data) {
  const list = $("modelList");
  const btn = $("modelBtn");
  if (!list || !btn) return;
  fillBackends(data);
  const rows = catalogList(data);
  const groups = backendRows(data);
  const pref = state.selectedBackend || data.provider;
  const mountedHere = rows.find((m) => m.loaded && (!pref || m.provider === pref));
  const mountedAny = rows.find((m) => m.loaded);
  const keepRow = mountedHere || rows.find((m) => m.id === state.selectedModel && m.provider === pref) || mountedAny;
  state.fillingModels = true;
  list.innerHTML = "";
  if (groups.length > 1) {
    for (const b of groups) {
      const head = document.createElement("div");
      head.className = "model-group";
      head.textContent = providerLabel(b.provider) + (b.mounted ? " · live" : "");
      list.appendChild(head);
      const mine = rows.filter((m) => m.provider === b.provider);
      if (!mine.length) {
        const empty = document.createElement("div");
        empty.className = "model-opt";
        empty.textContent = "no chat models";
        empty.style.cursor = "default";
        list.appendChild(empty);
        continue;
      }
      for (const m of mine) {
        const opt = document.createElement("button");
        opt.type = "button";
        opt.className = "model-opt" + (keepRow && m.id === keepRow.id && m.provider === keepRow.provider ? " on" : "");
        opt.textContent = m.label;
        const tag = document.createElement("span");
        tag.className = "tag";
        tag.textContent = (m.loaded ? "mounted" : "disk") + (m.vision ? " · vision" : "");
        opt.appendChild(tag);
        opt.onclick = () => pickModel(m.id, m.label, m.provider, m.endpoint);
        list.appendChild(opt);
      }
    }
  } else {
    const blank = document.createElement("button");
    blank.type = "button";
    blank.className = "model-opt" + (keepRow ? "" : " on");
    blank.textContent = rows.length ? "— select —" : "no model";
    blank.onclick = () => pickModel("", "— select —");
    list.appendChild(blank);
    for (const m of rows) {
      const opt = document.createElement("button");
      opt.type = "button";
      opt.className = "model-opt" + (keepRow && m.id === keepRow.id ? " on" : "");
      opt.textContent = m.label;
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = (m.loaded ? "mounted" : "disk") + (m.vision ? " · vision" : "");
      opt.appendChild(tag);
      opt.onclick = () => pickModel(m.id, m.label, m.provider, m.endpoint);
      list.appendChild(opt);
    }
  }
  if (keepRow) pickModel(keepRow.id, keepRow.label, keepRow.provider, keepRow.endpoint);
  else pickModel("", rows.length ? "— select —" : "no model", pref, data.endpoint);
  state.fillingModels = false;
}

function fillSpecs(s) {
  const root = $("specs");
  if (!root || !s) return;
  const gpu = s.gpu_kind === "igpu" && !s.vram_gb ? `${s.gpu} · shared` : `${s.gpu}${s.vram_gb ? " · " + s.vram_gb + " GB" : ""}`;
  const rows = [
    ["host", s.host],
    ["os", s.os],
    ["cpu", s.cpu],
    ["core", `${s.cores}C / ${s.threads}T @ ${Math.round(s.cpu_mhz || 0)} MHz`],
    ["ram", `${s.ram_used_gb} / ${s.ram_gb} GB`],
    ["swap", s.swap_gb ? `${s.swap_used_gb} / ${s.swap_gb} GB` : "none"],
    ["gpu", gpu],
    ["disk", `${s.disk_used_gb} / ${s.disk_gb} GB`],
    ["kern", `${s.arch} · ${s.kernel}`],
    ["fit", s.profile],
    ["ctx", ctxLabel()],
  ];
  root.innerHTML = "";
  for (const [k, v] of rows) {
    const dt = document.createElement("dt");
    dt.textContent = k;
    const dd = document.createElement("dd");
    dd.textContent = v || "—";
    dd.title = v || "";
    if (k === "ctx") dd.id = "ctxSpec";
    root.appendChild(dt);
    root.appendChild(dd);
  }
}

function contextWindow() {
  const n = Number(state.status && state.status.context_tokens);
  return n > 0 ? n : 4096;
}

function chatTokens(conv) {
  if (!conv) return 0;
  let chars = 0;
  for (const m of conv.messages || []) {
    chars += messageText(m).length;
    for (const a of m.attachments || []) {
      chars += String(a.text || "").length;
      chars += (a.images || []).length * 1000;
    }
  }
  return Math.ceil(chars / 4);
}

function ctxLabel() {
  const used = chatTokens(state.current);
  const cap = contextWindow();
  const pct = cap ? Math.min(100, Math.round((used / cap) * 100)) : 0;
  return `${pct}% · ${used} / ${cap}`;
}

function updateCtxMeter() {
  const used = chatTokens(state.current);
  const cap = contextWindow();
  const pct = cap ? Math.min(100, Math.round((used / cap) * 100)) : 0;
  const fill = $("ctxFill");
  const label = $("ctxLabel");
  const rail = $("ctxRail");
  if (fill) fill.style.width = pct + "%";
  if (label) label.textContent = `ctx ${pct}%`;
  if (rail) {
    rail.classList.toggle("warn", pct >= 70 && pct < 90);
    rail.classList.toggle("hot", pct >= 90);
    rail.title = `this chat is ${ctxLabel()} of the model window`;
  }
  const spec = $("ctxSpec");
  if (spec) {
    spec.textContent = ctxLabel();
    spec.classList.toggle("ctx-hot", pct >= 90);
  }
}

async function refreshStatus() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    state.status = data;
    $("liveDot").className = "dot " + (data.ok ? "ok" : "bad");
    const hw = data.hardware || {};
    fillSpecs(data.specs);
    if (data.clock && data.clock.epoch_ms) {
      state.clockOffset = Date.now() - data.clock.epoch_ms;
    }
    tickClock();
    $("hwLabel").textContent = `${(data.specs && data.specs.profile) || hw.profile || "?"} · ${hw.ram_gb || "?"} GB RAM`;
    const backends = backendRows(data);
    const liveNames = backends.map((b) => providerLabel(b.provider)).join(" · ");
    const mounted = catalogList(data).find((m) => m.loaded && (!state.selectedBackend || m.provider === state.selectedBackend))
      || catalogList(data).find((m) => m.loaded);
    $("serverHint").textContent = mounted
      ? `${providerLabel(mounted.provider || data.provider)} · ${mounted.id}\n${data.workspace}`
      : backends.length
        ? `backends up: ${liveNames}\nnothing mounted — pick a model`
        : "No local server on :1234 / :13305 / :11434. Start LM Studio or Lemonade, then refresh.";
    if (!state.switching) fillModels(data);
    updateCtxMeter();
    if (!state.abort && state.current) {
      const wraps = document.querySelectorAll("#thread .msg.assistant");
      const asst = (state.current.messages || []).filter((m) => m.role === "assistant");
      wraps.forEach((wrap, i) => {
        if (asst[i] && asst[i].model) setMsgModel(wrap, asst[i].model);
      });
    }
    if ($("mountHint") && !state.switching) {
      $("mountHint").textContent = mounted ? "mounted" : "idle";
    }
    if ($("ejectBtn")) $("ejectBtn").disabled = !mounted || state.switching;
    if ($("mountBtn")) $("mountBtn").disabled = state.switching || !modelValue();
    document.querySelectorAll(".step-btn").forEach((b) => {
      b.classList.toggle("on", Number(b.dataset.steps) === Number(data.max_steps || 8));
    });
  } catch {
    $("liveDot").className = "dot bad";
    $("serverHint").textContent = "UI server not reachable.";
  }
}

async function ejectModel() {
  if (state.switching) return;
  state.switching = true;
  setModelDisabled(true);
  if ($("ejectBtn")) $("ejectBtn").disabled = true;
  if ($("mountBtn")) $("mountBtn").disabled = true;
  if ($("mountHint")) $("mountHint").textContent = "ejecting…";
  try {
    const res = await fetch("/api/models/eject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "eject failed");
    if ($("mountHint")) $("mountHint").textContent = "idle";
    await refreshStatus();
  } catch (err) {
    if ($("mountHint")) $("mountHint").textContent = String(err.message || err);
  } finally {
    state.switching = false;
    setModelDisabled(false);
  }
}

async function mountModel(id) {
  if (!id || state.switching) return;
  state.switching = true;
  state.selectedModel = id;
  setModelDisabled(true);
  if ($("ejectBtn")) $("ejectBtn").disabled = true;
  if ($("mountBtn")) $("mountBtn").disabled = true;
  if ($("mountHint")) $("mountHint").textContent = "eject / mount…";
  try {
    const res = await fetch("/api/models/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: id,
        provider: state.selectedBackend || "",
        endpoint: state.selectedEndpoint || "",
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "switch failed");
    if ($("mountHint")) $("mountHint").textContent = "live";
    await refreshStatus();
  } catch (err) {
    if ($("mountHint")) $("mountHint").textContent = String(err.message || err);
  } finally {
    state.switching = false;
    setModelDisabled(false);
  }
}

function renderAttachStrip() {
  const strip = $("attachStrip");
  if (!strip) return;
  strip.innerHTML = "";
  if (!state.pendingAttachments.length) {
    strip.hidden = true;
    return;
  }
  strip.hidden = false;
  state.pendingAttachments.forEach((att, i) => {
    const chip = document.createElement("div");
    chip.className = "attach-chip";
    if (att.images && att.images[0]) {
      const img = document.createElement("img");
      img.src = `data:${att.images[0].mime};base64,${att.images[0].data}`;
      img.alt = att.name || "";
      chip.appendChild(img);
    }
    const nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = att.name || "file";
    chip.appendChild(nm);
    const x = document.createElement("button");
    x.type = "button";
    x.className = "x";
    x.textContent = "×";
    x.onclick = () => {
      state.pendingAttachments.splice(i, 1);
      renderAttachStrip();
    };
    chip.appendChild(x);
    strip.appendChild(chip);
  });
}

async function attachFiles(fileList) {
  const files = [...fileList];
  for (const file of files) {
    if (state.pendingAttachments.length >= 6) break;
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error("read failed"));
      reader.readAsDataURL(file);
    });
    const b64 = String(dataUrl).split(",")[1] || "";
    const res = await fetch("/api/attach", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: file.name, mime: file.type, data: b64 }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "attach failed");
    state.pendingAttachments.push(data);
  }
  renderAttachStrip();
  const needsVision = state.pendingAttachments.some((a) => a.images && a.images.length);
  if (needsVision) {
    const cat = catalogList(state.status || {});
    const mounted = cat.find((m) => m.loaded);
    const vis = cat.find((m) => m.vision);
    if (vis && (!mounted || !mounted.vision)) {
      if ($("mountHint")) $("mountHint").textContent = "vision model needed";
      pickModel(vis.id, vis.label, vis.provider, vis.endpoint);
      await mountModel(vis.id);
    }
  }
}

async function send(text) {
  const atts = state.pendingAttachments.slice();
  if (!text && !atts.length) return;
  const conv = ensureCurrent();
  conv.messages.push({ role: "user", content: text, attachments: atts, ts: Date.now() });
  state.pendingAttachments = [];
  renderAttachStrip();
  renderThread();
  saveStore();
  renderThreads();

  const assistant = { role: "assistant", content: "", steps: [], thinking: "", model: modelValue(), ts: Date.now() };
  conv.messages.push(assistant);
  renderThread();
  const wrapEl = $("thread").lastElementChild;
  const bubbleRoot = wrapEl && wrapEl.querySelector(".bubble");
  const mdNode = bubbleRoot && bubbleRoot.querySelector(".md");
  let thinkBox = ensureThink(bubbleRoot, assistant, true);
  scrollThink(thinkBox);
  followThread(true);

  $("sendBtn").disabled = true;
  $("stopBtn").hidden = false;
  const ac = new AbortController();
  state.abort = ac;
  state.genId = uid();

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: ac.signal,
      body: JSON.stringify({
        messages: conv.messages.filter(
          (m) => m.role === "user" || (m.role === "assistant" && messageText(m))
        ),
        model: modelValue(),
        provider: state.selectedBackend || "",
        endpoint: state.selectedEndpoint || "",
        agent: $("agentMode").checked,
        chat_id: conv.id,
        gen_id: state.genId,
        attachments: atts,
      }),
    });
    if (!res.ok || !res.body) {
      throw new Error(await res.text());
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let genStart = 0;
    let outChars = 0;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const part of parts) {
        const line = part.split("\n").find((l) => l.startsWith("data:"));
        if (!line) continue;
        let ev;
        try {
          ev = JSON.parse(line.slice(5).trim());
        } catch {
          continue;
        }
        if (ev.type === "gen") {
          if (ev.id) state.genId = ev.id;
        } else if (ev.type === "stopped") {
          addThinkStep(thinkBox, assistant, "stopped");
        } else if (ev.type === "model") {
          if (ev.model) {
            assistant.model = ev.model;
            setMsgModel(wrapEl, ev.model);
          }
        } else if (ev.type === "ask_bash") {
          openConfirm({
            kicker: "agent bash",
            title: "Run this command?",
            body: "Agent uplink wants a shell in the vault workspace. Hold to skip this call.",
            code: ev.command || "",
            yes: "Run",
            danger: true,
            action: { type: "bash", id: ev.id },
          });
        } else if (ev.type === "think") {
          if (ev.text) {
            if (!genStart) genStart = performance.now();
            outChars += ev.text.length;
          }
          thinkBox = ensureThink(bubbleRoot, assistant, true);
          addThinkText(thinkBox, assistant, ev.text || "");
          followThread();
        } else if (ev.type === "token") {
          if (ev.text) {
            if (!genStart) genStart = performance.now();
            outChars += ev.text.length;
          }
          assistant.content += ev.text || "";
          if (mdNode) {
            mdNode.innerHTML = renderMd(assistant.content);
            decorateCode(mdNode);
          }
          followThread();
        } else if (ev.type === "file") {
          if (!genStart) genStart = performance.now();
          outChars += String(ev.content || "").length;
          appendGeneratedFile(assistant, ev);
          if (mdNode) {
            mdNode.innerHTML = renderMd(assistant.content);
            decorateCode(mdNode);
          }
          followThread();
        } else if (ev.type === "done") {
          const elapsedMs = genStart ? Math.max(1, performance.now() - genStart) : Number(ev.elapsed_ms || 0);
          const tokens = Number(ev.tokens || 0) || Math.max(1, Math.round(outChars / 4));
          const tps = Number(ev.tps || 0) || (elapsedMs ? (tokens * 1000) / elapsedMs : 0);
          assistant.speed = {
            tps: Math.round(tps * 10) / 10,
            tokens,
            elapsed_ms: Math.round(elapsedMs),
            source: ev.source || "est",
          };
          if (ev.capped) {
            assistant.capped = true;
            assistant.content += "\n\n*(cut off at max_tokens — raise completion length, or load the model with a larger Ctx in Lemonade)*";
            if (mdNode) {
              mdNode.innerHTML = renderMd(assistant.content);
              decorateCode(mdNode);
            }
          }
          setMsgSpeed(wrapEl, assistant.speed);
        } else if (ev.type === "status") {
          thinkBox = ensureThink(bubbleRoot, assistant, true);
          addThinkStep(thinkBox, assistant, ev.text || "");
          followThread();
        } else if (ev.type === "error") {
          const text = ev.text || "error";
          assistant.content = assistant.content ? assistant.content + "\n\n" + text : text;
          assistant.error = true;
          if (mdNode) {
            mdNode.innerHTML = renderMd(assistant.content);
            decorateCode(mdNode);
          }
          if (bubbleRoot) bubbleRoot.parentElement.classList.add("error");
        }
      }
    }
    if (!assistant.content) assistant.content = "(empty reply)";
    if (mdNode) {
      mdNode.innerHTML = renderMd(assistant.content);
      decorateCode(mdNode);
    }
    if (!assistant.speed && (outChars || genStart)) {
      const elapsedMs = genStart ? Math.max(1, performance.now() - genStart) : 0;
      const tokens = Math.max(1, Math.round(outChars / 4));
      assistant.speed = {
        tps: elapsedMs ? Math.round(((tokens * 1000) / elapsedMs) * 10) / 10 : 0,
        tokens,
        elapsed_ms: Math.round(elapsedMs),
        source: "est",
      };
    }
    if (assistant.speed) setMsgSpeed(wrapEl, assistant.speed);
    finishThink(thinkBox, assistant);
    followThread();
    updateCtxMeter();
  } catch (err) {
    if (err.name !== "AbortError") {
      assistant.content = String(err.message || err);
      assistant.error = true;
      renderThread();
    } else {
      addThinkStep(thinkBox, assistant, "halted");
      finishThink(thinkBox, assistant);
    }
  } finally {
    state.abort = null;
    state.genId = "";
    $("sendBtn").disabled = false;
    $("stopBtn").hidden = true;
    saveStore();
    persistChat(conv);
    renderThreads();
  }
}

function appendGeneratedFile(assistant, ev) {
  const path = ev.path || "file";
  const body = String(ev.content || "").replace(/\n$/, "");
  let ticks = "```";
  while (body.includes(ticks)) ticks += "`";
  const ext = (path.split(".").pop() || "").toLowerCase();
  const lang = /^[a-z0-9]+$/.test(ext) ? ext : "";
  const action = ev.action || "wrote";
  assistant.content += `\n\n**${action} \`${path}\`**\n\n${ticks}${lang}\n${body}\n${ticks}\n`;
}

function markUserScroll() {
  state.userScroll = true;
}

$("thread").addEventListener("wheel", markUserScroll, { passive: true });
$("thread").addEventListener("touchmove", markUserScroll, { passive: true });
$("thread").addEventListener("pointerdown", (e) => {
  if (e.pointerType === "mouse" && e.button === 0) markUserScroll();
}, { passive: true });
$("thread").addEventListener("scroll", () => {
  const el = $("thread");
  if (state.userScroll) {
    state.pinBottom = nearBottom(el, 96);
    state.userScroll = false;
    showJumpLatest(!state.pinBottom);
    return;
  }
  if (state.pinning) return;
  state.pinBottom = nearBottom(el, 96);
  showJumpLatest(!state.pinBottom);
}, { passive: true });
if ($("jumpLatest")) {
  $("jumpLatest").onclick = () => followThread(true);
}

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("input").value.trim();
  if ((!text && !state.pendingAttachments.length) || state.abort) return;
  $("input").value = "";
  autosize();
  state.pinBottom = true;
  send(text);
});

$("input").addEventListener("input", autosize);
$("input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("form").requestSubmit();
  }
});

$("modelBtn").onclick = (e) => {
  e.stopPropagation();
  if (state.switching) return;
  if ($("modelList").hidden) openModelList();
  else closeModelList();
};
if ($("backendBtn")) {
  $("backendBtn").onclick = (e) => {
    e.stopPropagation();
    if (state.switching) return;
    if ($("backendList").hidden) openBackendList();
    else closeBackendList();
  };
}
document.addEventListener("click", (e) => {
  const dd = $("modelDd");
  const list = $("modelList");
  const bdd = $("backendDd");
  const blist = $("backendList");
  if (list && !list.hidden) {
    if (!(dd && dd.contains(e.target)) && !list.contains(e.target)) closeModelList();
  }
  if (blist && !blist.hidden) {
    if (!(bdd && bdd.contains(e.target)) && !blist.contains(e.target)) closeBackendList();
  }
});
$("attachBtn").onclick = () => $("fileInput").click();
$("fileInput").addEventListener("change", async () => {
  const files = $("fileInput").files;
  if (!files || !files.length) return;
  try {
    await attachFiles(files);
  } catch (err) {
    $("mountHint").textContent = String(err.message || err);
  }
  $("fileInput").value = "";
});
$("form").addEventListener("dragover", (e) => {
  e.preventDefault();
});
$("form").addEventListener("drop", async (e) => {
  e.preventDefault();
  if (e.dataTransfer && e.dataTransfer.files.length) {
    try {
      await attachFiles(e.dataTransfer.files);
    } catch (err) {
      $("mountHint").textContent = String(err.message || err);
    }
  }
});

$("mountBtn").onclick = () => {
  const id = modelValue();
  if (id) mountModel(id);
};
$("ejectBtn").onclick = () => ejectModel();

$("stepsHud").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-steps]");
  if (!btn) return;
  const n = Number(btn.dataset.steps);
  await fetch("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ max_steps: n }),
  });
  document.querySelectorAll(".step-btn").forEach((b) => b.classList.toggle("on", Number(b.dataset.steps) === n));
});

$("vaultBtn").onclick = () => askVault();
$("packBtn").onclick = () => askPack();

async function speakText(text) {
  if (!text) return;
  try {
    await fetch("/api/speak", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
  } catch {
    /* local TTS optional */
  }
}

function regenLast() {
  const conv = state.current;
  if (!conv || conv.messages.length < 2 || state.abort) return;
  const last = conv.messages[conv.messages.length - 1];
  const prev = conv.messages[conv.messages.length - 2];
  if (last.role !== "assistant" || prev.role !== "user") return;
  conv.messages.pop();
  const text = messageText(prev);
  const atts = prev.attachments || [];
  conv.messages.pop();
  state.pendingAttachments = atts.slice();
  renderAttachStrip();
  send(text);
}

function editLastUser() {
  const conv = state.current;
  if (!conv || !conv.messages.length || state.abort) return;
  let last = conv.messages[conv.messages.length - 1];
  if (last.role === "assistant") conv.messages.pop();
  last = conv.messages[conv.messages.length - 1];
  if (!last || last.role !== "user") return;
  conv.messages.pop();
  $("input").value = messageText(last);
  state.pendingAttachments = (last.attachments || []).slice();
  renderAttachStrip();
  autosize();
  saveStore();
  renderThreads();
  renderThread();
  $("input").focus();
}

$("newChat").onclick = () => {
  state.current = normalizeConv({ id: uid(), messages: [] });
  state.conversations.unshift(state.current);
  saveStore();
  persistChat(state.current);
  renderThreads();
  renderThread();
};

function closeMemory() {
  $("memoryModal").hidden = true;
}

function renderMemoryFacts(facts) {
  const root = $("memoryFacts");
  root.innerHTML = "";
  if (!facts.length) {
    const empty = document.createElement("div");
    empty.className = "library-empty";
    empty.textContent = "No durable facts yet. Say “remember that…” or pin one.";
    root.appendChild(empty);
    return;
  }
  for (const fact of facts) {
    const row = document.createElement("div");
    row.className = "fact-row";
    const body = document.createElement("p");
    const kind = document.createElement("span");
    kind.className = "kind";
    kind.textContent = fact.kind || "note";
    body.appendChild(kind);
    body.appendChild(document.createTextNode(fact.text || ""));
    const del = document.createElement("button");
    del.type = "button";
    del.className = "thread-del";
    del.textContent = "×";
    del.title = "Forget";
    del.onclick = async () => {
      await fetch("/api/memory/" + encodeURIComponent(fact.id), { method: "DELETE" });
      refreshMemory();
    };
    row.appendChild(body);
    row.appendChild(del);
    root.appendChild(row);
  }
}

function renderMemoryChats(chats) {
  const root = $("memoryChats");
  root.innerHTML = "";
  for (const row of chats || []) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "library-item";
    const title = document.createElement("div");
    title.className = "lib-title";
    title.textContent = row.title || "Untitled";
    const preview = document.createElement("div");
    preview.className = "lib-preview";
    preview.textContent = row.snippet || "";
    b.appendChild(title);
    b.appendChild(preview);
    b.onclick = () => {
      closeMemory();
      openFromLibrary(row.id);
    };
    root.appendChild(b);
  }
}

async function refreshMemory() {
  const q = (($("memorySearch") && $("memorySearch").value) || "").trim();
  try {
    if (q) {
      const res = await fetch("/api/memory/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ q, exclude: (state.current && state.current.id) || "" }),
      });
      const data = await res.json();
      renderMemoryFacts(data.facts || []);
      renderMemoryChats(data.chats || []);
    } else {
      const res = await fetch("/api/memory");
      const data = await res.json();
      renderMemoryFacts(data.facts || []);
      renderMemoryChats([]);
    }
  } catch {
    renderMemoryFacts([]);
    renderMemoryChats([]);
  }
}

async function pinMemory() {
  const text = (($("memoryInput") && $("memoryInput").value) || "").trim();
  if (!text) return;
  await fetch("/api/memory", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  $("memoryInput").value = "";
  refreshMemory();
}

function openMemory() {
  $("memoryModal").hidden = false;
  $("memorySearch").value = "";
  refreshMemory();
  $("memoryInput").focus();
}

$("libraryBtn").onclick = () => openLibrary();
$("memoryBtn").onclick = () => openMemory();
$("memoryClose").onclick = closeMemory;
$("memoryBackdrop").onclick = closeMemory;
$("memoryPin").onclick = pinMemory;
$("memoryInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    pinMemory();
  }
});
$("memorySearch").addEventListener("input", () => refreshMemory());
$("libraryClose").onclick = closeLibrary;
$("libraryBackdrop").onclick = closeLibrary;
$("librarySearch").addEventListener("input", renderLibrary);

$("renameYes").onclick = () => saveRename();
$("renameNo").onclick = closeRename;
$("renameBackdrop").onclick = closeRename;
$("renameInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    saveRename();
  }
});

function stopGeneration() {
  const id = state.genId;
  if (id) {
    fetch("/api/chat/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    }).catch(() => {});
  }
  if (state.abort) state.abort.abort();
  if (state.pendingAction && state.pendingAction.type === "bash") closeConfirm();
}

$("stopBtn").onclick = () => stopGeneration();
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && state.abort) {
    e.preventDefault();
    stopGeneration();
  }
});

$("confirmYes").onclick = () => {
  const act = state.pendingAction;
  if (act && act.type === "bash") {
    state.pendingAction = null;
    closeConfirm();
    settleBash(act.id, true);
    return;
  }
  closeConfirm();
  if (!act) return;
  if (act.type === "delete") deleteChannel(act.id);
  else if (act.type === "vault") runVaultExport();
  else if (act.type === "pack") window.location.href = "/api/pack";
  else if (act.type === "unpack") $("unpackInput").click();
};
$("unpackBtn").onclick = () => askUnpack();
$("channelFilter").addEventListener("input", renderThreads);
$("unpackInput").addEventListener("change", async () => {
  const file = $("unpackInput").files && $("unpackInput").files[0];
  $("unpackInput").value = "";
  if (!file) return;
  try {
    await runUnpack(file);
  } catch (err) {
    if ($("mountHint")) $("mountHint").textContent = String(err.message || err);
  }
});
$("confirmNo").onclick = closeConfirm;
$("confirmBackdrop").onclick = closeConfirm;
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if ($("confirmModal") && !$("confirmModal").hidden) closeConfirm();
  else if ($("renameModal") && !$("renameModal").hidden) closeRename();
  else if ($("libraryModal") && !$("libraryModal").hidden) closeLibrary();
  else if ($("memoryModal") && !$("memoryModal").hidden) closeMemory();
  else closeModelList();
});

$("menuBtn").onclick = () => $("sidebar").classList.toggle("open");

const VIEWS = ["city", "orbit", "clouds", "storm", "flash"];

function setView(name) {
  if (!VIEWS.includes(name)) name = "city";
  document.body.dataset.view = name;
  localStorage.setItem("lh.view", name);
  for (const btn of document.querySelectorAll(".view-btn")) {
    btn.classList.toggle("on", btn.dataset.view === name);
  }
}

$("views").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-view]");
  if (btn) setView(btn.dataset.view);
});

function tickClock() {
  const d = new Date(Date.now() - (state.clockOffset || 0));
  const y = d.getFullYear();
  const mo = String(d.getMonth() + 1).padStart(2, "0");
  const da = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  if ($("clockDate")) $("clockDate").textContent = `${y}-${mo}-${da}`;
  if ($("clockTime")) $("clockTime").textContent = `${hh}:${mm}:${ss}`;
}

function startDust() {
  const canvas = $("dust");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  let w = 0;
  let h = 0;
  const dots = Array.from({ length: 36 }, () => ({
    x: Math.random(),
    y: Math.random(),
    r: 0.4 + Math.random() * 1.4,
    s: 0.08 + Math.random() * 0.22,
    a: 0.12 + Math.random() * 0.35,
  }));
  function resize() {
    w = canvas.width = window.innerWidth;
    h = canvas.height = window.innerHeight;
  }
  function frame() {
    ctx.clearRect(0, 0, w, h);
    for (const d of dots) {
      d.y -= d.s / 900;
      if (d.y < -0.02) d.y = 1.02;
      ctx.beginPath();
      ctx.fillStyle = `rgba(255,255,255,${d.a})`;
      ctx.arc(d.x * w, d.y * h, d.r, 0, Math.PI * 2);
      ctx.fill();
    }
    requestAnimationFrame(frame);
  }
  resize();
  window.addEventListener("resize", resize);
  window.addEventListener("resize", () => {
    if ($("modelList") && !$("modelList").hidden) openModelList();
  });
  requestAnimationFrame(frame);
}

state.conversations = (loadStore() || []).map(normalizeConv);
state.current = state.conversations[0] || null;
renderThreads();
renderThread();
state.conversations.forEach((conv) => persistChat(conv));
refreshStatus();
setInterval(refreshStatus, 15000);
setView(localStorage.getItem("lh.view") || "city");
tickClock();
setInterval(tickClock, 1000);
startDust();
