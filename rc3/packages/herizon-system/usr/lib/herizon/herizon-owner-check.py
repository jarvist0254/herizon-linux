"""One-shot verifier for the native search owner settings connection."""

import array
import os
import select
import socket
import stat
import struct

HELPER_PATH = "/usr/lib/herizon/herizon-core-settings-helper"
OWNER_SOCKET_PATH = "/run/herizon-core/settings.sock"
# Linux UAPI asm-generic/socket.h. Herizon ships the Debian 6.12 kernel.
SO_PEERPIDFD = getattr(socket, "SO_PEERPIDFD", 77)
PEERCRED = struct.Struct("3i")
FD_SIZE = array.array("i").itemsize


def peer_credentials(connection):
    return PEERCRED.unpack(
        connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEERCRED.size)
    )


def verify_owner_connection(connection):
    if connection.family != socket.AF_UNIX:
        return False
    if connection.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM:
        return False
    if connection.getsockname() != OWNER_SOCKET_PATH:
        return False
    connection.getpeername()  # Reject a listening or unconnected socket.
    pid, uid, _ = peer_credentials(connection)
    if pid <= 0 or uid != 0:
        return False

    helper = os.stat(HELPER_PATH, follow_symlinks=False)
    if (not stat.S_ISREG(helper.st_mode) or helper.st_uid != 0
            or helper.st_mode & 0o022 or not helper.st_mode & stat.S_IXUSR):
        return False

    # The pidfd comes from the connected socket, so a recycled numeric PID
    # cannot stand in for a peer that has already exited.
    peer_pidfd = connection.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD)
    if peer_pidfd < 0:
        return False
    try:
        live = select.poll()
        live.register(peer_pidfd, select.POLLIN)
        if live.poll(0):
            return False
        proc = f"/proc/{pid}"
        if os.stat(proc).st_uid != uid:
            return False
        executable = os.stat(f"{proc}/exe")
        return (not live.poll(0)
                and (executable.st_dev, executable.st_ino) == (helper.st_dev, helper.st_ino))
    finally:
        os.close(peer_pidfd)


def check_request(control):
    descriptors = array.array("i")
    try:
        if peer_credentials(control)[1] != 0:
            return False
        message, ancillary, flags, _ = control.recvmsg(
            2, socket.CMSG_SPACE(FD_SIZE), socket.MSG_CMSG_CLOEXEC
        )
        unexpected = False
        for level, kind, payload in ancillary:
            if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                usable = len(payload) - len(payload) % FD_SIZE
                descriptors.frombytes(payload[:usable])
                unexpected |= usable != len(payload)
            else:
                unexpected = True
        if (message != b"V" or unexpected or len(ancillary) != 1
                or len(descriptors) != 1 or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC)):
            return False
        connection = socket.socket(fileno=descriptors[0])
        descriptors.pop()
        with connection:
            return verify_owner_connection(connection)
    except (OSError, ValueError):
        return False
    finally:
        for descriptor in descriptors:
            os.close(descriptor)


def main():
    with socket.socket(fileno=0) as control:
        control.settimeout(2.0)
        verdict = check_request(control)
        try:
            control.sendall(b"1" if verdict else b"0")
        except OSError:
            pass


if __name__ == "__main__":
    main()
