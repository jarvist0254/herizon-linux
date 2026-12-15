"""Serial-console helper for the herizon-debug VM (TCP UART on localhost:5001).

Usage:
  python vm-lab/guest_console.py "cmd1" "cmd2" ...
Logs in over the serial getty as herizon/herizon (if needed), runs each
command, and prints everything the guest sent. Idempotent: reuses an
existing login when the shell prompt is already visible.
"""
import socket
import sys
import time

HOST, PORT = "127.0.0.1", 5001


def read_available(sock, timeout=1.0):
    sock.settimeout(timeout)
    chunks = []
    try:
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    except socket.timeout:
        pass
    return b"".join(chunks)


def main(commands):
    out = []
    sock = socket.create_connection((HOST, PORT), timeout=15)
    with sock:
        time.sleep(1.0)
        buf = read_available(sock, 3.0)
        out.append(buf)
        text = buf.decode("utf-8", "replace")
        if "login:" in text.splitlines()[-3:] or text.rstrip().endswith("login:"):
            sock.sendall(b"herizon\r")
            time.sleep(1.0)
            out.append(read_available(sock, 3.0))
            sock.sendall(b"herizon\r")
            time.sleep(2.0)
            out.append(read_available(sock, 3.0))
        for cmd in commands:
            sock.sendall(cmd.encode() + b"\r")
            time.sleep(2.5)
            out.append(read_available(sock, 4.0))
    blob = b"".join(out).decode("utf-8", "replace")
    print(blob[-12000:])


if __name__ == "__main__":
    main(sys.argv[1:])
