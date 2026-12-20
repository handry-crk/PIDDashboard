"""Laporan PID per periode untuk Direksi: satu sumber data (build) dipakai halaman laporan, PDF, dan deck .pptx."""
import io
from datetime import date, datetime, timedelta

from . import domain as D
from .config import TZ
from .db import get_db, clean_all

BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
BLN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]
MAX_DAYS = 366


def tgl(s, year=True):
    if not s:
        return "-"
    d = date.fromisoformat(s[:10])
    return f"{d.day} {BLN[d.month - 1]}" + (f" {d.year}" if year else "")


def rp(v):
    return "-" if v in (None, "") else f"{round(float(v)):,}".replace(",", ".")


def pct(v):
    return "-" if v is None else f"{v:.1f}".replace(".", ",") + "%"


def period_label(frm, to):
    a, b = date.fromisoformat(frm), date.fromisoformat(to)
    if a.day == 1 and (b + timedelta(days=1)).day == 1 and (a.year, a.month) == (b.year, b.month):
        return f"{BULAN[a.month - 1]} {a.year}"
    if (a.year, a.month) == (b.year, b.month):
        return f"{a.day}–{b.day} {BULAN[a.month - 1]} {a.year}"
    return f"{tgl(frm, a.year != b.year)} – {tgl(to)}"


def plan_status(p, today):
    """Posisi proyek terhadap rencananya sendiri (sama dengan Jadwal bulanan)."""
    if p.get("status") == "done":
        return {"key": "done", "label": "Sudah launch", "late": 0}
    if p.get("status") == "dropped":
        return {"key": "dropped", "label": "Dihentikan", "late": 0}
    s = p["stages"][p["currentStage"] - 1]
    if not s.get("plannedEnd"):
        return {"key": "none", "label": "Belum dijadwalkan", "late": 0}
    late = (today - date.fromisoformat(s["plannedEnd"])).days if s["state"] != "done" else 0
    if late > 0:
        return {"key": "late", "label": f"Terlambat {late} hari", "late": late}
    if s["state"] == "not_started":
        return {"key": "wait", "label": "Belum dimulai", "late": 0}
    return {"key": "ok", "label": "Sesuai jadwal", "late": 0}


DEC = {"go": "Lanjut", "revisi": "Revisi", "drop": "Dihentikan"}


def _event(a, pname):
    """Ubah satu baris log menjadi kejadian yang layak dilaporkan ke Direksi; None bila hanya pekerjaan harian."""
    act, to, frm, note = a.get("action"), a.get("to"), a.get("from"), (a.get("note") or "").strip()
    nm = lambda n: D.STAGES[int(n) - 1]["nama"] if str(n).isdigit() and 1 <= int(n) <= 7 else ""
    if act == "create":
        return "Proyek baru", "Proyek dibuka dan masuk jadwal pengembangan."
    if act == "stage_advance":
        return "Tahap selesai", f"{nm(frm)} selesai, proyek masuk tahap {nm(to)}."
    if act == "stage_back":
        return "Tahap diulang", f"Proyek kembali dari {nm(frm)} ke {nm(to)}." + (f" Alasan: {note}" if note else "")
    if act == "skip":
        return "Tahap dilewati", f"{nm(frm)} dilewati." + (f" Alasan: {note}" if note else "")
    if act == "decision_request":
        return "Permintaan keputusan", f"Keputusan diminta untuk tahap {nm(to)}." + (f" Catatan: {note}" if note else "")
    if act == "decision":
        return f"Keputusan: {DEC.get(to, to)}", (note or "Tanpa catatan.")
    if act == "launch":
        return "Launch", "Produk dinyatakan siap dan diluncurkan."
    if act == "status_change" and to in ("on_hold", "dropped", "on_track"):
        return "Perubahan status", {"on_hold": "Proyek ditunda.", "dropped": "Proyek dihentikan.", "on_track": "Proyek dilanjutkan kembali."}[to] + (f" {note}" if note else "")
    if act == "reopen":
        return "Proyek dibuka kembali", note or ""
    return None


def build(frm, to, enrich_kandidat, projects, settings):
    """frm/to: 'YYYY-MM-DD' inklusif. projects: hasil all_projects_enriched. enrich_kandidat(list) menambah hpp/foodCost."""
    a, b = date.fromisoformat(frm), date.fromisoformat(to)
    if b < a:
        raise ValueError("Tanggal akhir harus sama atau setelah tanggal awal")
    if (b - a).days + 1 > MAX_DAYS:
        raise ValueError("Rentang maksimal 1 tahun")
    db, today = get_db(), D.today()
    in_p = lambda iso: bool(iso) and frm <= iso[:10] <= to
    local = lambda iso: datetime.fromisoformat(iso).astimezone(TZ).date().isoformat()
    pmap = {p["id"]: p for p in projects}
    cats = D.CATEGORIES

    # ---- kejadian pada periode (dari log aktivitas)
    events, ideas = [], 0
    for act in clean_all(db.activity.find({})):
        p = pmap.get(act.get("projectId"))
        if not p or not act.get("at"):
            continue
        d = local(act["at"])
        if not in_p(d):
            continue
        if act.get("action") == "kandidat_add":
            ideas += 1
        ev = _event(act, p["nama"])
        if ev:
            events.append({"at": act["at"], "date": d, "projectId": p["id"], "project": p["nama"], "kind": ev[0], "text": ev[1], "by": act.get("byName") or "", "action": act["action"]})
    events.sort(key=lambda e: e["at"])

    # ---- status proyek (posisi saat laporan dibuat)
    rows, details = [], []
    kall = clean_all(db.kandidat.find({}))
    kb = {}
    for k in kall:
        kb.setdefault(k["projectId"], []).append(k)
    for p in projects:
        touched = any(e["projectId"] == p["id"] for e in events)
        if p.get("status") == "dropped" and not touched:
            continue
        if p.get("status") == "done" and not touched and not in_p(p.get("launchedAt")):
            continue
        st = plan_status(p, today)
        cur = p["stages"][p["currentStage"] - 1]
        row = {"id": p["id"], "kode": p["kode"], "nama": p["nama"], "category": cats[p["category"]]["label"],
               "stageN": p["currentStage"], "stage": D.STAGES[p["currentStage"] - 1]["nama"], "status": st,
               "targetLaunch": p.get("targetLaunch"), "progress": p["flags"]["progress"], "waitingDecision": p.get("waitingDecision", False)}
        rows.append(row)
        stages = []
        for s in p["stages"]:
            n = s["stage"]
            state = {"done": "Selesai", "in_progress": "Berjalan", "skipped": "Dilewati", "not_started": "Belum mulai"}[s["state"]]
            if s["state"] == "in_progress" and n == p["currentStage"] and st["late"]:
                state = st["label"]
            stages.append({"n": n, "nama": D.STAGES[n - 1]["nama"], "state": state, "raw": s["state"],
                           "plan": f"{tgl(s.get('plannedStart'), False)} – {tgl(s.get('plannedEnd'))}" if s.get("plannedStart") and s.get("plannedEnd") else "-",
                           "actual": (f"{tgl(s.get('actualStart'), False)} – {tgl(s.get('actualEnd')) if s.get('actualEnd') else 'sekarang'}" if s.get("actualStart") else "-"),
                           "decision": DEC.get(s.get("decision") or "", ""), "notes": s.get("notes") or ""})
        ks = []
        for k in enrich_kandidat([dict(x) for x in kb.get(p["id"], [])]):
            if k.get("status") == "gugur":
                continue
            pr = (k.get("testResult") or {}).get("prototipe") or {}
            concept = k.get("concept") or {}
            harga = (k.get("porsiHpp") or [{}])[0].get("hargaJual") or concept.get("hargaTarget") or k.get("estHargaJual")
            ks.append({"nama": k["nama"], "status": {"ide": "Ide", "lolos_screening": "Lolos penyaringan", "konsep": "Konsep", "prototipe": "Prototipe",
                                                     "lolos_uji": "Lolos uji", "launch": "Launch", "drop": "Dihentikan"}.get(k.get("status"), k.get("status")),
                       "skor": k.get("screeningTotal"), "hpp": k.get("hpp") or k.get("estHpp"), "harga": harga, "foodCost": k.get("foodCostPct"),
                       "rasa": pr.get("rasa"), "intent": pr.get("intentPasti"), "responden": pr.get("n")})
        d7 = p["stages"][6].get("details") or {}
        details.append({**row, "objective": p.get("objective") or "", "subType": p.get("subType") or [], "stages": stages, "kandidat": ks,
                        "events": [e for e in events if e["projectId"] == p["id"]],
                        "final": {"harga": d7.get("hargaFinal"), "hpp": d7.get("hppFinal"), "foodCost": d7.get("foodCostPct")},
                        "targetFoodCost": settings.get("targetFoodCostPct", {}).get(p["category"])})

    # ---- agenda periode berikutnya (panjang yang sama)
    n_from, n_to = (b + timedelta(days=1)).isoformat(), (b + timedelta(days=(b - a).days + 1)).isoformat()
    agenda = []
    for p in projects:
        if p.get("status") in ("done", "dropped"):
            continue
        for s in p["stages"]:
            if s["state"] in ("skipped", "done"):
                continue
            n, nama = s["stage"], D.STAGES[s["stage"] - 1]["nama"]
            if n in (4, 6) and s.get("plannedStart") and n_from <= s["plannedStart"] <= n_to:
                agenda.append({"date": s["plannedStart"], "project": p["nama"], "what": f"{nama} bersama Direksi dimulai", "direksi": True})
            if s.get("plannedEnd") and n_from <= s["plannedEnd"] <= n_to and n < 7:
                agenda.append({"date": s["plannedEnd"], "project": p["nama"], "direksi": n in (4, 6),
                               "what": f"Keputusan lanjut atau berhenti setelah {nama}" if n in (4, 6) else f"Target selesai {nama}"})
        if p.get("targetLaunch") and n_from <= p["targetLaunch"] <= n_to:
            agenda.append({"date": p["targetLaunch"], "project": p["nama"], "what": "Target launch", "direksi": True})
    agenda.sort(key=lambda x: (x["date"], x["project"]))

    active = [r for r in rows if r["status"]["key"] not in ("done", "dropped")]
    late = [r for r in active if r["status"]["late"]]
    decisions = [e for e in events if e["action"] == "decision"]
    launches = [e for e in events if e["action"] == "launch"]
    advanced = [e for e in events if e["action"] == "stage_advance"]
    waiting = [r for r in active if r["waitingDecision"]]
    counts = {"aktif": len(active), "terlambat": len(late), "tahapSelesai": len(advanced), "keputusan": len(decisions),
              "launch": len(launches), "ideBaru": ideas, "menungguKeputusan": len(waiting)}

    # ---- narasi & tindak lanjut
    label = period_label(frm, to)
    s1 = (f"Pada periode {label}, tim Product Innovation Development mengelola {len(active)} proyek aktif"
          + (f", menyelesaikan {len(advanced)} tahap pengembangan" if advanced else "")
          + (f", dan mencatat {ideas} ide menu baru" if ideas else "") + ".")
    s2 = (f"{len(launches)} produk berhasil diluncurkan. " if launches else "") + (
        f"Direksi dan PID Head memberikan {len(decisions)} keputusan pada periode ini." if decisions else "Belum ada keputusan lanjut atau berhenti yang tercatat pada periode ini.")
    s3 = (f"Namun, {len(late)} dari {len(active)} proyek aktif berjalan lebih lambat dari rencana, dengan keterlambatan terbesar "
          f"{max(r['status']['late'] for r in late)} hari pada {max(late, key=lambda r: r['status']['late'])['nama']}." if late
          else "Seluruh proyek aktif berjalan sesuai rencana." if active else "")
    follow = []
    for r in waiting:
        follow.append(f"{r['nama']} menunggu keputusan PID Head pada tahap {r['stage']}.")
    for r in sorted(late, key=lambda r: -r["status"]["late"]):
        follow.append(f"{r['nama']} {r['status']['label'].lower()} pada tahap {r['stage']}; perlu penjadwalan ulang atau percepatan.")
    for r in active:
        if r["status"]["key"] == "none":
            follow.append(f"{r['nama']} belum memiliki jadwal untuk tahap {r['stage']}.")
    return {"from": frm, "to": to, "label": label, "generatedAt": D.now_utc_iso(), "today": today.isoformat(),
            "counts": counts, "narrative": [x for x in (s1, s2, s3) if x], "followUps": follow,
            "projects": rows, "details": details, "events": events,
            "next": {"from": n_from, "to": n_to, "label": period_label(n_from, n_to), "agenda": agenda}}


# ===================== deck .pptx (CRK tone guide: cream + merah bata, Open Sauce One) =====================
def to_pptx(r):
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.oxml.ns import qn
    from lxml import etree

    CREAM, BATA, CHAR, TINT = RGBColor(0xEC, 0xE4, 0xD4), RGBColor(0xB4, 0x2F, 0x27), RGBColor(0x21, 0x21, 0x21), RGBColor(0xE0, 0xBF, 0xB1)
    HIJAU, ABU, WHITE = RGBColor(0x2F, 0x6B, 0x4A), RGBColor(0x6F, 0x69, 0x60), RGBColor(0xFF, 0xFC, 0xF7)
    FONT = "Open Sauce One"
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    W, H = 13.333, 7.5
    blank = prs.slide_layouts[6]

    def txt(sl, x, y, w, h, runs, size=11, color=CHAR, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, spacing=None):
        """runs: str | [(text, bold)] | list of paragraphs (each str or [(text, bold)])."""
        tb = sl.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        for m in ("margin_left", "margin_right", "margin_top", "margin_bottom"):
            setattr(tf, m, 0)
        paras = runs if isinstance(runs, list) and runs and isinstance(runs[0], (list, str)) and not isinstance(runs[0], tuple) else [runs]
        for i, para in enumerate(paras):
            pg = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            pg.alignment = align
            if spacing:
                pg.space_after = Pt(spacing)
            for t, bold in ([(para, False)] if isinstance(para, str) else para):
                rn = pg.add_run()
                rn.text = t
                rn.font.size, rn.font.bold, rn.font.name = Pt(size), bold, FONT
                rn.font.color.rgb = color
        return tb

    def rect(sl, x, y, w, h, fill, shape=MSO_SHAPE.RECTANGLE, line=None):
        sh = sl.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
        sh.fill.solid()
        sh.fill.fore_color.rgb = fill
        if line is None:
            sh.line.fill.background()
        else:
            sh.line.color.rgb = line
            sh.line.width = Pt(0.75)
        sh.shadow.inherit = False
        return sh

    def base(title_bold, title_rest="", sub=""):
        sl = prs.slides.add_slide(blank)
        rect(sl, 0, 0, W, H, CREAM)
        rect(sl, W - 1.15, H - 1.15, 2.3, 2.3, BATA, MSO_SHAPE.OVAL)            # motif seperempat lingkaran di sudut
        rect(sl, W - 2.35, H - 0.6, 1.2, 1.2, TINT, MSO_SHAPE.OVAL)
        txt(sl, 0.6, 0.38, 3, 0.25, [("C R K   G R O U P", True)], 9, BATA)
        txt(sl, W - 4.6, 0.38, 4.0, 0.25, f"Laporan PID · {r['label']}", 9, ABU, PP_ALIGN.RIGHT)
        txt(sl, 0.6, 0.72, 9.5, 0.8, [(title_bold, True), ((" " + title_rest) if title_rest else "", False)], 34, BATA)
        if sub:
            txt(sl, 0.6, 1.48, 10.5, 0.3, [(sub, True)], 12, CHAR)
            rect(sl, 0.6, 1.8, 0.9, 0.02, BATA)
        return sl

    def border(cell, color="B42F27", w=6350):
        tcPr = cell._tc.get_or_add_tcPr()
        for tag in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
            for old in tcPr.findall(qn(tag)):
                tcPr.remove(old)
            ln = etree.SubElement(tcPr, qn(tag))
            if tag == "a:lnB":
                ln.set("w", str(w))
                sf = etree.SubElement(ln, qn("a:solidFill"))
                etree.SubElement(sf, qn("a:srgbClr")).set("val", color)
            else:
                ln.set("w", "0")
                etree.SubElement(ln, qn("a:noFill"))
        # fill element must come after borders in schema order: move it to the end
        for f in tcPr.findall(qn("a:solidFill")) + tcPr.findall(qn("a:noFill")):
            tcPr.remove(f)
            tcPr.append(f)

    def table(sl, x, y, widths, head, rows, size=10, row_h=0.36, center=(), bold_rows=(), colors=None):
        gf = sl.shapes.add_table(len(rows) + 1, len(head), Inches(x), Inches(y), Inches(sum(widths)), Inches(row_h * (len(rows) + 1)))
        tb = gf.table
        tblPr = gf._element.graphic.graphicData.tbl.tblPr
        tblPr.set("bandRow", "0")
        tblPr.set("firstRow", "0")
        sid = tblPr.find(qn("a:tableStyleId"))
        if sid is not None:
            sid.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"     # No Style, No Grid
        for i, wd in enumerate(widths):
            tb.columns[i].width = Inches(wd)
        for ri in range(len(rows) + 1):
            tb.rows[ri].height = Inches(row_h)
            for ci in range(len(head)):
                c = tb.cell(ri, ci)
                val = head[ci] if ri == 0 else rows[ri - 1][ci]
                c.margin_left = c.margin_right = Inches(0.08)
                c.margin_top = c.margin_bottom = Inches(0.03)
                c.vertical_anchor = MSO_ANCHOR.MIDDLE
                tf = c.text_frame
                tf.word_wrap = True
                pg = tf.paragraphs[0]
                pg.alignment = PP_ALIGN.CENTER if ci in center else PP_ALIGN.LEFT
                rn = pg.add_run()
                rn.text = "" if val is None else str(val)
                rn.font.size, rn.font.name = Pt(size), FONT
                rn.font.bold = ri == 0 or (ri - 1) in bold_rows or ci == 0
                col = CREAM if ri == 0 else CHAR
                if ri > 0 and colors and colors.get((ri - 1, ci)) is not None:
                    col = colors[(ri - 1, ci)]
                rn.font.color.rgb = col
                if ri == 0:
                    c.fill.solid()
                    c.fill.fore_color.rgb = BATA
                else:
                    c.fill.background()
                border(c)
        return gf

    def big(sl, x, y, n, cap, color=BATA, w=2.7):
        txt(sl, x, y, w, 0.75, [(str(n), True)], 40, color)
        txt(sl, x, y + 0.78, w, 0.5, cap, 11, CHAR)

    st_col = lambda key: {"late": BATA, "ok": HIJAU, "done": HIJAU}.get(key, ABU)
    c = r["counts"]

    # 1. Cover
    sl = prs.slides.add_slide(blank)
    rect(sl, 0, 0, W, H, BATA)
    txt(sl, 0.7, 0.55, 4, 0.3, [("C R K   G R O U P", True)], 11, CREAM)
    txt(sl, 0.7, 2.2, 7.5, 1.4, [("Laporan", True)], 80, CREAM)
    txt(sl, 0.7, 3.55, 7.5, 1.0, "Product Innovation", 44, CREAM)
    rect(sl, 8.6, 3.05, 3.9, 0.015, CREAM)
    txt(sl, 8.6, 3.2, 3.9, 0.9, [[(f"Periode {r['label']}", True)], [(f"{tgl(r['from'])} – {tgl(r['to'])}", False)]], 16, CREAM)
    rect(sl, 8.6, 4.15, 3.9, 0.015, CREAM)
    txt(sl, 0.7, 6.65, 8, 0.3, "P T   C I T A R A S A   K U L I N E R   I N D O N E S I A", 9, CREAM)
    txt(sl, W - 1.6, 6.35, 1.0, 0.6, "→", 32, CREAM, PP_ALIGN.RIGHT)

    # 2. Executive Summary
    sl = base("Executive", "Summary", f"Posisi proyek per {tgl(r['today'])}; kejadian dihitung pada {tgl(r['from'])} – {tgl(r['to'])}")
    big(sl, 0.6, 2.15, c["aktif"], "proyek aktif", CHAR)
    big(sl, 3.45, 2.15, c["terlambat"], "proyek terlambat dari rencana", BATA if c["terlambat"] else HIJAU)
    big(sl, 6.3, 2.15, c["tahapSelesai"], "tahap diselesaikan pada periode ini", CHAR)
    big(sl, 9.15, 2.15, c["keputusan"], "keputusan Direksi dan PID Head", CHAR)
    txt(sl, 0.6, 3.75, 7.4, 1.9, " ".join(r["narrative"]), 13, CHAR, PP_ALIGN.JUSTIFY)
    rect(sl, 8.6, 3.75, 4.1, 0.015, BATA)
    side = [[("Ide menu baru: ", False), (str(c["ideBaru"]), True)], [("Produk launch: ", False), (str(c["launch"]), True)],
            [("Menunggu keputusan: ", False), (str(c["menungguKeputusan"]), True)]]
    txt(sl, 8.6, 3.9, 4.1, 1.2, side, 13, CHAR, spacing=6)
    if r["followUps"]:
        rect(sl, 0.6, 5.85, 9.6, 0.015, BATA)
        txt(sl, 0.6, 5.95, 9.6, 0.8, [("→  " + r["followUps"][0], True)], 13, BATA)

    # 3. Status seluruh proyek
    per = 9
    chunks = [r["projects"][i:i + per] for i in range(0, len(r["projects"]), per)] or [[]]
    for ci, ch in enumerate(chunks):
        sl = base("Status", "Proyek", f"Posisi per {tgl(r['today'])}" + (f" · halaman {ci + 1} dari {len(chunks)}" if len(chunks) > 1 else ""))
        if not ch:
            txt(sl, 0.6, 2.3, 9, 0.4, "Tidak ada proyek pada periode ini.", 13)
            continue
        rows = [[p["nama"], p["category"], f"{p['stageN']}. {p['stage']}", p["status"]["label"], tgl(p["targetLaunch"]), f"{p['progress']}%"] for p in ch]
        colors = {(i, 3): st_col(p["status"]["key"]) for i, p in enumerate(ch)}
        table(sl, 0.6, 2.1, [3.7, 1.7, 2.5, 2.0, 1.5, 0.9], ["Proyek", "Kategori", "Tahap saat ini", "Status jadwal", "Target launch", "Progres"],
              rows, 10.5, 0.42, center=(4, 5), colors=colors)

    # 4. Kejadian pada periode
    per = 8
    evs = r["events"]
    chunks = [evs[i:i + per] for i in range(0, len(evs), per)] or [[]]
    for ci, ch in enumerate(chunks):
        sl = base("Perkembangan", "Periode", f"{tgl(r['from'])} – {tgl(r['to'])}" + (f" · halaman {ci + 1} dari {len(chunks)}" if len(chunks) > 1 else ""))
        if not ch:
            txt(sl, 0.6, 2.3, 10, 0.4, "Tidak ada perpindahan tahap, keputusan, atau launch yang tercatat pada periode ini.", 13)
            continue
        rows = [[tgl(e["date"], False), e["project"], e["kind"], e["text"][:150], e["by"]] for e in ch]
        table(sl, 0.6, 2.1, [0.9, 2.7, 1.9, 5.3, 1.5], ["Tanggal", "Proyek", "Kejadian", "Keterangan", "Oleh"], rows, 10, 0.5, center=(0,))

    # 5. Detail per proyek
    for d in r["details"]:
        sl = base("Proyek", d["nama"], f"{d['category']} · target launch {tgl(d['targetLaunch'])} · {d['status']['label']}")
        txt(sl, 0.6, 2.05, 6.3, 0.3, [("Tahapan: rencana dan realisasi", True)], 11, BATA)
        rows = [[f"{s['n']}. {s['nama']}", s["plan"], s["actual"], s["state"] + (f" · {s['decision']}" if s["decision"] else "")] for s in d["stages"]]
        colors = {}
        for i, s in enumerate(d["stages"]):
            colors[(i, 3)] = HIJAU if s["raw"] == "done" else BATA if "Terlambat" in s["state"] else CHAR if s["raw"] == "in_progress" else ABU
        table(sl, 0.6, 2.35, [2.1, 1.6, 1.6, 1.4], ["Tahap", "Rencana", "Realisasi", "Status"], rows, 9, 0.34, colors=colors,
              bold_rows=[i for i, s in enumerate(d["stages"]) if s["n"] == d["stageN"] and d["status"]["key"] not in ("done", "dropped")])
        x2 = 7.6
        txt(sl, x2, 2.05, 5.1, 0.3, [("Kandidat menu", True)], 11, BATA)
        ks = d["kandidat"][:5]
        if ks:
            rows = [[k["nama"][:28], k["status"], rp(k["hpp"]), rp(k["harga"]), pct(k["foodCost"]),
                     (f"{str(k['rasa']).replace('.', ',')}/5" if k["rasa"] is not None else "-")] for k in ks]
            table(sl, x2, 2.35, [1.75, 1.15, 0.65, 0.65, 0.65, 0.5], ["Menu", "Status", "HPP", "Harga", "FC", "Rasa"], rows, 8.5, 0.34, center=(2, 3, 4, 5))
            yk = 2.35 + 0.34 * (len(ks) + 1) + 0.1
            extra = len(d["kandidat"]) - len(ks)
            note = "HPP dan harga dalam rupiah per porsi; FC = food cost; Rasa = rata-rata uji responden." + (f" {extra} kandidat lain tidak ditampilkan." if extra > 0 else "")
            txt(sl, x2, yk, 5.1, 0.4, note, 8, ABU)
            yk += 0.5
        else:
            txt(sl, x2, 2.4, 5.1, 0.3, "Belum ada kandidat menu yang tercatat.", 10, ABU)
            yk = 2.9
        txt(sl, x2, yk, 5.1, 0.3, [("Perkembangan pada periode ini", True)], 11, BATA)
        evl = d["events"][-4:]
        lines = [[(f"{tgl(e['date'], False)}  ", True), (f"{e['kind']}. {e['text']}"[:140], False)] for e in evl] or ["Tidak ada perpindahan tahap atau keputusan pada periode ini."]
        txt(sl, x2, yk + 0.32, 5.1, 2.2, lines, 9.5, CHAR, spacing=4)

    # 6. Agenda periode berikutnya
    ag = r["next"]["agenda"]
    per = 9
    chunks = [ag[i:i + per] for i in range(0, len(ag), per)] or [[]]
    for ci, ch in enumerate(chunks):
        sl = base("Agenda", "Berikutnya", f"{tgl(r['next']['from'])} – {tgl(r['next']['to'])}" + (f" · halaman {ci + 1} dari {len(chunks)}" if len(chunks) > 1 else ""))
        if not ch:
            txt(sl, 0.6, 2.3, 10, 0.4, "Belum ada tenggat, pengujian bersama Direksi, atau launch yang dijadwalkan pada periode berikutnya.", 13)
            continue
        rows = [[tgl(x["date"], False), x["project"], x["what"], "Direksi dan PID Head" if x["direksi"] else "Tim PID"] for x in ch]
        table(sl, 0.6, 2.1, [1.0, 3.6, 5.2, 2.3], ["Tanggal", "Proyek", "Agenda", "Melibatkan"], rows, 10.5, 0.42, center=(0,),
              bold_rows=[i for i, x in enumerate(ch) if x["direksi"]])

    # 7. Tindak lanjut
    sl = base("Tindak", "Lanjut", "Hal yang memerlukan perhatian Direksi dan PID Head")
    fu = r["followUps"][:8]
    if fu:
        txt(sl, 0.6, 2.2, 10.6, 4.3, [[("→  ", True), (f, False)] for f in fu], 14, CHAR, spacing=10)
        if len(r["followUps"]) > 8:
            txt(sl, 0.6, 6.55, 9, 0.3, f"{len(r['followUps']) - 8} catatan lain tersedia di PID Dashboard.", 10, ABU)
    else:
        txt(sl, 0.6, 2.3, 10, 0.5, "Tidak ada proyek yang terlambat atau menunggu keputusan pada saat laporan ini dibuat.", 14)

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()
