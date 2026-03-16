const MONTH = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']

function fmtEndDate(iso) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    return `${MONTH[d.getUTCMonth()]} ${d.getUTCDate()}`
  } catch {
    return '—'
  }
}

function SignalRow({ s, positionMap }) {
  const pvt = s.price_vs_target
  const pvtClass = pvt > 0 ? 'positive' : pvt < 0 ? 'negative' : ''
  const pvtStr = pvt != null
    ? `${pvt >= 0 ? '+' : ''}${(pvt * 100).toFixed(1)}%`
    : '—'

  const pos = positionMap?.[s.market_id]
  const upnl = pos?.upnl
  const upnlStr = upnl != null
    ? `${upnl >= 0 ? '+' : ''}$${Math.abs(upnl).toFixed(2)}`
    : null
  const upnlClass = upnl != null ? (upnl >= 0 ? 'positive' : 'negative') : ''

  return (
    <tr className={`conf-${s.confidence}`}>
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
      <td className="mono dim ends-cell">{fmtEndDate(s.end_date)}</td>
      {pos && (
        <>
          <td className="mono dim">{pos.entry_price?.toFixed(3) ?? '—'}</td>
          <td className="mono">{pos.current_price?.toFixed(3) ?? '—'}</td>
          <td className={`mono ${upnlClass}`}>{upnlStr ?? '—'}</td>
        </>
      )}
    </tr>
  )
}

export default function SignalsTable({ signals, loading, positions }) {
  if (loading) {
    return <div className="empty-state">Loading signals…</div>
  }
  if (!signals || signals.length === 0) {
    return <div className="empty-state">No signals for the current cycle.</div>
  }

  // Build position map by market_id
  const positionMap = {}
  if (positions) {
    for (const p of positions) {
      if (p.market_id) positionMap[p.market_id] = p
    }
  }

  // Sort: CONFLICT → HIGH → MEDIUM → LOW, then edge desc within tier
  const TIER = { CONFLICT: 0, HIGH: 1, MEDIUM: 2, LOW: 3 }
  const sorted = [...signals].sort((a, b) => {
    const td = (TIER[a.confidence] ?? 4) - (TIER[b.confidence] ?? 4)
    return td !== 0 ? td : (b.edge ?? 0) - (a.edge ?? 0)
  })

  // Split: signals with open positions → trades taken; rest → pending signals
  const tradeTaken = sorted.filter(s => positionMap[s.market_id])
  const pending    = sorted.filter(s => !positionMap[s.market_id])

  const baseHeaders = (
    <tr>
      <th>Confidence</th>
      <th>Side</th>
      <th>Question</th>
      <th>YES price</th>
      <th>Edge</th>
      <th>Spot vs target</th>
      <th>Ends</th>
    </tr>
  )

  const tradeHeaders = (
    <tr>
      <th>Confidence</th>
      <th>Side</th>
      <th>Question</th>
      <th>YES price</th>
      <th>Edge</th>
      <th>Spot vs target</th>
      <th>Ends</th>
      <th>Entry</th>
      <th>Current</th>
      <th>P&amp;L</th>
    </tr>
  )

  return (
    <div className="signals-sections">
      {pending.length > 0 && (
        <div>
          <div className="subsection-label">Signals this cycle</div>
          <div className="table-wrapper">
            <table>
              <thead>{baseHeaders}</thead>
              <tbody>
                {pending.map((s, i) => (
                  <SignalRow key={s.market_id ?? i} s={s} positionMap={null} />
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tradeTaken.length > 0 && (
        <div>
          <div className="subsection-label trades-label">
            Trades taken ({tradeTaken.length})
          </div>
          <div className="table-wrapper">
            <table>
              <thead>{tradeHeaders}</thead>
              <tbody>
                {tradeTaken.map((s, i) => (
                  <SignalRow key={s.market_id ?? i} s={s} positionMap={positionMap} />
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {pending.length === 0 && tradeTaken.length === 0 && (
        <div className="empty-state">No signals for the current cycle.</div>
      )}
    </div>
  )
}
