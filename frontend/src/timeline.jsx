import React, { useEffect, useMemo, useRef, useState } from 'react'
import { BULAN, ROMAN, STAGE_NAMES, STAGE, Pill, fmtTgl } from './ui.jsx'

const DAY = 864e5
const pd = (s) => (s ? new Date(s.slice(0, 10) + 'T00:00:00') : null)
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const HARI = ['Min', 'Sen', 'Sel', 'Rab', 'Kam', 'Jum', 'Sab']
const GATE = { 4: 'Keputusan lanjut/stop', 6: 'Keputusan lanjut/stop', 7: 'Persetujuan launch' }

export function monthOf(today) {
  const t = pd(today) || new Date()
  return `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}`
}

/** Builds rows (project → stages overlapping the month) and an agenda for the month. */
export function buildMonth(projects, month, today = '') {
  const [y, m] = month.split('-').map(Number)
  const start = new Date(y, m - 1, 1), end = new Date(y, m, 0)
  const s0 = iso(start), e0 = iso(end)
  const overlaps = (a, b) => a && b && a <= e0 && b >= s0
  const rows = [], agenda = []
  for (const p of projects) {
    if (p.status === 'dropped') continue
    const stages = []
    p.stages.forEach((s, i) => {
      if (s.state === 'skipped') return
      const n = i + 1
      const aEnd = s.actualEnd || (s.actualStart ? null : null)
      const plannedIn = overlaps(s.plannedStart, s.plannedEnd)
      const actualIn = s.actualStart && overlaps(s.actualStart, s.actualEnd || e0)
      if (!plannedIn && !actualIn) return
      stages.push({ n, ...s, aEnd })
      const label = `${STAGE[i].santai}`
      const stStart = s.actualStart ? 'done' : (today && s.plannedStart < today ? 'late' : 'upcoming')
      const stEnd = s.state === 'done' ? 'done' : (today && s.plannedEnd < today ? 'late' : 'upcoming')
      if (s.plannedStart && s.plannedStart >= s0 && s.plannedStart <= e0)
        agenda.push({ date: s.plannedStart, p, n, kind: GATE[n] ? 'gatestart' : 'mulai', text: `Mulai ${label}`, note: s.notes, status: stStart })
      if (s.plannedEnd && s.plannedEnd >= s0 && s.plannedEnd <= e0)
        agenda.push({ date: s.plannedEnd, p, n, kind: GATE[n] ? 'gate' : 'selesai', text: GATE[n] ? `${GATE[n]} · ${label}` : `Target selesai ${label}`, note: GATE[n] ? s.notes : '', status: stEnd })
    })
    if (p.targetLaunch && p.targetLaunch >= s0 && p.targetLaunch <= e0)
      agenda.push({ date: p.targetLaunch, p, n: 8, kind: 'launch', text: 'Target launch', status: p.status === 'done' ? 'done' : 'upcoming' })
    if (stages.length) rows.push({ p, stages })
  }
  agenda.sort((a, b) => a.date.localeCompare(b.date) || a.n - b.n)
  // merge the same event on the same date across projects (e.g. two projects start Pengujian Konsep on 23 Nov)
  const merged = []
  for (const a of agenda) {
    const prev = merged.find((x) => x.date === a.date && x.text === a.text && x.status === a.status)
    if (prev) { prev.items.push(a) } else merged.push({ ...a, items: [a] })
  }
  return { rows, agenda: merged, start, end, days: end.getDate(), s0, e0 }
}

export function monthSummary(projects, month, today) {
  const { rows, agenda } = buildMonth(projects, month, today)
  const [y, m] = month.split('-').map(Number)
  const gates = agenda.filter((a) => a.kind === 'gate' || a.kind === 'gatestart').reduce((n, a) => n + a.items.length, 0)
  const launches = agenda.filter((a) => a.kind === 'launch').length
  const stageCount = rows.reduce((a, r) => a + r.stages.length, 0)
  const late = rows.flatMap((r) => r.stages.filter((s) => s.state === 'in_progress' && s.plannedEnd && s.plannedEnd < today).map((s) => `${r.p.nama} di ${STAGE[s.n - 1].santai}`))
  let txt = `${BULAN[m - 1]} ${y}: ${rows.length} proyek, ${stageCount} langkah dikerjakan`
  txt += gates ? `; ${gates} agenda tes/keputusan bersama Direksi & PID Head` : ''
  txt += launches ? `; ${launches} target launch` : ''
  txt += '.'
  if (late.length) txt += ` Yang telat: ${late.join(', ')}.`
  return txt
}

const diff = (a, b) => Math.round((pd(a) - pd(b)) / DAY)

/** Where a project stands against its own plan, in plain words. */
export function planStatus(p, today) {
  if (p.status === 'done') return { key: 'done', label: 'Sudah launch', color: '#2F6B4A', late: 0 }
  const s = p.stages[p.currentStage - 1]
  if (!s || !s.plannedEnd) return { key: 'none', label: 'Belum dijadwalkan', color: '#8A8378', late: 0 }
  const late = s.state !== 'done' && today > s.plannedEnd ? diff(today, s.plannedEnd) : 0
  if (late > 0) return { key: 'late', label: `Telat ${late} hari`, color: '#B42F27', late }
  if (s.state === 'not_started') return { key: 'wait', label: 'Belum mulai', color: '#8A8378', late: 0 }
  return { key: 'ok', label: 'Sesuai jadwal', color: '#2F6B4A', late: 0 }
}

/** One line per project for the month, plus the dates Direksi cares about. */
function buildBoard(projects, month, today) {
  const [y, m] = month.split('-').map(Number)
  const start = new Date(y, m - 1, 1), days = new Date(y, m, 0).getDate()
  const s0 = iso(start), e0 = iso(new Date(y, m, 0))
  const hit = (a, b) => a && b && a <= e0 && b >= s0
  const col = (d) => Math.max(0, Math.min(days, diff(d, s0)))
  const rows = [], direksi = [], tim = []
  const when = (date, done) => {
    if (done) return { t: 'Selesai', c: '#2F6B4A' }
    const d = diff(date, today)
    if (d < 0) return { t: `Terlambat ${-d} hari`, c: '#B42F27' }
    if (d === 0) return { t: 'Hari ini', c: '#B8741A' }
    return { t: `${d} hari lagi`, c: '#8A8378' }
  }
  for (const p of projects) {
    if (p.status === 'dropped') continue
    const segs = []
    p.stages.forEach((s, i) => {
      if (s.state === 'skipped') return
      const n = i + 1, nama = STAGE[i].santai
      const cur = p.status !== 'done' && p.currentStage === n && s.state === 'in_progress'
      if (hit(s.plannedStart, s.plannedEnd)) {
        segs.push({ n, nama, a: col(s.plannedStart), b: Math.min(days, col(s.plannedEnd) + 1), kind: s.state === 'done' ? 'done' : cur ? 'cur' : 'plan',
          cutL: s.plannedStart < s0, cutR: s.plannedEnd > e0, tip: `${STAGE_NAMES[i]}: ${fmtTgl(s.plannedStart)} – ${fmtTgl(s.plannedEnd)}${s.notes ? ' · ' + s.notes : ''}` })
      } else if (cur && s.actualStart && s.actualStart <= e0 && today >= s0 && !(s.plannedEnd && s.plannedEnd < s0)) {
        // being worked on this month although the plan puts it in another month
        segs.push({ n, nama, a: col(s.actualStart), b: Math.min(days, col(today < e0 ? today : e0) + 1), kind: 'cur', early: true, cutL: s.actualStart < s0,
          tip: `${STAGE_NAMES[i]}: mulai ${fmtTgl(s.actualStart)}${s.plannedStart ? `, rencananya ${fmtTgl(s.plannedStart)}` : ''}` })
      }
      const inM = (d) => d && d >= s0 && d <= e0
      if (n === 4 || n === 6) {
        if (inM(s.plannedStart)) direksi.push({ date: s.plannedStart, p, n, title: `Mulai ${nama} bersama Direksi`, note: s.notes, st: when(s.plannedStart, !!s.actualStart) })
        if (inM(s.plannedEnd)) direksi.push({ date: s.plannedEnd, p, n, gate: true, title: `Keputusan: lanjut atau stop (setelah ${nama})`, note: '', st: when(s.plannedEnd, s.state === 'done') })
      } else if (n < 7 && inM(s.plannedEnd)) tim.push({ date: s.plannedEnd, p, n, title: `Target selesai ${nama}`, note: s.notes, st: when(s.plannedEnd, s.state === 'done') })
    })
    const launch = p.targetLaunch && p.targetLaunch >= s0 && p.targetLaunch <= e0 ? col(p.targetLaunch) : null
    if (launch !== null) direksi.push({ date: p.targetLaunch, p, n: 8, launch: true, title: 'Target launch', note: '', st: when(p.targetLaunch, p.status === 'done') })
    const st = planStatus(p, today)
    const cs = p.stages[p.currentStage - 1]
    // overdue stretch: from the day after the current step should have ended, up to today
    let over = null
    if (st.late && cs.plannedEnd < e0 && today >= s0) {
      const a = cs.plannedEnd < s0 ? 0 : col(cs.plannedEnd) + 1, b = Math.min(days, col(today < e0 ? today : e0) + 1)
      if (b > a) over = { a, b }
    }
    if (segs.length || launch !== null || over) rows.push({ p, segs, launch, st, over })
  }
  const group = (list) => {
    list.sort((a, b) => a.date.localeCompare(b.date) || a.n - b.n)
    const out = []
    for (const a of list) {
      const prev = out.find((x) => x.date === a.date && x.title === a.title && x.st.t === a.st.t)
      if (prev) prev.items.push(a); else out.push({ ...a, items: [a] })
    }
    return out
  }
  return { rows, direksi: group(direksi), tim: group(tim), days, s0, e0, y, m, col,
    counts: { proyek: rows.length, telat: rows.filter((r) => r.st.late).length, keputusan: direksi.filter((a) => a.gate).length, launch: direksi.filter((a) => a.launch).length } }
}

const SEG = {
  done: 'bg-[#DCEBE1] text-hijau',
  cur: 'bg-bata text-cream',
  plan: 'bg-white text-char/75 ring-1 ring-inset ring-line',
}

function AgendaList({ title, sub, list, today, empty }) {
  return (
    <div className="agenda-block">
      <div className="mb-2"><span className="text-[16px] font-extrabold text-bata">{title}</span>{sub && <span className="ml-2 text-xs text-char/60">{sub}</span>}</div>
      {list.length ? (
        <div className="card divide-y divide-line">
          {list.map((a, i) => (
            <div key={i} className="agenda-row flex gap-3 px-3 py-2.5">
              <div className="w-11 shrink-0 text-center">
                <div className="text-[20px] font-extrabold leading-none text-bata">{Number(a.date.slice(8, 10))}</div>
                <div className="mt-0.5 text-[10.5px] text-char/60">{HARI[pd(a.date).getDay()]}</div>
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="text-[14px] font-bold leading-snug">{a.title}</span>
                  <Pill color={a.st.c}>{a.st.t}</Pill>
                </div>
                {a.items.map((it, j) => <div key={j} className="mt-0.5 text-[12.5px] leading-snug text-char/70"><b className="font-semibold text-char/90">{it.p.nama}</b>{it.note ? ` · ${it.note}` : ''}</div>)}
              </div>
            </div>
          ))}
        </div>
      ) : <div className="card p-3 text-sm text-char/60">{empty}</div>}
    </div>
  )
}

export function TimelineMonth({ projects, categories, today, month, setMonth, onEdit, present }) {
  const [cat, setCat] = useState('')
  const filtered = useMemo(() => projects.filter((p) => !cat || p.category === cat), [projects, cat])
  const B = useMemo(() => buildBoard(filtered, month, today), [filtered, month, today])
  const { rows, days, s0, e0, y, m, col, counts } = B
  const shift = (d) => { const t = new Date(y, m - 1 + d, 1); setMonth(`${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}`) }
  const pct = (x) => `${(x / days) * 100}%`
  // measured width of the day track, so labels are only drawn where they fit
  const ref = useRef(null)
  const [tw, setTw] = useState(700)
  useEffect(() => {
    const f = () => { if (ref.current) setTw(ref.current.getBoundingClientRect().width) }
    f(); window.addEventListener('resize', f)
    const mq = window.matchMedia?.('print'); mq?.addEventListener?.('change', f)
    return () => { window.removeEventListener('resize', f); mq?.removeEventListener?.('change', f) }
  }, [rows.length])
  const dw = tw / days
  const todayIn = today >= s0 && today <= e0
  const tx = todayIn ? col(today) + 0.5 : null
  const dayList = Array.from({ length: days }, (_, i) => new Date(y, m - 1, i + 1))
  const showDay = (d) => dw >= 17 || d.getDate() === 1 || d.getDate() % 5 === 0
  const stats = [[counts.proyek, 'proyek dikerjakan', '#212121'], [counts.telat, 'telat dari rencana', counts.telat ? '#B42F27' : '#2F6B4A'],
    [counts.keputusan, 'keputusan Direksi', '#B8741A'], [counts.launch, 'target launch', '#2F6B4A']]

  return (
    <div className={present ? 'tl-present' : ''}>
      <div className="mb-3 flex flex-wrap items-center gap-2 print:hidden">
        <button className="btn-o h-10 min-h-0 w-10 px-0" onClick={() => shift(-1)} aria-label="Bulan sebelumnya">‹</button>
        <div className="min-w-[120px] text-center text-[17px] font-extrabold text-bata">{BULAN[m - 1]} {y}</div>
        <button className="btn-o h-10 min-h-0 w-10 px-0" onClick={() => shift(1)} aria-label="Bulan berikutnya">›</button>
        <select className="inp ml-auto w-auto py-2" value={cat} onChange={(e) => setCat(e.target.value)} aria-label="Kategori">
          <option value="">Semua kategori</option>
          {Object.entries(categories).map(([k, c]) => <option key={k} value={k}>{c.label}</option>)}
        </select>
      </div>
      <div className="mb-2 hidden text-[20px] font-extrabold text-bata print:block">Jadwal PID · {BULAN[m - 1]} {y}</div>

      <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        {stats.map(([n, l, c]) => (
          <div key={l} className="card px-3 py-2">
            <div className="text-[24px] font-extrabold leading-none" style={{ color: c }}>{n}</div>
            <div className="mt-1 text-[12px] leading-tight text-char/70">{l}</div>
          </div>
        ))}
      </div>

      <div className="card overflow-hidden">
        {/* day header */}
        <div className="border-b border-line bg-bata text-cream md:grid md:grid-cols-[minmax(220px,270px)_1fr]">
          <div className="hidden px-3 py-2 text-[12px] font-bold md:block">Proyek</div>
          <div ref={ref} className="relative h-8">
            {dayList.map((d, i) => {
              const we = d.getDay() === 0 || d.getDay() === 6
              return <div key={i} className={`absolute inset-y-0 flex items-center justify-center text-[11px] font-semibold ${we ? 'bg-black/15' : ''}`} style={{ left: pct(i), width: pct(1) }}>
                {showDay(d) && iso(d) !== today ? d.getDate() : ''}</div>
            })}
            {tx !== null && <div className="absolute inset-y-1 z-10 flex -translate-x-1/2 items-center whitespace-nowrap rounded bg-cream px-1.5 text-[10.5px] font-extrabold text-bata" style={{ left: pct(tx) }}>Hari ini · {Number(today.slice(8))}</div>}
          </div>
        </div>
        {rows.length === 0 && <div className="p-4 text-sm text-char/60">Tidak ada langkah yang dijadwalkan bulan ini.</div>}
        {rows.map(({ p, segs, launch, st, over }) => (
          <div key={p.id} className="tl-row border-b border-line last:border-0 md:grid md:grid-cols-[minmax(220px,270px)_1fr]">
            <div className="px-3 pb-1 pt-2.5 md:border-r md:border-line md:py-2.5">
              <div className="flex items-start justify-between gap-2">
                <button className={`min-w-0 text-left font-bold leading-snug ${present ? 'text-[15px]' : 'text-[14px]'}`} disabled={!onEdit} onClick={() => onEdit?.(p, p.currentStage)}>{p.nama}</button>
                <span className="shrink-0"><Pill color={st.color}>{st.label}</Pill></span>
              </div>
              <div className="mt-0.5 text-[11.5px] leading-snug text-char/65">{categories[p.category].label} · {p.targetLaunch ? `launch ${fmtTgl(p.targetLaunch)}` : 'launch belum ditentukan'}</div>
              {p.status !== 'done' && <div className="text-[11.5px] leading-snug text-char/65">Sekarang: <b className="font-semibold text-char/90">langkah {p.currentStage} · {STAGE[p.currentStage - 1].santai}</b></div>}
              {onEdit && <div className="mt-1 flex flex-wrap items-center gap-1 print:hidden">
                <span className="text-[10.5px] text-char/55">Atur jadwal:</span>
                {p.stages.map((s, i) => s.state !== 'skipped' && <button key={i} onClick={() => onEdit(p, i + 1)} title={STAGE[i].santai}
                  className={`h-6 w-6 rounded-full text-[11px] font-bold ${s.plannedStart ? 'bg-tint2 text-bata' : 'border border-dashed border-bata text-bata'}`}>{i + 1}</button>)}
              </div>}
            </div>
            <div className="relative h-[62px] md:h-auto md:min-h-[62px]">
              {dayList.map((d, i) => (d.getDay() === 0 || d.getDay() === 6) && <div key={i} className="absolute inset-y-0 bg-black/[0.035]" style={{ left: pct(i), width: pct(1) }} />)}
              {segs.map((g) => {
                const wpx = (g.b - g.a) * dw
                const label = wpx > 84 ? `${g.n} · ${g.nama}` : wpx > 22 ? `${g.n}` : ''
                return (
                  <div key={g.n} title={g.tip} onClick={() => onEdit?.(p, g.n)}
                    className={`absolute top-2 flex h-[26px] items-center overflow-hidden px-1.5 text-[11.5px] font-bold ${SEG[g.kind]} ${g.early ? 'opacity-80' : ''} ${onEdit ? 'cursor-pointer' : ''} ${g.cutL ? 'rounded-l-none' : 'rounded-l-md'} ${g.cutR ? 'rounded-r-none' : 'rounded-r-md'}`}
                    style={{ left: `calc(${pct(g.a)} + 1px)`, width: `calc(${pct(g.b - g.a)} - 2px)` }}>
                    <span className="truncate">{g.kind === 'done' && wpx > 40 ? '✓ ' : ''}{label}</span>
                  </div>
                )
              })}
              {segs.filter((g) => g.kind === 'cur' && (g.b - g.a) * dw <= 84).map((g) => {
                // too narrow for its own name: write it beside the block
                const right = g.b < days * 0.6
                return <div key={`l${g.n}`} className="absolute top-2 flex h-[26px] items-center whitespace-nowrap text-[11.5px] font-bold text-bata"
                  style={right ? { left: `calc(${pct(g.b)} + 5px)` } : { right: `calc(${pct(days - g.a)} + 5px)` }}>{g.nama}{g.early ? ' · mulai lebih awal' : ''}</div>
              })}
              {over && (
                <div className="tl-over absolute top-[38px] flex h-[16px] items-center overflow-hidden rounded px-1.5 text-[10.5px] font-bold text-bata"
                  style={{ left: `calc(${pct(over.a)} + 1px)`, width: `calc(${pct(over.b - over.a)} - 2px)` }}>
                  <span className="truncate">{(over.b - over.a) * dw > 150 ? `${STAGE[p.currentStage - 1].santai} belum selesai · ${st.label.toLowerCase()}` : (over.b - over.a) * dw > 70 ? st.label : ''}</span>
                </div>
              )}
              {launch !== null && <div className="absolute top-2 z-10 flex h-[26px] -translate-x-1/2 items-center rounded-md bg-hijau px-1.5 text-[10.5px] font-extrabold tracking-wide text-white" style={{ left: pct(launch + 0.5) }} title={`Target launch ${fmtTgl(p.targetLaunch)}`}>LAUNCH</div>}
              {tx !== null && <div className="absolute inset-y-0 z-10 w-[2px] bg-bata" style={{ left: pct(tx) }} />}
            </div>
          </div>
        ))}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line px-3 py-2 text-[11.5px] text-char/75">
          <span className="font-semibold text-char/60">Cara baca:</span>
          <span className="flex items-center gap-1.5"><i className="inline-block h-3 w-6 rounded bg-white ring-1 ring-inset ring-line" />Rencana</span>
          <span className="flex items-center gap-1.5"><i className="inline-block h-3 w-6 rounded bg-bata" />Sedang dikerjakan</span>
          <span className="flex items-center gap-1.5"><i className="inline-block h-3 w-6 rounded bg-[#DCEBE1]" />Selesai</span>
          <span className="flex items-center gap-1.5"><i className="tl-over inline-block h-3 w-6 rounded" />Terlambat</span>
          <span className="flex items-center gap-1.5"><i className="inline-block h-3 w-[2px] bg-bata" />Hari ini</span>
          <span>Angka = urutan langkah (1 Cari Ide … 7 Siap Jual)</span>
        </div>
      </div>

      <div className="mt-5 grid gap-5 lg:grid-cols-2">
        <AgendaList title="Agenda Direksi & PID Head" sub={`${BULAN[m - 1]} ${y}`} list={B.direksi} today={today} empty="Tidak ada tes, keputusan, atau launch bulan ini." />
        <AgendaList title="Target tim PID" sub="tenggat tiap langkah" list={B.tim} today={today} empty="Tidak ada tenggat langkah bulan ini." />
      </div>
    </div>
  )
}
