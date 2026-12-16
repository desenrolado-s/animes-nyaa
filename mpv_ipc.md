# mpv JSON IPC in Anime Nyaa

This document details how Anime Nyaa uses `mpv`'s **JSON IPC** (Inter-Process Communication) protocol, where every command, property, and event originates (both in `mpv`'s protocol specification and inside this repository), and how each playback backend connects `mpv` state to the GTK interface.

---

## 1. Architecture Overview

Anime Nyaa spawns `mpv` as an external child process and monitors it over a local Unix domain socket (`AF_UNIX`, `SOCK_STREAM`) enabled via `--input-ipc-server=<socket_path>`. There are **three** IPC client implementations in the codebase, depending on the playback source:

| Playback Mode | Launcher | IPC Client Implementation | Bridge to GTK UI |
| :--- | :--- | :--- | :--- |
| **Direct HTTP/HTTPS stream** (Internet Archive & History URLs) | `ResultsUI.play_item` (`anime/ui/results_ui.py`) | `ResultsUI._watch_direct_mpv_ipc` + `anime/services/mpv_ipc.py` | Direct `GLib.idle_add(self.update_playback_status, ...)` |
| **BitTorrent stream (Rust, primary)** | `anime-stream` (`rust/anime-stream/src/lib.rs`) | `watch_until_playing` (`rust/anime-stream/src/mpv_ipc.rs`) | Emits `STATUS:PLAYING ...` on `stdout`, parsed by `ResultsUI.monitor_playback` |
| **BitTorrent stream (Node.js, fallback)** | `stream_episode.mjs` (`anime/services/stream_episode.mjs`) | `connectIpc` (`anime/services/stream_episode.mjs`) | Emits `STATUS:PLAYING ...` on `stdout`, parsed by `ResultsUI.monitor_playback` |

```mermaid
flowchart LR
    subgraph Direct["Direct Stream (Internet Archive)"]
        PY_PLAY["ResultsUI.play_item (results_ui.py)"] -->|spawns with --input-ipc-server| MPV1["mpv"]
        MPV1 <-->|Unix Socket JSON IPC| PY_IPC["_watch_direct_mpv_ipc + mpv_ipc.py"]
        PY_IPC -->|GLib.idle_add| UI["Playback Card (playback_revealer)"]
    end

    subgraph Torrent["Torrent Stream (Nyaa)"]
        PY_MON["ResultsUI.monitor_playback (results_ui.py)"] <-->|stdout STATUS lines| STREAMER["anime-stream (Rust) or stream_episode.mjs (Node)"]
        STREAMER -->|spawns with --input-ipc-server| MPV2["mpv"]
        MPV2 <-->|Unix Socket JSON IPC| STREAMER
        PY_MON -->|GLib.idle_add| UI
    end
```

---

## 2. Enabling IPC and Socket Path Generation

### CLI Flag Origin (`mpv`)
- **`--input-ipc-server=<path>`**: Standard `mpv` option (documented under *JSON IPC* / *Input* in `man mpv`) that instructs `mpv` to create a local Unix socket (on Linux/POSIX) or named pipe (on Windows) immediately on startup, before demuxing or network buffering completes.

### Where It Is Constructed in the Codebase

All three implementations generate a compact socket path under the system temporary directory (`/tmp`) to stay safely below Linux's strict **108-byte `sun_path` limit** for Unix domain sockets:

1. **Python (Direct Streams)** — `make_ipc_socket_path()` in `anime/services/mpv_ipc.py`:
   - Format: `<tempdir>/nyaa-mpv-<pid>-<8 hex chars>.sock` (falls back to `/tmp/...` if UTF-8 byte length `>= 100`).
   - Passed to `mpv` in `ResultsUI.play_item` (`anime/ui/results_ui.py`):
     ```python
     f'--input-ipc-server={ipc_socket_path}'
     ```
2. **Rust (`anime-stream`)** — `make_ipc_socket_path()` in `rust/anime-stream/src/mpv_ipc.rs`:
   - Format: `<temp_dir>/nyaa-mpv-<pid>-<subsec_nanos:08x>.sock`.
   - Passed to `mpv` in `stream_with_session` (`rust/anime-stream/src/lib.rs`).
3. **Node.js (`stream_episode.mjs`)** — lines 22–24 in `anime/services/stream_episode.mjs`:
   - Format: `<tmpdir>/nyaa-mpv-<pid>-<8 hex chars>.sock` using `crypto.randomBytes(4)`.
   - Passed to `mpv` at spawn time (line 122).

---

## 3. Outbound IPC Commands (Client → `mpv`)

Every message sent to `mpv` follows the **mpv JSON IPC Protocol** (UTF-8, single-line minified JSON terminated by `\n`):

```json
{ "command": ["<command_name>", ...args], "request_id": <integer> }
```

### 3.1 `observe_property`

- **mpv Origin**: `observe_property <id> <name>` command (`mpv` command reference / `mpv_observe_property()` in libmpv). Registers a subscription on the IPC connection so `mpv` automatically pushes a `property-change` event whenever the property's value changes. The first argument is a client-chosen integer observation ID; the second is the property name.
- **Where Used**:

| Command Sent | ID | Property | Codebase Origin |
| :--- | :---: | :--- | :--- |
| `{"command":["observe_property",1,"time-pos"]}` | `1` | `time-pos` | `anime/ui/results_ui.py` (`_watch_direct_mpv_ipc`)<br>`rust/anime-stream/src/mpv_ipc.rs` (`watch_until_playing`)<br>`anime/services/stream_episode.mjs` (`connectIpc`) |
| `{"command":["observe_property",2,"playback-time"]}` | `2` | `playback-time` | `anime/ui/results_ui.py` (`_watch_direct_mpv_ipc`)<br>`rust/anime-stream/src/mpv_ipc.rs` (`watch_until_playing`)<br>`anime/services/stream_episode.mjs` (`connectIpc`) |
| `{"command":["observe_property",3,"paused-for-cache"]}` | `3` | `paused-for-cache` | `anime/ui/results_ui.py` (`_watch_direct_mpv_ipc`) |
| `{"command":["observe_property",4,"cache-buffering-state"]}` | `4` | `cache-buffering-state` | `anime/ui/results_ui.py` (`_watch_direct_mpv_ipc`) |

### 3.2 `get_property`

- **mpv Origin**: `get_property <name>` command (`mpv` command reference / `mpv_get_property()`). Requests the current value of a property immediately. `mpv` replies with `{ "error": "success", "data": <value>, "request_id": <id> }` (or `{ "error": "property unavailable", "request_id": <id> }` before the stream is ready).
- **Why `get_property` is polled alongside `observe_property`**: If `mpv` already started playback in the brief window before the IPC client connected and sent `observe_property`, polling `get_property` immediately catches the already-active `time-pos` / `playback-time` without waiting for another tick.
- **Where Used**:

| Command Sent | `request_id` | Codebase Origin & Frequency |
| :--- | :---: | :--- |
| `{"command":["get_property","time-pos"],"request_id":1}` | `1` | `anime/ui/results_ui.py` (`_watch_direct_mpv_ipc`): sent on connect (`init_cmds`) and polled every `0.4s` (`poll_cmds`). |
| `{"command":["get_property","playback-time"],"request_id":2}` | `2` | `anime/ui/results_ui.py` (`_watch_direct_mpv_ipc`): sent on connect and polled every `0.4s`. |
| `{"command":["get_property","cache-buffering-state"],"request_id":4}` | `4` | `anime/ui/results_ui.py` (`_watch_direct_mpv_ipc`): sent on connect and polled every `0.4s` to read buffer percentage (`0`–`100`). |
| `{"command":["get_property","time-pos"]}` | `0` (omitted) | `rust/anime-stream/src/mpv_ipc.rs` (`POLL_INTERVAL = 200ms`) & `anime/services/stream_episode.mjs` (`200ms` interval). |
| `{"command":["get_property","playback-time"]}` | `0` (omitted) | `rust/anime-stream/src/mpv_ipc.rs` (`POLL_INTERVAL = 200ms`) & `anime/services/stream_episode.mjs` (`200ms` interval). |

> **Important `request_id` distinction in Python (`anime/services/mpv_ipc.py`)**:
> Because `_watch_direct_mpv_ipc` polls both playback position (`request_id` `1`, `2`) and `cache-buffering-state` (`request_id` `4`) — and all three return numeric JSON `data` with `"error": "success"` — `is_playback_started_msg()` explicitly checks `msg.get('request_id') in (1, 2)` while `extract_buffering_pct()` checks `msg.get('request_id') == 4`. Without distinct `request_id`s, a `cache-buffering-state` reply of `0` would falsely look like playback time `0` and dismiss the loading indicator prematurely.

---

## 4. `mpv` Properties Referenced

All property names come from `mpv`'s built-in **Property List** (`man mpv`):

| Property | `mpv` Definition | Meaning in Anime Nyaa |
| :--- | :--- | :--- |
| **`time-pos`** | Position in the current file in seconds (`double`, or `null`/unavailable before playback starts). | Indicates the demuxer and decoder have produced a valid playback position — playback has started. |
| **`playback-time`** | Alias for `time-pos` (retained alongside `time-pos` for compatibility with older `mpv` `< 0.39.0` edge cases). | Redundant confirmation that playback is active. |
| **`paused-for-cache`** | Boolean indicating whether playback is paused waiting for the cache to fill. | Observed in `_watch_direct_mpv_ipc` (`id: 3`) during remote HTTPS buffering. |
| **`cache-buffering-state`** | Integer (`0`–`100`) percentage of cache fill progress until playback starts/resumes. | Parsed by `extract_buffering_pct()` (`anime/services/mpv_ipc.py`) to update the UI status text (`Carregando vídeo no mpv… (XX%)`). |

---

## 5. Inbound `mpv` Events & Replies (`mpv` → Client)

Every line emitted by `mpv` on the socket falls into one of two categories in `mpv`'s JSON IPC spec:

### 5.1 Asynchronous Events (`{ "event": "..." }`)

| Event | `mpv` C API / Origin | When `mpv` Emits It | How Anime Nyaa Handles It |
| :--- | :--- | :--- | :--- |
| **`file-loaded`** | `MPV_EVENT_FILE_LOADED` | After the file/stream has been opened, probed, and begins playback. | Matched by `is_playback_started_msg` (Python), `is_playback_started_line` (Rust), and `connectIpc` (Node) to transition the UI to **`Reproduzindo no mpv`**. |
| **`playback-restart`** | `MPV_EVENT_PLAYBACK_RESTART` | Start of playback after file load or after a seek. | Same as above — triggers `Reproduzindo no mpv` and stops watching the socket. |
| **`property-change`** | `MPV_EVENT_PROPERTY_CHANGE` | Whenever an `observe_property`-registered property changes value. Fields: `id`, `name`, `data`. | • `name` in `("time-pos", "playback-time")` with numeric `data` → marks playback started.<br>• `name == "cache-buffering-state"` with numeric `data` (Python only) → updates buffer percentage in UI. |

### 5.2 Synchronous Command Replies (`{ "error": "...", ... }`)

- **`{ "error": "success", "data": <number>, "request_id": <int> }`**:
  - In **Python** (`anime/services/mpv_ipc.py`):
    - `request_id in (1, 2)` with numeric `data` (and not `bool`) → `is_playback_started_msg` returns `True`.
    - `request_id == 4` with numeric `data` → `extract_buffering_pct` clamps `0..100` and returns the buffer percentage.
  - In **Rust** (`rust/anime-stream/src/mpv_ipc.rs`) and **Node** (`anime/services/stream_episode.mjs`):
    - Only `time-pos` and `playback-time` are polled, so any `"error": "success"` with numeric `data` means playback has started.
- **`{ "error": "property unavailable", ... }`**:
  - Returned by `mpv` while the HTTP/torrent stream is still connecting/probing and `time-pos` is not yet valid. Ignored by all three clients.

### 5.3 Non-JSON / Partial Line Fallback

All three clients include a substring fallback if `json.loads` / `serde_json` / `JSON.parse` fails on a line containing `"\"playback-restart\""` or `"\"file-loaded\""`, ensuring playback detection still succeeds if a non-UTF-8 byte or malformed fragment appears on the socket.

---

## 6. Lifecycle Sequence (Direct Stream Example)

```mermaid
sequenceDiagram
    participant UI as GTK UI (AnimeApp)
    participant Py as ResultsUI._watch_direct_mpv_ipc
    participant MPV as mpv (--input-ipc-server)
    participant IA as Internet Archive (HTTPS)

    UI->>MPV: Popen(mpv --no-ytdl --input-ipc-server=/tmp/nyaa-mpv-....sock url)
    UI->>UI: show_playback_status("Conectando ao Internet Archive…", spinner=ON)
    MPV->>MPV: Creates Unix socket /tmp/nyaa-mpv-....sock
    MPV->>IA: HTTP GET (follows 302 redirect, probes headers)

    loop Until socket accepts (every 50ms -> 200ms)
        Py->>MPV: connect(ipc_socket_path)
    end

    Py->>MPV: observe_property 1..4 + get_property (request_id 1, 2, 4)
    Py->>UI: update_playback_status("Carregando stream no mpv…", is_playing=False)

    loop Buffering before playback starts (poll every 0.4s)
        MPV-->>Py: {"event":"property-change","name":"cache-buffering-state","data":35}
        Py->>UI: update_playback_status("Carregando vídeo no mpv… (35%)", is_playing=False)
    end

    IA-->>MPV: Enough stream buffered to start playback
    MPV-->>Py: {"event":"file-loaded"} / {"event":"playback-restart"}
    Py->>UI: update_playback_status("Reproduzindo no mpv", is_playing=True)
    Py->>Py: Close & unlink /tmp/nyaa-mpv-....sock
    UI->>UI: Stop spinner, hide Cancel, auto-dismiss card in 4s
```

---

## 7. Extra `mpv` Flags Used Alongside IPC

In `ResultsUI.play_item` (`anime/ui/results_ui.py`), direct HTTP/HTTPS streams (such as Internet Archive) pass additional flags alongside `--input-ipc-server`:

| Flag | Origin | Purpose |
| :--- | :--- | :--- |
| `--quiet` + `--msg-level=all=error` | `mpv` CLI | Suppresses noisy terminal status lines while preserving real error lines (unlike `--really-quiet`) so `monitor_playback` can report failure reasons. |
| `--no-ytdl` | `mpv` `ytdl_hook` | Skips spawning `yt-dlp` on direct `.mkv`/`.mp4` URLs, removing seconds of startup delay. |
| `--user-agent=AnimeNyaa/1.0 (desktop app)` | `mpv` HTTP stream | Sends an explicit app User-Agent to avoid generic `libmpv` throttling on Internet Archive. |
| `--stream-lavf-o=reconnect=1,reconnect_streamed=1,reconnect_delay_max=5` | `mpv` / FFmpeg `lavf` | Enables automatic HTTP stream reconnection on transient drops. |
| `--loop=no --ontop` | `mpv` CLI | Matches torrent playback behavior (single episode, window on top). |

---

## 8. File Reference Map

| File | Responsibility |
| :--- | :--- |
| `anime/services/mpv_ipc.py` | Pure-Python socket path generator (`make_ipc_socket_path`) and JSON message classifiers (`is_playback_started_msg`, `extract_buffering_pct`). |
| `anime/ui/results_ui.py` | Launches `mpv` with `--input-ipc-server` for direct streams (`play_item`), runs `_watch_direct_mpv_ipc`, and handles `STATUS:` lines from torrent streamers (`monitor_playback`). |
| `anime/application.py` | Manages `playback_revealer`, `playback_spinner`, `playback_cancel_button`, session isolation (`current_playback_session_id`), and process cancellation (`cancel_current_playback`). |
| `rust/anime-stream/src/lib.rs` | Spawns `mpv` with `--input-ipc-server` for BitTorrent streams and starts `watch_until_playing`. |
| `rust/anime-stream/src/mpv_ipc.rs` | Rust Tokio IPC watcher (`make_ipc_socket_path`, `is_playback_started_line`, `watch_until_playing`) and unit tests. |
| `anime/services/stream_episode.mjs` | Node.js fallback BitTorrent streamer implementing the same `mpv` IPC watcher when `anime-stream` is unavailable. |
