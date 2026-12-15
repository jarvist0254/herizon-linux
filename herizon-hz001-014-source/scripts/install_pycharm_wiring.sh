#!/usr/bin/env bash
# Install the generated Continue config for PyCharm. SPEC 427.
#
# Operator-run, like install_li.sh: it writes OUTSIDE the repo, into the Windows
# profile, so it asks rather than assumes. It NEVER clobbers an existing config
# without keeping a copy -- a hand-tuned Continue config is the operator's, and
# a generated file is not a reason to lose it.
set -uo pipefail
cd "$(dirname "$0")/.."

SRC="integrations/continue/config.yaml"
DEST_DIR="/mnt/c/Users/user/.continue"
DEST="$DEST_DIR/config.yaml"

python3 scripts/render_continue_config.py || exit 1

if [ ! -d "$DEST_DIR" ]; then
  echo "REFUSING: $DEST_DIR does not exist."
  echo "That means the Continue plugin has never run in this profile. Install it"
  echo "in PyCharm first (Settings > Plugins > Continue), open it once, then"
  echo "re-run this. Creating the directory ourselves would leave a config the"
  echo "plugin may never read -- evidence of wiring that is not wired."
  exit 4
fi

if [ -e "$DEST" ] && ! cmp -s "$SRC" "$DEST"; then
  BAK="$DEST.$(date -u +%Y%m%dT%H%M%SZ).bak"
  cp "$DEST" "$BAK" || exit 1
  echo "existing config kept at: $BAK"
fi

cp "$SRC" "$DEST" || exit 1
echo "installed: $DEST"
echo
echo "NOT YET EVIDENCE. Installing a file proves a file was copied. Run"
echo "  bash scripts/verify_pycharm_wiring.sh"
echo "with the gateway up to prove the endpoint in it actually answers."
