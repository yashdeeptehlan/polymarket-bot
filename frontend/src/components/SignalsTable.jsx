const MONTH = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']

function fmtEndDate(iso) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    return `${MONTH[d.getUTCMonth()]} ${d.getUTCDate()}`
  } catch { return '—' }
}

function daysUntil(iso) {
  if (!iso) return null
  try {
    return (new Date(iso) - Date.now()) / 86400000
  } catch { return null }
}

export default function SignalsTable({ signals, loading, positions }) {
  if (loading) return <div className="empty-state">Loading signals…</div>
  if (!signals || signals.length === 0) {
    return <div className="empty-state">No signals for the current cycle.</div>
  }

  const openIds = new Set((positions ?? []).map(p => p.market_id).filter(Boolean))

  const TIER = { CONFLICT: 0, NEWS_BOOST: 1, HIGH: 2, MEDIUM: 3, LOW: 4 }
  const pending = [...signals]
    .filter(s => !openIds.has(s.market_id))
    .sort((a, b) => {
      const td = (TIER[a.confidence] ?? 4) - (TIER[b.confidence] ?? 4)
      if (td !== 0) return td
      // Within same tier: SHORT_TERM first
      const aShort = (daysUntil(a.end_date) ?? 999) <= 7 ? 0 : 1
      const bShort = (daysUntil(b.end_date) ?? 999) <= 7 ? 0 : 1
      if (aShort !== bShort) return aShort - bShort
      return (b.edge ?? 0) - (a.edge ?? 0)
    })

  if (pending.length === 0) {
    return <div className="empty-state">All signals are currently in open positions.</div>
  }

  return (
    <div className="table-wrapper">
      <table>
        <thead>
          <tr>
            <th>Confidence</th>
            <th>Side</th>
            <th>Market</th>
            <th>Cat</th>
            <th>YES Price</th>
            <th>Edge</th>
            <th>Spot vs Target</th>
            <th>Ends</th>
          </tr>
        </thead>
        <tbody>
          {pending.map((s, i) => {
            const pvt      = s.price_vs_target
            const pvtClass = pvt > 0 ? 'positive' : pvt < 0 ? 'negative' : ''
            const pvtStr   = pvt != null
              ? `${pvt >= 0 ? '+' : ''}${(pvt * 100).toFixed(1)}%`
              : '—'
            const cat      = s.category || ''
            const days     = daysUntil(s.end_date)
            const isShort  = days != null && days > 0 && days <= 7

            return (
              <tr key={s.market_id ?? i} className={`conf-${s.confidence}`}>
                <td>
                  <span
                    className={`badge badge-${s.confidence}`}
                    title={s.news_headline ? `📰 ${s.news_headline} (${s.news_age_minutes}m ago)` : undefined}
                  >
                    {s.confidence === 'NEWS_BOOST' ? '📰 NEWS' : s.confidence}
                  </span>
                </td>
                <td>
                  <span className={`side-badge side-${s.signal_type}`}>{s.signal_type}</span>
                </td>
                <td className="question-cell" title={s.question}>
                  <a
                    href={`https://polymarket.com/search?q=${encodeURIComponent(s.question ?? '')}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="market-link"
                  >
                    {s.question?.length > 68 ? s.question.slice(0, 68) + '…' : s.question}
                  </a>
                </td>
                <td>
                  {cat && (
                    <span className={`cat-badge cat-${cat.toLowerCase()}`}>{cat}</span>
                  )}
                </td>
                <td className="mono">{s.yes_price?.toFixed(3) ?? '—'}</td>
                <td className="mono dim">{s.edge != null ? `+${s.edge.toFixed(4)}` : '—'}</td>
                <td className={`mono ${pvtClass}`}>{pvtStr}</td>
                <td className="mono dim ends-cell">
                  {fmtEndDate(s.end_date)}
                  {isShort && (
                    <span
                      className="badge-short"
                      title={`Resolves in ${days.toFixed(1)} days`}
                    >⚡ SHORT</span>
                  )}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
