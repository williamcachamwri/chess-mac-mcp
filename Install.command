#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
umask 077
python=""
for candidate in python3 python3.13 python3.12 python3.11; do
    if "$candidate" -c 'import sys; assert sys.version_info >= (3,11)' 2>/dev/null; then
        python="$candidate"
        break
    fi
done
if [[ -z "$python" ]]; then
    echo "Cần Python 3.11 trở lên. Đã thử nghiệm với Python 3.13."
    exit 1
fi
if [[ ! -x .venv/bin/python ]] || ! .venv/bin/python -c 'import mcp, chess, tomllib' 2>/dev/null; then
    "$python" -m venv .venv
    .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
fi
if [[ ! -x stockfish ]]; then
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    echo "Đang tải Stockfish 19 cho macOS từ bản phát hành chính thức…"
    curl --fail --location --show-error --retry 2 --proto '=https' --proto-redir '=https' \
       'https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-macos-universal.tar.gz' -o "$tmp/sf.tar.gz"
    echo "a1f0e3bcc5a6927a11fe6fc8e54a779754645f3c2bae2cf13420fd1957adaa77  $tmp/sf.tar.gz" | shasum -a 256 -c -
    tar -xzf "$tmp/sf.tar.gz" -C "$tmp" stockfish/stockfish-macos-universal
    install -m 755 "$tmp/stockfish/stockfish-macos-universal" stockfish
fi
echo '8eed61129d1493c5d1f2fd9323f0c54c47ac49319911fbde18c6b9c87e8b13c5  stockfish' | shasum -a 256 -c -
if [[ ! -x fairy-stockfish ]] && ! command -v fairy-stockfish >/dev/null 2>&1; then
    if command -v brew >/dev/null 2>&1; then
        echo "Đang cài đặt Fairy-Stockfish qua Homebrew cho các biến thể Crazyhouse/Suicide/Losers…"
        brew install fairy-stockfish || echo "Cảnh báo: Không cài được Fairy-Stockfish; các biến thể sẽ dùng Sjeng đi kèm Chess.app."
    else
        echo "Chưa có Homebrew/Fairy-Stockfish; các biến thể sẽ tự dùng Sjeng đi kèm Chess.app."
    fi
fi
if [[ ! -x Board || Board.swift -nt Board ]]; then
    if xcode-select -p >/dev/null 2>&1 && swiftc -O Board.swift -o Board; then
        echo "Đã biên dịch trình điều khiển bàn cờ (Board)."
    else
        echo "Chưa có Swift compiler. Có thể dùng direct và assisted."
    fi
fi
.venv/bin/python -c 'from server import chess_doctor; print(chess_doctor())'
.venv/bin/python configure.py --project
if [[ "${1:-}" != "--project" ]]; then
    .venv/bin/python configure.py --user
fi
echo 'Đã cài Chess MCP v2 (full Apple Chess.app). Mở lại Codex và Antigravity rồi gọi $chess-mac hoặc /chess-mac.'
