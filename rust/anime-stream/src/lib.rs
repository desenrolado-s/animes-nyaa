pub mod cli;
pub mod http_stream;
pub mod mpv_ipc;

use std::collections::HashSet;
use std::io::Write;
use std::path::Path;
use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result, bail};
use librqbit::{AddTorrent, AddTorrentOptions, AddTorrentResponse, Session, SessionOptions};
use tokio::process::Command as TokioCommand;
use tokio::signal::unix::{SignalKind, signal};
use tokio::time::timeout;

use crate::cli::{Command, StreamArgs, format_size, is_safe_playback_dir, select_largest_file};
use crate::http_stream::StreamServer;
use crate::mpv_ipc::{make_ipc_socket_path, watch_playback};

pub async fn run(command: Command) -> Result<i32> {
    match command {
        Command::Stream(args) => run_stream(args).await,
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

async fn run_stream(args: StreamArgs) -> Result<i32> {
    tokio::fs::create_dir_all(&args.output_dir)
        .await
        .with_context(|| format!("failed to create output directory {}", args.output_dir.display()))?;

    let pid_file = args.output_dir.join("session.pid");
    let _ = tokio::fs::write(&pid_file, std::process::id().to_string()).await;

    let ipc_socket = make_ipc_socket_path();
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

async fn stream_with_session(
    session: Arc<Session>,
    args: &StreamArgs,
    ipc_socket: &Path,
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

    let selected_index = match args.file_index {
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
    let stream_url = server.stream_url();

    emit_status("Abrindo o reprodutor mpv…");

    let mut mpv_cmd = TokioCommand::new(&args.mpv_path);
    mpv_cmd
        .arg("--really-quiet")
        .arg("--loop=no")
        .arg("--ontop")
        .arg(format!("--input-ipc-server={}", ipc_socket.display()));
    if let Ok(raw) = std::env::var("ANIME_NYAA_START_SECONDS")
        && let Ok(start_secs) = raw.trim().parse::<f64>()
        && start_secs.is_finite()
        && start_secs > 0.0
    {
        mpv_cmd.arg(format!("--start={start_secs}"));
    }
    let mut mpv_child = mpv_cmd
        .arg(&stream_url)
        .stdin(Stdio::null())
        .stdout(Stdio::inherit())
        .stderr(Stdio::inherit())
        .spawn()
        .with_context(|| format!("failed to launch mpv at {}", args.mpv_path.display()))?;

    let ipc_path_owned = ipc_socket.to_path_buf();
    let ipc_task = tokio::spawn(async move {
        watch_playback(&ipc_path_owned, emit_playing, emit_progress, emit_eof).await;
    });

    let mut sigint = signal(SignalKind::interrupt()).context("failed to bind SIGINT")?;
    let mut sigterm = signal(SignalKind::terminate()).context("failed to bind SIGTERM")?;
    let mut sighup = signal(SignalKind::hangup()).context("failed to bind SIGHUP")?;

    let exit_code = tokio::select! {
        status = mpv_child.wait() => {
            let status = status.context("failed waiting for mpv process")?;
            status.code().unwrap_or(1)
        }
        _ = sigint.recv() => {
            terminate_mpv(&mut mpv_child).await;
            1
        }
        _ = sigterm.recv() => {
            terminate_mpv(&mut mpv_child).await;
            1
        }
        _ = sighup.recv() => {
            terminate_mpv(&mut mpv_child).await;
            1
        }
    };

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
