import json
import plistlib
import tempfile
import tomllib
import unittest
from pathlib import Path

import chess
import chess.pgn

import server
from configure import configure
from engine import ROOT, document, read_live


class LocalTests(unittest.TestCase):
    def test_examples(self):
        for side in ("White", "Black"):
            base = ROOT / "examples" / ("Stockfish-" + side)
            with base.with_suffix(".pgn").open() as f:
                game = chess.pgn.read_game(f)
            self.assertFalse(game.errors)
            board = game.end().board()
            self.assertTrue(board.is_checkmate())
            self.assertEqual(board.outcome().winner, side == "White")
            data = plistlib.loads(base.with_suffix(".game").read_bytes())
            self.assertEqual(data["Moves"].split(), [m.uci() for m in board.move_stack])
            self.assertEqual(data["Position"], board.fen(en_passant="fen"))
            self.assertEqual(data["Result"], game.headers["Result"])

    def test_save_and_reject_unrelated(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.game"
            b = chess.Board()
            for move in ["e2e4", "e7e6", "d2d4", "d7d5"]:
                b.push_uci(move)
            path.write_bytes(document(b, "white", True))
            self.assertEqual(read_live(path, "white")[0], b)
            with self.assertRaises(ValueError):
                read_live(path, "black")
            data = plistlib.loads(path.read_bytes())
            data["MatchID"] = "other"
            path.write_bytes(plistlib.dumps(data))
            with self.assertRaises(ValueError):
                read_live(path, "white")

    def test_coalesced_save(self):
        with tempfile.TemporaryDirectory() as d:
            match = server.Match("assisted", "white", 100, 1, 100, 4)
            match.path = Path(d) / "test.game"
            b = chess.Board()
            b.push_uci("e2e4")
            b.push_uci("e7e6")
            match.path.write_bytes(document(b, "white", True))
            self.assertEqual(
                match.wait_for_save(chess.Board(), chess.Move.from_uci("e2e4"))[0], b
            )
            with self.assertRaises(RuntimeError):
                match.wait_for_save(chess.Board(), chess.Move.from_uci("b1c3"))

    def test_install(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            c = base / ".codex/config.toml"
            a = base / ".gemini/config/mcp_config.json"
            for p in (c, a):
                p.parent.mkdir(parents=True)
            c.write_text('[mcp_servers.existing]\ncommand="keep"\n')
            a.write_text('{"mcpServers":{"existing":{"command":"keep"}}}')
            configure(base)
            configure(base)
            for data in (
                tomllib.loads(c.read_text())["mcp_servers"],
                json.loads(a.read_text())["mcpServers"],
            ):
                self.assertEqual(data["existing"]["command"], "keep")
                self.assertIn("chess_mac", data)
            self.assertEqual(len(list(base.rglob("*.backup-*"))), 2)

    def test_configure_updates_existing_skill(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            skill = base / ".agents/skills/chess-mac/SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("old skill version\n")
            configure(base)
            self.assertEqual(skill.read_text(), (ROOT / ".agents/skills/chess-mac/SKILL.md").read_text())
            self.assertEqual(len(list(skill.parent.glob("SKILL.md.backup-*"))), 1)


class VariantTests(unittest.TestCase):
    def test_losers_forced_capture_and_win_conditions(self):
        import variants

        # White has a pawn on a2 and is in check from a rook on e2, with capture Kxe2 and quiet moves.
        # Losers chess must force capture while respecting check.
        b = variants.make_board("losers", "4k3/8/8/8/8/8/P3r3/4K3 w - - 0 1")
        legal = [m.uci() for m in b.legal_moves]
        self.assertEqual(legal, ["e1e2"])

        # White has only King left -> White wins immediately (1-0)
        b_win = variants.make_board("losers", "4k2p/8/8/8/8/8/8/4K3 w - - 0 1")
        self.assertTrue(b_win.is_game_over())
        self.assertEqual(b_win.result(), "1-0")
        self.assertEqual(b_win.outcome().winner, chess.WHITE)

        # White is checkmated (with a pawn remaining) -> in Losers chess, the mated side wins (1-0)
        b_mate = variants.make_board("losers", "4k3/8/8/8/8/8/P4q2/6qK w - - 0 1")
        self.assertTrue(b_mate.is_game_over())
        self.assertEqual(b_mate.result(), "1-0")
        self.assertEqual(b_mate.outcome().winner, chess.WHITE)

    def test_suicide_king_promotion(self):
        import variants

        b = variants.make_board("suicide", "4k3/P7/8/8/8/8/8/4K3 w - - 0 1")
        move = variants.parse_move(b, "a7a8k")
        self.assertIn(move, b.legal_moves)
        b.push(move)
        self.assertEqual(b.piece_at(chess.A8), chess.Piece(chess.KING, chess.WHITE))

    def test_crazyhouse_holding_roundtrip(self):
        import variants

        b = variants.make_board("crazyhouse")
        for u in ("e2e4", "d7d5", "e4d5"):
            b.push(variants.parse_move(b, u))
        self.assertEqual(variants.format_holding(b), "[P] []")

        b2 = variants.make_board("crazyhouse", b.board_fen() + " w KQkq - 0 2", "[P] []")
        drop = variants.parse_move(b2, "p@e5")
        self.assertEqual(variants.move_to_uci(drop), "P@e5")
        self.assertIn(drop, b2.legal_moves)

    def test_reconstruct_board_game_log_and_fallback(self):
        import variants

        expected = chess.Board()
        for u in ("e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6", "b5a4", "g8f6", "e1g1"):
            expected.push_uci(u)
        squares = {
            chess.square_name(sq): (expected.piece_at(sq).symbol() if expected.piece_at(sq) else None)
            for sq in chess.SQUARES
        }
        log_moves = [
            "e2→e4",
            "e7→e5",
            "Ng1→f3",
            "Nb8→c6",
            "Bf1→b5",
            "a7→a6",
            "Bb5→a4",
            "Ng8→f6",
            "O-O",
        ]
        board, src, warnings = variants.reconstruct_board(squares, log_moves, "black", "normal")
        self.assertEqual(src, "game_log")
        self.assertEqual(warnings, [])
        self.assertEqual(board.fen(), expected.fen())
        self.assertEqual([m.uci() for m in board.move_stack], [m.uci() for m in expected.move_stack])

        # Spoken Apple Chess Game Log format (MBCMoveTableView AXStaticText entries)
        spoken_b = chess.Board()
        for u in ("e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6", "b5c6", "d7c6", "e1g1"):
            spoken_b.push_uci(u)
        spoken_sq = {
            chess.square_name(sq): (spoken_b.piece_at(sq).symbol() if spoken_b.piece_at(sq) else None)
            for sq in chess.SQUARES
        }
        spoken_log = [
            "Di chuyển 1:\n\npawn E 2 to E 4..\n\npawn E 7 to E 5..",
            "Di chuyển 2:\n\nknight G 1 to F 3..\n\nknight B 8 to C 6..",
            "Di chuyển 3:\n\nbishop F 1 to B 5..\n\npawn A 7 to A 6..",
            "Di chuyển 4:\n\nbishop B 5 takes C 6..\n\npawn D 7 takes C 6..",
            "Di chuyển 5:\n\ncastle king side..",
        ]
        board_sp, src_sp, warn_sp = variants.reconstruct_board(spoken_sq, spoken_log, "black", "normal")
        self.assertEqual(src_sp, "game_log")
        self.assertEqual(warn_sp, [])
        self.assertEqual(board_sp.fen(), spoken_b.fen())

        # Fallback when log is empty or mismatched
        board_fb, src_fb, warnings_fb = variants.reconstruct_board(squares, [], "black", "normal")
        self.assertEqual(src_fb, "board_squares_inferred")
        self.assertTrue(warnings_fb)
        self.assertEqual(variants.board_placement(board_fb), variants.board_placement(expected))
        self.assertEqual(board_fb.turn, chess.BLACK)


class EngineV2Tests(unittest.TestCase):
    def test_fairy_and_sjeng_all_four_variants(self):
        import engine
        import variants

        cases = [
            ("normal", None, None),
            ("crazyhouse", "rnbqkbnr/ppp1pppp/8/3q4/8/8/PPPP1PPP/RNBQKBNR w KQkq - 0 3", "[P] []"),
            ("suicide", "4k3/P7/8/8/8/8/8/4K3 w - - 0 1", None),
            ("losers", "4k3/8/8/8/8/8/P3r3/4K3 w - - 0 1", None),
        ]
        for variant, fen, holding in cases:
            b = variants.make_board(variant, fen=fen, holding=holding)
            res_sj = engine.analyze_position(b, variant=variant, think_ms=250, engine="sjeng")
            m_sj = variants.parse_move(b, res_sj["uci"])
            self.assertIn(m_sj, b.legal_moves, (variant, "sjeng", res_sj))

            if engine.find_fairy_stockfish() is not None:
                res_fs = engine.analyze_position(b, variant=variant, think_ms=250, engine="fairy")
                m_fs = variants.parse_move(b, res_fs["uci"])
                self.assertIn(m_fs, b.legal_moves, (variant, "fairy", res_fs))

    def test_stockfish_rejects_variants_and_auto_routing(self):
        import engine

        with self.assertRaises(ValueError):
            engine.resolve_engine("crazyhouse", "stockfish")
        self.assertEqual(engine.resolve_engine("normal", "auto"), "stockfish")
        if engine.find_fairy_stockfish() is not None:
            self.assertEqual(engine.resolve_engine("crazyhouse", "auto"), "fairy")
        orig = engine.find_fairy_stockfish
        try:
            engine.find_fairy_stockfish = lambda: None
            self.assertEqual(engine.resolve_engine("crazyhouse", "auto"), "sjeng")
        finally:
            engine.find_fairy_stockfish = orig

    def test_custom_fen_sidecar_roundtrip(self):
        import engine
        import variants

        with tempfile.TemporaryDirectory(dir=engine.GAMES) as d:
            path = Path(d) / "ChessMCP-abcdef123456.game"
            pgn_path = path.with_suffix(".pgn")
            start_fen = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
            b = variants.make_board("normal", fen=start_fen)
            engine.write_meta(path, "normal", start_fen, None)
            b.push_uci("c7c5")
            b.push_uci("g1f3")
            path.write_bytes(engine.document(b, "white", True, 5, variant="normal"))
            loaded, res = engine.read_live(path, "white", variant="normal")
            self.assertEqual(loaded.fen(), b.fen())
            self.assertEqual(res, "*")
            info = engine.read_game_file(path)
            self.assertEqual(info["start_fen"], start_fen)
            self.assertEqual(info["moves"], ["c7c5", "g1f3"])
            engine.export(b, "white", pgn_path, "*", variant="normal", start_fen=start_fen)
            pgn_text = pgn_path.read_text()
            self.assertIn('[SetUp "1"]', pgn_text)
            self.assertIn(f'[FEN "{start_fen}"]', pgn_text)

    def test_path_validation_security(self):
        import engine

        with tempfile.TemporaryDirectory() as d:
            real_game = Path(d) / "ok.game"
            real_game.write_text("x")
            link = Path(d) / "link.game"
            link.symlink_to(real_game)
            with self.assertRaises(ValueError):
                engine.validate_path(link, exts=(".game",), must_exist=True)
            with self.assertRaises(ValueError):
                engine.validate_path(Path(d) / "bad.txt", exts=(".game",), write=False)
            with self.assertRaises(ValueError):
                engine.validate_path("/etc/outside.game", exts=(".game",), write=True)


class ServerV2Tests(unittest.TestCase):
    def test_ambiguous_window_guard(self):
        from unittest.mock import patch

        two_wins = {
            "running": True,
            "windows": [
                {"index": 0, "title": "Game A", "document": "", "is_game_center": True},
                {"index": 1, "title": "Game B", "document": "", "is_game_center": False},
            ],
        }
        with patch.object(server, "board_json", return_value=two_wins):
            with self.assertRaises(ValueError) as ctx1:
                server.chess_move(move="e2e4")
            self.assertIn("Game A", str(ctx1.exception))
            self.assertIn("Game B", str(ctx1.exception))
            with self.assertRaises(ValueError) as ctx2:
                server.chess_action(action="resign")
            self.assertIn("Game A", str(ctx2.exception))

    def test_fileless_settings_warnings_and_error(self):
        from unittest.mock import patch

        one_gc = {
            "running": True,
            "windows": [
                {"index": 0, "title": "GC Match | A - B (White to Move)", "document": "", "is_game_center": True}
            ],
        }
        ax_reply = {
            "mode": "set",
            "settings": {"board_style": "Marble"},
            "applied": ["board_style"],
            "warnings": [],
            "available_voices": [],
        }

        def fake_board(*args):
            if args[0] == "windows":
                return one_gc
            if args[0] == "settings":
                return ax_reply
            raise AssertionError(f"Unexpected board call: {args}")

        with patch.object(server, "board_json", side_effect=fake_board):
            # Mixed AX + plist-only -> applies AX and returns warnings
            res = server.chess_settings(action="set", board_style="Marble", board_spin=0)
            self.assertIn("board_style", res["applied"])
            self.assertTrue(any("board_spin" in w for w in res["warnings"]))
            # Only plist-only on fileless window -> explicit error
            with self.assertRaises(ValueError):
                server.chess_settings(action="set", board_spin=0)

    def test_attached_game_center_sheet_pause_and_takeback_resync(self):
        from unittest.mock import patch

        b0 = chess.Board()
        b1 = chess.Board()
        b1.push_uci("e2e4")
        b2 = chess.Board()
        b2.push_uci("e2e4")
        b2.push_uci("e7e5")

        def make_read(b, sheet=None, turn_hint=None):
            sq = {chess.square_name(s): (b.piece_at(s).symbol() if b.piece_at(s) else None) for s in chess.SQUARES}
            moves_txt = [f"{m.uci()[:2]}→{m.uci()[2:]}" for m in b.move_stack]
            return {
                "window": {
                    "index": 0,
                    "title": "Match | Me - Friend",
                    "document": "",
                    "is_game_center": True,
                    "turn_hint": turn_hint or ("white" if b.turn else "black"),
                    "outcome_hint": None,
                    "has_sheet": sheet is not None,
                    "sheet": sheet,
                },
                "squares": sq,
                "board_fen": b.board_fen(),
                "occupied": sorted(k for k, v in sq.items() if v),
                "log_moves": moves_txt,
                "log_was_visible": True,
                "menus": {},
                "sheet": sheet,
            }

        draw_sheet = {"kind": "draw_offer", "texts": ["Your opponent offers a draw."], "buttons": [{"title": "Accept"}, {"title": "Refuse"}]}
        # Sequence: initial read (b0, White to move -> AI plays e2e4),
        # poll 1: draw sheet appears (pauses!),
        # poll 2: sheet dismissed, opponent replied e7e5 (b2),
        # poll 3 (while AI turn): takeback happened back to b0! (resyncs instead of aborting) -> AI plays again -> cap reached!
        reads = iter(
            [
                make_read(b0),
                make_read(b1, sheet=draw_sheet),
                make_read(b2),
                make_read(b0),
                make_read(b1),
            ]
        )
        phases_seen = []

        def fake_board(*args):
            if args[0] == "windows":
                return {"running": True, "windows": [make_read(b0)["window"]]}
            if args[0] == "read-board":
                try:
                    return next(reads)
                except StopIteration:
                    return make_read(b1)
            if args[0] == "move":
                return {"moved": "e2e4", "board_fen_after": b1.board_fen(), "window": make_read(b1)["window"]}
            raise AssertionError(f"Unexpected board call: {args}")

        fake_info = {"uci": "e2e4", "san": "e4", "depth": 10, "nodes": 100, "score_white": "+20", "line": "1. e4", "engine": "Mock", "variant": "normal"}

        with (
            patch.object(server, "board_json", side_effect=fake_board),
            patch.object(server, "analyze_position", return_value=fake_info),
        ):
            m = server.Match(
                "window",
                "white",
                100,
                5,
                100,
                1,
                variant="normal",
                window_index=0,
            )
            orig_update = m.update

            def track(**kw):
                if "phase" in kw:
                    phases_seen.append(kw["phase"])
                orig_update(**kw)

            m.update = track
            m.thread.start()
            m.done.wait(8)
            snap = m.snapshot()
            try:
                self.assertIn("waiting_for_dialog", phases_seen, snap)
                self.assertNotEqual(snap["phase"], "error", snap)
                self.assertTrue(Path(snap["pgn"]).is_file())
            finally:
                Path(snap["pgn"]).unlink(missing_ok=True)
                Path(snap["game"]).unlink(missing_ok=True)

    def test_direct_variant_matches(self):
        for var in ("crazyhouse", "suicide", "losers"):
            m = server.Match("direct", "white", 200, 5, 200, 2, variant=var)
            m.thread.start()
            m.done.wait(15)
            snap = m.snapshot()
            try:
                self.assertEqual(snap["phase"], "ply_limit", (var, snap))
                self.assertEqual(snap["ply"], 2, (var, snap))
                self.assertEqual(snap["variant"], var)
                pgn = Path(snap["pgn"]).read_text()
                self.assertIn("[Variant ", pgn)
            finally:
                Path(snap["pgn"]).unlink(missing_ok=True)
                Path(snap["game"]).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
