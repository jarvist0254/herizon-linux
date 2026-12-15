#!/bin/sh
set -eu
umask 077
state="${XDG_STATE_HOME:-$HOME/.local/state}/herizon"
mkdir -p "$state"
log="$state/desktop-tune.log"
marker="$state/desktop-tune-v2.done"
# Each attempt replaces the small diagnostic file rather than growing it.
: > "$log"
exec >> "$log" 2>&1
set_value() {
    property=$1 type=$2 value=$3
    if xfconf-query -c xfce4-panel -p "$property" >/dev/null 2>&1; then
        xfconf-query -c xfce4-panel -p "$property" -s "$value"
    else
        xfconf-query -c xfce4-panel -p "$property" --create -t "$type" -s "$value"
    fi
    observed=$(xfconf-query -c xfce4-panel -p "$property")
    [ "$observed" = "$value" ] || { printf 'FAILED: %s observed %s\n' "$property" "$observed"; return 1; }
    printf 'PASS: %s=%s\n' "$property" "$observed"
}
trust_helper=/usr/local/bin/herizon-trust-desktop-launchers
if [ -x "$trust_helper" ]; then
    "$trust_helper" || echo 'WARN: a launcher was refused; continuing independent panel configuration'
elif [ -f "$(dirname "$0")/desktop_launcher_trust.py" ]; then
    python_bin=python3
    command -v "$python_bin" >/dev/null 2>&1 || python_bin=python
    if command -v "$python_bin" >/dev/null 2>&1; then
        "$python_bin" "$(dirname "$0")/desktop_launcher_trust.py" || echo 'WARN: a launcher was refused; continuing independent panel configuration'
    else
        echo 'WARN: Python runtime for launcher trust helper is missing; continuing panel configuration'
    fi
else
    echo 'WARN: Herizon desktop launcher trust helper is missing; continuing panel configuration'
fi
[ "${1:-}" = '--force' ] || [ ! -f "$marker" ] || { echo 'PASS: panel tune already completed'; exit 0; }
attempt=0
while [ "$attempt" -lt 30 ]; do
    properties=$(xfconf-query -c xfce4-panel -l 2>/dev/null || true)
    panels=$(printf '%s\n' "$properties" | sed -n 's@^\(/panels/panel-[0-9][0-9]*\)/size$@\1@p')
    [ -z "$panels" ] || break
    attempt=$((attempt + 1))
    sleep 2
done
[ -n "$panels" ] || { echo 'FAILED: no running Xfce panel channel'; exit 1; }
for panel in $panels; do
    set_value "$panel/size" uint 32
    set_value "$panel/icon-size" uint 24
done
menus=0
plugins=$(printf '%s\n' "$properties" | sed -n 's@^\(/plugins/plugin-[0-9][0-9]*\)$@\1@p')
for plugin in $plugins; do
    kind=$(xfconf-query -c xfce4-panel -p "$plugin")
    case "$kind" in
        applicationsmenu|whiskermenu)
            set_value "$plugin/button-icon" string herizon-logo
            set_value "$plugin/button-title" string Herizon
            set_value "$plugin/show-button-title" bool true
            menus=$((menus + 1))
            ;;
    esac
done
[ "$menus" -gt 0 ] || { echo 'FAILED: no applications or Whisker menu plugin'; exit 1; }
printf 'PASS: %s branded menu(s), desktop defaults applied\n' "$menus"
printf 'Herizon desktop tune v2\n' > "$marker"
