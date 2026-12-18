# chess-mac-mcp

An MCP stdio server and agent skill for controlling Apple `Chess.app` on macOS, paired with local engines (Stockfish 19, Fairy-Stockfish, and Apple's bundled `sjeng.ChessEngine`).

It supports all four `Chess.app` variants (`normal`, `crazyhouse`, `suicide`, `losers`), local `.game` documents, fileless windows (including Game Center matches), menus, preferences, game metadata, and PGN export.  A companion agent skill lives at `.agents/skills/chess-mac/SKILL.md`.

## Architecture

The codebase splits state ownership across four pieces so UI automation, rules, and engine I/O stay out of each other's way:

- `Board.swift` (compiled to `./Board`): a standalone macOS Accessibility CLI.  At startup it loads `Localizable.loctable`, `MainMenu.loctable`, and `Board.loctable` straight out of `/System/Applications/Chess.app/Contents/Resources` so piece names, menu titles, board/piece styles, and dialog buttons resolve under non-English macOS locales instead of hardcoding English strings.
- `variants.py`: board factory for `normal`, `crazyhouse`, `suicide`, and a custom `LosersBoard` matching FICS / Apple Sjeng rules (standard check and castling, mandatory captures, win on losing all non-king pieces or having zero legal moves).  Also handles Apple's `[WHITE] [BLACK]` `Holding` pocket format and Game Log / 64-square position reconstruction.
- `engine.py`: UCI and XBoard adapters for Stockfish 19, Fairy-Stockfish, and Apple's `sjeng.ChessEngine` (spawned inside a temporary directory with copied `.rc` and opening book files so Sjeng never pollutes the repo).  Also owns atomic `.game` plist writes, `.meta.json` sidecars for custom starting FEN/pockets, PGN serialization, and path validation (rejects symlinks, caps reads at 1 MiB, restricts writes under `$HOME`).
- `server.py`: a FastMCP stdio server exposing 13 tools.  Every `./Board` call is serialized behind one `ax_lock` (`RLock`).  At most one background `Match` thread runs per MCP session (`lock`), and `window_variants` caches variant selection for fileless windows.  When more than one `Chess.app` window is open, mutating tools refuse to guess and require `window_index`, `window_title`, or `document_path`.

`Play.command` and `play.py` run a standalone terminal match through the exact same `server.py` functions, falling back to `direct` Sjeng mode if Accessibility permission is not granted.

## Install

Requires macOS with `/System/Applications/Chess.app`, Python 3.11 or newer, Xcode Command Line Tools (`swiftc`) for GUI control, and Homebrew if you want Fairy-Stockfish for variants.

```bash
git clone https://github.com/williamcachamwri/chess-mac-mcp.git
cd chess-mac-mcp
bash Install.command
```

`Install.command` does five things in order:

1. Creates `.venv` and installs pinned dependencies from `requirements.txt`.
2. Downloads the official Stockfish 19 universal macOS tarball, verifies both the archive and extracted binary SHA-256, and installs `./stockfish`.
3. Installs `fairy-stockfish` via Homebrew if it is not already on `PATH` (if Homebrew is missing, variants fall back to Apple Sjeng).
4. Compiles `Board.swift` into `./Board` with `swiftc -O`.
5. Runs `chess_doctor()`, writes project-local client configs (`configure.py --project`), and merges the MCP server and `chess-mac` skill into `~/.codex/config.toml`, `~/.gemini/config/mcp_config.json`, and `~/.agents/skills/chess-mac/SKILL.md` (`configure.py --user`).

`configure.py` refuses to overwrite symlinks, refuses to clobber an existing `chess_mac` entry that points elsewhere, and writes a timestamped `.backup-*` copy before replacing any file.  Pass `--project` to `Install.command` if you do not want user-level config touched.

To drive `Chess.app` windows directly (`mode="window"`, `chess_windows`, `chess_move`, `chess_action`, `chess_settings`, `chess_game_info`), grant Accessibility access to your terminal or MCP host in System Settings -> Privacy & Security -> Accessibility.  Restart Codex or Antigravity after installing so the client loads all 13 tool schemas, then invoke `/chess-mac` or `$chess-mac`.

## MCP Tools

The server exposes 13 tools over stdio:

- `chess_doctor`: checks Stockfish 19, Fairy-Stockfish, Apple Sjeng, Accessibility readiness (`window_permission`), supported variants, styles, and open `Chess.app` window count.
- `chess_windows`: lists open `Chess.app` windows (local `.game` and fileless Game Center), reads the 64 squares, Game Log moves, reconstructed FEN (`fen_source`), menu state, and active sheets.
- `chess_new_game`: creates a game across all four variants and five player modes (`human_vs_human`, `human_vs_computer`, `computer_vs_human`, `computer_vs_computer`, `game_center`), with optional `apple_level` (`1..12`), custom `fen`/`holding`, metadata, 3D board/piece styles, camera angle/spin, and `auto_match` for Game Center.
- `chess_move`: plays one move on an open window via explicit UCI/SAN (`e2e4`, `e7e8q`, Suicide king promotion `e7e8k`, Crazyhouse drop `P@e4`, `Nf3`) or computes and plays a single engine move when `engine_play=True`.
- `chess_start`: runs a background match in `window` (fresh local `.game`, `resume_id`, or attached to an open window via `window_index`/`window_title`), `direct` (headless against bundled Sjeng), or `assisted` (writes `.game` and emits `pending` moves).  Attached matches pause in `phase="waiting_for_dialog"` on draw or takeback sheets and resync automatically after takebacks.
- `chess_status`: polls position, engine analysis, active sheet/dialog state, and saved file paths (`wait_seconds` up to 30).
- `chess_stop`: stops the active background match after the current search and leaves `.game` and `.pgn` intact.
- `chess_analyze`: evaluates a FEN (with optional `variant`, `holding`, `moves`, `multipv` `1..5`, `engine`) or reads and evaluates an open window directly.  Scores are always from White's perspective.
- `chess_replay`: returns PGN for a finished session game or saved 12-hex-char `game_id` in `games/`, and can open the `.game` file in `Chess.app`.
- `chess_action`: triggers `Chess.app` menu, dialog, and window commands (`takeback`, `resign`, `offer_draw`, `respond_dialog`, `show_hint`, `show_last_move`, `toggle_game_log`, `toggle_edge_notation`, `show_achievements`, `toggle_fullscreen`, `save`, `save_as`, `open`, `close`, `focus`, `minimize`, `record_start`, `record_stop`, `shareplay`).
- `chess_settings`: reads or changes Preferences (`board_style`, `piece_style`, `apple_level`, speech/voices), toggles `show_edge_notation`/`show_game_log`, and updates `.game`-backed camera keys (`board_angle`, `board_spin`, `show_move_in_title`).
- `chess_game_info`: reads or edits `White`, `Black`, `Event`, `City`, and `Country` on an open window or a closed `.game` file.
- `chess_games`: lists (`list`), inspects (`read`), opens (`open`), or exports PGN (`export_pgn`) for saved `.game` documents.

## Engine Routing and Variants

When `engine="auto"`:

- `normal` uses Stockfish 19 (4 threads max, 256 MB hash, Skill Level 20, `UCI_LimitStrength` off), falling back to Fairy-Stockfish then Sjeng if `./stockfish` is absent.
- `crazyhouse`, `suicide`, and `losers` use Fairy-Stockfish, falling back to Apple Sjeng if Fairy-Stockfish is not installed.

Passing `engine="stockfish"` for a non-normal variant returns an explicit error instead of silently switching engines.

In `Chess.app`, `apple_level` `1..4` maps to fixed search depths (`sd 1..4`) and `5..12` maps to Sjeng time budgets (`2, 4, 8, 16, 32, 64, 128, 256` seconds).

## Limits and Known Quirks

- `Board.swift` targets Apple `Chess.app` 3.18 (binary SHA-256 `3e0a54eeb8942bbe2e8e3ee1271f3f34a13f223e0fb11091f7addc530865aeaa`) and relies on its Interface Builder Accessibility IDs (`_NS:790`, `_NS:638`, `_NS:222`, etc.) for Preferences, Edit Game Info, and New Game sheets.  A future macOS update that renumbers those IDs will break sheet controls until updated in `Board.swift`.
- `MBCBoardMTLView` only exposes the 64 board squares `a1..h8` over Accessibility - it does not expose the Crazyhouse captured-piece tray.  Drop moves like `P@e4` work natively in `direct` mode and via atomic `.game` rewrite + reopen on file-backed windows, but cannot be clicked over AX on a fileless Game Center window.
- When a fileless window has no readable Game Log and position must be inferred from the 64 squares (`fen_source == "board_squares_inferred"`), castling rights, en-passant square, and Crazyhouse pockets cannot be recovered from the board alone.
- Generated `.game`, `.pgn`, and `.meta.json` files live under `games/` (created mode `0700`, ignored by git).  Sample `.game` and `.pgn` files live under `examples/`.

[ The Game Center window hooks exist so the MCP server covers the full `Chess.app` surface, including reading boards and handling dialogs.  Do not use an engine to play against unsuspecting humans in online matchmaking. ]

## Tests

```bash
.venv/bin/python -m unittest test_local -v
.venv/bin/python test_mcp.py
```

`test_mcp.py` also accepts `--live` (opens an isolated temporary `human_vs_human` `.game` window in `Chess.app`, exercises `chess_windows`, `chess_move`, `chess_analyze`, `chess_action`, `chess_settings`, `chess_game_info`, and closes only that document) and `--full` (runs a complete headless `direct` game to mate and checks PGN/plist consistency).

Tested on macOS 27.2.1 (build `26B131`, `arm64`), Python 3.13.7, `Chess.app` 3.18, Stockfish 19, and Fairy-Stockfish 14.0.1 XQ:

- `test_local.py`: 17/17 unit tests passing (10.4s).
- `test_mcp.py`: all 13 tools verified over stdio (multi-variant analysis, 4-variant direct matches, single-match lock, stop, assisted resume, `chess_games`, read-only `chess_windows`).
- Live GUI autonomous matches verified in `Chess.app` (`normal` Stockfish 19 vs Sjeng level 12; `suicide` Fairy-Stockfish vs Sjeng level 5).

Not tested here: `x86_64` Macs, older `Chess.app` releases with different `_NS:` Accessibility IDs, `test_mcp.py --live` / `--full` in this verification pass, or full Crazyhouse live GUI games against Apple Sjeng.
