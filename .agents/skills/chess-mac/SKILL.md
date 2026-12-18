---
name: chess-mac
description: Full controller and multi-engine AI suite for Apple Chess.app on macOS — all 4 variants (normal, crazyhouse, suicide, losers), all 5 player modes including Game Center matches, live window board/log reading, single-move play, autonomous matches (Stockfish 19 + Fairy-Stockfish + Apple Sjeng), Moves/View/Game actions, Preferences, Edit Game Info, recording, and PGN replay. Dùng khi người dùng muốn điều khiển toàn bộ ứng dụng Cờ vua (Chess.app) trên macOS, đấu hoặc hỗ trợ ván cục bộ hay Game Center, chơi Crazyhouse/Tự sát/Người thua, chỉnh cài đặt, xem/xuất PGN hoặc phân tích thế cờ.
---

Use the `chess_mac` MCP tools (13 tools). Always verify target window before mutating when multiple `Chess.app` windows are open.

## 1. Check Environment & Windows
- Call `chess_doctor` to verify Stockfish 19, Fairy-Stockfish, Apple Sjeng, macOS Accessibility (`window_permission`), supported variants, and open window count.
- Call `chess_windows(include_board=True, include_log=True)` to list all open `Chess.app` windows (both local `.game` and fileless **Game Center** windows), read the 64-square board, Game Log moves, reconstructed FEN, `fen_source`, menu states, and any active sheet/alert.
- Whenever more than one `Chess.app` window is open, pass `window_index`, `window_title`, or `document_path` to any mutating tool (`chess_move`, `chess_action`, `chess_settings`, `chess_game_info`, attached `chess_start`).

## 2. Create New Games (All Variants & Modes Including Game Center)
- Call `chess_new_game` with:
  - `variant`: `"normal"` | `"crazyhouse"` | `"suicide"` | `"losers"`
  - `players`: `"human_vs_human"` | `"human_vs_computer"` | `"computer_vs_human"` | `"computer_vs_computer"` | `"game_center"`
  - `side`: `"white"` | `"black"` | `"either"`
  - `apple_level`: `1..12` (1–4 fixed depth `sd 1..4`; 5–12 time budget `2..256s`)
  - Optional: `fen`, `holding` (Crazyhouse `"[WHITE] [BLACK]"`), `white_name`, `black_name`, `event`, `city`, `country`, `board_style` (`Wood`/`Marble`/`Metal`/`Grass`), `piece_style` (`Wood`/`Marble`/`Metal`/`Fur`), `board_angle`, `board_spin`, `show_game_log`, `show_edge_notation`, `use_dialog=True`, `auto_match=True` (for Game Center Matchmaker).

## 3. Analyze Any Position or Open Window
- Call `chess_analyze`:
  - Explicit position: pass `fen`, `variant` (`normal`/`crazyhouse`/`suicide`/`losers`), optional `holding` and `moves`, `multipv` (`1..5`), `engine` (`auto`/`stockfish`/`fairy`/`sjeng`).
  - Live window (including Game Center): pass `window_index` or `window_title` (leave `fen` empty; pass `variant` if it is a non-standard fileless window).
- Engine routing when `engine="auto"`: **Stockfish 19** for `normal`; **Fairy-Stockfish** for `crazyhouse`/`suicide`/`losers` (automatic fallback to Apple Sjeng).
- Report the legal SAN/UCI move, principal line, engine used, and score from White's perspective. If `fen_source == "board_squares_inferred"`, note that castling/en-passant/pockets were inferred from the 64 squares.

## 4. Play Single Moves (Manual or AI-Assisted on Local or Game Center Windows)
- Call `chess_move`:
  - Explicit move: pass `move` (UCI like `e2e4`, `e7e8q`, Suicide king promotion `e7e8k`, Crazyhouse drop `P@e4`, or SAN like `Nf3`) + window selector.
  - AI plays 1 move: set `engine_play=True` (with optional `engine`, `think_ms`, `variant`) + window selector.
- Crazyhouse drops (`P@e4`) work directly in `direct` mode and via `.game` reload on file-backed windows; on fileless Game Center windows, Apple's `MBCBoardMTLView` only exposes the 64 board squares via Accessibility, so report the suggested drop cleanly if AX cannot press the in-hand tray.

## 5. Autonomous Matches (Local `.game`, Direct Sjeng, Assisted, or Attached Game Center Window)
- Call `chess_start` once (only one background match runs per MCP session):
  - Local GUI (`mode="window"`): requires `window_permission=True`; supports all 4 variants, custom `fen`/`holding`, `resume_id` (12 hex chars), and styling/camera options.
  - Attach to an already-open window / **Game Center match**: set `mode="window"`, pass `window_index` or `window_title`, explicit `side` (`"white"` or `"black"`), and `variant`. Opponent wait has no timeout; incoming Draw/Takeback dialogs pause cleanly with `phase="waiting_for_dialog"` (respond with `chess_action("respond_dialog", response=...)`), and takebacks resync automatically.
  - Unattended (`mode="direct"`): plays AI vs Apple's bundled `sjeng.ChessEngine` across all 4 variants without needing Accessibility.
  - Assisted (`mode="assisted"`): creates a `.game` file and emits `pending` moves for manual/Computer-Use execution.
- Poll `chess_status(game_id, wait_seconds=20)` until `done` (or `waiting_for_dialog` / `pending`). Stop anytime with `chess_stop(game_id)`.
- Fetch final PGN and optionally open in `Chess.app` with `chess_replay(game_id, open_in_app=True)`.

## 6. Menus, Dialogs, Settings, Metadata & Saved Games
- `chess_action`: `takeback`, `resign`, `offer_draw`, `respond_dialog` (`response="accept"|"allow"|"refuse"|"ok"|"cancel"` or exact button title), `show_hint`, `show_last_move`, `toggle_game_log`, `toggle_edge_notation`, `show_achievements`, `toggle_fullscreen`, `save`, `save_as`, `open`, `close`, `focus`, `minimize`, `record_start`, `record_stop`, `shareplay`.
- `chess_settings`: `action="get"|"set"` for `board_style`, `piece_style`, `apple_level`, `speak_moves`, `speak_human_moves`, `primary_voice`, `alternate_voice`, `show_edge_notation`, `show_game_log`, plus `.game`-backed `board_angle`, `board_spin`, `show_move_in_title`.
- `chess_game_info`: `action="get"|"set"` for `white`, `black`, `event`, `city`, `country` on an open window or `.game` file.
- `chess_games`: `action="list"|"read"|"open"|"export_pgn"` for saved `.game` documents.

If new tools are not yet visible in the active MCP session after an upgrade, restart/reconnect the client (or run `bash Install.command`) so the MCP server reloads all 13 tool schemas.
