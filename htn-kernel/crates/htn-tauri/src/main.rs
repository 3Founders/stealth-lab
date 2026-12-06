//! The desktop shell: a window that renders `workspace.html` and a companion loop in the
//! background.
//!
//! Built with `cargo run -p htn-tauri --features desktop`. Without the feature this binary does not
//! exist, and the behaviour it drives — [`htn_tauri::LocalSession`], the keyring broker and
//! [`htn_tauri::Companion`] — is still compiled and tested by `cargo test --workspace`.
//!
//! ## Why the WebView renders the document instead of a bespoke UI
//!
//! The canvas is `workspace.html`: a file a person can also open in a browser, mail to an
//! accountant, or attach to a bug report. Re-implementing it as a native widget would create a
//! second renderer that can disagree with the first, and the whole point of the format is that
//! there is one.

#![cfg(feature = "desktop")]

use std::sync::Arc;

use htn_tauri::{
    load_revision, latest_revision, Companion, CompanionConfig, KeyringSecrets, LocalSession,
    LocalStatus,
};
use serde_json::{json, Value};
use tauri::Manager;
use tokio::sync::Mutex;

/// Everything the window can act on.
struct App {
    workspace_dir: std::path::PathBuf,
    session: Mutex<Option<LocalSession>>,
}

type SharedApp = Arc<App>;

fn shared(app: &tauri::AppHandle) -> SharedApp {
    app.state::<SharedApp>().inner().clone()
}

/// Start a local run from the two documents and a JSON object of inputs.
#[tauri::command]
async fn create_local_run(
    app: tauri::AppHandle,
    procedure: String,
    procedure_path: String,
    goal: Option<String>,
    goal_path: Option<String>,
    inputs: Value,
) -> Result<Value, String> {
    let state = shared(&app);
    let inputs = match inputs {
        Value::Object(map) => map.into_iter().collect(),
        Value::Null => Default::default(),
        _ => return Err("inputs must be a JSON object".to_string()),
    };
    let mut session = LocalSession::start(
        &state.workspace_dir,
        &procedure,
        &procedure_path,
        goal.as_deref(),
        goal_path.as_deref(),
        inputs,
    )
    .await?;
    let status = session.advance().await?;
    let document = session.document_json();
    let html = session.workspace_html();
    let run_id = session.run_id.clone();
    *state.session.lock().await = Some(session);
    Ok(json!({ "run_id": run_id, "status": status, "document": document, "html": html }))
}

/// Continue a run that parked on a person.
#[tauri::command]
async fn submit_human_callback(
    app: tauri::AppHandle,
    coord: String,
    payload: Value,
) -> Result<Value, String> {
    let state = shared(&app);
    let mut guard = state.session.lock().await;
    let session = guard.as_mut().ok_or("no local run is open")?;
    let status = session.answer_human(&coord, payload).await?;
    Ok(json!({
        "status": status,
        "document": session.document_json(),
        "html": session.workspace_html(),
    }))
}

/// A person edited a field in the rendered document.
#[tauri::command]
async fn apply_human_edit(
    app: tauri::AppHandle,
    key: String,
    value: Value,
    base_revision: Option<u32>,
) -> Result<Value, String> {
    let state = shared(&app);
    let mut guard = state.session.lock().await;
    let session = guard.as_mut().ok_or("no local run is open")?;
    let revision = session.apply_edit(&key, value, "human:desktop", base_revision)?;
    Ok(json!({ "revision": revision, "document": session.document_json() }))
}

/// A whole edited `workspace.html` came back from the window.
#[tauri::command]
async fn sync_workspace(app: tauri::AppHandle, html: String) -> Result<Value, String> {
    let state = shared(&app);
    let mut guard = state.session.lock().await;
    let session = guard.as_mut().ok_or("no local run is open")?;
    let changed = session.sync_workspace(&html)?;
    Ok(json!({ "changed": changed, "document": session.document_json() }))
}

/// The current document as data, for the window to patch.
#[tauri::command]
async fn document_json(app: tauri::AppHandle) -> Result<Value, String> {
    let state = shared(&app);
    let guard = state.session.lock().await;
    let session = guard.as_ref().ok_or("no local run is open")?;
    Ok(session.document_json())
}

/// Where this run's revisions live, so a person can open the folder.
#[tauri::command]
async fn export_workspace_html(app: tauri::AppHandle) -> Result<Value, String> {
    let state = shared(&app);
    let guard = state.session.lock().await;
    let session = guard.as_ref().ok_or("no local run is open")?;
    let path = latest_revision(&state.workspace_dir, &session.run_id)
        .ok_or("no revision has been written")?;
    let stored = load_revision(&path)?;
    Ok(json!({
        "path": path.to_string_lossy(),
        "revision": stored.revision,
        "status": stored.status,
    }))
}

/// Store a pinned secret in the OS keychain. The secret never enters a document.
#[tauri::command]
async fn store_secret(domain: String, secret: String) -> Result<Value, String> {
    use htn_tauri::SecretStore;
    let store = KeyringSecrets::new("org.polsia.htn");
    store.set(&domain, &secret)?;
    Ok(json!({ "stored": domain }))
}

fn main() {
    let workspace_dir = std::env::var("HTN_WORKSPACE_DIR")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|_| {
            std::env::temp_dir().join("polsia-workspaces")
        });

    tauri::Builder::default()
        .manage(Arc::new(App {
            workspace_dir: workspace_dir.clone(),
            session: Mutex::new(None),
        }))
        .setup(move |app| {
            // The companion is opt-in: a desktop that silently starts talking to a server would be
            // a surprise, so the URL has to be configured explicitly.
            if let Ok(server) = std::env::var("HTN_COMPANION_SERVER") {
                let config = CompanionConfig {
                    server_url: server,
                    session_token: std::env::var("HTN_SESSION_TOKEN").ok(),
                    device_id: std::env::var("HTN_DEVICE_ID")
                        .unwrap_or_else(|_| "desktop".to_string()),
                };
                tauri::async_runtime::spawn(async move {
                    match Companion::new(config) {
                        Ok(companion) => {
                            companion
                                .run_forever(std::time::Duration::from_secs(3))
                                .await
                        }
                        Err(error) => eprintln!("companion: {error}"),
                    }
                });
            }
            let _ = app.get_webview_window("main");
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            create_local_run,
            submit_human_callback,
            apply_human_edit,
            sync_workspace,
            document_json,
            export_workspace_html,
            store_secret,
        ])
        .run(tauri::generate_context!())
        .expect("the desktop shell starts");
}

/// Re-exported so the web view's TypeScript-free JS can name the states it receives.
#[allow(dead_code)]
fn status_tag(status: &LocalStatus) -> &'static str {
    match status {
        LocalStatus::Finished => "finished",
        LocalStatus::WaitingForHuman { .. } => "waiting_for_human",
        LocalStatus::Failed(_) => "failed",
    }
}
