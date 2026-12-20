import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { go } from '../App.jsx'
import { Pill, Section, Title, fmtTgl } from '../ui.jsx'

const jam = (iso) => new Date(iso).toLocaleTimeString('id-ID', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Jakarta' }).replace(':', '.')
const hari = (iso) => new Date(iso).toLocaleDateString('en-CA', { timeZone: 'Asia/Jakarta' })
const lalu = (iso) => { const m = Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000)); return m < 1 ? 'baru saja' : `${m} menit lalu` }
const GCOL = { proyek: '#212121', keputusan: '#B8741A', ide: '#2F6B4A', vendor: '#5B4B8A', anggota: '#B42F27', pengaturan: '#8A8378' }

function Online() {
  const [rows, setRows] = useState(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    const load = () => api('/api/crk/online').then((r) => { setRows(r); setErr('') }).catch((e) => setErr(e.message))
    load()
    const id = setInterval(() => { if (!document.hidden) load() }, 30000)
    return () => clearInterval(id)
  }, [])
  return (
    <Section title={`Sedang online${rows ? ` · ${rows.length}` : ''}`} sub="Aplikasi terbuka dalam 5 menit terakhir. Diperbarui tiap 30 detik">
      {err && <div className="card p-3 text-sm text-bata">{err}</div>}
      {rows && rows.length === 0 && <div className="card p-3 text-sm text-char/60">Tidak ada yang sedang membuka aplikasi.</div>}
      {rows && rows.length > 0 && <div className="card divide-y divide-line">
        {rows.map((r, i) => (
          <div key={i} className="flex items-center gap-3 px-3 py-2.5">
            <span className="relative flex h-2.5 w-2.5 shrink-0"><span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-hijau opacity-50" /><span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-hijau" /></span>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[14px] font-bold">{r.name} <span className="font-normal text-char/60">· {r.role_label}</span></div>
              <div className="truncate text-[12px] text-char/65">{r.page_label ? `Di halaman ${r.page_label}` : 'Aplikasi terbuka'}{r.device ? ` · ${r.device}` : ''}</div>
            </div>
            <span className="shrink-0 text-[11.5px] text-char/60">{lalu(r.last_seen_at)}</span>
          </div>
        ))}
      </div>}
    </Section>
  )
}

function Changes({ today }) {
  const [f, setF] = useState({ frm: '', to: '', projectId: '', by: '', group: '' })
  const [d, setD] = useState(null)
  const [err, setErr] = useState('')
  const [limit, setLimit] = useState(200)
  useEffect(() => {
    const q = new URLSearchParams({ ...Object.fromEntries(Object.entries(f).filter(([, v]) => v)), limit })
    let on = true
    api(`/api/changes?${q}`).then((r) => on && (setD(r), setErr(''))).catch((e) => on && setErr(e.message))
    return () => { on = false }
  }, [f, limit])
  const set = (k) => (e) => { setLimit(200); setF((o) => ({ ...o, [k]: e.target.value })) }
  const days = []
  for (const r of d?.rows || []) { const k = hari(r.at); const last = days[days.length - 1]; if (last && last.k === k) last.rows.push(r); else days.push({ k, rows: [r] }) }
  const active = Object.values(f).some(Boolean)
  return (
    <Section title="Riwayat perubahan" sub="Semua perubahan data: proyek, keputusan, ide, vendor, anggota, dan pengaturan">
      <div className="mb-3 grid grid-cols-2 gap-2 md:grid-cols-5">
        <select className="inp min-w-0 py-2 text-sm" value={f.group} onChange={set('group')} aria-label="Jenis perubahan"><option value="">Semua jenis</option>{d && Object.entries(d.groups).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
        <select className="inp min-w-0 py-2 text-sm" value={f.projectId} onChange={set('projectId')} aria-label="Proyek"><option value="">Semua proyek</option>{d?.projects.map((p) => <option key={p.id} value={p.id}>{p.nama}</option>)}</select>
        <select className="inp min-w-0 py-2 text-sm" value={f.by} onChange={set('by')} aria-label="Orang"><option value="">Semua orang</option>{d?.people.map((p) => <option key={p} value={p}>{p}</option>)}</select>
        <label className="text-[11px] text-char/60">Dari<input type="date" className="inp mt-0.5 py-1.5 text-sm" value={f.frm} max={f.to || today} onChange={set('frm')} /></label>
        <label className="text-[11px] text-char/60">Sampai<input type="date" className="inp mt-0.5 py-1.5 text-sm" value={f.to} min={f.frm} max={today} onChange={set('to')} /></label>
      </div>
      {active && <button className="mb-2 text-sm font-semibold text-bata" onClick={() => setF({ frm: '', to: '', projectId: '', by: '', group: '' })}>Hapus semua filter</button>}
      {err && <div className="card p-3 text-sm text-bata">{err}</div>}
      {d && d.rows.length === 0 && <div className="card p-3 text-sm text-char/60">{active ? 'Tidak ada perubahan yang cocok dengan filter ini.' : 'Belum ada perubahan yang tercatat.'}</div>}
      {days.map((day) => (
        <div key={day.k} className="mb-3">
          <div className="mb-1 text-[12.5px] font-bold text-char/70">{day.k === today ? 'Hari ini' : fmtTgl(day.k)}</div>
          <div className="card divide-y divide-line">
            {day.rows.map((r) => (
              <div key={r.id} className="flex gap-3 px-3 py-2.5">
                <div className="w-10 shrink-0 pt-0.5 text-[12px] font-semibold text-char/60">{jam(r.at)}</div>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="text-[13.5px] font-bold leading-snug">{r.label}</span>
                    <Pill color={GCOL[r.group]}>{r.groupLabel}</Pill>
                  </div>
                  {r.text && <div className="mt-0.5 break-words text-[12.5px] leading-snug text-char/80">{r.text}</div>}
                  <div className="mt-0.5 text-[11.5px] text-char/60">
                    {r.by}
                    {r.project && <> · {r.projectId ? <button className="font-semibold text-bata" onClick={() => go(`#/proyek/${r.projectId}`)}>{r.project}</button> : <span>{r.project}{r.projectDeleted ? ' (sudah dihapus)' : ''}</span>}</>}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      ))}
      {d?.more && <button className="btn-o w-full" onClick={() => setLimit((n) => n + 300)}>Tampilkan lebih lama</button>}
    </Section>
  )
}

export default function Aktivitas({ state }) {
  const head = state.me.role === 'pid_head' || state.me.isAdmin
  if (!head) return <div className="card p-4 text-sm">Halaman ini hanya untuk PID Head dan Admin.</div>
  return (
    <div>
      <Title sub="Siapa yang sedang membuka aplikasi dan apa saja yang berubah">Aktivitas Tim</Title>
      <Online />
      <Changes today={state.serverToday} />
      <p className="mt-2 text-[11.5px] text-char/60">Riwayat masuk, keluar, dan halaman yang dibuka ada di ikon lonceng → Log aktivitas.</p>
    </div>
  )
}
