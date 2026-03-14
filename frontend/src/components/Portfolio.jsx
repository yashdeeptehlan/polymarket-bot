// Deterministic mini sparkline — visual only, not real data
// Uses market_id as a seed for a plausible-looking line
function Sparkline({ marketId, positive }) {
  const seed = marketId ? parseInt(marketId.replace(/\D/g, '').slice(-6) || '0', 10) : 0
  const pts = []
  let y = 16
  for (let i = 0; i < 8; i++) {
    // Pseudo-random walk biased toward the P&L direction
    const bias = positive ? -0.6 : 0.6
    const rng = Math.sin(seed * (i + 1) * 9301 + 49297) * 0.5 + 0.5
    y = Math.max(2, Math.min(22, y + (rng - 0.5 + bias) * 5))
    pts.push(`${i * 10},${y}`)
  }
  const color = positive ? '#22c55e' : '#ef4444'
  const fillId = `spark-${marketId}`
  return (
    <svg width="70" height="24" viewBox="0 0 70 24" className="sparkline">
      <defs>
        <linearGradient id={fillId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.3" />
          <stop offset="100%" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <polyline
        points={pts.join(' ')}
        fill="none"
        stroke={color}
        strokeWidth="1.5"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
    </svg>
  )
}

// Stat card with optional sparkline
function StatCard({ label, value, sub, subClass, sparkPositive, marketId }) {
  return (
    <div className="stat-card">
      <div className="stat-label">{label}</div>
      <div className="stat-value-row">
        <div className="stat-value">{value}</div>
        {marketId !== undefined && (
          <Sparkline marketId={marketId} positive={sparkPositive} />
        )}
      </div>
      {sub != null && (
        <div className={`stat-sub ${subClass ?? ''}`}>{sub}</div>
      )}
    </div>
  )
}

export default function Portfolio({ portfolio }) {
  if (!portfolio) {
    return <div className="empty-state">Loading portfolio…</div>
  }

  const { balance, starting_balance, open_positions, session_pnl, halted, positions } = portfolio
  const totalReturn    = balance - starting_balance
  const totalReturnPct = (totalReturn / starting_balance) * 100
  const pnlClass       = session_pnl >= 0 ? 'positive' : 'negative'
  const totalClass     = totalReturn >= 0 ? 'positive' : 'negative'
  const atRisk         = positions?.reduce((s, p) => s + (p.size_usdc || 0), 0) ?? 0

  return (
    <div className="portfolio">
      <div className="portfolio-stats">
        <StatCard
          label="Balance"
          value={`$${balance?.toFixed(2)}`}
          sub={`${totalReturn >= 0 ? '+' : ''}$${totalReturn.toFixed(2)} (${totalReturnPct >= 0 ? '+' : ''}${totalReturnPct.toFixed(1)}%) all-time`}
          subClass={totalClass}
          sparkPositive={totalReturn >= 0}
          marketId="balance"
        />
        <StatCard
          label="Session P&L"
          value={`${session_pnl >= 0 ? '+' : ''}$${session_pnl?.toFixed(4)}`}
          sub={halted ? 'Trading halted' : 'Limit: −$10.00/day'}
          subClass={halted ? 'negative' : ''}
          sparkPositive={session_pnl >= 0}
          marketId="session"
        />
        <StatCard
          label="Open Positions"
          value={open_positions}
          sub={`$${atRisk.toFixed(2)} at risk`}
          sparkPositive={true}
          marketId="positions"
        />
      </div>

      {positions && positions.length > 0 ? (
        <div className="table-wrapper">
          <table>
            <thead>
              <tr>
                <th>Side</th>
                <th>Question</th>
                <th>Entry</th>
                <th>Current</th>
                <th>P&amp;L</th>
                <th>Size</th>
                <th>Shares</th>
                <th>Opened</th>
              </tr>
            </thead>
            <tbody>
              {positions.map(p => {
                const openedDate = p.opened_at
                  ? new Date(p.opened_at).toLocaleDateString(undefined, {
                      month: 'short', day: 'numeric',
                    })
                  : '—'
                const upnl = p.upnl
                const upnlClass = upnl > 0 ? 'positive' : upnl < 0 ? 'negative' : 'neutral'
                const upnlStr = upnl != null
                  ? `${upnl >= 0 ? '+' : ''}$${upnl.toFixed(3)}`
                  : '—'

                return (
                  <tr key={p.market_id}>
                    <td>
                      <span className={`side-badge side-${p.signal_type}`}>
                        {p.signal_type}
                      </span>
                    </td>
                    <td className="question-cell" title={p.question}>
                      <a
                        href={`https://polymarket.com/search?q=${encodeURIComponent(p.question ?? '')}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="market-link"
                      >
                        {p.question?.length > 62
                          ? p.question.slice(0, 62) + '…'
                          : p.question}
                      </a>
                    </td>
                    <td className="mono">{p.entry_price?.toFixed(3)}</td>
                    <td className="mono">
                      {p.current_price != null ? p.current_price.toFixed(3) : <span className="dim">—</span>}
                    </td>
                    <td className={`mono ${upnlClass}`}>{upnlStr}</td>
                    <td className="mono">${p.size_usdc?.toFixed(2)}</td>
                    <td className="mono dim">{p.shares?.toFixed(4)}</td>
                    <td className="mono dim">{openedDate}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="empty-state">No open positions.</div>
      )}
    </div>
  )
}
