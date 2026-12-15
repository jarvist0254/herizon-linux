#!/usr/bin/env bash
# Install `li` system-wide in WSL Ubuntu.
#
# Run once:   sudo bash /mnt/e/python_gpu/local_ai_farm/scripts/install_li.sh
#
# System-wide means /usr/local/bin, which is on PATH for every user and every
# shell -- including non-login shells, `wsl.exe -- li`, cron, and anything the
# Windows shortcut launches. ~/.local/bin only works once .bashrc has been
# sourced, which is why a desktop shortcut that runs `bash -c li` can fail while
# the same command works in a terminal.
set -euo pipefail
FARM="/mnt/e/python_gpu/local_ai_farm"
DEST="/usr/local/bin/li"

if [ "$(id -u)" -ne 0 ]; then
  echo "install_li: needs root for $DEST — re-run with sudo" >&2
  exit 1
fi
[ -d "$FARM" ] || { echo "install_li: $FARM not found" >&2; exit 1; }
UI_PYTHON="$FARM/.venv-ui/bin/python"
if [ ! -x "$UI_PYTHON" ]; then
  python3 -m venv --system-site-packages "$FARM/.venv-ui"
fi
if ! "$UI_PYTHON" -c 'import httpx, textual; assert textual.__version__ == "0.89.1"; assert httpx.__version__ == "0.28.1"' 2>/dev/null; then
  "$UI_PYTHON" -m pip install --disable-pip-version-check -r "$FARM/requirements-ui.txt"
fi
"$UI_PYTHON" -c 'import httpx, textual; assert textual.__version__ == "0.89.1"; assert httpx.__version__ == "0.28.1"' || {
  echo "install_li: pinned UI dependencies could not be verified" >&2
  exit 1
}

cat > "$DEST" <<'LAUNCHER'
#!/usr/bin/env bash
# local_intelligence — everything here runs on this machine's GPU. No cloud.
#
#   li                full-screen prompt-first local chat
#   li up | on        load the model, keep it warm
#   li down | off     evict models, hand the VRAM back
#   li status         daemon, GPU, resident models, tournament
#   li ask "..."      one-shot answer with citations
set -uo pipefail
FARM="/mnt/e/python_gpu/local_ai_farm"
[ -d "$FARM" ] || { echo "local_intelligence: $FARM not found" >&2; exit 1; }
PYTHON="$FARM/.venv-ui/bin/python"
[ -x "$PYTHON" ] || PYTHON=python3
# Does NOT cd into the farm: that would make `li ask`'s "answer from the
# directory you are standing in" resolve to the farm from everywhere.
exec env PYTHONPATH="$FARM${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON" -m li.cli "$@"
LAUNCHER
chmod 0755 "$DEST"

# Bash completion for the subcommands, so `li <tab>` is discoverable.
COMP=/etc/bash_completion.d/li
cat > "$COMP" <<'COMPLETION'
_li() {
  local cur="${COMP_WORDS[COMP_CWORD]}"
  COMPREPLY=($(compgen -W "up on down off status st ask shell --model --num-ctx --force --cold" -- "$cur"))
}
complete -F _li li
COMPLETION
chmod 0644 "$COMP"

echo "installed: $DEST"
echo "completion: $COMP"
echo "ready: run li or li shell --cold"
