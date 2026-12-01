//! NDJSON JSON-RPC bridge to the resident remvest-daemon.
//! stdout = protocol only; stderr is drained by a dedicated task (pipe deadlock guard).

use std::collections::HashMap;
use std::process::Stdio;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStderr, ChildStdin, ChildStdout, Command};
use tokio::sync::{oneshot, Mutex};

const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);
const SHUTDOWN_GRACE: Duration = Duration::from_secs(2);
const MAX_PENDING: usize = 64; // backpressure: bounded in-flight map
const MAX_LINE: usize = 1024 * 1024; // 1 MiB protocol line cap (OOM guard)

struct Inner {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    pending: HashMap<u64, oneshot::Sender<Value>>,
    alive: bool,
}

pub struct DaemonManager {
    app: AppHandle,
    inner: Mutex<Inner>,
    next_id: AtomicU64,
}

fn resolve_exe(app: &AppHandle) -> String {
    // 1. explicit override (escape hatch for dev/debug)
    if let Ok(p) = std::env::var("REMVEST_DAEMON") {
        return p;
    }
    // 2. bundled onedir binary (Phase 5)
    if let Ok(res) = app.path().resource_dir() {
        let bundled = res
            .join("binaries")
            .join(format!("remvest-daemon{}", std::env::consts::EXE_SUFFIX));
        if bundled.is_file() {
            return bundled.to_string_lossy().into_owned();
        }
    }
    // 3. dev: entry point from the active venv on PATH
    "remvest-daemon".into()
}

impl DaemonManager {
    pub fn new(app: AppHandle) -> Self {
        Self {
            app,
            inner: Mutex::new(Inner {
                child: None,
                stdin: None,
                pending: HashMap::new(),
                alive: false,
            }),
            next_id: AtomicU64::new(1),
        }
    }

    pub async fn start(self: &Arc<Self>) -> Result<(), String> {
        // Lock held across spawn: two concurrent starts cannot double-spawn.
        let mut g = self.inner.lock().await;
        if g.alive {
            return Ok(());
        }
        let exe = resolve_exe(&self.app);
        let mut cmd = Command::new(&exe);
        cmd.stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true); // safety net: direct child dies if shell crashes
        #[cfg(windows)]
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        let mut child = cmd.spawn().map_err(|e| format!("spawn {exe}: {e}"))?;
        g.stdin = Some(child.stdin.take().ok_or("daemon stdin missing")?);
        let stdout = child.stdout.take().ok_or("daemon stdout missing")?;
        let stderr = child.stderr.take().ok_or("daemon stderr missing")?;
        g.child = Some(child);
        g.alive = true;
        drop(g);
        spawn_reader(self.clone(), stdout);
        spawn_stderr(stderr);
        Ok(())
    }

    pub async fn request(&self, method: &str, params: Value) -> Result<Value, String> {
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let (tx, rx) = oneshot::channel();
        let line = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params})
            .to_string()
            + "\n";
        {
            let mut g = self.inner.lock().await;
            if !g.alive {
                return Err("daemon not running".into());
            }
            if g.pending.len() >= MAX_PENDING {
                return Err("too many in-flight requests (backpressure)".into());
            }
            let stdin = g.stdin.as_mut().ok_or("daemon stdin closed")?;
            stdin
                .write_all(line.as_bytes())
                .await
                .map_err(|e| e.to_string())?;
            // Insert under the same lock as write: reader cannot route before insert.
            g.pending.insert(id, tx);
        }
        match tokio::time::timeout(REQUEST_TIMEOUT, rx).await {
            Ok(Ok(resp)) => {
                if let Some(err) = resp.get("error") {
                    Err(format!(
                        "rpc {}: {}",
                        err.get("code").and_then(Value::as_i64).unwrap_or(0),
                        err.get("message").and_then(Value::as_str).unwrap_or("error")
                    ))
                } else {
                    Ok(resp.get("result").cloned().unwrap_or(Value::Null))
                }
            }
            Ok(Err(_)) => Err("daemon dropped request (shutdown or crash)".into()),
            Err(_) => {
                // Timeout: remove pending entry; a late response is logged and dropped.
                self.inner.lock().await.pending.remove(&id);
                Err(format!("timeout after 30s: {method}"))
            }
        }
    }

    pub async fn shutdown(&self) {
        let child = {
            let mut g = self.inner.lock().await;
            g.alive = false;
            g.pending.clear();
            drop(g.stdin.take()); // EOF -> daemon exits gracefully
            g.child.take()
        };
        if let Some(mut child) = child {
            if tokio::time::timeout(SHUTDOWN_GRACE, child.wait())
                .await
                .is_err()
            {
                // Force: kill the whole tree (Murmur orphan lesson), then reap.
                #[cfg(windows)]
                if let Some(pid) = child.id() {
                    use std::os::windows::process::CommandExt;
                    let _ = std::process::Command::new("taskkill")
                        .args(["/PID", &pid.to_string(), "/T", "/F"])
                        .creation_flags(0x0800_0000)
                        .status();
                }
                #[cfg(not(windows))]
                let _ = child.kill().await;
                let _ = child.wait().await; // reap: no zombie
            }
        }
    }
}

fn spawn_reader(mgr: Arc<DaemonManager>, stdout: ChildStdout) {
    tauri::async_runtime::spawn(async move {
        let mut reader = BufReader::new(stdout);
        loop {
            let mut line = Vec::new();
            match reader.read_until(b'\n', &mut line).await {
                Ok(0) | Err(_) => break, // EOF or pipe error
                Ok(_) => {}
            }
            if line.len() > MAX_LINE {
                eprintln!("[daemon] protocol line > 1 MiB, treating as corruption");
                break;
            }
            let Ok(v) = serde_json::from_slice::<Value>(&line) else {
                // NDJSON is line-framed: one bad line is self-contained, skip it.
                eprintln!("[daemon] non-JSON stdout line dropped");
                continue;
            };
            if let Some(id) = v.get("id").and_then(Value::as_u64) {
                let mut g = mgr.inner.lock().await;
                if let Some(tx) = g.pending.remove(&id) {
                    let _ = tx.send(v);
                } else {
                    eprintln!("[daemon] late/unknown response id={id}");
                }
            } else {
                // Notifications (Phase 4 chat chunks) -> webview event.
                let _ = mgr.app.emit("daemon://notification", v);
            }
        }
        {
            let mut g = mgr.inner.lock().await;
            g.alive = false;
            g.stdin = None;
            g.pending.clear(); // drop senders -> in-flight requests fail fast
        }
        let _ = mgr.app.emit("daemon://exit", json!({}));
    });
}

fn spawn_stderr(stderr: ChildStderr) {
    // MUST drain continuously: a full stderr pipe blocks the daemon mid-write.
    tauri::async_runtime::spawn(async move {
        let mut lines = BufReader::new(stderr).lines();
        while let Ok(Some(line)) = lines.next_line().await {
            eprintln!("[daemon] {line}");
        }
    });
}
