import { useState } from 'react'

const MONTH = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']

function fmtDate(iso) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    return `${MONTH[d.getUTCMonth()]} ${d.getUTCDate()}`
  } catch { return '—' }
}

function fmtDuration(openedAt, closedAt) {
  try {
    const ms   = new Date(closedAt) - new Date(openedAt)
    const mins = ms / 60000
    if (mins < 60)  return `${Math.round(mins)}m`
    const hrs = mins / 60
    if (hrs < 24)   return `${hrs.toFixed(1)}h`
    return `${(hrs / 24).toFixed(1)}d`
  } catch { return '—' }
}

const REASON_LABEL = {
  RESOLVED:  { label: 'RESOLVED ✅',   cls: 'reason-resolved' },
  STOP_LOSS: { label: 'STOP LOSS 🛑',  cls: 'reason-stoploss' },
  EXPIRED:   { label: 'EXPIRED ⏰',    cls: 'reason-expired' },
}

export default function DeprecatedTrades({ closed }) {
  const [open, setOpen] = useState(false)

  if (!closed || closed.length === 0) return null

  const wins      = closed.filter(t => (t.pnl ?? 0) > 0).length
  const losses    = closed.filter(t => (t.pnl ?? 0) < 0).length
  const winRate   = closed.length > 0 ? ((wins / closed.length) * 100).toFixed(1) : '—'
  const totalPnl  = closed.reduce((s, t) => s + (t.pnl ?? 0), 0)
  const totalClass = totalPnl >= 0 ? 'positive' : 'negative'

  const sorted = [...closed].sort((a, b) =>
    (b.closed_at ?? '').localeCompare(a.closed_at ?? '')
  )

  return (
    <div className="panel panel-deprecated">
      <button
        className="panel-collapse-header"
        onClick={() => setOpen(o => !o)}
        aria-expanded={open}
      >
        <span className="panel-title">&#128193; TRADE HISTORY</span>
        <span className="panel-badge badge-closed">{closed.length} TOTAL</span>
        <span className="panel-badge" style={{ background: 'rgba(63,185,80,0.15)', color: '#3fb950' }}>
          {wins}W
        </span>
        <span className="panel-badge" style={{ background: 'rgba(248,81,73,0.15)', color: '#f85149' }}>
          {losses}L
        </span>
        <span className="panel-badge">Win Rate: {winRate}%</span>
        <span className={`panel-pnl ${totalClass}`}>
          {totalPnl >= 0 ? '+' : ''}${totalPnl.toFixed(3)} total
        </span>
        <span className="collapse-arrow">{open ? '▲' : '▼'}</span>
      </button>

      {open && (
        <div className="table-wrapper">
          <table>
            <thead>
              <tr>
                <th>Market</th>
                <th>Cat</th>
                <th>Side</th>
                <th>Entry</th>
                <th>Exit</th>
                <th>P&amp;L</th>
                <th>ROI%</th>
                <th>Reason</th>
                <th>Duration</th>
                <th>Closed</th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((t, i) => {
                const pnl      = t.pnl ?? null
                const pnlStr   = pnl != null ? `${pnl >= 0 ? '+' : ''}$${Math.abs(pnl).toFixed(3)}` : '—'
                const pnlClass = pnl != null ? (pnl >= 0 ? 'positive' : 'negative') : ''
                const roi      = (pnl != null && t.size_usdc > 0)
                  ? ((pnl / t.size_usdc) * 100).toFixed(1)
                  : null
                const roiStr   = roi != null ? `${roi >= 0 ? '+' : ''}${roi}%` : '—'
                const reason   = REASON_LABEL[t.reason] ?? { label: t.reason ?? 'RESOLVED', cls: 'reason-resolved' }
                const cat      = t.category || ''

                return (
                  <tr
                    key={`${t.market_id}-${i}`}
                    onClick={() => window.open(
                      `https://polymarket.com/search?q=${encodeURIComponent(t.question ?? '')}`,
                      '_blank', 'noopener,noreferrer'
                    )}
                    style={{ cursor: 'pointer' }}
                    title={t.question}
                  >
                    <td className="question-cell">
                      {t.question?.length > 52 ? t.question.slice(0, 52) + '…' : t.question}
                    </td>
                    <td>
                      {cat && (
                        <span className={`cat-badge cat-${cat.toLowerCase()}`}>{cat}</span>
                      )}
                    </td>
                    <td>
                      <span className={`side-badge side-${t.signal_type}`}>{t.signal_type}</span>
                    </td>
                    <td className="mono">{t.entry_price?.toFixed(3) ?? '—'}</td>
                    <td className="mono">{t.exit_price?.toFixed(3) ?? '—'}</td>
                    <td className={`mono ${pnlClass}`}>{pnlStr}</td>
                    <td className={`mono ${pnlClass}`}>{roiStr}</td>
                    <td>
                      <span className={`reason-badge ${reason.cls}`}>{reason.label}</span>
                    </td>
                    <td className="mono dim">{fmtDuration(t.opened_at, t.closed_at)}</td>
                    <td className="mono dim">{fmtDate(t.closed_at)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
