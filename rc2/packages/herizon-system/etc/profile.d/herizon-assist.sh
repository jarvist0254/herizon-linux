# This file may be sourced from /etc/profile.d or a new user's interactive
# Bash startup. Do not install Readline hooks for other shells or batch jobs.
# Herizon RC2: administration tools live in /usr/sbin and /sbin (mkfs.ext4,
# ethtool, iw, rfkill); keep those directories on the default PATH so the
# live and installed shells find them outside the /sbin search path gap.
if [ -z "${PATH-}" ]; then
    PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
else
    case ":$PATH:" in
        *:/usr/sbin:*) ;;
        *) PATH="$PATH:/usr/sbin:/sbin" ;;
    esac
fi
export PATH
if [ -n "${BASH_VERSION-}" ]; then
    case $- in
        *i*)
            if [ -r /usr/share/herizon/shell/herizon-assist.bash ]; then
                . /usr/share/herizon/shell/herizon-assist.bash
            fi
            ;;
    esac
fi
