#!/bin/bash
# Start the signed-in user's assistance service for an XFCE graphical session.
# Leases are per XFCE process identity so one session never stops another's unit.
set -u
umask 077

readonly SERVICE_UNIT=herizon-assistance.service
readonly UID_NOW="$(/usr/bin/id -u)"

proc_fields() {
    local raw
    [[ -r "/proc/$1/stat" ]] || return 1
    raw=$(/usr/bin/awk '{ sub(/^.*\) /, ""); print $1, $2, $20 }' "/proc/$1/stat" 2>/dev/null) || return 1
    [[ -n $raw ]] || return 1
    printf '%s\n' "$raw"
}

proc_uid() {
    /usr/bin/awk '/^Uid:/ { print $2; exit }' "/proc/$1/status" 2>/dev/null
}

session_alive() {
    local pid=$1 expected_start=$2 fields state parent start comm actual_uid
    [[ $pid =~ ^[0-9]+$ && $expected_start =~ ^[0-9]+$ ]] || return 1
    fields=$(proc_fields "$pid") || return 1
    read -r state parent start <<< "$fields"
    [[ $start == "$expected_start" ]] || return 1
    comm=$(/usr/bin/cat "/proc/$pid/comm" 2>/dev/null) || return 1
    [[ $comm == xfce4-session ]] || return 1
    actual_uid=$(proc_uid "$pid") || return 1
    [[ $actual_uid == "$UID_NOW" ]]
}

find_xfce_session() {
    local pid=$PPID depth=0 fields state parent start comm actual_uid
    while [[ $pid =~ ^[0-9]+$ && $pid -gt 1 && $depth -lt 48 ]]; do
        fields=$(proc_fields "$pid") || return 1
        read -r state parent start <<< "$fields"
        comm=$(/usr/bin/cat "/proc/$pid/comm" 2>/dev/null) || return 1
        if [[ $comm == xfce4-session ]]; then
            actual_uid=$(proc_uid "$pid") || return 1
            [[ $actual_uid == "$UID_NOW" ]] || return 1
            SESSION_PID=$pid
            SESSION_START=$start
            return 0
        fi
        pid=$parent
        ((depth += 1))
    done
    return 1
}

unit_is_active() {
    /usr/bin/systemctl --user is-active --quiet "$1"
}

unit_active_state() {
    /usr/bin/systemctl --user show --property=ActiveState --value "$1" 2>/dev/null
}

unit_is_observed_inactive() {
    local state
    state=$(unit_active_state "$1") || return 1
    # `failed` is a known stopped state; empty output or a manager/query failure
    # is unknown and must not be treated as proof that the process is gone.
    [[ $state == inactive || $state == failed ]]
}

unit_instance_id() {
    /usr/bin/systemctl --user show --property=InvocationID --value "$1" 2>/dev/null
}

prune_stale_leases() {
    local lease name pid start
    shopt -s nullglob
    for lease in "$STATE_DIR/sessions/"*.lease; do
        name=${lease##*/}
        name=${name%.lease}
        [[ $name =~ ^([0-9]+)-([0-9]+)$ ]] || { /usr/bin/rm -f -- "$lease"; continue; }
        pid=${BASH_REMATCH[1]}
        start=${BASH_REMATCH[2]}
        if ! session_alive "$pid" "$start"; then
            /usr/bin/rm -f -- "$lease"
        fi
    done
    shopt -u nullglob
}

lease_count() {
    local lease count=0
    shopt -s nullglob
    for lease in "$STATE_DIR/sessions/"*.lease; do
        [[ -f $lease && ! -L $lease ]] && ((count += 1))
    done
    shopt -u nullglob
    printf '%s\n' "$count"
}

[[ -n ${XDG_SESSION_ID-} ]] || exit 0
[[ -n ${XDG_RUNTIME_DIR-} && $XDG_RUNTIME_DIR == "/run/user/$UID_NOW" ]] || exit 0
[[ -d $XDG_RUNTIME_DIR && ! -L $XDG_RUNTIME_DIR ]] || exit 0
[[ $(/usr/bin/stat -c '%u' "$XDG_RUNTIME_DIR" 2>/dev/null) == "$UID_NOW" ]] || exit 0
[[ $(/usr/bin/loginctl show-session "$XDG_SESSION_ID" --property=User --value 2>/dev/null) == "$UID_NOW" ]] || exit 0
find_xfce_session || exit 0
session_alive "$SESSION_PID" "$SESSION_START" || exit 0
[[ -n ${DISPLAY-} ]] || exit 0
SESSION_TOKEN=$(/usr/bin/python3 -I /opt/herizon/li/assistance_session.py token "$XDG_SESSION_ID" "$DISPLAY" 2>/dev/null) || exit 0
[[ $SESSION_TOKEN =~ ^[[:xdigit:]]{64}$ ]] || exit 0

STATE_DIR=$XDG_RUNTIME_DIR/herizon-assistance
[[ ! -L $STATE_DIR && ! -L $STATE_DIR/sessions ]] || exit 0
/usr/bin/mkdir -p -m 700 -- "$STATE_DIR/sessions" || exit 0
/usr/bin/chmod 700 -- "$STATE_DIR" "$STATE_DIR/sessions" || exit 0
[[ $(/usr/bin/stat -c '%u' "$STATE_DIR" 2>/dev/null) == "$UID_NOW" ]] || exit 0
[[ $(/usr/bin/stat -c '%u' "$STATE_DIR/sessions" 2>/dev/null) == "$UID_NOW" ]] || exit 0

SESSION_KEY=$SESSION_PID-$SESSION_START
LEASE_PATH=$STATE_DIR/sessions/$SESSION_KEY.lease
OWNER_PATH=$STATE_DIR/core-owner
exec 8>"$STATE_DIR/$SESSION_KEY.lock"
/usr/bin/flock -n 8 || exit 0
exec 9>"$STATE_DIR/lifecycle.lock"
/usr/bin/flock -x 9 || exit 0
prune_stale_leases
: > "$LEASE_PATH"

OWNER_TOKEN=
OWNER_PID=
OWNER_START=
OWNER_INVOCATION=
OWNER_INVALID=0
OWNER_READY=0
START_FAILED=0

read_core_owner() {
    local version extra owner_size owner_lines
    OWNER_TOKEN= OWNER_PID= OWNER_START= OWNER_INVOCATION= OWNER_INVALID=0
    [[ -e $OWNER_PATH || -L $OWNER_PATH ]] || return 1
    if [[ ! -f $OWNER_PATH || -L $OWNER_PATH || $(/usr/bin/stat -c '%u:%a' "$OWNER_PATH" 2>/dev/null) != "$UID_NOW:600" ]]; then
        OWNER_INVALID=1
        return 2
    fi
    owner_size=$(/usr/bin/stat -c '%s' "$OWNER_PATH" 2>/dev/null) || { OWNER_INVALID=1; return 2; }
    owner_lines=$(/usr/bin/wc -l < "$OWNER_PATH" 2>/dev/null) || { OWNER_INVALID=1; return 2; }
    [[ $owner_size =~ ^[0-9]+$ && $owner_size -le 180 && $owner_lines -eq 1 ]] || { OWNER_INVALID=1; return 2; }
    IFS=' ' read -r version OWNER_TOKEN OWNER_PID OWNER_START OWNER_INVOCATION extra < "$OWNER_PATH" || {
        OWNER_INVALID=1
        return 2
    }
    if [[ $version != v1 || -n $extra || ! $OWNER_TOKEN =~ ^[[:xdigit:]]{64}$ ||
          ! $OWNER_PID =~ ^[0-9]+$ || ! $OWNER_START =~ ^[0-9]+$ ||
          ! $OWNER_INVOCATION =~ ^[[:xdigit:]]{32}$ ]]; then
        OWNER_INVALID=1
        return 2
    fi
    return 0
}

write_core_owner() {
    local token=$1 pid=$2 start=$3 invocation=$4 temp
    [[ $token =~ ^[[:xdigit:]]{64}$ && $pid =~ ^[0-9]+$ && $start =~ ^[0-9]+$ &&
       $invocation =~ ^[[:xdigit:]]{32}$ ]] || return 1
    temp=$(/usr/bin/mktemp "$STATE_DIR/.core-owner.XXXXXXXX") || return 1
    if ! /usr/bin/printf 'v1 %s %s %s %s\n' "$token" "$pid" "$start" "$invocation" > "$temp"; then
        /usr/bin/rm -f -- "$temp"
        return 1
    fi
    /usr/bin/chmod 600 -- "$temp" || { /usr/bin/rm -f -- "$temp"; return 1; }
    /usr/bin/mv -fT -- "$temp" "$OWNER_PATH" || { /usr/bin/rm -f -- "$temp"; return 1; }
}

stop_core_if_owned() {
    local expected=$1 current
    if ! unit_is_active "$SERVICE_UNIT"; then
        return 0
    fi
    current=$(unit_instance_id "$SERVICE_UNIT") || current=
    [[ $current =~ ^[[:xdigit:]]{32}$ && $current == "$expected" ]] || return 1
    /usr/bin/systemctl --user stop "$SERVICE_UNIT" >/dev/null 2>&1 || :
    ! unit_is_active "$SERVICE_UNIT"
}

running_core_matches_owner() {
    local expected=$1
    /usr/bin/python3 -I /opt/herizon/li/assistance_session.py matches "$XDG_RUNTIME_DIR" "$expected" >/dev/null 2>&1
}

stop_core_for_owner() {
    local current
    if ! unit_is_active "$SERVICE_UNIT"; then
        return 0
    fi
    current=$(unit_instance_id "$SERVICE_UNIT") || current=
    [[ $current =~ ^[[:xdigit:]]{32}$ ]] || return 1
    if [[ $current != "$OWNER_INVOCATION" ]]; then
        # systemd may restart the singleton after a failure. Rebind only after
        # its live status reports the same session affinity; never stop an
        # invocation merely because it occupies the expected unit name.
        running_core_matches_owner "$OWNER_TOKEN" || return 1
        write_core_owner "$OWNER_TOKEN" "$OWNER_PID" "$OWNER_START" "$current" || return 1
        OWNER_INVOCATION=$current
    fi
    stop_core_if_owned "$OWNER_INVOCATION"
}

reap_dead_owner() {
    if ! session_alive "$OWNER_PID" "$OWNER_START"; then
        if unit_is_active "$SERVICE_UNIT"; then
            # Keep the exact owner/InvocationID record when the owned stop fails.
            # A later loop can retry it; deleting it here would strand an active
            # unowned service and make safe session handover impossible.
            stop_core_for_owner || return 1
        fi
        # An inactive query alone is not enough: systemctl may be unavailable.
        # Clear only after observing a terminal stopped state, including failed.
        unit_is_observed_inactive "$SERVICE_UNIT" || return 1
        /usr/bin/rm -f -- "$OWNER_PATH" || return 1
        return 0
    fi
    return 1
}

import_session_environment() {
    local name
    local names=(DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS XDG_CURRENT_DESKTOP XDG_SESSION_ID XDG_SESSION_TYPE WAYLAND_DISPLAY)
    local present=()
    for name in "${names[@]}"; do
        [[ ${!name+x} ]] && present+=("$name")
    done
    ((${#present[@]} == 0)) || /usr/bin/systemctl --user import-environment "${present[@]}" >/dev/null 2>&1
}

start_owned_core() {
    local invocation
    if ! import_session_environment; then
        START_FAILED=1
        return 1
    fi
    if ! unit_is_active "$SERVICE_UNIT" && ! /usr/bin/systemctl --user start "$SERVICE_UNIT" >/dev/null 2>&1; then
        START_FAILED=1
        return 1
    fi
    invocation=$(unit_instance_id "$SERVICE_UNIT") || invocation=
    [[ $invocation =~ ^[[:xdigit:]]{32}$ ]] || { START_FAILED=1; return 1; }
    write_core_owner "$SESSION_TOKEN" "$SESSION_PID" "$SESSION_START" "$invocation" || {
        stop_core_if_owned "$invocation" || :
        START_FAILED=1
        return 1
    }
    OWNER_READY=1
    return 0
}

finish_session() {
    [[ ${CLEANED-0} == 0 ]] || return 0
    CLEANED=1
    /usr/bin/flock -x 9 || return 0
    /usr/bin/rm -f -- "$LEASE_PATH"
    if read_core_owner && [[ $OWNER_PID == "$SESSION_PID" && $OWNER_START == "$SESSION_START" && $OWNER_TOKEN == "$SESSION_TOKEN" ]]; then
        if stop_core_for_owner; then
            /usr/bin/rm -f -- "$OWNER_PATH"
        fi
    fi
    /usr/bin/flock -u 9 || :
}

trap 'finish_session' EXIT
trap 'exit 0' HUP INT TERM
/usr/bin/flock -u 9 || :

# Later sessions keep a lease but do not alter the manager environment while
# another session owns the singleton core. A stale owned instance is stopped
# only when its exact recorded InvocationID still matches.
while session_alive "$SESSION_PID" "$SESSION_START"; do
    OWNER_READY=0
    /usr/bin/flock -x 9 || { /usr/bin/sleep 1; continue; }
    prune_stale_leases
    if read_core_owner; then
        if session_alive "$OWNER_PID" "$OWNER_START"; then
            if [[ $OWNER_PID == "$SESSION_PID" && $OWNER_START == "$SESSION_START" && $OWNER_TOKEN == "$SESSION_TOKEN" ]] && unit_is_active "$SERVICE_UNIT"; then
                current=$(unit_instance_id "$SERVICE_UNIT") || current=
                if [[ $current =~ ^[[:xdigit:]]{32}$ ]]; then
                    if [[ $current == "$OWNER_INVOCATION" ]] || running_core_matches_owner "$SESSION_TOKEN"; then
                        if write_core_owner "$SESSION_TOKEN" "$SESSION_PID" "$SESSION_START" "$current"; then
                            OWNER_INVOCATION=$current
                            OWNER_READY=1
                        fi
                    fi
                fi
            fi
        else
            reap_dead_owner || :
        fi
    elif [[ $OWNER_INVALID == 0 ]] && ! unit_is_active "$SERVICE_UNIT"; then
        start_owned_core || :
    fi
    /usr/bin/flock -u 9 || :
    ((OWNER_READY)) && break
    ((START_FAILED)) && exit 0
    /usr/bin/sleep 1
done

while ((OWNER_READY)) && session_alive "$SESSION_PID" "$SESSION_START"; do
    /usr/bin/sleep 2
    /usr/bin/flock -x 9 || continue
    if read_core_owner && [[ $OWNER_PID == "$SESSION_PID" && $OWNER_START == "$SESSION_START" && $OWNER_TOKEN == "$SESSION_TOKEN" ]] && unit_is_active "$SERVICE_UNIT"; then
        current=$(unit_instance_id "$SERVICE_UNIT") || current=
        if [[ $current =~ ^[[:xdigit:]]{32}$ && $current != "$OWNER_INVOCATION" ]]; then
            if running_core_matches_owner "$SESSION_TOKEN" && write_core_owner "$SESSION_TOKEN" "$SESSION_PID" "$SESSION_START" "$current"; then
                OWNER_INVOCATION=$current
            else
                OWNER_READY=0
            fi
        fi
    fi
    /usr/bin/flock -u 9 || :
done
