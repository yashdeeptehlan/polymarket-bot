const TICKER_CONFIG = [
  { key: 'bitcoin',     label: 'BTC',    url: 'https://www.tradingview.com/chart/?symbol=BINANCE:BTCUSDT' },
  { key: 'ethereum',    label: 'ETH',    url: 'https://www.tradingview.com/chart/?symbol=BINANCE:ETHUSDT' },
  { key: 'solana',      label: 'SOL',    url: 'https://www.tradingview.com/chart/?symbol=BINANCE:SOLUSDT' },
  { key: 'ripple',      label: 'XRP',    url: 'https://www.tradingview.com/chart/?symbol=BINANCE:XRPUSDT' },
  { key: 'hyperliquid', label: 'HYPE',   url: 'https://www.tradingview.com/chart/?symbol=BINANCE:HYPEUSDT' },
  { key: 'gold',        label: 'GOLD',   url: 'https://www.tradingview.com/chart/?symbol=TVC:GOLD' },
  { key: 'silver',      label: 'SILVER', url: 'https://www.tradingview.com/chart/?symbol=TVC:SILVER' },
]

function formatPrice(price, key) {
  if (price == null) return '—'
  if (key === 'bitcoin' || key === 'ethereum')
    return `$${price.toLocaleString(undefined, { maximumFractionDigits: 0 })}`
  if (key === 'gold' || key === 'silver')
    return `$${price.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
  if (price >= 100)
    return `$${price.toLocaleString(undefined, { maximumFractionDigits: 2 })}`
  return `$${price.toFixed(4)}`
}

export default function TickerBar({ prices, loading }) {
  return (
    <div className="ticker-bar">
      {TICKER_CONFIG.map(({ key, label, url }) => {
        const data    = prices?.[key]
        const price   = data?.price
        const change  = data?.change_24h
        const chgCls  = change > 0 ? 'positive' : change < 0 ? 'negative' : 'neutral'
        const chgStr  = change != null
          ? `${change >= 0 ? '+' : ''}${change.toFixed(2)}%`
          : null

        return (
          <a
            key={key}
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            className={`ticker-item${loading && !prices ? ' ticker-loading' : ''}`}
          >
            <span className="ticker-symbol">{label}</span>
            <span className="ticker-price">{formatPrice(price, key)}</span>
            {chgStr && (
              <span className={`ticker-change ${chgCls}`}>{chgStr}</span>
            )}
          </a>
        )
      })}
      <div className="ticker-updated">
        {prices ? '30s' : loading ? '…' : '—'}
      </div>
    </div>
  )
}
