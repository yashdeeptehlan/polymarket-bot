import { useState, useEffect, useCallback } from 'react'
import StatusBar from './components/StatusBar.jsx'
import SignalsTable from './components/SignalsTable.jsx'
import Portfolio from './components/Portfolio.jsx'
import TickerBar from './components/TickerBar.jsx'
import LiveTrades from './components/LiveTrades.jsx'
import DeprecatedTrades from './components/DeprecatedTrades.jsx'

// In dev the Vite proxy rewrites /api/* → http://localhost:8000/*.
// In production VITE_API_URL is set to the Railway server base URL so
// absolute URLs work whether the frontend is served from FastAPI or a CDN.
const API = import.meta.env.VITE_API_URL
  ? `${import.meta.env.VITE_API_URL}/api`
  : '/api'
const FETCH_TIMEOUT_MS = 20_000

function fetchWithTimeout(url, opts = {}) {
  const ac = new AbortController()
  const timeout = setTimeout(() => ac.abort(), FETCH_TIMEOUT_MS)
  return fetch(url, { ...opts, signal: ac.signal }).then(r => {
    clearTimeout(timeout)
    return r
  })
}

export default function App() {
  const [health,    setHealth]    = useState(null)
  const [signals,   setSignals]   = useState(null)
  const [portfolio, setPortfolio] = useState(null)
  const [prices,    setPrices]    = useState(null)
  const [error,     setError]     = useState(null)
  const [refreshed, setRefreshed] = useState(null)
  const [loading,   setLoading]   = useState(false)
  const [tickerLoading, setTickerLoading] = useState(false)

  const fetchAll = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [h, s, p] = await Promise.all([
        fetchWithTimeout(`${API}/health`).then(r => { if (!r.ok) throw new Error(r.statusText); return r.json() }),
        fetchWithTimeout(`${API}/signals`).then(r => { if (!r.ok) throw new Error(r.statusText); return r.json() }),
        fetchWithTimeout(`${API}/portfolio`).then(r => { if (!r.ok) throw new Error(r.statusText); return r.json() }),
      ])
      setHealth(h)
      setSignals(s)
      setPortfolio(p)
      setRefreshed(new Date())
    } catch (e) {
      const msg = e.name === 'AbortError'
        ? `Request timed out after ${FETCH_TIMEOUT_MS / 1000}s — is the API running at ${API}?`
        : `Cannot reach API at ${API} — is the backend running? (${e.message})`
      setError(msg)
    } finally {
      setLoading(false)
    }
  }, [])

  const fetchPrices = useCallback(async () => {
    setTickerLoading(true)
    try {
      const data = await fetchWithTimeout(`${API}/prices`).then(r => r.json())
      setPrices(data)
    } catch {
      // ticker errors are silent — stale data stays displayed
    } finally {
      setTickerLoading(false)
    }
  }, [])

  // Initial load + 60s auto-refresh for main data
  useEffect(() => {
    fetchAll()
    const id = setInterval(fetchAll, 60_000)
    return () => clearInterval(id)
  }, [fetchAll])

  // Separate 30s ticker refresh
  useEffect(() => {
    fetchPrices()
    const id = setInterval(fetchPrices, 30_000)
    return () => clearInterval(id)
  }, [fetchPrices])

  return (
    <div className="app">
      <header>
        <div className="header-left">
          <div className="header-logo">&#9650;</div>
          <h1>Polymarket Bot</h1>
          {health?.halted && <span className="halted-badge">HALTED</span>}
        </div>
        <div className="header-right">
          {loading && <span className="loading-text">Refreshing&hellip;</span>}
          {refreshed && !loading && (
            <span className="refresh-time">
              Updated {refreshed.toLocaleTimeString()}
            </span>
          )}
          <button onClick={fetchAll} disabled={loading}>
            {loading ? '…' : 'Refresh'}
          </button>
        </div>
      </header>

      <TickerBar prices={prices} loading={tickerLoading} />

      {loading && !refreshed && (
        <div className="loading-hint">Connecting to API… (timeout {FETCH_TIMEOUT_MS / 1000}s)</div>
      )}
      {error && (
        <div className={health ? 'error-banner error-banner-inline' : 'error-banner'}>
          {error}
          {health && <span className="error-sub"> Data below is from last successful refresh. Click Refresh to retry.</span>}
        </div>
      )}

      <StatusBar health={health} />

      <main>
        {/* Panel 1 — Live Trades (only when positions exist) */}
        {portfolio?.positions?.length > 0 && (
          <section>
            <LiveTrades
              positions={portfolio.positions}
              signals={signals?.signals ?? []}
            />
          </section>
        )}

        {/* Panel 2 — Signals this cycle */}
        <section>
          <div className="section-header">
            <h2>
              Signals this cycle
              {signals?.cycle ? ` — Cycle ${signals.cycle}` : ''}
            </h2>
            {signals?.timestamp && (
              <span className="section-meta">
                {signals.market_count?.toLocaleString()} markets &middot; {signals.signal_count} signals
              </span>
            )}
          </div>
          <SignalsTable
            signals={signals?.signals ?? []}
            loading={!signals}
            positions={portfolio?.positions ?? []}
          />
        </section>

        {/* Portfolio stat cards */}
        <section>
          <div className="section-header">
            <h2>Portfolio</h2>
          </div>
          <Portfolio portfolio={portfolio} />
        </section>

        {/* Panel 3 — Deprecated Trades (collapsible) */}
        {portfolio?.closed_positions?.length > 0 && (
          <section>
            <DeprecatedTrades closed={portfolio.closed_positions} />
          </section>
        )}
      </main>
    </div>
  )
}
