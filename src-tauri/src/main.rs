#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod daemon;

use std::sync::Arc;

use daemon::DaemonManager;
use serde_json::Value;
use tauri::{Manager, RunEvent};

#[tauri::command]
async fn rpc(
    method: String,
    params: Value,
    mgr: tauri::State<'_, Arc<DaemonManager>>,
) -> Result<Value, String> {
    mgr.request(&method, params).await
}

#[tauri::command]
async fn daemon_restart(mgr: tauri::State<'_, Arc<DaemonManager>>) -> Result<(), String> {
    mgr.shutdown().await;
    mgr.start().await
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        .setup(|app| {
            let mgr = Arc::new(DaemonManager::new(app.handle().clone()));
            app.manage(mgr.clone());
            tauri::async_runtime::spawn(async move {
                if let Err(e) = mgr.start().await {
                    eprintln!("daemon start failed: {e}");
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![rpc, daemon_restart])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                let mgr = app.state::<Arc<DaemonManager>>();
                tauri::async_runtime::block_on(mgr.shutdown());
            }
        });
}
