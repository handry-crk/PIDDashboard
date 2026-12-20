import csv
import io
import logging
import os
import re
import secrets

from fastapi import FastAPI, Depends, HTTPException, Body, UploadFile, File, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse, Response, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, domain as D, services as S, jobs as J
from .auth import (hash_pin, verify_pin, new_session, current_member, is_head, is_editor, require,
                   lock_check, register_fail)
from .db import get_db, clean, clean_all, ping
from .seed import seed_whiteboard
from .survey import router as survey_router, _survey_info
from . import wa as WA, launchboard as LB, pricing as PR, storage as ST, push as PUSH, period_report as PRD
from fastapi.responses import RedirectResponse

from contextlib import asynccontextmanager
from datetime import timezone as _tz

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app):
    config.warn_defaults()
    S.get_settings()
    S.ensure_slots(force=True)
    sch = J.start_scheduler() if config.ENABLE_SCHEDULER else None
    yield
    if sch:
        sch.shutdown(wait=False)


app = FastAPI(title="CRK PID Dashboard", version="1.1.0", lifespan=lifespan)
from .crk_setup import crk  # noqa: E402
app.include_router(crk.router)
app.include_router(survey_router)


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    errs = exc.errors()
    field = ".".join(str(x) for x in errs[0].get("loc", [])[1:]) if errs else ""
    return JSONResponse(status_code=422, content={"detail": f"Data tidak valid pada kolom '{field}'. Periksa kembali isian Anda."})


# ======================= helpers =======================
def _project(pid):
    p = get_db().projects.find_one({"id": pid})
    if not p:
        raise HTTPException(404, "Proyek tidak ditemukan")
    return clean(p)


def _kandidat(kid):
    k = get_db().kandidat.find_one({"id": kid})
    if not k:
        raise HTTPException(404, "Kandidat tidak ditemukan")
    return clean(k)


def _save_project(p, fields):
    fields["updatedAt"] = D.now_utc_iso()
    get_db().projects.update_one({"id": p["id"]}, {"$set": fields})


CONTINUING = ("lolos_screening", "konsep", "prototipe", "lolos_uji")
RANK = {s: i for i, s in enumerate(["ide", "lolos_screening", "konsep", "prototipe", "lolos_uji", "launch"])}


def _set_kandidat_status(k, status):
    upd = {"status": status}
    if status in RANK and RANK[status] > RANK.get(k.get("maxStatus", "ide"), 0):
        upd["maxStatus"] = status
    get_db().kandidat.update_one({"id": k["id"]}, {"$set": upd})


def _promote_kandidat(pid, arriving):
    for k in clean_all(get_db().kandidat.find({"projectId": pid})):
        st = k["status"]
        if st not in CONTINUING:
            continue
        if arriving in (3, 4) and st == "lolos_screening":
            _set_kandidat_status(k, "konsep")
        elif arriving in (5, 6) and st in ("lolos_screening", "konsep"):
            _set_kandidat_status(k, "prototipe")
        elif arriving == 7 and st in ("lolos_screening", "konsep", "prototipe"):
            _set_kandidat_status(k, "lolos_uji")
        elif arriving == 8:
            _set_kandidat_status(k, "launch")


def _gate(p, n):
    db = get_db()
    ks = clean_all(db.kandidat.find({"projectId": p["id"]}))
    st = p["stages"][n - 1]
    settings = S.get_settings()
    if n == 1 and not ks:
        raise HTTPException(400, "Tambahkan minimal 1 kandidat ide sebelum lanjut ke Penyaringan Ide")
    if n == 2:
        live = [k for k in ks if k["status"] not in ("drop",)]
        if not live:
            raise HTTPException(400, "Tambahkan kandidat ide sebelum menyelesaikan Penyaringan Ide")
        unscored = [k["nama"] for k in live if k["status"] in ("ide", "lolos_screening") and S_total(k, settings) is None]
        if unscored:
            raise HTTPException(400, f"Lengkapi scoring untuk: {', '.join(unscored)}")
        if not any(k["status"] in CONTINUING for k in live):
            raise HTTPException(400, "Tandai minimal 1 kandidat sebagai lolos screening sebelum lanjut")
    if n in (4, 6, 7):
        if st.get("decision") != "go":
            if st.get("decision") == "revisi":
                raise HTTPException(400, "Keputusan PID Head: Revisi. Perbaiki lalu klik Minta keputusan lagi")
            raise HTTPException(400, "Minta keputusan PID Head (Go / Revisi / Drop) sebelum lanjut")
    if n == 5:
        cont = [k for k in ks if k["status"] in CONTINUING]
        if not cont:
            raise HTTPException(400, "Belum ada kandidat yang lanjut ke prototipe")
        for k in cont:
            if db.bom.count_documents({"kandidatId": k["id"]}) == 0:
                raise HTTPException(400, f"Isi BOM/resep untuk {k['nama']} sebelum lanjut ke Pengujian Prototipe")
            if not k.get("photos"):
                raise HTTPException(400, f"Upload minimal 1 foto prototipe {k['nama']} sebelum lanjut")
    if n == 6:
        d = st.get("details") or {}
        tgt = int(D.num(d.get("respondenTarget"), 30) or 0)
        act = int(D.num(d.get("respondenActual"), 0) or 0)
        if act < tgt and not st.get("decisionNote"):
            raise HTTPException(400, f"Responden baru {act} dari target {tgt}. Lengkapi responden atau minta PID Head memberi catatan")
    if n == 7:
        d = st.get("details") or {}
        missing = [lab for key, lab in (("launchDate", "launch date"), ("hargaFinal", "harga jual final"), ("hppFinal", "HPP final"))
                   if not d.get(key)]
        if missing:
            raise HTTPException(400, f"Isi {', '.join(missing)} sebelum menyelesaikan Prototype Final")
        open_items = [h["label"] for h in p.get("handoff", []) if not h.get("done") and not h.get("na")]
        if open_items:
            raise HTTPException(400, f"Selesaikan checklist hand-off: {', '.join(open_items)}")


def S_total(k, settings):
    return D.screening_total(k.get("screeningScores") or {}, settings["screeningCriteria"])


def _next_active(p, n, direction):
    i = n + direction
    while 1 <= i <= 7 and p["stages"][i - 1]["state"] == "skipped":
        i += direction
    return i


def _project_detail(pid):
    db = get_db()
    settings = S.get_settings()
    p = _project(pid)
    ks = clean_all(db.kandidat.find({"projectId": pid}))
    for k in ks:
        k["bom"] = clean_all(db.bom.find({"kandidatId": k["id"]}))
        k["screeningTotal"] = S_total(k, settings)
        versions = sorted({l.get("versi") or "v1" for l in k["bom"]}, key=D.versi_key) or ["v1"]
        k["hppByVersi"] = {v: D.compute_hpp(k["bom"], v) for v in versions}
        k["activeVersi"], k["hpp"] = PR.kandidat_hpp(k, k["bom"])
        k["porsiHpp"] = D.porsi_rows(k.get("recipe"), k.get("concept"), k["hpp"])
        k["foodCostPct"] = k["porsiHpp"][0]["foodCostPct"]
        fcs = [r["foodCostPct"] for r in k["porsiHpp"] if r["foodCostPct"] is not None]
        k["maxFoodCostPct"] = max(fcs) if fcs else None
        k["halalWarnings"] = []
        for l in k["bom"]:
            if l.get("vendorId"):
                v = db.vendors.find_one({"id": l["vendorId"]})
                if v:
                    l["vendorNama"] = v["nama"]
                    if _halal_warning(clean(v)):
                        k["halalWarnings"].append(v["nama"])
    kb = {pid: ks}
    ep = S.enrich_project(p, settings, kb)
    files = clean_all(db.files.find({"projectId": pid}))
    for f in files:
        f.pop("path", None)
    return {"project": ep, "kandidat": ks, "timeline": _timeline(pid), "files": files,
            "survey": _survey_info(pid), "scorecard": S.project_scorecard(p), "targetFoodCostPct": settings["targetFoodCostPct"].get(p["category"], 35)}


def _timeline(pid):
    db = get_db()
    rows = [dict(a, type="activity") for a in clean_all(db.activity.find({"projectId": pid}))]
    rows += [dict(c, type="comment") for c in clean_all(db.comments.find({"projectId": pid}))]
    rows.sort(key=lambda r: r["at"], reverse=True)
    return rows


def _halal_warning(v):
    exp = D.pdate(v.get("halalExpiry"))
    return bool(exp and (exp - D.today()).days < 30)


# ======================= health & auth =======================
@app.get("/api/health")
def health():
    return {"ok": True, "db": ping(), "time": D.now_utc_iso()}


SINGLE_ROLES = {"pid_head": "PID Head", "pid_supervisor": "PID Supervisor"}


def _role_holder(role, exclude_id=None):
    """Active member already holding a single-seat role (PID Head / PID Supervisor)."""
    if role not in SINGLE_ROLES:
        return None
    q = {"role": role, "active": True}
    for m in get_db().members.find(q):
        if m["id"] != exclude_id:
            return clean(m)
    return None


@app.get("/api/auth/members")
def login_members():
    ms = clean_all(get_db().members.find({"active": True}))
    return [{"id": m["id"], "name": m["name"], "role": m["role"]} for m in sorted(ms, key=lambda m: m["name"].lower())]


@app.get("/api/auth/roles")
def role_availability():
    first = get_db().members.count_documents({}) == 0
    out = {}
    for r in D.ROLES:
        h = _role_holder(r)
        out[r] = {"available": not h and (first or r != "pid_head"), "taken": bool(h)}
    st = S.get_settings()
    return {"first": first, "roles": out, "mode": "first" if first else st.get("registrationMode", "approval"),
            "emailDomain": st.get("emailDomain", "")}


class RegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    role: str
    email: str = ""
    phone: str = ""
    pin: str


@app.post("/api/auth/register")
def register(body: RegisterIn):
    db = get_db()
    if body.role not in D.ROLES:
        raise HTTPException(400, "Pilih role yang tersedia")
    if not re.fullmatch(r"\d{4,6}", body.pin):
        raise HTTPException(400, "PIN harus 4–6 digit angka")
    if body.phone and not re.fullmatch(r"08\d{7,12}", body.phone):
        raise HTTPException(400, "Nomor WhatsApp harus diawali 08, contoh 081234567890")
    if body.email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", body.email):
        raise HTTPException(400, "Format email tidak valid")
    if db.members.find_one({"name": {"$regex": f"^{re.escape(body.name.strip())}$", "$options": "i"}}):
        raise HTTPException(409, "Nama sudah terdaftar. Pilih nama Anda di halaman login")
    dom = (S.get_settings().get("emailDomain") or "").strip().lower().lstrip("@")
    email = body.email.strip().lower()
    if dom and not email.endswith("@" + dom):
        raise HTTPException(400, f"Wajib pakai email kantor @{dom}")
    if email and db.members.find_one({"email": {"$regex": f"^{re.escape(email)}$", "$options": "i"}}):
        raise HTTPException(409, "Email ini sudah terdaftar. Pilih nama Anda di halaman login")
    first = db.members.count_documents({}) == 0
    mode = S.get_settings().get("registrationMode", "approval")
    if not first and mode == "closed":
        raise HTTPException(403, "Pendaftaran sedang ditutup. Minta Admin PID membuatkan akun untuk Anda")
    holder = _role_holder(body.role)
    if holder:
        raise HTTPException(409, f"Role {SINGLE_ROLES[body.role]} sudah terisi. Hanya boleh 1 {SINGLE_ROLES[body.role]}; pilih role lain atau minta Admin memindahkan role")
    if body.role == "pid_head" and not first:
        raise HTTPException(403, "Role PID Head hanya bisa diberikan Admin. Daftar dengan role lain, lalu minta Admin mengubah role Anda")
    pending = not first and mode == "approval"
    m = {"id": D.new_id(), "name": body.name.strip(), "role": body.role, "email": body.email.strip(), "phone": body.phone.strip(),
         "pinHash": hash_pin(body.pin), "active": not pending, "pending": pending, "isAdmin": first, "failedPins": 0,
         "lockedUntil": None, "createdAt": D.now_utc_iso()}
    db.members.insert_one(m)
    if pending:
        PUSH.send_async(PUSH.approvers(), "Pendaftar baru menunggu persetujuan",
                        f"{m['name']} mendaftar sebagai {D.ROLES[m['role']]}. Ketuk untuk setujui atau tolak.", "/#/saya")
        WA.send_async(WA.phones(["pid_head"]) + [x.get("phone") for x in db.members.find({"isAdmin": True, "active": True})],
                      f"*Pendaftar baru PID Dashboard*\n{m['name']} mendaftar sebagai {D.ROLES[m['role']]}.\n"
                      f"Setujui atau tolak di Saya → Pendaftar baru.\n{WA.link()}", "decisionRequest")
        return {"pending": True, "message": "Pendaftaran terkirim. Akun bisa dipakai setelah disetujui Admin PID."}
    return {"token": new_session(m["id"]), "member": {k: m[k] for k in ("id", "name", "role", "isAdmin")}}


@app.post("/api/auth/login")
def login(request: Request, body: dict = Body(...)):
    db = get_db()
    m = db.members.find_one({"id": body.get("memberId")})
    if m and m.get("pending"):
        raise HTTPException(403, "Akun Anda masih menunggu persetujuan Admin PID")
    if not m or not m.get("active", True):
        crk.record_sync("gagal masuk", None, request, name=str(body.get("memberId") or "")[:60], detail="Nama tidak dikenal")
        raise HTTPException(404, "Nama tidak ditemukan atau tidak aktif")
    m = clean(m)
    try:
        lock_check(m)
    except HTTPException:
        crk.record_sync("gagal masuk", m, request, detail="Akun terkunci")
        raise
    if not verify_pin(str(body.get("pin", "")), m["pinHash"]):
        register_fail(m)
        crk.record_sync("gagal masuk", m, request, detail="PIN salah")
        raise HTTPException(401, "PIN salah. Periksa kembali PIN Anda")
    db.members.update_one({"id": m["id"]}, {"$set": {"failedPins": 0, "lockedUntil": None}})
    crk.record_sync("masuk", m, request)
    return {"token": new_session(m["id"]), "member": {k: m[k] for k in ("id", "name", "role", "isAdmin")}}


# ---------- Riwayat semua perubahan ----------
SETTING_LABELS = {"slaDays": "batas waktu tiap langkah", "cadence": "jadwal launch per kategori", "launchTargetPerYear": "target launch per tahun",
                  "screeningCriteria": "kriteria nilai ide", "screeningPassScore": "nilai lolos", "targetFoodCostPct": "target food cost",
                  "slotStart": "awal slot launch", "digestTime": "jam ringkasan harian", "nudgeTime": "jam pengingat", "weeklyDay": "hari update mingguan",
                  "weeklyTime": "jam update mingguan", "workDays": "hari kerja", "adminEmail": "email admin", "stalledDays": "batas lama tanpa update",
                  "registrationMode": "cara pendaftaran", "emailDomain": "domain email wajib", "appName": "nama aplikasi",
                  "launchWebhookUrl": "sambungan Launch Board", "launchWebhookSecret": "sambungan Launch Board", "launchSheetId": "sambungan Launch Board",
                  "launchAutoSync": "sinkron otomatis Launch Board", "waEnabled": "WhatsApp", "waToken": "WhatsApp", "waEvents": "WhatsApp", "waGroupId": "WhatsApp"}
VENDOR_LABELS = {"nama": "nama", "statusVendor": "status", "kategoriBahan": "kategori bahan", "kontakNama": "nama kontak", "kontakHp": "No. HP",
                 "kota": "kota", "alamat": "alamat", "sertifikatHalal": "sertifikat halal", "halalExpiry": "masa berlaku halal", "rating": "nilai",
                 "catatan": "catatan", "produkBahan": "daftar bahan", "leadTimeHari": "lama kirim", "moq": "minimal order", "termin": "termin bayar",
                 "attachments": "lampiran"}
CHANGE_GROUPS = {"proyek": "Proyek & langkah", "keputusan": "Keputusan", "ide": "Ide, resep & uji", "vendor": "Vendor & harga",
                 "anggota": "Anggota & akses", "pengaturan": "Pengaturan"}
CHANGE_ACTIONS = {
    "create": ("proyek", "Proyek dibuat"), "edit": ("proyek", "Data diubah"), "stage_start": ("proyek", "Langkah dimulai"),
    "stage_advance": ("proyek", "Lanjut ke langkah berikutnya"), "stage_back": ("proyek", "Mundur satu langkah"), "skip": ("proyek", "Langkah dilewati"),
    "status_change": ("proyek", "Status proyek diubah"), "reopen": ("proyek", "Proyek dibuka kembali"), "launch": ("proyek", "Launch"),
    "project_delete": ("proyek", "Proyek dihapus"), "import": ("proyek", "Data diimpor"), "launchboard": ("proyek", "Sinkron Launch Board"),
    "file": ("proyek", "Lampiran"), "decision_request": ("keputusan", "Minta keputusan"), "decision": ("keputusan", "Keputusan"),
    "kandidat_add": ("ide", "Ide ditambahkan"), "kandidat_edit": ("ide", "Ide diubah"), "kandidat_delete": ("ide", "Ide dihapus"),
    "score": ("ide", "Nilai ide"), "bom": ("ide", "Resep dan bahan"), "survey": ("ide", "Survey responden"),
    "harga_vendor": ("vendor", "Harga bahan diperbarui"), "vendor_add": ("vendor", "Vendor ditambahkan"), "vendor_edit": ("vendor", "Vendor diubah"),
    "vendor_delete": ("vendor", "Vendor dihapus"), "vendor_price": ("vendor", "Harga vendor dicatat"),
    "member_add": ("anggota", "Anggota ditambahkan"), "member_edit": ("anggota", "Anggota diubah"), "member_approve": ("anggota", "Pendaftaran disetujui"),
    "member_reject": ("anggota", "Pendaftaran ditolak"), "member_pin": ("anggota", "Reset PIN"),
    "settings": ("pengaturan", "Pengaturan diubah"), "reset": ("pengaturan", "Reset data"),
}


def _audit(me, action, note):
    """Catat perubahan yang tidak menempel pada satu proyek (anggota, pengaturan, vendor)."""
    try:
        S.log_activity(None, me, action, note=note)
    except Exception:
        logging.getLogger("pid").warning("Gagal mencatat riwayat perubahan", exc_info=True)


def _change_text(a):
    act, frm, to, note = a.get("action"), a.get("from"), a.get("to"), (a.get("note") or "").strip()
    st = lambda n: S.SANTAI[int(n) - 1] if str(n).isdigit() and 1 <= int(n) <= 7 else str(n or "")
    if act == "stage_advance":
        return f"{st(frm)} selesai, lanjut ke {st(to)}" + (f". {note}" if note else "")
    if act == "stage_back":
        return f"Kembali dari {st(frm)} ke {st(to)}" + (f". Alasan: {note}" if note else "")
    if act == "skip":
        return f"{st(frm)} dilewati" + (f". Alasan: {note}" if note else "")
    if act == "decision":
        return {"go": "Lanjut", "revisi": "Revisi", "drop": "Stop"}.get(to, str(to)) + (f". Catatan: {note}" if note else "")
    if act == "decision_request":
        return f"Keputusan diminta di langkah {st(to)}" + (f". Catatan: {note}" if note else "")
    if act == "status_change":
        lab = {"on_track": "Aman", "at_risk": "Perlu perhatian", "delayed": "Tersendat", "on_hold": "Ditunda", "dropped": "Dihentikan", "done": "Sudah launch"}
        return f"{lab.get(frm, frm)} → {lab.get(to, to)}" + (f". {note}" if note else "")
    if act == "launch":
        return note or "Produk diluncurkan"
    if isinstance(note, str) and note:
        return note
    return ""


@app.get("/api/changes")
def list_changes(frm: str = "", to: str = "", projectId: str = "", by: str = "", group: str = "", limit: int = 300, me=Depends(current_member)):
    require(is_head(me), "Riwayat perubahan hanya untuk PID Head dan Admin")
    from datetime import datetime as _dt, timedelta as _td
    db = get_db()
    q = {}
    try:
        rng = {}
        if frm:
            rng["$gte"] = _dt.fromisoformat(frm[:10]).replace(tzinfo=config.TZ).astimezone(_tz.utc).isoformat()
        if to:
            rng["$lt"] = (_dt.fromisoformat(to[:10]).replace(tzinfo=config.TZ) + _td(days=1)).astimezone(_tz.utc).isoformat()
        if rng:
            q["at"] = rng
    except ValueError:
        raise HTTPException(400, "Format tanggal harus YYYY-MM-DD")
    if projectId:
        q["projectId"] = projectId
    if by:
        q["byName"] = by
    if group:
        if group not in CHANGE_GROUPS:
            raise HTTPException(400, "Jenis perubahan tidak dikenal")
        q["action"] = {"$in": [k for k, v in CHANGE_ACTIONS.items() if v[0] == group]}
    limit = max(1, min(int(limit), 1000))
    rows = clean_all(db.activity.find(q).sort("at", -1).limit(limit + 1))
    names = {p["id"]: p["nama"] for p in db.projects.find({}, {"id": 1, "nama": 1})}
    out = []
    for a in rows[:limit]:
        g, label = CHANGE_ACTIONS.get(a.get("action"), ("proyek", "Perubahan"))
        note = a.get("note")
        if isinstance(note, dict):
            a = {**a, "note": " ".join(str(v) for v in note.values())}
        pid = a.get("projectId")
        out.append({"id": a["id"], "at": a["at"], "by": a.get("byName") or "Sistem", "group": g, "groupLabel": CHANGE_GROUPS[g], "label": label,
                    "text": re.sub(rf"^{re.escape(label)}:\s*", "", _change_text(a)), "projectId": pid if pid in names else None,
                    "project": names.get(pid) or a.get("projectName"), "projectDeleted": bool(pid and pid not in names)})
    people = sorted({x for x in db.activity.distinct("byName") if x})
    return {"rows": out, "more": len(rows) > limit, "groups": CHANGE_GROUPS, "people": people,
            "projects": [{"id": k, "nama": v} for k, v in sorted(names.items(), key=lambda kv: kv[1])]}


# ---------- Notifikasi ke HP (Web Push) ----------
@app.get("/api/push")
def push_info(me=Depends(current_member)):
    return {"publicKey": PUSH.keys()[0], "devices": PUSH.count(me["id"])}


@app.post("/api/push/subscribe")
def push_subscribe(request: Request, body: dict = Body(...), me=Depends(current_member)):
    try:
        PUSH.subscribe(me["id"], body.get("subscription"), request.headers.get("user-agent", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"devices": PUSH.count(me["id"])}


@app.post("/api/push/unsubscribe")
def push_unsubscribe(body: dict = Body(...), me=Depends(current_member)):
    PUSH.unsubscribe(me["id"], body.get("endpoint") or "")
    return {"devices": PUSH.count(me["id"])}


@app.post("/api/push/test")
def push_test(me=Depends(current_member)):
    n = PUSH.send([me["id"]], "Tes notifikasi PID Dashboard", "Notifikasi di perangkat ini sudah aktif.", "/#/saya")
    if not n:
        raise HTTPException(400, "Notifikasi belum aktif di perangkat mana pun, atau gagal terkirim. Aktifkan lagi di perangkat ini")
    return {"sent": n}


# ---------- Lupa PIN ----------
# PID Head / Admin: kode 6 digit langsung dikirim ke WhatsApp/email sendiri.
# Anggota lain: kirim permintaan ke PID Head/Admin -> Admin kirim kode -> anggota buat PIN baru sendiri.
RESET_TTL_MIN, RESET_MAX_TRY, RESET_COOLDOWN_S = 15, 5, 60


def _mask_phone(p):
    p = re.sub(r"\D", "", p or "")
    return f"{p[:4]}****{p[-2:]}" if len(p) >= 8 else ""


def _mask_email(e):
    if not e or "@" not in e:
        return ""
    u, d = e.split("@", 1)
    return f"{u[:2]}***@{d}"


def _self_reset(m):
    return m.get("isAdmin") or m.get("role") == "pid_head"


def _issue_code(m):
    """Create a reset code, deliver it via WhatsApp + email. Returns (code, delivered_to list)."""
    from datetime import datetime, timedelta, timezone
    code = f"{secrets.randbelow(1_000_000):06d}"
    exp = (datetime.now(timezone.utc) + timedelta(minutes=RESET_TTL_MIN)).isoformat()
    get_db().members.update_one({"id": m["id"]}, {"$set": {
        "resetCodeHash": hash_pin(code), "resetCodeExp": exp, "resetTries": 0, "resetSentAt": D.now_utc_iso()}})
    text = (f"*PID Dashboard*\nKode reset PIN untuk {m['name']}: *{code}*\n"
            f"Berlaku {RESET_TTL_MIN} menit. Jangan berikan kode ini ke siapa pun.")
    to = []
    if m.get("phone") and WA.send([m["phone"]], text, "pinReset", force=True).get("ok"):
        to.append(f"WhatsApp {_mask_phone(m['phone'])}")
    if m.get("email"):
        r = J.send_email([m["email"]], "Kode reset PIN PID Dashboard", text.replace("*", ""))
        if r.get("sent"):
            to.append(f"email {_mask_email(m['email'])}")
    return code, to


@app.post("/api/auth/forgot")
def forgot_pin(body: dict = Body(...)):
    from datetime import datetime, timezone
    db = get_db()
    m = db.members.find_one({"id": body.get("memberId"), "active": True})
    if not m or m.get("pending"):
        raise HTTPException(404, "Nama tidak ditemukan atau tidak aktif")
    m = clean(m)
    last = m.get("resetSentAt") or m.get("resetRequestedAt")
    if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < RESET_COOLDOWN_S:
        raise HTTPException(429, "Tunggu 1 menit sebelum meminta lagi")
    if _self_reset(m):
        _, to = _issue_code(m)
        if not to:
            db.members.update_one({"id": m["id"]}, {"$unset": {"resetCodeHash": "", "resetCodeExp": ""}})
            raise HTTPException(400, "Kode tidak bisa dikirim karena email belum terisi atau pengiriman email belum aktif. "
                                     "Masuk lewat link darurat (/?darurat) dengan PIN Admin, lalu reset PIN dari menu Anggota tim")
        return {"mode": "code", "message": f"Kode reset dikirim ke {' dan '.join(to)}"}
    db.members.update_one({"id": m["id"]}, {"$set": {"resetRequestedAt": D.now_utc_iso()}})
    PUSH.send_async(PUSH.approvers(), "Permintaan reset PIN", f"{m['name']} lupa PIN. Ketuk untuk kirim kode.", "/#/saya")
    WA.send_async(WA.phones(["pid_head"]) + [x.get("phone") for x in db.members.find({"isAdmin": True, "active": True})],
                  f"*Permintaan reset PIN*\n{m['name']} lupa PIN.\nBuka Saya → Akses & pendaftaran, lalu tekan *Kirim kode*.\n{WA.link()}",
                  "decisionRequest")
    return {"mode": "request", "message": "Permintaan terkirim ke PID Head/Admin. Minta kode reset 6 digit langsung ke PID Head/Admin, lalu tekan \"Sudah punya kode\"."}


@app.post("/api/auth/reset")
def reset_with_code(body: dict = Body(...)):
    from datetime import datetime, timezone
    db = get_db()
    m = db.members.find_one({"id": body.get("memberId"), "active": True})
    pin, code = str(body.get("pin", "")), str(body.get("code", "")).strip()
    if not m or not m.get("resetCodeHash"):
        raise HTTPException(400, "Belum ada kode reset. Tekan Lupa PIN terlebih dahulu")
    m = clean(m)
    if datetime.now(timezone.utc) > datetime.fromisoformat(m["resetCodeExp"]) or m.get("resetTries", 0) >= RESET_MAX_TRY:
        db.members.update_one({"id": m["id"]}, {"$unset": {"resetCodeHash": "", "resetCodeExp": ""}})
        raise HTTPException(400, "Kode sudah tidak berlaku. Minta kode baru")
    if not verify_pin(code, m["resetCodeHash"]):
        db.members.update_one({"id": m["id"]}, {"$inc": {"resetTries": 1}})
        raise HTTPException(401, f"Kode salah. Sisa percobaan {RESET_MAX_TRY - m.get('resetTries', 0) - 1}")
    if not re.fullmatch(r"\d{4,6}", pin):
        raise HTTPException(400, "PIN baru harus 4–6 digit angka")
    db.members.update_one({"id": m["id"]}, {"$set": {"pinHash": hash_pin(pin), "failedPins": 0, "lockedUntil": None},
                                           "$unset": {"resetCodeHash": "", "resetCodeExp": "", "resetTries": "", "resetRequestedAt": ""}})
    db.sessions.delete_many({"memberId": m["id"]})
    return {"token": new_session(m["id"]), "member": {k: m[k] for k in ("id", "name", "role", "isAdmin")}}


@app.post("/api/members/{mid}/reset-code")
def admin_send_reset_code(mid: str, me=Depends(current_member)):
    require(me.get("isAdmin") or is_head(me), "Hanya PID Head/Admin yang dapat mengirim kode reset")
    m = get_db().members.find_one({"id": mid, "active": True})
    if not m:
        raise HTTPException(404, "Anggota tidak ditemukan")
    code, to = _issue_code(clean(m))
    get_db().members.update_one({"id": mid}, {"$unset": {"resetRequestedAt": ""}})
    _audit(me, "member_pin", f"Kode reset PIN dibuat untuk {m['name']}")
    return {"code": code, "sentTo": to, "minutes": RESET_TTL_MIN}


@app.post("/api/auth/admin-login")
def admin_login(request: Request, body: dict = Body(...)):
    db = get_db()
    s = S.get_settings()
    pin = str(body.get("pin", ""))
    ok = verify_pin(pin, s["adminPinHash"]) if s.get("adminPinHash") else pin == config.DEFAULT_ADMIN_PIN
    if not ok:
        crk.record_sync("gagal masuk", None, request, name="Admin PIN", detail="Admin PIN salah")
        raise HTTPException(401, "Admin PIN salah")
    admin = db.members.find_one({"isAdmin": True, "active": True})
    if not admin:
        raise HTTPException(404, "Belum ada Admin. Register user pertama terlebih dahulu")
    crk.record_sync("masuk", clean(admin), request, detail="lewat Admin PIN")
    return {"token": new_session(admin["id"]), "member": {k: admin[k] for k in ("id", "name", "role", "isAdmin")}}


@app.post("/api/auth/logout")
def logout(request: Request):
    token = request.headers.get("authorization", "").replace("Bearer", "").strip()
    sess = get_db().sessions.find_one({"token": token}) if token else None
    m = get_db().members.find_one({"id": sess["memberId"]}) if sess else None
    if m:
        crk.record_sync("keluar", clean(m), request)
    get_db().sessions.delete_one({"token": token})
    return {"ok": True}


@app.get("/api/state")
def state(me=Depends(current_member)):
    return S.build_state(me)


# ======================= projects =======================
class ProjectIn(BaseModel):
    nama: str = Field(min_length=2, max_length=80)
    category: str
    subType: list[str] = []
    slotId: str | None = None
    targetLaunch: str | None = None
    objective: str = ""
    picId: str | None = None


@app.post("/api/projects")
def create_project(body: ProjectIn, me=Depends(current_member)):
    require(is_editor(me))
    db = get_db()
    if body.category not in D.CATEGORIES:
        raise HTTPException(400, "Pilih kategori yang tersedia")
    if body.category == "varian_cimol" and not body.subType:
        raise HTTPException(400, "Pilih minimal 1 jenis varian: Bumbu, Isian, Kuah, atau Saos")
    target = body.targetLaunch
    slot = None
    if body.slotId:
        slot = db.slots.find_one({"id": body.slotId})
        if not slot:
            raise HTTPException(404, "Slot tidak ditemukan")
        if slot["category"] != body.category:
            raise HTTPException(400, "Slot tidak sesuai kategori proyek")
        if slot.get("projectId"):
            other = db.projects.find_one({"id": slot["projectId"]})
            if other and other.get("status") != "dropped":
                raise HTTPException(409, f"Slot sudah dipakai proyek {other['kode']}")
        target = target or f"{slot['period']}-01"
    settings = S.get_settings()
    prefix = D.project_code_prefix(body.category, target)
    used = [int(x["kode"].rsplit("-", 1)[1]) for x in db.projects.find({"kode": {"$regex": f"^{prefix}-"}}, {"kode": 1})]
    n = max(used, default=0) + 1
    kode = f"{prefix}-{n:02d}"
    stages = D.empty_stages()
    D.back_schedule(stages, target, settings["slaDays"][body.category])
    stages[0]["state"] = "in_progress"
    stages[0]["actualStart"] = D.fdate(D.today())
    now = D.now_utc_iso()
    p = {"id": D.new_id(), "kode": kode, "nama": body.nama.strip(), "category": body.category,
         "subType": body.subType if body.category == "varian_cimol" else [], "slotId": slot["id"] if slot else None,
         "targetLaunch": target, "currentStage": 1, "status": "on_track", "statusNote": "", "picId": body.picId or me["id"],
         "objective": body.objective, "stages": stages,
         "handoff": [dict(h, done=False, na=False, pic="") for h in D.DEFAULT_HANDOFF],
         "createdAt": now, "updatedAt": now, "updatedBy": me["name"], "lastActivityAt": now, "launchedAt": None}
    db.projects.insert_one(p)
    if slot:
        db.slots.update_one({"id": slot["id"]}, {"$set": {"projectId": p["id"]}})
    S.log_activity(p["id"], me, "create", note=f"Proyek dibuat ({kode})")
    return _project_detail(p["id"])


@app.get("/api/projects/{pid}")
def get_project(pid: str, me=Depends(current_member)):
    return _project_detail(pid)


@app.put("/api/projects/{pid}")
def update_project(pid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    db = get_db()
    p = _project(pid)
    upd = {}
    for k in ("nama", "objective", "picId", "subType"):
        if k in body:
            upd[k] = body[k]
    if "slotId" in body and body["slotId"] != p.get("slotId"):
        if p.get("slotId"):
            db.slots.update_one({"id": p["slotId"]}, {"$set": {"projectId": None}})
        if body["slotId"]:
            slot = db.slots.find_one({"id": body["slotId"]})
            if not slot or slot["category"] != p["category"]:
                raise HTTPException(400, "Slot tidak valid untuk kategori ini")
            if slot.get("projectId") and slot["projectId"] != pid:
                other = db.projects.find_one({"id": slot["projectId"]})
                if other and other.get("status") != "dropped":
                    raise HTTPException(409, f"Slot sudah dipakai proyek {other['kode']}")
            db.slots.update_one({"id": slot["id"]}, {"$set": {"projectId": pid}})
            if "targetLaunch" not in body:
                body["targetLaunch"] = f"{slot['period']}-01"
        upd["slotId"] = body["slotId"]
    if "targetLaunch" in body and body["targetLaunch"] != p.get("targetLaunch"):
        upd["targetLaunch"] = body["targetLaunch"] or None
        stages = p["stages"]
        D.back_schedule(stages, upd["targetLaunch"], S.get_settings()["slaDays"][p["category"]],
                        keep_overrides=not body.get("resetPlanned"))
        upd["stages"] = stages
    _save_project(p, upd)
    S.log_activity(pid, me, "edit", note="Data proyek diubah: " + ", ".join(upd.keys()))
    return _project_detail(pid)


@app.post("/api/projects/{pid}/stage")
def move_stage(pid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me), "Hanya PID Supervisor / PID Head yang dapat memindahkan stage")
    p = _project(pid)
    if p["status"] in ("done", "dropped"):
        raise HTTPException(400, "Proyek sudah selesai/dropped. Reopen terlebih dahulu")
    cur = p["currentStage"]
    to = int(body.get("to", 0))
    note = (body.get("note") or "").strip()
    st = p["stages"][cur - 1]
    today = D.fdate(D.today())
    if to == cur and st["state"] == "not_started":
        st["state"], st["actualStart"] = "in_progress", today
        _save_project(p, {"stages": p["stages"], "status": "on_track"})
        S.log_activity(pid, me, "stage_start", to=cur, note=note or f"Mulai {D.STAGES[cur - 1]['nama']}")
        return _project_detail(pid)
    nxt, prv = _next_active(p, cur, 1), _next_active(p, cur, -1)
    if to == nxt:
        if st["state"] == "not_started":
            raise HTTPException(400, "Mulai stage ini terlebih dahulu")
        _gate(p, cur)
        st["state"], st["actualEnd"] = "done", today
        if nxt == 8:
            p["status"] = "done"
            _save_project(p, {"stages": p["stages"], "status": "done", "launchedAt": (st.get("details") or {}).get("launchDate") or today})
            _promote_kandidat(pid, 8)
            S.log_activity(pid, me, "launch", frm=cur, to="launch", note=note or "Prototype Final selesai — produk launch")
            LB.sync_async(pid)
            return _project_detail(pid)
        ns = p["stages"][nxt - 1]
        ns["state"], ns["actualStart"], ns["actualEnd"] = "in_progress", today, None
        if nxt in D.DECISION_STAGES:
            ns["decision"], ns["decisionRequested"] = None, False
        _save_project(p, {"stages": p["stages"], "currentStage": nxt,
                          "status": p["status"] if p["status"] in ("blocked",) else "on_track"})
        _promote_kandidat(pid, nxt)
        S.log_activity(pid, me, "stage_advance", frm=cur, to=nxt, note=note)
        if nxt == 7:
            LB.sync_async(pid)
        return _project_detail(pid)
    if to == prv and prv >= 1:
        if not note:
            raise HTTPException(400, "Tulis alasan sebelum kembali ke stage sebelumnya")
        st["state"], st["actualStart"] = "not_started", None
        if cur in D.DECISION_STAGES:
            st["decision"], st["decisionRequested"] = None, False
        ps = p["stages"][prv - 1]
        ps["state"], ps["actualEnd"] = "in_progress", None
        if prv in D.DECISION_STAGES:
            ps["decision"], ps["decisionRequested"] = None, False
        _save_project(p, {"stages": p["stages"], "currentStage": prv})
        S.log_activity(pid, me, "stage_back", frm=cur, to=prv, note=note)
        return _project_detail(pid)
    raise HTTPException(400, "Stage hanya bisa maju/mundur satu langkah. Gunakan Skip stage untuk melewati stage")


@app.post("/api/projects/{pid}/skip")
def skip_stage(pid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    p = _project(pid)
    reason = (body.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "Tulis alasan skip stage")
    cur = p["currentStage"]
    if cur in (1, 7):
        raise HTTPException(400, "Stage Pencarian Ide dan Prototype Final tidak dapat di-skip")
    nxt = _next_active(p, cur, 1)
    st = p["stages"][cur - 1]
    st.update({"state": "skipped", "skipReason": reason, "actualStart": None, "actualEnd": None})
    ns = p["stages"][nxt - 1]
    ns["state"], ns["actualStart"] = "in_progress", D.fdate(D.today())
    D.back_schedule(p["stages"], p.get("targetLaunch"), S.get_settings()["slaDays"][p["category"]])
    _save_project(p, {"stages": p["stages"], "currentStage": nxt})
    if cur <= 2:
        for k in clean_all(get_db().kandidat.find({"projectId": pid, "status": "ide"})):
            _set_kandidat_status(k, "lolos_screening")
    _promote_kandidat(pid, nxt)
    S.log_activity(pid, me, "skip", frm=cur, to=nxt, note=reason)
    return _project_detail(pid)


@app.post("/api/projects/{pid}/status")
def set_status(pid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    p = _project(pid)
    status = body.get("status")
    note = (body.get("note") or "").strip()
    if status not in ("on_track", "at_risk", "blocked"):
        raise HTTPException(400, "Status hanya bisa On track, At risk, atau Blocked")
    if status in ("at_risk", "blocked") and not note:
        raise HTTPException(400, "Tulis catatan penyebab status At risk / Blocked")
    if p["status"] in ("done", "dropped"):
        raise HTTPException(400, "Proyek sudah selesai/dropped")
    _save_project(p, {"status": status, "statusNote": note})
    S.log_activity(pid, me, "status_change", frm=p["status"], to=status, note=note)
    if status == "blocked" and p["status"] != "blocked":
        WA.send_async(WA.phones(["pid_head"]),
                      f"*Proyek BLOCKED* (PID)\n{p['nama']} · {p['kode']}\nStage {D.STAGES[p['currentStage'] - 1]['roman']} "
                      f"{D.STAGES[p['currentStage'] - 1]['nama']}\nPenyebab: {note}\nOleh {me['name']}\n\n{WA.link(pid)}", "blocked")
    return _project_detail(pid)


@app.post("/api/projects/{pid}/reopen")
def reopen(pid: str, body: dict = Body(default={}), me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head yang dapat reopen proyek")
    p = _project(pid)
    if p["status"] != "dropped":
        raise HTTPException(400, "Hanya proyek dropped yang dapat di-reopen")
    st = p["stages"][p["currentStage"] - 1]
    st["decision"], st["decisionRequested"] = None, False
    _save_project(p, {"status": "on_track", "stages": p["stages"]})
    S.log_activity(pid, me, "reopen", note=body.get("note") or "Proyek dibuka kembali")
    return _project_detail(pid)


@app.post("/api/projects/{pid}/request-decision")
def request_decision(pid: str, body: dict = Body(default={}), me=Depends(current_member)):
    require(is_editor(me) or me["role"] == "pid_staff")
    p = _project(pid)
    cur = p["currentStage"]
    if cur not in D.DECISION_STAGES:
        raise HTTPException(400, "Stage ini tidak membutuhkan keputusan PID Head")
    st = p["stages"][cur - 1]
    if st["state"] != "in_progress":
        raise HTTPException(400, "Mulai stage ini terlebih dahulu")
    st["decisionRequested"], st["decision"] = True, None
    _save_project(p, {"stages": p["stages"]})
    S.log_activity(pid, me, "decision_request", to=cur, note=body.get("note"))
    heads = [m["email"] for m in clean_all(get_db().members.find({"role": "pid_head", "active": True}))]
    PUSH.send_async(PUSH.approvers(), f"Butuh keputusan: {p['nama']}",
                    f"{me['name']} minta keputusan lanjut, revisi, atau stop di langkah {D.STAGES[cur - 1]['nama']}."
                    + (f" Catatan: {body.get('note')}" if body.get("note") else ""), f"/#/proyek/{pid}")
    J.send_email(heads, f"Keputusan dibutuhkan: {p['nama']}",
                 f"{me['name']} meminta keputusan Go / Revisi / Drop untuk {p['nama']} ({p['kode']}) di stage "
                 f"{D.STAGES[cur - 1]['roman']} {D.STAGES[cur - 1]['nama']}.\n{body.get('note') or ''}")
    WA.send_async(WA.phones(["pid_head"]),
                  f"*Keputusan dibutuhkan* (PID)\n{p['nama']} · {p['kode']}\nStage {D.STAGES[cur - 1]['roman']} {D.STAGES[cur - 1]['nama']}\n"
                  f"Diminta oleh {me['name']}" + (f"\nCatatan: {body.get('note')}" if body.get('note') else "") +
                  f"\n\nGo / Revisi / Drop: {WA.link(pid)}", "decisionRequest")
    return _project_detail(pid)


@app.post("/api/projects/{pid}/decision")
def decide(pid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head yang dapat memberi keputusan Go / Revisi / Drop")
    db = get_db()
    p = _project(pid)
    cur = p["currentStage"]
    dec = body.get("decision")
    if dec not in ("go", "revisi", "drop"):
        raise HTTPException(400, "Pilih keputusan Go, Revisi, atau Drop")
    if cur not in D.DECISION_STAGES:
        raise HTTPException(400, "Stage ini tidak membutuhkan keputusan")
    st = p["stages"][cur - 1]
    if st["state"] != "in_progress" or p["status"] in ("done", "dropped"):
        raise HTTPException(400, "Keputusan hanya bisa diberikan pada stage yang sedang berjalan")
    st.update({"decision": dec, "decisionNote": body.get("note") or "", "decidedBy": me["name"], "decidedAt": D.now_utc_iso(),
               "decisionRequested": False})
    for kid, kdec in (body.get("kandidat") or {}).items():
        k = db.kandidat.find_one({"id": kid, "projectId": pid})
        if k and kdec == "drop":
            _set_kandidat_status(clean(k), "drop")
    upd = {"stages": p["stages"]}
    if dec == "drop":
        upd["status"] = "dropped"
        if p.get("slotId"):
            db.slots.update_one({"id": p["slotId"]}, {"$set": {"projectId": None}})
            upd["slotId"] = None
        for k in clean_all(db.kandidat.find({"projectId": pid, "status": {"$in": list(CONTINUING)}})):
            _set_kandidat_status(k, "drop")
    _save_project(p, upd)
    S.log_activity(pid, me, "decision", to=dec, note=body.get("note"))
    label = {"go": "GO", "revisi": "REVISI", "drop": "DROP"}[dec]
    PUSH.send_async([p.get("picId")], f"Keputusan {'Lanjut' if dec == 'go' else 'Revisi' if dec == 'revisi' else 'Stop'}: {p['nama']}",
                    f"Oleh {me['name']}." + (f" Catatan: {body.get('note')}" if body.get("note") else ""), f"/#/proyek/{pid}")
    WA.send_async(WA.phones(ids=[p.get("picId")]),
                  f"*Keputusan {label}* (PID)\n{p['nama']} · {p['kode']}\nStage {D.STAGES[cur - 1]['roman']} {D.STAGES[cur - 1]['nama']}\n"
                  f"Oleh {me['name']}" + (f"\nCatatan: {body.get('note')}" if body.get('note') else "") +
                  ("\n\nSilakan lanjut ke stage berikutnya." if dec == "go" else "\n\nSlot launch proyek ini dikosongkan." if dec == "drop" else "\n\nPerbaiki lalu minta keputusan ulang.") +
                  f"\n{WA.link(pid)}", "decisionResult")
    return _project_detail(pid)


@app.put("/api/projects/{pid}/stages/{n}")
def update_stage(pid: str, n: int, body: dict = Body(...), me=Depends(current_member)):
    if not 1 <= n <= 7:
        raise HTTPException(400, "Stage tidak valid")
    staff_ok = me["role"] == "pid_staff" and n in (5, 6)
    require(is_editor(me) or staff_ok)
    p = _project(pid)
    st = p["stages"][n - 1]
    if "plannedStart" in body or "plannedEnd" in body:
        require(is_editor(me))
        st["plannedStart"] = body.get("plannedStart", st["plannedStart"])
        st["plannedEnd"] = body.get("plannedEnd", st["plannedEnd"])
        if st["plannedStart"] and st["plannedEnd"] and st["plannedStart"] > st["plannedEnd"]:
            raise HTTPException(400, "Tanggal mulai harus sebelum tanggal selesai")
        st["plannedOverride"] = True
    if body.get("resetPlanned"):
        st["plannedOverride"] = False
        D.back_schedule(p["stages"], p.get("targetLaunch"), S.get_settings()["slaDays"][p["category"]])
    if "notes" in body:
        st["notes"] = body["notes"]
    if "details" in body and isinstance(body["details"], dict):
        det = dict(st.get("details") or {})
        det.update(body["details"])
        if n == 7:
            try:
                hf, hp = D.num(det.get("hargaFinal")), D.num(det.get("hppFinal"))
            except ValueError as e:
                raise HTTPException(400, str(e))
            for key, val in (("hargaFinal", hf), ("hppFinal", hp)):
                if det.get(key) not in (None, ""):
                    det[key] = val
            det["foodCostPct"] = round(hp / hf * 100, 1) if hf and hp else None
        st["details"] = det
    _save_project(p, {"stages": p["stages"]})
    S.log_activity(pid, me, "edit", to=n, note=f"Update data stage {D.STAGES[n - 1]['roman']}")
    return _project_detail(pid)


@app.put("/api/projects/{pid}/handoff")
def update_handoff(pid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    p = _project(pid)
    items = body.get("items")
    if not isinstance(items, list):
        raise HTTPException(400, "Format checklist tidak valid")
    _save_project(p, {"handoff": items})
    S.log_activity(pid, me, "edit", note="Update checklist hand-off")
    LB.sync_async(pid)
    return _project_detail(pid)


@app.delete("/api/projects/{pid}")
def delete_project(pid: str, me=Depends(current_member)):
    require(is_head(me) or me.get("role") == "pid_supervisor", "Hanya PID Head, PID Supervisor, atau Admin yang dapat menghapus proyek")
    db = get_db()
    p = _project(pid)
    if p.get("slotId"):
        db.slots.update_one({"id": p["slotId"]}, {"$set": {"projectId": None}})
    kids = [k["id"] for k in db.kandidat.find({"projectId": pid})]
    db.bom.delete_many({"kandidatId": {"$in": kids}})
    db.kandidat.delete_many({"projectId": pid})
    db.surveys.delete_many({"projectId": pid})
    db.responses.delete_many({"projectId": pid})
    for f in list(db.files.find({"projectId": pid})):
        try:
            ST.delete(f)
        except Exception:
            pass
    db.files.delete_many({"projectId": pid})
    db.activity.update_many({"projectId": pid}, {"$set": {"projectName": p["nama"], "projectDeleted": True}})
    _audit(me, "project_delete", f"Proyek {p['nama']} ({p['kode']}) dihapus beserta seluruh isinya")
    db.comments.delete_many({"projectId": pid})
    db.projects.delete_one({"id": pid})
    return {"ok": True}


@app.get("/api/projects/{pid}/timeline")
def timeline(pid: str, me=Depends(current_member)):
    return _timeline(pid)


@app.post("/api/projects/{pid}/comments")
def comment(pid: str, body: dict = Body(...), me=Depends(current_member)):
    p = _project(pid)
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "Komentar tidak boleh kosong")
    db = get_db()
    c = {"id": D.new_id(), "projectId": pid, "kandidatId": body.get("kandidatId"), "byId": me["id"], "byName": me["name"],
         "at": D.now_utc_iso(), "text": text}
    db.comments.insert_one(c)
    db.projects.update_one({"id": pid}, {"$set": {"lastActivityAt": c["at"]}})
    mentioned = [m for m in clean_all(db.members.find({"active": True})) if f"@{m['name'].lower()}" in text.lower()]
    if mentioned:
        J.send_email([m["email"] for m in mentioned], f"{me['name']} menyebut Anda di {p['nama']}", text)
    return clean(c)


# ======================= kandidat & BOM =======================
KANDIDAT_EDITOR_FIELDS = {"nama", "deskripsi", "sumberIde", "sumberDetail", "referensi", "status", "estHargaJual", "estHpp",
                          "concept", "recipe", "testResult", "photos"}
KANDIDAT_STAFF_FIELDS = {"recipe", "testResult", "photos"}


@app.post("/api/kandidat")
def add_kandidat(body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    p = _project(body.get("projectId", ""))
    nama = (body.get("nama") or "").strip()
    if len(nama) < 2:
        raise HTTPException(400, "Isi nama kandidat ide")
    k = {"id": D.new_id(), "projectId": p["id"], "nama": nama, "deskripsi": body.get("deskripsi", ""),
         "sumberIde": body.get("sumberIde") or "Internal", "sumberDetail": body.get("sumberDetail", ""),
         "referensi": body.get("referensi") or [], "status": "ide", "maxStatus": "ide", "screeningScores": {},
         "estHargaJual": None, "estHpp": None, "concept": {}, "recipe": {}, "testResult": {}, "photos": [],
         "createdAt": D.now_utc_iso()}
    get_db().kandidat.insert_one(k)
    S.log_activity(p["id"], me, "kandidat_add", note=f"Kandidat ditambahkan: {nama}", kandidat_id=k["id"])
    return clean(k)


@app.put("/api/kandidat/{kid}")
def update_kandidat(kid: str, body: dict = Body(...), me=Depends(current_member)):
    k = _kandidat(kid)
    allowed = KANDIDAT_EDITOR_FIELDS if is_editor(me) else KANDIDAT_STAFF_FIELDS if me["role"] == "pid_staff" else set()
    bad = set(body) - allowed
    require(not bad and bool(allowed))
    if "status" in body and body["status"] not in D.KANDIDAT_STATUSES:
        raise HTTPException(400, "Status kandidat tidak valid")
    upd = {}
    for key, v in body.items():
        if key in ("concept", "recipe", "testResult") and isinstance(v, dict):
            merged = dict(k.get(key) or {})
            merged.update(v)
            upd[key] = merged
        else:
            upd[key] = v
    if "status" in body:
        upd["statusManual"] = True
    get_db().kandidat.update_one({"id": kid}, {"$set": upd})
    if "status" in body:
        _set_kandidat_status(k, body["status"])
    S.log_activity(k["projectId"], me, "kandidat_edit", note=f"Update kandidat {k['nama']}: {', '.join(body)}", kandidat_id=kid)
    return {"ok": True}


@app.delete("/api/kandidat/{kid}")
def delete_kandidat(kid: str, me=Depends(current_member)):
    require(is_editor(me))
    k = _kandidat(kid)
    get_db().bom.delete_many({"kandidatId": kid})
    get_db().kandidat.delete_one({"id": kid})
    S.log_activity(k["projectId"], me, "kandidat_delete", note=f"Kandidat dihapus: {k['nama']}")
    return {"ok": True}


@app.put("/api/kandidat/{kid}/scores")
def score_kandidat(kid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    k = _kandidat(kid)
    settings = S.get_settings()
    try:
        scores = {key: D.num(v) for key, v in (body.get("scores") or {}).items() if v not in (None, "")}
    except ValueError as e:
        raise HTTPException(400, str(e))
    for c in settings["screeningCriteria"]:
        v = scores.get(c["id"])
        if v is not None and not (1 <= float(v) <= 5):
            raise HTTPException(400, "Skor harus 1–5")
    total = D.screening_total(scores, settings["screeningCriteria"])
    upd = {"screeningScores": scores, "screeningTotal": total}
    for f in ("estHargaJual", "estHpp"):
        if f in body:
            upd[f] = D.num(body[f])
    suggested = None
    auto = k["status"] in ("ide", "lolos_screening", "gugur") and not k.get("statusManual")
    if total is not None:
        suggested = "lolos_screening" if total >= settings["screeningPassScore"] else "gugur"
    elif auto and k["status"] != "ide":
        upd["status"] = "ide"
    if suggested and auto:
        upd["status"] = suggested
        if suggested == "lolos_screening" and RANK.get(k.get("maxStatus", "ide"), 0) < 1:
            upd["maxStatus"] = "lolos_screening"
    get_db().kandidat.update_one({"id": kid}, {"$set": upd})
    S.log_activity(k["projectId"], me, "score", note=f"Scoring {k['nama']}: {total}", kandidat_id=kid)
    return {"ok": True, "screeningTotal": total, "suggested": suggested}


def _validate_bom(k, body):
    db = get_db()
    p = _project(k["projectId"])
    vid = body.get("vendorId") or None
    if vid:
        v = db.vendors.find_one({"id": vid})
        if not v:
            raise HTTPException(404, "Vendor tidak ditemukan")
        if v.get("statusVendor") == "blacklist":
            raise HTTPException(400, f"Vendor {v['nama']} berstatus blacklist dan tidak dapat dipilih")
    elif p["category"] == "online_food" and not body.get("inhouse"):
        raise HTTPException(400, "Bahan Online Food wajib memilih vendor (atau tandai in-house)")
    if not (body.get("bahan") or "").strip():
        raise HTTPException(400, "Isi nama bahan")
    if body.get("unit", "g") not in ("g", "ml", "pcs"):
        raise HTTPException(400, "Satuan harus g, ml, atau pcs")
    try:
        qty, harga = D.num(body.get("qty"), 0), D.num(body.get("hargaPerUnit"), 0)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if qty <= 0:
        raise HTTPException(400, "Isi qty bahan per porsi lebih dari 0")
    if harga < 0:
        raise HTTPException(400, "Harga bahan tidak boleh negatif")
    auto = body.get("autoPrice", True) if vid else False
    if vid and not harga:
        pr = PR.current_price(vid, body["bahan"])
        if pr and PR.UNIT_FOR_BOM.get(pr["unit"]) == body.get("unit", "g"):
            harga = pr["harga"]
    return {"bahan": body["bahan"].strip(), "vendorId": vid, "inhouse": bool(body.get("inhouse")), "autoPrice": bool(auto),
            "qty": qty, "unit": body.get("unit", "g"), "hargaPerUnit": harga, "versi": (body.get("versi") or "v1").strip()}


@app.post("/api/kandidat/{kid}/bom")
def add_bom(kid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me) or me["role"] == "pid_staff")
    k = _kandidat(kid)
    line = _validate_bom(k, body)
    line.update({"id": D.new_id(), "kandidatId": kid})
    line["biayaPerPorsi"] = round(D.bom_line_cost(line), 2)
    get_db().bom.insert_one(line)
    S.log_activity(k["projectId"], me, "bom", note=f"BOM {k['nama']}: + {line['bahan']}", kandidat_id=kid)
    PR.record_hpp(kid, f"Tambah bahan {line['bahan']}")
    return clean(line)


@app.put("/api/bom/{lid}")
def update_bom(lid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me) or me["role"] == "pid_staff")
    db = get_db()
    l = db.bom.find_one({"id": lid})
    if not l:
        raise HTTPException(404, "Baris BOM tidak ditemukan")
    k = _kandidat(l["kandidatId"])
    merged = {**clean(l), **body}
    line = _validate_bom(k, merged)
    line["biayaPerPorsi"] = round(D.bom_line_cost(line), 2)
    db.bom.update_one({"id": lid}, {"$set": line})
    PR.record_hpp(l["kandidatId"], f"Ubah bahan {line['bahan']}")
    return {"ok": True}


@app.delete("/api/bom/{lid}")
def delete_bom(lid: str, me=Depends(current_member)):
    require(is_editor(me) or me["role"] == "pid_staff")
    l = get_db().bom.find_one({"id": lid})
    get_db().bom.delete_one({"id": lid})
    if l:
        PR.record_hpp(l["kandidatId"], f"Hapus bahan {l['bahan']}")
    return {"ok": True}


# ======================= vendors =======================
VENDOR_FIELDS = ["nama", "kategoriBahan", "produkBahan", "kontakNama", "kontakHp", "email", "alamat", "kota", "moq",
                 "leadTimeHari", "termin", "sertifikatHalal", "halalNomor", "halalExpiry", "statusVendor", "rating", "catatan",
                 "attachments"]


def _vendor_out(v):
    v = clean(v)
    v["halalWarning"] = _halal_warning(v)
    db = get_db()
    kids = {l["kandidatId"] for l in db.bom.find({"vendorId": v["id"]})}
    pids = {k["projectId"] for k in db.kandidat.find({"id": {"$in": list(kids)}})}
    v["usedIn"] = [{"id": p["id"], "kode": p["kode"], "nama": p["nama"]} for p in db.projects.find({"id": {"$in": list(pids)}})]
    v["prices"] = PR.price_list(v["id"])["current"]
    v["files"] = [{k: f.get(k) for k in ("id", "name", "url", "kind", "contentType", "at", "byName")}
                  for f in db.files.find({"vendorId": v["id"]})]
    return v


@app.get("/api/vendors")
def list_vendors(kategori: str = "", status: str = "", me=Depends(current_member)):
    q = {}
    if kategori:
        q["kategoriBahan"] = kategori
    if status:
        q["statusVendor"] = status
    vs = [_vendor_out(v) for v in get_db().vendors.find(q)]
    return sorted(vs, key=lambda v: v["nama"].lower())


@app.post("/api/vendors")
def create_vendor(body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    if len((body.get("nama") or "").strip()) < 2:
        raise HTTPException(400, "Isi nama vendor")
    if body.get("statusVendor", "prospek") not in D.VENDOR_STATUSES:
        raise HTTPException(400, "Status vendor tidak valid")
    if body.get("kontakHp") and not re.fullmatch(r"(08|628)\d{7,12}", body["kontakHp"]):
        raise HTTPException(400, "Nomor HP vendor harus diawali 08, contoh 081234567890")
    v = {k: body.get(k) for k in VENDOR_FIELDS}
    v.update({"id": D.new_id(), "statusVendor": body.get("statusVendor") or "prospek", "updatedAt": D.now_utc_iso(),
              "produkBahan": body.get("produkBahan") or [], "attachments": body.get("attachments") or []})
    get_db().vendors.insert_one(v)
    _audit(me, "vendor_add", f"Vendor ditambahkan: {v['nama']}")
    return _vendor_out(get_db().vendors.find_one({"id": v["id"]}))


@app.put("/api/vendors/{vid}")
def update_vendor(vid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    db = get_db()
    if not db.vendors.find_one({"id": vid}):
        raise HTTPException(404, "Vendor tidak ditemukan")
    if "statusVendor" in body and body["statusVendor"] not in D.VENDOR_STATUSES:
        raise HTTPException(400, "Status vendor tidak valid")
    upd = {k: body[k] for k in VENDOR_FIELDS if k in body}
    old = clean(db.vendors.find_one({"id": vid}))
    changed = [VENDOR_LABELS.get(k, k) for k in upd if old.get(k) != upd[k]]
    upd["updatedAt"] = D.now_utc_iso()
    db.vendors.update_one({"id": vid}, {"$set": upd})
    if changed:
        _audit(me, "vendor_edit", f"Vendor {old.get('nama')}: {', '.join(changed)} diubah"
               + (f" (status {old.get('statusVendor')} → {upd['statusVendor']})" if upd.get("statusVendor") and upd["statusVendor"] != old.get("statusVendor") else ""))
    return _vendor_out(db.vendors.find_one({"id": vid}))


@app.delete("/api/vendors/{vid}")
def delete_vendor(vid: str, me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head / Admin yang dapat menghapus vendor")
    if get_db().bom.count_documents({"vendorId": vid}):
        raise HTTPException(400, "Vendor masih dipakai di BOM. Ubah status menjadi blacklist bila tidak dipakai lagi")
    v = get_db().vendors.find_one({"id": vid}) or {}
    get_db().vendors.delete_one({"id": vid})
    _audit(me, "vendor_delete", f"Vendor dihapus: {v.get('nama') or vid}")
    return {"ok": True}


# ======================= files =======================
@app.post("/api/files")
async def upload_file(file: UploadFile = File(...), projectId: str = Form(""), kandidatId: str = Form(""),
                      vendorId: str = Form(""), kind: str = Form("photo"), stage: int = Form(0), me=Depends(current_member)):
    require(me["role"] != "viewer", "Viewer tidak dapat upload file")
    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, "Ukuran file maksimal 10 MB")
    fid = D.new_id()
    ext = os.path.splitext(file.filename or "")[1].lower() or ".bin"
    ctype = file.content_type or "application/octet-stream"
    if ctype.startswith("image/"):
        try:
            from PIL import Image, ImageOps
            img = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
            img.thumbnail((1600, 1600))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=85)
            data, ext, ctype = buf.getvalue(), ".jpg", "image/jpeg"
        except Exception:
            pass
    loc = ST.save(fid + ext, data, ctype)
    meta = {"id": fid, "name": file.filename, **loc, "contentType": ctype, "size": len(data), "kind": kind,
            "projectId": projectId or None, "kandidatId": kandidatId or None, "vendorId": vendorId or None,
            "stage": stage or None, "byId": me["id"], "byName": me["name"], "at": D.now_utc_iso(), "url": f"/api/files/{fid}"}
    get_db().files.insert_one(meta)
    if kind == "photo" and kandidatId:
        get_db().kandidat.update_one({"id": kandidatId}, {"$addToSet": {"photos": meta["url"]}})
    if projectId:
        S.log_activity(projectId, me, "file", to=stage or None, note=f"Upload {file.filename}", kandidat_id=kandidatId or None)
    out = clean(meta)
    out.pop("path", None)
    out.pop("key", None)
    return out


@app.delete("/api/files/{fid}")
def delete_file(fid: str, me=Depends(current_member)):
    db = get_db()
    m = db.files.find_one({"id": fid})
    if not m:
        raise HTTPException(404, "File tidak ditemukan")
    require(is_editor(me) or m.get("byId") == me["id"], "Hanya pengupload atau PID Supervisor / Head yang dapat menghapus file")
    db.files.delete_one({"id": fid})
    url = f"/api/files/{fid}"
    db.kandidat.update_many({"photos": url}, {"$pull": {"photos": url}})
    ST.delete(m)
    return {"ok": True}


@app.get("/api/files/{fid}")
def get_file(fid: str):
    m = get_db().files.find_one({"id": fid})
    if not m:
        raise HTTPException(404, "File tidak ditemukan")
    if m.get("storage") == "s3":
        return RedirectResponse(ST.url_for(m), status_code=302)
    if not m.get("path") or not os.path.exists(m["path"]):
        raise HTTPException(404, "File tidak ditemukan")
    return FileResponse(m["path"], media_type=m["contentType"], filename=m.get("name"))


# ======================= slots =======================
@app.post("/api/slots")
def add_slot(body: dict = Body(...), me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head yang dapat mengatur slot launch")
    cat, period = body.get("category"), body.get("period")
    if cat not in D.CATEGORIES or not re.fullmatch(r"\d{4}-\d{2}", period or ""):
        raise HTTPException(400, "Isi kategori dan bulan slot (YYYY-MM)")
    s = {"id": D.new_id(), "category": cat, "period": period, "label": f"{D.CATEGORIES[cat]['label']} {D.period_label(period)}",
         "projectId": None, "note": body.get("note", ""), "auto": False}
    get_db().slots.insert_one(s)
    return clean(s)


@app.put("/api/slots/{sid}")
def update_slot(sid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head yang dapat mengatur slot launch")
    db = get_db()
    s = db.slots.find_one({"id": sid})
    if not s:
        raise HTTPException(404, "Slot tidak ditemukan")
    upd = {"auto": False}
    if body.get("period"):
        upd["period"] = body["period"]
        upd["label"] = f"{D.CATEGORIES[s['category']]['label']} {D.period_label(body['period'])}"
    if "note" in body:
        upd["note"] = body["note"]
    db.slots.update_one({"id": sid}, {"$set": upd})
    return clean(db.slots.find_one({"id": sid}))


@app.delete("/api/slots/{sid}")
def delete_slot(sid: str, me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head yang dapat mengatur slot launch")
    db = get_db()
    s = db.slots.find_one({"id": sid})
    if s and s.get("projectId"):
        p = db.projects.find_one({"id": s["projectId"]})
        if p and p.get("status") != "dropped":
            raise HTTPException(400, "Slot masih dipakai proyek. Pindahkan proyek ke slot lain terlebih dahulu")
    if s:
        db.settings.update_one({"id": "settings"}, {"$addToSet": {"suppressedSlots": f"{s['category']}|{s['period']}"}})
    db.slots.delete_one({"id": sid})
    return {"ok": True}


# ======================= reporting (public) =======================
def _check_token(t):
    if not t or not secrets.compare_digest(t, S.get_settings()["shareToken"]):
        raise HTTPException(404, "Link laporan tidak valid")


@app.get("/api/report")
def report(t: str = ""):
    _check_token(t)
    return S.report_payload()


def _kandidat_costs(ks):
    """HPP, harga, dan food cost per kandidat (untuk laporan periode)."""
    db, settings = get_db(), S.get_settings()
    for k in ks:
        bom = clean_all(db.bom.find({"kandidatId": k["id"]}))
        k["screeningTotal"] = S_total(k, settings)
        _, k["hpp"] = PR.kandidat_hpp(k, bom)
        k["porsiHpp"] = D.porsi_rows(k.get("recipe"), k.get("concept"), k["hpp"])
        k["foodCostPct"] = k["porsiHpp"][0]["foodCostPct"] if k["porsiHpp"] else None
    return ks


def _period(frm, to):
    try:
        settings = S.get_settings()
        projects, _ = S.all_projects_enriched(settings)
        return PRD.build(frm, to, _kandidat_costs, projects, settings)
    except ValueError as e:
        raise HTTPException(400, str(e) if "Tanggal" in str(e) or "Rentang" in str(e) else "Format tanggal harus YYYY-MM-DD")


@app.get("/api/report/period")
def report_period(t: str = "", frm: str = "", to: str = ""):
    _check_token(t)
    return _period(frm, to)


@app.get("/api/report/period.pptx")
def report_period_pptx(t: str = "", frm: str = "", to: str = ""):
    _check_token(t)
    r = _period(frm, to)
    return Response(PRD.to_pptx(r), media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    headers={"Content-Disposition": f'attachment; filename="Laporan-PID-{frm}-sd-{to}.pptx"'})


@app.get("/api/report/weekly-text", response_class=PlainTextResponse)
def report_weekly(t: str = ""):
    _check_token(t)
    return S.report_payload()["weeklyText"]


@app.get("/api/public-metrics")
def public_metrics(key: str = ""):
    if not secrets.compare_digest(key or "", config.METRICS_API_KEY):
        raise HTTPException(401, "Metrics key tidak valid")
    r = S.report_payload()
    sm = r["summary"]
    return {"activeProjects": sm["activeProjects"], "onTrackPct": sm["onTrackPct"], "overSla": sm["overSla"],
            "nextLaunch": {"name": sm["nextLaunch"]["nama"], "date": sm["nextLaunch"]["date"]} if sm["nextLaunch"] else None,
            "launchesYtd": sm["launchesYtd"], "launchTargetYtd": sm["launchTargetYtd"], "emptySlotsNext3m": sm["emptySlotsNext3m"]}


# ======================= admin =======================
@app.put("/api/settings")
def update_settings(body: dict = Body(...), me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head / Admin yang dapat mengubah Settings")
    allowed = {"appName", "slaDays", "cadence", "launchTargetPerYear", "screeningCriteria", "screeningPassScore",
               "targetFoodCostPct", "slotStart", "digestTime", "nudgeTime", "weeklyDay", "weeklyTime", "workDays", "adminEmail", "stalledDays"}
    upd = {k: v for k, v in body.items() if k in allowed}
    if "launchWebhookUrl" in body:
        url = str(body["launchWebhookUrl"] or "").strip()
        if url and not url.startswith("https://script.google.com/"):
            raise HTTPException(400, "URL harus URL Web app Apps Script (https://script.google.com/macros/s/.../exec)")
        upd["launchWebhookUrl"] = url
    if "emailDomain" in body:
        d = str(body["emailDomain"] or "").strip().lower().lstrip("@")
        if d and not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", d):
            raise HTTPException(400, "Domain email tidak valid, contoh: citarasakuliner.com")
        upd["emailDomain"] = d
    if "registrationMode" in body:
        if body["registrationMode"] not in ("approval", "closed", "open"):
            raise HTTPException(400, "Mode pendaftaran tidak valid")
        upd["registrationMode"] = body["registrationMode"]
    for k in ("waEnabled", "waGroup", "waEvents", "launchSheetId", "launchBoardAuto"):
        if k in body:
            upd[k] = body[k]
    if body.get("waToken"):
        upd["waToken"] = str(body["waToken"]).strip()
    if body.get("waTokenClear"):
        upd["waToken"] = ""
    if "slaDays" in upd:
        for cat, arr in upd["slaDays"].items():
            if cat not in D.CATEGORIES or len(arr) != 7 or any(int(x) < 1 for x in arr):
                raise HTTPException(400, "SLA harus 7 angka (hari) ≥ 1 untuk setiap kategori")
            upd["slaDays"][cat] = [int(x) for x in arr]
    if "screeningCriteria" in upd and sum(float(c.get("weight", 0)) for c in upd["screeningCriteria"]) <= 0:
        raise HTTPException(400, "Total bobot kriteria screening harus lebih dari 0")
    get_db().settings.update_one({"id": "settings"}, {"$set": upd})
    if "cadence" in upd:
        S.ensure_slots(force=True)
    if "slaDays" in upd:
        settings = S.get_settings()
        for p in clean_all(get_db().projects.find({"status": {"$nin": ["done", "dropped"]}})):
            D.back_schedule(p["stages"], p.get("targetLaunch"), settings["slaDays"][p["category"]])
            get_db().projects.update_one({"id": p["id"]}, {"$set": {"stages": p["stages"]}})
    if upd:
        _audit(me, "settings", "Pengaturan diubah: " + ", ".join(sorted({SETTING_LABELS.get(k, k) for k in upd})))
    return S.public_settings(S.get_settings())


@app.post("/api/settings/share-token")
def regen_token(me=Depends(current_member)):
    require(is_head(me))
    tok = secrets.token_urlsafe(24)
    get_db().settings.update_one({"id": "settings"}, {"$set": {"shareToken": tok}})
    _audit(me, "settings", "Link Laporan dibuat ulang; link lama tidak berlaku lagi")
    return {"shareToken": tok}


@app.put("/api/settings/admin-pin")
def set_admin_pin(body: dict = Body(...), me=Depends(current_member)):
    require(me.get("isAdmin"), "Hanya Admin")
    pin = str(body.get("pin", ""))
    if not re.fullmatch(r"\d{4,6}", pin):
        raise HTTPException(400, "Admin PIN harus 4–6 digit angka")
    get_db().settings.update_one({"id": "settings"}, {"$set": {"adminPinHash": hash_pin(pin)}})
    _audit(me, "settings", "PIN Admin diganti")
    return {"ok": True}


@app.put("/api/members/{mid}")
def update_member(mid: str, body: dict = Body(...), me=Depends(current_member)):
    self_edit = mid == me["id"] and set(body) <= {"email", "phone"}
    require(me.get("isAdmin") or self_edit, "Hanya Admin yang dapat mengubah member")
    upd = {k: body[k] for k in ("role", "active", "isAdmin", "email", "phone", "name") if k in body}
    if "role" in upd and upd["role"] not in D.ROLES:
        raise HTTPException(400, "Role tidak valid")
    target = get_db().members.find_one({"id": mid})
    if not target:
        raise HTTPException(404, "Member tidak ditemukan")
    new_role = upd.get("role", target["role"])
    becomes_active = upd.get("active", target.get("active", True))
    if becomes_active and (new_role != target["role"] or (upd.get("active") is True and not target.get("active", True))):
        holder = _role_holder(new_role, exclude_id=mid)
        if holder:
            raise HTTPException(409, f"Role {SINGLE_ROLES[new_role]} sudah dipegang {holder['name']}. Ubah role {holder['name']} atau nonaktifkan dulu, lalu coba lagi")
    if upd.get("active") is False or upd.get("isAdmin") is False:
        target = get_db().members.find_one({"id": mid})
        admins = get_db().members.count_documents({"isAdmin": True, "active": True})
        if target and target.get("isAdmin") and admins <= 1:
            raise HTTPException(400, "Tidak bisa menonaktifkan / mencabut Admin terakhir. Jadikan member lain Admin terlebih dahulu")
    get_db().members.update_one({"id": mid}, {"$set": upd})
    ch = []
    if "role" in upd and upd["role"] != target["role"]:
        ch.append(f"role {D.ROLES[target['role']]} → {D.ROLES[upd['role']]}")
    if "active" in upd and bool(upd["active"]) != bool(target.get("active", True)):
        ch.append("diaktifkan" if upd["active"] else "dinonaktifkan")
    if "isAdmin" in upd and bool(upd["isAdmin"]) != bool(target.get("isAdmin")):
        ch.append("dijadikan Admin" if upd["isAdmin"] else "hak Admin dicabut")
    ch += [f"{'nama' if k == 'name' else 'email' if k == 'email' else 'No. HP'} diubah" for k in ("name", "email", "phone") if k in upd and upd[k] != target.get(k)]
    if ch:
        _audit(me, "member_edit", f"Anggota {target['name']}: {', '.join(ch)}")
    if upd.get("active") is False:
        get_db().sessions.delete_many({"memberId": mid})
    return {"ok": True}


@app.post("/api/members/{mid}/approve")
def approve_member(mid: str, me=Depends(current_member)):
    require(me.get("isAdmin"), "Hanya Admin yang dapat menyetujui pendaftar")
    db = get_db()
    m = db.members.find_one({"id": mid})
    if not m or not m.get("pending"):
        raise HTTPException(404, "Pendaftar tidak ditemukan")
    holder = _role_holder(m["role"], exclude_id=mid)
    if holder:
        raise HTTPException(409, f"Role {SINGLE_ROLES[m['role']]} sudah dipegang {holder['name']}. Ubah role pendaftar dulu, lalu setujui")
    db.members.update_one({"id": mid}, {"$set": {"active": True, "pending": False, "approvedBy": me["name"], "approvedAt": D.now_utc_iso()}})
    _audit(me, "member_approve", f"Pendaftaran {m['name']} ({D.ROLES[m['role']]}) disetujui")
    if m.get("phone"):
        WA.send_async([m["phone"]], f"Akun PID Dashboard Anda sudah disetujui. Silakan login: {WA.link()}", "decisionResult")
    return {"ok": True}


@app.delete("/api/members/{mid}")
def reject_member(mid: str, me=Depends(current_member)):
    require(me.get("isAdmin"), "Hanya Admin yang dapat menolak pendaftar")
    db = get_db()
    m = db.members.find_one({"id": mid})
    if not m or not m.get("pending"):
        raise HTTPException(400, "Hanya pendaftar yang belum disetujui yang bisa ditolak. Member aktif cukup dinonaktifkan")
    db.members.delete_one({"id": mid})
    _audit(me, "member_reject", f"Pendaftaran {m['name']} ditolak")
    return {"ok": True}


@app.post("/api/members")
def admin_create_member(body: RegisterIn, me=Depends(current_member)):
    require(me.get("isAdmin"), "Hanya Admin yang dapat menambah member")
    db = get_db()
    if body.role not in D.ROLES:
        raise HTTPException(400, "Pilih role yang tersedia")
    if not re.fullmatch(r"\d{4,6}", body.pin):
        raise HTTPException(400, "PIN harus 4–6 digit angka")
    if db.members.find_one({"name": {"$regex": f"^{re.escape(body.name.strip())}$", "$options": "i"}}):
        raise HTTPException(409, "Nama sudah terdaftar")
    holder = _role_holder(body.role)
    if holder:
        raise HTTPException(409, f"Role {SINGLE_ROLES[body.role]} sudah dipegang {holder['name']}")
    m = {"id": D.new_id(), "name": body.name.strip(), "role": body.role, "email": body.email.strip(), "phone": body.phone.strip(),
         "pinHash": hash_pin(body.pin), "active": True, "pending": False, "isAdmin": False, "failedPins": 0, "lockedUntil": None,
         "createdAt": D.now_utc_iso(), "createdBy": me["name"]}
    db.members.insert_one(m)
    _audit(me, "member_add", f"Anggota ditambahkan: {m['name']} ({D.ROLES[m['role']]})")
    return {"ok": True, "id": m["id"]}


@app.post("/api/members/{mid}/reset-pin")
def reset_pin(mid: str, body: dict = Body(...), me=Depends(current_member)):
    require(me.get("isAdmin"), "Hanya Admin yang dapat reset PIN")
    pin = str(body.get("pin", ""))
    if not re.fullmatch(r"\d{4,6}", pin):
        raise HTTPException(400, "PIN baru harus 4–6 digit angka")
    get_db().members.update_one({"id": mid}, {"$set": {"pinHash": hash_pin(pin), "failedPins": 0, "lockedUntil": None},
                                              "$unset": {"resetRequestedAt": "", "resetCodeHash": "", "resetCodeExp": ""}})
    t = get_db().members.find_one({"id": mid}) or {}
    _audit(me, "member_pin", f"PIN {t.get('name') or mid} diganti oleh Admin")
    return {"ok": True}


@app.post("/api/jobs/{name}/run")
def run_job(name: str, me=Depends(current_member)):
    require(me.get("isAdmin") or is_head(me))
    if name not in J.JOBS:
        raise HTTPException(404, "Job tidak dikenal")
    return J.JOBS[name](force=True)


@app.post("/api/seed/whiteboard")
def seed(me=Depends(current_member)):
    require(me.get("isAdmin"), "Hanya Admin")
    res = seed_whiteboard(me)
    if not res["ok"]:
        raise HTTPException(400, res["message"])
    return res


def _csv(rows, cols):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([r.get(c, "") if not isinstance(r.get(c), (list, dict)) else "; ".join(map(str, r.get(c))) if isinstance(r.get(c), list) else str(r.get(c)) for c in cols])
    return buf.getvalue()


@app.get("/api/export/{name}.csv")
def export(name: str, me=Depends(current_member)):
    require(me.get("isAdmin") or is_head(me))
    db = get_db()
    if name == "projects":
        projects, _ = S.all_projects_enriched()
        rows = [dict(p, stage=f"{D.STAGES[p['currentStage'] - 1]['roman']} {p['stageName']}",
                     statusEfektif=p["flags"]["effectiveStatus"], lewatSla=p["flags"]["lewatSla"],
                     kategori=D.CATEGORIES[p["category"]]["label"]) for p in projects]
        out = _csv(rows, ["kode", "nama", "kategori", "subType", "targetLaunch", "stage", "status", "statusEfektif", "lewatSla",
                          "statusNote", "objective", "updatedAt", "updatedBy"])
    elif name == "kandidat":
        pm = {p["id"]: p["kode"] for p in db.projects.find({})}
        rows = [dict(clean(k), proyek=pm.get(k["projectId"])) for k in db.kandidat.find({})]
        out = _csv(rows, ["proyek", "nama", "deskripsi", "sumberIde", "sumberDetail", "status", "screeningTotal", "estHargaJual", "estHpp"])
    elif name == "vendors":
        out = _csv(clean_all(db.vendors.find({})), VENDOR_FIELDS[:-1])
    else:
        raise HTTPException(404, "Export tidak dikenal")
    return Response("﻿" + out, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="pid-{name}-{D.fdate(D.today())}.csv"'})


# ======================= WhatsApp =======================
@app.get("/api/wa")
def wa_status(me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head / Admin")
    ws = WA.wa_settings()
    return {"enabled": ws["enabled"], "hasToken": bool(ws["token"]), "group": ws["group"], "events": ws["events"],
            "eventLabels": WA.EVENTS, "log": WA.recent_log()}


@app.post("/api/wa/test")
def wa_test(body: dict = Body(default={}), me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head / Admin")
    target = body.get("target") or me.get("phone")
    if not target:
        raise HTTPException(400, "Isi nomor WhatsApp di profil Anda atau masukkan nomor tujuan")
    res = WA.send([target], f"Tes notifikasi WhatsApp CRK PID Dashboard berhasil. ({D.fmt_tgl(D.today())})", "test", force=True)
    if not res["ok"]:
        raise HTTPException(400, f"WhatsApp gagal terkirim: {res['reason']}")
    return res


# ======================= Product Launch Board =======================
@app.get("/api/launchboard")
def launchboard_status(me=Depends(current_member)):
    return LB.lb_settings(include_secret=is_head(me))


@app.get("/api/launchboard/script", response_class=PlainTextResponse)
def launchboard_script(me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head / Admin")
    path = os.path.join(os.path.dirname(__file__), "launch-board-apps-script.gs")
    return open(path).read().replace("TEMPEL_KODE_RAHASIA_DI_SINI", LB.webhook_secret())


@app.post("/api/launchboard/test")
def launchboard_test(me=Depends(current_member)):
    require(is_head(me), "Hanya PID Head / Admin")
    try:
        return LB.test_connection()
    except Exception as e:
        raise HTTPException(400, f"Koneksi ke Google Sheet gagal: {e}")


@app.post("/api/projects/{pid}/launchboard/sync")
def launchboard_sync(pid: str, me=Depends(current_member)):
    require(is_editor(me))
    p = _project(pid)
    if p["currentStage"] < 7 and p["status"] != "done":
        raise HTTPException(400, "Sinkron ke Launch Board tersedia mulai stage VII Prototype Final")
    st = LB.sync(pid, me)
    if not st["ok"]:
        raise HTTPException(400, f"Sinkron gagal: {st.get('reason')}")
    return _project_detail(pid)


# ======================= vendor prices =======================
@app.get("/api/vendors/{vid}/prices")
def vendor_prices(vid: str, me=Depends(current_member)):
    return PR.price_list(vid)


@app.post("/api/vendors/{vid}/prices")
def add_vendor_price(vid: str, body: dict = Body(...), me=Depends(current_member)):
    require(is_editor(me))
    db = get_db()
    if not db.vendors.find_one({"id": vid}):
        raise HTTPException(404, "Vendor tidak ditemukan")
    bahan = (body.get("bahan") or "").strip()
    if not bahan:
        raise HTTPException(400, "Isi nama bahan")
    if body.get("unit", "kg") not in PR.UNIT_FOR_BOM:
        raise HTTPException(400, "Satuan harga harus kg, liter, atau pcs")
    try:
        harga = D.num(body.get("harga"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not harga or harga <= 0:
        raise HTTPException(400, "Isi harga lebih dari 0")
    mulai = body.get("berlakuMulai") or D.fdate(D.today())
    if not D.pdate(mulai):
        raise HTTPException(400, "Tanggal berlaku tidak valid")
    row = {"id": D.new_id(), "vendorId": vid, "bahan": bahan, "unit": body.get("unit", "kg"), "harga": harga,
           "berlakuMulai": mulai, "catatan": body.get("catatan", ""), "byName": me["name"], "at": D.now_utc_iso()}
    db.vendorPrices.insert_one(row)
    _audit(me, "vendor_price", f"Harga {bahan} dari {(db.vendors.find_one({'id': vid}) or {}).get('nama', 'vendor')}: "
                               f"Rp{round(harga):,}".replace(",", ".") + f" per {row['unit']}, berlaku {mulai}")
    res = PR.apply_prices(vid, me) if mulai <= D.fdate(D.today()) else {"kandidatUpdated": 0, "alerts": [], "terjadwal": True}
    return {"price": clean(row), **res, **PR.price_list(vid)}


@app.delete("/api/prices/{prid}")
def delete_vendor_price(prid: str, me=Depends(current_member)):
    require(is_editor(me))
    db = get_db()
    r = db.vendorPrices.find_one({"id": prid})
    if not r:
        raise HTTPException(404, "Harga tidak ditemukan")
    db.vendorPrices.delete_one({"id": prid})
    PR.apply_prices(r["vendorId"], me)
    return PR.price_list(r["vendorId"])


# ======================= reset data =======================
@app.post("/api/admin/reset")
def reset_data(body: dict = Body(...), me=Depends(current_member)):
    require(me.get("isAdmin"), "Hanya Admin yang dapat reset data")
    scope = body.get("scope")
    if scope not in ("proyek", "semua"):
        raise HTTPException(400, "Pilih jenis reset")
    if (body.get("confirm") or "").strip().upper() != "RESET":
        raise HTTPException(400, "Ketik RESET untuk konfirmasi")
    db = get_db()
    m = db.members.find_one({"id": me["id"]})
    pin = str(body.get("pin", ""))
    s = S.get_settings()
    admin_ok = verify_pin(pin, s["adminPinHash"]) if s.get("adminPinHash") else pin == config.DEFAULT_ADMIN_PIN
    if not (verify_pin(pin, m["pinHash"]) or admin_ok):
        raise HTTPException(401, "PIN salah")
    backup = J.job_backup(force=True)
    counts = {}
    proj_cols = ["projects", "kandidat", "bom", "activity", "comments", "surveys", "responses"]
    for c in proj_cols:
        counts[c] = db[c].count_documents({})
        db[c].delete_many({})
    file_q = {"$or": [{"projectId": {"$ne": None}}, {"kandidatId": {"$ne": None}}]}
    if scope == "semua":
        for c in ("vendors", "vendorPrices", "walog"):
            counts[c] = db[c].count_documents({})
            db[c].delete_many({})
        file_q = {}
    files = clean_all(db.files.find(file_q))
    for f in files:
        ST.delete(f)
    db.files.delete_many(file_q)
    counts["files"] = len(files)
    db.slots.delete_many({})
    db.settings.update_one({"id": "settings"}, {"$set": {"lastWeeklyText": "", "lastWeeklyAt": None, "slotStart": {}, "suppressedSlots": []}})
    S.ensure_slots(force=True)
    _audit(me, "reset", f"Reset data ({'semua data' if scope == 'semua' else 'data proyek'}); backup {backup.get('file')}")
    log_line = f"Reset data ({scope}) oleh {me['name']}; backup {backup.get('file')}"
    logging.getLogger("pid").warning(log_line)
    db.reminderlog.insert_one({"date": D.fdate(D.today()), "slot": "reset", "sentAt": D.now_utc_iso(), "recipients": [], "result": {"scope": scope, "by": me["name"], "backup": backup.get("file"), "counts": counts}})
    return {"ok": True, "scope": scope, "backup": backup.get("file"), "deleted": counts}


# ======================= Report Direksi =======================
# Bahan meeting direksi per bulan + API bentuk standar untuk report.crkgroup.app. Tidak ada rumus baru: semua angka dari
# S.report_payload() (summary, flags proyek, slot launch) yang juga dipakai Beranda dan Laporan.
DIREKSI_NOTE_FIELDS = ("highlights", "issues", "decisions")
EFFECTIVE_LABEL = {"on_track": "Sesuai jadwal", "at_risk": "Berisiko", "blocked": "Tersendat", "not_started": "Belum mulai",
                   "done": "Sudah launch", "dropped": "Dihentikan"}


def _dk_month(m):
    m = m or D.fdate(D.today())[:7]
    try:
        y, mo = m.split("-")
        if len(m) != 7 or not (2020 <= int(y) <= 2100 and 1 <= int(mo) <= 12):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Format bulan harus YYYY-MM")
    return m


def _dk_prev(m):
    y, mo = int(m[:4]), int(m[5:])
    return f"{y - 1}-12" if mo == 1 else f"{y}-{mo - 1:02d}"


def _dk_last_day(m):
    import calendar
    return f"{m}-{calendar.monthrange(int(m[:4]), int(m[5:]))[1]:02d}"


def direksi_build(month):
    r = S.report_payload()
    sm, today = r["summary"], r["serverToday"]
    cats = D.CATEGORIES
    is_current = month == today[:7]
    prevm = _dk_prev(month)
    launched_in = lambda m: [p for p in r["launched"] if (p.get("launchedAt") or "")[:7] == m and (p.get("launchedAt") or "")[:10] <= today]
    cur_l, prev_l = launched_in(month), launched_in(prevm)
    now = (lambda v: v) if is_current else (lambda v: None)        # posisi pipeline hanya bermakna untuk bulan berjalan

    def M(key, label, unit, better, value, prv=None, agg="last", partial=False, target=None, note=None):
        return {"key": key, "label": label, "unit": unit, "agg": agg, "better": better, "value": value, "prev": prv,
                "target": target, "partial": bool(partial and is_current), "note": note}

    metrics = [
        M("activeProjects", "Proyek berjalan", "proyek", "none", now(sm["activeProjects"])),
        M("onTrackPct", "Sesuai jadwal", "%", "up", now(sm["onTrackPct"]), note=f"{sm['onTrack']} dari {sm['started']} proyek yang sudah mulai" if is_current else None),
        M("overSla", "Lewat SLA langkah", "proyek", "down", now(sm["overSla"])),
        M("waitingDecision", "Menunggu keputusan", "proyek", "down", now(sm["waitingDecision"])),
        M("blocked", "Tersendat", "proyek", "down", now(sm["blocked"])),
        M("atRisk", "Berisiko telat launch", "proyek", "down", now(sm["atRisk"])),
        M("launchesMonth", "Launch bulan ini", "menu", "up", len(cur_l), len(prev_l), "sum", True),
        M("launchesYtd", "Launch tahun berjalan", "menu", "up", now(sm["launchesYtd"]), target=sm["launchTargetYtd"] if is_current else None,
          note="Target = total target launch setahun di Settings"),
        M("emptySlotsNext3m", "Slot launch kosong 3 bulan ke depan", "slot", "down", now(sm["emptySlotsNext3m"])),
    ]
    active = [p for p in r["projects"] if p.get("status") not in ("done", "dropped")]
    rows = [{"kode": p["kode"], "nama": p["nama"], "category": cats[p["category"]]["label"], "stage": p["currentStage"],
             "stageName": p["stageName"], "status": p["flags"]["effectiveStatus"], "statusLabel": EFFECTIVE_LABEL.get(p["flags"]["effectiveStatus"], p["flags"]["effectiveStatus"]),
             "lewatSla": p["flags"]["lewatSla"], "slaSisa": p["flags"].get("slaSisa"), "targetLaunch": p.get("targetLaunch"),
             "daysToLaunch": p["flags"].get("daysToLaunch"), "progress": p["flags"].get("progress")} for p in active]
    rows.sort(key=lambda x: (x["targetLaunch"] or "9999", x["kode"] or ""))
    att = []
    if is_current:
        for p in rows:
            if p["status"] == "blocked":
                att.append({"level": "bad", "title": f"{p['kode']} {p['nama']}", "detail": f"Tersendat di langkah {p['stage']} ({p['stageName']}) dan butuh bantuan."})
            elif p["lewatSla"]:
                att.append({"level": "bad", "title": f"{p['kode']} {p['nama']}", "detail": f"Lewat SLA {abs(p['slaSisa'] or 0)} hari di langkah {p['stage']} ({p['stageName']})."})
            elif p["status"] == "at_risk":
                att.append({"level": "warn", "title": f"{p['kode']} {p['nama']}", "detail": "Sisa waktu langkah lebih panjang dari jarak ke target launch"
                            + (f" ({p['daysToLaunch']} hari lagi)." if p["daysToLaunch"] is not None else ".")})
        full = {p["id"]: p for p in S.all_projects_enriched()[0]}
        waiting = [p for p in r["projects"] if full.get(p["id"], {}).get("waitingDecision")]
        for p in waiting:
            att.append({"level": "warn", "title": f"{p['kode']} {p['nama']}", "detail": f"Menunggu keputusan PID Head di langkah {p['currentStage']} ({p['stageName']})."})
        empty = [s for s in r["slots"] if s["flags"]["slotKosong"] and S._months_ahead(s["period"], D.today()) < 3]
        if empty:
            att.append({"level": "warn", "title": f"{len(empty)} slot launch 3 bulan ke depan belum ada proyeknya",
                        "detail": ", ".join(f"{cats[s['category']]['label']} {s['period']}" for s in empty[:8]) + ("…" if len(empty) > 8 else "") + "."})
        att.sort(key=lambda a: a["level"] != "bad")
    by_stage = [{"stage": s["n"], "nama": s["nama"], "count": sum(1 for p in rows if p["stage"] == s["n"])} for s in D.STAGES]
    by_cat = [{"category": cats[c]["label"], "active": sum(1 for p in rows if p["category"] == cats[c]["label"]),
               "launchedYtd": sum(1 for p in r["launched"] if p["category"] == c and (p.get("launchedAt") or "")[:4] == today[:4]),
               "target": S.get_settings()["launchTargetPerYear"].get(c)} for c in D.CATEGORY_ORDER]
    slots = [{"period": s["period"], "category": cats[s["category"]]["label"], "project": (s.get("project") or {}).get("nama"),
              "launched": s["flags"]["launched"], "kosong": s["flags"]["slotKosong"], "terlambat": s["flags"]["slotTerlambat"]}
             for s in r["slots"] if 0 <= S._months_ahead(s["period"], D.today()) < 6]
    n = get_db().direksi_notes.find_one({"month": month}) or {}
    return {"app": "pid", "month": month, "prevMonth": prevm, "isCurrent": is_current, "today": today,
            "period": {"from": f"{month}-01", "to": today if is_current else _dk_last_day(month), "running": is_current},
            "prev": {"from": f"{prevm}-01", "to": _dk_last_day(prevm)},
            "metrics": metrics, "attention": att[:25], "attentionCount": len(att), "takeaway": sm["takeaway"].replace("**", "") if is_current else "",
            "nextLaunch": sm["nextLaunch"] if is_current else None, "projects": rows, "byStage": by_stage, "byCategory": by_cat, "slots": slots,
            "launched": [{"nama": p["nama"], "category": cats[p["category"]]["label"], "launchedAt": p["launchedAt"]} for p in cur_l],
            "notes": {**{f: n.get(f, "") for f in DIREKSI_NOTE_FIELDS}, "updatedAt": n.get("updatedAt"), "updatedBy": n.get("updatedBy")}}


@app.get("/api/direksi/report")
def direksi_report(month: str = "", me=Depends(current_member)):
    require(is_head(me), "Report Direksi hanya untuk PID Head / Admin")
    return {**direksi_build(_dk_month(month or None)), "canEdit": True}


@app.put("/api/direksi/notes")
def direksi_notes(body: dict = Body(...), month: str = "", me=Depends(current_member)):
    require(is_head(me), "Report Direksi hanya untuk PID Head / Admin")
    month = _dk_month(month or None)
    db = get_db()
    old = db.direksi_notes.find_one({"month": month}) or {}
    data = {}
    for f in DIREKSI_NOTE_FIELDS:
        v = body.get(f, old.get(f, ""))
        if not isinstance(v, str) or len(v) > 4000:
            raise HTTPException(422, "Catatan maksimal 4.000 karakter per kolom")
        data[f] = v.strip()
    meta = {"updatedAt": D.now_utc_iso(), "updatedBy": me.get("name")}
    db.direksi_notes.update_one({"month": month}, {"$set": {"month": month, **data, **meta}}, upsert=True)
    return {**data, **meta}


@app.get("/api/public-metrics/direksi")
def public_direksi(request: Request, month: str = "", to: str = ""):
    """Bentuk standar semua app crkgroup.app. `month`, atau `to` (tanggal) untuk bulan yang memuatnya. Kunci di header X-API-Key."""
    if not secrets.compare_digest(request.headers.get("x-api-key") or "", config.METRICS_API_KEY):
        raise HTTPException(401, "API key tidak valid")
    r = direksi_build(_dk_month(month or to[:7] or None))
    return {"app": "pid", "granularity": "month", "period": r["period"], "prev": r["prev"], "metrics": r["metrics"],
            "attention": r["attention"], "notes": r["notes"],
            "texts": {"nextLaunch": r["nextLaunch"]["nama"]} if r.get("nextLaunch") else {}, "asOf": D.now_utc_iso()}


# ======================= static frontend =======================
static_dir = os.path.abspath(config.STATIC_DIR)
if os.path.isdir(static_dir):
    app.mount("/assets", StaticFiles(directory=os.path.join(static_dir, "assets")), name="assets") if os.path.isdir(
        os.path.join(static_dir, "assets")) else None

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(404, "Endpoint tidak ditemukan")
        candidate = os.path.join(static_dir, full_path)
        if full_path and os.path.isfile(candidate):
            return FileResponse(candidate)
        return FileResponse(os.path.join(static_dir, "index.html"))
