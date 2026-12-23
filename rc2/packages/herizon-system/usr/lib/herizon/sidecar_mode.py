"""Single closed installation-role authority shared by the installer surfaces.

Importing this module performs no host operation and reads no environment;
it only defines the typed role contract consumed by the live-session preflight
helper, the privileged finalizer bridge and the boot-time role generator.
"""

from enum import Enum

# The one environment variable name that crosses the launcher/helper/finalizer
# boundary. Nothing may hard-code this string elsewhere.
ENVIRONMENT_VARIABLE = 'HERIZON_INSTALL_ROLE'

# Canonical persisted-role marker, relative to an already-verified installation
# target root, and the absolute path the installed system consumes at boot.
MARKER_RELATIVE_PATH = 'etc/herizon/install-role'
MARKER_ABSOLUTE_PATH = '/etc/herizon/install-role'

# Review bound for marker reads (bytes); larger or unreadable evidence is
# treated as no valid persisted role, never as a guessed one.
MARKER_SIZE_BOUND = 4096

# The saved (previous) role is a separate persisted identity from the active
# role marker. The boot-time generator reads only the active marker, so a
# Desktop installation can never start masking its own display manager
# because a saved record exists beside it.
SAVED_ROLE_RELATIVE_PATH = 'etc/herizon/install-role-previous'
SAVED_ROLE_ABSOLUTE_PATH = '/etc/herizon/install-role-previous'

# The installed-system marker. Its presence vetoes every live-session
# predicate: a system that has been installed is never treated as a live
# medium, whatever the kernel command line says.
INSTALLED_MARKER_RELATIVE_PATH = 'etc/herizon/installed'
INSTALLED_MARKER_ABSOLUTE_PATH = '/etc/herizon/installed'

# The fixed installed mode broker and the fixed read-only live predicate.
# Both are absolute paths owned by root; neither ever accepts a path, a
# command or shell input, and the broker's whole argv surface is this tuple.
MODE_CONTROL_PATH = '/usr/lib/herizon/sidecar-mode-control'
MODE_CONTROL_COMMANDS = ('status', 'help', 'enable', 'disable')
LIVE_SESSION_CHECK_PATH = '/usr/lib/herizon/live-session-check'

# Operator-facing statements. The recovery invocation is a literal, is
# unalterable, and is the only way back to a graphical boot from Sidecar.
RECOVERY_COMMAND = 'sudo ' + MODE_CONTROL_PATH + ' disable'
HEADLESS_STATEMENT = 'Sidecar is text-only and headless after reboot.'
NEXT_BOOT_STATEMENT = 'The change takes effect at the next boot only.'
SESSION_STATEMENT = 'The current graphical session is never stopped.'
SUDO_STATEMENT = 'Normal local sudo authentication is required to change this setting.'


class InstallRole(Enum):
    """The closed set of installed roles. A role is a configured identity,
    not disk authority and not a running service."""

    DESKTOP = 'desktop'
    MOTHERSHIP = 'mothership'
    SIDECAR = 'sidecar'

    @property
    def token(self):
        return self.value

    @classmethod
    def parse(cls, value):
        """Strict parse: accept only an exact lowercase token, never a
        subclass, whitespace variant, path or command."""
        if type(value) is not str:
            raise ValueError('Installation role must be an exact text token')
        for role in cls:
            if value == role.value:
                return role
        raise ValueError('Unknown installation role token')

    @classmethod
    def try_parse(cls, value):
        """Strict parse that reports failure instead of raising."""
        try:
            return cls.parse(value)
        except ValueError:
            return None

    def marker_text(self):
        return self.token + '\n'


# Desktop remains the default; Sidecar is an explicit installer choice.
INSTALLER_OFFERED_ROLES = (InstallRole.DESKTOP, InstallRole.MOTHERSHIP, InstallRole.SIDECAR)
DEFAULT_INSTALL_ROLE = InstallRole.DESKTOP
RESTORABLE_ROLES = (InstallRole.DESKTOP, InstallRole.MOTHERSHIP)


def installer_offered_tokens():
    """The exact argv tokens the installer surfaces accepts, in offer order."""
    return tuple(role.token for role in INSTALLER_OFFERED_ROLES)


# /etc/issue content. A Desktop installation never advertises the recovery
# invocation; only the broker while Sidecar is enabled writes it, and only
# the broker restores this text on disable.
INSTALLED_ISSUE_TEXT = ('Herizon Linux by JE Horizon disk installation\n'
                        'Use the account created during installation.\n')
SIDECAR_ISSUE_TEXT = ('Herizon Linux by JE Horizon disk installation\n'
                      'Sidecar mode is enabled for this computer.\n'
                      + HEADLESS_STATEMENT + '\n'
                      + 'To return to a graphical boot, run:\n'
                      + RECOVERY_COMMAND + '\n'
                      + NEXT_BOOT_STATEMENT + ' '
                      + 'Run it from a text console after reboot.\n')

