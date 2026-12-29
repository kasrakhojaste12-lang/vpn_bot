"""deploy/backup.sh with a fake curl: what is sent to Telegram, and what happens when sending fails."""
import gzip
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "backup.sh"
FAKE_CURL = """#!/usr/bin/env bash
cat > "$OUT/stdin"; printf '%s\\n' "$@" > "$OUT/args"
for a in "$@"; do case "$a" in document=@*) cp "${a#document=@}" "$OUT/sent.db.gz";; esac; done
echo '{"ok":false,"description":"chat not found"}'; exit "$CURL_EXIT"
"""


@unittest.skipUnless(shutil.which("sqlite3") and shutil.which("bash"), "needs bash and sqlite3")
class BackupScriptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "out"
        self.bot = Path(tmp.name) / "shop"
        for folder in (self.out, self.bot / "bin", self.bot / "data"):
            folder.mkdir(parents=True)
        shutil.copy(SCRIPT, self.bot / "bin" / "backup.sh")
        curl = self.out / "curl"
        curl.write_text(FAKE_CURL)
        curl.chmod(0o755)
        db = sqlite3.connect(self.bot / "data" / "vpnbot.db")
        db.execute("CREATE TABLE users (id INTEGER)")
        db.execute("INSERT INTO users VALUES (42)")
        db.commit()
        db.close()

    def run_backup(self, extra="", curl_exit=0):
        (self.bot / ".env").write_text("BOT_TOKEN=shop-secret\n" + extra)
        env = {**os.environ, "PATH": f"{self.out}:{os.environ['PATH']}", "OUT": str(self.out),
               "CURL_EXIT": str(curl_exit)}
        return subprocess.run(["bash", str(self.bot / "bin" / "backup.sh")], env=env, capture_output=True, text=True)

    def archives(self):
        return list((self.bot / "backups").glob("shop-*.tar.gz"))

    def test_sends_only_the_database_and_hides_the_token(self):
        result = self.run_backup("BACKUP_BOT_TOKEN=1:tok\nBACKUP_CHAT_ID=77\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        restored = self.out / "restored.db"
        restored.write_bytes(gzip.decompress((self.out / "sent.db.gz").read_bytes()))
        db = sqlite3.connect(restored)
        self.assertEqual(db.execute("SELECT id FROM users").fetchall(), [(42,)])
        db.close()
        args = (self.out / "args").read_text()
        self.assertIn("chat_id=77", args)
        self.assertNotIn("1:tok", args)
        self.assertIn("bot1:tok/sendDocument", (self.out / "stdin").read_text())
        self.assertEqual(len(self.archives()), 1)

    def test_failed_send_is_reported_and_keeps_the_server_copy(self):
        result = self.run_backup("BACKUP_BOT_TOKEN=1:tok\nBACKUP_CHAT_ID=77\n", curl_exit=22)
        self.assertEqual(result.returncode, 1)
        self.assertIn("chat not found", result.stderr)
        self.assertNotIn("1:tok", result.stderr + result.stdout)
        self.assertEqual(len(self.archives()), 1)

    def test_without_a_backup_bot_nothing_is_sent(self):
        self.assertEqual(self.run_backup().returncode, 0)
        self.assertFalse((self.out / "args").exists())
        self.assertEqual(len(self.archives()), 1)


if __name__ == "__main__":
    unittest.main()
