// Reactive state manager over daemon RPC.
// Optimistic updates with rollback on error; cursor-based pagination.
import { rpc, onDaemonExit, restartDaemon } from "./api.js";

export const state = {
  projects: [],
  memories: [],          // active project's page
  memoriesNext: null,    // cursor: id of the last loaded row
  sessions: [],
  activeProjectId: null,
  activeSessionId: null,
  settings: {},
  ui: { view: "all", search: "", sort: "recent", selected: [] },
  conn: "on",            // on | off | demo
  listeners: new Set(),
};

export function onChange(fn) {
  state.listeners.add(fn);
  return () => state.listeners.delete(fn);
}
function emit(patch) {
  for (const fn of state.listeners) try { fn(patch); } catch (e) { console.error(e); }
}

export async function bootstrap() {
  try {
    await rpc("ping");                      // verifies daemon alive
    const cfg = await rpc("config.get");
    state.settings = cfg;
    state.conn = cfg.provider === "none" ? "demo" : "on";
    const projs = await rpc("project.list");
    state.projects = projs.projects;
    state.activeProjectId = state.projects[0]?.name ?? "default";
    await loadMemoriesPage(true);
    await loadSessions();
    emit({ kind: "bootstrap" });
  } catch (e) {
    state.conn = "off";
    emit({ kind: "error", message: String(e) });
  }
}

export async function loadMemoriesPage(reset = false) {
  if (reset) { state.memories = []; state.memoriesNext = null; }
  const r = await rpc("memory.list", {
    project: state.activeProjectId,
    before: state.memoriesNext,
    limit: 50,
  });
  state.memories = reset ? r.items : [...state.memories, ...r.items];
  state.memoriesNext = r.next_before ?? null;
  emit({ kind: "memories" });
}

export async function loadSessions() {
  const r = await rpc("session.list", { project: state.activeProjectId });
  state.sessions = r.sessions;
  state.activeSessionId = state.sessions[0]?.id ?? null;
  emit({ kind: "sessions" });
}

// --- Optimistic mutators (rollback on error) ---

export async function saveMemory(content, tags = [], pinned = false) {
  const temp = {
    id: `tmp-${Date.now()}`, projectId: state.activeProjectId,
    content, tags, pinned, createdAt: Date.now(), _pending: true,
  };
  state.memories = [temp, ...state.memories];
  emit({ kind: "memories" });
  try {
    const r = await rpc("memory.save", {
      content, project: state.activeProjectId,
      tags: tags.join(","), force_duplicate: true,
    });
    if (!r.created && r.duplicate_of) {
      state.memories = state.memories.filter((m) => m.id !== temp.id);
      emit({ kind: "duplicate", dup: r.duplicate_of });
      return { created: false, duplicate: r.duplicate_of };
    }
    // Replace temp with real id
    const idx = state.memories.findIndex((m) => m.id === temp.id);
    if (idx >= 0) {
      state.memories[idx] = {
        ...temp, id: r.id, _pending: false,
        embedded: r.embedded, pinned: pinned ? 1 : 0,
      };
    }
    emit({ kind: "memories" });
    return { created: true, id: r.id };
  } catch (e) {
    state.memories = state.memories.filter((m) => m.id !== temp.id);
    emit({ kind: "memories" });
    emit({ kind: "error", message: "save failed: " + e });
    throw e;
  }
}

export async function deleteMemories(ids) {
  const backup = state.memories.filter((m) => ids.includes(m.id));
  state.memories = state.memories.filter((m) => !ids.includes(m.id));
  state.ui.selected = state.ui.selected.filter((id) => !ids.includes(id));
  emit({ kind: "memories" });
  try {
    await rpc("memory.delete", { ids });
    return { deleted: backup.length, undo: () => restoreMemories(backup) };
  } catch (e) {
    state.memories = [...backup, ...state.memories];
    emit({ kind: "memories" });
    emit({ kind: "error", message: "delete failed: " + e });
    throw e;
  }
}
function restoreMemories(items) {
  state.memories = [...items, ...state.memories];
  emit({ kind: "memories" });
}

export async function pinMemory(id, pinned) {
  const m = state.memories.find((x) => x.id === id);
  if (!m) return;
  const prev = m.pinned;
  m.pinned = pinned ? 1 : 0;
  emit({ kind: "memories" });
  try { await rpc("memory.pin", { id, pinned: !!pinned }); }
  catch (e) { m.pinned = prev; emit({ kind: "memories" }); throw e; }
}

export async function switchProject(name) {
  state.activeProjectId = name;
  state.ui.selected = [];
  await loadMemoriesPage(true);
  await loadSessions();
  emit({ kind: "project" });
}

// --- Connection loss handling ---
onDaemonExit(() => {
  state.conn = "off";
  emit({ kind: "conn_lost" });
});
onNotification((n) => {
  const p = n.params || {};
  if (p.stream_id !== streamId || streamFinalized) return;
  const s = activeSess();
  const am = s && s.messages[s.messages.length - 1];
  if (!am || am.role !== "assistant") return;
  if (n.method === "chat.chunk") {
    am.content += p.delta;
    const bodyEl = $(`.msg[data-id="${am.id}"] .msg-body`);
    if (bodyEl && document.body.contains(bodyEl)) {
      bodyEl.innerHTML = md(am.content);
      $("#thread").scrollTop = $("#thread").scrollHeight;
    }
  } else if (n.method === "chat.done") {
    streamFinalized = true; streaming = false; setSendStop(false); streamId = null;
    am.content = p.content; am.id = p.message_id; am.injected = p.injected;
    updateCtxChip(p.injected || 0); renderChat();
  } else if (n.method === "chat.error") {
    streamFinalized = true; streaming = false; setSendStop(false); streamId = null;
    am.content = "⚠️ " + p.message; renderChat();
    toast("chat stream failed: " + p.message, "danger");
  }
});
