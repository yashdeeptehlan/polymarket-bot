const MONTH = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']

function fmtDate(iso) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    return `${MONTH[d.getUTCMonth()]} ${d.getUTCDate()}`
  } catch { return '—' }
}

function fmtDateTime(iso) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    return `${MONTH[d.getUTCMonth()]} ${d.getUTCDate()}, ${d.getUTCHours().toString().padStart(2,'0')}:${d.getUTCMinutes().toString().padStart(2,'0')}`
  } catch { return '—' }
}

export default function LiveTrades({ positions, signals }) {
  if (!positions || positions.length === 0) return null

  const sigMap = {}
  if (signals) {
    for (const s of signals) {
      if (s.market_id) sigMap[s.market_id] = s
    }
  }

  return (
    <div className="panel panel-live">
      <div className="panel-header">
        <span className="panel-title">&#128308; LIVE TRADES</span>
        <span className="panel-badge badge-live">{positions.length} OPEN</span>
      </div>
      <div className="table-wrapper">
        <table>
          <thead>
            <tr>
              <th>Market</th>
              <th>Cat</th>
              <th>Side</th>
              <th>Entry</th>
              <th>Current</th>
              <th>Unreal P&amp;L</th>
              <th>Edge</th>
              <th>Conf</th>
              <th>End Date</th>
              <th>Opened</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {positions.map(p => {
              const sig        = sigMap[p.market_id]
              const upnl       = p.upnl
              const upnlStr    = upnl != null
                ? `${upnl >= 0 ? '+' : ''}$${Math.abs(upnl).toFixed(3)}`
                : '—'
              const upnlClass  = upnl != null ? (upnl >= 0 ? 'positive' : 'negative') : ''
              const rowClass   = upnl != null ? (upnl > 0 ? 'row-win' : upnl < 0 ? 'row-loss' : '') : ''

              const edge       = sig?.edge ?? null
              const edgeStr    = edge != null ? `+${edge.toFixed(4)}` : '—'
              const conf       = sig?.confidence ?? p.confidence ?? null
              const category   = p.category || sig?.category || ''

              let statusLabel, statusClass
              if (upnl == null)  { statusLabel = '● OPEN';  statusClass = 'status-open' }
              else if (upnl > 0) { statusLabel = '▲ WIN';   statusClass = 'status-win' }
              else if (upnl < 0) { statusLabel = '▼ LOSS';  statusClass = 'status-loss' }
              else               { statusLabel = '● FLAT';  statusClass = 'status-open' }

              return (
                <tr
                  key={p.market_id}
                  className={`live-trade-row ${rowClass}`}
                  onClick={() => window.open(
                    `https://polymarket.com/search?q=${encodeURIComponent(p.question ?? '')}`,
                    '_blank', 'noopener,noreferrer'
                  )}
                  style={{ cursor: 'pointer' }}
                >
                  <td className="question-cell" title={p.question}>
                    {p.question?.length > 56 ? p.question.slice(0, 56) + '…' : p.question}
                  </td>
                  <td>
                    {category && (
                      <span className={`cat-badge cat-${category.toLowerCase()}`}>{category}</span>
                    )}
                  </td>
                  <td>
                    <span className={`side-badge side-${p.signal_type}`}>{p.signal_type}</span>
                  </td>
                  <td className="mono">{p.entry_price?.toFixed(3) ?? '—'}</td>
                  <td className="mono">
                    {p.current_price != null
                      ? p.current_price.toFixed(3)
                      : <span className="dim">—</span>}
                  </td>
                  <td className={`mono ${upnlClass}`}>{upnlStr}</td>
                  <td className="mono dim">{edgeStr}</td>
                  <td>
                    {conf && (
                      <span className={`badge badge-${conf}`}>{conf}</span>
                    )}
                  </td>
                  <td className="mono dim ends-cell">{fmtDate(p.end_date)}</td>
                  <td className="mono dim">{fmtDateTime(p.opened_at)}</td>
                  <td><span className={`status-badge ${statusClass}`}>{statusLabel}</span></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}
