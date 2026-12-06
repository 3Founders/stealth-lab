//! Entry point: `HTN_DATABASE` and `HTN_CALLBACK_SECRET`, then serve until Ctrl-C.

use htn_server::{Server, ServerConfig};

#[tokio::main]
async fn main() {
    let database = std::env::var("HTN_DATABASE").unwrap_or_else(|_| "htn-server.sqlite".to_string());
    let secret =
        std::env::var("HTN_CALLBACK_SECRET").unwrap_or_else(|_| "open-polsia-dev-secret".to_string());

    let mut config = ServerConfig::new(database);
    config.callback_secret = secret.into_bytes();

    let server = Server::start(config).await.expect("the server starts");

    println!("htn-server listening on {}", server.base_url());
    println!("  POST /api/runs            start a workflow");
    println!("  GET  /runs/{{run_id}}       the live canvas");
    println!("  GET  /runs/{{run_id}}/events  server-sent events");

    let _ = tokio::signal::ctrl_c().await;
    server.stop().await;
}
