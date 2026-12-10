# Contributing to Anime Nyaa

Thank you for contributing! Here is a simple guide to help you get started.

> [!IMPORTANT]
> **Always use the `dev` branch!**
> - All new branches and Pull Requests must be based on **`dev`**, not `main`.
> - The `main` branch is reserved for stable releases (published via `v*` tags).

---

## 1. Setup

1. **Fork** the repository on GitHub (`https://github.com/desenrolado-s/animes-nyaa`).
2. **Clone** your fork:
   ```sh
   git clone https://github.com/<your-username>/animes-nyaa.git
   cd animes-nyaa
   ```
3. **Add upstream remote**:
   ```sh
   git remote add upstream https://github.com/desenrolado-s/animes-nyaa.git
   git fetch upstream
   ```
4. **Switch to `dev` and create your branch**:
   ```sh
   git checkout dev
   git pull upstream dev
   git checkout -b feat/your-feature-name
   ```

---

## 2. Requirements

Install the necessary dependencies for your Linux distribution:

- **Debian / Ubuntu**:
  ```sh
  sudo apt install python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 mpv
  ```
- **Arch Linux**:
  ```sh
  sudo pacman -S python python-gobject gtk4 libadwaita mpv
  ```
- **Fedora**:
  ```sh
  sudo dnf install python3 python3-gobject gtk4 libadwaita mpv
  ```

Build the Rust torrent streamer (requires Rust 1.85+ / Cargo):

```sh
cargo build --release --locked --manifest-path rust/anime-stream/Cargo.toml
```

---

## 3. Run and Test

### Run the app
Test the application directly by running:

```sh
./anime-nyaa
```

### Run tests
Run the Python and Rust test suites before opening a Pull Request:

```sh
python3 -m unittest discover -s tests -v
cargo test --locked --manifest-path rust/anime-stream/Cargo.toml
cargo clippy --locked --all-targets --manifest-path rust/anime-stream/Cargo.toml -- -D warnings
```

### Editing the UI (Blueprint)
All GTK 4 / Libadwaita layouts live in [anime/ui/blueprints/](anime/ui/blueprints/) as `.blp` Blueprint files, with precompiled `.ui` files in [anime/ui/compiled/](anime/ui/compiled/).

- **Automatic dev reload:** When running `./anime-nyaa` from source with `blueprint-compiler` installed, any `.blp` file newer than its compiled `.ui` file is automatically recompiled on load.
- **Before committing UI changes:** Recompile all templates so users and CI environments without `blueprint-compiler` stay in sync:
  ```sh
  ./scripts/compile-blueprints.sh
  ```
- **Translations:** Mark user-facing strings in `.blp` with `_("...")`. The template loader translates them at runtime via `anime/ui/i18n.py`.
- **Naming convention:** Widget IDs in `.blp` match the Python attributes bound via `bind_widgets(...)` in `anime/application.py` and `anime/ui/*.py`.
- **Modular CSS (`anime/ui/styles/`):** Stylesheets are split per screen, subview, and dialog (`base.css` loads first, followed by `anime_overview.css`, `batches.css`, `catalog.css`, `catalog_card.css`, `episodes.css`, `header.css`, `history.css`, `library.css`, `mal_editor.css`, `overlays.css`, `results.css`, `settings.css`, and `sidebar.css`). Add semantic classes via `styles [...]` in `.blp` alongside existing Libadwaita classes and edit only the matching `.css` file.

---

## 4. Commits and Pull Request

1. **Commit your changes** using clear messages ([Conventional Commits](https://www.conventionalcommits.org/)):
   - `feat: add new feature`
   - `fix: resolve bug in search parser`
   - `perf: improve catalog load time`

2. **Push to your fork**:
   ```sh
   git push origin feat/your-feature-name
   ```

3. **Open a Pull Request**:
   - Ensure the **base branch is `dev`** (`base: dev` $\leftarrow$ `compare: feat/your-feature-name`).
   - Describe what changed and what you tested.
