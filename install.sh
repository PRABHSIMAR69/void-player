#!/usr/bin/env sh
set -e
ZIP_URL="https://github.com/PRABHSIMAR69/void-player/archive/refs/heads/main.zip"

echo "Installing void-player..."
if command -v uv >/dev/null 2>&1; then
    uv tool install --force "void-player @ $ZIP_URL"
elif command -v pipx >/dev/null 2>&1; then
    pipx install --force "$ZIP_URL"
else
    VENV_DIR="$HOME/.local/share/void-player/venv"
    BIN_DIR="$HOME/.local/bin"
    mkdir -p "$BIN_DIR"
    python3 -m venv "$VENV_DIR"
    "$VENV_DIR/bin/pip" install --upgrade --quiet "$ZIP_URL"
    ln -sf "$VENV_DIR/bin/void-player" "$BIN_DIR/void-player"
    ln -sf "$VENV_DIR/bin/void" "$BIN_DIR/void"
    ln -sf "$VENV_DIR/bin/void-live" "$BIN_DIR/void-live"
    ln -sf "$VENV_DIR/bin/void-widget" "$BIN_DIR/void-widget"
    case ":$PATH:" in
        *":$BIN_DIR:"*) ;;
        *) echo "Note: add $BIN_DIR to your PATH (export PATH=$BIN_DIR:\$PATH)" ;;
    esac
fi

if grep -qiE "microsoft|wsl" /proc/version 2>/dev/null; then
    echo "WSL2 detected -> setting up Windows audio bridge..."
    "$HOME/.local/bin/void-player" --setup-wsl || void-player --setup-wsl || true
fi

echo ""
echo "void-player installed! Run: void live   or   void-player"
