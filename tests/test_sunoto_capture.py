import gzip
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import capture_sunoto as capture


class FakeRadio:
    def __init__(self, changed=False):
        self.calls = 0
        self.changed = changed
        self.etag = '"' + 'a' * 32 + '"'

    def inventory(self):
        self.calls += 1
        if self.changed and self.calls > 1:
            return {}
        return {"private/source key": (self.etag, 3)}

    def download(self, key, etag, path):
        assert key == "private/source key" and etag == self.etag
        path.write_bytes(b"abc")
        return {"ContentType": "audio/mpeg"}


class FakeArchive:
    def __init__(self):
        self.receipts = []

    def put_verified(self, key, path, expected):
        assert capture.file_fingerprint(path) == expected
        self.receipts.append(key)


class R2Replay(capture.R2):
    def __init__(self, value):
        super().__init__("/usr/bin/false", capture.ARCHIVE, "synthetic-key", "synthetic-secret")
        self.value = value
        self.requests = []
        self.etag = '"' + 'a' * 32 + '"'

    def _s3(self, action, *args):
        self.requests.append((action, list(args)))
        if action == "put-object":
            raise capture.CaptureError("fixture_lost_response")
        if action == "head-object":
            return {"ContentLength": len(self.value), "ETag": self.etag}
        if action == "get-object":
            Path(args[-1]).write_bytes(self.value)
            return {"ETag": self.etag}
        raise AssertionError(action)


class CaptureTests(unittest.TestCase):
    def test_scope_is_complete_and_deliberate_exclusions_are_present(self):
        tables, _ = capture.read_scope()
        self.assertEqual(len(tables), 60)
        self.assertIn("value", next(r for r in tables if r["table"] == "app_config")["excluded"])
        self.assertIn("metadata", next(r for r in tables if r["table"] == "wallet_ledger")["excluded"])
        self.assertEqual(next(r for r in tables if r["table"] == "grasany_identity_links")["excluded"], [])

    def test_radio_archive_hashes_the_sink_path_and_detects_a_changed_listing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = FakeArchive()
            manifest = capture.archive_media(FakeRadio(), target, "captures/test", root, {"private/source key"})
            self.assertEqual(manifest[0]["sha256"], capture.data_hash(b"abc"))
            self.assertNotIn("private/source key", target.receipts[0])
            with self.assertRaisesRegex(capture.CaptureError, "radio_inventory_changed"):
                capture.archive_media(FakeRadio(changed=True), FakeArchive(), "captures/test", root, set())
            with self.assertRaisesRegex(capture.CaptureError, "radio_reference_not_in_inventory"):
                capture.archive_media(FakeRadio(), FakeArchive(), "captures/test", root, {"missing"})

    def test_r2_unknown_put_reconciles_once_and_same_length_wrong_bytes_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic"
            path.write_bytes(b"abc")
            target = R2Replay(b"abc")
            target.put_verified("captures/test/synthetic", path, capture.file_fingerprint(path))
            self.assertEqual([row[0] for row in target.requests], ["put-object", "head-object", "get-object"])
            self.assertIn("--if-none-match", target.requests[0][1])
            with self.assertRaisesRegex(capture.CaptureError, "r2_receipt_unconfirmed"):
                R2Replay(b"xyz").put_verified("captures/test/synthetic", path, capture.file_fingerprint(path))


@unittest.skipUnless(os.getenv("SUNOTO_NATIVE_PG_BIN"), "isolated native PostgreSQL fixture")
class NativeCapture(unittest.TestCase):
    def setUp(self):
        from psycopg2 import connect

        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.root = Path(self.workspace.name)
        self.bin = Path(os.environ["SUNOTO_NATIVE_PG_BIN"])
        self.log = self.root / "pg.log"
        self.data = self.root / "db"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.command("initdb", "-D", str(self.data), "-A", "trust", "-U", "postgres", "--no-locale", "--encoding=UTF8")
        self.command("pg_ctl", "-D", str(self.data), "-l", str(self.log),
                     "-o", f"-c listen_addresses=127.0.0.1 -p {self.port} -c unix_socket_directories=''", "-w", "start")
        self.addCleanup(self.command, "pg_ctl", "-D", str(self.data), "-m", "immediate", "-w", "stop")
        self.con = connect(host="127.0.0.1", port=self.port, dbname="postgres", user="postgres")
        self.addCleanup(self.con.close)
        with self.con, self.con.cursor() as cursor:
            cursor.execute("""
                CREATE SCHEMA auth;
                CREATE SCHEMA storage;
                CREATE TABLE storage.objects(id integer);
                CREATE TABLE storage.buckets(id integer);
                CREATE TABLE auth.users(id uuid PRIMARY KEY, refresh_token text);
                CREATE TABLE public.radio_tracks(id integer NOT NULL, storage_key text, artwork_key text, private_token text);
                INSERT INTO auth.users VALUES ('20000000-0000-4000-8000-000000000001','fixture-auth-secret');
                INSERT INTO public.radio_tracks VALUES (1,'album/key',NULL,'fixture-radio-secret');
            """)
            cursor.execute(capture.CATALOG)
            self.tables = [{"schema": s, "table": t, "catalog": columns, "excluded": ["private_token"]}
                           for s, t, columns in cursor.fetchall()]
        self.con.set_session(isolation_level="REPEATABLE READ", readonly=True)
        with self.con, self.con.cursor() as cursor:
            cursor.execute(capture.IDENTITY)
            self.identity = cursor.fetchone()

    def command(self, program, *args):
        subprocess.run([str(self.bin / program), *args], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True)

    def test_real_repeatable_read_projection_excludes_source_credentials(self):
        result, refs = capture.capture_database(self.con, self.root, self.tables, self.identity)
        self.assertEqual(refs, {"album/key"})
        self.assertEqual(result["application"][0]["rows"], 1)
        radio = gzip.decompress((self.root / "public.radio_tracks.csv.gz").read_bytes())
        auth = gzip.decompress((self.root / "auth.users-link-ids.csv.gz").read_bytes())
        self.assertEqual(radio, b"id,storage_key,artwork_key\n1,album/key,\n")
        self.assertEqual(auth, b"id\n20000000-0000-4000-8000-000000000001\n")
        self.assertEqual(self.con.get_transaction_status(), 0)
        wrong = ("0" * 64, *self.identity[1:])
        with self.assertRaisesRegex(capture.CaptureError, "source_identity_unconfirmed"):
            capture.capture_database(self.con, self.root, self.tables, wrong)


if __name__ == "__main__":
    unittest.main()
