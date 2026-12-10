#!/usr/bin/env sh
set -e
ZIP_URL="https://github.com/PRABHSIMAR69/void-player/archive/refs/heads/main.zip"
BIN_DIR="$HOME/.local/bin"

echo "Installing void-player..."
if command -v uv >/dev/null 2>&1; then
    uv tool install --force "void-player @ $ZIP_URL"
elif command -v pipx >/dev/null 2>&1; then
    pipx install --force "$ZIP_URL"
else
    VENV_DIR="$HOME/.local/share/void-player/venv"
    mkdir -p "$BIN_DIR"
    if command -v python3 >/dev/null 2>&1 && python3 -m venv "$VENV_DIR" 2>/dev/null; then
        "$VENV_DIR/bin/pip" install --upgrade --quiet "$ZIP_URL"
        ln -sf "$VENV_DIR/bin/void-player" "$BIN_DIR/void-player"
        ln -sf "$VENV_DIR/bin/void" "$BIN_DIR/void"
        ln -sf "$VENV_DIR/bin/void-live" "$BIN_DIR/void-live"
        ln -sf "$VENV_DIR/bin/void-widget" "$BIN_DIR/void-widget"
    else
        echo "python3-venv not available -> installing lightweight uv runtime..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
        PATH="$BIN_DIR:$HOME/.cargo/bin:$PATH"
        export PATH
        uv tool install --force --python 3.12 "void-player @ $ZIP_URL"
    fi
fi

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
        echo ""
        echo "Add $BIN_DIR to your PATH to run void commands anywhere:"
        case "${SHELL:-}" in
            *fish) echo "  fish_add_path $BIN_DIR" ;;
            *zsh)  echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc && source ~/.zshrc" ;;
            *)     echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc && source ~/.bashrc" ;;
        esac
        ;;
esac

if grep -qiE "microsoft|wsl" /proc/version 2>/dev/null; then
    echo "WSL2 detected -> setting up Windows audio & widget bridge..."
    "$BIN_DIR/void-player" --setup-wsl || void-player --setup-wsl || true
elif [ "$(uname -s)" = "Linux" ]; then
    if command -v ldconfig >/dev/null 2>&1 && ! ldconfig -p 2>/dev/null | grep -q libportaudio; then
        echo "Note: install libportaudio2 for local audio playback (e.g. sudo apt install libportaudio2)."
    fi
    if ! command -v playerctl >/dev/null 2>&1; then
        echo "Note: install playerctl for Spotify / MPRIS Live Sync (e.g. sudo apt install playerctl)."
    fi
fi

echo ""
echo "void-player is ready!"
echo "  void-widget   -> 60 FPS floating desktop widget + synced lyrics"
echo "  void-live     -> Terminal Live Sync (Spotify / Feishin / MPRIS)"
echo "  void-player   -> Local lossless FLAC / MP3 / WAV player"
