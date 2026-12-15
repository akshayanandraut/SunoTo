"""Capture an explicitly reviewed SunoTo projection in one read-only snapshot."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from uuid import UUID

PROJECT = "mybjgljylmcweeprhhlw"
POOLER = "aws-0-ap-northeast-1.pooler.supabase.com"
ACCOUNT = "d765117089c48868f64cd0d0c682732f"
RADIO = "sunoto-radio"
ARCHIVE = "sunoto-private-capture"
SOURCE_DIGEST = "9c2ad1b27af8ac01ce3e43655b698f99793d28fe5428bced998db5ffb811494d"
TIMELINE = "00000002"
REPOSITORY = "akshayanandraut/SunoTo"
ROOT = Path(__file__).resolve().parent
MAX_DB_BYTES = 128 * 1024 * 1024
MAX_OBJECT_BYTES = 256 * 1024 * 1024
MAX_MEDIA_BYTES = 8 * 1024 * 1024 * 1024
MAX_MEDIA_OBJECTS = 2_000
IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
ETAG = re.compile(r'"[0-9a-f]{32}(?:-[1-9][0-9]{0,4})?"\Z')
CATALOG = """
SELECT n.nspname, c.relname,
       json_agg(json_build_array(a.attname, pg_catalog.format_type(a.atttypid,a.atttypmod),
                                a.attnotnull) ORDER BY a.attnum)
  FROM pg_catalog.pg_class AS c
  JOIN pg_catalog.pg_namespace AS n ON n.oid=c.relnamespace
  JOIN pg_catalog.pg_attribute AS a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
 WHERE n.nspname IN ('public','grasany_ops') AND c.relkind IN ('r','p')
 GROUP BY 1,2 ORDER BY 1,2
"""
IDENTITY = """
SELECT pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to('sunoto-postgres-system-v1','UTF8')
           || pg_catalog.decode('00','hex')
           || pg_catalog.convert_to((pg_catalog.pg_control_system()).system_identifier::text,'UTF8')),'hex'),
       substring(pg_catalog.pg_walfile_name(pg_catalog.pg_current_wal_insert_lsn()) for 8),
       current_database(), current_user, current_setting('server_version_num')::int / 10000,
       current_setting('server_encoding'), pg_catalog.pg_is_in_recovery(),
       current_setting('transaction_read_only'), current_setting('transaction_isolation')
"""


class CaptureError(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise CaptureError(message)


def quote(name):
    require(type(name) is str and IDENTIFIER.fullmatch(name), "scope_invalid")
    return f'"{name}"'


def data_hash(value):
    return hashlib.sha256(value).hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def read_scope():
    raw = (ROOT / "sunoto-capture-scope.json").read_bytes()
    scope = json.loads(raw)
    require(scope["format"] == "sunoto-pg17-column-scope-v1" and scope["project"] == PROJECT,
            "scope_invalid")
    tables = scope["tables"]
    require(len(tables) == 60 and len({(t["schema"], t["table"]) for t in tables}) == 60,
            "scope_invalid")
    for table in tables:
        columns = [column[0] for column in table["catalog"]]
        require(len(columns) == len(set(columns)) and set(table["excluded"]) <= set(columns),
                "scope_invalid")
        for name in (table["schema"], table["table"], *columns):
            quote(name)
    return tables, data_hash(raw)


class CsvWriter:
    def __init__(self, compressed):
        self.compressed = compressed
        self.size = 0

    def write(self, text):
        data = text.encode("utf-8") if isinstance(text, str) else text
        self.size += len(data)
        require(self.size <= MAX_DB_BYTES, "database_budget_exceeded")
        self.compressed.write(data)


def file_fingerprint(path):
    with path.open("rb") as file:
        return path.stat().st_size, hashlib.file_digest(file, "sha256").hexdigest()


def export_relation(cursor, workspace, name, relation, columns):
    path = workspace / f"{name}.csv.gz"
    select = f"SELECT {','.join(quote(column) for column in columns)} FROM {relation}"
    cursor.execute(f"SELECT count(*) FROM {relation}")
    count, = cursor.fetchone()
    require(type(count) is int and 0 <= count <= 1_000_000, "database_budget_exceeded")
    with path.open("xb") as output, gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as zipped:
        writer = CsvWriter(zipped)
        cursor.copy_expert(f"COPY ({select}) TO STDOUT WITH (FORMAT CSV, HEADER true, ENCODING 'UTF8')", writer)
    size, digest = file_fingerprint(path)
    return {"name": name, "columns": columns, "rows": count, "bytes": size, "sha256": digest,
            "uncompressed_bytes": writer.size}


def capture_database(connection, workspace, tables, expected_identity=(
        SOURCE_DIGEST, TIMELINE, "postgres", "postgres", 17, "UTF8", False, "on", "repeatable read")):
    connection.set_session(isolation_level="REPEATABLE READ", readonly=True)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL search_path = pg_catalog, public, extensions")
            cursor.execute("SET LOCAL timezone = 'UTC'")
            cursor.execute("SET LOCAL datestyle = 'ISO, YMD'")
            cursor.execute("SET LOCAL intervalstyle = 'iso_8601'")
            cursor.execute("SET LOCAL row_security = off")
            cursor.execute(IDENTITY)
            require(cursor.fetchone() == expected_identity, "source_identity_unconfirmed")
            cursor.execute(CATALOG)
            require(cursor.fetchall() == [(t["schema"], t["table"], t["catalog"]) for t in tables],
                    "source_catalog_changed")
            cursor.execute("SELECT now(), (SELECT count(*) FROM storage.buckets),"
                           " (SELECT count(*) FROM storage.objects)")
            captured_at, buckets, objects = cursor.fetchone()
            require((buckets, objects) == (0, 0), "supabase_storage_scope_changed")
            cursor.execute("""SELECT EXISTS (
                SELECT 1 FROM pg_catalog.pg_attribute AS id
                JOIN pg_catalog.pg_index AS k ON k.indrelid=id.attrelid
                 AND k.indisprimary AND k.indnkeyatts=1 AND k.indkey[0]=id.attnum
                WHERE id.attrelid='auth.users'::regclass AND id.attname='id'
                  AND id.atttypid='uuid'::regtype AND id.attnotnull AND NOT id.attisdropped
            )""")
            require(cursor.fetchone() == (True,), "auth_identifier_scope_changed")
            cursor.execute("SELECT storage_key, artwork_key FROM public.radio_tracks")
            refs = {value for row in cursor for value in row if value is not None}
            require(all(type(key) is str and 0 < len(key.encode()) <= 1024 for key in refs),
                    "radio_reference_unconfirmed")
            receipts = []
            total = 0
            for table in tables:
                relation = quote(table["schema"]) + "." + quote(table["table"])
                name = table["schema"] + "." + table["table"]
                columns = [column[0] for column in table["catalog"] if column[0] not in table["excluded"]]
                receipt = export_relation(cursor, workspace, name, relation, columns)
                total += receipt["uncompressed_bytes"]
                require(total <= MAX_DB_BYTES, "database_budget_exceeded")
                receipts.append(receipt)
            auth = export_relation(cursor, workspace, "auth.users-link-ids", '"auth"."users"', ["id"])
            require(total + auth["uncompressed_bytes"] <= MAX_DB_BYTES, "database_budget_exceeded")
            return {"snapshot_at_utc": captured_at.isoformat(), "application": receipts,
                    "auth_link_ids": auth, "supabase_objects": 0}, refs
    finally:
        connection.rollback()


class R2:
    def __init__(self, executable, bucket, key, secret):
        require(bucket in (RADIO, ARCHIVE) and key and secret, "r2_authority_unavailable")
        self.executable, self.bucket = executable, bucket
        self.env = {"AWS_ACCESS_KEY_ID": key, "AWS_SECRET_ACCESS_KEY": secret,
                    "AWS_CONFIG_FILE": "/dev/null", "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
                    "AWS_EC2_METADATA_DISABLED": "true", "AWS_REQUEST_CHECKSUM_CALCULATION": "when_required",
                    "AWS_RESPONSE_CHECKSUM_VALIDATION": "when_required", "AWS_MAX_ATTEMPTS": "2",
                    "LC_ALL": "C.UTF-8", "PATH": os.defpath}
        self.endpoint = f"https://{ACCOUNT}.r2.cloudflarestorage.com"

    def _s3(self, action, *args):
        result = subprocess.run(
            [self.executable, "--no-cli-pager", "--no-cli-auto-prompt", "--no-paginate",
             "--region", "auto", "--output", "json", "--endpoint-url", self.endpoint,
             "--cli-connect-timeout", "5", "--cli-read-timeout", "45",
             "s3api", action, "--bucket", self.bucket, *args],
            env=self.env, capture_output=True, timeout=100, check=False,
        )
        require(result.returncode == 0 and len(result.stdout) <= 4 * 1024 * 1024, "r2_operation_unconfirmed")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def ready(self):
        self._s3("head-bucket")

    def inventory(self):
        require(self.bucket == RADIO, "r2_source_scope_wrong")
        objects, tokens = {}, set()
        cursor = []
        total = 0
        while True:
            page = self._s3("list-objects-v2", "--max-keys", "500", *cursor)
            for item in page.get("Contents", []):
                key, etag, size = item["Key"], item["ETag"], item["Size"]
                require(type(key) is str and 0 < len(key.encode()) <= 1024 and key not in objects
                        and type(etag) is str and ETAG.fullmatch(etag)
                        and type(size) is int and 0 <= size <= MAX_OBJECT_BYTES, "radio_inventory_invalid")
                objects[key] = (etag, size)
                total += size
                require(len(objects) <= MAX_MEDIA_OBJECTS and total <= MAX_MEDIA_BYTES, "media_budget_exceeded")
            if not page["IsTruncated"]:
                return objects
            token = page["NextContinuationToken"]
            require(type(token) is str and 0 < len(token) <= 4096 and token not in tokens,
                    "radio_inventory_invalid")
            tokens.add(token)
            require(len(tokens) < 20, "media_budget_exceeded")
            cursor = [f"--continuation-token={token}"]

    def download(self, key, etag, path):
        result = self._s3("get-object", f"--key={key}", "--if-match", etag, str(path))
        require(result.get("ETag") == etag, "r2_object_changed")
        return result

    def put_verified(self, key, path, expected):
        require(self.bucket == ARCHIVE, "r2_sink_scope_wrong")
        try:
            self._s3("put-object", "--key", key, "--body", str(path), "--if-none-match", "*",
                     "--content-type", "application/octet-stream")
        except (CaptureError, subprocess.TimeoutExpired):
            # Conditional PUT may already have committed. Resolve only by exact readback.
            pass
        head = self._s3("head-object", "--key", key)
        etag = head.get("ETag")
        require(type(etag) is str and ETAG.fullmatch(etag)
                and head.get("ContentLength") == expected[0], "r2_receipt_unconfirmed")
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            readback = Path(directory) / "readback"
            self.download(key, etag, readback)
            require(file_fingerprint(readback) == expected, "r2_receipt_unconfirmed")


def archive_media(source, sink, prefix, workspace, refs, before_snapshot=None):
    inventory = source.inventory()
    require(before_snapshot is None or inventory == before_snapshot, "radio_inventory_changed")
    require(refs <= inventory.keys(), "radio_reference_not_in_inventory")
    receipts = []
    path = workspace / "radio-object"
    for key, (etag, expected_size) in sorted(inventory.items()):
        metadata = source.download(key, etag, path)
        size, digest = file_fingerprint(path)
        require(size == expected_size, "radio_object_length_changed")
        destination = f"{prefix}/radio/{data_hash(key.encode('utf-8'))}"
        sink.put_verified(destination, path, (size, digest))
        receipts.append({"source_key": key, "archive_key": destination, "source_etag": etag,
                         "bytes": size, "sha256": digest, "content_type": metadata.get("ContentType")})
        path.unlink()
    require(source.inventory() == inventory, "radio_inventory_changed")
    return receipts


def runtime_scope(env):
    expected = {
        "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_REPOSITORY_ID": "1345595016",
        "GITHUB_REPOSITORY_OWNER_ID": "16624767", "GITHUB_ACTOR_ID": "16624767",
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1", "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/.github/workflows/sunoto-private-source-capture.yml@refs/heads/main",
    }
    require(all(env.get(key) == value for key, value in expected.items()), "workflow_context_refused")
    sha = env.get("GITHUB_SHA", "")
    require(re.fullmatch(r"[a-f0-9]{40}", sha) and sha == env.get("SUNOTO_CAPTURE_REVISION")
            and sha == env.get("GITHUB_WORKFLOW_SHA"), "workflow_revision_refused")
    generation = env["SUNOTO_CAPTURE_GENERATION"]
    require(str(UUID(generation)) == generation, "generation_invalid")
    return generation, sha


def run(env):
    from psycopg2 import connect

    generation, revision = runtime_scope(env)
    tables, scope_hash = read_scope()
    runner_temp = Path(env["RUNNER_TEMP"]).resolve(strict=True)
    aws = shutil.which("aws")
    require(aws and runner_temp.is_dir(), "runner_unavailable")
    radio = R2(aws, RADIO, env["SUNOTO_RADIO_R2_KEY_ID"], env["SUNOTO_RADIO_R2_SECRET"])
    sink = R2(aws, ARCHIVE, env["SUNOTO_ARCHIVE_R2_KEY_ID"], env["SUNOTO_ARCHIVE_R2_SECRET"])
    require(radio.env["AWS_ACCESS_KEY_ID"] != sink.env["AWS_ACCESS_KEY_ID"], "r2_authorities_overlap")
    sink.ready()
    radio_before_snapshot = radio.inventory()
    prefix = f"captures/{generation}"
    with tempfile.TemporaryDirectory(prefix="sunoto-private-capture-", dir=runner_temp) as directory:
        workspace = Path(directory)
        ca = workspace / "source-ca.pem"
        pem = env["SUNOTO_SOURCE_CA_PEM"].encode()
        require(len(pem) <= 32768 and data_hash(pem) == env["SUNOTO_SOURCE_CA_SHA256"], "source_ca_unconfirmed")
        ca.write_bytes(pem)
        connection = connect(host=POOLER, port=5432, dbname="postgres", user=f"postgres.{PROJECT}",
                             password=env["SUNOTO_SOURCE_DB_PASSWORD"], sslmode="verify-full",
                             sslrootcert=str(ca), ssl_min_protocol_version="TLSv1.2", gssencmode="disable",
                             require_auth="scram-sha-256,password,md5", connect_timeout=5,
                             options="-c statement_timeout=30000 -c lock_timeout=1500 -c default_transaction_read_only=on")
        try:
            require(connection.info.ssl_in_use, "source_tls_unconfirmed")
            database, radio_references = capture_database(connection, workspace, tables)
        finally:
            connection.close()
        for section in [*database["application"], database["auth_link_ids"]]:
            name = f'{section["name"]}.csv.gz'
            private_key = f"{prefix}/database/{name}"
            sink.put_verified(private_key, workspace / name, (section["bytes"], section["sha256"]))
            section["archive_key"] = private_key
        media = archive_media(radio, sink, prefix, workspace, radio_references, radio_before_snapshot)
        manifest = {
            "format": "sunoto-private-source-capture-v1", "generation": generation, "project": PROJECT,
            "revision": revision, "scope_sha256": scope_hash, "source_timeline": TIMELINE,
            "database": database, "radio": media, "database_and_objects_atomically_consistent": False,
        }
        raw = json_bytes(manifest)
        path = workspace / "manifest.json"
        path.write_bytes(raw)
        sink.put_verified(f"{prefix}/manifest.json", path, (len(raw), data_hash(raw)))
        return {"state": "sunoto_private_projection_archived", "generation": generation,
                "manifest_sha256": data_hash(raw)}


def main():
    os.umask(0o077)
    try:
        receipt = run(os.environ)
    except Exception:
        print('{"state":"sunoto_private_capture_unconfirmed"}', flush=True)
        return 1
    print(json.dumps(receipt, separators=(",", ":")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
