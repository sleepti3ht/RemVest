// Permanent RPC adapter: the ONLY bridge between view layer and Rust/Python.
// Phase 3 ports the prototype view layer on top of this file unchanged.
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;

export async function rpc(method, params = {}) {
  return await invoke("rpc", { method, params });
}

export const restartDaemon = () => invoke("daemon_restart");
export const onDaemonExit = (fn) => listen("daemon://exit", fn);
export const onNotification = (fn) => listen("daemon://notification", (e) => fn(e.payload));
  listen("daemon://notification", (e) => fn(e.payload));
