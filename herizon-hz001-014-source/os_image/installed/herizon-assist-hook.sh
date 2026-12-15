# This file may be sourced from /etc/profile.d or a new user's interactive
# Bash startup. Do not install Readline hooks for other shells or batch jobs.
if [ -n "${BASH_VERSION-}" ]; then
    case $- in
        *i*)
            if [ -r /usr/share/herizon/shell/herizon-assist.bash ]; then
                . /usr/share/herizon/shell/herizon-assist.bash
            fi
            ;;
    esac
fi
