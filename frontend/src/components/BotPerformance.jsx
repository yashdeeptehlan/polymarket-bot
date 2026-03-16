export default function BotPerformance({ portfolio, health }) {
  const closed    = portfolio?.closed_positions ?? []
  const positions = portfolio?.positions ?? []

  const wins     = closed.filter(t => (t.pnl ?? 0) > 0).length
  const losses   = closed.filter(t => (t.pnl ?? 0) < 0).length
  const winRate  = closed.length > 0 ? ((wins / closed.length) * 100).toFixed(1) : null

  const grossWin  = closed.filter(t => t.pnl > 0).reduce((s, t) => s + t.pnl, 0)
  const grossLoss = closed.filter(t => t.pnl < 0).reduce((s, t) => s + Math.abs(t.pnl), 0)
  const profitFactor = grossLoss > 0
    ? (grossWin / grossLoss).toFixed(2)
    : grossWin > 0 ? '∞' : null

  const pnls      = closed.map(t => t.pnl).filter(p => p != null)
  const bestTrade = pnls.length > 0 ? Math.max(...pnls) : null
  const worstTrade = pnls.length > 0 ? Math.min(...pnls) : null

  const closedPnl = closed.reduce((s, t) => s + (t.pnl ?? 0), 0)
  const openPnl   = positions.reduce((s, p) => s + (p.upnl ?? 0), 0)
  const totalPnl  = closedPnl + openPnl

  // Avg trade duration
  let avgDuration = null
  const durations = closed.map(t => {
    try { return (new Date(t.closed_at) - new Date(t.opened_at)) / 86400000 }
    catch { return null }
  }).filter(d => d != null && d >= 0)
  if (durations.length > 0) {
    const avg = durations.reduce((a, b) => a + b, 0) / durations.length
    avgDuration = avg < 1 ? `${(avg * 24).toFixed(1)}h` : `${avg.toFixed(1)}d`
  }

  // Active since — earliest opened_at across open + closed
  const allDates = [
    ...closed.map(t => t.opened_at),
    ...positions.map(p => p.opened_at),
  ].filter(Boolean).sort()
  const activeSince = allDates[0]
    ? new Date(allDates[0]).toLocaleDateString('en-US', { month: 'short', day: 'numeric' })
    : null

  const avgDown = health?.averaging_down_enabled

  const stats = [
    { label: 'Total Trades',   value: closed.length + positions.length },
    { label: 'Win Rate',       value: winRate != null ? `${winRate}%` : '—',
      sub: winRate != null ? `${wins}W / ${losses}L` : null },
    { label: 'Profit Factor',  value: profitFactor ?? '—' },
    { label: 'Best Trade',     value: bestTrade != null ? `${bestTrade >= 0 ? '+' : ''}$${bestTrade.toFixed(3)}` : '—',
      cls: bestTrade > 0 ? 'positive' : '' },
    { label: 'Worst Trade',    value: worstTrade != null ? `$${worstTrade.toFixed(3)}` : '—',
      cls: worstTrade < 0 ? 'negative' : '' },
    { label: 'Total P&L',      value: `${totalPnl >= 0 ? '+' : ''}$${totalPnl.toFixed(3)}`,
      cls: totalPnl >= 0 ? 'positive' : 'negative' },
    { label: 'Avg Duration',   value: avgDuration ?? '—' },
    { label: 'Active Since',   value: activeSince ?? '—' },
  ]

  return (
    <div className="panel panel-performance">
      <div className="panel-header">
        <span className="panel-title">&#128202; BOT PERFORMANCE</span>
        <span className="panel-badge">
          {closed.length} CLOSED &middot; {positions.length} OPEN
        </span>
        <span
          className={`avg-down-badge ${avgDown ? 'avg-down-on' : 'avg-down-off'}`}
          title={
            'Averaging down adds a second position when the market price moves against ' +
            'your entry by >5 cents, improving your average entry price. ' +
            'Constraints: max 2 entries per market, max $10 total, only when end date ' +
            'is 5+ days away and your thesis is still confirmed by real-world prices. ' +
            'Risk: doubles exposure if thesis is wrong. ' +
            `Set AVERAGING_DOWN=${avgDown ? 'false' : 'true'} in .env to toggle.`
          }
        >
          AVG-DN {avgDown ? 'ON' : 'OFF'} ?
        </span>
      </div>
      <div className="performance-stats">
        {stats.map(s => (
          <div key={s.label} className="perf-stat">
            <div className="perf-label">{s.label}</div>
            <div className={`perf-value ${s.cls ?? ''}`}>{s.value}</div>
            {s.sub && <div className="perf-sub">{s.sub}</div>}
          </div>
        ))}
      </div>
    </div>
  )
}
