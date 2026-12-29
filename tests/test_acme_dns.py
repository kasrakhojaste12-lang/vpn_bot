import struct
import unittest

from deploy.acme_dns import answer

NAME = "_acme-challenge.192-0-2-1.sslip.io"


def ask(name, kind=16):
    labels = b"".join(bytes([len(p)]) + p.encode() for p in name.split("."))
    return b"\x12\x34\x01\x00\0\1\0\0\0\0\0\0" + labels + b"\0" + struct.pack("!HH", kind, 1)


class AcmeDnsTest(unittest.TestCase):
    def test_only_our_name_is_answered(self):
        # Let's Encrypt mixes letter case and expects the question back exactly as sent.
        query = ask("_ACME-challenge.192-0-2-1.SSLIP.io")
        reply = answer(query, NAME, "token")
        self.assertTrue(reply.startswith(b"\x12\x34\x85\x00\0\1\0\1") and query[12:] in reply)
        self.assertTrue(reply.endswith(b"\0\x06\x05token"))
        self.assertEqual(answer(ask(NAME, 1), NAME, "token")[2:8], b"\x85\x00\0\1\0\0")  # exists, no address
        refused = answer(ask("example.com"), NAME, "token")
        self.assertEqual((refused[3] & 15, b"token" in refused), (5, False))

    def test_broken_packets_are_ignored(self):
        query = ask(NAME)
        for packet in [query[:n] for n in range(len(query))] + [reply_bit(query), b"\xff" * 40]:
            self.assertIsNone(answer(packet, NAME, "token"), packet)


def reply_bit(query):
    return query[:2] + b"\x81" + query[3:]
