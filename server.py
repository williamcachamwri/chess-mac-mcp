"""Full Apple Chess.app MCP over stdio (all variants, Game Center, menus, settings, multi-engine AI)."""

from __future__ import annotations

import atexit
import json
import random
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Annotated, Literal

import chess
from mcp.server.fastmcp import FastMCP
from pydantic import Field

from engine import (
    BOARD_STYLES,
    GAMES,
    PIECE_STYLES,
    ROOT,
    SJENG,
    THREADS,
    analyze_position,
    atomic,
    build_pgn,
    document,
    export,
    fairy_stockfish_info,
    read_game_file,
    read_live,
    read_meta,
    resolve_engine,
    sjeng,
    stockfish,
    update_game_plist,
    validate_path,
    write_meta,
)
from variants import (
    VARIANTS,
    board_placement,
    format_holding,
    make_board,
    move_to_uci,
    normalize_variant,
    parse_move,
    reconstruct_board,
)

mcp = FastMCP("chess_mac")
lock = threading.RLock()
ax_lock = threading.RLock()
current: Match | None = None
window_variants: dict[str, str] = {}

Millis = Annotated[int, Field(ge=100, le=30000, strict=True)]
Mode = Literal["window", "direct", "assisted"]
Side = Literal["white", "black", "either"]
VariantName = Literal["normal", "crazyhouse", "suicide", "losers"]
EngineChoice = Literal["auto", "stockfish", "fairy", "sjeng"]
PlayersMode = Literal[
    "human_vs_human",
    "human_vs_computer",
    "computer_vs_human",
    "computer_vs_computer",
    "game_center",
]
ActionName = Literal[
    "takeback",
    "resign",
    "offer_draw",
    "respond_dialog",
    "show_hint",
    "show_last_move",
    "toggle_game_log",
    "toggle_edge_notation",
    "show_achievements",
    "toggle_fullscreen",
    "save",
    "save_as",
    "open",
    "close",
    "focus",
    "minimize",
    "record_start",
    "record_stop",
    "shareplay",
]


def run(*args, timeout: int = 20) -> str:
    r = subprocess.run(
        list(map(str, args)),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:600] or "Command failed")
    return r.stdout.strip()


def board_json(*args, timeout: int = 25) -> dict:
    with ax_lock:
        out = run(ROOT / "Board", *args, timeout=timeout)
    try:
        return json.loads(out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Unexpected Board CLI output: {out[:200]}") from exc


def launch(path: Path | str) -> None:
    run("/usr/bin/open", "-a", "/System/Applications/Chess.app", str(path))


def matches(before: chess.Board, after: chess.Board) -> bool:
    return after.move_stack[: before.ply()] == before.move_stack


def _selector_flags(win: dict) -> list[str]:
    doc = win.get("document") or ""
    if doc:
        return ["--doc", doc]
    idx = win.get("index")
    if idx is not None:
        return ["--index", str(idx)]
    title = win.get("title") or ""
    if title:
        return ["--title", title]
    return []


def _resolve_window(
    window_index: int | None = None,
    window_title: str | None = None,
    document_path: str | None = None,
    *,
    require_unambiguous: bool = True,
) -> tuple[dict, list[str]]:
    listing = board_json("windows")
    if not listing.get("running"):
        raise RuntimeError("Chess.app is not running")
    wins = listing.get("windows") or []
    if not wins:
        raise RuntimeError("No Chess.app windows are open")

    if document_path:
        target = str(Path(document_path).expanduser().resolve())
        hits = [w for w in wins if (w.get("document") or "") == target]
        if len(hits) != 1:
            raise ValueError(
                f"Cannot uniquely identify Chess window for document {target!r} (matched {len(hits)})"
            )
        return hits[0], ["--doc", target]

    if window_title:
        low = window_title.lower()
        hits = [w for w in wins if low in (w.get("title") or "").lower()]
        if len(hits) != 1:
            summary = "; ".join(f"[{w['index']}] {w.get('title', '')}" for w in wins)
            raise ValueError(
                f"window_title {window_title!r} matched {len(hits)} windows. Open windows: {summary}"
            )
        return hits[0], _selector_flags(hits[0])

    if window_index is not None:
        if window_index < 0 or window_index >= len(wins):
            raise ValueError(f"window_index {window_index} out of range (0..{len(wins) - 1})")
        return wins[window_index], _selector_flags(wins[window_index])

    if len(wins) == 1:
        return wins[0], _selector_flags(wins[0])

    if require_unambiguous:
        summary = "; ".join(f"[{w['index']}] {w.get('title', '')}" for w in wins)
        raise ValueError(
            f"Ambiguous target: {len(wins)} Chess.app windows are open. Specify window_index, window_title, or document_path. Open windows: {summary}"
        )
    return wins[0], _selector_flags(wins[0])


def _resolve_variant(
    win: dict,
    explicit_variant: str | None = None,
) -> tuple[str, str]:
    if explicit_variant is not None:
        return normalize_variant(explicit_variant), "explicit"
    doc = win.get("document") or ""
    if doc:
        p = Path(doc)
        if p.is_file():
            try:
                info = read_game_file(p)
                return info["variant"], "game_file"
            except Exception:
                pass
        if doc in window_variants:
            return window_variants[doc], "session_registry"
    title = win.get("title") or ""
    if title in window_variants:
        return window_variants[title], "session_registry"
    short = title.split(" | ")[0].strip()
    if short and short in window_variants:
        return window_variants[short], "session_registry"
    return "normal", "assumed_normal"


def _read_window_state(
    win: dict,
    sel_flags: list[str],
    *,
    variant: str | None = None,
    include_log: bool = True,
    temp_open_log: bool = True,
    focus: bool = False,
) -> dict:
    cmd = ["read-board", *sel_flags]
    cmd.extend(["--include-log", "true" if include_log else "false"])
    if temp_open_log and include_log:
        cmd.extend(["--temp-open-log", "true"])
    if focus:
        cmd.extend(["--focus", "true"])
    raw = board_json(*cmd)
    win_info = raw.get("window") or win
    v, v_source = _resolve_variant(win_info, variant)
    doc = win_info.get("document") or ""
    squares = raw.get("squares") or {}
    log_moves = raw.get("log_moves") or []
    turn_hint = win_info.get("turn_hint")
    outcome_hint = win_info.get("outcome_hint")

    board: chess.Board
    fen_source: str
    warnings: list[str] = []

    used_file = False
    if doc and Path(doc).is_file():
        try:
            ginfo = read_game_file(Path(doc))
            if board_placement(ginfo["board"]) == raw.get("board_fen"):
                board = ginfo["board"]
                fen_source = "game_file"
                used_file = True
        except Exception as exc:
            warnings.append(f"Could not read backing .game file: {exc}")

    if not used_file:
        board, fen_source, rec_warnings = reconstruct_board(
            squares,
            log_moves if include_log else [],
            turn_hint,
            variant=v,
        )
        warnings.extend(rec_warnings)

    result = outcome_hint or (board.result() if board.is_game_over() else "*")
    return {
        "window": win_info,
        "variant": v,
        "variant_source": v_source,
        "fen": board.fen(),
        "board_fen": raw.get("board_fen"),
        "fen_source": fen_source,
        "holding": format_holding(board) if v == "crazyhouse" else "[] []",
        "turn": "white" if board.turn else "black",
        "ply": board.ply(),
        "moves": [move_to_uci(m) for m in board.move_stack],
        "log_moves": log_moves,
        "result": result,
        "squares": squares,
        "menus": raw.get("menus") or {},
        "sheet": raw.get("sheet"),
        "warnings": warnings,
        "_board": board,
    }


def _reload_document_with_updates(
    doc_path: Path,
    *,
    updates: dict | None = None,
    new_bytes: bytes | None = None,
) -> None:
    try:
        board_json("action", "--doc", str(doc_path), "--name", "save")
    except RuntimeError:
        pass
    board_json("action", "--doc", str(doc_path), "--name", "close")
    time.sleep(0.35)
    if new_bytes is not None:
        atomic(doc_path, new_bytes)
    elif updates:
        update_game_plist(doc_path, updates)
    launch(doc_path)
    time.sleep(1.2)


class Match:
    def __init__(
        self,
        mode: str,
        side: str,
        think: int,
        level: int,
        limit: int,
        cap: int,
        resume_id: str | None = None,
        *,
        variant: str = "normal",
        engine_pref: str = "auto",
        fen: str | None = None,
        holding: str | None = None,
        window_index: int | None = None,
        window_title: str | None = None,
        board_style: str | None = None,
        piece_style: str | None = None,
        board_angle: int | float | None = 60,
        board_spin: int | float | None = None,
        show_game_log: bool = True,
        show_edge_notation: bool | None = None,
    ):
        self.mode = mode
        self.attached = window_index is not None or window_title is not None
        if self.attached and mode != "window":
            raise ValueError("window_index / window_title attachment is only supported in mode='window'")
        if self.attached and side == "either":
            raise ValueError("Attached live/Game Center matches require explicit side='white' or 'black'")
        self.side = random.choice(("white", "black")) if side == "either" else side
        self.think, self.level, self.limit, self.cap = think, level, limit, cap
        self.variant = normalize_variant(variant)
        self.engine_pref = engine_pref
        self.start_fen = fen
        self.start_holding = holding
        self.window_index = window_index
        self.window_title = window_title
        self.board_style = board_style
        self.piece_style = piece_style
        self.board_angle = board_angle
        self.board_spin = board_spin
        self.show_game_log = show_game_log
        self.show_edge_notation = show_edge_notation

        self.resuming = resume_id is not None
        if self.resuming and (
            not re.fullmatch("[0-9a-f]{12}", resume_id) or mode == "direct" or self.attached
        ):
            raise ValueError(
                "Only local window or assisted mode may resume a 12-digit hex game ID"
            )
        self.id = resume_id or uuid.uuid4().hex[:12]
        GAMES.mkdir(mode=0o700, exist_ok=True)
        base = GAMES / ("ChessMCP-" + self.id)
        self.path, self.pgn = base.with_suffix(".game"), base.with_suffix(".pgn")
        self.cancel = threading.Event()
        self.done = threading.Event()
        self.state: dict = {
            "game_id": self.id,
            "mode": mode,
            "variant": self.variant,
            "stockfish_side": self.side,
            "side": self.side,
            "engine_pref": engine_pref,
            "think_ms": think,
            "phase": "starting",
            "result": "*",
            "ply": 0,
            "game": str(self.path),
            "pgn": str(self.pgn),
            "attached_window": None,
        }
        self.thread = threading.Thread(target=self.play, daemon=True)

    def update(self, **kw) -> None:
        with lock:
            self.state.update(kw)

    def snapshot(self) -> dict:
        with lock:
            return dict(self.state, done=self.done.is_set())

    def check(self) -> None:
        if self.cancel.is_set():
            raise InterruptedError()

    def _engine_label(self) -> str:
        chosen = resolve_engine(self.variant, self.engine_pref)
        if chosen == "stockfish":
            return "Stockfish 19"
        if chosen == "fairy":
            return "Fairy-Stockfish 14.0.1"
        return "Apple Sjeng 11.2"

    def save(self, b: chess.Board, result: str, *, white_name: str | None = None, black_name: str | None = None) -> None:
        eng_lbl = self._engine_label()
        export(
            b,
            self.side,
            self.pgn,
            result,
            variant=self.variant,
            white_name=white_name,
            black_name=black_name,
            start_fen=self.start_fen,
            engine_label=eng_lbl,
        )
        if self.mode == "direct" or self.attached:
            atomic(
                self.path,
                document(
                    b,
                    self.side,
                    False,
                    self.level,
                    variant=self.variant,
                    white_name=white_name,
                    black_name=black_name,
                    board_style=self.board_style,
                    piece_style=self.piece_style,
                    board_angle=self.board_angle,
                    board_spin=self.board_spin,
                    show_game_log=self.show_game_log,
                    show_edge_notation=self.show_edge_notation,
                    result=result,
                    engine_label=eng_lbl,
                ),
            )
        self.update(
            fen=b.fen(),
            holding=format_holding(b) if self.variant == "crazyhouse" else "[] []",
            ply=b.ply(),
            result=result,
            turn="white" if b.turn else "black",
            moves=[move_to_uci(m) for m in b.move_stack],
            pending=None,
        )

    def wait_for_save(self, b: chess.Board, expected: chess.Move | None = None) -> tuple[chess.Board, str]:
        deadline = time.monotonic() + (
            900 if self.mode == "assisted" or self.level >= 10 else 180
        )
        while time.monotonic() < deadline:
            self.check()
            actual, result = read_live(self.path, self.side, variant=self.variant)
            if not matches(b, actual) or actual.ply() > b.ply() + (
                2 if expected else 1
            ):
                raise RuntimeError(
                    "Unexpected change to this game. Stopped without further input."
                )
            if actual.ply() > b.ply():
                if expected and actual.move_stack[b.ply()] != expected:
                    raise RuntimeError("Saved move does not match engine")
                return actual, result
            if result in ("1-0", "0-1", "1/2-1/2"):
                return actual, result
            self.cancel.wait(0.4)
        raise TimeoutError(
            "No new saved move. Check Chess.app and save the game with Command-S."
        )

    def _play_attached(self) -> None:
        win, sel_flags = _resolve_window(
            window_index=self.window_index,
            window_title=self.window_title,
            require_unambiguous=True,
        )
        self.update(attached_window={"index": win.get("index"), "title": win.get("title"), "is_game_center": win.get("is_game_center")})
        last_ply = -1
        moves_played = 0
        while not self.cancel.is_set():
            self.check()
            st = _read_window_state(
                win,
                sel_flags,
                variant=self.variant,
                include_log=True,
                temp_open_log=True,
                focus=False,
            )
            win = st["window"]
            sel_flags = _selector_flags(win)
            sheet = st.get("sheet")
            if sheet is not None:
                self.update(phase="waiting_for_dialog", sheet=sheet)
                self.cancel.wait(0.5)
                continue
            self.update(sheet=None)
            b: chess.Board = st["_board"]
            res = st["result"]
            if b.ply() != last_ply:
                self.save(b, res)
                last_ply = b.ply()
            if res in ("1-0", "0-1", "1/2-1/2") or b.is_game_over():
                final_res = res if res in ("1-0", "0-1", "1/2-1/2") else b.result()
                self.save(b, final_res)
                outcome = b.outcome()
                self.update(
                    phase="finished",
                    reason=outcome.termination.name if outcome else "Chess.app",
                )
                return
            if moves_played >= self.cap:
                self.update(phase="ply_limit", reason="ply_limit")
                return
            is_our_turn = b.turn == (self.side == "white")
            if is_our_turn:
                self.update(phase="thinking")
                info = analyze_position(
                    b,
                    variant=self.variant,
                    think_ms=self.think,
                    engine=self.engine_pref,
                )
                self.check()
                self.update(analysis=info, engine=info.get("engine"))
                move = parse_move(b, info["uci"])
                uci = move_to_uci(move)
                if "@" in uci:
                    doc = win.get("document") or ""
                    if not doc:
                        raise RuntimeError(
                            f"Crazyhouse drop {uci} cannot be pressed via AX on a fileless Game Center window."
                        )
                    b.push(move)
                    _reload_document_with_updates(
                        Path(doc),
                        new_bytes=document(
                            b,
                            self.side,
                            True,
                            self.level,
                            variant=self.variant,
                            board_style=self.board_style,
                            piece_style=self.piece_style,
                            board_angle=self.board_angle,
                            board_spin=self.board_spin,
                            show_game_log=self.show_game_log,
                            show_edge_notation=self.show_edge_notation,
                            engine_label=self._engine_label(),
                        ),
                    )
                else:
                    board_json(
                        "move",
                        *sel_flags,
                        "--uci",
                        uci,
                        "--expected-board-fen",
                        board_placement(b),
                        "--variant",
                        self.variant,
                        "--save",
                    )
                    b.push(move)
                moves_played += 1
                self.save(b, b.result() if b.is_game_over() else "*")
                last_ply = b.ply()
                self.update(phase="waiting_for_opponent")
                self.cancel.wait(0.8)
            else:
                self.update(phase="waiting_for_opponent")
                self.cancel.wait(1.0)

    def play(self) -> None:
        try:
            if self.attached:
                self._play_attached()
                return

            b = make_board(self.variant, fen=self.start_fen, holding=self.start_holding)
            result = "*"
            eng_lbl = self._engine_label()
            if self.mode != "direct":
                if self.resuming:
                    meta = read_meta(self.path)
                    if meta:
                        self.variant = normalize_variant(meta.get("variant", self.variant))
                        self.start_fen = meta.get("start_fen")
                        self.start_holding = meta.get("start_holding")
                    else:
                        info = read_game_file(self.path)
                        self.variant = info["variant"]
                    b, result = read_live(self.path, self.side, variant=self.variant)
                    if b.is_game_over() or result != "*":
                        raise ValueError("Game already finished")
                    self.cap = min(1200, self.cap + b.ply())
                else:
                    write_meta(self.path, self.variant, self.start_fen, self.start_holding)
                    atomic(
                        self.path,
                        document(
                            b,
                            self.side,
                            True,
                            self.level,
                            variant=self.variant,
                            board_style=self.board_style,
                            piece_style=self.piece_style,
                            board_angle=self.board_angle,
                            board_spin=self.board_spin,
                            show_game_log=self.show_game_log,
                            show_edge_notation=self.show_edge_notation,
                            engine_label=eng_lbl,
                        ),
                    )
                if self.mode == "window":
                    launch(self.path)
                    self.cancel.wait(2)
            self.save(b, result)

            while b.ply() < self.cap and result == "*" and not b.is_game_over():
                self.check()
                if b.turn == (self.side == "white"):
                    self.update(phase="thinking")
                    info = analyze_position(
                        b,
                        variant=self.variant,
                        think_ms=self.think,
                        engine=self.engine_pref,
                        start_fen=self.start_fen,
                        start_holding=self.start_holding,
                    )
                    move = parse_move(b, info["uci"])
                    uci = move_to_uci(move)
                    self.check()
                    self.update(analysis=info, engine=info.get("engine"))
                    if self.mode == "direct":
                        b.push(move)
                    else:
                        if self.mode == "window":
                            saved, res = read_live(self.path, self.side, variant=self.variant)
                            if saved.move_stack != b.move_stack or res != "*":
                                raise RuntimeError("Game changed while thinking")
                            self.check()
                            if "@" in uci:
                                b_next = b.copy()
                                b_next.push(move)
                                _reload_document_with_updates(
                                    self.path,
                                    new_bytes=document(
                                        b_next,
                                        self.side,
                                        True,
                                        self.level,
                                        variant=self.variant,
                                        board_style=self.board_style,
                                        piece_style=self.piece_style,
                                        board_angle=self.board_angle,
                                        board_spin=self.board_spin,
                                        show_game_log=self.show_game_log,
                                        show_edge_notation=self.show_edge_notation,
                                        engine_label=eng_lbl,
                                    ),
                                )
                                self.update(phase="waiting_for_save")
                            else:
                                occupied = ",".join(
                                    sorted(chess.square_name(s) for s in b.piece_map())
                                )
                                with ax_lock:
                                    run(ROOT / "Board", self.path, occupied, uci)
                                self.update(phase="waiting_for_save")
                        else:
                            self.update(phase="play_in_chess", pending=uci)
                        b, result = self.wait_for_save(b, move)
                else:
                    self.update(phase="waiting_for_apple")
                    if self.mode == "direct":
                        b.push(
                            sjeng(
                                b,
                                self.limit,
                                self.cancel,
                                variant=self.variant,
                                start_fen=self.start_fen,
                                start_holding=self.start_holding,
                            )
                        )
                    else:
                        b, result = self.wait_for_save(b)
                if b.is_game_over():
                    result = b.result()
                self.save(b, result)
            outcome = b.outcome()
            self.update(
                phase="finished" if result != "*" else "ply_limit",
                reason=outcome.termination.name
                if outcome
                else ("Chess.app" if result != "*" else "ply_limit"),
            )
        except InterruptedError:
            self.update(phase="stopped")
        except Exception as e:  # noqa: BLE001 - surface worker failures through MCP status
            self.update(phase="error", error=f"{type(e).__name__}: {e}")
        finally:
            self.done.set()


# MARK: - Original 6 MCP Tools (Backward Compatible + Upgraded)


@mcp.tool()
def chess_doctor() -> dict:
    """Check Stockfish 19, Fairy-Stockfish, Apple Sjeng, macOS Accessibility, supported variants, and open Chess.app windows."""
    with stockfish() as engine:
        sf_name = engine.id["name"]
    fairy = fairy_stockfish_info()
    try:
        with ax_lock:
            ax = run(ROOT / "Board", "check")
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        ax = str(exc)
    open_windows = 0
    chess_running = False
    if ax == "ready":
        try:
            w = board_json("windows")
            chess_running = bool(w.get("running"))
            open_windows = len(w.get("windows") or [])
        except Exception:
            pass
    return {
        "stockfish": sf_name,
        "fairy_stockfish": fairy,
        "threads": THREADS,
        "hash_mb": 256,
        "skill": 20,
        "limit_strength": False,
        "apple_engine": str(SJENG),
        "sjeng_available": SJENG.is_file(),
        "variants": list(VARIANTS),
        "board_styles": list(BOARD_STYLES),
        "piece_styles": list(PIECE_STYLES),
        "accessibility": ax,
        "window_permission": ax == "ready",
        "chess_running": chess_running,
        "open_windows": open_windows,
        "games": str(GAMES),
    }


@mcp.tool()
def chess_start(
    mode: Mode = "window",
    side: Side = "white",
    think_ms: Millis = 3000,
    apple_level: Annotated[int, Field(ge=1, le=12, strict=True)] = 5,
    sjeng_ms: Millis = 5000,
    max_plies: Annotated[int, Field(ge=2, le=600, strict=True)] = 300,
    resume_id: str | None = None,
    variant: VariantName = "normal",
    engine: EngineChoice = "auto",
    fen: str | None = None,
    holding: str | None = None,
    window_index: int | None = None,
    window_title: str | None = None,
    board_style: str | None = None,
    piece_style: str | None = None,
    board_angle: int | float | None = 60,
    board_spin: int | float | None = None,
    show_game_log: bool = True,
    show_edge_notation: bool | None = None,
) -> dict:
    """Start an autonomous match in any variant (normal/crazyhouse/suicide/losers) or attach to an open Chess.app window (including Game Center).
    mode='window' drives Chess.app via AX (or attaches to window_index/window_title).
    mode='direct' plays AI against Apple's bundled Sjeng process directly.
    mode='assisted' writes a .game document and emits pending moves.
    engine='auto' uses Stockfish 19 for normal and Fairy-Stockfish (fallback Sjeng) for variants."""
    global current
    v = normalize_variant(variant)
    resolve_engine(v, engine)
    with lock:
        if current and not current.done.is_set():
            raise RuntimeError("Already playing " + current.id)
        if not SJENG.is_file() and window_index is None and window_title is None:
            raise RuntimeError("Apple Chess.app is missing")
        if mode == "window":
            with ax_lock:
                run(ROOT / "Board", "check")
        current = Match(
            mode,
            side,
            think_ms,
            apple_level,
            sjeng_ms,
            max_plies,
            resume_id,
            variant=v,
            engine_pref=engine,
            fen=fen,
            holding=holding,
            window_index=window_index,
            window_title=window_title,
            board_style=board_style,
            piece_style=piece_style,
            board_angle=board_angle,
            board_spin=board_spin,
            show_game_log=show_game_log,
            show_edge_notation=show_edge_notation,
        )
        current.thread.start()
        return current.snapshot()


def active(game_id: str) -> Match:
    with lock:
        if current is None or current.id != game_id:
            raise ValueError("Unknown game in this session")
        return current


@mcp.tool()
def chess_status(
    game_id: str, wait_seconds: Annotated[int, Field(ge=0, le=30)] = 0
) -> dict:
    """Read position, analysis, active dialogs, and saved paths. Optionally wait until done, dialog, or assisted input."""
    game = active(game_id)
    end = time.monotonic() + wait_seconds
    while not game.done.is_set() and time.monotonic() < end:
        snap = game.snapshot()
        if snap.get("pending") or snap.get("phase") == "waiting_for_dialog":
            break
        game.done.wait(0.2)
    return game.snapshot()


@mcp.tool()
def chess_stop(game_id: str) -> dict:
    """Request a stop after the current calculation. Leave the document and PGN intact."""
    game = active(game_id)
    game.cancel.set()
    game.done.wait(2)
    return game.snapshot()


@mcp.tool()
def chess_analyze(
    fen: str | None = None,
    think_ms: Millis = 3000,
    variant: VariantName | None = None,
    holding: str | None = None,
    moves: list[str] | None = None,
    engine: EngineChoice = "auto",
    multipv: Annotated[int, Field(ge=1, le=5, strict=True)] = 1,
    window_index: int | None = None,
    window_title: str | None = None,
) -> dict:
    """Analyze any legal position in normal/crazyhouse/suicide/losers, or analyze an open Chess.app window (including Game Center) directly."""
    fen_source = "explicit"
    variant_source = "explicit" if variant is not None else "assumed_normal"
    warnings: list[str] = []

    if window_index is not None or window_title is not None:
        win, sel_flags = _resolve_window(
            window_index=window_index,
            window_title=window_title,
            require_unambiguous=True,
        )
        st = _read_window_state(
            win,
            sel_flags,
            variant=variant,
            include_log=True,
            temp_open_log=True,
            focus=False,
        )
        b = st["_board"]
        v = st["variant"]
        variant_source = st["variant_source"]
        fen_source = st["fen_source"]
        warnings = st["warnings"]
    else:
        v = normalize_variant(variant)
        if fen and len(fen) > 200:
            raise ValueError("FEN too long")
        b = make_board(v, fen=fen, holding=holding)
        if moves:
            for m_tok in moves:
                b.push(parse_move(b, m_tok))
        if v == "normal" and not b.is_valid():
            raise ValueError("Invalid position")

    result = analyze_position(
        b,
        variant=v,
        think_ms=think_ms,
        engine=engine,
        multipv=multipv,
        start_fen=fen if (window_index is None and window_title is None) else None,
        start_holding=holding,
    )
    result["fen"] = b.fen()
    result["holding"] = format_holding(b) if v == "crazyhouse" else "[] []"
    result["variant_source"] = variant_source
    result["fen_source"] = fen_source
    if warnings:
        result["warnings"] = warnings
    return result


@mcp.tool()
def chess_replay(game_id: str, open_in_app: bool = False) -> dict:
    """Fetch PGN and optionally open a completed game in Chess.app. Works for active session IDs or saved IDs in games/."""
    with lock:
        in_session = current is not None and current.id == game_id
        game = current if in_session else None
    if game is not None:
        if not game.done.is_set():
            raise ValueError("Wait for completion or stop first")
        if open_in_app:
            if game.mode != "direct" and not game.attached:
                raise ValueError("Live games are already in Chess")
            launch(game.path)
        return {"pgn": game.pgn.read_text(), "game": str(game.path), "opened": open_in_app}

    if not re.fullmatch("[0-9a-f]{12}", game_id):
        raise ValueError("Unknown game in this session")
    base = GAMES / ("ChessMCP-" + game_id)
    game_path = base.with_suffix(".game")
    pgn_path = base.with_suffix(".pgn")
    if not game_path.is_file() and not pgn_path.is_file():
        raise ValueError("Unknown game ID")
    pgn_text = pgn_path.read_text() if pgn_path.is_file() else read_game_file(game_path)["pgn"]
    if open_in_app and game_path.is_file():
        launch(game_path)
    return {"pgn": pgn_text, "game": str(game_path), "opened": open_in_app}


# MARK: - 7 New Full Chess.app Control Tools


@mcp.tool()
def chess_windows(
    window_index: int | None = None,
    window_title: str | None = None,
    include_board: bool = True,
    include_log: bool = True,
    variant: VariantName | None = None,
) -> dict:
    """List all open Chess.app windows (local & Game Center) and optionally inspect board squares, Game Log, FEN, menus, and active sheets."""
    listing = board_json("windows")
    wins = listing.get("windows") or []
    out: dict = {
        "running": bool(listing.get("running")),
        "pid": listing.get("pid"),
        "window_count": len(wins),
        "windows": wins,
    }
    if not wins or not include_board:
        return out

    if window_index is not None or window_title is not None or len(wins) == 1:
        win, sel_flags = _resolve_window(
            window_index=window_index,
            window_title=window_title,
            require_unambiguous=False,
        )
        st = _read_window_state(
            win,
            sel_flags,
            variant=variant,
            include_log=include_log,
            temp_open_log=include_log,
            focus=False,
        )
        st.pop("_board", None)
        out["selected"] = st
    return out


@mcp.tool()
def chess_new_game(
    variant: VariantName = "normal",
    players: PlayersMode = "human_vs_computer",
    side: Side = "white",
    apple_level: Annotated[int, Field(ge=1, le=12, strict=True)] = 5,
    fen: str | None = None,
    holding: str | None = None,
    white_name: str | None = None,
    black_name: str | None = None,
    event: str | None = None,
    city: str | None = None,
    country: str | None = None,
    board_style: str | None = None,
    piece_style: str | None = None,
    board_angle: int | float | None = 60,
    board_spin: int | float | None = None,
    show_game_log: bool = True,
    show_edge_notation: bool | None = None,
    use_dialog: bool = False,
    auto_match: bool = False,
) -> dict:
    """Create a new Chess.app game with any variant (normal/crazyhouse/suicide/losers) and player mode (HvH/HvC/CvH/CvC/game_center).
    Uses the native New Game sheet when players='game_center' or use_dialog=True; otherwise writes a .game file in games/ and opens it."""
    v = normalize_variant(variant)
    if players == "game_center" or use_dialog:
        res = board_json(
            "new-game",
            "--variant",
            v,
            "--players",
            players,
            "--side",
            side,
            "--level",
            str(apple_level),
            *(["--auto-match", "true"] if auto_match else []),
        )
        win = res.get("window") or {}
        if win.get("title"):
            window_variants[win["title"]] = v
            short = win["title"].split(" | ")[0].strip()
            if short:
                window_variants[short] = v
        return res

    chosen_side = random.choice(("white", "black")) if side == "either" else side
    effective_players = players
    if players in ("human_vs_computer", "computer_vs_human") and side in ("white", "black", "either"):
        if chosen_side == "white" and players == "human_vs_computer":
            effective_players = "human_vs_computer"
        elif chosen_side == "black" and players == "human_vs_computer":
            effective_players = "computer_vs_human"

    b = make_board(v, fen=fen, holding=holding)
    gid = uuid.uuid4().hex[:12]
    GAMES.mkdir(mode=0o700, exist_ok=True)
    path = GAMES / f"ChessMCP-{gid}.game"
    write_meta(path, v, fen, holding)
    atomic(
        path,
        document(
            b,
            chosen_side,
            live=(effective_players != "human_vs_human"),
            level=apple_level,
            variant=v,
            players_mode=effective_players,
            white_name=white_name,
            black_name=black_name,
            event=event,
            city=city,
            country=country,
            board_style=board_style,
            piece_style=piece_style,
            board_angle=board_angle,
            board_spin=board_spin,
            show_game_log=show_game_log,
            show_edge_notation=show_edge_notation,
        ),
    )
    window_variants[str(path.resolve())] = v
    launch(path)
    time.sleep(1.2)
    return {
        "started": True,
        "game_id": gid,
        "game": str(path),
        "variant": v,
        "players": effective_players,
        "side": chosen_side,
        "apple_level": apple_level,
        "fen": b.fen(),
        "holding": format_holding(b) if v == "crazyhouse" else "[] []",
    }


@mcp.tool()
def chess_move(
    move: str | None = None,
    window_index: int | None = None,
    window_title: str | None = None,
    document_path: str | None = None,
    engine_play: bool = False,
    engine: EngineChoice = "auto",
    think_ms: Millis = 3000,
    variant: VariantName | None = None,
    save_after: bool = True,
) -> dict:
    """Play a single move on any open Chess.app window (local or Game Center). Pass explicit UCI/SAN move OR set engine_play=True for AI move."""
    if not move and not engine_play:
        raise ValueError("Provide either 'move' (UCI/SAN) or engine_play=True")
    win, sel_flags = _resolve_window(
        window_index=window_index,
        window_title=window_title,
        document_path=document_path,
        require_unambiguous=True,
    )
    st = _read_window_state(
        win,
        sel_flags,
        variant=variant,
        include_log=True,
        temp_open_log=True,
        focus=True,
    )
    b: chess.Board = st["_board"]
    v = st["variant"]
    analysis = None

    if engine_play:
        if v == "crazyhouse" and st["fen_source"] == "board_squares_inferred":
            raise ValueError(
                "Crazyhouse Game Log could not be reconstructed, so pockets are unknown; open Game Log or supply explicit move."
            )
        analysis = analyze_position(b, variant=v, think_ms=think_ms, engine=engine)
        if "uci" not in analysis:
            raise ValueError(f"Game already over: {analysis}")
        parsed = parse_move(b, analysis["uci"])
    else:
        parsed = parse_move(b, move or "")

    uci = move_to_uci(parsed)
    san = b.san(parsed)

    if "@" in uci:
        doc = win.get("document") or ""
        if not doc:
            raise RuntimeError(
                f"Crazyhouse drop {uci} cannot be pressed via AX on a fileless Game Center window because MBCBoardMTLView only exposes the 64 board squares."
            )
        doc_p = validate_path(doc, exts=(".game",), must_exist=True, write=True)
        ginfo = read_game_file(doc_p)
        b_next = ginfo["board"]
        b_next.push(parsed)
        raw_plist = dict(ginfo["data"])
        raw_plist["Moves"] = "".join(move_to_uci(m) + "\n" for m in b_next.move_stack)
        raw_plist["Position"] = b_next.fen(en_passant="fen").split("[")[0] + " " + " ".join(b_next.fen(en_passant="fen").split()[1:])
        raw_plist["Holding"] = format_holding(b_next)
        if b_next.is_game_over():
            raw_plist["Result"] = b_next.result()
        import plistlib
        _reload_document_with_updates(doc_p, new_bytes=plistlib.dumps(raw_plist))
        return {
            "moved": uci,
            "san": san,
            "method": "game_file_reload",
            "variant": v,
            "variant_source": st["variant_source"],
            "fen_source": st["fen_source"],
            "fen_after": b_next.fen(),
            "holding_after": format_holding(b_next),
            "analysis": analysis,
            "warnings": st["warnings"],
        }

    cmd = [
        "move",
        *sel_flags,
        "--uci",
        uci,
        "--expected-board-fen",
        st["board_fen"],
        "--variant",
        v,
    ]
    if save_after:
        cmd.extend(["--save", "true"])
    res = board_json(*cmd)
    return {
        "moved": uci,
        "san": san,
        "method": "accessibility",
        "variant": v,
        "variant_source": st["variant_source"],
        "fen_source": st["fen_source"],
        "board_fen_before": res.get("board_fen_before"),
        "board_fen_after": res.get("board_fen_after"),
        "window": res.get("window"),
        "analysis": analysis,
        "warnings": st["warnings"],
    }


@mcp.tool()
def chess_action(
    action: ActionName,
    window_index: int | None = None,
    window_title: str | None = None,
    document_path: str | None = None,
    response: str | None = None,
    path: str | None = None,
) -> dict:
    """Execute any Chess.app menu, dialog, or window action (takeback, resign, offer_draw, respond_dialog, show_hint, show_last_move, toggle_game_log, toggle_edge_notation, show_achievements, toggle_fullscreen, save, save_as, open, close, focus, minimize, record_start, record_stop, shareplay)."""
    if action == "open":
        if not path:
            raise ValueError("action='open' requires 'path'")
        valid = validate_path(path, exts=(".game", ".pgn"), must_exist=True, write=False)
        return board_json("action", "--name", "open", "--path", str(valid))

    if action == "shareplay":
        return board_json("action", "--name", "shareplay")

    win, sel_flags = _resolve_window(
        window_index=window_index,
        window_title=window_title,
        document_path=document_path,
        require_unambiguous=True,
    )
    cmd = ["action", *sel_flags, "--name", action]
    if action == "respond_dialog":
        if not response:
            raise ValueError("action='respond_dialog' requires 'response' (e.g. accept, refuse, allow, ok, cancel)")
        cmd.extend(["--response", response])
    if action == "save_as" and path:
        valid = validate_path(path, exts=(".game", ".pgn"), must_exist=False, write=True)
        cmd.extend(["--path", str(valid)])
    return board_json(*cmd)


@mcp.tool()
def chess_settings(
    action: Literal["get", "set"] = "get",
    window_index: int | None = None,
    window_title: str | None = None,
    document_path: str | None = None,
    board_style: str | None = None,
    piece_style: str | None = None,
    apple_level: Annotated[int | None, Field(ge=1, le=12, strict=True)] = None,
    speak_moves: bool | None = None,
    speak_human_moves: bool | None = None,
    primary_voice: str | None = None,
    alternate_voice: str | None = None,
    show_edge_notation: bool | None = None,
    show_game_log: bool | None = None,
    show_move_in_title: bool | None = None,
    board_angle: int | float | None = None,
    board_spin: int | float | None = None,
) -> dict:
    """Read or update Chess.app Preferences (board/piece style, strength 1..12, speech/voices), View toggles, and .game 3D camera settings."""
    win, sel_flags = _resolve_window(
        window_index=window_index,
        window_title=window_title,
        document_path=document_path,
        require_unambiguous=(action == "set"),
    )
    doc = win.get("document") or ""

    if action == "get":
        res = board_json("settings", "--mode", "get", *sel_flags)
        if doc and Path(doc).is_file():
            try:
                ginfo = read_game_file(Path(doc))
                for k in ("board_angle", "board_spin", "show_move_in_title", "show_edge_notation", "show_game_log"):
                    if ginfo["settings"].get(k) is not None:
                        res["settings"][k] = ginfo["settings"][k]
            except Exception:
                pass
        return res

    # action == "set"
    if board_style and board_style not in BOARD_STYLES:
        raise ValueError(f"Invalid board_style {board_style!r}; expected one of {BOARD_STYLES}")
    if piece_style and piece_style not in PIECE_STYLES:
        raise ValueError(f"Invalid piece_style {piece_style!r}; expected one of {PIECE_STYLES}")

    plist_updates: dict = {}
    if board_angle is not None:
        plist_updates["MBCBoardAngle"] = board_angle
    if board_spin is not None:
        plist_updates["MBCBoardSpin"] = board_spin
    if show_move_in_title is not None:
        plist_updates["MBCShowMoveInTitle"] = bool(show_move_in_title)

    ax_flags: list[str] = []
    if board_style is not None:
        ax_flags.extend(["--board-style", board_style])
    if piece_style is not None:
        ax_flags.extend(["--piece-style", piece_style])
    if apple_level is not None:
        ax_flags.extend(["--apple-level", str(apple_level)])
    if speak_moves is not None:
        ax_flags.extend(["--speak-moves", "true" if speak_moves else "false"])
    if speak_human_moves is not None:
        ax_flags.extend(["--speak-human-moves", "true" if speak_human_moves else "false"])
    if primary_voice is not None:
        ax_flags.extend(["--primary-voice", primary_voice])
    if alternate_voice is not None:
        ax_flags.extend(["--alternate-voice", alternate_voice])

    has_view_toggles = show_edge_notation is not None or show_game_log is not None
    if plist_updates and not doc and not ax_flags and not has_view_toggles:
        raise ValueError(
            "board_angle, board_spin, and show_move_in_title require a saved .game file and cannot be set on a fileless/Game Center window."
        )

    applied: list[str] = []
    warnings: list[str] = []
    settings_out: dict = {}

    if ax_flags:
        res = board_json("settings", "--mode", "set", *sel_flags, *ax_flags)
        applied.extend(res.get("applied") or [])
        warnings.extend(res.get("warnings") or [])
        settings_out.update(res.get("settings") or {})

    if has_view_toggles:
        rd = board_json("read-board", *sel_flags, "--include-log", "false", "--focus", "true")
        menus = rd.get("menus") or {}
        if show_edge_notation is not None:
            cur = bool((menus.get("edge_notation") or {}).get("checked"))
            if cur != bool(show_edge_notation):
                board_json("action", *sel_flags, "--name", "toggle_edge_notation")
            applied.append("show_edge_notation")
            settings_out["show_edge_notation"] = bool(show_edge_notation)
        if show_game_log is not None:
            cur = bool((rd.get("window") or {}).get("game_log_visible"))
            if cur != bool(show_game_log):
                board_json("action", *sel_flags, "--name", "toggle_game_log")
            applied.append("show_game_log")
            settings_out["show_game_log"] = bool(show_game_log)

    if plist_updates:
        if doc:
            doc_p = validate_path(doc, exts=(".game",), must_exist=True, write=True)
            _reload_document_with_updates(doc_p, updates=plist_updates)
            for field, key in (
                ("board_angle", "MBCBoardAngle"),
                ("board_spin", "MBCBoardSpin"),
                ("show_move_in_title", "MBCShowMoveInTitle"),
            ):
                if key in plist_updates:
                    applied.append(field)
                    settings_out[field] = plist_updates[key]
        else:
            skipped = [
                f
                for f, k in (
                    ("board_angle", "MBCBoardAngle"),
                    ("board_spin", "MBCBoardSpin"),
                    ("show_move_in_title", "MBCShowMoveInTitle"),
                )
                if k in plist_updates
            ]
            warnings.append(
                f"Skipped {', '.join(skipped)}: requires a saved .game file (unavailable on fileless/Game Center window)."
            )

    return {
        "mode": "set",
        "applied": applied,
        "settings": settings_out,
        "warnings": warnings,
    }


@mcp.tool()
def chess_game_info(
    action: Literal["get", "set"] = "get",
    window_index: int | None = None,
    window_title: str | None = None,
    document_path: str | None = None,
    white: str | None = None,
    black: str | None = None,
    event: str | None = None,
    city: str | None = None,
    country: str | None = None,
) -> dict:
    """Read or edit Chess.app Game Info metadata (White, Black, Event, City, Country) on an open window or a saved .game file."""
    if document_path and window_index is None and window_title is None:
        # Check if open in Chess.app; if not open, operate directly on the .game plist
        try:
            win, sel_flags = _resolve_window(document_path=document_path, require_unambiguous=True)
            is_open = True
        except Exception:
            is_open = False
        if not is_open:
            p = validate_path(document_path, exts=(".game",), must_exist=True, write=(action == "set"))
            if action == "set":
                updates = {
                    k: v
                    for k, v in (
                        ("White", white),
                        ("Black", black),
                        ("Event", event),
                        ("City", city),
                        ("Country", country),
                    )
                    if v is not None
                }
                data = update_game_plist(p, updates)
                return {
                    "mode": "set",
                    "source": "game_file",
                    "info": {
                        "white": data.get("White"),
                        "black": data.get("Black"),
                        "event": data.get("Event"),
                        "city": data.get("City"),
                        "country": data.get("Country"),
                    },
                    "applied": [k.lower() for k in updates],
                }
            info = read_game_file(p)
            return {
                "mode": "get",
                "source": "game_file",
                "info": {
                    "white": info["white"],
                    "black": info["black"],
                    "event": info["event"],
                    "city": info["city"],
                    "country": info["country"],
                },
            }
    else:
        win, sel_flags = _resolve_window(
            window_index=window_index,
            window_title=window_title,
            document_path=document_path,
            require_unambiguous=(action == "set"),
        )

    cmd = ["game-info", "--mode", action, *sel_flags]
    if action == "set":
        for flag, val in (
            ("--white", white),
            ("--black", black),
            ("--event", event),
            ("--city", city),
            ("--country", country),
        ):
            if val is not None:
                cmd.extend([flag, val])
    return board_json(*cmd)


@mcp.tool()
def chess_games(
    action: Literal["list", "read", "open", "export_pgn"] = "list",
    game_id: str | None = None,
    path: str | None = None,
    output_path: str | None = None,
    open_in_app: bool = False,
) -> dict:
    """List saved .game files in games/, read a .game document, open it in Chess.app, or export PGN."""
    GAMES.mkdir(mode=0o700, exist_ok=True)
    if action == "list":
        entries = []
        for p in sorted(GAMES.glob("*.game"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                info = read_game_file(p)
                m_id = re.fullmatch(r"ChessMCP-([0-9a-f]{12})\.game", p.name)
                entries.append(
                    {
                        "game_id": m_id.group(1) if m_id else None,
                        "path": str(p),
                        "variant": info["variant"],
                        "white": info["white"],
                        "black": info["black"],
                        "ply": info["ply"],
                        "result": info["result"],
                        "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime)),
                    }
                )
            except Exception as exc:
                entries.append({"path": str(p), "error": str(exc)})
        return {"games_dir": str(GAMES), "count": len(entries), "games": entries}

    target: Path
    if game_id:
        if not re.fullmatch("[0-9a-f]{12}", game_id):
            raise ValueError("game_id must be 12 lowercase hex characters")
        target = validate_path(GAMES / f"ChessMCP-{game_id}.game", exts=(".game",), must_exist=True)
    elif path:
        target = validate_path(path, exts=(".game",), must_exist=True)
    else:
        raise ValueError(f"action={action!r} requires 'game_id' or 'path'")

    if action == "open":
        launch(target)
        return {"opened": True, "path": str(target)}

    info = read_game_file(target)
    if action == "read":
        info.pop("board", None)
        info.pop("data", None)
        if open_in_app:
            launch(target)
            info["opened"] = True
        return info

    # action == "export_pgn"
    if output_path:
        dest = validate_path(output_path, exts=(".pgn",), must_exist=False, write=True)
    else:
        try:
            target.relative_to(GAMES.resolve())
            dest = target.with_suffix(".pgn")
        except ValueError:
            dest = GAMES / (target.stem + ".pgn")
        dest = validate_path(dest, exts=(".pgn",), must_exist=False, write=True)
    atomic(dest, info["pgn"].encode())
    return {"pgn_path": str(dest), "game_path": str(target), "pgn": info["pgn"]}


@atexit.register
def shutdown() -> None:
    if current and not current.done.is_set():
        current.cancel.set()
        current.thread.join(2)


if __name__ == "__main__":
    mcp.run(transport="stdio")
