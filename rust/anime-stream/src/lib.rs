pub mod cli;
pub mod http_stream;
pub mod mpv_ipc;

use std::collections::HashSet;
use std::io::{Read, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, bail};
use librqbit::{AddTorrent, AddTorrentOptions, AddTorrentResponse, Session, SessionOptions};
use tokio::io::{AsyncReadExt, AsyncSeekExt, AsyncWriteExt};
use tokio::process::Command as TokioCommand;
use tokio::time::timeout;

#[cfg(unix)]
async fn wait_for_shutdown_signal() -> Result<()> {
    use tokio::signal::unix::{SignalKind, signal};
    let mut sigint = signal(SignalKind::interrupt()).context("failed to bind SIGINT")?;
    let mut sigterm = signal(SignalKind::terminate()).context("failed to bind SIGTERM")?;
    let mut sighup = signal(SignalKind::hangup()).context("failed to bind SIGHUP")?;
    tokio::select! {
        _ = sigint.recv() => Ok(()),
        _ = sigterm.recv() => Ok(()),
        _ = sighup.recv() => Ok(()),
    }
}

#[cfg(not(unix))]
async fn wait_for_shutdown_signal() -> Result<()> {
    let _ = tokio::signal::ctrl_c().await;
    Ok(())
}

use crate::cli::{
    Command, DownloadArgs, ServeArgs, StreamArgs, format_size, is_safe_playback_dir,
    select_largest_file,
};
use crate::http_stream::StreamServer;
use crate::mpv_ipc::{make_ipc_socket_path, watch_playback};

pub async fn run(command: Command) -> Result<i32> {
    match command {
        Command::Stream(args) => run_stream(args).await,
        Command::Serve(args) => run_serve(args).await,
        Command::Download(args) => run_download(args).await,
        Command::List { magnet } => {
            run_list(&magnet).await?;
            Ok(0)
        }
    }
}

fn emit_status(message: &str) {
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "STATUS: {message}");
    let _ = stdout.flush();
}

fn emit_playing() {
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "STATUS:PLAYING Reproduzindo no mpv");
    let _ = stdout.flush();
}

fn emit_progress(pos: f64, dur: f64, pct: f64) {
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "PROGRESS:{pos:.2}:{dur:.2}:{pct:.2}");
    let _ = stdout.flush();
}

fn emit_eof() {
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "STATUS:EOF");
    let _ = stdout.flush();
}

fn emit_download_progress(pct: f64, copied: u64, total: u64) {
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "DOWNLOAD:{pct:.2}:{copied}:{total}");
    let _ = stdout.flush();
}

fn emit_download_done(dest: &Path) {
    let mut stdout = std::io::stdout().lock();
    let _ = writeln!(stdout, "DOWNLOAD_DONE:{}", dest.display());
    let _ = stdout.flush();
}

fn part_path_for(dest: &Path) -> PathBuf {
    let mut os = dest.as_os_str().to_os_string();
    os.push(".part");
    PathBuf::from(os)
}

fn ephemeral_session_options() -> SessionOptions {
    SessionOptions {
        disable_dht_persistence: true,
        fastresume: false,
        persistence: None,
        enable_upnp_port_forwarding: false,
        ..Default::default()
    }
}

async fn run_list(magnet: &str) -> Result<()> {
    let temp_dir = std::env::temp_dir().join(format!("anime-stream-list-{}", std::process::id()));
    tokio::fs::create_dir_all(&temp_dir)
        .await
        .with_context(|| format!("failed to create temp directory {}", temp_dir.display()))?;

    let result = async {
        let session = Session::new_with_opts(temp_dir.clone(), ephemeral_session_options())
            .await
            .context("failed to initialize BitTorrent session")?;

        let response = session
            .add_torrent(
                AddTorrent::from_url(magnet),
                Some(AddTorrentOptions {
                    list_only: true,
                    ..Default::default()
                }),
            )
            .await
            .context("failed to fetch torrent metadata")?;

        let AddTorrentResponse::ListOnly(list_only) = response else {
            bail!("unexpected torrent response while listing files");
        };

        let mut stdout = std::io::stdout().lock();
        for (index, details) in list_only.info.iter_file_details()?.enumerate() {
            let name = details
                .filename
                .to_string()
                .context("invalid torrent filename")?;
            let size = format_size(details.len);
            writeln!(stdout, "{index} {name} ({size})")?;
        }
        stdout.flush()?;
        session.stop().await;
        Ok(())
    }
    .await;

    let _ = tokio::fs::remove_dir_all(&temp_dir).await;
    result
}

fn resolve_stream_ipc_socket_from(raw: Option<&str>) -> PathBuf {
    if let Some(trimmed) = raw.map(str::trim).filter(|val| !val.is_empty()) {
        return PathBuf::from(trimmed);
    }
    make_ipc_socket_path()
}

fn resolve_stream_ipc_socket() -> PathBuf {
    let raw = std::env::var("ANIME_NYAA_IPC_SOCKET").ok();
    resolve_stream_ipc_socket_from(raw.as_deref())
}

async fn run_stream(args: StreamArgs) -> Result<i32> {
    tokio::fs::create_dir_all(&args.output_dir)
        .await
        .with_context(|| format!("failed to create output directory {}", args.output_dir.display()))?;

    let pid_file = args.output_dir.join("session.pid");
    let _ = tokio::fs::write(&pid_file, std::process::id().to_string()).await;

    let ipc_socket = resolve_stream_ipc_socket();
    let _ = tokio::fs::remove_file(&ipc_socket).await;

    emit_status("Conectando aos peers do torrent…");

    let session = Session::new_with_opts(args.output_dir.clone(), ephemeral_session_options())
        .await
        .context("failed to initialize BitTorrent session")?;

    let outcome = stream_with_session(Arc::clone(&session), &args, &ipc_socket).await;

    session.stop().await;
    let _ = tokio::fs::remove_file(&ipc_socket).await;
    cleanup_output_dir(&args.output_dir).await;

    outcome
}

async fn start_torrent_http_server(
    session: &Arc<Session>,
    magnet: &str,
    file_index: Option<usize>,
    prefetch_tail: bool,
) -> Result<(StreamServer, Arc<librqbit::ManagedTorrent>)> {
    let explicit_only_files = file_index.map(|idx| vec![idx]);
    let response = session
        .add_torrent(
            AddTorrent::from_url(magnet),
            Some(AddTorrentOptions {
                overwrite: true,
                paused: explicit_only_files.is_none(),
                only_files: explicit_only_files.clone(),
                ..Default::default()
            }),
        )
        .await
        .context("failed to add magnet torrent")?;

    let handle = match response {
        AddTorrentResponse::Added(_, handle) | AddTorrentResponse::AlreadyManaged(_, handle) => {
            handle
        }
        AddTorrentResponse::ListOnly(_) => {
            bail!("unexpected list-only response while starting stream");
        }
    };

    let file_lengths: Vec<u64> = handle
        .with_metadata(|meta| {
            meta.file_infos
                .iter()
                .map(|file_info| file_info.len)
                .collect()
        })
        .context("failed to read torrent file metadata")?;

    let selected_index = match file_index {
        Some(idx) => idx,
        None => select_largest_file(&file_lengths)
            .context("torrent contains no files to stream")?,
    };
    let Some(&file_len) = file_lengths.get(selected_index) else {
        bail!("Não existe arquivo no índice {selected_index} deste torrent.");
    };

    emit_status("Metadados carregados. Preparando episódio…");

    handle
        .wait_until_initialized()
        .await
        .context("failed while initializing torrent")?;

    if explicit_only_files.is_none() {
        let only_files = HashSet::from([selected_index]);
        session
            .update_only_files(&handle, &only_files)
            .await
            .context("failed to select target episode file")?;
        session
            .unpause(&handle)
            .await
            .context("failed to start torrent download")?;
    }

    let handle_for_server = Arc::clone(&handle);
    let server = StreamServer::start(file_len, move || {
        Arc::clone(&handle_for_server).stream(selected_index)
    })
    .await?;

    spawn_head_tail_prefetch(&server, Arc::clone(&handle), selected_index, file_len, prefetch_tail);
    Ok((server, handle))
}

fn spawn_head_tail_prefetch(
    server: &StreamServer,
    handle: Arc<librqbit::ManagedTorrent>,
    file_index: usize,
    file_len: u64,
    prefetch_tail: bool,
) {
    const HEAD_PREFETCH_BYTES: u64 = 2 * 1024 * 1024;
    const LIGHT_HEAD_BYTES: u64 = 256 * 1024;
    const TAIL_PREFETCH_BYTES: u64 = 2 * 1024 * 1024;
    if file_len == 0 {
        return;
    }

    let head_cap = if prefetch_tail { HEAD_PREFETCH_BYTES } else { LIGHT_HEAD_BYTES };
    let head_len = file_len.min(head_cap);
    let head_handle = Arc::clone(&handle);
    let head_task = tokio::spawn(async move {
        if let Ok(stream) = head_handle.stream(file_index) {
            let mut limited = stream.take(head_len);
            let mut sink = tokio::io::sink();
            let _ = tokio::io::copy(&mut limited, &mut sink).await;
        }
    });
    server.attach_task(head_task.abort_handle());

    if prefetch_tail && file_len > TAIL_PREFETCH_BYTES {
        let tail_start = file_len.saturating_sub(TAIL_PREFETCH_BYTES);
        let tail_handle = Arc::clone(&handle);
        let tail_task = tokio::spawn(async move {
            if let Ok(mut stream) = tail_handle.stream(file_index)
                && stream.seek(SeekFrom::Start(tail_start)).await.is_ok()
            {
                let mut sink = tokio::io::sink();
                let _ = tokio::io::copy(&mut stream, &mut sink).await;
            }
        });
        server.attach_task(tail_task.abort_handle());
    }
}

async fn run_serve(args: ServeArgs) -> Result<i32> {
    tokio::fs::create_dir_all(&args.output_dir)
        .await
        .with_context(|| format!("failed to create output directory {}", args.output_dir.display()))?;

    let pid_file = args.output_dir.join("session.pid");
    let _ = tokio::fs::write(&pid_file, std::process::id().to_string()).await;

    emit_status("Conectando aos peers do torrent…");

    let session = Session::new_with_opts(args.output_dir.clone(), ephemeral_session_options())
        .await
        .context("failed to initialize BitTorrent session")?;

    let outcome = async {
        let (server, _handle) = start_torrent_http_server(&session, &args.magnet, args.file_index, true).await?;
        let stream_url = server.stream_url();
        {
            let mut stdout = std::io::stdout().lock();
            let _ = writeln!(stdout, "STREAM_URL:{stream_url}");
            let _ = stdout.flush();
        }
        let (stdin_tx, stdin_rx) = tokio::sync::oneshot::channel::<()>();
        std::thread::spawn(move || {
            let mut buf = [0u8; 64];
            let mut handle = std::io::stdin().lock();
            loop {
                match handle.read(&mut buf) {
                    Ok(0) | Err(_) => break,
                    Ok(_) => {}
                }
            }
            let _ = stdin_tx.send(());
        });
        tokio::select! {
            _ = stdin_rx => {}
            _ = wait_for_shutdown_signal() => {}
        }
        server.shutdown();
        Ok(0)
    }
    .await;

    session.stop().await;
    cleanup_output_dir(&args.output_dir).await;
    outcome
}

async fn stream_with_session(
    session: Arc<Session>,
    args: &StreamArgs,
    ipc_socket: &Path,
) -> Result<i32> {
    // Prefetch both head (2 MiB) and tail (2 MiB) for playback: MKV episodes often
    // store font attachments near the start and Cues/seek indices at the end, so a
    // 256 KiB head-only prefetch stalls mpv while peers fill the middle of the file.
    let (server, handle) = start_torrent_http_server(&session, &args.magnet, args.file_index, true).await?;
    let stream_start = Instant::now();
    let telemetry_enabled = std::env::var("ANIME_NYAA_STREAM_TELEMETRY")
        .is_ok_and(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"));
    let telemetry_file = telemetry_enabled.then(|| {
        let telemetry_path = std::env::temp_dir().join("anime-stream-telemetry.log");
        std::fs::OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&telemetry_path)
            .ok()
            .map(|f| Arc::new(std::sync::Mutex::new(f)))
    }).flatten();
    let log_telemetry = {
        let file = telemetry_file.clone();
        Arc::new(move |msg: &str| {
            if let Some(ref f) = file
                && let Ok(mut guard) = f.lock()
            {
                let elapsed = stream_start.elapsed().as_secs_f64();
                let _ = writeln!(guard, "[+{elapsed:7.3}s] {msg}");
                let _ = guard.flush();
            }
        })
    };
    let (file_len, piece_info, piece_range_str) = handle
        .with_metadata(|meta| {
            let lengths: Vec<u64> = meta.file_infos.iter().map(|fi| fi.len).collect();
            let idx = args.file_index.or_else(|| select_largest_file(&lengths)).unwrap_or(0);
            let fi = meta.file_infos.get(idx)?;
            let piece_len = meta.lengths.default_piece_length();
            Some((
                fi.len,
                (fi.offset_in_torrent, piece_len),
                format!("{}..{}", fi.piece_range.start, fi.piece_range.end),
            ))
        })
        .ok()
        .flatten()
        .map_or((0, None, String::from("?")), |(len, info, range)| (len, Some(info), range));
    log_telemetry(&format!(
        "SESSION file_index={:?} file_len={} ({}) offset={} piece_len={} piece_range={} start_secs={}",
        args.file_index,
        file_len,
        format_size(file_len),
        piece_info.map_or(0, |(off, _)| off),
        piece_info.map_or(0, |(_, pl)| pl),
        piece_range_str,
        std::env::var("ANIME_NYAA_START_SECONDS").unwrap_or_else(|_| "0".to_string()),
    ));
    let telemetry = server.telemetry();
    {
        let log_cb = Arc::clone(&log_telemetry);
        telemetry.set_sink(move |line| log_cb(line));
    }
    let stream_url = server.stream_url();
    {
        let mut stdout = std::io::stdout().lock();
        let _ = writeln!(stdout, "STREAM_URL:{stream_url}");
        let _ = stdout.flush();
    }

    emit_status("Abrindo o reprodutor mpv…");

    let mut mpv_cmd = TokioCommand::new(&args.mpv_path);
    #[cfg(windows)]
    {
        // CREATE_NO_WINDOW: keep anime-stream as a console app for CLI help,
        // while preventing mpv.exe from opening a terminal window when launched from the GUI.
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        mpv_cmd.creation_flags(CREATE_NO_WINDOW);
    }
    mpv_cmd
        .arg("--really-quiet")
        .arg("--no-ytdl")
        .arg("--loop=no")
        .arg(format!("--input-ipc-server={}", ipc_socket.display()));
    // Omit --ontop on Windows: HWND_TOPMOST keeps mpv above other windows after Alt+Tab.
    #[cfg(not(windows))]
    mpv_cmd.arg("--ontop");
    if let Ok(raw) = std::env::var("ANIME_NYAA_START_SECONDS")
        && let Ok(start_secs) = raw.trim().parse::<f64>()
        && start_secs.is_finite()
        && start_secs > 0.0
    {
        mpv_cmd.arg(format!("--start={start_secs}"));
    }
    if let Ok(raw) = std::env::var("ANIME_NYAA_SUBTITLE_SID")
        && let Ok(sid) = raw.trim().parse::<u64>()
        && sid > 0
    {
        mpv_cmd.arg(format!("--sid={sid}"));
    }
    if let Ok(raw) = std::env::var("ANIME_NYAA_SUBTITLE_FILE")
        && !raw.trim().is_empty()
    {
        mpv_cmd.arg(format!("--sub-file={}", raw.trim()));
    }
    let sec_pos = std::env::var("ANIME_NYAA_SECONDARY_SUB_POS")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "100".to_string());
    let sec_override = std::env::var("ANIME_NYAA_SECONDARY_ASS_OVERRIDE")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "no".to_string());
    if let Ok(raw) = std::env::var("ANIME_NYAA_SECONDARY_SID") {
        let trimmed = raw.trim();
        if trimmed.eq_ignore_ascii_case("auto") {
            mpv_cmd.arg("--secondary-sid=auto");
            mpv_cmd.arg(format!("--secondary-sub-pos={sec_pos}"));
            mpv_cmd.arg(format!("--secondary-sub-ass-override={sec_override}"));
        } else if let Ok(sec_sid) = trimmed.parse::<u64>() && sec_sid > 0 {
            mpv_cmd.arg(format!("--secondary-sid={sec_sid}"));
            mpv_cmd.arg(format!("--secondary-sub-pos={sec_pos}"));
            mpv_cmd.arg(format!("--secondary-sub-ass-override={sec_override}"));
        }
    }
    let mut mpv_child = mpv_cmd
        .arg(&stream_url)
        .stdin(Stdio::null())
        .stdout(Stdio::inherit())
        .stderr(Stdio::inherit())
        .spawn()
        .with_context(|| format!("failed to launch mpv at {}", args.mpv_path.display()))?;

    let playback_started = Arc::new(AtomicBool::new(false));
    let started_for_ipc = Arc::clone(&playback_started);
    let log_for_ipc = Arc::clone(&log_telemetry);
    let ipc_path_owned = ipc_socket.to_path_buf();
    let ipc_task = tokio::spawn(async move {
        watch_playback(
            &ipc_path_owned,
            move || {
                if !started_for_ipc.swap(true, Ordering::Relaxed) {
                    log_for_ipc("PLAYING mpv reported playback started");
                }
                emit_playing();
            },
            emit_progress,
            emit_eof,
        )
        .await;
    });

    let started_for_stats = Arc::clone(&playback_started);
    let stats_handle = Arc::clone(&handle);
    let telemetry_for_stats = Arc::clone(&telemetry);
    let log_for_stats = Arc::clone(&log_telemetry);
    let stats_task = tokio::spawn(async move {
        let mut ticker = tokio::time::interval(Duration::from_secs(2));
        ticker.tick().await;
        while !started_for_stats.load(Ordering::Relaxed) {
            ticker.tick().await;
            if started_for_stats.load(Ordering::Relaxed) {
                break;
            }
            let st = stats_handle.stats();
            if let Some(live) = st.live.as_ref() {
                let p = &live.snapshot.peer_stats;
                let fetched = format_size(live.snapshot.fetched_bytes.max(st.progress_bytes));
                let pieces = live.snapshot.downloaded_and_checked_pieces;
                let avg_piece = live
                    .snapshot
                    .average_piece_download_time()
                    .map_or_else(|| "none".to_string(), |d| format!("{}ms", d.as_millis()));
                let waiting = telemetry_for_stats.waiting_summary(file_len, piece_info);
                if p.live == 0 {
                    emit_status(&format!(
                        "Conectando aos peers do torrent ({} conectando, {} vistos)…",
                        p.connecting, p.seen
                    ));
                    log_for_stats(&format!(
                        "STATS peers=0 connecting={} seen={} steals={} pieces={} avg_piece={avg_piece} active={}",
                        p.connecting,
                        p.seen,
                        p.steals,
                        pieces,
                        waiting.as_deref().unwrap_or("none")
                    ));
                } else if let Some(ref w) = waiting {
                    emit_status(&format!(
                        "Buffer do torrent: {} peer(s) · {} · {} baixados · {}…",
                        p.live, live.download_speed, fetched, w
                    ));
                    log_for_stats(&format!(
                        "STATS peers={} speed={} fetched={} steals={} pieces={} avg_piece={avg_piece} active={w}",
                        p.live, live.download_speed, fetched, p.steals, pieces
                    ));
                } else {
                    emit_status(&format!(
                        "Buffer do torrent: {} peer(s) · {} · {} baixados…",
                        p.live, live.download_speed, fetched
                    ));
                    log_for_stats(&format!(
                        "STATS peers={} speed={} fetched={} steals={} pieces={} avg_piece={avg_piece} active=none",
                        p.live, live.download_speed, fetched, p.steals, pieces
                    ));
                }
            }
        }
    });

    let exit_code = tokio::select! {
        status = mpv_child.wait() => {
            let status = status.context("failed waiting for mpv process")?;
            status.code().unwrap_or(1)
        }
        _ = wait_for_shutdown_signal() => {
            terminate_mpv(&mut mpv_child).await;
            1
        }
    };

    log_telemetry(&format!("EXIT code={exit_code}"));
    playback_started.store(true, Ordering::Relaxed);
    stats_task.abort();
    ipc_task.abort();
    server.shutdown();
    Ok(exit_code)
}

async fn terminate_mpv(child: &mut tokio::process::Child) {
    let _ = child.start_kill();
    let _ = timeout(Duration::from_millis(1500), child.wait()).await;
}

async fn cleanup_output_dir(output_dir: &Path) {
    if is_safe_playback_dir(output_dir) {
        let _ = tokio::fs::remove_dir_all(output_dir).await;
    }
}

async fn run_download(args: DownloadArgs) -> Result<i32> {
    tokio::fs::create_dir_all(&args.temp_dir)
        .await
        .with_context(|| format!("failed to create temp directory {}", args.temp_dir.display()))?;

    let pid_file = args.temp_dir.join("session.pid");
    let _ = tokio::fs::write(&pid_file, std::process::id().to_string()).await;

    if let Some(parent) = args.dest_path.parent()
        && !parent.as_os_str().is_empty()
    {
        tokio::fs::create_dir_all(parent)
            .await
            .with_context(|| format!("failed to create download directory {}", parent.display()))?;
    }

    emit_status("Conectando aos peers do torrent…");

    let session = Session::new_with_opts(args.temp_dir.clone(), ephemeral_session_options())
        .await
        .context("failed to initialize BitTorrent session")?;

    let part_path = part_path_for(&args.dest_path);
    let outcome = download_with_session(Arc::clone(&session), &args, &part_path).await;
    if outcome.as_ref().is_ok_and(|code| *code == 0) {
        emit_download_done(&args.dest_path);
    } else {
        let _ = tokio::fs::remove_file(&part_path).await;
    }

    session.stop().await;
    cleanup_output_dir(&args.temp_dir).await;
    outcome
}

async fn download_with_session(
    session: Arc<Session>,
    args: &DownloadArgs,
    part_path: &Path,
) -> Result<i32> {
    let explicit_only_files = args.file_index.map(|idx| vec![idx]);
    let response = session
        .add_torrent(
            AddTorrent::from_url(args.magnet.as_str()),
            Some(AddTorrentOptions {
                overwrite: true,
                paused: explicit_only_files.is_none(),
                only_files: explicit_only_files.clone(),
                ..Default::default()
            }),
        )
        .await
        .context("failed to add magnet torrent")?;

    let handle = match response {
        AddTorrentResponse::Added(_, handle) | AddTorrentResponse::AlreadyManaged(_, handle) => {
            handle
        }
        AddTorrentResponse::ListOnly(_) => {
            bail!("unexpected list-only response while starting download");
        }
    };

    let file_lengths: Vec<u64> = handle
        .with_metadata(|meta| {
            meta.file_infos
                .iter()
                .map(|file_info| file_info.len)
                .collect()
        })
        .context("failed to read torrent file metadata")?;

    let selected_index = match args.file_index {
        Some(idx) => idx,
        None => select_largest_file(&file_lengths)
            .context("torrent contains no files to download")?,
    };
    let Some(&file_len) = file_lengths.get(selected_index) else {
        bail!("Não existe arquivo no índice {selected_index} deste torrent.");
    };

    emit_status("Metadados carregados. Preparando download…");

    handle
        .wait_until_initialized()
        .await
        .context("failed while initializing torrent")?;

    if explicit_only_files.is_none() {
        let only_files = HashSet::from([selected_index]);
        session
            .update_only_files(&handle, &only_files)
            .await
            .context("failed to select target episode file")?;
        session
            .unpause(&handle)
            .await
            .context("failed to start torrent download")?;
    }

    let mut reader = handle
        .stream(selected_index)
        .context("failed to open torrent file stream")?;
    let mut output = tokio::fs::File::create(part_path)
        .await
        .with_context(|| format!("failed to create partial download {}", part_path.display()))?;

    let mut buf = vec![0u8; 64 * 1024];
    let mut copied: u64 = 0;
    let mut last_emit = Instant::now()
        .checked_sub(Duration::from_secs(1))
        .unwrap_or_else(Instant::now);

    emit_download_progress(0.0, 0, file_len);
    emit_status(&format!("Baixando episódio… 0% (0 B / {})", format_size(file_len)));

    loop {
        tokio::select! {
            read_res = reader.read(&mut buf) => {
                let n = read_res.context("failed reading torrent stream during download")?;
                if n == 0 {
                    break;
                }
                output
                    .write_all(&buf[..n])
                    .await
                    .context("failed writing downloaded episode chunk")?;
                copied += u64::try_from(n).unwrap_or(0);
                if last_emit.elapsed() >= Duration::from_millis(500) || copied >= file_len {
                    last_emit = Instant::now();
                    let pct = if file_len > 0 {
                        ((copied as f64 / file_len as f64) * 100.0).clamp(0.0, 100.0)
                    } else {
                        0.0
                    };
                    emit_download_progress(pct, copied, file_len);
                    emit_status(&format!(
                        "Baixando episódio… {pct:.0}% ({} / {})",
                        format_size(copied),
                        format_size(file_len)
                    ));
                }
            }
            _ = wait_for_shutdown_signal() => {
                return Ok(1);
            }
        }
    }

    if file_len > 0 && copied != file_len {
        bail!("incomplete torrent download ({copied} of {file_len} bytes)");
    }

    output.flush().await.context("failed flushing downloaded file")?;
    output.sync_all().await.context("failed syncing downloaded file")?;
    drop(output);

    tokio::fs::rename(part_path, &args.dest_path)
        .await
        .with_context(|| {
            format!(
                "failed moving downloaded file into {}",
                args.dest_path.display()
            )
        })?;
    Ok(0)
}

#[cfg(test)]
mod tests {
    use super::resolve_stream_ipc_socket_from;
    use std::path::Path;

    #[test]
    fn honors_ipc_socket_override_and_falls_back_when_blank() {
        let overridden = resolve_stream_ipc_socket_from(Some("  /tmp/custom-nyaa-1.sock \n"));
        assert_eq!(overridden, Path::new("/tmp/custom-nyaa-1.sock"));

        let fallback = resolve_stream_ipc_socket_from(Some("   "));
        assert!(
            fallback
                .file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|n| n.starts_with("nyaa-mpv-") && n.ends_with(".sock"))
        );
        assert_eq!(resolve_stream_ipc_socket_from(None).extension().and_then(|e| e.to_str()), Some("sock"));
    }
}
