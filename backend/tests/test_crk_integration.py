"""Integrasi Yang baru + Log aktivitas di PID Dashboard."""
import os
import tempfile

os.environ["USE_MOCK_DB"] = "true"
os.environ["ENABLE_SCHEDULER"] = "false"
os.environ.setdefault("UPLOAD_DIR", tempfile.mkdtemp())
os.environ.setdefault("BACKUP_DIR", tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

from app import db as dbmod  # noqa: E402
from app.main import app  # noqa: E402


def test_login_logout_logged_and_access():
    dbmod.reset_mock_db()
    with TestClient(app) as c:
        head = c.post("/api/auth/register", json={"name": "Handry", "role": "pid_head", "email": "h@citarasakuliner.com",
                                                  "phone": "081234567890", "pin": "1111"}).json()
        hh = {"Authorization": "Bearer " + head["token"]}
        c.put("/api/settings", headers=hh, json={"registrationMode": "open"})
        st = c.post("/api/auth/register", json={"name": "Sinta", "role": "pid_staff", "email": "s@citarasakuliner.com",
                                                "phone": "081234567891", "pin": "2222"}).json()
        sid = st["member"]["id"]
        assert c.post("/api/auth/login", json={"memberId": sid, "pin": "9999"}).status_code == 401
        t = c.post("/api/auth/login", json={"memberId": sid, "pin": "2222"}).json()["token"]
        sh = {"Authorization": "Bearer " + t}
        assert c.post("/api/crk/view", json={"page": "/proyek"}, headers=sh).status_code == 200
        assert c.get("/api/crk/activity", headers=sh).status_code == 403
        c.post("/api/auth/logout", headers=sh)
        rows = c.get("/api/crk/activity", headers=hh).json()
        got = {(r["user"], r["kind"]) for r in rows}
        assert {("Sinta", "gagal masuk"), ("Sinta", "masuk"), ("Sinta", "halaman"), ("Sinta", "keluar")} <= got
        assert c.get("/api/crk/config", headers=hh).json()["is_admin"] is True
        assert c.get("/api/crk/updates", headers=hh).json()["unread"] == 2
