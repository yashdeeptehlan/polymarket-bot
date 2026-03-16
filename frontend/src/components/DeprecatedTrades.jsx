import { useState } from 'react'

const MONTH = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']

function fmtDate(iso) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    return `${MONTH[d.getUTCMonth()]} ${d.getUTCDate()}`
  } catch { return '—' }
}

const REASON_LABEL = {
  RESOLVED:  { label: 'RESOLVED',  cls: 'reason-resolved' },
  STOP_LOSS: { label: 'STOP LOSS', cls: 'reason-stoploss' },
  EXPIRED:   { label: 'EXPIRED',   cls: 'reason-expired' },
}

export default function DeprecatedTrades({ closed }) {
  const [open, setOpen] = useState(false)

  if (!closed || closed.length === 0) return null

  const totalPnl = closed.reduce((s, t) => s + (t.pnl ?? 0), 0)
  const totalClass = totalPnl >= 0 ? 'positive' : 'negative'

  // Most recent first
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
        <span className="panel-title">Deprecated Trades</span>
        <span className="panel-badge badge-closed">{closed.length} CLOSED</span>
        <span className={`panel-pnl ${totalClass}`}>
          {totalPnl >= 0 ? '+' : ''}${totalPnl.toFixed(2)} total
        </span>
        <span className="collapse-arrow">{open ? '▲' : '▼'}</span>
      </button>

      {open && (
        <div className="table-wrapper">
          <table>
            <thead>
              <tr>
                <th>Question</th>
                <th>Side</th>
                <th>Entry</th>
                <th>Exit</th>
                <th>Final P&amp;L</th>
                <th>Reason</th>
                <th>Closed</th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((t, i) => {
                const pnl      = t.pnl ?? null
                const pnlStr   = pnl != null ? `${pnl >= 0 ? '+' : ''}$${Math.abs(pnl).toFixed(3)}` : '—'
                const pnlClass = pnl != null ? (pnl >= 0 ? 'positive' : 'negative') : ''
                const reason   = REASON_LABEL[t.reason] ?? { label: t.reason ?? 'RESOLVED', cls: 'reason-resolved' }

                return (
                  <tr key={`${t.market_id}-${i}`}>
                    <td className="question-cell" title={t.question}>
                      <a
                        href={`https://polymarket.com/search?q=${encodeURIComponent(t.question ?? '')}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="market-link"
                      >
                        {t.question?.length > 62 ? t.question.slice(0, 62) + '…' : t.question}
                      </a>
                    </td>
                    <td>
                      <span className={`side-badge side-${t.signal_type}`}>{t.signal_type}</span>
                    </td>
                    <td className="mono">{t.entry_price?.toFixed(3) ?? '—'}</td>
                    <td className="mono">{t.exit_price?.toFixed(3) ?? '—'}</td>
                    <td className={`mono ${pnlClass}`}>{pnlStr}</td>
                    <td>
                      <span className={`reason-badge ${reason.cls}`}>{reason.label}</span>
                    </td>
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
