#!/usr/bin/env python3
"""Certbot hook: this server answers the DNS check for its own <ip>.sslip.io name.

sslip.io sends questions about _acme-challenge.<ip>.sslip.io to <ip> itself, so a certificate
needs neither a domain nor ports 80/443. UDP 53 is open only while a certificate is issued.
Usage: acme_dns.py auth <ip> | cleanup   (certbot sets the CERTBOT_* variables)
"""
import os
import signal
import socket
import struct
import subprocess
import sys


def answer(query: bytes, name: str, value: str) -> bytes | None:
    """Reply to one DNS question; anything but our own name is refused."""
    if len(query) < 17 or query[2] & 0x80 or query[4:6] != b"\0\1":
        return None
    labels, pos = [], 12
    while pos < len(query) and query[pos]:
        size = query[pos]
        labels.append(query[pos + 1:pos + 1 + size])
        pos += size + 1
    question = query[12:pos + 5]
    if len(question) != pos - 7:
        return None
    ours = b".".join(labels).lower() == name.lower().encode()
    text = value.encode()
    record = b""
    if ours and question[-4:] == struct.pack("!HH", 16, 1):  # TXT, IN
        record = b"\xc0\x0c" + struct.pack("!HHIHB", 16, 1, 0, len(text) + 1, len(text)) + text
    flags = 0x8400 | (query[2] & 1) << 8 | (0 if ours else 5)
    return query[:2] + struct.pack("!HHHHH", flags, 1, 1 if record else 0, 0, 0) + question + record


def main() -> None:
    action = sys.argv[1]
    if action == "cleanup":
        os.kill(int(os.environ["CERTBOT_AUTH_OUTPUT"]), signal.SIGTERM)
        return
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if action == "auth":
        sock.bind((sys.argv[2], int(os.environ.get("ACME_DNS_PORT", 53))))
        sock.set_inheritable(True)
        # certbot reads this output until it closes, and hands it back to cleanup.
        server = subprocess.Popen([sys.executable, __file__, "serve", str(sock.fileno())], pass_fds=[sock.fileno()],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        print(server.pid)
        return
    sock = socket.socket(fileno=int(sys.argv[2]))
    while True:
        query, sender = sock.recvfrom(512)
        reply = answer(query, "_acme-challenge." + os.environ["CERTBOT_DOMAIN"], os.environ["CERTBOT_VALIDATION"])
        if reply:
            sock.sendto(reply, sender)


if __name__ == "__main__":
    main()
