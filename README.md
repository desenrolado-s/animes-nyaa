# Anime Nyaa

A GTK 4 desktop app to browse anime using AniList, find releases on Nyaa, and stream them directly into mpv via the `anime-stream` Rust helper (`librqbit`).

<img width="1912" height="1027" alt="image" src="https://github.com/user-attachments/assets/2b2a4c60-21a2-45b9-9f4c-c48b2bcd39a2" />

## Requirements

- Linux with GTK 4, Libadwaita, and PyGObject
- Python 3
- mpv
- Rust & Cargo (to build `anime-stream` from source; pre-built releases bundle it)

### Install dependencies

**Debian / Ubuntu:**
```sh
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 mpv
```

**Arch Linux:**
```sh
sudo pacman -S python-gobject gtk4 libadwaita mpv
```

**Fedora:**
```sh
sudo dnf install python3-gobject gtk4 libadwaita mpv
```

### Build the Rust streamer (from source)

```sh
cargo build --release --locked --manifest-path rust/anime-stream/Cargo.toml
```

## Running

Run directly from source:

```sh
./anime-nyaa
```

Pre-built binaries (AppImage and `.tar.gz`) are available on the [Releases](https://github.com/desenrolado-s/animes-nyaa/releases) page.

## Features

- **AniList Catalog**: Browse trending, popular, and seasonal anime with cover art.
- **Nyaa Search**: Automated episode and batch torrent search.
- **Streaming**: Instant playback in mpv via `anime-stream` (`librqbit`).
- **Library & History**: Save favorites to "My List" and track watch progress locally.
- **Last.fm Integration**: Optional scrobbling of openings and endings via AnimeThemes.

## Project Structure

- `anime-nyaa`: Launcher script.
- `anime_app.py`: Application entry point.
- `anime/application.py`: Window setup and page routing.
- `anime/ui/`: Blueprint templates (`blueprints/*.blp`, `compiled/*.ui`), modular CSS stylesheets (`styles/*.css`), template/style loader, and GTK view controllers.
- `anime/services/`: AniList, Nyaa, torrent, and Last.fm integrations.
- `anime/storage/`: Local cache and persistent state (`~/.local/share/anime-nyaa/`).
- `rust/anime-stream/`: Standalone Rust BitTorrent streaming CLI (`librqbit`).

## Contributing

Contributions are welcome! Please read our [Contributing Guide](CONTRIBUTING.md) before submitting a Pull Request. **Always use the `dev` branch.**

### MyAnimeList progress sync

Create an API client at https://myanimelist.net/apiconfig and register the same redirect URL shown in Settings (for example `http://localhost:8765/callback`). Enter its client ID, client secret if issued, and redirect URL, then choose **Authorize**. The app receives the callback automatically for an HTTP localhost or 127.0.0.1 redirect with an explicit port. If that port is in use, close the other application or register and select a different port. For other redirect URLs, copy the complete URL from the browser after granting access and paste it into **URL after authorization**. The authorization URL contains a one-time code and should not be shared.

Tracking is opt-in per anime: use **Track on MyAnimeList** in the anime overview. Opening an untracked anime never reads or updates its MyAnimeList entry. For tracked anime, opening imports the remote watched count without modifying it. Playback and manually marking watched episodes can advance the remote count, but never reduce it automatically. Use **Edit MyAnimeList** to explicitly change status, progress, score or rewatch fields, including reducing progress when desired. Local marks outside the consecutive sequence are kept locally. If an automatic update fails, it is not retried automatically; retry the action or use the editor. Tokens are stored in the application's settings file with owner-only permissions. Disconnect in Settings to remove them.

## License

This project is licensed under the [GNU General Public License v3.0](LICENSE).
