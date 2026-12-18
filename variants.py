"""Multi-variant chess rules, Apple Chess Holding codec, and Game Log parser."""

from __future__ import annotations

import functools
import plistlib
import re
from pathlib import Path

import chess
import chess.variant

VARIANTS: tuple[str, ...] = ("normal", "crazyhouse", "suicide", "losers")
LOCTABLE_PATH = Path(
    "/System/Applications/Chess.app/Contents/Resources/Localizable.loctable"
)

_POCKET_ORDER = (chess.QUEEN, chess.BISHOP, chess.KNIGHT, chess.ROOK, chess.PAWN)
_UNICODE_PIECES = {
    "♔": "K",
    "♕": "Q",
    "♖": "R",
    "♗": "B",
    "♘": "N",
    "♙": "P",
    "♚": "K",
    "♛": "Q",
    "♜": "R",
    "♝": "B",
    "♞": "N",
    "♟": "P",
}


class LosersBoard(chess.Board):
    """FICS / Apple Chess / Sjeng Losers Chess rules.

    Standard check and castling rules apply. Captures are mandatory whenever any
    legal capture exists. A player wins immediately upon losing all non-king
    pieces, or when having zero legal moves (checkmate or stalemate).
    """

    aliases = ["Losers", "losers", "Losers Chess"]
    uci_variant = "losers"
    xboard_variant = "losers"

    def _standard_legal_moves(
        self,
        from_mask: chess.Bitmask = chess.BB_ALL,
        to_mask: chess.Bitmask = chess.BB_ALL,
    ):
        for move in self.generate_pseudo_legal_moves(from_mask, to_mask):
            if not self.is_into_check(move):
                yield move

    def generate_legal_moves(
        self,
        from_mask: chess.Bitmask = chess.BB_ALL,
        to_mask: chess.Bitmask = chess.BB_ALL,
    ):
        if self._only_king_left(chess.WHITE) or self._only_king_left(chess.BLACK):
            return
        standard = list(self._standard_legal_moves())
        captures = [m for m in standard if self.is_capture(m)]
        pool = captures if captures else standard
        for move in pool:
            if (chess.BB_SQUARES[move.from_square] & from_mask) and (
                chess.BB_SQUARES[move.to_square] & to_mask
            ):
                yield move

    def is_legal(self, move: chess.Move) -> bool:
        if self._only_king_left(chess.WHITE) or self._only_king_left(chess.BLACK):
            return False
        if not super().is_legal(move):
            return False
        if self.is_capture(move):
            return True
        return not any(self.is_capture(m) for m in self._standard_legal_moves())

    def _only_king_left(self, color: chess.Color) -> bool:
        side_occ = self.occupied_co[color]
        king_occ = self.kings & side_occ
        return bool(king_occ) and side_occ == king_occ

    def is_insufficient_material(self) -> bool:
        return False

    def is_variant_win(self) -> bool:
        return self._only_king_left(self.turn) and not self._only_king_left(
            not self.turn
        )

    def is_variant_loss(self) -> bool:
        return self._only_king_left(not self.turn) and not self._only_king_left(
            self.turn
        )

    def is_variant_draw(self) -> bool:
        return self._only_king_left(chess.WHITE) and self._only_king_left(chess.BLACK)

    def is_variant_end(self) -> bool:
        return self._only_king_left(chess.WHITE) or self._only_king_left(chess.BLACK)

    def outcome(self, *, claim_draw: bool = False) -> chess.Outcome | None:
        if self.is_variant_draw():
            return chess.Outcome(chess.Termination.VARIANT_DRAW, None)
        if self.is_variant_win():
            return chess.Outcome(chess.Termination.VARIANT_WIN, self.turn)
        if self.is_variant_loss():
            return chess.Outcome(chess.Termination.VARIANT_LOSS, not self.turn)
        if not any(self.generate_legal_moves()):
            return chess.Outcome(chess.Termination.VARIANT_WIN, self.turn)
        if self.is_seventyfive_moves():
            return chess.Outcome(chess.Termination.SEVENTYFIVE_MOVES, None)
        if self.is_fivefold_repetition():
            return chess.Outcome(chess.Termination.FIVEFOLD_REPETITION, None)
        if claim_draw:
            if self.can_claim_fifty_moves():
                return chess.Outcome(chess.Termination.FIFTY_MOVES, None)
            if self.can_claim_threefold_repetition():
                return chess.Outcome(chess.Termination.THREEFOLD_REPETITION, None)
        return None


def normalize_variant(variant: str | None) -> str:
    if variant is None:
        return "normal"
    v = variant.strip().lower()
    aliases = {
        "normal": "normal",
        "standard": "normal",
        "regular": "normal",
        "chess": "normal",
        "thường": "normal",
        "crazyhouse": "crazyhouse",
        "cờ vua crazyhouse": "crazyhouse",
        "suicide": "suicide",
        "giveaway": "suicide",
        "antichess": "suicide",
        "tự sát": "suicide",
        "losers": "losers",
        "người thua": "losers",
    }
    if v not in aliases:
        raise ValueError(f"Unsupported variant: {variant!r}. Expected one of {VARIANTS}")
    return aliases[v]


def make_board(
    variant: str = "normal",
    fen: str | None = None,
    holding: str | None = None,
) -> chess.Board:
    v = normalize_variant(variant)
    cls_map = {
        "normal": chess.Board,
        "crazyhouse": chess.variant.CrazyhouseBoard,
        "suicide": chess.variant.SuicideBoard,
        "losers": LosersBoard,
    }
    cls = cls_map[v]
    if fen:
        board = cls(fen)
    else:
        board = cls()
    if holding and v == "crazyhouse":
        apply_holding(board, holding)
    return board


def format_holding(board: chess.Board) -> str:
    """Format pockets in Apple Chess / Sjeng '[WHITE] [BLACK]' uppercase format."""
    if not isinstance(board, chess.variant.CrazyhouseBoard):
        return "[] []"
    parts = []
    for color in (chess.WHITE, chess.BLACK):
        pocket = board.pockets[color]
        chars = []
        for pt in _POCKET_ORDER:
            count = pocket.count(pt)
            if count:
                chars.append(chess.piece_symbol(pt).upper() * count)
        parts.append("[" + "".join(chars) + "]")
    return " ".join(parts)


def apply_holding(board: chess.Board, holding: str | None) -> chess.Board:
    """Apply Apple '[WHITE] [BLACK]' or single-bracket FEN '[Qp]' pocket string."""
    if not holding or not isinstance(board, chess.variant.CrazyhouseBoard):
        return board
    text = holding.strip()
    if not text:
        return board
    brackets = re.findall(r"\[([^\]]*)\]", text)
    if len(brackets) == 2:
        board.pockets[chess.WHITE].reset()
        board.pockets[chess.BLACK].reset()
        for color, content in zip((chess.WHITE, chess.BLACK), brackets):
            for ch in content.strip():
                if ch in ("-", " "):
                    continue
                pt = chess.PIECE_SYMBOLS.index(ch.lower()) if ch.lower() in chess.PIECE_SYMBOLS else 0
                if pt in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN):
                    board.pockets[color].add(pt)
        return board
    if len(brackets) == 1:
        board.pockets[chess.WHITE].reset()
        board.pockets[chess.BLACK].reset()
        for ch in brackets[0].strip():
            if ch in ("-", " "):
                continue
            color = chess.WHITE if ch.isupper() else chess.BLACK
            pt = chess.PIECE_SYMBOLS.index(ch.lower()) if ch.lower() in chess.PIECE_SYMBOLS else 0
            if pt in (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN):
                board.pockets[color].add(pt)
        return board
    raise ValueError(f"Invalid holding string: {holding!r}")


def move_to_uci(move: chess.Move) -> str:
    """Canonical UCI matching Apple Chess & Sjeng (uppercase drop piece like P@e4)."""
    uci = move.uci()
    if "@" in uci:
        return uci[0].upper() + uci[1:].lower()
    return uci.lower()


def board_placement(board: chess.Board) -> str:
    """Return FEN piece-placement field (field 1 only, without pockets)."""
    return board.board_fen().split("[")[0]


def board_from_squares(
    squares: dict[str, str | None],
    turn: bool = chess.WHITE,
    variant: str = "normal",
    holding: str | None = None,
) -> chess.Board:
    """Build a board directly from a 64-square map {'a1': 'R', ..., 'e4': None}."""
    v = normalize_variant(variant)
    ranks = []
    for rank in range(7, -1, -1):
        row = []
        empty = 0
        for file_idx in range(8):
            name = chess.FILE_NAMES[file_idx] + chess.RANK_NAMES[rank]
            sym = squares.get(name)
            if sym:
                if empty:
                    row.append(str(empty))
                    empty = 0
                row.append(sym)
            else:
                empty += 1
        if empty:
            row.append(str(empty))
        ranks.append("".join(row))
    placement = "/".join(ranks)
    castling = ""
    if v != "suicide":
        if squares.get("e1") == "K":
            if squares.get("h1") == "R":
                castling += "K"
            if squares.get("a1") == "R":
                castling += "Q"
        if squares.get("e8") == "k":
            if squares.get("h8") == "r":
                castling += "k"
            if squares.get("a8") == "r":
                castling += "q"
    castling = castling or "-"
    turn_ch = "w" if turn else "b"
    fen = f"{placement} {turn_ch} {castling} - 0 1"
    return make_board(v, fen=fen, holding=holding)


@functools.lru_cache(maxsize=1)
def _localized_piece_letter_map() -> dict[str, str]:
    """Map localized single-letter piece prefixes from Chess.app Localizable.loctable to K/Q/R/B/N/P."""
    mapping: dict[str, str] = {}
    key_to_eng = {
        "king_letter": "K",
        "queen_letter": "Q",
        "rook_letter": "R",
        "bishop_letter": "B",
        "knight_letter": "N",
        "pawn_letter": "P",
    }
    if LOCTABLE_PATH.is_file():
        try:
            data = plistlib.loads(LOCTABLE_PATH.read_bytes())
            for loc_dict in data.values():
                if not isinstance(loc_dict, dict):
                    continue
                for k, eng in key_to_eng.items():
                    val = loc_dict.get(k)
                    if isinstance(val, str) and len(val.strip()) == 1:
                        ch = val.strip().upper()
                        # Do not overwrite standard English piece letters if another locale collides
                        if ch not in ("K", "Q", "R", "B", "N", "P") and ch not in mapping:
                            mapping[ch] = eng
        except Exception:
            pass
    return mapping


def _clean_move_token(text: str) -> str:
    s = text.strip()
    for sym, eng in _UNICODE_PIECES.items():
        s = s.replace(sym, eng)
    s = s.replace("≠", "#").replace("−", "-").replace("–", "-").replace("—", "-")
    s = re.sub(r"[+#!?]+$", "", s).strip()
    return s


def _extract_spoken_submoves(raw_entries: list[str]) -> list[str]:
    """Expand Apple Chess MBCMoveTableView AX entries into individual move tokens.

    Each AXStaticText child of MBCMoveTableView typically looks like:
      'Move 1:\n\npawn E 2 to E 4..\n\npawn E 7 to E 5..'
    or Vietnamese:
      'Di chuyển 1:\n\npawn E 2 to E 4..\n\npawn E 7 to E 5..'
    """
    out: list[str] = []
    for entry in raw_entries:
        text = entry.replace("\r", "\n").strip()
        if not text:
            continue
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        for ln in lines:
            # Drop move-number header lines like "Move 1:" or "Di chuyển 1:"
            if re.fullmatch(r"(?:move|di chuyển|nước đi)?\s*\d+\s*[:.]?", ln, flags=re.I):
                continue
            # Also handle "1. e2→e4 e7→e5" single-line rows
            ln = re.sub(r"^\d+\.\s*", "", ln).strip()
            ln = re.sub(r"\.\.+$", "", ln).strip()
            if not ln:
                continue
            out.append(ln)
    return out


def _parse_spoken_move(board: chess.Board, text: str) -> chess.Move | None:
    """Parse spoken move phrasing from Apple Chess MBCMoveTableView / Spoken.loctable."""
    low = re.sub(r"\[\[[^\]]*\]\]", " ", text).lower()
    low = re.sub(r"[.!?,]+", " ", low)
    low = re.sub(r"\s+", " ", low).strip()
    if not low:
        return None

    # Castling
    if "king side" in low or "kingside" in low or "cánh vua" in low:
        m = board.parse_san("O-O")
        return m if m in board.legal_moves else None
    if "queen side" in low or "queenside" in low or "cánh hậu" in low:
        m = board.parse_san("O-O-O")
        return m if m in board.legal_moves else None

    piece_words = {
        "queen": "q",
        "hậu": "q",
        "rook": "r",
        "xe": "r",
        "bishop": "b",
        "tượng": "b",
        "knight": "n",
        "mã": "n",
        "king": "k",
        "vua": "k",
        "pawn": "p",
        "tốt": "p",
    }

    # Find square tokens like "e 2", "e2", "f 3"
    squares = [
        (m.group(1) + m.group(2)).lower()
        for m in re.finditer(r"(?<![a-z])([a-h])\s*([1-8])(?![0-9a-z])", low)
    ]

    # Crazyhouse drop: "drop knight at c 7" or "thả mã tại c 7"
    if len(squares) == 1 and ("drop" in low or "at " in low or "@" in low or "thả" in low):
        for word, sym in piece_words.items():
            if word != "king" and re.search(rf"\b{re.escape(word)}\b", low):
                try:
                    m = board.parse_uci(sym.upper() + "@" + squares[0])
                    if m in board.legal_moves:
                        return m
                except ValueError:
                    pass

    # Coordinate move from spoken phrase: "<piece> e 2 to/takes/tới/đi e 4 [promote to queen]"
    if len(squares) >= 2:
        promo = ""
        m_promo = re.search(r"(?:promote to|phong cấp(?: cho)?)\s+([^\s]+)", low)
        if m_promo:
            promo = piece_words.get(m_promo.group(1), "")
        uci = squares[0] + squares[1] + promo
        try:
            m = board.parse_uci(uci)
            if m in board.legal_moves:
                return m
        except ValueError:
            pass
        # If promotion occurred without explicit suffix parsed, check if single promo matches
        if not promo:
            for p_ch in ("q", "r", "b", "n", "k"):
                try:
                    m = board.parse_uci(squares[0] + squares[1] + p_ch)
                    if m in board.legal_moves:
                        return m
                except ValueError:
                    pass
    return None


def parse_move(board: chess.Board, text: str) -> chess.Move:
    """Parse UCI, Crazyhouse drop, Apple Game Log spoken/coordinate notation, or SAN."""
    raw = text.strip()
    if not raw:
        raise ValueError("Empty move")
    cleaned = _clean_move_token(raw)

    # 1. Crazyhouse drop (e.g. P@e4, p@e4, N@c6, "P @ e4", "drop @e4")
    m_drop = re.fullmatch(r"([pnbrqPNBRQ])\s*@\s*([a-h][1-8])", cleaned)
    if m_drop:
        uci = m_drop.group(1).upper() + "@" + m_drop.group(2).lower()
        move = board.parse_uci(uci)
        if move not in board.legal_moves:
            raise ValueError(f"Illegal drop move: {raw}")
        return move

    # 2. Direct UCI (e2e4, e7e8q, e7e8k)
    m_uci = re.fullmatch(r"([a-h][1-8])([a-h][1-8])([qrbnkQRBNK]?)", cleaned)
    if m_uci:
        uci = (m_uci.group(1) + m_uci.group(2) + m_uci.group(3)).lower()
        move = board.parse_uci(uci)
        if move not in board.legal_moves:
            raise ValueError(f"Illegal move: {raw}")
        return move

    # 3. Castling (O-O, 0-0, O-O-O, 0-0-0)
    castle = cleaned.upper().replace("0", "O").replace(" ", "")
    if castle in ("O-O", "O-O-O"):
        move = board.parse_san(castle)
        if move not in board.legal_moves:
            raise ValueError(f"Illegal castling move: {raw}")
        return move

    # 4. Apple Chess Game Log coordinate form: "[Piece]e2→e4[=Q]" or "[Piece]g1×f3"
    m_coord = re.fullmatch(
        r"([^\s\da-h]?)\s*([a-h][1-8])\s*(?:→|->|-|x|×)\s*([a-h][1-8])\s*(?:=\s*([A-Za-z]))?",
        cleaned,
    )
    if m_coord:
        promo = m_coord.group(4) or ""
        if promo:
            promo = _localized_piece_letter_map().get(promo.upper(), promo.upper()).lower()
        uci = (m_coord.group(2) + m_coord.group(3) + promo).lower()
        move = board.parse_uci(uci)
        if move not in board.legal_moves:
            raise ValueError(f"Illegal log move: {raw}")
        return move

    # 5. Spoken Apple Chess Game Log format ("pawn E 2 to E 4..", "castle king side", etc.)
    spoken = _parse_spoken_move(board, raw)
    if spoken is not None:
        return spoken

    # 6. Standard SAN (with optional localized leading/promotion piece letter)
    try:
        move = board.parse_san(cleaned)
        if move in board.legal_moves:
            return move
    except ValueError:
        pass

    loc_map = _localized_piece_letter_map()
    if cleaned and cleaned[0].upper() in loc_map:
        mapped = loc_map[cleaned[0].upper()] + cleaned[1:]
        if "=" in mapped:
            left, right = mapped.split("=", 1)
            if right:
                right = loc_map.get(right[0].upper(), right[0].upper()) + right[1:]
            mapped = left + "=" + right
        move = board.parse_san(mapped)
        if move in board.legal_moves:
            return move

    raise ValueError(f"Cannot parse legal move {raw!r} for current position")


def reconstruct_board(
    squares: dict[str, str | None],
    log_moves: list[str],
    turn_hint: str | None,
    variant: str = "normal",
    holding: str | None = None,
) -> tuple[chess.Board, str, list[str]]:
    """Reconstruct board from Apple Chess Game Log + 64 AX squares.

    Returns (board, fen_source, warnings) where fen_source is 'game_log' if the
    full move list replayed cleanly and matched all 64 squares, or
    'board_squares_inferred' when reconstructed directly from the 64 squares.
    """
    v = normalize_variant(variant)
    expected_turn = chess.BLACK if turn_hint == "black" else chess.WHITE
    inferred = board_from_squares(squares, turn=expected_turn, variant=v, holding=holding)
    target_placement = board_placement(inferred)

    expanded = _extract_spoken_submoves(log_moves)

    # Check if board is simply the initial position with 0 moves
    fresh = make_board(v)
    if not expanded and board_placement(fresh) == target_placement and expected_turn == chess.WHITE:
        return fresh, "game_log", []

    warnings: list[str] = []
    if expanded:
        replayed = make_board(v)
        ok = True
        for idx, tok in enumerate(expanded):
            if not tok or re.fullmatch(r"\d+\.?", tok) or tok in ("1-0", "0-1", "1/2-1/2", "*"):
                continue
            try:
                move = parse_move(replayed, tok)
                replayed.push(move)
            except ValueError as exc:
                warnings.append(f"Game Log replay failed at entry {idx + 1} ({tok!r}): {exc}")
                ok = False
                break
        if ok:
            if board_placement(replayed) == target_placement:
                if turn_hint in ("white", "black") and (
                    (replayed.turn == chess.WHITE and turn_hint != "white")
                    or (replayed.turn == chess.BLACK and turn_hint != "black")
                ):
                    warnings.append(
                        f"Game Log turn ({'white' if replayed.turn else 'black'}) differed from title turn hint ({turn_hint}); using board squares."
                    )
                else:
                    return replayed, "game_log", []
            else:
                warnings.append(
                    "Game Log final placement did not match 64 AX squares; falling back to inferred board."
                )
    else:
        warnings.append(
            "No Game Log moves available; castling rights, en passant, repetition, and pockets are inferred from 64 squares."
        )

    return inferred, "board_squares_inferred", warnings
