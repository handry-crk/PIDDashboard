"""Launch Board sync, vendor price history, post-launch scorecard, S3 storage."""
import json
import os
import tempfile
from datetime import date

os.environ.setdefault("USE_MOCK_DB", "true")
os.environ.setdefault("ENABLE_SCHEDULER", "false")
os.environ.setdefault("UPLOAD_DIR", tempfile.mkdtemp())
os.environ.setdefault("BACKUP_DIR", tempfile.mkdtemp())

import pytest
from fastapi.testclient import TestClient

from app import domain as D, db as dbmod, config, storage as ST, launchboard as LB, wa as WA
from app.main import app
from app import config as _cfg
_cfg.WA_ENABLED = True  # tests exercise the WhatsApp path unless a test turns it off

H = lambda t: {"Authorization": f"Bearer {t}"}


@pytest.fixture(scope="module")
def c():
    D.today = lambda: date(2026, 11, 10)
    dbmod.reset_mock_db()
    os.environ["WA_SYNC"] = "1"
    with TestClient(app) as client:
        yield client
    os.environ.pop("WA_SYNC", None)


def setup_project(c, th, cat="online_food", launch="2027-03-05", nama="OF Mar 2027"):
    p = c.post("/api/projects", headers=H(th), json={"nama": nama, "category": cat, "targetLaunch": launch,
                                                     "subType": ["Isian"] if cat == "varian_cimol" else []}).json()["project"]
    pid = p["id"]
    k = c.post("/api/kandidat", headers=H(th), json={"projectId": pid, "nama": "Chicken Pop"}).json()
    c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 2})
    c.put(f"/api/kandidat/{k['id']}/scores", headers=H(th), json={"scores": {x: 4 for x in ("market", "harga", "ops", "bahan", "diferensiasi")}})
    c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 3})
    c.post(f"/api/projects/{pid}/skip", headers=H(th), json={"reason": "a"})
    c.post(f"/api/projects/{pid}/skip", headers=H(th), json={"reason": "b"})
    return pid, k


def test_vendor_price_history(c):
    th = c.post("/api/auth/register", json={"name": "Handry", "email": "handry@citarasakuliner.com", "role": "pid_head", "pin": "1111", "phone": "081111111111"}).json()["token"]
    c.put("/api/settings", headers=H(th), json={"registrationMode": "open"})
    sent = []
    WA._post = lambda url, headers, data: (sent.append(data), type("R", (), {"status_code": 200, "json": lambda s: {"status": True}})())[1]
    c.put("/api/settings", headers=H(th), json={"waEnabled": True, "waToken": "T"})
    v = c.post("/api/vendors", headers=H(th), json={"nama": "PT Ayam Segar", "statusVendor": "approved"}).json()
    r = c.post(f"/api/vendors/{v['id']}/prices", headers=H(th), json={"bahan": "Ayam fillet", "unit": "kg", "harga": "48.000", "berlakuMulai": "2026-11-01"})
    assert r.status_code == 200 and r.json()["current"][0]["harga"] == 48000
    pid, k = setup_project(c, th)
    # BOM line without price picks the vendor's current price
    line = c.post(f"/api/kandidat/{k['id']}/bom", headers=H(th), json={"bahan": "ayam fillet", "qty": 100, "unit": "g", "vendorId": v["id"]}).json()
    assert line["hargaPerUnit"] == 48000 and line["biayaPerPorsi"] == 4800 and line["autoPrice"] is True
    c.put(f"/api/kandidat/{k['id']}", headers=H(th), json={"recipe": {"porsi": [{"nama": "Reguler", "multiplier": 1, "hargaJual": 15000}]}})
    # scheduled future price does not apply yet
    r = c.post(f"/api/vendors/{v['id']}/prices", headers=H(th), json={"bahan": "Ayam fillet", "unit": "kg", "harga": 52000, "berlakuMulai": "2026-12-01"}).json()
    assert r["terjadwal"] and r["current"][0]["harga"] == 48000 and any(h["terjadwal"] for h in r["history"])
    # price increase today -> BOM + HPP history + food cost alert (4.800 -> 6.000 => 40% > 35%)
    r = c.post(f"/api/vendors/{v['id']}/prices", headers=H(th), json={"bahan": "Ayam fillet", "unit": "kg", "harga": 60000}).json()
    assert r["kandidatUpdated"] == 1 and r["alerts"] and r["alerts"][0]["foodCostPct"] == 40.0
    d = c.get(f"/api/projects/{pid}", headers=H(th)).json()
    kk = d["kandidat"][0]
    assert kk["hpp"] == 6000 and [h["hpp"] for h in kk["hppHistory"]] == [4800, 6000]
    assert "Food cost di atas target" in sent[-1]["message"]
    assert any(t.get("action") == "harga_vendor" for t in d["timeline"])
    # line with autoPrice off is not touched; deleting price reverts
    c.put(f"/api/bom/{line['id']}", headers=H(th), json={"autoPrice": False})
    pid_price = r["price"]["id"]
    c.delete(f"/api/prices/{pid_price}", headers=H(th))
    assert c.get(f"/api/projects/{pid}", headers=H(th)).json()["kandidat"][0]["hpp"] == 6000
    c.put(f"/api/bom/{line['id']}", headers=H(th), json={"autoPrice": True})
    c.post(f"/api/vendors/{v['id']}/prices", headers=H(th), json={"bahan": "Ayam fillet", "unit": "kg", "harga": 50000})
    assert c.get(f"/api/projects/{pid}", headers=H(th)).json()["kandidat"][0]["hpp"] == 5000
    # unit mismatch / invalid
    assert c.post(f"/api/vendors/{v['id']}/prices", headers=H(th), json={"bahan": "X", "unit": "ton", "harga": 1}).status_code == 400
    assert c.post(f"/api/vendors/{v['id']}/prices", headers=H(th), json={"bahan": "X", "unit": "kg", "harga": "abc"}).status_code == 400
    # vendor list shows current prices
    vs = c.get("/api/vendors", headers=H(th)).json()
    assert next(x for x in vs if x["id"] == v["id"])["prices"][0]["harga"] == 50000
    c.put("/api/settings", headers=H(th), json={"waEnabled": False})


def test_launchboard_sync(c, monkeypatch):
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    sheet = {"rows": [["ID", "Fase", "Divisi", "Task", "Deliverable", "PIC", "Mulai", "Selesai", "Status", "Progres (%)", "Catatan / Blocker"],
                      ["MKT-01", "Launch", "Marketing", "x", "", "", "", "", "Done", 100, ""]]}

    def fake_call(method, url, body=None):
        if method == "GET" and "Tasks!A1:K1" in url:
            return {"values": [sheet["rows"][0]]}
        if method == "GET":
            return {"values": [[r[0]] for r in sheet["rows"]]}
        if url.endswith("values:batchUpdate"):
            for u in body["data"]:
                n = int(u["range"].split("!A")[1].split(":")[0])
                sheet["rows"][n - 1] = u["values"][0]
            return {}
        sheet["rows"].extend(body["values"])
        return {}
    monkeypatch.setattr(LB, "_call", fake_call)
    # not configured
    st = c.get("/api/launchboard", headers=H(th)).json()
    assert st["configured"] is False and st["sheetId"] == LB.DEFAULT_SHEET_ID
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", json.dumps({"client_email": "pid-sync@crk.iam.gserviceaccount.com"}))
    assert c.post("/api/launchboard/test", headers=H(th)).json()["serviceEmail"] == "pid-sync@crk.iam.gserviceaccount.com"
    pid, k = setup_project(c, th, cat="varian_cimol", launch="2027-06-01", nama="Isian Jun")
    # before stage VII -> refused
    assert c.post(f"/api/projects/{pid}/launchboard/sync", headers=H(th)).status_code == 400
    # walk to VII quickly
    c.put(f"/api/kandidat/{k['id']}", headers=H(th), json={"photos": ["/api/files/x"]})
    c.post(f"/api/kandidat/{k['id']}/bom", headers=H(th), json={"bahan": "Keju", "qty": 20, "hargaPerUnit": 100000})
    c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 6})
    c.put(f"/api/projects/{pid}/stages/6", headers=H(th), json={"details": {"respondenActual": 30}})
    c.post(f"/api/projects/{pid}/decision", headers=H(th), json={"decision": "go"})
    r = c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 7})  # auto sync on entering VII
    assert r.status_code == 200
    ids = [row[0] for row in sheet["rows"]]
    assert "PID-VC-2706-01" in ids and "SOP-VC-2706-01-SOP" in ids and "MKT-VC-2706-01-LISTING" in ids
    row = next(r for r in sheet["rows"] if r[0] == "MKT-VC-2706-01-LISTING")
    assert row[1] == "Pre Launch" and row[2] == "Marketing" and row[8] == "On track" and row[7] == "2027-06-01"
    n_rows = len(sheet["rows"])
    # mark item done + N/A frozen -> update in place, not duplicated
    proj = c.get(f"/api/projects/{pid}", headers=H(th)).json()["project"]
    items = [dict(h, done=h["key"] == "listing", na=h["key"] == "frozen") for h in proj["handoff"]]
    c.put(f"/api/projects/{pid}/handoff", headers=H(th), json={"items": items})
    row = next(r for r in sheet["rows"] if r[0] == "MKT-VC-2706-01-LISTING")
    assert row[8] == "Done" and row[9] == 100 and len(sheet["rows"]) == n_rows
    d = c.post(f"/api/projects/{pid}/launchboard/sync", headers=H(th)).json()
    assert d["project"]["launchBoardSync"]["ok"] and d["project"]["launchBoardSync"]["updated"] >= 6
    assert sheet["rows"][1][0] == "MKT-01"  # existing rows untouched
    # sheet error surfaces clearly
    monkeypatch.setattr(LB, "_call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("The caller does not have permission")))
    r = c.post(f"/api/projects/{pid}/launchboard/sync", headers=H(th))
    assert r.status_code == 400 and "permission" in r.json()["detail"]


def test_launchboard_appsscript(c, monkeypatch):
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    got = []

    def fake_webhook(payload):
        got.append(payload)
        if payload.get("action") == "test":
            return {"ok": True, "sheet": "CRK Product Launch Tracker"}
        return {"ok": True, "updated": 0, "appended": len(payload["rows"])}
    monkeypatch.setattr(LB, "_webhook", fake_webhook)
    assert c.put("/api/settings", headers=H(th), json={"launchWebhookUrl": "https://evil.example.com/x"}).status_code == 400
    c.put("/api/settings", headers=H(th), json={"launchWebhookUrl": "https://script.google.com/macros/s/ABC/exec"})
    st = c.get("/api/launchboard", headers=H(th)).json()
    assert st["mode"] == "appsscript" and st["configured"] and len(st["webhookSecret"]) > 10
    assert st["webhookSecret"] not in str(c.get("/api/state", headers=H(th)).json())
    assert c.post("/api/launchboard/test", headers=H(th)).json()["sheet"] == "CRK Product Launch Tracker"
    p = next(x for x in c.get("/api/state", headers=H(th)).json()["projects"] if x["nama"] == "Isian Jun")
    d = c.post(f"/api/projects/{p['id']}/launchboard/sync", headers=H(th)).json()
    assert d["project"]["launchBoardSync"]["ok"] and got[-1]["rows"][0][0] == "PID-VC-2706-01"
    c.put("/api/settings", headers=H(th), json={"launchWebhookUrl": ""})


def test_scorecard(c):
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    st = c.get("/api/state", headers=H(th)).json()
    assert st["scorecard"]["overall"]["launched"] == 0
    # finish the Launch Board project (stage VII) and record 4 weeks
    p = next(x for x in st["projects"] if x["nama"] == "Isian Jun")
    pid = p["id"]
    proj = c.get(f"/api/projects/{pid}", headers=H(th)).json()["project"]
    c.put(f"/api/projects/{pid}/handoff", headers=H(th), json={"items": [dict(h, done=True) for h in proj["handoff"]]})
    c.put(f"/api/projects/{pid}/stages/7", headers=H(th), json={"details": {"launchDate": "2027-06-01", "hargaFinal": 15000, "hppFinal": 4500}})
    c.post(f"/api/projects/{pid}/decision", headers=H(th), json={"decision": "go"})
    assert c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 8}).status_code == 200
    c.put(f"/api/projects/{pid}/stages/7", headers=H(th), json={"details": {"targetPorsiMinggu": "1.000", "salesWeeks": ["1.200", 900, None, None]}})
    sc = c.get("/api/state", headers=H(th)).json()["scorecard"]
    row = sc["projects"][0]
    assert row["actual"] == 2100 and row["targetTotal"] == 2000 and row["pct"] == 105 and row["verdict"] == "berjalan"
    assert row["weeklyPct"] == [120, 90, None, None]
    c.put(f"/api/projects/{pid}/stages/7", headers=H(th), json={"details": {"salesWeeks": [1200, 900, 800, 700]}})
    sc = c.get("/api/state", headers=H(th)).json()["scorecard"]
    assert sc["projects"][0]["verdict"] == "miss" and sc["projects"][0]["pct"] == 90
    b = sc["byCategoryYear"][0]
    assert (b["year"], b["category"], b["launched"], b["evaluated"], b["hit"], b["hitRate"]) == ("2027", "varian_cimol", 1, 1, 0, 0)
    rep = c.get(f"/api/report?t={c.get('/api/state', headers=H(th)).json()['settings']['shareToken']}").json()
    assert rep["scorecard"]["overall"]["evaluated"] == 1


def test_s3_storage(c, monkeypatch):
    from moto import mock_aws
    import boto3
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    with mock_aws():
        monkeypatch.setattr(config, "S3_BUCKET", "crk-pid")
        monkeypatch.setattr(config, "S3_KEY", "k")
        monkeypatch.setattr(config, "S3_SECRET", "s")
        monkeypatch.setattr(config, "S3_ENDPOINT", "")
        monkeypatch.setattr(config, "S3_REGION", "us-east-1")
        ST.reset()
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="crk-pid")
        v = c.post("/api/vendors", headers=H(th), json={"nama": "Vendor S3"}).json()
        r = c.post("/api/files", headers=H(th), files={"file": ("halal.pdf", b"%PDF-1.4 halal", "application/pdf")},
                   data={"vendorId": v["id"], "kind": "vendor"})
        f = r.json()
        assert r.status_code == 200 and f["storage"] == "s3" and "key" not in f
        obj = boto3.client("s3", region_name="us-east-1").get_object(Bucket="crk-pid", Key=f"uploads/{f['id']}.pdf")
        assert obj["Body"].read() == b"%PDF-1.4 halal"
        g = c.get(f["url"], follow_redirects=False)
        assert g.status_code == 302 and "crk-pid" in g.headers["location"]
        b = c.post("/api/jobs/backup/run", headers=H(th)).json()
        assert b["storage"] == "s3" and ST.list_backups()[-1].startswith("backups/pid-backup-")
        c.delete(f"/api/files/{f['id']}", headers=H(th))
        keys = [o["Key"] for o in boto3.client("s3", region_name="us-east-1").list_objects_v2(Bucket="crk-pid").get("Contents", [])]
        assert f"uploads/{f['id']}.pdf" not in keys
    ST.reset()


def test_reset_data(c):
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    st = c.get("/api/state", headers=H(th)).json()
    assert st["projects"] and c.get("/api/vendors", headers=H(th)).json()
    sup = c.post("/api/auth/register", json={"name": "Sinta", "email": "sinta@citarasakuliner.com", "role": "pid_supervisor", "pin": "2222"}).json()["token"]
    assert c.post("/api/admin/reset", headers=H(sup), json={"scope": "proyek", "confirm": "RESET", "pin": "2222"}).status_code == 403
    assert c.post("/api/admin/reset", headers=H(th), json={"scope": "proyek", "confirm": "hapus", "pin": "1111"}).status_code == 400
    assert c.post("/api/admin/reset", headers=H(th), json={"scope": "proyek", "confirm": "RESET", "pin": "9999"}).status_code == 401
    r = c.post("/api/admin/reset", headers=H(th), json={"scope": "proyek", "confirm": "reset", "pin": "1111"}).json()
    assert r["ok"] and r["backup"].startswith("pid-backup-") and r["deleted"]["projects"] >= 1
    st = c.get("/api/state", headers=H(th)).json()
    assert st["projects"] == [] and st["slots"] and all(s["projectId"] is None for s in st["slots"])
    assert c.get("/api/vendors", headers=H(th)).json()  # vendors kept
    assert any(m["name"] == "Sinta" for m in st["members"])  # members kept
    assert c.post("/api/seed/whiteboard", headers=H(th)).status_code == 200  # can re-import
    r = c.post("/api/admin/reset", headers=H(th), json={"scope": "semua", "confirm": "RESET", "pin": "1111"}).json()
    assert r["ok"] and c.get("/api/vendors", headers=H(th)).json() == []


def test_single_head_and_supervisor(c):
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    roles = c.get("/api/auth/roles").json()["roles"]
    assert roles["pid_head"]["available"] is False and roles["pid_supervisor"]["taken"] is True
    # second supervisor cannot self-register
    r = c.post("/api/auth/register", json={"name": "Budi", "email": "budi@citarasakuliner.com", "role": "pid_supervisor", "pin": "3333"})
    assert r.status_code == 409 and "sudah terisi" in r.json()["detail"]
    budi = c.post("/api/auth/register", json={"name": "Budi", "email": "budi@citarasakuliner.com", "role": "pid_staff", "pin": "3333"}).json()["member"]
    # admin cannot promote Budi while Sinta is active supervisor
    r = c.put(f"/api/members/{budi['id']}", headers=H(th), json={"role": "pid_supervisor"})
    assert r.status_code == 409
    assert c.put(f"/api/members/{budi['id']}", headers=H(th), json={"role": "pid_head"}).status_code == 409
    # hand over: deactivate Sinta, then promote Budi; Sinta cannot be reactivated as supervisor
    sinta = next(m for m in c.get("/api/state", headers=H(th)).json()["members"] if m["name"] == "Sinta")
    assert c.put(f"/api/members/{sinta['id']}", headers=H(th), json={"active": False}).status_code == 200
    assert c.put(f"/api/members/{budi['id']}", headers=H(th), json={"role": "pid_supervisor"}).status_code == 200
    assert c.put(f"/api/members/{sinta['id']}", headers=H(th), json={"active": True}).status_code == 409
    assert c.put(f"/api/members/{sinta['id']}", headers=H(th), json={"role": "pid_staff", "active": True}).status_code == 200
    # unchanged role edits (e.g. phone) still fine for the holder
    assert c.put(f"/api/members/{budi['id']}", headers=H(th), json={"phone": "081299990000"}).status_code == 200
    assert c.get("/api/auth/roles").json()["roles"]["pid_supervisor"]["taken"] is True


def test_registration_approval(c):
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    c.put("/api/settings", headers=H(th), json={"registrationMode": "approval"})
    assert c.get("/api/auth/roles").json()["mode"] == "approval"
    r = c.post("/api/auth/register", json={"name": "Orang Asing", "email": "orangasing@citarasakuliner.com", "role": "viewer", "pin": "4444"}).json()
    assert r.get("pending") is True and "token" not in r
    # not in login list, cannot log in, cannot see data
    assert all(m["name"] != "Orang Asing" for m in c.get("/api/auth/members").json())
    st = c.get("/api/state", headers=H(th)).json()
    oa = next(m for m in st["members"] if m["name"] == "Orang Asing")
    assert oa["pending"] is True and oa["active"] is False
    assert c.post("/api/auth/login", json={"memberId": oa["id"], "pin": "4444"}).status_code == 403
    # non-admin cannot approve
    staff = c.post("/api/members", headers=H(th), json={"name": "Ari", "email": "ari@citarasakuliner.com", "role": "pid_staff", "pin": "5555"})
    assert staff.status_code == 200
    ta = c.post("/api/auth/login", json={"memberId": staff.json()["id"], "pin": "5555"}).json()["token"]
    assert c.post(f"/api/members/{oa['id']}/approve", headers=H(ta)).status_code == 403
    # approve -> can log in
    assert c.post(f"/api/members/{oa['id']}/approve", headers=H(th)).status_code == 200
    assert c.post("/api/auth/login", json={"memberId": oa["id"], "pin": "4444"}).status_code == 200
    # reject removes a pending registration; active members cannot be "rejected"
    r2 = c.post("/api/auth/register", json={"name": "Spammer", "email": "spammer@citarasakuliner.com", "role": "viewer", "pin": "4444"}).json()
    sp = next(m for m in c.get("/api/state", headers=H(th)).json()["members"] if m["name"] == "Spammer")
    assert c.delete(f"/api/members/{sp['id']}", headers=H(th)).status_code == 200
    assert c.delete(f"/api/members/{oa['id']}", headers=H(th)).status_code == 400
    # closed: nobody can self-register
    c.put("/api/settings", headers=H(th), json={"registrationMode": "closed"})
    r = c.post("/api/auth/register", json={"name": "Lagi", "email": "lagi@citarasakuliner.com", "role": "viewer", "pin": "4444"})
    assert r.status_code == 403 and "ditutup" in r.json()["detail"]
    assert c.put("/api/settings", headers=H(th), json={"registrationMode": "bebas"}).status_code == 400


def test_email_domain(c):
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    c.put("/api/settings", headers=H(th), json={"registrationMode": "approval", "emailDomain": "citarasakuliner.com"})
    assert c.get("/api/auth/roles").json()["emailDomain"] == "citarasakuliner.com"
    for em in ["", "x@gmail.com", "x@citarasakuliner.com.evil.id", "x@fakecitarasakuliner.com"]:
        r = c.post("/api/auth/register", json={"name": "Luar", "email": em, "role": "viewer", "pin": "4444"})
        assert r.status_code == 400 and "citarasakuliner.com" in r.json()["detail"], em
    ok = c.post("/api/auth/register", json={"name": "Dalam", "email": "Dalam@CitarasaKuliner.com", "role": "viewer", "pin": "4444"})
    assert ok.status_code == 200
    dup = c.post("/api/auth/register", json={"name": "Dalam2", "email": "dalam@citarasakuliner.com", "role": "viewer", "pin": "4444"})
    assert dup.status_code == 409
    assert c.put("/api/settings", headers=H(th), json={"emailDomain": "bukan domain"}).status_code == 400
    assert c.put("/api/settings", headers=H(th), json={"emailDomain": "@crk.id"}).json()["emailDomain"] == "crk.id"


def test_forgot_pin(c, monkeypatch):
    import re as _re
    db = dbmod.get_db()
    sent = []
    monkeypatch.setattr(WA, "_post", lambda url, headers, data: (sent.append(data), type("R", (), {"status_code": 200, "json": lambda s: {"status": True}})())[1])
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    c.put("/api/settings", headers=H(th), json={"waToken": "tok"})
    head = db.members.find_one({"role": "pid_head", "active": True})
    db.members.update_one({"id": head["id"]}, {"$set": {"phone": "081111111111"}})
    # PID Head: self-service code via WhatsApp (works even if WA notifications are off)
    r = c.post("/api/auth/forgot", json={"memberId": head["id"]}).json()
    assert r["mode"] == "code" and "0811****11" in r["message"] and "081111111111" not in r["message"]
    code = _re.search(r"\*(\d{6})\*", sent[-1]["message"]).group(1)
    assert c.post("/api/auth/forgot", json={"memberId": head["id"]}).status_code == 429
    assert c.post("/api/auth/reset", json={"memberId": head["id"], "code": "000000" if code != "000000" else "111111", "pin": "9999"}).status_code == 401
    ok = c.post("/api/auth/reset", json={"memberId": head["id"], "code": code, "pin": "9999"})
    assert ok.status_code == 200 and ok.json()["token"]
    assert c.get("/api/state", headers=H(th)).status_code == 401  # reset logs out old sessions
    th = ok.json()["token"]
    assert c.post("/api/auth/login", json={"memberId": head["id"], "pin": "9999"}).status_code == 200
    assert c.post("/api/auth/reset", json={"memberId": head["id"], "code": code, "pin": "8888"}).status_code == 400  # one-time
    # Staff: request goes to admin, no code is issued
    st = c.post("/api/members", headers=H(th), json={"name": "Lupa", "role": "pid_staff", "pin": "5555", "phone": "082222222222"}).json()
    r = c.post("/api/auth/forgot", json={"memberId": st["id"]}).json()
    assert r["mode"] == "request" and not db.members.find_one({"id": st["id"]}).get("resetCodeHash")
    mem = next(m for m in c.get("/api/state", headers=H(th)).json()["members"] if m["id"] == st["id"])
    assert mem["resetRequestedAt"]
    staff_tok = c.post("/api/auth/login", json={"memberId": st["id"], "pin": "5555"}).json()["token"]
    assert c.post(f"/api/members/{st['id']}/reset-code", headers=H(staff_tok)).status_code == 403
    rc = c.post(f"/api/members/{st['id']}/reset-code", headers=H(th)).json()
    assert _re.fullmatch(r"\d{6}", rc["code"]) and rc["sentTo"]
    assert c.post("/api/auth/reset", json={"memberId": st["id"], "code": rc["code"], "pin": "7777"}).status_code == 200
    assert c.get("/api/state", headers=H(staff_tok)).status_code == 401  # old sessions logged out
    # brute force limit
    c.post(f"/api/members/{st['id']}/reset-code", headers=H(th))
    for _ in range(5):
        c.post("/api/auth/reset", json={"memberId": st["id"], "code": "abc", "pin": "1212"})
    r = c.post("/api/auth/reset", json={"memberId": st["id"], "code": "abc", "pin": "1212"})
    assert r.status_code == 400 and "tidak berlaku" in r.json()["detail"]


def test_delete_project_roles(c):
    from app.auth import hash_pin
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    db = dbmod.get_db()
    sup = db.members.find_one({"role": "pid_supervisor", "active": True})
    if sup:
        db.members.update_one({"id": sup["id"]}, {"$set": {"pinHash": hash_pin("6767"), "failedPins": 0, "lockedUntil": None}})
        sid = sup["id"]
    else:
        sid = c.post("/api/members", headers=H(th), json={"name": "Supervisor Hapus", "role": "pid_supervisor", "pin": "6767"}).json()["id"]
    ts = c.post("/api/auth/login", json={"memberId": sid, "pin": "6767"}).json()["token"]
    vid = c.post("/api/members", headers=H(th), json={"name": "Penonton", "role": "viewer", "pin": "6666"}).json()["id"]
    tv = c.post("/api/auth/login", json={"memberId": vid, "pin": "6666"}).json()["token"]
    if not db.projects.find_one({}):
        c.post("/api/seed/whiteboard", headers=H(th))
    pid = db.projects.find_one({})["id"]
    assert c.delete(f"/api/projects/{pid}", headers=H(tv)).status_code == 403
    assert c.delete(f"/api/projects/{pid}", headers=H(ts)).status_code == 200
    assert not db.projects.find_one({"id": pid})


def test_audit_fixes(c):
    # number parsing: thousands vs decimals
    for raw, want in [("0.125", 0.125), ("1.250", 1250), ("12.500", 12500), ("1.234.567", 1234567), ("4,5", 4.5),
                      ("1.250,75", 1250.75), ("0.5", 0.5), ("Rp 15.000", 15000), ("12.50", 12.5)]:
        assert D.num(raw) == want, raw
    # progress ignores skipped steps
    st = D.empty_stages()
    st[0]["state"] = "done"; st[1]["state"] = "in_progress"; st[1]["actualStart"] = "2026-11-10"
    st[2]["state"] = st[3]["state"] = "skipped"
    p = {"category": "online_food", "currentStage": 2, "stages": st, "status": "on_track", "targetLaunch": "2027-01-05"}
    assert D.compute_project_flags(p, D.DEFAULT_SETTINGS, t=date(2026, 11, 10))["progress"] == 20
    # a decision must be given again after stepping back
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    pid = c.post("/api/projects", headers=H(th), json={"nama": "Audit Mundur", "category": "minuman", "targetLaunch": "2027-09-01"}).json()["project"]["id"]
    kid = c.post("/api/kandidat", headers=H(th), json={"projectId": pid, "nama": "Es Audit"}).json()["id"]
    c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 1})
    c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 2})
    c.put(f"/api/kandidat/{kid}/scores", headers=H(th), json={"scores": {"market": 5, "harga": 4, "ops": 4, "bahan": 3, "diferensiasi": 4}})
    c.put(f"/api/kandidat/{kid}", headers=H(th), json={"status": "lolos_screening"})
    for to in (3, 4):
        assert c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": to}).status_code == 200
    c.post(f"/api/projects/{pid}/request-decision", headers=H(th), json={})
    c.post(f"/api/projects/{pid}/decision", headers=H(th), json={"decision": "go"})
    assert c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 3, "note": "ulang konsep"}).status_code == 200
    assert c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 4}).status_code == 200
    r = c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 5})
    assert r.status_code == 400 and "keputusan" in r.json()["detail"]
    # deleting a project leaves no orphans
    db = dbmod.get_db()
    assert db.activity.count_documents({"projectId": pid}) > 0
    assert c.delete(f"/api/projects/{pid}", headers=H(th)).status_code == 200
    assert db.kandidat.count_documents({"projectId": pid}) == 0 and db.comments.count_documents({"projectId": pid}) == 0
    # the history survives, labelled with the deleted project's name
    kept = db.activity.find_one({"projectId": pid})
    assert kept["projectDeleted"] is True and kept["projectName"] == "Audit Mundur"


def test_whatsapp_off_uses_email(c, monkeypatch):
    from app import config as cfg, jobs
    called, mails = [], []
    monkeypatch.setattr(cfg, "WA_ENABLED", False)
    monkeypatch.setattr(WA, "_post", lambda *a, **k: called.append(a))
    monkeypatch.setattr(jobs, "send_email", lambda to, subject, text: (mails.append((to, subject, text)), {"sent": True})[1])
    monkeypatch.setenv("WA_SYNC", "1")
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    assert c.get("/api/state", headers=H(th)).json()["settings"]["waAvailable"] is False
    db = dbmod.get_db()
    head = db.members.find_one({"role": "pid_head", "active": True})
    db.members.update_one({"id": head["id"]}, {"$set": {"phone": "081111111111", "email": "head@citarasakuliner.com"}, "$unset": {"resetSentAt": ""}})
    assert WA.send(["081111111111"], "halo", "test", force=True)["ok"] is False
    # PID Head forgot PIN: code goes by email only
    r = c.post("/api/auth/forgot", json={"memberId": head["id"]})
    assert r.status_code == 200 and "email" in r.json()["message"] and "WhatsApp" not in r.json()["message"]
    assert any("Kode reset" in m[1] for m in mails)
    # member forgot PIN: PID Head is told by email instead of WhatsApp
    mid = c.post("/api/members", headers=H(th), json={"name": "Tanpa WA", "role": "viewer", "pin": "5555"}).json()["id"]
    n = len(mails)
    assert c.post("/api/auth/forgot", json={"memberId": mid}).json()["mode"] == "request"
    assert len(mails) == n + 1 and "head@citarasakuliner.com" in mails[-1][0]
    assert called == []
    # role list no longer names who holds a seat
    assert "holder" not in c.get("/api/auth/roles").json()["roles"]["pid_head"]


def test_push_notifications(c, monkeypatch):
    from app import push as PUSH
    sent = []
    monkeypatch.setattr(PUSH, "_send", lambda sub, payload, key: sent.append((sub["endpoint"], json.loads(payload))))
    monkeypatch.setenv("WA_SYNC", "1")
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    info = c.get("/api/push", headers=H(th)).json()
    assert len(info["publicKey"]) > 80 and c.get("/api/push", headers=H(th)).json()["publicKey"] == info["publicKey"]
    assert c.get("/api/push").status_code == 401
    assert c.post("/api/push/subscribe", headers=H(th), json={"subscription": {"endpoint": "http://x"}}).status_code == 400
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": "k", "auth": "a"}}
    assert c.post("/api/push/subscribe", headers=H(th), json={"subscription": sub}).json()["devices"] == 1
    assert c.post("/api/push/subscribe", headers=H(th), json={"subscription": sub}).json()["devices"] == 1  # same device once
    assert c.post("/api/push/test", headers=H(th)).json()["sent"] == 1
    # a new registration reaches the approver's phone
    c.put("/api/settings", headers=H(th), json={"registrationMode": "approval", "emailDomain": "citarasakuliner.com"})
    n = len(sent)
    r = c.post("/api/auth/register", json={"name": "Push Baru", "email": "pushbaru@citarasakuliner.com", "role": "viewer", "pin": "4444"})
    assert r.json().get("pending") and len(sent) == n + 1 and "Push Baru" in sent[-1][1]["body"] and sent[-1][1]["url"] == "/#/saya"
    # a gone device is forgotten
    class Gone(Exception):
        response = type("R", (), {"status_code": 410})()
    def boom(*a):
        raise Gone()
    monkeypatch.setattr(PUSH, "_send", boom)
    assert c.post("/api/push/test", headers=H(th)).status_code == 400
    assert c.get("/api/push", headers=H(th)).json()["devices"] == 0


def test_period_report(c):
    import io
    from pptx import Presentation
    from app import period_report as PRD
    assert PRD.period_label("2026-12-01", "2026-12-31") == "Desember 2026"
    assert PRD.period_label("2026-12-16", "2026-12-31") == "16–31 Desember 2026"
    assert PRD.period_label("2026-11-20", "2027-01-05") == "20 Nov 2026 – 5 Jan 2027"
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    tok = c.get("/api/state", headers=H(th)).json()["settings"]["shareToken"]
    pid = c.post("/api/projects", headers=H(th), json={"nama": "Laporan Periode", "category": "minuman", "targetLaunch": "2027-10-01"}).json()["project"]["id"]
    c.post("/api/kandidat", headers=H(th), json={"projectId": pid, "nama": "Es Periode"})
    c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 1})
    c.post(f"/api/projects/{pid}/stage", headers=H(th), json={"to": 2})
    from datetime import datetime as _dt
    from app.config import TZ as _tz
    today = _dt.now(_tz).date().isoformat()   # the activity log uses the real clock
    q = f"t={tok}&frm={today}&to={today}"
    assert c.get(f"/api/report/period?frm={today}&to={today}").status_code == 404          # needs the share token
    assert c.get(f"/api/report/period?t={tok}&frm=2026-12-31&to=2026-12-01").status_code == 400
    assert c.get(f"/api/report/period?t={tok}&frm=abc&to=2026-12-01").status_code == 400
    assert c.get(f"/api/report/period?t={tok}&frm=2020-01-01&to=2026-12-01").status_code == 400
    r = c.get(f"/api/report/period?{q}").json()
    ev = [e for e in r["events"] if e["projectId"] == pid]
    assert [e["kind"] for e in ev] == ["Proyek baru", "Tahap selesai"] and r["counts"]["ideBaru"] >= 1 and r["counts"]["tahapSelesai"] >= 1
    d = next(x for x in r["details"] if x["id"] == pid)
    assert d["stageN"] == 2 and d["stages"][0]["state"] == "Selesai" and d["kandidat"][0]["nama"] == "Es Periode"
    # nothing from today leaks into an older period
    old = c.get(f"/api/report/period?t={tok}&frm=2026-01-01&to=2026-01-31").json()
    assert not [e for e in old["events"] if e["projectId"] == pid] and old["label"] == "Januari 2026"
    x = c.get(f"/api/report/period.pptx?{q}")
    assert x.status_code == 200 and "attachment" in x.headers["content-disposition"]
    prs = Presentation(io.BytesIO(x.content))
    texts = " ".join(sh.text_frame.text for sl in prs.slides for sh in sl.shapes if sh.has_text_frame)
    assert len(prs.slides) >= 6 and "Executive" in texts and "Laporan Periode" in texts


def test_changes_history_and_online(c):
    th = c.post("/api/auth/admin-login", json={"pin": "1234"}).json()["token"]
    c.put("/api/settings", headers=H(th), json={"stalledDays": 6})
    mid = c.post("/api/members", headers=H(th), json={"name": "Riwayat Staf", "role": "pid_staff", "pin": "5555"}).json()["id"]
    c.put(f"/api/members/{mid}", headers=H(th), json={"role": "viewer"})
    vid = c.post("/api/vendors", headers=H(th), json={"nama": "PT Riwayat"}).json()["id"]
    c.post(f"/api/vendors/{vid}/prices", headers=H(th), json={"bahan": "Tepung", "harga": "12.500", "unit": "kg"})
    pid = c.post("/api/projects", headers=H(th), json={"nama": "Proyek Riwayat", "category": "minuman", "targetLaunch": "2027-11-01"}).json()["project"]["id"]
    ts = c.post("/api/auth/login", json={"memberId": mid, "pin": "5555"}).json()["token"]
    assert c.get("/api/changes", headers=H(ts)).status_code == 403
    d = c.get("/api/changes", headers=H(th)).json()
    texts = " | ".join(f"{r['label']}: {r['text']}" for r in d["rows"])
    for want in ["batas lama tanpa update", "Anggota ditambahkan: Riwayat Staf (PID", "role PID Staff / R&D → ", "Vendor ditambahkan: PT Riwayat", "Rp12.500 per kg", "Proyek dibuat"]:
        assert want in texts, want
    assert d["rows"][0]["at"] >= d["rows"][-1]["at"]
    only = c.get("/api/changes?group=anggota", headers=H(th)).json()["rows"]
    assert only and all(r["group"] == "anggota" for r in only)
    assert all(r["projectId"] == pid for r in c.get(f"/api/changes?projectId={pid}", headers=H(th)).json()["rows"])
    assert c.get("/api/changes?frm=2020-01-01&to=2020-01-31", headers=H(th)).json()["rows"] == []
    assert c.get("/api/changes?group=apa", headers=H(th)).status_code == 400
    # deleted project keeps its name in the history
    c.delete(f"/api/projects/{pid}", headers=H(th))
    rows = c.get("/api/changes?group=proyek", headers=H(th)).json()["rows"]
    assert any(r["label"] == "Proyek dihapus" and "Proyek Riwayat" in r["text"] for r in rows)
    assert any(r["project"] == "Proyek Riwayat" and r["projectDeleted"] and r["projectId"] is None for r in rows)
    # online list: staff pings, head sees them; after logout they are gone
    assert c.get("/api/crk/online", headers=H(ts)).status_code == 403
    assert c.post("/api/crk/ping", headers=H(ts), json={"page": "/proyek"}).status_code == 200
    on = c.get("/api/crk/online", headers=H(th)).json()
    me = next(x for x in on if x["name"] == "Riwayat Staf")
    assert me["page_label"] == "Proyek" and me["role_label"] == "Viewer"
    c.post("/api/auth/logout", headers=H(ts))
    assert all(x["name"] != "Riwayat Staf" for x in c.get("/api/crk/online", headers=H(th)).json())
    # pop-up: snoozed updates stay quiet, a newer one still pops up without logging in again
    from app.crk_setup import crk, UPDATES
    u = c.get("/api/crk/updates", headers=H(th)).json()
    assert u["popup"]
    c.post("/api/crk/updates/snooze", headers=H(th))
    assert c.get("/api/crk/updates", headers=H(th)).json()["popup"] == []
    crk.updates.insert(0, {"id": "tes-baru", "date": "2026-12-21", "title": "Tes", "body": "x", "link": None, "roles": None})
    try:
        assert c.get("/api/crk/updates", headers=H(th)).json()["popup"] == ["tes-baru"]
    finally:
        crk.updates.pop(0)
