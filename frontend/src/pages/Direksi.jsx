import React, { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api.js'
import { fmtTgl, fmtPeriod, useToast } from '../ui.jsx'

const TOTAL = 6
const PRINT_CSS = `@media print {
  @page { size: A4 landscape; margin: 9mm }
  .no-print, .fixed, .sticky { display: none !important }
  main { padding: 0 !important; max-width: none !important }
  /* animasi masuk halaman mulai dari transparan; di cetakan harus langsung terlihat */
  .page-in, .dk-slide * { animation: none !important }
  .page-in { opacity: 1 !important; transform: none !important }
  .dk-slide { break-after: page; break-inside: avoid; border: 0 !important; background: white !important; box-shadow: none !important; min-height: 0 !important; margin: 0 !important; padding: 0 !important }
  .dk-slide:last-of-type { break-after: auto }
  .dk-slide .overflow-x-auto { overflow: visible !important }
  .dk-slide th, .dk-slide td { padding: 4px 6px !important; font-size: 10.5px !important }
}`
const BULAN = ['Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni', 'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember']
const monthLabel = (m) => (m ? `${BULAN[+m.slice(5) - 1]} ${m.slice(0, 4)}` : '')
const shiftMonth = (m, n) => { const d = new Date(+m.slice(0, 4), +m.slice(5) - 1 + n, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}` }
const num = (v) => (v == null ? '–' : Math.round(v).toLocaleString('id-ID'))
const val = (m, v = m.value) => (v == null ? '–' : m.unit === '%' ? `${num(v)}%` : num(v))
const STATUS_TONE = { on_track: 'text-hijau', at_risk: 'text-amber', blocked: 'text-bata', not_started: 'text-char/60' }

function Sub({ m, prevLabel, isCurrent }) {
  const c = 'text-xs text-char/60'
  if (m.value == null) return <span className={c}>{isCurrent ? 'Belum ada data' : 'Hanya tersedia untuk bulan berjalan'}</span>
  if (m.target != null) return <span className={c}>Target setahun {num(m.target)} menu</span>
  if (m.agg === 'last') return <span className={c}>{m.note || 'Posisi saat ini'}</span>
  if (m.prev == null) return <span className={c}>{prevLabel}: belum ada data</span>
  return <span className={c}>{prevLabel}: {val(m, m.prev)}{m.partial ? ' (sebulan penuh)' : ''}</span>
}

function Slide({ n, active, showAll, kicker, title, children }) {
  return (
    <section data-testid={`slide-${n}`} aria-hidden={!active && !showAll}
      className={`dk-slide card flex-col p-5 sm:p-8 ${active || showAll ? 'flex' : 'hidden print:flex'} ${showAll ? 'mb-5' : 'min-h-[calc(100dvh-360px)] sm:min-h-[calc(100dvh-300px)]'}`}>
      <div className="mb-5 flex items-end justify-between gap-4 border-b-2 border-bata pb-3">
        <div className="min-w-0">
          <div className="text-[11px] font-bold uppercase tracking-[.12em] text-char/60">{kicker}</div>
          <h2 className="text-2xl font-extrabold leading-tight text-bata sm:text-3xl">{title}</h2>
        </div>
        <div className="whitespace-nowrap text-xs tabular-nums text-char/60">{n} / {TOTAL}</div>
      </div>
      <div className="min-h-0 flex-1">{children}</div>
    </section>
  )
}

const Tag = ({ children }) => <span className="inline-flex rounded-full border border-line bg-white px-2.5 py-0.5 text-xs font-semibold">{children}</span>

function Big({ m, prevLabel, isCurrent }) {
  const bad = m.better === 'down' && m.value > 0
  return (
    <div className="rounded-xl border border-line bg-white/70 p-4" data-testid={`big-${m.key}`}>
      <div className="text-xs font-semibold text-char/60 sm:text-sm">{m.label}</div>
      <div className={`my-2 whitespace-nowrap text-[clamp(1.4rem,3vw,2.3rem)] font-extrabold leading-none tabular-nums ${m.value == null ? 'text-char/30' : bad ? 'text-bata' : 'text-char'}`}>{val(m)}{m.target != null && m.value != null && <span className="text-base font-bold text-char/50"> / {num(m.target)}</span>}</div>
      <Sub m={m} prevLabel={prevLabel} isCurrent={isCurrent} />
    </div>
  )
}

function Notes({ month, notes, onSaved }) {
  const toast = useToast()
  const [f, setF] = useState(notes)
  const [busy, setBusy] = useState(false)
  useEffect(() => { setF(notes) }, [notes, month])
  const dirty = ['highlights', 'issues', 'decisions'].some((k) => (f[k] || '') !== (notes[k] || ''))
  const save = async () => {
    setBusy(true)
    try {
      const r = await api(`/api/direksi/notes?month=${month}`, { method: 'PUT', body: { highlights: f.highlights, issues: f.issues, decisions: f.decisions }, label: 'Catatan Report Direksi' })
      if (r && r.updatedAt) { onSaved(r); toast('Catatan meeting tersimpan') } else toast('Sedang offline. Catatan dikirim saat online kembali')
    } catch (e) { toast(e.message, 'err') }
    setBusy(false)
  }
  const box = (k, label, hint) => (
    <div className="min-w-0">
      <label className="lbl !text-sm !text-char" htmlFor={`note-${k}`}>{label}</label>
      <textarea id={`note-${k}`} className="inp min-h-[150px] print:hidden" maxLength={4000} placeholder={hint} value={f[k] || ''} onChange={(e) => setF((p) => ({ ...p, [k]: e.target.value }))} />
      <div className="hidden min-h-[60px] whitespace-pre-wrap break-words text-sm print:block">{f[k] || '–'}</div>
    </div>
  )
  return (
    <div>
      <div className="grid gap-4 md:grid-cols-3 print:grid-cols-3">
        {box('highlights', 'Sorotan', 'Hal utama yang disampaikan ke direksi')}
        {box('issues', 'Kendala', 'Hambatan dan support yang dibutuhkan')}
        {box('decisions', 'Keputusan', 'Keputusan direksi, pemilik, dan tenggat')}
      </div>
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
        <span className="text-xs text-char/60">{notes.updatedAt ? `Terakhir disimpan ${new Date(notes.updatedAt).toLocaleString('id-ID', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })} oleh ${notes.updatedBy}.` : 'Belum ada catatan untuk bulan ini.'}</span>
        <button className="btn-p no-print" onClick={save} disabled={busy || !dirty}>{busy ? 'Menyimpan…' : dirty ? 'Simpan catatan' : 'Tersimpan'}</button>
      </div>
    </div>
  )
}

export default function Direksi({ state }) {
  const today = state.serverToday || new Date().toLocaleDateString('sv-SE')
  const [month, setMonth] = useState(today.slice(0, 7))
  const [d, setD] = useState(null)
  const [error, setError] = useState('')
  const [idx, setIdx] = useState(0)
  const [showAll, setShowAll] = useState(false)
  const [isFull, setIsFull] = useState(false)
  const root = useRef(null)

  useEffect(() => {
    let live = true; setError('')
    api(`/api/direksi/report?month=${month}`).then((x) => { if (live) setD(x) }).catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [month])

  const go = useCallback((n) => setIdx((i) => Math.max(0, Math.min(TOTAL - 1, typeof n === 'function' ? n(i) : n))), [])
  useEffect(() => {
    const onKey = (e) => {
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return
      if (['ArrowRight', 'PageDown'].includes(e.key)) { e.preventDefault(); go((i) => i + 1) }
      else if (['ArrowLeft', 'PageUp'].includes(e.key)) { e.preventDefault(); go((i) => i - 1) }
    }
    const onFs = () => setIsFull(!!document.fullscreenElement)
    window.addEventListener('keydown', onKey); document.addEventListener('fullscreenchange', onFs)
    return () => { window.removeEventListener('keydown', onKey); document.removeEventListener('fullscreenchange', onFs) }
  }, [go])
  const toggleFull = () => { try { document.fullscreenElement ? document.exitFullscreen() : root.current?.requestFullscreen?.() } catch { /* browser tidak mendukung */ } }

  const ready = d && d.month === month
  const slide = (n) => ({ n, active: idx === n - 1, showAll })
  const prevLabel = ready ? monthLabel(d.prevMonth) : ''
  const M = ready ? Object.fromEntries(d.metrics.map((m) => [m.key, m])) : {}
  const LVL = { bad: ['border-bata', 'Perlu tindakan'], warn: ['border-amber', 'Perlu dicek'] }
  const pill = 'inline-flex h-11 items-center rounded-xl border border-line bg-white'
  const th = 'bg-bata px-2 sm:px-3 py-2 text-left text-xs font-bold text-white whitespace-nowrap'
  const td = 'border-b border-line px-2 sm:px-3 py-2 text-sm'
  const maxStage = ready ? Math.max(1, ...d.byStage.map((s) => s.count)) : 1
  const periods = ready ? [...new Set(d.slots.map((s) => s.period))] : []

  return (
    <div ref={root} className={isFull ? 'overflow-y-auto bg-cream p-4' : 'pb-6'}>
      <style>{PRINT_CSS}</style>
      <div className="no-print">
        <h1 className="text-xl font-extrabold">Report Direksi</h1>
        <p className="mb-3 text-sm text-char/60">Bahan meeting direksi per bulan. Angka sama dengan Beranda dan Laporan; posisi proyek adalah posisi hari ini.</p>
        <div className="mb-4 flex flex-wrap items-center gap-2">
          <div className={pill}>
            <button className="h-11 w-11 text-lg" onClick={() => { setMonth(shiftMonth(month, -1)); go(0) }} aria-label="Bulan sebelumnya">‹</button>
            <span className="min-w-[124px] px-1 text-center text-sm font-bold">{monthLabel(month)}</span>
            <button className="h-11 w-11 text-lg" onClick={() => { setMonth(shiftMonth(month, 1)); go(0) }} aria-label="Bulan berikutnya">›</button>
          </div>
          <div className={pill}>
            <button className="h-11 w-11 text-lg disabled:opacity-40" onClick={() => go((i) => i - 1)} disabled={showAll || idx === 0} aria-label="Slide sebelumnya">‹</button>
            <span className="w-14 text-center text-xs tabular-nums" data-testid="slide-pos">{showAll ? 'semua' : `${idx + 1} / ${TOTAL}`}</span>
            <button className="h-11 w-11 text-lg disabled:opacity-40" onClick={() => go((i) => i + 1)} disabled={showAll || idx === TOTAL - 1} aria-label="Slide berikutnya">›</button>
          </div>
          <button className="btn-o !min-h-[44px]" onClick={() => setShowAll((s) => !s)}>{showAll ? 'Mode slide' : 'Lihat semua'}</button>
          <button className="btn-o !hidden !min-h-[44px] md:!inline-flex" onClick={toggleFull}>{isFull ? 'Keluar layar penuh' : 'Layar penuh'}</button>
          <button className="btn-p !min-h-[44px]" onClick={() => window.print()} disabled={!ready}>Cetak / PDF</button>
        </div>
      </div>
      {!ready ? (error ? <div className="card p-5 text-sm text-bata">{error}</div> : <div className="text-sm text-char/60">Memuat report…</div>) : (
        <>
          <Slide {...slide(1)} kicker="Cimol Bojot AA · PID Dashboard" title="Ringkasan Periode">
            <div className="mb-4 flex flex-wrap gap-2">
              <Tag>Periode: {monthLabel(d.month)}</Tag>
              <Tag>Data per {d.today.split('-').reverse().join('/')}</Tag>
              {d.isCurrent ? <Tag>Bulan berjalan</Tag> : <Tag>Posisi proyek hanya untuk bulan berjalan</Tag>}
            </div>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-3 print:grid-cols-3" data-testid="direksi-tiles">
              {['activeProjects', 'onTrackPct', 'overSla', 'waitingDecision', 'launchesYtd', 'emptySlotsNext3m'].map((k) => M[k] && <Big key={k} m={M[k]} prevLabel={prevLabel} isCurrent={d.isCurrent} />)}
            </div>
            <p className="mt-4 text-sm text-char/70">
              Launch di {monthLabel(d.month)}: <b className="text-char">{val(M.launchesMonth)}</b> menu{M.launchesMonth.prev != null ? ` (${prevLabel}: ${val(M.launchesMonth, M.launchesMonth.prev)})` : ''}
              {d.isCurrent && <> · Tersendat <b className={M.blocked.value ? 'text-bata' : 'text-char'}>{val(M.blocked)}</b> · Berisiko telat launch <b className="text-char">{val(M.atRisk)}</b></>}.
              {d.nextLaunch && <> Launch berikutnya: <b className="text-char">{d.nextLaunch.nama}</b>, {fmtTgl(d.nextLaunch.date)} ({d.nextLaunch.daysTo} hari lagi).</>}
            </p>
            {d.takeaway && <p className="mt-2 text-sm">{d.takeaway}</p>}
          </Slide>

          <Slide {...slide(2)} kicker="Pipeline" title="Proyek per Langkah & Kategori">
            <div className="grid gap-8 lg:grid-cols-2 print:grid-cols-2">
              <div className="min-w-0">
                <h3 className="mb-2 text-sm font-bold">7 langkah pengembangan menu</h3>
                {d.byStage.map((s) => (
                  <div key={s.stage} className="flex items-center gap-2 py-1 text-sm">
                    <span className="w-40 shrink-0 truncate">{s.stage}. {s.nama}</span>
                    <div className="h-5 min-w-0 flex-1 overflow-hidden rounded bg-white/70"><div className="h-full bg-bata" style={{ width: `${s.count / maxStage * 100}%` }} /></div>
                    <b className="w-6 shrink-0 text-right tabular-nums">{s.count}</b>
                  </div>
                ))}
                <p className="mt-2 text-xs text-char/60">Jumlah proyek berjalan di tiap langkah, posisi hari ini.</p>
              </div>
              <div className="min-w-0">
                <h3 className="mb-2 text-sm font-bold">Per kategori</h3>
                <div className="overflow-x-auto rounded-xl border border-line">
                  <table className="w-full border-collapse"><thead><tr><th className={th}>Kategori</th><th className={`${th} text-right`}>Berjalan</th><th className={`${th} text-right`}>Launch {d.today.slice(0, 4)}</th><th className={`${th} text-right`}>Target</th></tr></thead>
                    <tbody>{d.byCategory.map((c) => <tr key={c.category}><td className={`${td} font-bold`}>{c.category}</td><td className={`${td} text-right tabular-nums`}>{c.active}</td><td className={`${td} text-right tabular-nums`}>{c.launchedYtd}</td><td className={`${td} text-right tabular-nums`}>{c.target ?? '–'}</td></tr>)}</tbody></table>
                </div>
              </div>
            </div>
          </Slide>

          <Slide {...slide(3)} kicker="Rincian" title="Proyek Berjalan">
            {!d.projects.length ? <p className="text-sm text-char/60">Belum ada proyek berjalan.</p> : (
              <div className="overflow-x-auto rounded-xl border border-line">
                <table className="w-full border-collapse">
                  <thead><tr><th className={th}>Proyek</th><th className={`${th} hidden sm:table-cell print:table-cell`}>Kategori</th><th className={`${th} hidden sm:table-cell print:table-cell`}>Langkah</th><th className={th}>Status</th><th className={`${th} text-right`}>Target launch</th></tr></thead>
                  <tbody>{d.projects.map((p) => (
                    <tr key={p.kode}>
                      <td className={td}><b>{p.nama}</b><div className="text-xs text-char/60">{p.kode}<span className="sm:hidden print:hidden"> · {p.category}</span></div><div className="text-xs sm:hidden print:hidden">Langkah {p.stage}. {p.stageName}</div></td>
                      <td className={`${td} hidden sm:table-cell print:table-cell`}>{p.category}</td>
                      <td className={`${td} hidden sm:table-cell print:table-cell`}>{p.stage}. {p.stageName}</td>
                      <td className={`${td} font-bold sm:whitespace-nowrap ${STATUS_TONE[p.status] || ''}`}>{p.statusLabel}{p.lewatSla && <div className="text-xs text-bata">Lewat SLA {Math.abs(p.slaSisa || 0)} hari</div>}</td>
                      <td className={`${td} text-right sm:whitespace-nowrap`}>{p.targetLaunch ? fmtTgl(p.targetLaunch) : 'TBD'}{p.daysToLaunch != null && <div className="text-xs text-char/60">{p.daysToLaunch >= 0 ? `${p.daysToLaunch} hari lagi` : `lewat ${-p.daysToLaunch} hari`}</div>}</td>
                    </tr>))}</tbody>
                </table>
              </div>
            )}
            <p className="mt-2 text-xs text-char/60">Status dan SLA mengikuti aturan yang sama dengan halaman Proyek.</p>
          </Slide>

          <Slide {...slide(4)} kicker="Jadwal" title="Kalender Launch 6 Bulan">
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 print:grid-cols-3">
              {periods.map((per) => (
                <div key={per} className="rounded-xl border border-line bg-white/70 p-3">
                  <div className="mb-1 text-sm font-extrabold">{fmtPeriod(per)}</div>
                  {d.slots.filter((s) => s.period === per).map((s, i) => (
                    <div key={i} className="flex items-baseline justify-between gap-2 border-t border-line py-1 text-sm">
                      <span className="text-char/70">{s.category}</span>
                      <span className={`text-right font-bold ${s.launched ? 'text-hijau' : s.project ? '' : 'text-bata'}`}>{s.project || (s.terlambat ? 'Kosong, sudah telat mulai' : 'Kosong')}{s.launched ? ' ✓' : ''}</span>
                    </div>
                  ))}
                </div>
              ))}
            </div>
            {!periods.length && <p className="text-sm text-char/60">Belum ada slot launch 6 bulan ke depan.</p>}
            <p className="mt-3 text-sm">{d.launched.length ? `Launch di ${monthLabel(d.month)}: ${d.launched.map((p) => `${p.nama} (${fmtTgl(p.launchedAt)})`).join(', ')}.` : `Tidak ada menu yang launch di ${monthLabel(d.month)}.`}</p>
          </Slide>

          <Slide {...slide(5)} kicker="Tindak lanjut" title="Perlu Perhatian">
            {!d.isCurrent ? <p className="text-sm text-char/60">Daftar ini hanya tersedia untuk bulan berjalan karena memakai posisi proyek hari ini.</p> : !d.attention.length ? <p className="text-sm">Tidak ada proyek yang tersendat, lewat SLA, menunggu keputusan, atau slot launch yang kosong.</p> : (
              <ul className="grid gap-2 lg:grid-cols-2 print:grid-cols-2" data-testid="direksi-attention">
                {d.attention.map((a, i) => (
                  <li key={i} className={`rounded-r-lg border-l-4 bg-white/70 px-3 py-2 ${LVL[a.level]?.[0] || 'border-line'}`}>
                    <div className="flex flex-wrap items-baseline justify-between gap-2"><span className="text-sm font-bold">{a.title}</span><span className="text-[11px] font-bold text-char/60">{LVL[a.level]?.[1]}</span></div>
                    <div className="text-sm">{a.detail}</div>
                  </li>
                ))}
              </ul>
            )}
            {d.attentionCount > d.attention.length && <p className="mt-2 text-xs text-char/60">Ditampilkan {d.attention.length} dari {d.attentionCount} butir.</p>}
          </Slide>

          <Slide {...slide(6)} kicker="Penutup" title="Catatan & Keputusan Meeting">
            <Notes month={d.month} notes={d.notes} onSaved={(n) => setD({ ...d, notes: n })} />
          </Slide>

          {!showAll && (
            <div className="no-print mt-3 flex justify-center gap-1.5" role="tablist" aria-label="Pilih slide">
              {Array.from({ length: TOTAL }, (_, i) => (
                <button key={i} role="tab" aria-selected={i === idx} aria-label={`Slide ${i + 1}`} onClick={() => go(i)} className="flex h-6 items-center px-1">
                  <span className={`block h-2.5 rounded-full transition-all ${i === idx ? 'w-7 bg-bata' : 'w-2.5 bg-line'}`} />
                </button>
              ))}
            </div>
          )}
          <p className="no-print mt-2 hidden text-center text-[11px] text-char/60 md:block">Tombol panah ← → di keyboard untuk pindah slide.</p>
        </>
      )}
    </div>
  )
}
