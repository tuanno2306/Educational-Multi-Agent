import argparse
import re
import sys
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict

LOCAL_DATABASE_URL = "postgresql://eduagent:eduagent@127.0.0.1:5434/eduagent"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
ADVISORY_LOCK_KEY = 735412091
MIGRATION_FILE_RE = re.compile(r"^(\d{3})_.+\.sql$")

BACKEND_DIR = Path(__file__).resolve().parent.parent
BASELINE_FILE = BACKEND_DIR / "schema" / "baseline.sql"
SEED_FILE = BACKEND_DIR / "schema" / "seed_ability_tree.sql"
DEFAULT_MIGRATIONS_DIR = BACKEND_DIR / "migrations"


def is_local(url: str) -> bool:
    if not url:
        return False
    try:
        params = conninfo_to_dict(url)
    except Exception:
        return False
    if params.get("service"):
        return False
    raw_host = params.get("host")
    if not raw_host:
        return False
    hosts = [part.strip().lower() for part in str(raw_host).split(",")]
    if not hosts or any(host not in LOCAL_HOSTS for host in hosts):
        return False
    raw_hostaddr = params.get("hostaddr")
    if raw_hostaddr is not None and str(raw_hostaddr) != "":
        addrs = [part.strip().lower() for part in str(raw_hostaddr).split(",")]
        if not addrs or any(addr not in LOCAL_HOSTS for addr in addrs):
            return False
    return True


def _discover_migrations(migrations_dir: Path) -> list[tuple[str, Path]]:
    if not migrations_dir.exists():
        return []
    seen: dict[str, str] = {}
    items: list[tuple[str, Path]] = []
    for path in sorted(migrations_dir.iterdir(), key=lambda p: p.name):
        if not path.is_file():
            continue
        match = MIGRATION_FILE_RE.match(path.name)
        if not match:
            continue
        version = match.group(1)
        if version in seen:
            raise ValueError(
                f"Trùng số thứ tự migration {version}: {seen[version]} và {path.name}"
            )
        seen[version] = path.name
        items.append((version, path))
    return items


def _ensure_migrations_table(conn: psycopg.Connection) -> set[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS public.schema_migrations (
                version text PRIMARY KEY,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        cur.execute("ALTER TABLE public.schema_migrations ENABLE ROW LEVEL SECURITY")
        cur.execute("SELECT version FROM public.schema_migrations")
        return {row[0] for row in cur.fetchall()}


def _bootstrap_baseline(conn: psycopg.Connection, applied: set[str]) -> list[str]:
    if "001" in applied:
        return []
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s)", ("public.classrooms",))
        has_tables = cur.fetchone()[0] is not None
    with conn.transaction():
        with conn.cursor() as cur:
            if not has_tables:
                cur.execute(BASELINE_FILE.read_text(encoding="utf-8"))
                cur.execute(SEED_FILE.read_text(encoding="utf-8"))
            cur.execute(
                "INSERT INTO public.schema_migrations (version) VALUES (%s)",
                ("001",),
            )
    applied.add("001")
    return ["001"]


def migrate(
    url: str = LOCAL_DATABASE_URL,
    *,
    allow_remote: bool = False,
    migrations_dir: Path | str | None = None,
) -> list[str]:
    if not allow_remote and not is_local(url):
        raise ValueError(
            "Từ chối chạy migration trên cơ sở dữ liệu không phải cục bộ; "
            "truyền allow_remote=True hoặc --allow-remote để xác nhận."
        )
    target_dir = Path(migrations_dir) if migrations_dir is not None else DEFAULT_MIGRATIONS_DIR
    migrations = _discover_migrations(target_dir)

    with psycopg.connect(url, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_KEY,))
        try:
            applied = _ensure_migrations_table(conn)
            applied_now = _bootstrap_baseline(conn, applied)

            for version, path in migrations:
                if version == "001" or version in applied:
                    continue
                sql_text = path.read_text(encoding="utf-8")
                with conn.transaction():
                    with conn.cursor() as cur:
                        if sql_text.strip():
                            cur.execute(sql_text)
                        cur.execute(
                            "INSERT INTO public.schema_migrations (version) VALUES (%s)",
                            (version,),
                        )
                applied.add(version)
                applied_now.append(version)
            return applied_now
        finally:
            if not conn.closed:
                try:
                    with conn.cursor() as cur:
                        cur.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
                except psycopg.Error:
                    pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chạy migration cho cơ sở dữ liệu PostgreSQL.")
    parser.add_argument("--database-url", default=LOCAL_DATABASE_URL)
    parser.add_argument("--allow-remote", action="store_true")
    args = parser.parse_args(argv)
    try:
        applied = migrate(args.database_url, allow_remote=args.allow_remote)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if applied:
        print(f"Đã áp dụng migration: {', '.join(applied)}")
    else:
        print("Không có migration mới.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
