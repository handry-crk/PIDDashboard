"""Glue PID Dashboard → modul standar crk_activity (Yang baru + Log aktivitas, 15 Des 2026)."""
from .auth import current_member, is_head
from .crk_activity import CRKActivity
from .db import get_db
from .domain import ROLES

# Pembaruan fitur, terbaru di atas. Tambahkan entri setiap rilis fitur (perubahan teks kecil tidak perlu).
UPDATES = [
    {"id": "2026-12-20-aktivitas-tim", "date": "2026-12-20", "title": "Aktivitas tim: siapa online & riwayat perubahan",
     "body": "Halaman baru untuk PID Head: daftar siapa yang sedang membuka aplikasi, dan riwayat semua perubahan "
             "(proyek, keputusan, ide, vendor, anggota, pengaturan) yang bisa disaring per orang, proyek, dan tanggal. "
             "Buka lewat menu Saya → Aktivitas tim.",
     "link": "/aktivitas", "roles": ["pid_head"]},
    {"id": "2026-12-20-laporan-periode", "date": "2026-12-20", "title": "Laporan periode untuk Direksi",
     "body": "Di halaman Laporan ada tab Laporan periode: pilih bulan ini, bulan lalu, 2 mingguan, atau rentang tanggal sendiri, "
             "lalu unduh deck PowerPoint atau simpan sebagai PDF.",
     "link": None, "roles": ["pid_head", "pid_supervisor"]},
    {"id": "2026-12-19-notifikasi-hp", "date": "2026-12-19", "title": "Notifikasi ke HP",
     "body": "Aktifkan di menu Saya → Notifikasi di HP ini. PID Head mendapat notifikasi saat ada permintaan keputusan, "
             "pendaftar baru, atau permintaan reset PIN. Penanggung jawab proyek mendapat notifikasi saat keputusan keluar.",
     "link": "/saya", "roles": None},
    {"id": "2026-12-19-jadwal-bulanan", "date": "2026-12-19", "title": "Jadwal bulanan lebih ringkas",
     "body": "Satu baris per proyek dengan status sesuai jadwal atau telat berapa hari, sebulan penuh muat di layar HP, "
             "dan agenda Direksi dipisah dari target tim PID.",
     "link": "/timeline", "roles": None},
    {"id": "2026-12-15-log", "date": "2026-12-15", "title": "Yang baru & Log aktivitas",
     "body": "Pembaruan aplikasi kini tampil saat Anda masuk, dan semua riwayatnya ada di ikon lonceng di header. "
             "PID Head bisa membuat pengumuman untuk peran tertentu dan melihat Log aktivitas: siapa masuk, kapan, "
             "dari perangkat apa, dan halaman yang dibuka.",
     "link": None, "roles": None},
    {"id": "2026-12-10-direksi", "date": "2026-12-10", "title": "Report Direksi",
     "body": "Menu Direksi: 6 slide (ringkasan, tren, pipeline per tahap, kalender launch, perlu perhatian, catatan "
             "meeting) dengan Cetak / PDF.",
     "link": "/direksi", "roles": ["pid_head"]},
]

PAGES = {"/beranda": "Beranda", "/direksi": "Report Direksi", "/proyek": "Proyek", "/kandidat": "Kandidat",
         "/vendor": "Vendor", "/kalender": "Kalender", "/launch": "Launch board", "/saya": "Saya", "/timeline": "Jadwal bulanan", "/aktivitas": "Aktivitas tim", "/keputusan": "Keputusan",
         "/laporan": "Laporan", "/harga": "Harga", "/survey": "Survey"}

crk = CRKActivity(
    app_name="PID Dashboard", db=get_db, user_dep=current_member,
    ident=lambda m: (m.get("id"), m.get("name"), "admin" if m.get("isAdmin") and m.get("role") not in ROLES else m.get("role")),
    is_admin=is_head, can_view_log=is_head,
    roles={**ROLES, "admin": "Admin"}, updates=UPDATES, page_labels=PAGES)
