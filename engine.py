"""Multi-engine chess adapter (Stockfish 19, Fairy-Stockfish, Apple Sjeng) and Chess document codec."""

from __future__ import annotations

import json
import os
import plistlib
import re
import selectors
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import chess
import chess.engine
import chess.pgn

from variants import (
    VARIANTS,
    board_placement,
    format_holding,
    make_board,
    move_to_uci,
    normalize_variant,
    parse_move,
)

ROOT = Path(__file__).resolve().parent
RES = Path("/System/Applications/Chess.app/Contents/Resources")
SJENG = RES / "sjeng.ChessEngine"
FISH = ROOT / "stockfish"
THREADS = max(1, min(4, (os.cpu_count() or 4) - 1))
GAMES = ROOT / "games"

BOARD_STYLES: tuple[str, ...] = ("Wood", "Marble", "Metal", "Grass")
PIECE_STYLES: tuple[str, ...] = ("Wood", "Marble", "Metal", "Fur")

_FAIRY_VARIANT_MAP = {
    "normal": "chess",
    "crazyhouse": "crazyhouse",
    "suicide": "suicide",
    "losers": "losers",
}


def find_fairy_stockfish() -> Path | None:
    """Locate Fairy-Stockfish binary locally, in Homebrew, or on PATH."""
    candidates = [
        ROOT / "fairy-stockfish",
        Path("/opt/homebrew/bin/fairy-stockfish"),
        Path("/usr/local/bin/fairy-stockfish"),
    ]
    found = shutil.which("fairy-stockfish")
    if found:
        candidates.append(Path(found))
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def validate_path(
    path: str | Path,
    *,
    exts: tuple[str, ...] = (".game",),
    must_exist: bool = False,
    write: bool = False,
) -> Path:
    """Validate an external .game/.pgn path safely (no symlinks, size cap, $HOME writes)."""
    raw = Path(path).expanduser()
    if raw.is_symlink():
        raise ValueError(f"Refusing symlink path: {path}")
    if raw.suffix.lower() not in tuple(e.lower() for e in exts):
        raise ValueError(f"Unsupported file extension for {path!r}; expected {exts}")
    resolved = raw.resolve()
    if resolved.is_symlink():
        raise ValueError(f"Refusing symlink path: {path}")
    if write:
        home = Path.home().resolve()
        try:
            resolved.relative_to(home)
        except ValueError as exc:
            raise ValueError(f"Refusing write outside home directory: {resolved}") from exc
    if must_exist:
        if not resolved.is_file():
            raise FileNotFoundError(f"File not found: {resolved}")
        if resolved.stat().st_size > 1_000_000:
            raise ValueError(f"File exceeds 1 MiB limit: {resolved}")
    return resolved


def _configure_uci(engine: chess.engine.SimpleEngine, options: dict) -> None:
    allowed = {
        k: v
        for k, v in options.items()
        if k in engine.options and not engine.options[k].is_managed()
    }
    if allowed:
        engine.configure(allowed)


def stockfish() -> chess.engine.SimpleEngine:
    engine = chess.engine.SimpleEngine.popen_uci(str(FISH), timeout=12)
    try:
        _configure_uci(
            engine,
            {
                "Threads": THREADS,
                "Hash": 256,
                "Skill Level": 20,
                "UCI_LimitStrength": False,
            },
        )
        return engine
    except Exception:
        engine.close()
        raise


def fairy_stockfish(variant: str = "normal") -> chess.engine.SimpleEngine:
    v = normalize_variant(variant)
    binary = find_fairy_stockfish()
    if binary is None:
        raise FileNotFoundError(
            "Fairy-Stockfish not installed. Install with: brew install fairy-stockfish"
        )
    engine = chess.engine.SimpleEngine.popen_uci(str(binary), timeout=12)
    try:
        uci_var = _FAIRY_VARIANT_MAP[v]
        var_opt = engine.options.get("UCI_Variant")
        if var_opt and var_opt.var and uci_var not in var_opt.var:
            raise ValueError(f"Fairy-Stockfish does not support UCI_Variant={uci_var!r}")
        _configure_uci(
            engine,
            {
                "Threads": THREADS,
                "Hash": 256,
                "Skill Level": 20,
                "UCI_LimitStrength": False,
            },
        )
        return engine
    except Exception:
        engine.close()
        raise


def fairy_stockfish_info() -> dict:
    binary = find_fairy_stockfish()
    if binary is None:
        return {"available": False, "path": None, "name": None, "variants": []}
    try:
        with chess.engine.SimpleEngine.popen_uci(str(binary), timeout=8) as eng:
            name = eng.id.get("name", "Fairy-Stockfish")
            var_opt = eng.options.get("UCI_Variant")
            supported = [
                v
                for v, uci_v in _FAIRY_VARIANT_MAP.items()
                if var_opt and var_opt.var and uci_v in var_opt.var
            ]
            return {
                "available": True,
                "path": str(binary),
                "name": name,
                "variants": supported,
            }
    except Exception as exc:
        return {"available": False, "path": str(binary), "name": None, "error": str(exc), "variants": []}


def _format_variation(board: chess.Board, pv: list[chess.Move]) -> str:
    try:
        return board.variation_san(pv[:10])
    except Exception:
        return " ".join(move_to_uci(m) for m in pv[:10])


def best(
    engine: chess.engine.SimpleEngine,
    board: chess.Board,
    ms: int,
    multipv: int = 1,
) -> dict:
    if board.is_game_over():
        raise ValueError("Game over")
    limit = chess.engine.Limit(time=ms / 1000)
    raw = engine.analyse(board, limit, multipv=max(1, multipv))
    infos = raw if isinstance(raw, list) else [raw]
    parsed_lines = []
    for info in infos:
        pv = info.get("pv") or []
        if not pv:
            continue
        first = pv[0]
        if first not in board.legal_moves:
            continue
        score = info.get("score")
        parsed_lines.append(
            {
                "uci": move_to_uci(first),
                "san": board.san(first),
                "depth": info.get("depth"),
                "nodes": info.get("nodes"),
                "score_white": str(score.white()) if score else None,
                "line": _format_variation(board, pv),
            }
        )
    if not parsed_lines:
        raise RuntimeError("Missing or invalid engine reply")
    top = dict(parsed_lines[0])
    if multipv > 1:
        top["lines"] = parsed_lines
    return top


def _sjeng_fen(board: chess.Board) -> str:
    fen = board.fen(en_passant="fen")
    parts = fen.split()
    parts[0] = parts[0].split("[")[0]
    return " ".join(parts)


def _run_sjeng(
    board: chess.Board,
    limit_ms: int,
    stop: threading.Event | None,
    *,
    variant: str = "normal",
    start_fen: str | None = None,
    start_holding: str | None = None,
    post: bool = False,
) -> tuple[chess.Move, dict]:
    v = normalize_variant(variant)
    if board.is_game_over():
        raise ValueError("Game over")
    stop_ev = stop or threading.Event()
    with tempfile.TemporaryDirectory(prefix="apple-sjeng-") as d:
        for name in (
            "sjeng.rc",
            "nbook.db",
            "zbook.db",
            "bug.opn",
            "losers.opn",
            "suicide.opn",
        ):
            if (RES / name).is_file():
                shutil.copyfile(RES / name, Path(d) / name)
        with (
            subprocess.Popen(
                [str(SJENG), "sjeng (Chess Engine)"],
                cwd=d,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
            ) as proc,
            selectors.DefaultSelector() as sel,
        ):
            try:
                sel.register(proc.stdout, selectors.EVENT_READ)
                commands = ["xboard", "new"]
                if v != "normal":
                    commands.append(f"variant {v}")
                if post:
                    commands.append("post")
                commands.extend(["easy", "force"])
                fresh = make_board(v)
                use_setboard = start_fen is not None or (
                    not board.move_stack
                    and (
                        board_placement(board) != board_placement(fresh)
                        or board.turn != chess.WHITE
                        or (v == "crazyhouse" and format_holding(board) != "[] []")
                    )
                )
                if use_setboard:
                    if board.move_stack and start_fen is not None:
                        base_board = make_board(v, fen=start_fen, holding=start_holding)
                        commands.append("setboard " + _sjeng_fen(base_board))
                        if v == "crazyhouse":
                            commands.append("holding " + format_holding(base_board))
                        commands.extend(move_to_uci(m) for m in board.move_stack)
                    else:
                        commands.append("setboard " + _sjeng_fen(board))
                        if v == "crazyhouse":
                            commands.append("holding " + format_holding(board))
                else:
                    commands.extend(move_to_uci(m) for m in board.move_stack)
                commands.append("go")
                proc.stdin.write(("\n".join(commands) + "\n").encode())
                start = time.monotonic()
                sent = False
                buf = b""
                last_info: dict = {}
                while not stop_ev.is_set():
                    elapsed = time.monotonic() - start
                    if elapsed > limit_ms / 1000 + 6:
                        raise TimeoutError("Sjeng did not return a move")
                    if not sent and elapsed >= limit_ms / 1000:
                        proc.stdin.write(b"?\n")
                        sent = True
                    if not sel.select(0.03):
                        continue
                    block = os.read(proc.stdout.fileno(), 16384)
                    if not block:
                        raise RuntimeError("Sjeng exited before replying")
                    buf += block
                    while b"\n" in buf:
                        line_b, buf = buf.split(b"\n", 1)
                        line = line_b.decode(errors="replace").strip()
                        if post:
                            m_post = re.match(
                                r"^(\d+)\s+(-?\d+)\s+(\d+)\s+(\d+)\s+(.+)$", line
                            )
                            if m_post:
                                depth_i = int(m_post.group(1))
                                score_cp = int(m_post.group(2))
                                nodes_i = int(m_post.group(4))
                                pv_str = m_post.group(5).strip()
                                score_w = score_cp if board.turn == chess.WHITE else -score_cp
                                last_info = {
                                    "depth": depth_i,
                                    "nodes": nodes_i,
                                    "score_white": f"{score_w:+d}",
                                    "pv_text": pv_str,
                                }
                        if line.startswith("Illegal move"):
                            raise RuntimeError("Sjeng rejected history: " + line[:80])
                        if line.startswith("move "):
                            tok = line.split()[1]
                            move = parse_move(board, tok)
                            if move not in board.legal_moves:
                                raise RuntimeError(f"Illegal reply from Sjeng: {tok}")
                            return move, last_info
                        if re.match(r"^(1-0|0-1|1/2-1/2)\b", line):
                            raise RuntimeError(
                                "Sjeng ended game before moving: " + line[:120]
                            )
                raise InterruptedError()
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()


def sjeng(
    board: chess.Board,
    limit_ms: int,
    stop: threading.Event | None,
    variant: str = "normal",
    start_fen: str | None = None,
    start_holding: str | None = None,
) -> chess.Move:
    """Replay a validated game in force mode. '?' requests an immediate move."""
    move, _ = _run_sjeng(
        board,
        limit_ms,
        stop,
        variant=variant,
        start_fen=start_fen,
        start_holding=start_holding,
        post=False,
    )
    return move


def sjeng_analyze(
    board: chess.Board,
    limit_ms: int = 3000,
    variant: str = "normal",
    start_fen: str | None = None,
    start_holding: str | None = None,
) -> dict:
    move, info = _run_sjeng(
        board,
        limit_ms,
        None,
        variant=variant,
        start_fen=start_fen,
        start_holding=start_holding,
        post=True,
    )
    return {
        "uci": move_to_uci(move),
        "san": board.san(move),
        "depth": info.get("depth"),
        "nodes": info.get("nodes"),
        "score_white": info.get("score_white"),
        "line": info.get("pv_text") or board.san(move),
        "engine": "Apple Sjeng 11.2",
    }


def resolve_engine(variant: str = "normal", engine: str = "auto") -> str:
    v = normalize_variant(variant)
    eng = (engine or "auto").strip().lower()
    if eng not in ("auto", "stockfish", "fairy", "sjeng"):
        raise ValueError(
            f"Unsupported engine {engine!r}; expected 'auto', 'stockfish', 'fairy', or 'sjeng'"
        )
    if eng == "stockfish":
        if v != "normal":
            raise ValueError(
                f"Stockfish 19 only supports standard chess ('normal'), not {v!r}. Use 'auto', 'fairy', or 'sjeng'."
            )
        return "stockfish"
    if eng == "fairy":
        if find_fairy_stockfish() is None:
            raise FileNotFoundError(
                "Fairy-Stockfish not installed. Install with: brew install fairy-stockfish"
            )
        return "fairy"
    if eng == "sjeng":
        if not SJENG.is_file():
            raise FileNotFoundError("Apple Chess.app sjeng.ChessEngine is missing")
        return "sjeng"
    # auto routing
    if v == "normal":
        return "stockfish" if FISH.is_file() else ("fairy" if find_fairy_stockfish() else "sjeng")
    return "fairy" if find_fairy_stockfish() is not None else "sjeng"


def analyze_position(
    board: chess.Board,
    variant: str = "normal",
    think_ms: int = 3000,
    engine: str = "auto",
    multipv: int = 1,
    start_fen: str | None = None,
    start_holding: str | None = None,
) -> dict:
    v = normalize_variant(variant)
    if board.is_game_over():
        outcome = board.outcome()
        return {
            "variant": v,
            "result": board.result(),
            "reason": outcome.termination.name if outcome else "GAME_OVER",
        }
    chosen = resolve_engine(v, engine)
    if chosen == "stockfish":
        with stockfish() as eng:
            res = best(eng, board, think_ms, multipv=multipv)
            res["engine"] = eng.id.get("name", "Stockfish 19")
            res["variant"] = v
            return res
    if chosen == "fairy":
        with fairy_stockfish(v) as eng:
            res = best(eng, board, think_ms, multipv=multipv)
            res["engine"] = eng.id.get("name", "Fairy-Stockfish")
            res["variant"] = v
            return res
    res = sjeng_analyze(
        board,
        limit_ms=think_ms,
        variant=v,
        start_fen=start_fen,
        start_holding=start_holding,
    )
    res["variant"] = v
    return res


def atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        tmp = f.name
    os.replace(tmp, path)


def meta_path(game_path: Path) -> Path:
    return game_path.with_suffix(".meta.json")


def write_meta(
    game_path: Path,
    variant: str,
    start_fen: str | None,
    start_holding: str | None,
) -> None:
    mp = meta_path(game_path)
    if start_fen is None and not start_holding:
        mp.unlink(missing_ok=True)
        return
    payload = {
        "variant": normalize_variant(variant),
        "start_fen": start_fen,
        "start_holding": start_holding,
    }
    atomic(mp, (json.dumps(payload, indent=2) + "\n").encode())


def read_meta(game_path: Path) -> dict | None:
    mp = meta_path(game_path)
    if not mp.is_file() or mp.is_symlink():
        return None
    try:
        return json.loads(mp.read_text())
    except Exception:
        return None


def players(
    side: str,
    live: bool,
    *,
    players_mode: str | None = None,
    white_name: str | None = None,
    black_name: str | None = None,
    engine_label: str = "Stockfish 19",
) -> dict:
    if players_mode == "human_vs_human":
        names = [white_name or "White", black_name or "Black"]
        kinds = ["human", "human"]
    elif players_mode == "computer_vs_computer":
        names = [white_name or "Apple Sjeng (White)", black_name or "Apple Sjeng (Black)"]
        kinds = ["program", "program"]
    elif players_mode == "human_vs_computer":
        names = [white_name or "Human", black_name or "Apple Sjeng"]
        kinds = ["human", "program"]
    elif players_mode == "computer_vs_human":
        names = [white_name or "Apple Sjeng", black_name or "Human"]
        kinds = ["program", "human"]
    else:
        names = [white_name or engine_label, black_name or "Apple Sjeng"]
        kinds = ["human", "program" if live else "human"]
        if side == "black":
            names.reverse()
            kinds.reverse()
            if white_name:
                names[0] = white_name
            if black_name:
                names[1] = black_name
    return {
        "White": names[0],
        "Black": names[1],
        "WhiteType": kinds[0],
        "BlackType": kinds[1],
    }


def document(
    board: chess.Board,
    side: str = "white",
    live: bool = True,
    level: int = 5,
    *,
    variant: str = "normal",
    players_mode: str | None = None,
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
    speak_moves: bool = False,
    speak_human_moves: bool = False,
    default_voice: str | None = None,
    alternate_voice: str | None = None,
    show_move_in_title: bool | None = None,
    result: str | None = None,
    engine_label: str = "Stockfish 19",
) -> bytes:
    v = normalize_variant(variant)
    fresh = make_board(v)
    is_fresh_start = (
        live
        and not board.move_stack
        and board_placement(board) == board_placement(fresh)
        and board.turn == chess.WHITE
        and format_holding(board) == "[] []"
    )
    spin = board_spin if board_spin is not None else (180 if side == "white" else 0)
    payload: dict = dict(
        **players(
            side,
            live,
            players_mode=players_mode,
            white_name=white_name,
            black_name=black_name,
            engine_label=engine_label,
        ),
        Variant=v,
        Holding=format_holding(board),
        Moves="".join(move_to_uci(m) + "\n" for m in board.move_stack),
        # Empty position on fresh start lets Chess initialize standard castling rights itself.
        Position="" if is_fresh_start else _sjeng_fen(board),
        Result=result if result is not None else board.result(),
        MBCSpeakMoves=bool(speak_moves),
        MBCSpeakHumanMoves=bool(speak_human_moves),
        MBCSearchTime=int(level),
        MBCBoardSpin=spin,
        MBCBoardAngle=60 if board_angle is None else board_angle,
        MBCShowGameLog=bool(show_game_log),
    )
    if board_style:
        payload["MBCBoardStyle"] = board_style
    if piece_style:
        payload["MBCPieceStyle"] = piece_style
    if show_edge_notation is not None:
        payload["MBCShowEdgeNotation"] = bool(show_edge_notation)
    if default_voice:
        payload["MBCDefaultVoice"] = default_voice
    if alternate_voice:
        payload["MBCAlternateVoice"] = alternate_voice
    if show_move_in_title is not None:
        payload["MBCShowMoveInTitle"] = bool(show_move_in_title)
    if event:
        payload["Event"] = event
    if city:
        payload["City"] = city
    if country:
        payload["Country"] = country
    return plistlib.dumps(payload)


def read_live(
    path: Path,
    side: str,
    variant: str | None = None,
) -> tuple[chess.Board, str]:
    if path.is_symlink() or path.stat().st_size > 1_000_000:
        raise ValueError("Invalid game file")
    data = plistlib.loads(path.read_bytes())
    file_variant = normalize_variant(data.get("Variant", "normal"))
    expected_variant = normalize_variant(variant) if variant is not None else file_variant
    expected = players(side, True)
    if (
        data.get("MatchID")
        or file_variant != expected_variant
        or any(data.get(k) != expected[k] for k in ("WhiteType", "BlackType"))
    ):
        raise ValueError("Unexpected game type or players")
    meta = read_meta(path)
    start_fen = meta.get("start_fen") if meta else None
    start_holding = meta.get("start_holding") if meta else None
    board = make_board(file_variant, fen=start_fen, holding=start_holding)
    for tok in (data.get("Moves") or "").split():
        move = parse_move(board, tok)
        if move not in board.legal_moves:
            raise ValueError("Invalid move in Chess document")
        board.push(move)
    pos = (data.get("Position") or "").strip()
    if not board.move_stack and pos == "":
        return board, data.get("Result", "*")
    if pos and _sjeng_fen(board).split()[:2] != pos.split()[:2]:
        raise ValueError("Chess position disagrees with moves")
    return board, data.get("Result", "*")


def read_game_file(path: Path) -> dict:
    """Read any valid local .game plist file (including HvH, CvC, variants, custom FEN)."""
    valid = validate_path(path, exts=(".game",), must_exist=True, write=False)
    data = plistlib.loads(valid.read_bytes())
    v = normalize_variant(data.get("Variant", "normal"))
    meta = read_meta(valid)
    start_fen = meta.get("start_fen") if meta else None
    start_holding = meta.get("start_holding") if meta else None
    raw_moves = (data.get("Moves") or "").split()
    pos = (data.get("Position") or "").strip()
    holding = data.get("Holding") or "[] []"

    board = make_board(v, fen=start_fen, holding=start_holding)
    replayed_ok = True
    for tok in raw_moves:
        try:
            move = parse_move(board, tok)
            board.push(move)
        except ValueError:
            replayed_ok = False
            break
    if not replayed_ok or (pos and raw_moves and _sjeng_fen(board).split()[:2] != pos.split()[:2]):
        if pos:
            board = make_board(v, fen=pos, holding=holding if v == "crazyhouse" else None)
    elif not raw_moves and pos:
        board = make_board(v, fen=pos, holding=holding if v == "crazyhouse" else None)

    result = data.get("Result", "*")
    pgn_text = build_pgn(
        board,
        result=result,
        variant=v,
        white_name=data.get("White", "White"),
        black_name=data.get("Black", "Black"),
        event=data.get("Event", "Apple Chess"),
        site=", ".join(x for x in (data.get("City"), data.get("Country")) if x and x != "?") or "macOS",
        date=data.get("StartDate"),
        start_fen=start_fen,
    )
    return {
        "path": str(valid),
        "variant": v,
        "result": result,
        "white": data.get("White"),
        "black": data.get("Black"),
        "white_type": data.get("WhiteType"),
        "black_type": data.get("BlackType"),
        "event": data.get("Event"),
        "city": data.get("City"),
        "country": data.get("Country"),
        "start_date": data.get("StartDate"),
        "start_time": data.get("StartTime"),
        "match_id": data.get("MatchID"),
        "holding": format_holding(board) if v == "crazyhouse" else holding,
        "fen": board.fen(),
        "ply": board.ply(),
        "moves": [move_to_uci(m) for m in board.move_stack] if replayed_ok else raw_moves,
        "start_fen": start_fen,
        "start_holding": start_holding,
        "settings": {
            "board_style": data.get("MBCBoardStyle"),
            "piece_style": data.get("MBCPieceStyle"),
            "apple_level": data.get("MBCSearchTime"),
            "board_angle": data.get("MBCBoardAngle"),
            "board_spin": data.get("MBCBoardSpin"),
            "show_game_log": data.get("MBCShowGameLog"),
            "show_edge_notation": data.get("MBCShowEdgeNotation"),
            "speak_moves": data.get("MBCSpeakMoves"),
            "speak_human_moves": data.get("MBCSpeakHumanMoves"),
            "default_voice": data.get("MBCDefaultVoice"),
            "alternate_voice": data.get("MBCAlternateVoice"),
            "show_move_in_title": data.get("MBCShowMoveInTitle"),
        },
        "pgn": pgn_text,
        "board": board,
        "data": data,
    }


def update_game_plist(path: Path, updates: dict) -> dict:
    """Atomically update keys in a validated .game plist file under $HOME."""
    valid = validate_path(path, exts=(".game",), must_exist=True, write=True)
    data = plistlib.loads(valid.read_bytes())
    for k, val in updates.items():
        if val is not None:
            data[k] = val
    atomic(valid, plistlib.dumps(data))
    return data


def build_pgn(
    board: chess.Board,
    *,
    result: str = "*",
    variant: str = "normal",
    white_name: str = "White",
    black_name: str = "Black",
    event: str = "Stockfish vs Apple Chess",
    site: str = "macOS",
    date: str | None = None,
    start_fen: str | None = None,
) -> str:
    v = normalize_variant(variant)
    headers = {
        "Event": event,
        "Site": site,
        "Date": date or time.strftime("%Y.%m.%d"),
        "Round": "?",
        "White": white_name,
        "Black": black_name,
        "Result": result,
    }
    if v != "normal":
        variant_titles = {
            "crazyhouse": "Crazyhouse",
            "suicide": "Suicide",
            "losers": "Losers",
        }
        headers["Variant"] = variant_titles[v]
    if start_fen:
        headers["SetUp"] = "1"
        headers["FEN"] = start_fen

    if v == "losers":
        header_lines = [f'[{k} "{val}"]' for k, val in headers.items()]
        replay = make_board("losers", fen=start_fen)
        tokens: list[str] = []
        for m in board.move_stack:
            if replay.turn == chess.WHITE:
                tokens.append(f"{replay.fullmove_number}.")
            elif not tokens:
                tokens.append(f"{replay.fullmove_number}...")
            tokens.append(replay.san(m))
            replay.push(m)
        tokens.append(result)
        return "\n".join(header_lines) + "\n\n" + " ".join(tokens) + "\n"

    game = chess.pgn.Game.from_board(board)
    game.headers.update(headers)
    return str(game) + "\n"


def export(
    board: chess.Board,
    side: str,
    path: Path,
    result: str,
    *,
    variant: str = "normal",
    white_name: str | None = None,
    black_name: str | None = None,
    event: str | None = None,
    site: str | None = None,
    start_fen: str | None = None,
    engine_label: str = "Stockfish 19",
) -> None:
    names = players(
        side,
        False,
        white_name=white_name,
        black_name=black_name,
        engine_label=engine_label,
    )
    pgn = build_pgn(
        board,
        result=result,
        variant=variant,
        white_name=names["White"],
        black_name=names["Black"],
        event=event or f"{engine_label} vs Apple Chess",
        site=site or "macOS",
        start_fen=start_fen,
    )
    atomic(path, pgn.encode())
