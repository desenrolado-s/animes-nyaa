use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncWrite, AsyncWriteExt, BufReader};
use tokio::time::{interval, sleep};

#[cfg(unix)]
use tokio::net::UnixStream;
#[cfg(windows)]
use tokio::net::windows::named_pipe::ClientOptions;

const MAX_CONNECT_ATTEMPTS: usize = 100;
const RETRY_DELAY: Duration = Duration::from_millis(50);
const STARTUP_POLL_INTERVAL: Duration = Duration::from_millis(200);
const PROGRESS_POLL_INTERVAL: Duration = Duration::from_secs(2);

// NOTE: Keep socket path compact under temp_dir to stay within Linux's 108-byte sun_path limit.
// On Windows, mpv --input-ipc-server uses named pipes under \\.\pipe\.
#[must_use]
pub fn make_ipc_socket_path() -> PathBuf {
    let pid = std::process::id();
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.subsec_nanos());
    #[cfg(windows)]
    {
        return PathBuf::from(format!(r"\\.\pipe\nyaa-mpv-{pid}-{nanos:08x}"));
    }
    #[cfg(not(windows))]
    {
        std::env::temp_dir().join(format!("nyaa-mpv-{pid}-{nanos:08x}.sock"))
    }
}

#[must_use]
pub fn is_playback_started_line(line: &str) -> bool {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return false;
    }

    if let Ok(msg) = serde_json::from_str::<Value>(trimmed) {
        if let Some(event) = msg.get("event").and_then(Value::as_str) {
            if event == "playback-restart" {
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
            && msg.get("request_id")
                .and_then(Value::as_i64)
                .is_none_or(|id| matches!(id, 0..=2))
            && msg.get("data").is_some_and(Value::is_number)
        {
            return true;
        }
    }

    // Only treat playback-restart (not file-loaded) as started: file-loaded fires
    // right after header parsing, before an initial --start seek buffers or maps the window.
    trimmed.contains("\"playback-restart\"")
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum IpcProgressEvent {
    Position(f64),
    Duration(f64),
    Percent(f64),
    Eof,
}

#[must_use]
pub fn parse_progress_event(line: &str) -> Option<IpcProgressEvent> {
    let trimmed = line.trim();
    let msg = serde_json::from_str::<Value>(trimmed).ok()?;
    if msg.get("event").and_then(Value::as_str) == Some("property-change") {
        let name = msg.get("name").and_then(Value::as_str)?;
        let data = msg.get("data")?;
        return match name {
            "time-pos" | "playback-time" => data.as_f64().map(|v| IpcProgressEvent::Position(v.max(0.0))),
            "duration" => data.as_f64().map(|v| IpcProgressEvent::Duration(v.max(0.0))),
            "percent-pos" => data.as_f64().map(|v| IpcProgressEvent::Percent(v.clamp(0.0, 100.0))),
            "eof-reached" if data.as_bool() == Some(true) => Some(IpcProgressEvent::Eof),
            _ => None,
        };
    }
    if msg.get("error").and_then(Value::as_str) == Some("success") {
        let request_id = msg.get("request_id").and_then(Value::as_i64)?;
        let data = msg.get("data")?;
        return match request_id {
            1 | 2 => data.as_f64().map(|v| IpcProgressEvent::Position(v.max(0.0))),
            5 => data.as_f64().map(|v| IpcProgressEvent::Duration(v.max(0.0))),
            6 => data.as_f64().map(|v| IpcProgressEvent::Percent(v.clamp(0.0, 100.0))),
            7 if data.as_bool() == Some(true) => Some(IpcProgressEvent::Eof),
            _ => None,
        };
    }
    None
}

pub async fn watch_until_playing<F>(socket_path: &Path, mut on_playing: F)
where
    F: FnMut(),
{
    let Some(stream) = connect_with_retry(socket_path).await else {
        return;
    };

    let (read_half, mut write_half) = tokio::io::split(stream);
    let observe_cmds = concat!(
        "{\"command\":[\"observe_property\",1,\"time-pos\"]}\n",
        "{\"command\":[\"observe_property\",2,\"playback-time\"]}\n",
        "{\"command\":[\"get_property\",\"time-pos\"],\"request_id\":1}\n",
        "{\"command\":[\"get_property\",\"playback-time\"],\"request_id\":2}\n",
    );
    if write_half.write_all(observe_cmds.as_bytes()).await.is_err() {
        return;
    }

    let mut lines = BufReader::new(read_half).lines();
    let mut ticker = interval(STARTUP_POLL_INTERVAL);
    let poll_cmds = concat!(
        "{\"command\":[\"get_property\",\"time-pos\"],\"request_id\":1}\n",
        "{\"command\":[\"get_property\",\"playback-time\"],\"request_id\":2}\n",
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

fn effective_percent(pos: f64, dur: f64, pct: f64) -> f64 {
    if pct > 0.0 {
        pct.clamp(0.0, 100.0)
    } else if dur > 0.0 && pos <= dur + 1.0 {
        (pos / dur * 100.0).clamp(0.0, 100.0)
    } else {
        0.0
    }
}

pub async fn watch_playback<FPlay, FProg, FEof>(
    socket_path: &Path,
    mut on_playing: FPlay,
    mut on_progress: FProg,
    mut on_eof: FEof,
) where
    FPlay: FnMut(),
    FProg: FnMut(f64, f64, f64),
    FEof: FnMut(),
{
    let Some(stream) = connect_with_retry(socket_path).await else {
        return;
    };

    let (read_half, mut write_half) = tokio::io::split(stream);
    let observe_cmds = concat!(
        "{\"command\":[\"observe_property\",1,\"time-pos\"]}\n",
        "{\"command\":[\"observe_property\",2,\"playback-time\"]}\n",
        "{\"command\":[\"observe_property\",5,\"duration\"]}\n",
        "{\"command\":[\"observe_property\",6,\"percent-pos\"]}\n",
        "{\"command\":[\"observe_property\",7,\"eof-reached\"]}\n",
        "{\"command\":[\"get_property\",\"time-pos\"],\"request_id\":1}\n",
        "{\"command\":[\"get_property\",\"playback-time\"],\"request_id\":2}\n",
        "{\"command\":[\"get_property\",\"duration\"],\"request_id\":5}\n",
        "{\"command\":[\"get_property\",\"percent-pos\"],\"request_id\":6}\n",
    );
    if write_half.write_all(observe_cmds.as_bytes()).await.is_err() {
        return;
    }

    let mut lines = BufReader::new(read_half).lines();
    let mut startup_ticker = interval(STARTUP_POLL_INTERVAL);
    let mut progress_ticker = interval(PROGRESS_POLL_INTERVAL);
    let startup_poll_cmds = concat!(
        "{\"command\":[\"get_property\",\"time-pos\"],\"request_id\":1}\n",
        "{\"command\":[\"get_property\",\"playback-time\"],\"request_id\":2}\n",
    );
    let progress_poll_cmds = concat!(
        "{\"command\":[\"get_property\",\"time-pos\"],\"request_id\":1}\n",
        "{\"command\":[\"get_property\",\"duration\"],\"request_id\":5}\n",
        "{\"command\":[\"get_property\",\"percent-pos\"],\"request_id\":6}\n",
    );

    let mut playing_emitted = false;
    let mut last_pos = 0.0_f64;
    let mut last_dur = 0.0_f64;
    let mut last_pct = 0.0_f64;
    let mut last_emit = Instant::now()
        .checked_sub(PROGRESS_POLL_INTERVAL)
        .unwrap_or_else(Instant::now);

    loop {
        tokio::select! {
            line_result = lines.next_line() => {
                match line_result {
                    Ok(Some(line)) => {
                        if !playing_emitted && is_playback_started_line(&line) {
                            playing_emitted = true;
                            on_playing();
                        }
                        match parse_progress_event(&line) {
                            Some(IpcProgressEvent::Position(pos)) => {
                                last_pos = pos;
                                if playing_emitted
                                    && last_emit.elapsed() >= PROGRESS_POLL_INTERVAL
                                    && (last_pos > 0.0 || last_pct > 0.0)
                                {
                                    last_emit = Instant::now();
                                    on_progress(last_pos, last_dur, effective_percent(last_pos, last_dur, last_pct));
                                }
                            }
                            Some(IpcProgressEvent::Duration(dur)) => last_dur = dur,
                            Some(IpcProgressEvent::Percent(pct)) => last_pct = pct,
                            Some(IpcProgressEvent::Eof) => {
                                let pct = effective_percent(last_pos, last_dur, last_pct);
                                if playing_emitted && (last_pos > 0.0 || pct > 0.0) {
                                    on_progress(last_pos, last_dur, pct);
                                }
                                on_eof();
                            }
                            None => {}
                        }
                    }
                    Ok(None) | Err(_) => {
                        if playing_emitted && (last_pos > 0.0 || last_pct > 0.0) {
                            on_progress(last_pos, last_dur, effective_percent(last_pos, last_dur, last_pct));
                        }
                        return;
                    }
                }
            }
            _ = startup_ticker.tick(), if !playing_emitted => {
                if write_half.write_all(startup_poll_cmds.as_bytes()).await.is_err() {
                    return;
                }
            }
            _ = progress_ticker.tick(), if playing_emitted => {
                if write_half.write_all(progress_poll_cmds.as_bytes()).await.is_err() {
                    return;
                }
            }
        }
    }
}

#[cfg(unix)]
async fn connect_with_retry(socket_path: &Path) -> Option<impl AsyncRead + AsyncWrite + Unpin> {
    for _ in 0..MAX_CONNECT_ATTEMPTS {
        if let Ok(stream) = UnixStream::connect(socket_path).await {
            return Some(stream);
        }
        sleep(RETRY_DELAY).await;
    }
    None
}

#[cfg(windows)]
async fn connect_with_retry(socket_path: &Path) -> Option<impl AsyncRead + AsyncWrite + Unpin> {
    for _ in 0..MAX_CONNECT_ATTEMPTS {
        if let Ok(client) = ClientOptions::new().open(socket_path) {
            return Some(client);
        }
        sleep(RETRY_DELAY).await;
    }
    None
}

#[cfg(all(test, unix))]
mod tests {
    use tokio::net::UnixListener;

    use super::*;

    #[test]
    fn detects_mpv_playback_events() {
        assert!(is_playback_started_line(r#"{"event":"playback-restart"}"#));
        assert!(!is_playback_started_line(r#"{"event":"file-loaded"}"#));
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
                .expect("write early event");
            conn.write_all(b"{\"event\":\"playback-restart\"}\n")
                .await
                .expect("write event");
        });

        let mut fired = false;
        watch_until_playing(&sock_path, || fired = true).await;
        server.await.expect("server join");
        let _ = std::fs::remove_file(&sock_path);
        assert!(fired);
    }

    #[test]
    fn parses_mpv_progress_and_eof_events() {
        assert_eq!(
            parse_progress_event(r#"{"event":"property-change","id":1,"name":"time-pos","data":125.5}"#),
            Some(IpcProgressEvent::Position(125.5))
        );
        assert_eq!(
            parse_progress_event(r#"{"data":1440.0,"request_id":5,"error":"success"}"#),
            Some(IpcProgressEvent::Duration(1440.0))
        );
        assert_eq!(
            parse_progress_event(r#"{"event":"property-change","id":6,"name":"percent-pos","data":82.4}"#),
            Some(IpcProgressEvent::Percent(82.4))
        );
        assert_eq!(
            parse_progress_event(r#"{"event":"property-change","id":7,"name":"eof-reached","data":true}"#),
            Some(IpcProgressEvent::Eof)
        );
        assert!(!is_playback_started_line(
            r#"{"data":1440.0,"request_id":5,"error":"success"}"#
        ));
    }
}
