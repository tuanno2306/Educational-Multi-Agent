import os
import secrets
import unittest
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row

from app.migrate import LOCAL_DATABASE_URL, is_local, migrate


def _replace_dbname(url: str, db_name: str) -> str:
    if "://" in url:
        parts = urlsplit(url)
        return urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", parts.query, parts.fragment))
    params = conninfo_to_dict(url)
    params["dbname"] = db_name
    return make_conninfo(**params)


class DatabaseTestCase(unittest.TestCase):
    database_url: str

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        admin_url = os.environ.get("TEST_DATABASE_URL") or LOCAL_DATABASE_URL
        if not is_local(admin_url):
            raise RuntimeError("TEST_DATABASE_URL phải trỏ tới Postgres cục bộ.")

        db_name = f"eduagent_test_{secrets.token_hex(6)}"
        try:
            with psycopg.connect(admin_url, autocommit=True) as conn:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        except psycopg.OperationalError as exc:
            raise unittest.SkipTest("Cần chạy: docker compose -f compose.dev.yaml up -d") from exc

        cls._admin_database_url = admin_url
        cls._test_db_name = db_name
        cls.addClassCleanup(cls._drop_test_database)

        cls.database_url = _replace_dbname(admin_url, db_name)
        migrate(cls.database_url)

    @classmethod
    def _drop_test_database(cls) -> None:
        db_name = cls.__dict__.get("_test_db_name")
        admin_url = cls.__dict__.get("_admin_database_url")
        if not db_name or not admin_url:
            return
        cls._test_db_name = None
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(db_name)
                )
            )

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls._drop_test_database()
        finally:
            super().tearDownClass()

    def connect(self) -> psycopg.Connection[dict[str, Any]]:
        return psycopg.connect(self.database_url, row_factory=dict_row)
