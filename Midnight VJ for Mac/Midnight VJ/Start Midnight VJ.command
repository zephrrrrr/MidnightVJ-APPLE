#!/bin/bash
# Midnight VJ for Mac: double-click to start. Close this window to stop.
cd "$(dirname "$0")" || exit 1
printf '\033]0;Midnight VJ (close this window to stop)\007'
HOME_DIR="$HOME/Library/Application Support/MidnightVJ"
VENV="$HOME_DIR/syphon"
SYPHON_PACKAGES=("syphon-python==0.2.0" "numpy>=2,<3")

# Find Python: 3.10 or newer can do everything, 3.9 can do everything except Syphon.
works() { [ -x "$1" ] && "$1" -c "import sys; sys.exit(sys.version_info < (3, $2))" 2>/dev/null; }
find_python() {
  local p
  for p in /Library/Frameworks/Python.framework/Versions/3.1[0-9]/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    works "$p" "$1" && { echo "$p"; return 0; }
  done
  # Apple's own python3 only exists with the developer tools; running it without them just opens an installer
  if xcode-select -p >/dev/null 2>&1; then works /usr/bin/python3 "$1" && { echo /usr/bin/python3; return 0; }; fi
  return 1
}

if works "$VENV/bin/python3" 10; then
  PY="$VENV/bin/python3"
else
  PY="$(find_python 10)"
  if [ -n "$PY" ]; then
    echo
    echo "  Syphon sends the picture to other apps on this Mac, such as Resolume or MadMapper."
    echo "  Setting it up downloads the free syphon-python and numpy packages (once, needs internet)."
    printf "  Set up Syphon now? Type Y or N, then press Return: "
    read -r ANSWER
    case "$ANSWER" in
      [Yy]*)
        mkdir -p "$HOME_DIR"
        if "$PY" -m venv --clear "$VENV" && "$VENV/bin/python3" -m pip install --quiet --disable-pip-version-check --only-binary=:all: "${SYPHON_PACKAGES[@]}"; then
          PY="$VENV/bin/python3"
          echo "  Syphon is ready."
        else
          rm -rf "$VENV"
          echo "  Syphon could not be set up. Midnight VJ starts without it, and will offer again next time."
        fi ;;
    esac
  else
    PY="$(find_python 9)"
    [ -n "$PY" ] && echo "  Syphon needs Python 3.10 or newer (free, from python.org). Everything else works."
  fi
fi

if [ -z "$PY" ]; then
  echo
  echo "  Midnight VJ needs Python, which is free. Its download page is opening now."
  echo "  Install it, then double-click Start Midnight VJ again."
  echo
  open "https://www.python.org/downloads/macos/"
  exit 1
fi
exec "$PY" server.py
