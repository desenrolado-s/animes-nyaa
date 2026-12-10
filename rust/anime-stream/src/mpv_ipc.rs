use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::time::{interval, sleep};

const MAX_CONNECT_ATTEMPTS: usize = 100;
const RETRY_DELAY: Duration = Duration::from_millis(50);
const POLL_INTERVAL: Duration = Duration::from_millis(200);

// NOTE: Keep socket path compact under temp_dir to stay within Linux's 108-byte sun_path limit.
#[must_use]
pub fn make_ipc_socket_path() -> PathBuf {
    let pid = std::process::id();
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.subsec_nanos());
    std::env::temp_dir().join(format!("nyaa-mpv-{pid}-{nanos:08x}.sock"))
}

#[must_use]
pub fn is_playback_started_line(line: &str) -> bool {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return false;
    }

    if let Ok(msg) = serde_json::from_str::<Value>(trimmed) {
        if let Some(event) = msg.get("event").and_then(Value::as_str) {
            if event == "playback-restart" || event == "file-loaded" {
                return true;
            }
            if event == "property-change"
                && matches!(
                    msg.get("name").and_then(Value::as_str),
                    Some("time-pos" | "playback-time")
                )
                && msg.get("data").is_some_and(Value::is_number)
            {
                return true;
            }
        }
        if msg.get("error").and_then(Value::as_str) == Some("success")
            && msg.get("data").is_some_and(Value::is_number)
        {
            return true;
        }
    }

    trimmed.contains("\"playback-restart\"") || trimmed.contains("\"file-loaded\"")
}

pub async fn watch_until_playing<F>(socket_path: &Path, mut on_playing: F)
where
    F: FnMut(),
{
    let Some(stream) = connect_with_retry(socket_path).await else {
        return;
    };

    let (read_half, mut write_half) = stream.into_split();
    let observe_cmds = concat!(
        "{\"command\":[\"observe_property\",1,\"time-pos\"]}\n",
        "{\"command\":[\"observe_property\",2,\"playback-time\"]}\n",
        "{\"command\":[\"get_property\",\"time-pos\"]}\n",
        "{\"command\":[\"get_property\",\"playback-time\"]}\n",
    );
    if write_half.write_all(observe_cmds.as_bytes()).await.is_err() {
        return;
    }

    let mut lines = BufReader::new(read_half).lines();
    let mut ticker = interval(POLL_INTERVAL);
    let poll_cmds = concat!(
        "{\"command\":[\"get_property\",\"time-pos\"]}\n",
        "{\"command\":[\"get_property\",\"playback-time\"]}\n",
    );

    loop {
        tokio::select! {
            line_result = lines.next_line() => {
                match line_result {
                    Ok(Some(line)) if is_playback_started_line(&line) => {
                        on_playing();
                        return;
                    }
                    Ok(Some(_)) => {}
                    Ok(None) | Err(_) => return,
                }
            }
            _ = ticker.tick() => {
                if write_half.write_all(poll_cmds.as_bytes()).await.is_err() {
                    return;
                }
            }
        }
    }
}

async fn connect_with_retry(socket_path: &Path) -> Option<UnixStream> {
    for _ in 0..MAX_CONNECT_ATTEMPTS {
        if let Ok(stream) = UnixStream::connect(socket_path).await {
            return Some(stream);
        }
        sleep(RETRY_DELAY).await;
    }
    None
}

#[cfg(test)]
mod tests {
    use tokio::net::UnixListener;

    use super::*;

    #[test]
    fn detects_mpv_playback_events() {
        assert!(is_playback_started_line(r#"{"event":"playback-restart"}"#));
        assert!(is_playback_started_line(r#"{"event":"file-loaded"}"#));
        assert!(is_playback_started_line(
            r#"{"event":"property-change","id":1,"name":"time-pos","data":0.42}"#
        ));
        assert!(is_playback_started_line(
            r#"{"data":1.5,"request_id":0,"error":"success"}"#
        ));
        assert!(!is_playback_started_line(
            r#"{"event":"property-change","id":1,"name":"time-pos","data":null}"#
        ));
        assert!(!is_playback_started_line(
            r#"{"error":"property unavailable"}"#
        ));
        assert!(!is_playback_started_line(""));
    }

    #[tokio::test]
    async fn watcher_fires_callback_on_playback_event() {
        let sock_path = make_ipc_socket_path();
        let _ = std::fs::remove_file(&sock_path);
        let listener = UnixListener::bind(&sock_path).expect("bind unix socket");

        let server = tokio::spawn(async move {
            let (mut conn, _) = listener.accept().await.expect("accept");
            conn.write_all(b"{\"event\":\"file-loaded\"}\n")
                .await
                .expect("write event");
        });

        let mut fired = false;
        watch_until_playing(&sock_path, || fired = true).await;
        server.await.expect("server join");
        let _ = std::fs::remove_file(&sock_path);
        assert!(fired);
    }
}
