"""Interactive local launcher that uses the very same match implementation."""

from server import chess_doctor, chess_replay, chess_start, chess_status, chess_stop


def main():
    mode = "window" if chess_doctor()["window_permission"] else "direct"
    if mode == "direct":
        print("Chạy Sjeng đi kèm Chess.app. Tệp ván cờ sẽ mở sau trận đấu.")
    else:
        print("Chơi trong cửa sổ Chess.app. Hãy để ứng dụng tự đi quân.")
    print("Stockfish 19 cầm Trắng. Nhấn Control-C để dừng.")
    game = chess_start(mode=mode)
    gid = game["game_id"]
    print(game["pgn"])
    count = 0
    try:
        while not game["done"]:
            game = chess_status(gid, 1)
            if game["ply"] != count:
                print(" ".join(game["moves"][count:]), flush=True)
                count = game["ply"]
    except KeyboardInterrupt:
        chess_stop(gid)
        return
    if game.get("error"):
        raise SystemExit(game["error"])
    print(game["result"], game["phase"])
    if mode == "direct":
        print(game["game"])
        chess_replay(gid, True)


if __name__ == "__main__":
    main()
