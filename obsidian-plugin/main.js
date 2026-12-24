const { Plugin, ItemView, PluginSettingTab, Setting, MarkdownView, Notice } = require("obsidian");

const VIEW_TYPE = "local-harness-view";
const DEFAULTS = {
  url: "http://127.0.0.1:17411",
  agent: false,
  includeNote: true,
};

function currentNote(app) {
  const view = app.workspace.getActiveViewOfType(MarkdownView);
  if (!view || !view.file) return null;
  return {
    path: view.file.path,
    content: view.editor.getValue(),
    selection: view.editor.getSelection(),
  };
}

class HarnessView extends ItemView {
  constructor(leaf, plugin) {
    super(leaf);
    this.plugin = plugin;
    this.messages = [];
    this.abort = null;
  }

  getViewType() {
    return VIEW_TYPE;
  }

  getDisplayText() {
    return "Harness";
  }

  getIcon() {
    return "cpu";
  }

  async onOpen() {
    this.render();
    this.refreshStatus();
  }

  async onClose() {
    if (this.abort) this.abort.abort();
  }

  render() {
    const root = this.contentEl;
    root.empty();
    root.addClass("lh-root");

    this.statusEl = root.createDiv({ cls: "lh-status", text: "checking harness…" });
    this.logEl = root.createDiv({ cls: "lh-log" });

    const toggles = root.createDiv({ cls: "lh-toggles" });
    const agentLab = toggles.createEl("label");
    this.agentBox = agentLab.createEl("input", { type: "checkbox" });
    this.agentBox.checked = !!this.plugin.settings.agent;
    agentLab.appendText(" Agent (edit vault)");
    const noteLab = toggles.createEl("label");
    this.noteBox = noteLab.createEl("input", { type: "checkbox" });
    this.noteBox.checked = this.plugin.settings.includeNote !== false;
    noteLab.appendText(" Include open note");

    const row = root.createDiv({ cls: "lh-row" });
    this.input = row.createEl("textarea", { attr: { rows: "2", placeholder: "Ask the local model…" } });
    const send = row.createEl("button", { text: "Send", cls: "mod-cta" });
    send.addEventListener("click", () => this.send());
    this.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        this.send();
      }
    });

    this.redrawLog();
  }

  redrawLog() {
    if (!this.logEl) return;
    this.logEl.empty();
    if (!this.messages.length) {
      this.logEl.createDiv({
        cls: "lh-bubble",
        text: "Harness is local. Open a note, ask a question, or enable Agent to write into the vault.",
      });
      return;
    }
    for (const msg of this.messages) {
      const wrap = this.logEl.createDiv({ cls: "lh-msg " + msg.role + (msg.error ? " error" : "") });
      const who = wrap.createDiv({ cls: "lh-who" });
      who.createSpan({ text: msg.role === "user" ? "you" : "model" });
      if (msg.role === "assistant" && msg.model) {
        who.createSpan({ cls: "lh-who-model", text: msg.model, attr: { title: msg.model } });
      }
      wrap.createDiv({ cls: "lh-bubble", text: msg.content });
    }
    this.logEl.scrollTop = this.logEl.scrollHeight;
  }

  async refreshStatus() {
    try {
      const res = await fetch(this.plugin.settings.url.replace(/\/$/, "") + "/api/status");
      const data = await res.json();
      const label = data.ok
        ? `up · ${data.model || "no model"} · ${data.profile}`
        : "harness web is up, but no local model server";
      this.statusEl.setText(label);
      this.statusEl.toggleClass("ok", !!data.ok);
      this.statusEl.toggleClass("bad", !data.ok);
    } catch {
      this.statusEl.setText("cannot reach harness — run: python3 -m harness web");
      this.statusEl.addClass("bad");
    }
  }

  async send(preset) {
    const text = (preset || this.input.value || "").trim();
    if (!text || this.abort) return;
    if (!preset) this.input.value = "";
    this.messages.push({ role: "user", content: text });
    const assistant = { role: "assistant", content: "" };
    this.messages.push(assistant);
    this.redrawLog();

    const body = {
      messages: this.messages.filter((m) => m.role === "user" || (m.role === "assistant" && m.content)),
      agent: !!(this.agentBox && this.agentBox.checked),
    };
    if (this.noteBox && this.noteBox.checked) {
      const note = currentNote(this.app);
      if (note) body.note = { path: note.path, content: note.content };
    }

    const ac = new AbortController();
    this.abort = ac;
    const bubble = () => this.logEl.lastElementChild && this.logEl.lastElementChild.querySelector(".lh-bubble");

    try {
      const res = await fetch(this.plugin.settings.url.replace(/\/$/, "") + "/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: ac.signal,
        body: JSON.stringify(body),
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
          const line = part.split("\n").find((l) => l.startsWith("data:"));
          if (!line) continue;
          let ev;
          try {
            ev = JSON.parse(line.slice(5).trim());
          } catch {
            continue;
          }
          if (ev.type === "model") {
            if (ev.model) {
              assistant.model = ev.model;
              const wrap = this.logEl.lastElementChild;
              const who = wrap && wrap.querySelector(".lh-who");
              if (who && !who.querySelector(".lh-who-model")) {
                who.createSpan({ cls: "lh-who-model", text: ev.model, attr: { title: ev.model } });
              } else if (who) {
                const name = who.querySelector(".lh-who-model");
                if (name) name.setText(ev.model);
              }
            }
          } else if (ev.type === "token") {
            assistant.content += ev.text || "";
            const el = bubble();
            if (el) el.setText(assistant.content);
            this.logEl.scrollTop = this.logEl.scrollHeight;
          } else if (ev.type === "status") {
            assistant.content += (assistant.content ? "\n" : "") + ev.text;
            const el = bubble();
            if (el) el.setText(assistant.content);
          } else if (ev.type === "error") {
            assistant.content = ev.text || "error";
            assistant.error = true;
            const el = bubble();
            if (el) el.setText(assistant.content);
          }
        }
      }
      if (!assistant.content) assistant.content = "(empty reply)";
    } catch (err) {
      if (err.name !== "AbortError") {
        assistant.content = String(err.message || err);
        assistant.error = true;
        this.redrawLog();
      }
    } finally {
      this.abort = null;
      this.plugin.settings.agent = !!(this.agentBox && this.agentBox.checked);
      this.plugin.settings.includeNote = !!(this.noteBox && this.noteBox.checked);
      await this.plugin.saveSettings();
    }
  }
}

class HarnessSettingTab extends PluginSettingTab {
  constructor(app, plugin) {
    super(app, plugin);
    this.plugin = plugin;
  }

  display() {
    const { containerEl } = this;
    containerEl.empty();
    containerEl.createEl("h2", { text: "Linux Traveller" });
    new Setting(containerEl)
      .setName("Harness URL")
      .setDesc("python3 -m harness web  (default http://127.0.0.1:17411)")
      .addText((t) =>
        t.setPlaceholder("http://127.0.0.1:17411").setValue(this.plugin.settings.url).onChange(async (v) => {
          this.plugin.settings.url = v.trim() || DEFAULTS.url;
          await this.plugin.saveSettings();
        })
      );
  }
}

module.exports = class LocalHarnessPlugin extends Plugin {
  async onload() {
    this.settings = Object.assign({}, DEFAULTS, await this.loadData());
    this.registerView(VIEW_TYPE, (leaf) => new HarnessView(leaf, this));

    this.addRibbonIcon("cpu", "Linux Traveller", () => this.activateView());
    this.addCommand({
      id: "open-harness",
      name: "Open Linux Traveller",
      callback: () => this.activateView(),
    });
    this.addCommand({
      id: "ask-about-note",
      name: "Ask Harness about current note",
      callback: async () => {
        const note = currentNote(this.app);
        if (!note) {
          new Notice("Open a markdown note first.");
          return;
        }
        const view = await this.activateView();
        const q = note.selection
          ? `Look at the selected text in ${note.path} and help with it.`
          : `Summarize the open note ${note.path} and suggest what to add next.`;
        await view.send(q);
      },
    });
    this.addCommand({
      id: "insert-last-reply",
      name: "Insert last Harness reply at cursor",
      callback: () => {
        const leaves = this.app.workspace.getLeavesOfType(VIEW_TYPE);
        const view = leaves[0] && leaves[0].view;
        const last = view && [...view.messages].reverse().find((m) => m.role === "assistant" && m.content);
        const md = this.app.workspace.getActiveViewOfType(MarkdownView);
        if (!last || !md) {
          new Notice("Need an open note and a Harness reply.");
          return;
        }
        md.editor.replaceSelection(last.content);
      },
    });
    this.addSettingTab(new HarnessSettingTab(this.app, this));
  }

  async activateView() {
    const existing = this.app.workspace.getLeavesOfType(VIEW_TYPE);
    let leaf = existing[0];
    if (!leaf) {
      leaf = this.app.workspace.getRightLeaf(false);
      await leaf.setViewState({ type: VIEW_TYPE, active: true });
    }
    this.app.workspace.revealLeaf(leaf);
    return leaf.view;
  }

  async saveSettings() {
    await this.saveData(this.settings);
  }
};
