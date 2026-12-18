import asyncio
import io
import json
import plistlib
import sys
from pathlib import Path

import chess
import chess.pgn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "chess_doctor",
    "chess_start",
    "chess_status",
    "chess_stop",
    "chess_analyze",
    "chess_replay",
    "chess_windows",
    "chess_new_game",
    "chess_move",
    "chess_action",
    "chess_settings",
    "chess_game_info",
    "chess_games",
}


def _cleanup_paths(*paths):
    for p in paths:
        if not p:
            continue
        pp = Path(p)
        pp.unlink(missing_ok=True)
        pp.with_suffix(".pgn").unlink(missing_ok=True)
        pp.with_suffix(".meta.json").unlink(missing_ok=True)


async def main(full: bool, live: bool):
    param = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).resolve().with_name("server.py"))],
    )
    async with stdio_client(param) as streams, ClientSession(*streams) as client:
        await client.initialize()
        names = [t.name for t in (await client.list_tools()).tools]
        print("Tools:", names, flush=True)
        assert set(names) == EXPECTED_TOOLS, f"Unexpected tools: {names}"
        assert len(names) == 13

        async def call(name, **kw):
            response = await client.call_tool(name, kw)
            assert not response.isError, (name, response.content)
            return response.structuredContent or json.loads(response.content[0].text)

        # 1. Doctor
        doctor = await call("chess_doctor")
        print("Doctor:", doctor, flush=True)
        assert doctor["sjeng_available"]
        assert doctor["fairy_stockfish"]["available"], doctor
        assert set(doctor["variants"]) == {"normal", "crazyhouse", "suicide", "losers"}

        # 2. Validation & multi-variant analysis
        assert (await client.call_tool("chess_analyze", {"fen": "bad"})).isError
        assert (await client.call_tool("chess_analyze", {"variant": "crazyhouse", "engine": "stockfish"})).isError
        assert (await client.call_tool("chess_start", {"think_ms": 0})).isError

        fen = "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq - 0 2"
        mate = await call("chess_analyze", fen=fen, think_ms=150, multipv=2)
        assert mate["san"] == "Qh4#", mate
        assert "lines" in mate and len(mate["lines"]) >= 1

        ch = await call(
            "chess_analyze",
            variant="crazyhouse",
            fen="rnbqkbnr/ppp1pppp/8/3q4/8/8/PPPP1PPP/RNBQKBNR w KQkq - 0 3",
            holding="[P] []",
            think_ms=200,
        )
        assert ch["variant"] == "crazyhouse" and ch["uci"], ch

        su = await call(
            "chess_analyze",
            variant="suicide",
            fen="4k3/P7/8/8/8/8/8/4K3 w - - 0 1",
            think_ms=200,
        )
        assert su["variant"] == "suicide" and su["uci"], su

        lo = await call(
            "chess_analyze",
            variant="losers",
            fen="4k3/8/8/8/8/8/P3r3/4K3 w - - 0 1",
            think_ms=200,
        )
        assert lo["variant"] == "losers" and lo["uci"] == "e1e2", lo
        print("Multi-variant analysis passed (normal, crazyhouse, suicide, losers).", flush=True)

        # 3. Direct matches across all 4 variants + concurrency lock + stop
        for var in ("normal", "crazyhouse", "suicide", "losers"):
            test = await call(
                "chess_start",
                mode="direct",
                side="white",
                variant=var,
                think_ms=200,
                sjeng_ms=200,
                max_plies=2,
            )
            if var == "normal":
                assert (await client.call_tool("chess_start", {"mode": "direct"})).isError
            s = await call("chess_status", game_id=test["game_id"], wait_seconds=15)
            assert s["phase"] == "ply_limit" and s["ply"] == 2, (var, s)
            rep = await call("chess_replay", game_id=test["game_id"])
            assert rep["pgn"].strip()
            _cleanup_paths(s["game"])

        test_stop = await call(
            "chess_start", mode="direct", side="black", think_ms=500, sjeng_ms=200
        )
        stopped = await call("chess_stop", game_id=test_stop["game_id"])
        assert stopped["phase"] == "stopped", stopped
        _cleanup_paths(stopped["game"])
        print("All 4 variant direct matches, lock, stop, and replay passed.", flush=True)

        # 4. Assisted mode, resume, and path traversal rejection
        assert (
            await client.call_tool(
                "chess_start", {"mode": "assisted", "resume_id": "../invalid"}
            )
        ).isError
        live_assist = await call("chess_start", mode="assisted", think_ms=100)
        gid = live_assist["game_id"]
        state = await call("chess_status", game_id=gid, wait_seconds=6)
        assert state["pending"] and state["ply"] == 0, state
        await call("chess_stop", game_id=gid)
        original = Path(state["game"]).read_bytes()
        await call("chess_start", mode="assisted", resume_id=gid, think_ms=100)
        again = await call("chess_status", game_id=gid, wait_seconds=6)
        assert again["pending"] and Path(state["game"]).read_bytes() == original, again
        await call("chess_stop", game_id=gid)

        # 5. chess_games (list, read, export_pgn)
        listed = await call("chess_games", action="list")
        assert listed["count"] >= 1
        read_res = await call("chess_games", action="read", game_id=gid)
        assert read_res["variant"] == "normal"
        exp_res = await call("chess_games", action="export_pgn", game_id=gid)
        assert Path(exp_res["pgn_path"]).is_file()
        _cleanup_paths(state["game"])
        print("Assisted mode, resume, and chess_games passed.", flush=True)

        # 6. Read-only chess_windows check
        if doctor["window_permission"]:
            wins = await call("chess_windows", include_board=False)
            print("Open Chess.app windows:", wins["window_count"], flush=True)

        # 7. Controlled live Chess.app GUI smoke test on a dedicated temporary document
        if live and doctor["window_permission"]:
            print("Running controlled live Chess.app smoke test on isolated temp game...", flush=True)
            created = await call(
                "chess_new_game",
                variant="normal",
                players="human_vs_human",
                side="white",
                white_name="MCP Smoke White",
                black_name="MCP Smoke Black",
                event="MCP Smoke Test",
                show_game_log=True,
            )
            doc_path = created["game"]
            try:
                # Inspect the temp window
                w_info = await call("chess_windows", window_title=Path(doc_path).name, include_board=True, include_log=True)
                assert w_info["selected"]["fen_source"] in ("game_file", "game_log"), w_info

                # Play explicit move e2e4
                m1 = await call("chess_move", move="e2e4", document_path=doc_path)
                assert m1["moved"] == "e2e4" and m1["board_fen_after"] != m1["board_fen_before"], m1

                # Play AI move for Black
                m2 = await call("chess_move", engine_play=True, think_ms=300, document_path=doc_path)
                assert m2["moved"] and m2["analysis"]["uci"] == m2["moved"], m2

                # Analyze live window directly
                an = await call("chess_analyze", window_title=Path(doc_path).name, think_ms=200)
                assert an["uci"] and an["variant"] == "normal", an

                # Menu actions: show_last_move, toggle_edge_notation (twice), show_hint, takeback
                await call("chess_action", action="show_last_move", document_path=doc_path)
                await call("chess_action", action="toggle_edge_notation", document_path=doc_path)
                await call("chess_action", action="toggle_edge_notation", document_path=doc_path)
                await call("chess_action", action="takeback", document_path=doc_path)

                # Read settings & read/edit game info
                st_get = await call("chess_settings", action="get", document_path=doc_path)
                assert "board_style" in st_get["settings"], st_get
                gi_get = await call("chess_game_info", action="get", document_path=doc_path)
                assert gi_get["info"]["white"] == "MCP Smoke White", gi_get
                gi_set = await call("chess_game_info", action="set", document_path=doc_path, event="Updated Smoke Event")
                assert gi_set["info"]["event"] == "Updated Smoke Event", gi_set

                # Close ONLY our temp window
                await call("chess_action", action="close", document_path=doc_path)
                print("Live Chess.app smoke test PASSED cleanly!", flush=True)
            finally:
                try:
                    await call("chess_action", action="close", document_path=doc_path)
                except Exception:
                    pass
                _cleanup_paths(doc_path)

        if not full:
            return
        game = await call(
            "chess_start",
            mode="direct",
            side="black",
            think_ms=1000,
            sjeng_ms=750,
            max_plies=220,
        )
        gid = game["game_id"]
        while not game.get("done"):
            game = await call("chess_status", game_id=gid, wait_seconds=12)
            print(
                game["phase"],
                game["ply"],
                game.get("moves", [])[-4:],
                game.get("error"),
                flush=True,
            )
        assert game["phase"] == "finished", game
        replay = await call("chess_replay", game_id=gid)
        g = chess.pgn.read_game(io.StringIO(replay["pgn"]))
        data = plistlib.loads(Path(replay["game"]).read_bytes())
        assert not g.errors and g.end().board().fen() == game["fen"]
        assert data["Moves"].split() == game["moves"]
        assert data["Result"] == g.headers["Result"] == game["result"]
        print(g, game["reason"], game["game"], flush=True)


if __name__ == "__main__":
    asyncio.run(main("--full" in sys.argv, "--live" in sys.argv))
