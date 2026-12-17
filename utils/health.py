import os
import shutil
import socket

from db import get_db_connection


def check_db():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT 1 AS ok")
        cur.fetchone()
        return "up"
    finally:
        cur.close()
        conn.close()


def check_mail():
    host = (os.environ.get("MAIL_SERVER") or "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(os.environ.get("MAIL_PORT") or 1025)
    except (TypeError, ValueError):
        port = 1025
    try:
        with socket.create_connection((host, port), timeout=1):
            return "up"
    except OSError:
        return "down"


def check_disk(path=None):
    usage = shutil.disk_usage(path or os.getcwd())
    free_mb = int(usage.free / (1024 * 1024))
    return {"free_mb": free_mb, "status": "up" if free_mb >= 50 else "low"}


def health_report():
    report = {"db": "down", "mail": "down", "disk": "down", "disk_free_mb": 0}
    try:
        report["db"] = check_db()
    except Exception:
        report["db"] = "down"
    report["mail"] = check_mail()
    try:
        disk = check_disk()
        report["disk"] = disk["status"]
        report["disk_free_mb"] = disk["free_mb"]
    except Exception:
        report["disk"] = "down"
    healthy = report["db"] == "up" and report["disk"] == "up"
    report["status"] = "ok" if healthy else "degraded"
    return report, 200 if healthy else 503
