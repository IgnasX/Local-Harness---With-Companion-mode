const $ = (id) => document.getElementById(id);

const state = {
  catalog: null,
  moods: [],
  options: {},
  messages: [],
  abort: null,
  genId: "",
  status: null,
  selectedModel: "",
  selectedBackend: "",
  selectedEndpoint: "",
  switching: false,
  fillingModels: false,
  mood: "idle",
  clockOffset: 0,
  pendingAttachments: [],
};

function uid() {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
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

function loadOptions() {
  try {
    return JSON.parse(localStorage.getItem("nico.options") || "{}");
  } catch {
    return {};
  }
}

function saveOptions() {
  localStorage.setItem("nico.options", JSON.stringify(state.options));
}

function loadChat() {
  try {
    const raw = JSON.parse(localStorage.getItem("nico.chat") || "[]");
    return Array.isArray(raw) ? raw : [];
  } catch {
    return [];
  }
}

function saveChat() {
  const slim = state.messages.slice(-80).map((m) => {
    if (!m.attachments || !m.attachments.length) return m;
    return {
      ...m,
      attachments: m.attachments.map((a) => ({ name: a.name, kind: a.kind })),
    };
  });
  localStorage.setItem("nico.chat", JSON.stringify(slim));
}

function moodSrc(id) {
  const hit = state.moods.find((m) => m.id === id);
  return (hit && hit.src) || "/companion/moods/idle.jpg";
}

function setMood(id) {
  const valid = state.moods.some((m) => m.id === id) ? id : "idle";
  state.mood = valid;
  $("portrait").src = moodSrc(valid);
  $("moodChip").textContent = valid;
  const live = valid === "idle";
  $("portrait").parentElement.classList.toggle("live", live);
  const vid = $("idleVid");
  if (live) {
    vid.play().catch(() => {});
  } else {
    vid.pause();
  }
  document.querySelectorAll(".mood-cell").forEach((el) => {
    el.classList.toggle("on", el.dataset.id === valid);
  });
}

function splitMood(raw) {
  const text = String(raw || "");
  const m = text.match(/^\s*MOOD:\s*([a-z0-9_-]*)/i);
  if (!m) {
    if (/^\s*$/.test(text) || /^\s*M(O(O(D(:.*)?)?)?)?$/i.test(text.trim())) {
      return { mood: null, spoken: "", pending: true };
    }
    return { mood: null, spoken: text, pending: false };
  }
  const after = text.slice(m.index + m[0].length);
  if (!after.length) return { mood: m[1] || null, spoken: "", pending: true };
  return {
    mood: (m[1] || "").toLowerCase(),
    spoken: after.replace(/^\s*\r?\n/, ""),
    pending: false,
  };
}

function applyName() {
  const n = state.options.name || "NICO";
  $("heroName").textContent = n;
  $("nameTag").textContent = n;
  $("who").textContent = "★ " + n;
  $("promptLabel").textContent = n + ">_";
  document.title = n + " · companion";
}

function addLine(kind, text, extraClass) {
  const log = $("log");
  const row = document.createElement("div");
  row.className = "line " + kind + (extraClass ? " " + extraClass : "");
  row.textContent = text;
  log.appendChild(row);
  log.scrollTop = log.scrollHeight;
  return row;
}

function attachPreview(att) {
  if (!att) return "";
  if (att.preview) return att.preview;
  const img = att.images && att.images[0];
  if (img && img.data) return `data:${img.mime || "image/jpeg"};base64,${img.data}`;
  return "";
}

function addFiles(row, atts) {
  if (!row || !atts || !atts.length) return;
  const files = document.createElement("div");
  files.className = "msg-files";
  for (const att of atts) {
    const src = attachPreview(att);
    if (src) {
      const img = document.createElement("img");
      img.src = src;
      img.alt = att.name || "attachment";
      files.appendChild(img);
    }
    const cap = document.createElement("span");
    cap.className = "file-chip";
    const extra = att.kind === "video" && att.images ? ` · ${att.images.length} stills` : "";
    cap.textContent = (att.name || "file") + extra;
    files.appendChild(cap);
  }
  row.appendChild(files);
}

function renderLog() {
  const log = $("log");
  log.innerHTML = "";
  if (!state.messages.length) {
    addLine("sys", "A leather-jacket tabby is already in the booth.");
    addLine("nico", "Well well. Look who wandered into my tavern.");
    return;
  }
  for (const msg of state.messages) {
    if (msg.role === "user") {
      const row = addLine("you", "> " + (msg.content || "(attached)"));
      addFiles(row, msg.attachments);
    } else if (msg.role === "assistant") addLine("nico", msg.content || "…");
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
    const src = attachPreview(att);
    if (src) {
      const img = document.createElement("img");
      img.src = src;
      img.alt = att.name || "";
      chip.appendChild(img);
    }
    const nm = document.createElement("span");
    nm.className = "nm";
    nm.textContent = att.kind === "video" ? (att.name || "video") + " · video" : att.name || "file";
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

function mountedModel() {
  const cat = catalogList(state.status || {});
  return (
    cat.find((m) => m.loaded && (!state.selectedBackend || m.provider === state.selectedBackend)) ||
    cat.find((m) => m.loaded) ||
    null
  );
}

async function attachFiles(fileList) {
  const files = [...fileList];
  for (const file of files) {
    if (state.pendingAttachments.length >= 6) break;
    if (file.size > 40 * 1024 * 1024) {
      throw new Error(file.name + ": larger than 40 MB");
    }
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error("read failed"));
      reader.readAsDataURL(file);
    });
    const b64 = String(dataUrl).split(",")[1] || "";
    $("mountHint").textContent = "attaching " + file.name + "…";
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
    const mounted = mountedModel();
    const vis =
      cat.find((m) => m.vision && (!state.selectedBackend || m.provider === state.selectedBackend)) ||
      cat.find((m) => m.vision);
    if (vis && (!mounted || !mounted.vision)) {
      $("mountHint").textContent = "vision model needed";
      pickModel(vis.id, vis.label, vis.provider, vis.endpoint);
      await mountModel(vis.id);
    } else if (!vis) {
      $("mountHint").textContent = "no vision model on this backend";
      setMood("skeptical");
    }
  }
}

function currentOptions() {
  return {
    name: ($("optName").value || "NICO").trim().slice(0, 24) || "NICO",
    user_name: ($("optUser").value || "pal").trim().slice(0, 24) || "pal",
    snark: $("optSnark").value,
    verbosity: $("optVerb").value,
    auto_mood: $("optAuto").checked,
    locked_mood: $("optLock").value || "idle",
    temperature: Number($("optTemp").value) || 0.9,
    catchphrase: $("optCatch").checked,
    tts: $("optTts").checked,
  };
}

function fillOptionsForm() {
  const o = state.options;
  $("optName").value = o.name || "NICO";
  $("optUser").value = o.user_name || "pal";
  $("optSnark").value = o.snark || "classic";
  $("optVerb").value = o.verbosity || "normal";
  $("optAuto").checked = o.auto_mood !== false;
  $("optLock").value = o.locked_mood || "idle";
  $("optTemp").value = o.temperature || 0.9;
  $("tempVal").textContent = Number($("optTemp").value).toFixed(2);
  $("optCatch").checked = o.catchphrase !== false;
  $("optTts").checked = !!o.tts;
  applyName();
}

function syncOptions() {
  state.options = currentOptions();
  saveOptions();
  applyName();
  if (!state.options.auto_mood) setMood(state.options.locked_mood);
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

function catalogList(data) {
  const groups = backendRows(data);
  const out = [];
  for (const b of groups) {
    const rows =
      b.catalog && b.catalog.length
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
  return ((data && data.models) || []).map((id) => ({
    id,
    label: id,
    loaded: id === (data && data.model),
  }));
}

function modelValue() {
  return state.selectedModel || "";
}

function setModelDisabled(on) {
  $("modelBtn").disabled = on;
  $("backendBtn").disabled = on;
  if (on) {
    closeModelList();
    closeBackendList();
  }
}

function closeModelList() {
  $("modelList").hidden = true;
}
function closeBackendList() {
  $("backendList").hidden = true;
}

function placeList(btn, list, minWidth) {
  const box = btn.getBoundingClientRect();
  list.style.left = Math.round(box.left) + "px";
  list.style.top = Math.round(box.bottom + 6) + "px";
  list.style.width = Math.round(Math.max(box.width, minWidth || 0)) + "px";
  list.hidden = false;
}

function pickModel(id, label, provider, endpoint) {
  state.selectedModel = id || "";
  if (provider) state.selectedBackend = provider;
  if (endpoint) state.selectedEndpoint = endpoint;
  $("modelBtn").textContent = label || "— select —";
  if (provider) $("backendBtn").textContent = providerLabel(provider);
  $("mountBtn").disabled = !id || state.switching;
  closeModelList();
}

function pickBackend(provider, endpoint) {
  state.selectedBackend = provider || "";
  state.selectedEndpoint = endpoint || "";
  $("backendBtn").textContent = providerLabel(provider) || "backend";
  const rows = catalogList(state.status || {}).filter((m) => !provider || m.provider === provider);
  const mounted = rows.find((m) => m.loaded);
  const pick = mounted || rows[0];
  if (pick) pickModel(pick.id, pick.label, pick.provider, pick.endpoint);
  else pickModel("", "— select —", provider, endpoint);
  closeBackendList();
}

async function switchBackend(provider, endpoint) {
  if (!provider || state.switching) return;
  pickBackend(provider, endpoint);
  state.switching = true;
  setModelDisabled(true);
  $("mountHint").textContent = "backend…";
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
    $("mountHint").textContent = String(err.message || err);
  } finally {
    state.switching = false;
    setModelDisabled(false);
  }
}

function fillBackends(data) {
  const list = $("backendList");
  const rows = backendRows(data);
  const current =
    state.selectedBackend || data.provider || (rows.find((b) => b.mounted) || rows[0] || {}).provider;
  list.innerHTML = "";
  if (!rows.length) {
    const empty = document.createElement("div");
    empty.className = "group";
    empty.textContent = "no backend up";
    list.appendChild(empty);
    $("backendBtn").textContent = "backend";
    return;
  }
  for (const b of rows) {
    const opt = document.createElement("button");
    opt.type = "button";
    opt.className = b.provider === current ? "on" : "";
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
  $("backendBtn").textContent = providerLabel(state.selectedBackend || current);
}

function fillModels(data) {
  const list = $("modelList");
  fillBackends(data);
  const rows = catalogList(data);
  const groups = backendRows(data);
  const pref = state.selectedBackend || data.provider;
  const mountedHere = rows.find((m) => m.loaded && (!pref || m.provider === pref));
  const mountedAny = rows.find((m) => m.loaded);
  const keepRow =
    mountedHere || rows.find((m) => m.id === state.selectedModel && m.provider === pref) || mountedAny;
  state.fillingModels = true;
  list.innerHTML = "";
  if (groups.length > 1) {
    for (const b of groups) {
      const head = document.createElement("div");
      head.className = "group";
      head.textContent = providerLabel(b.provider) + (b.mounted ? " · live" : "");
      list.appendChild(head);
      const mine = rows.filter((m) => m.provider === b.provider);
      if (!mine.length) {
        const empty = document.createElement("div");
        empty.className = "group";
        empty.textContent = "no chat models";
        list.appendChild(empty);
        continue;
      }
      for (const m of mine) {
        const opt = document.createElement("button");
        opt.type = "button";
        opt.className = keepRow && m.id === keepRow.id && m.provider === keepRow.provider ? "on" : "";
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
    blank.textContent = rows.length ? "— select —" : "no model";
    blank.onclick = () => pickModel("", "— select —");
    list.appendChild(blank);
    for (const m of rows) {
      const opt = document.createElement("button");
      opt.type = "button";
      opt.className = keepRow && m.id === keepRow.id ? "on" : "";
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

async function refreshStatus() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    state.status = data;
    $("liveDot").className = "dot " + (data.ok ? "ok" : "bad");
    if (data.clock && data.clock.epoch_ms) state.clockOffset = Date.now() - data.clock.epoch_ms;
    const backends = backendRows(data);
    const liveNames = backends.map((b) => providerLabel(b.provider)).join(" · ");
    const mounted =
      catalogList(data).find((m) => m.loaded && (!state.selectedBackend || m.provider === state.selectedBackend)) ||
      catalogList(data).find((m) => m.loaded);
    const visCount = catalogList(data).filter((m) => m.vision).length;
    $("serverHint").textContent = mounted
      ? `${providerLabel(mounted.provider || data.provider)} · ${mounted.id}${mounted.vision ? " · vision" : ""}`
      : backends.length
        ? `backends up: ${liveNames}\nnothing mounted — pick a model`
        : "No local server. Start LM Studio, Ollama, or Lemonade, then refresh.";
    if ($("attachBtn")) {
      $("attachBtn").title = mounted && mounted.vision
        ? "Attach image or video"
        : visCount
          ? "Attach image or video (will mount a vision model if needed)"
          : "Attach image or video — needs a vision model on this backend";
    }
    if (!state.switching) fillModels(data);
    $("mountHint").textContent = mounted ? (mounted.vision ? "mounted · vision" : "mounted") : "idle";
    $("ejectBtn").disabled = !mounted || state.switching;
    $("mountBtn").disabled = state.switching || !modelValue();
  } catch {
    $("liveDot").className = "dot bad";
    $("serverHint").textContent = "UI server not reachable.";
  }
}

async function ejectModel() {
  if (state.switching) return;
  state.switching = true;
  setModelDisabled(true);
  $("ejectBtn").disabled = true;
  $("mountBtn").disabled = true;
  $("mountHint").textContent = "ejecting…";
  try {
    const res = await fetch("/api/models/eject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "eject failed");
    $("mountHint").textContent = "idle";
    await refreshStatus();
  } catch (err) {
    $("mountHint").textContent = String(err.message || err);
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
  $("ejectBtn").disabled = true;
  $("mountBtn").disabled = true;
  $("mountHint").textContent = "eject / mount…";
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
    $("mountHint").textContent = "live";
    await refreshStatus();
  } catch (err) {
    $("mountHint").textContent = String(err.message || err);
  } finally {
    state.switching = false;
    setModelDisabled(false);
  }
}

function tickClock() {
  const t = new Date(Date.now() - state.clockOffset);
  const hh = String(t.getHours()).padStart(2, "0");
  const mm = String(t.getMinutes()).padStart(2, "0");
  const ss = String(t.getSeconds()).padStart(2, "0");
  $("clock").textContent = hh + ":" + mm + ":" + ss;
}

async function speak(text) {
  if (!state.options.tts || !text) return;
  try {
    await fetch("/api/speak", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text.slice(0, 2000) }),
    });
  } catch {
    /* local TTS optional */
  }
}

async function stopGen() {
  const id = state.genId;
  if (state.abort) state.abort.abort();
  if (id) {
    try {
      await fetch("/api/chat/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
    } catch {
      /* ignore */
    }
  }
}

async function send(text) {
  const atts = state.pendingAttachments.slice();
  let line = (text || "").trim();
  if ((!line && !atts.length) || state.abort) return;
  if (!modelValue()) {
    addLine("error", "Nobody's on the jukebox, pal. Mount a model first.");
    setMood("skeptical");
    return;
  }
  if (!line) {
    line = atts.length === 1 ? "what do you make of this?" : "what do you make of these?";
  }
  state.pendingAttachments = [];
  renderAttachStrip();
  const storedAtts = atts.map((a) => ({
    name: a.name,
    kind: a.kind,
    preview: attachPreview(a),
  }));
  state.messages.push({ role: "user", content: line, attachments: storedAtts });
  const you = addLine("you", "> " + line);
  addFiles(you, atts);
  $("input").value = "";
  const assistant = { role: "assistant", content: "" };
  state.messages.push(assistant);
  const bubble = addLine("nico", "");
  const caret = document.createElement("span");
  caret.className = "caret";
  bubble.appendChild(caret);
  $("sayBtn").disabled = true;
  $("stopBtn").hidden = false;
  const ac = new AbortController();
  state.abort = ac;
  state.genId = uid();
  let raw = "";
  try {
    const history = state.messages
      .filter((m) => m.role === "user" || (m.role === "assistant" && m.content))
      .map((m) => ({ role: m.role, content: m.content }));
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      signal: ac.signal,
      body: JSON.stringify({
        companion: true,
        messages: history,
        model: modelValue(),
        provider: state.selectedBackend || "",
        endpoint: state.selectedEndpoint || "",
        temperature: state.options.temperature,
        options: state.options,
        gen_id: state.genId,
        attachments: atts,
      }),
    });
    if (!res.ok || !res.body) throw new Error(await res.text());
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const part of parts) {
        const row = part.split("\n").find((l) => l.startsWith("data:"));
        if (!row) continue;
        let ev;
        try {
          ev = JSON.parse(row.slice(5).trim());
        } catch {
          continue;
        }
        if (ev.type === "gen" && ev.id) state.genId = ev.id;
        if (ev.type === "token" && ev.text) {
          raw += ev.text;
          const bits = splitMood(raw);
          if (bits.mood && state.options.auto_mood !== false) setMood(bits.mood);
          if (!bits.pending) {
            assistant.content = bits.spoken;
            bubble.textContent = bits.spoken;
            bubble.appendChild(caret);
            $("log").scrollTop = $("log").scrollHeight;
          }
        }
        if (ev.type === "error") {
          bubble.textContent = ev.text || "the jukebox coughed";
          bubble.classList.add("error");
          setMood("annoyed");
        }
        if (ev.type === "status" && ev.text) $("mountHint").textContent = ev.text;
      }
    }
    const bits = splitMood(raw);
    assistant.content = bits.spoken || assistant.content;
    if (bits.mood && state.options.auto_mood !== false) setMood(bits.mood);
    else if (state.options.auto_mood === false) setMood(state.options.locked_mood);
    bubble.textContent = assistant.content;
    saveChat();
    speak(assistant.content);
  } catch (err) {
    if (err && err.name === "AbortError") {
      if (!assistant.content) assistant.content = "…";
      bubble.textContent = assistant.content;
    } else {
      const msg = String((err && err.message) || err);
      bubble.textContent = msg;
      bubble.classList.add("error");
      setMood("annoyed");
    }
  } finally {
    caret.remove();
    state.abort = null;
    state.genId = "";
    $("sayBtn").disabled = false;
    $("stopBtn").hidden = true;
    $("input").focus();
  }
}

function fillMoodUi() {
  const lock = $("optLock");
  const grid = $("moodGrid");
  lock.innerHTML = "";
  grid.innerHTML = "";
  for (const mood of state.moods) {
    const opt = document.createElement("option");
    opt.value = mood.id;
    opt.textContent = mood.label;
    lock.appendChild(opt);
    const cell = document.createElement("button");
    cell.type = "button";
    cell.className = "mood-cell";
    cell.dataset.id = mood.id;
    cell.title = mood.blurb || mood.label;
    const img = document.createElement("img");
    img.src = mood.src;
    img.alt = mood.label;
    const cap = document.createElement("span");
    cap.textContent = mood.label;
    cell.appendChild(img);
    cell.appendChild(cap);
    cell.onclick = () => {
      $("optLock").value = mood.id;
      $("optAuto").checked = false;
      syncOptions();
      setMood(mood.id);
    };
    grid.appendChild(cell);
  }
}

$("idleVid").addEventListener("error", () => {
  $("portrait").parentElement.classList.remove("live");
});

async function boot() {
  const cat = await fetch("/api/companion").then((r) => r.json());
  state.catalog = cat;
  state.moods = cat.moods || [];
  state.options = { ...(cat.defaults || {}), ...loadOptions() };
  state.messages = loadChat();
  fillMoodUi();
  fillOptionsForm();
  renderLog();
  setMood(state.options.auto_mood === false ? state.options.locked_mood : "idle");
  await refreshStatus();
  tickClock();
  setInterval(tickClock, 1000);
  setInterval(refreshStatus, 4000);
}

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  send($("input").value);
});
$("stopBtn").onclick = () => stopGen();
$("attachBtn").onclick = () => $("fileInput").click();
$("fileInput").addEventListener("change", async () => {
  const files = $("fileInput").files;
  if (!files || !files.length) return;
  try {
    await attachFiles(files);
    setMood("curious");
  } catch (err) {
    addLine("error", String(err.message || err));
    $("mountHint").textContent = String(err.message || err);
    setMood("annoyed");
  }
  $("fileInput").value = "";
});
const composer = document.querySelector(".composer");
if (composer) {
  composer.addEventListener("dragover", (e) => e.preventDefault());
  composer.addEventListener("drop", async (e) => {
    e.preventDefault();
    if (e.dataTransfer && e.dataTransfer.files.length) {
      try {
        await attachFiles(e.dataTransfer.files);
        setMood("curious");
      } catch (err) {
        addLine("error", String(err.message || err));
        setMood("annoyed");
      }
    }
  });
}
$("optBtn").onclick = () => {
  $("menu").hidden = false;
};
$("closeOpt").onclick = () => {
  $("menu").hidden = true;
};
$("newChat").onclick = () => {
  state.messages = [];
  saveChat();
  renderLog();
  setMood("idle");
  $("menu").hidden = true;
};
$("mountBtn").onclick = () => mountModel(modelValue());
$("ejectBtn").onclick = () => ejectModel();
$("modelBtn").onclick = () => {
  if ($("modelList").hidden) {
    closeBackendList();
    placeList($("modelBtn"), $("modelList"), 280);
  } else closeModelList();
};
$("backendBtn").onclick = () => {
  if ($("backendList").hidden) {
    closeModelList();
    placeList($("backendBtn"), $("backendList"), 180);
  } else closeBackendList();
};
document.addEventListener("click", (e) => {
  if (!$("modelDd").contains(e.target) && !$("modelList").contains(e.target)) closeModelList();
  if (!$("backendDd").contains(e.target) && !$("backendList").contains(e.target)) closeBackendList();
});
["optName", "optUser", "optSnark", "optVerb", "optLock"].forEach((id) => {
  $(id).addEventListener("change", syncOptions);
});
$("optAuto").addEventListener("change", syncOptions);
$("optCatch").addEventListener("change", syncOptions);
$("optTts").addEventListener("change", syncOptions);
$("optTemp").addEventListener("input", () => {
  $("tempVal").textContent = Number($("optTemp").value).toFixed(2);
  syncOptions();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (state.abort) stopGen();
    $("menu").hidden = true;
    closeModelList();
    closeBackendList();
  }
});

boot().catch((err) => {
  addLine("error", String(err.message || err));
});
