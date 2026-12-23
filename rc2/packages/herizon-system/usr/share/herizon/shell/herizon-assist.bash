# Bash Readline Shift+Tab chooser. Source from interactive Bash only. The line
# goes to the local CLI over stdin, never in process arguments or environment;
# an explicit selection edits Readline and never executes the selected command.

if [[ -z ${BASH_VERSION-} || $- != *i* ]]; then
    return 0 2>/dev/null || exit 0
fi

if [[ ${_HERIZON_ASSIST_INSTALLED-} == 1 ]]; then
    return 0
fi

if ! shopt -q promptvars; then
    return 0
fi

case "$(bind -v 2>/dev/null)" in
    *"set editing-mode emacs"*) ;;
    *) return 0 ;;
esac

_HERIZON_ASSIST_UTF8_LOCALE=0
_herizon_assist_charmap=$(command locale charmap 2>/dev/null) || _herizon_assist_charmap=
case $_herizon_assist_charmap in UTF-8|UTF8) _HERIZON_ASSIST_UTF8_LOCALE=1 ;; esac
unset _herizon_assist_charmap

_herizon_assist_decl=$(declare -p PROMPT_COMMAND 2>/dev/null) || _herizon_assist_decl=
case $_herizon_assist_decl in
    "declare -a "*|"declare -a PROMPT_COMMAND"*) _HERIZON_ASSIST_PROMPT_KIND=array ;;
    "declare -- "*|"declare -- PROMPT_COMMAND"*) _HERIZON_ASSIST_PROMPT_KIND=scalar ;;
    "") _HERIZON_ASSIST_PROMPT_KIND=unset ;;
    *) return 0 ;;
esac
unset _herizon_assist_decl

_HERIZON_ASSIST_PS2_WAS_SET=0
_HERIZON_ASSIST_SAVED_PS2=
if [[ ${PS2+x} ]]; then
    _HERIZON_ASSIST_PS2_WAS_SET=1
    _HERIZON_ASSIST_SAVED_PS2=$PS2
fi
_HERIZON_ASSIST_PS0_WAS_SET=0
_HERIZON_ASSIST_SAVED_PS0=
if [[ ${PS0+x} ]]; then
    _HERIZON_ASSIST_PS0_WAS_SET=1
    _HERIZON_ASSIST_SAVED_PS0=$PS0
fi
_HERIZON_ASSIST_SAVED_PROMPT_SCALAR=${PROMPT_COMMAND-}
if [[ $_HERIZON_ASSIST_PROMPT_KIND == array ]]; then
    _HERIZON_ASSIST_SAVED_PROMPT_ARRAY=("${PROMPT_COMMAND[@]}")
fi
_HERIZON_ASSIST_SAVED_BINDINGS=()
_HERIZON_ASSIST_SAVED_X_BINDINGS=()
while IFS= read -r _herizon_assist_binding; do
    [[ $_herizon_assist_binding == '"\e[Z":'* || $_herizon_assist_binding == '"\e":'* || $_herizon_assist_binding == '"\e\000":'* ]] && _HERIZON_ASSIST_SAVED_BINDINGS+=("$_herizon_assist_binding")
done < <(bind -m emacs-standard -p 2>/dev/null)
while IFS= read -r _herizon_assist_binding; do
    [[ $_herizon_assist_binding == '"\e[Z":'* || $_herizon_assist_binding == '"\e":'* || $_herizon_assist_binding == '"\e\000":'* ]] && _HERIZON_ASSIST_SAVED_X_BINDINGS+=("$_herizon_assist_binding")
done < <(bind -m emacs-standard -X 2>/dev/null)
unset _herizon_assist_binding

_herizon_assist_prompt_ready() {
    _herizon_assist_clear
    unset _HERIZON_ASSIST_IN_COMMAND
    unset _HERIZON_ASSIST_PS2_ACTIVE
    _HERIZON_ASSIST_PROMPT_READY=1
}

_herizon_assist_readline() {
    [[ ${_HERIZON_ASSIST_PROMPT_READY-0} == 1 ]] || return 0
    [[ ${_HERIZON_ASSIST_IN_COMMAND+x} ]] && return 0
    [[ ${_HERIZON_ASSIST_PS2_ACTIVE+x} ]] && return 0
    [[ ${READLINE_LINE-} != *$'\n'* && ${READLINE_LINE-} != *$'\r'* ]] || return 0
    [[ ${READLINE_POINT-} =~ ^[0-9]+$ ]] || return 0

    if [[ ${_HERIZON_ASSIST_CACHE_ACTIVE-0} == 1 && $READLINE_LINE == "$_HERIZON_ASSIST_PREVIEW" && $READLINE_POINT == "$_HERIZON_ASSIST_PREVIEW_POINT" ]]; then
        _HERIZON_ASSIST_INDEX=$(( (_HERIZON_ASSIST_INDEX + 1) % ${#_HERIZON_ASSIST_LINES[@]} ))
        _herizon_assist_preview
        return 0
    fi
    _herizon_assist_clear
    local reply status origin byte_cursor count extra row encoded chars bytes description decoded detail input_cursor origin_encoded
    if [[ $_HERIZON_ASSIST_UTF8_LOCALE == 1 ]]; then
        input_cursor=$(LC_ALL=C printf '%s' "${READLINE_LINE:0:READLINE_POINT}" | command wc -c) || return 0
        input_cursor=${input_cursor//[[:space:]]/}
    else
        input_cursor=$READLINE_POINT
    fi
    origin_encoded=$(printf '%s' "$READLINE_LINE" | command base64 -w0) || return 0
    if ! reply=$(printf '%s' "$READLINE_LINE" | command herizon assist readline --cursor-bytes "$input_cursor" 2>/dev/null); then
        printf '\nNo verified suggestions for this line; command unchanged.\n' >&2
        return 0
    fi
    [[ ${#reply} -le 200000 ]] || return 0
    local -a rows lines points explanations
    mapfile -t rows <<<"$reply"
    IFS=$'\t' read -r status origin byte_cursor count extra <<<"${rows[0]}"
    if [[ $status != candidates || $origin != "$origin_encoded" || $byte_cursor != "$input_cursor" || -n $extra || ! $count =~ ^[1-8]$ ]]; then
        printf '\nNo verified suggestions for this line; command unchanged.\n' >&2
        return 0
    fi
    (( ${#rows[@]} == count + 1 )) || return 0
    for row in "${rows[@]:1}"; do
        IFS=$'\t' read -r status encoded chars bytes description extra <<<"$row"
        [[ $status == candidate && -z $extra && $encoded =~ ^[A-Za-z0-9+/]+={0,2}$ && $description =~ ^[A-Za-z0-9+/]+={0,2}$ && $chars =~ ^[0-9]{1,4}$ && $bytes =~ ^[0-9]{1,5}$ ]] || return 0
        # Decoded controls (including NUL and trailing newlines) must be rejected
        # before command substitution, which otherwise silently removes them.
        [[ $(printf '%s' "$encoded" | command base64 -d 2>/dev/null | LC_ALL=C command tr -d '\000-\037\177' | command base64 -w0) == "$encoded" ]] || return 0
        [[ $(printf '%s' "$description" | command base64 -d 2>/dev/null | LC_ALL=C command tr -d '\000-\037\177' | command base64 -w0) == "$description" ]] || return 0
        decoded=$(printf '%s' "$encoded" | command base64 -d 2>/dev/null) || return 0
        detail=$(printf '%s' "$description" | command base64 -d 2>/dev/null) || return 0
        (( bytes <= 16384 && chars <= 4096 && ${#detail} <= 4096 )) || return 0
        [[ $(LC_ALL=C printf '%s' "$decoded" | command wc -c) -eq $bytes ]] || return 0
        # iconv checks strict UTF-8 without executing or interpreting the line.
        printf '%s' "$decoded" | command iconv -f UTF-8 -t UTF-8 >/dev/null 2>&1 || return 0
        printf '%s' "$detail" | command iconv -f UTF-8 -t UTF-8 >/dev/null 2>&1 || return 0
        if [[ $_HERIZON_ASSIST_UTF8_LOCALE == 1 ]]; then
            (( chars == ${#decoded} )) || return 0
            points+=("$chars")
        else
            points+=("$bytes")
        fi
        lines+=("$decoded")
        explanations+=("$detail")
    done
    _HERIZON_ASSIST_ORIGINAL=$READLINE_LINE
    _HERIZON_ASSIST_ORIGINAL_POINT=$READLINE_POINT
    _HERIZON_ASSIST_LINES=("${lines[@]}")
    _HERIZON_ASSIST_POINTS=("${points[@]}")
    _HERIZON_ASSIST_EXPLANATIONS=("${explanations[@]}")
    _HERIZON_ASSIST_INDEX=0
    _HERIZON_ASSIST_CACHE_ACTIVE=1
    _herizon_assist_preview
}

_herizon_assist_clear() {
    if [[ ${_HERIZON_ASSIST_ESCAPE_ACTIVE-0} == 1 ]]; then
        _herizon_assist_restore_escape
    fi
    unset _HERIZON_ASSIST_CACHE_ACTIVE _HERIZON_ASSIST_ORIGINAL _HERIZON_ASSIST_ORIGINAL_POINT
    unset _HERIZON_ASSIST_LINES _HERIZON_ASSIST_POINTS _HERIZON_ASSIST_EXPLANATIONS
    unset _HERIZON_ASSIST_INDEX _HERIZON_ASSIST_PREVIEW _HERIZON_ASSIST_PREVIEW_POINT
}

_herizon_assist_preview() {
    local i
    bind -m emacs-standard -x '"\e":_herizon_assist_cancel' 2>/dev/null || return 0
    _HERIZON_ASSIST_ESCAPE_ACTIVE=1
    printf '\nSuggestions (Shift+Tab cycles; Esc restores; Enter runs only when you choose):\n' >&2
    for ((i=0; i<${#_HERIZON_ASSIST_LINES[@]}; i++)); do
        printf '  %s %d. %s - %s\n' "$([[ $i == $_HERIZON_ASSIST_INDEX ]] && printf '>')" "$((i+1))" "${_HERIZON_ASSIST_LINES[i]}" "${_HERIZON_ASSIST_EXPLANATIONS[i]}" >&2
    done
    READLINE_LINE=${_HERIZON_ASSIST_LINES[_HERIZON_ASSIST_INDEX]}
    READLINE_POINT=${_HERIZON_ASSIST_POINTS[_HERIZON_ASSIST_INDEX]}
    _HERIZON_ASSIST_PREVIEW=$READLINE_LINE
    _HERIZON_ASSIST_PREVIEW_POINT=$READLINE_POINT
}

_herizon_assist_cancel() {
    if [[ ${_HERIZON_ASSIST_CACHE_ACTIVE-0} == 1 && $READLINE_LINE == "$_HERIZON_ASSIST_PREVIEW" && $READLINE_POINT == "$_HERIZON_ASSIST_PREVIEW_POINT" ]]; then
        READLINE_LINE=$_HERIZON_ASSIST_ORIGINAL
        READLINE_POINT=$_HERIZON_ASSIST_ORIGINAL_POINT
    fi
    _herizon_assist_clear
}

_herizon_assist_restore_escape() {
    bind -r -m emacs-standard '\e' 2>/dev/null || :
    local saved
    # Readline dumps a standalone prefix key as \e\000. Rebinding that
    # spelling creates an actual NUL sequence; restore the original \e key.
    for saved in "${_HERIZON_ASSIST_SAVED_BINDINGS[@]}"; do
        saved=${saved/#\"\\e\\000\":/\"\\e\":}
        [[ $saved == '"\e":'* || $saved == '"\e\000":'* ]] && bind -m emacs-standard "$saved" 2>/dev/null
    done
    for saved in "${_HERIZON_ASSIST_SAVED_X_BINDINGS[@]}"; do
        saved=${saved/#\"\\e\\000\":/\"\\e\":}
        [[ $saved == '"\e":'* || $saved == '"\e\000":'* ]] && bind -m emacs-standard -x "$saved" 2>/dev/null
    done
    unset _HERIZON_ASSIST_ESCAPE_ACTIVE
    return 0
}

_herizon_assist_restore_key() {
    bind -r -m emacs-standard '\e' 2>/dev/null || :
    bind -r -m emacs-standard '\e[Z' 2>/dev/null || :
    local _herizon_assist_saved
    for _herizon_assist_saved in "${_HERIZON_ASSIST_SAVED_BINDINGS[@]}"; do
        _herizon_assist_saved=${_herizon_assist_saved/#\"\\e\\000\":/\"\\e\":}
        bind -m emacs-standard "$_herizon_assist_saved" 2>/dev/null || :
    done
    for _herizon_assist_saved in "${_HERIZON_ASSIST_SAVED_X_BINDINGS[@]}"; do
        _herizon_assist_saved=${_herizon_assist_saved/#\"\\e\\000\":/\"\\e\":}
        bind -m emacs-standard -x "$_herizon_assist_saved" 2>/dev/null || :
    done
}

PS0='${_HERIZON_ASSIST_IN_COMMAND=}'"$_HERIZON_ASSIST_SAVED_PS0"
PS2='${_HERIZON_ASSIST_PS2_ACTIVE=}'"$_HERIZON_ASSIST_SAVED_PS2"
if [[ $_HERIZON_ASSIST_PROMPT_KIND == array ]]; then
    PROMPT_COMMAND+=("_herizon_assist_prompt_ready")
elif [[ $_HERIZON_ASSIST_PROMPT_KIND == scalar && -n $_HERIZON_ASSIST_SAVED_PROMPT_SCALAR ]]; then
    PROMPT_COMMAND="$_HERIZON_ASSIST_SAVED_PROMPT_SCALAR; _herizon_assist_prompt_ready"
else
    PROMPT_COMMAND="_herizon_assist_prompt_ready"
fi

if ! bind -m emacs-standard -x '"\e[Z":_herizon_assist_readline' 2>/dev/null; then
    _herizon_assist_cancel
    _herizon_assist_restore_key
    if [[ $_HERIZON_ASSIST_PS0_WAS_SET == 1 ]]; then PS0=$_HERIZON_ASSIST_SAVED_PS0; else unset PS0; fi
    if [[ $_HERIZON_ASSIST_PS2_WAS_SET == 1 ]]; then PS2=$_HERIZON_ASSIST_SAVED_PS2; else unset PS2; fi
    case $_HERIZON_ASSIST_PROMPT_KIND in
        array) PROMPT_COMMAND=("${_HERIZON_ASSIST_SAVED_PROMPT_ARRAY[@]}") ;;
        scalar) PROMPT_COMMAND=$_HERIZON_ASSIST_SAVED_PROMPT_SCALAR ;;
        unset) unset PROMPT_COMMAND ;;
    esac
    return 0
fi

_HERIZON_ASSIST_PROMPT_READY=0
_HERIZON_ASSIST_INSTALLED=1

# One hint for each successfully initialized interactive terminal. Never
# write it into scripts, redirected output, or subsequent prompt refreshes.
if [[ ${HERIZON_ASSIST_HINT-1} != 0 && -t 1 ]]; then
    printf 'Herizon AI suggestions: Shift+Tab. Tab: normal completion.\n'
fi

herizon_assist_disable() {
    [[ ${_HERIZON_ASSIST_INSTALLED-} == 1 ]] || return 0
    _herizon_assist_cancel
    _herizon_assist_restore_key
    if [[ $_HERIZON_ASSIST_PS0_WAS_SET == 1 ]]; then PS0=$_HERIZON_ASSIST_SAVED_PS0; else unset PS0; fi
    if [[ $_HERIZON_ASSIST_PS2_WAS_SET == 1 ]]; then PS2=$_HERIZON_ASSIST_SAVED_PS2; else unset PS2; fi
    case $_HERIZON_ASSIST_PROMPT_KIND in
        array) PROMPT_COMMAND=("${_HERIZON_ASSIST_SAVED_PROMPT_ARRAY[@]}") ;;
        scalar) PROMPT_COMMAND=$_HERIZON_ASSIST_SAVED_PROMPT_SCALAR ;;
        unset) unset PROMPT_COMMAND ;;
    esac
    unset _HERIZON_ASSIST_INSTALLED _HERIZON_ASSIST_PROMPT_READY _HERIZON_ASSIST_IN_COMMAND _HERIZON_ASSIST_PS2_ACTIVE _HERIZON_ASSIST_UTF8_LOCALE
    unset _HERIZON_ASSIST_PS2_WAS_SET _HERIZON_ASSIST_SAVED_PS2 _HERIZON_ASSIST_PS0_WAS_SET _HERIZON_ASSIST_SAVED_PS0 _HERIZON_ASSIST_PROMPT_KIND _HERIZON_ASSIST_SAVED_PROMPT_SCALAR
    unset _HERIZON_ASSIST_SAVED_PROMPT_ARRAY _HERIZON_ASSIST_SAVED_BINDINGS _HERIZON_ASSIST_SAVED_X_BINDINGS
    unset -f _herizon_assist_prompt_ready _herizon_assist_readline _herizon_assist_restore_key _herizon_assist_clear _herizon_assist_cancel _herizon_assist_preview _herizon_assist_restore_escape
}
