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
    [[ $_herizon_assist_binding == '"\e[Z":'* ]] && _HERIZON_ASSIST_SAVED_BINDINGS+=("$_herizon_assist_binding")
done < <(bind -m emacs-standard -p 2>/dev/null)
while IFS= read -r _herizon_assist_binding; do
    [[ $_herizon_assist_binding == '"\e[Z":'* ]] && _HERIZON_ASSIST_SAVED_X_BINDINGS+=("$_herizon_assist_binding")
done < <(bind -m emacs-standard -X 2>/dev/null)
unset _herizon_assist_binding

_herizon_assist_prompt_ready() {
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

    local _herizon_assist_reply _herizon_assist_status _herizon_assist_encoded _herizon_assist_char_cursor _herizon_assist_byte_cursor _herizon_assist_extra _herizon_assist_selected _herizon_assist_input_cursor _herizon_assist_readline_cursor _herizon_assist_bytes
    if [[ $_HERIZON_ASSIST_UTF8_LOCALE == 1 ]]; then
        _herizon_assist_input_cursor=$(LC_ALL=C printf '%s' "${READLINE_LINE:0:READLINE_POINT}" | command wc -c) || return 0
        _herizon_assist_input_cursor=${_herizon_assist_input_cursor//[[:space:]]/}
    else
        _herizon_assist_input_cursor=$READLINE_POINT
    fi
    [[ $_herizon_assist_input_cursor =~ ^[0-9]+$ ]] || return 0
    _herizon_assist_reply=$(printf '%s' "$READLINE_LINE" | command herizon assist readline --cursor-bytes "$_herizon_assist_input_cursor" 2>/dev/null) || return 0
    IFS=$'\t' read -r _herizon_assist_status _herizon_assist_encoded _herizon_assist_char_cursor _herizon_assist_byte_cursor _herizon_assist_extra <<<"$_herizon_assist_reply"
    [[ $_herizon_assist_status == selected && -z $_herizon_assist_extra ]] || return 0
    [[ $_herizon_assist_encoded =~ ^[A-Za-z0-9+/]*={0,2}$ && $_herizon_assist_char_cursor =~ ^[0-9]+$ && $_herizon_assist_byte_cursor =~ ^[0-9]+$ ]] || return 0
    _herizon_assist_selected=$(printf '%s' "$_herizon_assist_encoded" | command base64 --decode 2>/dev/null) || return 0
    [[ $_herizon_assist_selected != *$'\n'* && $_herizon_assist_selected != *$'\r'* ]] || return 0
    if [[ $_HERIZON_ASSIST_UTF8_LOCALE == 1 ]]; then
        (( _herizon_assist_char_cursor <= ${#_herizon_assist_selected} )) || return 0
        _herizon_assist_readline_cursor=$_herizon_assist_char_cursor
    else
        _herizon_assist_bytes=$(LC_ALL=C printf '%s' "$_herizon_assist_selected" | command wc -c) || return 0
        _herizon_assist_bytes=${_herizon_assist_bytes//[[:space:]]/}
        (( _herizon_assist_byte_cursor <= _herizon_assist_bytes )) || return 0
        _herizon_assist_readline_cursor=$_herizon_assist_byte_cursor
    fi
    READLINE_LINE=$_herizon_assist_selected
    READLINE_POINT=$_herizon_assist_readline_cursor
    return 0
}

_herizon_assist_restore_key() {
    bind -r -m emacs-standard '\e[Z' 2>/dev/null || :
    local _herizon_assist_saved
    for _herizon_assist_saved in "${_HERIZON_ASSIST_SAVED_BINDINGS[@]}"; do
        bind -m emacs-standard "$_herizon_assist_saved" 2>/dev/null || :
    done
    for _herizon_assist_saved in "${_HERIZON_ASSIST_SAVED_X_BINDINGS[@]}"; do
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

herizon_assist_disable() {
    [[ ${_HERIZON_ASSIST_INSTALLED-} == 1 ]] || return 0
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
    unset -f _herizon_assist_prompt_ready _herizon_assist_readline _herizon_assist_restore_key
}
