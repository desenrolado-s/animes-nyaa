use std::collections::BTreeMap;
use std::io::SeekFrom;
use std::net::SocketAddr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;

use anyhow::{Context, Result};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncSeek, AsyncSeekExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::task::{AbortHandle, JoinHandle};

const MAX_HEADER_BYTES: usize = 16 * 1024;
const FIRST_CHUNK_BYTES: usize = 64 * 1024;

#[derive(Debug, Clone)]
pub struct RequestSnapshot {
    pub id: u64,
    pub start: u64,
    pub end: u64,
    pub elapsed_secs: u64,
    pub first_byte_ms: Option<u64>,
    pub bytes_sent: u64,
}

#[derive(Debug, Clone)]
struct ActiveRequest {
    start: u64,
    end: u64,
    started_at: Instant,
    first_byte_ms: Option<u64>,
    bytes_sent: u64,
}

type TelemetryCallback = dyn Fn(&str) + Send + Sync + 'static;

#[derive(Default)]
pub struct StreamTelemetry {
    next_id: AtomicU64,
    active: Mutex<BTreeMap<u64, ActiveRequest>>,
    sink: Mutex<Option<Arc<TelemetryCallback>>>,
}

impl StreamTelemetry {
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    pub fn set_sink<F>(&self, callback: F)
    where
        F: Fn(&str) + Send + Sync + 'static,
    {
        if let Ok(mut guard) = self.sink.lock() {
            *guard = Some(Arc::new(callback));
        }
    }

    fn emit(&self, line: &str) {
        let cb = self.sink.lock().ok().and_then(|g| g.clone());
        if let Some(callback) = cb {
            callback(line);
        }
    }

    fn register(&self, start: u64, end: u64, file_len: u64) -> u64 {
        let id = self.next_id.fetch_add(1, Ordering::Relaxed) + 1;
        if let Ok(mut guard) = self.active.lock() {
            guard.insert(
                id,
                ActiveRequest {
                    start,
                    end,
                    started_at: Instant::now(),
                    first_byte_ms: None,
                    bytes_sent: 0,
                },
            );
        }
        let pct = byte_pct(start, file_len);
        self.emit(&format!(
            "REQ#{id} OPEN bytes={start}-{end}/{file_len} ({pct:.1}%)"
        ));
        id
    }

    fn mark_first_byte(&self, id: u64, n: usize) {
        let mut info = None;
        if let Ok(mut guard) = self.active.lock()
            && let Some(req) = guard.get_mut(&id)
        {
            let ms = req.started_at.elapsed().as_millis() as u64;
            req.first_byte_ms = Some(ms);
            req.bytes_sent = n as u64;
            info = Some((req.start, req.end, ms));
        }
        if let Some((start, end, ms)) = info {
            self.emit(&format!(
                "REQ#{id} FIRST_BYTE wait={ms}ms first_chunk={n}B bytes={start}-{end}"
            ));
        }
    }

    fn add_bytes(&self, id: u64, n: u64) {
        if let Ok(mut guard) = self.active.lock()
            && let Some(req) = guard.get_mut(&id)
        {
            req.bytes_sent = req.bytes_sent.saturating_add(n);
        }
    }

    fn finish(&self, id: u64, outcome: &str) {
        let removed = self.active.lock().ok().and_then(|mut g| g.remove(&id));
        if let Some(req) = removed {
            let ms = req.started_at.elapsed().as_millis() as u64;
            let wait = req
                .first_byte_ms
                .map_or_else(|| "none".to_string(), |v| format!("{v}ms"));
            self.emit(&format!(
                "REQ#{id} CLOSE {outcome} elapsed={ms}ms first_byte={wait} sent={}B bytes={}-{}",
                req.bytes_sent, req.start, req.end
            ));
        }
    }

    #[must_use]
    pub fn snapshots(&self) -> Vec<RequestSnapshot> {
        let Ok(guard) = self.active.lock() else {
            return Vec::new();
        };
        guard
            .iter()
            .map(|(&id, req)| RequestSnapshot {
                id,
                start: req.start,
                end: req.end,
                elapsed_secs: req.started_at.elapsed().as_secs(),
                first_byte_ms: req.first_byte_ms,
                bytes_sent: req.bytes_sent,
            })
            .collect()
    }

    #[must_use]
    pub fn waiting_summary(&self, file_len: u64, piece_info: Option<(u64, u32)>) -> Option<String> {
        let snaps = self.snapshots();
        if snaps.is_empty() {
            return None;
        }
        let target = snaps
            .iter()
            .filter(|s| s.first_byte_ms.is_none())
            .max_by_key(|s| s.elapsed_secs)
            .or_else(|| snaps.iter().max_by_key(|s| s.id))?;
        let pct = byte_pct(target.start, file_len);
        let piece_label = piece_info.and_then(|(file_offset, piece_len)| {
            (piece_len > 0).then(|| {
                let piece_id = file_offset.saturating_add(target.start) / u64::from(piece_len);
                format!("peça #{piece_id}")
            })
        });
        if target.first_byte_ms.is_none() {
            let detail = match piece_label {
                Some(p) => format!("{p}, {}s", target.elapsed_secs),
                None => format!("{}s", target.elapsed_secs),
            };
            Some(format!("aguardando {pct:.1}% ({detail})"))
        } else {
            let detail = match piece_label {
                Some(p) => format!(" ({p})"),
                None => String::new(),
            };
            Some(format!("lendo {pct:.1}%{detail}"))
        }
    }
}

fn byte_pct(pos: u64, file_len: u64) -> f64 {
    if file_len == 0 {
        0.0
    } else {
        (pos.min(file_len) as f64 / file_len as f64) * 100.0
    }
}

struct RequestGuard {
    telemetry: Arc<StreamTelemetry>,
    id: u64,
    finished: bool,
}

impl RequestGuard {
    fn new(telemetry: Arc<StreamTelemetry>, start: u64, end: u64, file_len: u64) -> Self {
        let id = telemetry.register(start, end, file_len);
        Self {
            telemetry,
            id,
            finished: false,
        }
    }

    fn complete(mut self, outcome: &str) {
        self.finished = true;
        self.telemetry.finish(self.id, outcome);
    }
}

impl Drop for RequestGuard {
    fn drop(&mut self) {
        if !self.finished {
            self.telemetry.finish(self.id, "aborted");
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ByteRange {
    pub start: u64,
    pub end: u64,
}

impl ByteRange {
    #[must_use]
    pub const fn len(self) -> u64 {
        self.end - self.start + 1
    }

    #[must_use]
    pub const fn is_empty(self) -> bool {
        false
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RangeResult {
    Satisfiable(ByteRange),
    Unsatisfiable,
    Ignore,
}

#[must_use]
pub fn parse_byte_range(header_value: &str, file_len: u64) -> RangeResult {
    let Some(spec) = header_value.trim().strip_prefix("bytes=") else {
        return RangeResult::Ignore;
    };
    if spec.contains(',') {
        return RangeResult::Ignore;
    }
    let Some((raw_start, raw_end)) = spec.split_once('-') else {
        return RangeResult::Ignore;
    };
    if file_len == 0 {
        return RangeResult::Unsatisfiable;
    }

    let raw_start = raw_start.trim();
    let raw_end = raw_end.trim();

    if raw_start.is_empty() {
        let Ok(suffix) = raw_end.parse::<u64>() else {
            return RangeResult::Ignore;
        };
        if suffix == 0 {
            return RangeResult::Unsatisfiable;
        }
        let start = file_len.saturating_sub(suffix);
        return RangeResult::Satisfiable(ByteRange {
            start,
            end: file_len - 1,
        });
    }

    let Ok(start) = raw_start.parse::<u64>() else {
        return RangeResult::Ignore;
    };
    if start >= file_len {
        return RangeResult::Unsatisfiable;
    }

    let end = if raw_end.is_empty() {
        file_len - 1
    } else {
        let Ok(parsed_end) = raw_end.parse::<u64>() else {
            return RangeResult::Ignore;
        };
        if parsed_end < start {
            return RangeResult::Unsatisfiable;
        }
        parsed_end.min(file_len - 1)
    };

    RangeResult::Satisfiable(ByteRange { start, end })
}

pub struct StreamServer {
    addr: SocketAddr,
    task: JoinHandle<()>,
    background_tasks: Mutex<Vec<AbortHandle>>,
    telemetry: Arc<StreamTelemetry>,
}

impl StreamServer {
    pub async fn start<F, S>(file_len: u64, open_stream: F) -> Result<Self>
    where
        F: Fn() -> Result<S> + Send + Sync + 'static,
        S: AsyncRead + AsyncSeek + Unpin + Send + 'static,
    {
        let listener = TcpListener::bind(("127.0.0.1", 0))
            .await
            .context("failed to bind local HTTP stream listener")?;
        let addr = listener
            .local_addr()
            .context("failed to read local HTTP stream address")?;
        let factory = Arc::new(open_stream);
        let telemetry = Arc::new(StreamTelemetry::new());
        let telemetry_for_loop = Arc::clone(&telemetry);

        let task = tokio::spawn(async move {
            loop {
                let Ok((socket, _peer)) = listener.accept().await else {
                    break;
                };
                let factory = Arc::clone(&factory);
                let telemetry = Arc::clone(&telemetry_for_loop);
                tokio::spawn(async move {
                    let _ = handle_connection(socket, file_len, factory, telemetry).await;
                });
            }
        });

        Ok(Self {
            addr,
            task,
            background_tasks: Mutex::new(Vec::new()),
            telemetry,
        })
    }

    #[must_use]
    pub fn stream_url(&self) -> String {
        format!("http://{}/stream", self.addr)
    }

    #[must_use]
    pub fn telemetry(&self) -> Arc<StreamTelemetry> {
        Arc::clone(&self.telemetry)
    }

    pub fn attach_task(&self, handle: AbortHandle) {
        if let Ok(mut guard) = self.background_tasks.lock() {
            guard.push(handle);
        } else {
            handle.abort();
        }
    }

    pub fn shutdown(self) {
        self.task.abort();
        if let Ok(mut guard) = self.background_tasks.lock() {
            for handle in guard.drain(..) {
                handle.abort();
            }
        }
    }
}

async fn handle_connection<F, S>(
    mut socket: TcpStream,
    file_len: u64,
    open_stream: Arc<F>,
    telemetry: Arc<StreamTelemetry>,
) -> Result<()>
where
    F: Fn() -> Result<S> + Send + Sync + 'static,
    S: AsyncRead + AsyncSeek + Unpin + Send + 'static,
{
    let request = read_http_headers(&mut socket).await?;
    let mut lines = request.lines();
    let Some(request_line) = lines.next() else {
        return Ok(());
    };
    let mut parts = request_line.split_whitespace();
    let method = parts.next().unwrap_or("");
    let is_head = match method {
        "GET" => false,
        "HEAD" => true,
        _ => {
            socket
                .write_all(b"HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                .await?;
            return Ok(());
        }
    };

    let range_header = lines.find_map(|line| {
        let (name, value) = line.split_once(':')?;
        if name.trim().eq_ignore_ascii_case("range") {
            Some(value.trim())
        } else {
            None
        }
    });

    let (status_line, range) = match range_header.map(|val| parse_byte_range(val, file_len)) {
        Some(RangeResult::Unsatisfiable) => {
            let response = format!(
                "HTTP/1.1 416 Range Not Satisfiable\r\n\
                 Content-Range: bytes */{file_len}\r\n\
                 Content-Length: 0\r\n\
                 Connection: close\r\n\r\n"
            );
            socket.write_all(response.as_bytes()).await?;
            return Ok(());
        }
        Some(RangeResult::Satisfiable(r)) => ("HTTP/1.1 206 Partial Content", Some(r)),
        Some(RangeResult::Ignore) | None => ("HTTP/1.1 200 OK", None),
    };

    let (start, content_len) = match range {
        Some(r) => (r.start, r.len()),
        None => (0, file_len),
    };

    let mut headers = format!(
        "{status_line}\r\n\
         Accept-Ranges: bytes\r\n\
         Content-Type: application/octet-stream\r\n\
         Content-Length: {content_len}\r\n\
         Connection: close\r\n"
    );
    if let Some(r) = range {
        headers.push_str(&format!("Content-Range: bytes {}-{}/{file_len}\r\n", r.start, r.end));
    }
    headers.push_str("\r\n");
    socket.write_all(headers.as_bytes()).await?;

    if is_head || content_len == 0 {
        if is_head {
            telemetry.emit(&format!("HEAD file_len={file_len}"));
        }
        socket.flush().await?;
        return Ok(());
    }

    let end = start.saturating_add(content_len.saturating_sub(1));
    let guard = RequestGuard::new(Arc::clone(&telemetry), start, end, file_len);
    let mut stream = open_stream()?;
    if start > 0 {
        stream.seek(SeekFrom::Start(start)).await?;
    }
    let mut limited = stream.take(content_len);
    let (mut sock_read, mut sock_write) = socket.split();
    let disconnect = wait_for_client_disconnect(&mut sock_read);
    tokio::pin!(disconnect);

    let mut buf = vec![0u8; (content_len as usize).min(FIRST_CHUNK_BYTES)];
    let first_read = tokio::select! {
        res = limited.read(&mut buf) => match res {
            Ok(n) => n,
            Err(err) => {
                guard.complete(&format!("read_err:{err}"));
                return Err(err.into());
            }
        },
        () = &mut disconnect => {
            drop(limited);
            guard.complete("client_closed");
            return Ok(());
        }
    };
    if first_read == 0 {
        guard.complete("eof");
        sock_write.flush().await?;
        return Ok(());
    }
    telemetry.mark_first_byte(guard.id, first_read);
    if let Err(err) = sock_write.write_all(&buf[..first_read]).await {
        guard.complete(&format!("write_err:{err}"));
        return Err(err.into());
    }

    loop {
        let n = tokio::select! {
            res = limited.read(&mut buf) => match res {
                Ok(n) => n,
                Err(err) => {
                    guard.complete(&format!("read_err:{err}"));
                    return Err(err.into());
                }
            },
            () = &mut disconnect => {
                drop(limited);
                guard.complete("client_closed");
                return Ok(());
            }
        };
        if n == 0 {
            let _ = sock_write.flush().await;
            guard.complete("ok");
            return Ok(());
        }
        if let Err(err) = sock_write.write_all(&buf[..n]).await {
            guard.complete(&format!("copy_err:{err}"));
            return Err(err.into());
        }
        telemetry.add_bytes(guard.id, n as u64);
    }
}

async fn wait_for_client_disconnect(reader: &mut tokio::net::tcp::ReadHalf<'_>) {
    let mut drain = [0u8; 64];
    loop {
        match reader.read(&mut drain).await {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
    }
}

async fn read_http_headers(socket: &mut TcpStream) -> Result<String> {
    let mut buf = Vec::with_capacity(1024);
    let mut chunk = [0u8; 1024];
    while buf.len() < MAX_HEADER_BYTES {
        let read = socket.read(&mut chunk).await?;
        if read == 0 {
            break;
        }
        buf.extend_from_slice(&chunk[..read]);
        if buf.windows(4).any(|window| window == b"\r\n\r\n") {
            break;
        }
    }
    Ok(String::from_utf8_lossy(&buf).into_owned())
}

#[cfg(test)]
mod tests {
    use std::io::Cursor;

    use super::*;

    #[test]
    fn parses_valid_and_invalid_byte_ranges() {
        assert_eq!(
            parse_byte_range("bytes=0-", 1000),
            RangeResult::Satisfiable(ByteRange { start: 0, end: 999 })
        );
        assert_eq!(
            parse_byte_range("bytes=100-199", 1000),
            RangeResult::Satisfiable(ByteRange { start: 100, end: 199 })
        );
        assert_eq!(
            parse_byte_range("bytes=500-5000", 1000),
            RangeResult::Satisfiable(ByteRange { start: 500, end: 999 })
        );
        assert_eq!(
            parse_byte_range("bytes=-250", 1000),
            RangeResult::Satisfiable(ByteRange { start: 750, end: 999 })
        );
        assert_eq!(parse_byte_range("bytes=1000-", 1000), RangeResult::Unsatisfiable);
        assert_eq!(parse_byte_range("bytes=500-400", 1000), RangeResult::Unsatisfiable);
        assert_eq!(parse_byte_range("items=0-5", 1000), RangeResult::Ignore);
    }

    #[tokio::test]
    async fn serves_full_and_partial_http_requests() {
        let payload = Arc::new(b"0123456789abcdef".to_vec());
        let data = Arc::clone(&payload);
        let server = StreamServer::start(payload.len() as u64, move || {
            Ok(Cursor::new(data.as_ref().clone()))
        })
        .await
        .expect("server starts");

        let addr = server.addr;

        let mut client = TcpStream::connect(addr).await.expect("connect");
        client
            .write_all(b"GET /stream HTTP/1.1\r\nHost: localhost\r\n\r\n")
            .await
            .expect("write");
        let mut response = String::new();
        client.read_to_string(&mut response).await.expect("read");
        assert!(response.starts_with("HTTP/1.1 200 OK\r\n"));
        assert!(response.ends_with("\r\n\r\n0123456789abcdef"));

        let mut client = TcpStream::connect(addr).await.expect("connect");
        client
            .write_all(b"GET /stream HTTP/1.1\r\nHost: localhost\r\nRange: bytes=4-9\r\n\r\n")
            .await
            .expect("write");
        let mut response = String::new();
        client.read_to_string(&mut response).await.expect("read");
        assert!(response.starts_with("HTTP/1.1 206 Partial Content\r\n"));
        assert!(response.contains("Content-Range: bytes 4-9/16\r\n"));
        assert!(response.ends_with("\r\n\r\n456789"));

        let mut client = TcpStream::connect(addr).await.expect("connect");
        client
            .write_all(b"GET /stream HTTP/1.1\r\nHost: localhost\r\nRange: bytes=99-120\r\n\r\n")
            .await
            .expect("write");
        let mut response = String::new();
        client.read_to_string(&mut response).await.expect("read");
        assert!(response.starts_with("HTTP/1.1 416 Range Not Satisfiable\r\n"));

        server.shutdown();
    }

    #[test]
    fn telemetry_tracks_waiting_summary_and_events() {
        let events = Arc::new(Mutex::new(Vec::new()));
        let sink_events = Arc::clone(&events);
        let telemetry = StreamTelemetry::new();
        telemetry.set_sink(move |line| {
            sink_events.lock().expect("lock").push(line.to_string());
        });

        let id = telemetry.register(990, 999, 1000);
        let summary = telemetry
            .waiting_summary(1000, Some((1000, 100)))
            .expect("waiting summary");
        assert!(summary.contains("aguardando 99.0%"), "got: {summary}");
        assert!(summary.contains("peça #19"), "got: {summary}");

        telemetry.mark_first_byte(id, 10);
        let reading = telemetry
            .waiting_summary(1000, Some((1000, 100)))
            .expect("reading summary");
        assert!(reading.contains("lendo 99.0%"), "got: {reading}");

        telemetry.finish(id, "ok");
        assert!(telemetry.waiting_summary(1000, Some((1000, 100))).is_none());
        let logged = events.lock().expect("lock");
        assert_eq!(logged.len(), 3);
        assert!(logged[0].contains("OPEN bytes=990-999/1000"));
        assert!(logged[1].contains("FIRST_BYTE"));
        assert!(logged[2].contains("CLOSE ok"));
    }

    #[tokio::test]
    async fn drops_blocked_stream_when_client_closes_socket() {
        use std::pin::Pin;
        use std::sync::atomic::AtomicBool;
        use std::task::{Context, Poll};
        use tokio::sync::Notify;

        struct PendingStream {
            dropped: Arc<AtomicBool>,
            notify: Arc<Notify>,
        }

        impl AsyncRead for PendingStream {
            fn poll_read(
                self: Pin<&mut Self>,
                _cx: &mut Context<'_>,
                _buf: &mut tokio::io::ReadBuf<'_>,
            ) -> Poll<std::io::Result<()>> {
                Poll::Pending
            }
        }

        impl AsyncSeek for PendingStream {
            fn start_seek(self: Pin<&mut Self>, _position: SeekFrom) -> std::io::Result<()> {
                Ok(())
            }

            fn poll_complete(
                self: Pin<&mut Self>,
                _cx: &mut Context<'_>,
            ) -> Poll<std::io::Result<u64>> {
                Poll::Ready(Ok(0))
            }
        }

        impl Drop for PendingStream {
            fn drop(&mut self) {
                self.dropped.store(true, Ordering::SeqCst);
                self.notify.notify_one();
            }
        }

        let dropped = Arc::new(AtomicBool::new(false));
        let notify = Arc::new(Notify::new());
        let dropped_for_server = Arc::clone(&dropped);
        let notify_for_server = Arc::clone(&notify);
        let server = StreamServer::start(1000, move || {
            Ok(PendingStream {
                dropped: Arc::clone(&dropped_for_server),
                notify: Arc::clone(&notify_for_server),
            })
        })
        .await
        .expect("server starts");

        let events = Arc::new(Mutex::new(Vec::new()));
        let sink_events = Arc::clone(&events);
        server.telemetry().set_sink(move |line| {
            sink_events.lock().expect("lock").push(line.to_string());
        });

        let mut client = TcpStream::connect(server.addr).await.expect("connect");
        client
            .write_all(b"GET /stream HTTP/1.1\r\nHost: localhost\r\n\r\n")
            .await
            .expect("write");
        let mut hdr = [0u8; 256];
        let _ = client.read(&mut hdr).await.expect("read headers");
        assert!(!dropped.load(Ordering::SeqCst));

        // Client hangs up while the stream is still blocked waiting for a piece.
        drop(client);
        tokio::time::timeout(std::time::Duration::from_secs(2), notify.notified())
            .await
            .expect("blocked stream must be dropped promptly after client disconnect");
        assert!(dropped.load(Ordering::SeqCst));

        tokio::time::sleep(std::time::Duration::from_millis(20)).await;
        let logged = events.lock().expect("lock");
        assert!(
            logged.iter().any(|l| l.contains("CLOSE client_closed")),
            "expected client_closed event, got: {logged:?}"
        );
        server.shutdown();
    }
}
