import React, { useEffect, useMemo, useState } from 'react'
import { Pill, fmtTgl } from '../ui.jsx'

const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const pd = (s) => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d) }
const add = (s, n) => { const d = pd(s); d.setDate(d.getDate() + n); return iso(d) }

/** Ready-made ranges, counted from the server's "today". */
export function presets(today) {
  const t = pd(today), y = t.getFullYear(), m = t.getMonth()
  const half = t.getDate() <= 15
  return [
    { k: 'bulan', l: 'Bulan ini', frm: iso(new Date(y, m, 1)), to: iso(new Date(y, m + 1, 0)) },
    { k: 'bulanlalu', l: 'Bulan lalu', frm: iso(new Date(y, m - 1, 1)), to: iso(new Date(y, m, 0)) },
    { k: '2mg', l: '2 minggu ini', frm: half ? iso(new Date(y, m, 1)) : iso(new Date(y, m, 16)), to: half ? iso(new Date(y, m, 15)) : iso(new Date(y, m + 1, 0)) },
    { k: '2mglalu', l: '2 minggu lalu', frm: half ? iso(new Date(y, m - 1, 16)) : iso(new Date(y, m, 1)), to: half ? iso(new Date(y, m, 0)) : iso(new Date(y, m, 15)) },
  ]
}

const COL = { late: '#B42F27', ok: '#2F6B4A', done: '#2F6B4A' }
const rp = (v) => (v === null || v === undefined || v === '' ? '-' : Math.round(Number(v)).toLocaleString('id-ID'))
const pct = (v) => (v === null || v === undefined ? '-' : `${String(v).replace('.', ',')}%`)
const d2 = (s) => (s ? fmtTgl(s) : '-')

function Page({ title, rest, sub, children }) {
  return (
    <section className="pr-page mb-6 min-w-0">
      <h2 className="text-[22px] leading-tight text-bata"><b className="font-extrabold">{title}</b>{rest ? ` ${rest}` : ''}</h2>
      {sub && <div className="mb-3 mt-0.5 border-b border-line pb-2 text-[12.5px] text-char/65">{sub}</div>}
      {children}
    </section>
  )
}
const Th = ({ children, c }) => <th className={`bg-bata px-2 py-2 text-[11.5px] font-bold text-cream ${c ? 'text-center' : 'text-left'}`}>{children}</th>
const Td = ({ children, c, b, color }) => <td className={`border-b border-line px-2 py-2 align-top text-[12.5px] ${c ? 'text-center' : ''} ${b ? 'font-bold' : ''}`} style={color ? { color } : null}>{children}</td>
const Table = ({ head, center = [], children }) => (
  <div className="card overflow-x-auto"><table className="w-full min-w-[480px] border-collapse">
    <thead><tr>{head.map((h, i) => <Th key={h} c={center.includes(i)}>{h}</Th>)}</tr></thead><tbody>{children}</tbody></table></div>
)

export default function PeriodReport({ t, today }) {
  const P = useMemo(() => presets(today), [today])
  const [sel, setSel] = useState('bulan')
  const [range, setRange] = useState({ frm: P[0].frm, to: P[0].to })
  const [r, setR] = useState(null)
  const [err, setErr] = useState('')
  const qs = `t=${encodeURIComponent(t)}&frm=${range.frm}&to=${range.to}`
  useEffect(() => {
    if (!range.frm || !range.to) return
    let on = true
    setErr('')
    fetch(`/api/report/period?${qs}`).then(async (x) => { const j = await x.json(); if (!x.ok) throw new Error(j.detail || 'Gagal memuat laporan'); return j })
      .then((j) => on && setR(j)).catch((e) => on && (setErr(e.message), setR(null)))
    return () => { on = false }
  }, [qs])
  const pick = (p) => { setSel(p.k); setRange({ frm: p.frm, to: p.to }) }
  const c = r?.counts

  return (
    <div className="pr-report pb-10">
      <div className="mb-4 print:hidden">
        <div className="mb-2 flex flex-wrap gap-2">
          {P.map((p) => <button key={p.k} onClick={() => pick(p)} className={`min-h-[38px] rounded-full border px-4 text-[13px] font-semibold ${sel === p.k ? 'border-bata bg-bata text-cream' : 'border-line bg-card text-char/80'}`}>{p.l}</button>)}
          <button onClick={() => setSel('custom')} className={`min-h-[38px] rounded-full border px-4 text-[13px] font-semibold ${sel === 'custom' ? 'border-bata bg-bata text-cream' : 'border-line bg-card text-char/80'}`}>Pilih tanggal</button>
        </div>
        {sel === 'custom' && <div className="mb-2 grid max-w-md grid-cols-2 gap-2">
          <label className="text-xs text-char/65">Dari<input type="date" className="inp mt-1" value={range.frm} max={range.to} onChange={(e) => e.target.value && setRange({ ...range, frm: e.target.value })} /></label>
          <label className="text-xs text-char/65">Sampai<input type="date" className="inp mt-1" value={range.to} min={range.frm} onChange={(e) => e.target.value && setRange({ ...range, to: e.target.value })} /></label>
        </div>}
        <div className="grid max-w-md grid-cols-2 gap-2">
          <a className="btn-p text-center text-[13px]" href={`/api/report/period.pptx?${qs}`} download>Unduh deck (.pptx)</a>
          <button className="btn-o text-[13px]" onClick={() => window.print()}>Simpan PDF / Print</button>
        </div>
      </div>
      {err && <div className="card p-3 text-sm text-bata">{err}</div>}
      {!r && !err && <div className="text-sm text-char/60">Menyusun laporan…</div>}
      {r && <>
        <Page title="Laporan PID" rest={r.label} sub={`Kejadian dihitung ${d2(r.from)} – ${d2(r.to)}. Posisi proyek per ${d2(r.today)}.`}>
          <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
            {[[c.aktif, 'proyek aktif', '#212121'], [c.terlambat, 'terlambat dari rencana', c.terlambat ? '#B42F27' : '#2F6B4A'], [c.tahapSelesai, 'tahap diselesaikan', '#212121'], [c.keputusan, 'keputusan Direksi & PID Head', '#212121'],
              [c.ideBaru, 'ide menu baru', '#212121'], [c.launch, 'produk launch', '#2F6B4A'], [c.menungguKeputusan, 'menunggu keputusan', c.menungguKeputusan ? '#B8741A' : '#212121']].map(([n, l, col]) => (
              <div key={l} className="card px-3 py-2"><div className="text-[24px] font-extrabold leading-none" style={{ color: col }}>{n}</div><div className="mt-1 text-[12px] leading-tight text-char/70">{l}</div></div>))}
          </div>
          <p className="card p-3 text-[14px] leading-relaxed">{r.narrative.join(' ')}</p>
        </Page>

        <Page title="Tindak" rest="Lanjut" sub="Hal yang memerlukan perhatian Direksi dan PID Head">
          {r.followUps.length ? <div className="card divide-y divide-line">{r.followUps.map((f, i) => <div key={i} className="flex gap-2 px-3 py-2.5 text-[13.5px]"><span className="font-bold text-bata">→</span><span>{f}</span></div>)}</div>
            : <div className="card p-3 text-sm text-char/70">Tidak ada proyek yang terlambat atau menunggu keputusan saat ini.</div>}
        </Page>

        <Page title="Status" rest="Proyek" sub={`Posisi per ${d2(r.today)}`}>
          <Table head={['Proyek', 'Kategori', 'Tahap saat ini', 'Status jadwal', 'Target launch', 'Progres']} center={[4, 5]}>
            {r.projects.map((p) => <tr key={p.id}><Td b>{p.nama}</Td><Td>{p.category}</Td><Td>{p.stageN}. {p.stage}</Td><Td b color={COL[p.status.key] || '#6F6960'}>{p.status.label}</Td><Td c>{d2(p.targetLaunch)}</Td><Td c>{p.progress}%</Td></tr>)}
          </Table>
        </Page>

        <Page title="Perkembangan" rest="Periode" sub={`${d2(r.from)} – ${d2(r.to)}`}>
          {r.events.length ? <Table head={['Tanggal', 'Proyek', 'Kejadian', 'Keterangan', 'Oleh']}>
            {r.events.map((e, i) => <tr key={i}><Td b>{fmtTgl(e.date)}</Td><Td>{e.project}</Td><Td b>{e.kind}</Td><Td>{e.text}</Td><Td>{e.by}</Td></tr>)}
          </Table> : <div className="card p-3 text-sm text-char/70">Tidak ada perpindahan tahap, keputusan, atau launch yang tercatat pada periode ini.</div>}
        </Page>

        {r.details.map((d) => (
          <Page key={d.id} title="Proyek" rest={d.nama} sub={<span className="flex flex-wrap items-center gap-2">{d.category} · target launch {d2(d.targetLaunch)} <Pill color={COL[d.status.key] || '#6F6960'}>{d.status.label}</Pill></span>}>
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-[1.25fr_1fr]">
              <div className="min-w-0">
                <div className="mb-1 text-[12.5px] font-bold text-bata">Tahapan: rencana dan realisasi</div>
                <Table head={['Tahap', 'Rencana', 'Realisasi', 'Status']}>
                  {d.stages.map((s) => <tr key={s.n}><Td b>{s.n}. {s.nama}</Td><Td>{s.plan}</Td><Td>{s.actual}</Td>
                    <Td b={s.raw === 'in_progress'} color={s.raw === 'done' ? '#2F6B4A' : s.state.startsWith('Terlambat') ? '#B42F27' : s.raw === 'in_progress' ? '#212121' : '#6F6960'}>{s.state}{s.decision ? ` · ${s.decision}` : ''}</Td></tr>)}
                </Table>
              </div>
              <div className="min-w-0">
                <div className="mb-1 text-[12.5px] font-bold text-bata">Kandidat menu</div>
                {d.kandidat.length ? <>
                  <Table head={['Menu', 'Status', 'HPP', 'Harga', 'FC', 'Rasa']} center={[2, 3, 4, 5]}>
                    {d.kandidat.map((k, i) => <tr key={i}><Td b>{k.nama}</Td><Td>{k.status}</Td><Td c>{rp(k.hpp)}</Td><Td c>{rp(k.harga)}</Td><Td c>{pct(k.foodCost)}</Td><Td c>{k.rasa != null ? `${String(k.rasa).replace('.', ',')}/5` : '-'}</Td></tr>)}
                  </Table>
                  <div className="mt-1 text-[11px] text-char/60">HPP dan harga dalam rupiah per porsi. FC = food cost. Rasa = rata-rata uji responden.</div>
                </> : <div className="card p-3 text-sm text-char/60">Belum ada kandidat menu yang tercatat.</div>}
                <div className="mb-1 mt-3 text-[12.5px] font-bold text-bata">Perkembangan pada periode ini</div>
                <div className="card p-3 text-[12.5px] leading-relaxed">
                  {d.events.length ? d.events.map((e, i) => <div key={i} className="mb-1 last:mb-0"><b>{fmtTgl(e.date)}</b> · {e.kind}. {e.text}</div>) : <span className="text-char/60">Tidak ada perpindahan tahap atau keputusan pada periode ini.</span>}
                </div>
              </div>
            </div>
          </Page>
        ))}

        <Page title="Agenda" rest="Berikutnya" sub={`${d2(r.next.from)} – ${d2(r.next.to)}`}>
          {r.next.agenda.length ? <Table head={['Tanggal', 'Proyek', 'Agenda', 'Melibatkan']}>
            {r.next.agenda.map((a, i) => <tr key={i}><Td b>{fmtTgl(a.date)}</Td><Td b={a.direksi}>{a.project}</Td><Td b={a.direksi}>{a.what}</Td><Td>{a.direksi ? 'Direksi dan PID Head' : 'Tim PID'}</Td></tr>)}
          </Table> : <div className="card p-3 text-sm text-char/70">Belum ada tenggat, pengujian bersama Direksi, atau launch yang dijadwalkan pada periode berikutnya.</div>}
        </Page>
      </>}
    </div>
  )
}
