const CONF_ORDER = ['CONFLICT', 'HIGH', 'MEDIUM', 'LOW']

export default function SignalsTable({ signals, loading }) {
  if (loading) {
    return <div className="empty-state">Loading signals…</div>
  }
  if (!signals || signals.length === 0) {
    return <div className="empty-state">No signals for the current cycle.</div>
  }

  // Sort: CONFLICT → HIGH → MEDIUM → LOW, then edge desc within tier
  const TIER = { CONFLICT: 0, HIGH: 1, MEDIUM: 2, LOW: 3 }
  const sorted = [...signals].sort((a, b) => {
    const td = (TIER[a.confidence] ?? 4) - (TIER[b.confidence] ?? 4)
    return td !== 0 ? td : (b.edge ?? 0) - (a.edge ?? 0)
  })

  return (
    <div className="table-wrapper">
      <table>
        <thead>
          <tr>
            <th>Confidence</th>
            <th>Side</th>
            <th>Question</th>
            <th>YES price</th>
            <th>Edge</th>
            <th>Spot vs target</th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((s, i) => {
            const pvt = s.price_vs_target
            const pvtClass = pvt > 0 ? 'positive' : pvt < 0 ? 'negative' : ''
            const pvtStr = pvt != null
              ? `${pvt >= 0 ? '+' : ''}${(pvt * 100).toFixed(1)}%`
              : '—'

            return (
              <tr key={s.market_id ?? i} className={`conf-${s.confidence}`}>
                <td>
                  <span className={`badge badge-${s.confidence}`}>
                    {s.confidence}
                  </span>
                </td>
                <td>
                  <span className={`side-badge side-${s.signal_type}`}>
                    {s.signal_type}
                  </span>
                </td>
                <td className="question-cell" title={s.question}>
                  <a
                    href={`https://polymarket.com/search?q=${encodeURIComponent(s.question ?? '')}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="market-link"
                  >
                    {s.question?.length > 74
                      ? s.question.slice(0, 74) + '…'
                      : s.question}
                  </a>
                </td>
                <td className="mono">{s.yes_price?.toFixed(3) ?? '—'}</td>
                <td className="mono dim">
                  {s.edge != null ? `+${s.edge.toFixed(4)}` : '—'}
                </td>
                <td className={`mono ${pvtClass}`}>{pvtStr}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
