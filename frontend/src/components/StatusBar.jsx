export default function StatusBar({ health }) {
  if (!health) {
    return (
      <div className="status-bar">
        <div className="status-item">
          <span className="item-value dim">—</span>
        </div>
      </div>
    )
  }

  const STATUS_COLORS = {
    running: '#22c55e',
    stale:   '#f59e0b',
    unknown: '#475569',
  }
  const dotColor = STATUS_COLORS[health.status] ?? '#475569'

  const ago = health.last_cycle_ago_seconds
  const agoStr = ago == null ? '—'
    : ago < 60    ? `${ago}s ago`
    : ago < 3600  ? `${Math.floor(ago / 60)}m ago`
    : `${Math.floor(ago / 3600)}h ago`

  const pnl = health.session_pnl ?? 0
  const pnlClass = pnl > 0 ? 'positive' : pnl < 0 ? 'negative' : 'neutral'

  return (
    <div className="status-bar">
      <div className="status-item">
        <span
          className={`status-dot${health.status === 'running' ? ' status-dot-running' : ''}`}
          style={{ background: dotColor }}
        />
        <span className="status-label" style={{ color: dotColor }}>
          {health.status.toUpperCase()}
        </span>
      </div>
      <div className="status-item">
        <span className="item-label">Last cycle</span>
        <span className="item-value">{agoStr}</span>
      </div>
      <div className="status-item">
        <span className="item-label">Cycles</span>
        <span className="item-value">{health.cycles_run}</span>
      </div>
      <div className="status-item">
        <span className="item-label">Markets</span>
        <span className="item-value">{health.market_count?.toLocaleString() ?? '—'}</span>
      </div>
      <div className="status-item">
        <span className="item-label">Signals</span>
        <span className="item-value">
          {health.signal_count}
          {health.conflict_count > 0 && (
            <span style={{ color: '#f87171', marginLeft: '0.4rem' }}>
              {health.conflict_count} CONFLICT
            </span>
          )}
        </span>
      </div>
      <div className="status-item">
        <span className="item-label">Open positions</span>
        <span className="item-value">{health.open_positions}</span>
      </div>
      <div className="status-item">
        <span className="item-label">Session P&amp;L</span>
        <span className={`item-value ${pnlClass}`}>
          {pnl >= 0 ? '+' : ''}${pnl.toFixed(2)}
          {health.halted && <span style={{ color: '#f87171', marginLeft: '0.4rem' }}>HALTED</span>}
        </span>
      </div>
    </div>
  )
}
