"""Copy the test database into a throwaway schema and drop it.

Uses DB_NAME (default db). Never reads or writes a database named vera_erp.
The drill database is created, checked, and dropped in the same run.
"""

import os
import re
import sys

import pymysql

_NAME = re.compile(r"^[A-Za-z0-9_]+$")


def _ident(name):
    if not _NAME.fullmatch(name or ""):
        raise SystemExit("Unexpected database identifier.")
    return "`%s`" % name


def _settings():
    return {
        "source": os.environ.get("DB_NAME", "db"),
        "drill": os.environ.get("DRILL_DB_NAME", "vera_restore_drill"),
        "host": os.environ.get("DB_HOST", "db"),
        "port": int(os.environ.get("DB_PORT", "3306")),
        "user": os.environ.get("DRILL_DB_USER", os.environ.get("DB_USER", "root")),
        "password": os.environ.get("DRILL_DB_PASSWORD", os.environ.get("DB_PASSWORD", "root")),
    }


def _connect(settings):
    return pymysql.connect(
        host=settings["host"],
        port=settings["port"],
        user=settings["user"],
        password=settings["password"],
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )


def run_drill():
    settings = _settings()
    source = settings["source"]
    drill = settings["drill"]
    if source == "vera_erp" or drill == "vera_erp" or drill == source:
        raise SystemExit("Refusing to dump or replace vera_erp.")
    if not _NAME.fullmatch(source) or not _NAME.fullmatch(drill):
        raise SystemExit("Database names must be plain identifiers.")
    conn = _connect(settings)
    cur = conn.cursor()
    try:
        cur.execute("CREATE DATABASE IF NOT EXISTS %s" % _ident(drill))
        cur.execute(
            """
            SELECT TABLE_NAME AS name
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE'
            ORDER BY TABLE_NAME
            """,
            (source,),
        )
        tables = [row["name"] for row in cur.fetchall()]
        if not tables:
            raise SystemExit("Source database has no tables.")
        cur.execute("SET FOREIGN_KEY_CHECKS=0")
        for name in tables:
            if not _NAME.fullmatch(name):
                raise SystemExit("Unexpected table name.")
            cur.execute("SHOW CREATE TABLE %s.%s" % (_ident(source), _ident(name)))
            row = cur.fetchone()
            create_sql = row.get("Create Table") or list(row.values())[-1]
            cur.execute("DROP TABLE IF EXISTS %s.%s" % (_ident(drill), _ident(name)))
            cur.execute("USE %s" % _ident(drill))
            cur.execute(create_sql)
            cur.execute(
                "INSERT INTO %s.%s SELECT * FROM %s.%s"
                % (_ident(drill), _ident(name), _ident(source), _ident(name))
            )
        cur.execute(
            """
            SELECT COUNT(*) AS c
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE'
            """,
            (drill,),
        )
        restored = int(cur.fetchone()["c"] or 0)
        if restored != len(tables):
            raise SystemExit("Restored %s tables, expected %s." % (restored, len(tables)))
        cur.execute("SELECT COUNT(*) AS c FROM %s.tenants" % _ident(drill))
        print("Restore drill ok: %s tables from %s into %s" % (restored, source, drill))
        return restored
    finally:
        try:
            cur.execute("DROP DATABASE IF EXISTS %s" % _ident(drill))
        finally:
            cur.close()
            conn.close()


if __name__ == "__main__":
    try:
        run_drill()
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        raise
