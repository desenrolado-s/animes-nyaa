use std::io::SeekFrom;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex};

use anyhow::{Context, Result};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncSeek, AsyncSeekExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::task::{AbortHandle, JoinHandle};

const MAX_HEADER_BYTES: usize = 16 * 1024;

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

        let task = tokio::spawn(async move {
            loop {
                let Ok((socket, _peer)) = listener.accept().await else {
                    break;
                };
                let factory = Arc::clone(&factory);
                tokio::spawn(async move {
                    let _ = handle_connection(socket, file_len, factory).await;
                });
            }
        });

        Ok(Self {
            addr,
            task,
            background_tasks: Mutex::new(Vec::new()),
        })
    }

    #[must_use]
    pub fn stream_url(&self) -> String {
        format!("http://{}/stream", self.addr)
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
        socket.flush().await?;
        return Ok(());
    }

    let mut stream = open_stream()?;
    if start > 0 {
        stream.seek(SeekFrom::Start(start)).await?;
    }
    let mut limited = stream.take(content_len);
    tokio::io::copy(&mut limited, &mut socket).await?;
    socket.flush().await?;
    Ok(())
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
}
