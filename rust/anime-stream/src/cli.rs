use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Command {
    Stream(StreamArgs),
    Serve(ServeArgs),
    Download(DownloadArgs),
    List { magnet: String },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StreamArgs {
    pub magnet: String,
    pub file_index: Option<usize>,
    pub output_dir: PathBuf,
    pub mpv_path: PathBuf,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ServeArgs {
    pub magnet: String,
    pub file_index: Option<usize>,
    pub output_dir: PathBuf,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DownloadArgs {
    pub magnet: String,
    pub file_index: Option<usize>,
    pub temp_dir: PathBuf,
    pub dest_path: PathBuf,
}

pub fn parse_args<I, S>(args: I) -> Result<Command>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let items: Vec<String> = args
        .into_iter()
        .map(|item| item.as_ref().to_owned())
        .collect();
    let Some(subcommand) = items.first().map(String::as_str) else {
        bail!(usage());
    };

    match subcommand {
        "stream" => parse_stream_args(&items[1..]),
        "serve" => parse_serve_args(&items[1..]),
        "download" => parse_download_args(&items[1..]),
        "list" => parse_list_args(&items[1..]),
        "--help" | "-h" | "help" => bail!(usage()),
        other => bail!("unknown subcommand '{other}'\n{}", usage()),
    }
}

fn parse_index(raw: &str) -> Result<Option<usize>> {
    let raw_index: i64 = raw
        .parse()
        .with_context(|| format!("invalid file index '{raw}'"))?;
    if raw_index == -1 {
        Ok(None)
    } else if raw_index >= 0 {
        Ok(Some(
            usize::try_from(raw_index).context("file index out of range")?,
        ))
    } else {
        bail!("file index must be -1 or >= 0, got {raw_index}");
    }
}

fn parse_stream_args(args: &[String]) -> Result<Command> {
    if args.len() != 4 {
        bail!("usage: anime-stream stream <magnet> <index|-1> <output_dir> <mpv>");
    }

    let magnet = args[0].trim();
    if magnet.is_empty() {
        bail!("magnet link must not be empty");
    }

    let file_index = parse_index(&args[1])?;

    if args[2].trim().is_empty() {
        bail!("output directory must not be empty");
    }
    if args[3].trim().is_empty() {
        bail!("mpv executable path must not be empty");
    }

    Ok(Command::Stream(StreamArgs {
        magnet: magnet.to_owned(),
        file_index,
        output_dir: PathBuf::from(&args[2]),
        mpv_path: PathBuf::from(&args[3]),
    }))
}

fn parse_serve_args(args: &[String]) -> Result<Command> {
    if args.len() != 3 {
        bail!("usage: anime-stream serve <magnet> <index|-1> <output_dir>");
    }

    let magnet = args[0].trim();
    if magnet.is_empty() {
        bail!("magnet link must not be empty");
    }

    let file_index = parse_index(&args[1])?;

    if args[2].trim().is_empty() {
        bail!("output directory must not be empty");
    }

    Ok(Command::Serve(ServeArgs {
        magnet: magnet.to_owned(),
        file_index,
        output_dir: PathBuf::from(&args[2]),
    }))
}

fn parse_download_args(args: &[String]) -> Result<Command> {
    if args.len() != 4 {
        bail!("usage: anime-stream download <magnet> <index|-1> <temp_dir> <dest_path>");
    }

    let magnet = args[0].trim();
    if magnet.is_empty() {
        bail!("magnet link must not be empty");
    }

    let file_index = parse_index(&args[1])?;

    if args[2].trim().is_empty() {
        bail!("temporary directory must not be empty");
    }
    if args[3].trim().is_empty() {
        bail!("destination path must not be empty");
    }

    Ok(Command::Download(DownloadArgs {
        magnet: magnet.to_owned(),
        file_index,
        temp_dir: PathBuf::from(&args[2]),
        dest_path: PathBuf::from(&args[3]),
    }))
}

fn parse_list_args(args: &[String]) -> Result<Command> {
    if args.len() != 1 || args[0].trim().is_empty() {
        bail!("usage: anime-stream list <magnet>");
    }
    Ok(Command::List {
        magnet: args[0].trim().to_owned(),
    })
}

#[must_use]
pub const fn usage() -> &'static str {
    "Usage:\n  anime-stream stream <magnet> <index|-1> <output_dir> <mpv>\n  anime-stream serve <magnet> <index|-1> <output_dir>\n  anime-stream download <magnet> <index|-1> <temp_dir> <dest_path>\n  anime-stream list <magnet>"
}

#[must_use]
pub fn format_size(bytes: u64) -> String {
    const UNITS: [&str; 5] = ["B", "KB", "MB", "GB", "TB"];
    let mut size = bytes as f64;
    for (idx, unit) in UNITS.iter().enumerate() {
        if size < 1000.0 || idx == UNITS.len() - 1 {
            if idx == 0 {
                return format!("{bytes} B");
            }
            if size >= 100.0 {
                return format!("{size:.0} {unit}");
            }
            return format!("{size:.1} {unit}");
        }
        size /= 1000.0;
    }
    format!("{bytes} B")
}

#[must_use]
pub fn select_largest_file(lengths: &[u64]) -> Option<usize> {
    lengths
        .iter()
        .enumerate()
        .max_by(|(idx_a, len_a), (idx_b, len_b)| len_a.cmp(len_b).then_with(|| idx_b.cmp(idx_a)))
        .map(|(idx, _)| idx)
}

#[must_use]
pub fn is_safe_playback_dir(path: &Path) -> bool {
    path.to_string_lossy().contains("anime-nyaa-")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_stream_command_with_auto_index() {
        let cmd = parse_args(["stream", "magnet:?xt=urn:btih:abc", "-1", "/tmp/anime-nyaa-1", "mpv"])
            .expect("valid stream args");
        assert_eq!(
            cmd,
            Command::Stream(StreamArgs {
                magnet: "magnet:?xt=urn:btih:abc".to_owned(),
                file_index: None,
                output_dir: PathBuf::from("/tmp/anime-nyaa-1"),
                mpv_path: PathBuf::from("mpv"),
            })
        );
    }

    #[test]
    fn parses_stream_command_with_explicit_index() {
        let cmd = parse_args(["stream", "magnet:?xt=urn:btih:abc", "3", "/tmp/anime-nyaa-2", "/usr/bin/mpv"])
            .expect("valid stream args");
        assert_eq!(
            cmd,
            Command::Stream(StreamArgs {
                magnet: "magnet:?xt=urn:btih:abc".to_owned(),
                file_index: Some(3),
                output_dir: PathBuf::from("/tmp/anime-nyaa-2"),
                mpv_path: PathBuf::from("/usr/bin/mpv"),
            })
        );
    }

    #[test]
    fn parses_serve_command() {
        let cmd = parse_args(["serve", "magnet:?xt=urn:btih:abc", "2", "/tmp/anime-nyaa-srv"])
            .expect("valid serve args");
        assert_eq!(
            cmd,
            Command::Serve(ServeArgs {
                magnet: "magnet:?xt=urn:btih:abc".to_owned(),
                file_index: Some(2),
                output_dir: PathBuf::from("/tmp/anime-nyaa-srv"),
            })
        );
    }

    #[test]
    fn parses_download_command() {
        let cmd = parse_args([
            "download",
            "magnet:?xt=urn:btih:abc",
            "5",
            "/tmp/anime-nyaa-dl-1",
            "/home/user/Downloads/AnimeNyaa/ep05.mkv",
        ])
        .expect("valid download args");
        assert_eq!(
            cmd,
            Command::Download(DownloadArgs {
                magnet: "magnet:?xt=urn:btih:abc".to_owned(),
                file_index: Some(5),
                temp_dir: PathBuf::from("/tmp/anime-nyaa-dl-1"),
                dest_path: PathBuf::from("/home/user/Downloads/AnimeNyaa/ep05.mkv"),
            })
        );
    }

    #[test]
    fn rejects_invalid_stream_index() {
        assert!(parse_args(["stream", "magnet:?xt=abc", "-2", "/tmp/a", "mpv"]).is_err());
        assert!(parse_args(["stream", "magnet:?xt=abc", "abc", "/tmp/a", "mpv"]).is_err());
    }

    #[test]
    fn parses_list_command() {
        let cmd = parse_args(["list", "magnet:?xt=urn:btih:abc"]).expect("valid list args");
        assert_eq!(
            cmd,
            Command::List {
                magnet: "magnet:?xt=urn:btih:abc".to_owned(),
            }
        );
    }

    #[test]
    fn formats_sizes_like_python_helper() {
        assert_eq!(format_size(512), "512 B");
        assert_eq!(format_size(1_500), "1.5 KB");
        assert_eq!(format_size(169_000_000), "169 MB");
        assert_eq!(format_size(1_450_000_000), "1.4 GB");
    }

    #[test]
    fn selects_largest_file_breaking_ties_by_first_index() {
        assert_eq!(select_largest_file(&[]), None);
        assert_eq!(select_largest_file(&[100, 500, 500, 200]), Some(1));
    }

    #[test]
    fn safe_playback_dir_requires_prefix() {
        assert!(is_safe_playback_dir(Path::new("/tmp/anime-nyaa-1234")));
        assert!(!is_safe_playback_dir(Path::new("/home/user/Videos")));
    }
}
