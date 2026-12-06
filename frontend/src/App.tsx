import { FormEvent, useEffect, useState } from 'react'
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  Circle,
  Cpu,
  HelpCircle,
  Loader2,
  PackageX,
  RefreshCw,
  Search,
  Sparkles,
  Tv,
  Smartphone,
  Footprints,
  Shirt,
  X,
} from 'lucide-react'
import type {
  CanonicalProduct,
  Category,
  MatchResponse,
  PlatformResult,
  ProviderStatus,
} from './types'

const SAMPLE_LINKS = [
  {
    label: 'Smartphone',
    hint: 'Brand + Model + RAM & Storage',
    icon: Smartphone,
    url: 'https://www.amazon.in/dp/B0CHX1W1XY',
  },
  {
    label: 'Television',
    hint: 'Brand + Model + Screen Size',
    icon: Tv,
    url: 'https://www.amazon.in/dp/B0GTZ8WM5W',
  },
  {
    label: 'Sneakers',
    hint: 'Brand + Model + Colour',
    icon: Footprints,
    url: 'https://www.amazon.in/dp/B098F6B34N',
  },
  {
    label: 'T-shirt / Polo',
    hint: 'Brand + Model + Colour',
    icon: Shirt,
    url: 'https://www.amazon.in/dp/B0C9J6P7DM',
  },
]

const CATEGORY_RULE_LABEL: Record<Category, string> = {
  smartphones: 'Brand + Model + RAM & Storage',
  televisions: 'Brand + Model + Screen Size',
  sneakers: 'Brand + Model + Colour',
  apparel: 'Brand + Model + Colour',
  unsupported: 'Unsupported',
}

function StatusCard({ result }: { result: PlatformResult }) {
  if (result.status === 'in_stock') {
    return (
      <div className="rounded-2xl border-2 border-emerald-500/40 bg-emerald-50/70 p-6 shadow-sm transition-all hover:shadow-md">
        <div className="flex items-start justify-between gap-4">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-full bg-emerald-600 text-white">
              <CheckCircle2 className="h-4 w-4" />
            </span>
            <div>
              <p className="text-xs font-semibold tracking-wider text-emerald-800 uppercase">
                {result.platform_name}
              </p>
              <span className="inline-flex items-center gap-1.5 text-sm font-bold text-emerald-900">
                ● In stock
              </span>
            </div>
          </div>
          {result.price && (
            <span className="rounded-full bg-emerald-100 px-3 py-1 text-sm font-bold text-emerald-900">
              {result.price}
            </span>
          )}
        </div>

        <div className="mt-4 flex gap-4">
          {result.image_url && (
            <img
              src={result.image_url}
              alt={result.matched_title || result.platform_name}
              className="h-20 w-20 shrink-0 rounded-xl border border-emerald-200 bg-white object-contain p-1.5"
            />
          )}
          <div className="min-w-0 flex-1">
            <h3 className="line-clamp-2 text-base font-semibold text-[#1f2937]">
              {result.matched_title}
            </h3>
            <p className="mt-1.5 text-sm text-emerald-900/80">{result.reason}</p>
          </div>
        </div>

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-emerald-200/70 pt-4">
          <span className="text-xs text-emerald-800/75">
            {result.candidates_checked} checked · {Math.round(result.confidence * 100)}% confidence
            {result.providers_used.length > 0 && ` · via ${result.providers_used.join(', ')}`}
          </span>
          {result.product_url && (
            <a
              href={result.product_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-700 px-4 py-2 text-sm font-semibold text-white transition hover:bg-emerald-800"
            >
              Buy on {result.platform_name}
              <ArrowUpRight className="h-4 w-4" />
            </a>
          )}
        </div>
        {result.also_listed && result.also_listed.length > 0 && (
          <p className="mt-3 text-xs text-[#4b5563]">
            Also listed at:{' '}
            {result.also_listed.map((url, i) => (
              <a key={url} href={url} target="_blank" rel="noopener noreferrer" className="underline break-all">
                {i > 0 ? ', ' : ''}listing {i + 2}
              </a>
            ))}
          </p>
        )}
        {result.warning && (
          <p className="mt-3 flex items-center gap-1.5 text-xs text-amber-800">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            {result.warning}
          </p>
        )}
      </div>
    )
  }

  if (result.status === 'out_of_stock') {
    return (
      <div className="rounded-2xl border-2 border-amber-500/45 bg-amber-50/75 p-6 shadow-sm">
        <div className="flex items-start justify-between gap-4">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-full bg-amber-500 text-white">
              <PackageX className="h-4 w-4" />
            </span>
            <div>
              <p className="text-xs font-semibold tracking-wider text-amber-900 uppercase">
                {result.platform_name}
              </p>
              <span className="inline-flex items-center gap-1.5 text-sm font-bold text-amber-900">
                ● Out of stock
              </span>
            </div>
          </div>
          {result.price && (
            <span className="rounded-full bg-amber-100 px-3 py-1 text-sm font-semibold text-amber-900">
              {result.price}
            </span>
          )}
        </div>

        <div className="mt-4 flex gap-4">
          {result.image_url && (
            <img
              src={result.image_url}
              alt={result.matched_title || result.platform_name}
              className="h-20 w-20 shrink-0 rounded-xl border border-amber-200 bg-white object-contain p-1.5 opacity-80 grayscale-[30%]"
            />
          )}
          <div className="min-w-0 flex-1">
            <h3 className="line-clamp-2 text-base font-semibold text-[#1f2937]">
              {result.matched_title}
            </h3>
            <p className="mt-1.5 text-sm text-amber-900/80">
              Same product found, but it cannot be bought right now. {result.reason}
            </p>
          </div>
        </div>

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-amber-200/70 pt-4">
          <span className="text-xs text-amber-900/75">
            {result.candidates_checked} checked · {Math.round(result.confidence * 100)}% confidence
            {result.providers_used.length > 0 && ` · via ${result.providers_used.join(', ')}`}
          </span>
          {result.product_url && (
            <a
              href={result.product_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 rounded-xl border border-amber-700/30 bg-white px-4 py-2 text-sm font-semibold text-amber-900 transition hover:bg-amber-100"
            >
              View on {result.platform_name}
              <ArrowUpRight className="h-4 w-4" />
            </a>
          )}
        </div>
        {result.also_listed && result.also_listed.length > 0 && (
          <p className="mt-3 text-xs text-amber-900/80">
            Also listed at:{' '}
            {result.also_listed.map((url, i) => (
              <a key={url} href={url} target="_blank" rel="noopener noreferrer" className="underline break-all">
                {i > 0 ? ', ' : ''}listing {i + 2}
              </a>
            ))}
          </p>
        )}
      </div>
    )
  }

  return (
    <div className="rounded-2xl border-2 border-dashed border-[#d9c7d1] bg-[#f7f1f4] p-6">
      <div className="flex items-center gap-2.5">
        <span className="inline-flex h-8 w-8 items-center justify-center rounded-full border border-[#bda2b1] bg-white text-[#6d455b]">
          <Circle className="h-4 w-4" />
        </span>
        <div>
          <p className="text-xs font-semibold tracking-wider text-[#6d455b] uppercase">
            {result.platform_name}
          </p>
          <span className="text-sm font-bold text-[#4a263a]">
            {result.status === 'unknown' ? "? Couldn't check" : '○ Not listed'}
          </span>
        </div>
      </div>

      <p className="mt-4 text-sm text-[#573447]">{result.reason}</p>
      {result.closest_rejected_note && (
        <p className="mt-2 rounded-lg bg-white/80 px-3 py-2 text-xs text-[#6d455b]">
          Closest rejected candidate: {result.closest_rejected_note}
        </p>
      )}
      <div className="mt-4 flex flex-wrap items-center justify-between gap-2 text-xs text-[#7c586c]">
        <span>{result.candidates_checked} candidates inspected</span>
        {result.providers_used.length > 0 && <span>via {result.providers_used.join(', ')}</span>}
      </div>
      {result.warning && (
        <p className="mt-3 flex items-center gap-1.5 rounded-lg bg-amber-100/80 px-3 py-2 text-xs text-amber-900">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
          {result.warning}
        </p>
      )}
    </div>
  )
}

export default function App() {
  const [url, setUrl] = useState('')
  const [bypassCache, setBypassCache] = useState(false)
  const [loading, setLoading] = useState(false)
  const [progressMsg, setProgressMsg] = useState<string | null>(null)
  const [liveSource, setLiveSource] = useState<CanonicalProduct | null>(null)
  const [response, setResponse] = useState<MatchResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [providers, setProviders] = useState<ProviderStatus | null>(null)
  const [showEli5, setShowEli5] = useState(false)

  useEffect(() => {
    fetch('/api/status')
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => data && setProviders(data))
      .catch(() => {})
  }, [])

  async function runMatch(targetUrl: string) {
    if (!targetUrl.trim()) return
    setLoading(true)
    setError(null)
    setResponse(null)
    setLiveSource(null)
    setProgressMsg('Connecting to matching pipeline...')

    try {
      const res = await fetch('/api/match/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: targetUrl.trim(), bypass_cache: bypassCache }),
      })

      if (!res.ok || !res.body) {
        throw new Error(`Request failed (${res.status})`)
      }

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''

      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const blocks = buffer.split('\n\n')
        buffer = blocks.pop() || ''

        for (const block of blocks) {
          const lines = block.split('\n')
          let evt = 'message'
          let dataStr = ''
          for (const line of lines) {
            if (line.startsWith('event:')) evt = line.slice(6).trim()
            if (line.startsWith('data:')) dataStr += line.slice(5).trim()
          }
          if (!dataStr) continue
          const payload = JSON.parse(dataStr)
          if (evt === 'progress') {
            setProgressMsg(payload.message)
          } else if (evt === 'source') {
            setLiveSource(payload)
          } else if (evt === 'result') {
            setResponse(payload)
            setLiveSource(payload.source)
            setProgressMsg(null)
          } else if (evt === 'error') {
            setError(payload.detail || 'Something went wrong.')
            setProgressMsg(null)
          }
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unexpected network error.')
      setProgressMsg(null)
    } finally {
      setLoading(false)
    }
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault()
    runMatch(url)
  }

  const displayedSource = response?.source || liveSource

  return (
    <div className="min-h-screen bg-[#faf7f5] text-[#2a1521]">
      <header className="border-b border-[#eadde4] bg-white/80 backdrop-blur">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-3 px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#5b2342] text-white">
              <Sparkles className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-lg font-bold tracking-tight text-[#2a1521]">SameProduct</h1>
              <p className="text-xs text-[#7c586c]">
                Amazon → Flipkart · Croma · Myntra Exact Matcher
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {providers && (
              <div className="hidden items-center gap-1.5 rounded-full border border-[#eadde4] bg-[#faf7f5] px-3 py-1 text-xs text-[#6d455b] sm:flex">
                <Cpu className="h-3.5 w-3.5" />
                <span>
                  {providers.gemini_configured || providers.openai_configured ? 'AI Ready' : 'Heuristic Mode'}
                </span>
                <span>·</span>
                <span>{providers.serper_configured ? 'Serper' : 'DDG Fallback'}</span>
                <span>·</span>
                <span>
                  {[
                    providers.firecrawl_configured && 'Firecrawl',
                    providers.scraperapi_configured && 'ScraperAPI',
                  ]
                    .filter(Boolean)
                    .join('+') || 'Direct HTTP'}
                </span>
              </div>
            )}
            <button
              type="button"
              onClick={() => setShowEli5(true)}
              className="inline-flex items-center gap-1.5 rounded-full border border-[#d9c7d1] bg-white px-3.5 py-1.5 text-xs font-semibold text-[#5b2342] transition hover:bg-[#f3e8ee]"
            >
              <HelpCircle className="h-3.5 w-3.5" />
              How it works (ELI5)
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-6 py-10">
        {/* Hero & Input Card */}
        <section className="rounded-3xl bg-[#5b2342] p-7 text-white shadow-lg sm:p-9">
          <p className="text-xs font-semibold tracking-widest text-[#e5b8cf] uppercase">
            Cross-Platform Product Finder
          </p>
          <h2 className="mt-2 text-2xl font-bold tracking-tight sm:text-3xl">
            Paste an Amazon link. Find the exact product elsewhere.
          </h2>
          <p className="mt-2 max-w-2xl text-sm text-[#f3dce8]">
            Matches brand &amp; model plus RAM/storage (smartphones), screen size (TVs), or colour
            (sneakers, T-shirts, polos &amp; jerseys), then checks live stock status.
          </p>

          <form onSubmit={handleSubmit} className="mt-6 flex flex-col gap-3 sm:flex-row">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute top-1/2 left-4 h-4 w-4 -translate-y-1/2 text-[#8c647a]" />
              <input
                type="url"
                required
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                placeholder="https://www.amazon.in/dp/B0..."
                className="w-full rounded-2xl border border-white/20 bg-white py-3.5 pr-4 pl-11 text-sm text-[#2a1521] placeholder-[#9c7b8d] shadow-inner focus:ring-2 focus:ring-[#e5b8cf] focus:outline-none"
              />
            </div>
            <button
              type="submit"
              disabled={loading}
              className="inline-flex items-center justify-center gap-2 rounded-2xl bg-[#f3e8ee] px-6 py-3.5 text-sm font-bold text-[#4a1c36] transition hover:bg-white disabled:cursor-not-allowed disabled:opacity-60"
            >
              {loading ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  Checking...
                </>
              ) : (
                'Find on Platforms'
              )}
            </button>
          </form>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 text-xs text-[#ead0de]">
            <label className="inline-flex cursor-pointer items-center gap-2">
              <input
                type="checkbox"
                checked={bypassCache}
                onChange={(e) => setBypassCache(e.target.checked)}
                className="rounded border-white/30 accent-[#e5b8cf]"
              />
              Bypass cache (force live scrape)
            </label>
            <span>Supported: Smartphones · TVs · Sneakers · T-shirts, polos &amp; jerseys</span>
          </div>
        </section>

        {/* Quick Sample Buttons */}
        <section className="mt-6">
          <p className="mb-2.5 text-xs font-semibold tracking-wider text-[#7c586c] uppercase">
            Quick test categories (paste your own Amazon link or click a sample ASIN)
          </p>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {SAMPLE_LINKS.map((s) => {
              const Icon = s.icon
              return (
                <button
                  key={s.label}
                  type="button"
                  onClick={() => {
                    setUrl(s.url)
                    runMatch(s.url)
                  }}
                  className="flex flex-col items-start rounded-2xl border border-[#eadde4] bg-white p-3.5 text-left transition hover:border-[#5b2342]/40 hover:bg-[#fdf9fb]"
                >
                  <div className="flex items-center gap-2 text-sm font-semibold text-[#5b2342]">
                    <Icon className="h-4 w-4" />
                    {s.label}
                  </div>
                  <span className="mt-1 text-[11px] text-[#7c586c]">{s.hint}</span>
                </button>
              )
            })}
          </div>
        </section>

        {/* Live Progress Banner */}
        {loading && progressMsg && (
          <div className="mt-6 flex items-center gap-3 rounded-2xl border border-[#d9c7d1] bg-[#f3e8ee] px-5 py-4 text-sm font-medium text-[#4a1c36]">
            <Loader2 className="h-4 w-4 shrink-0 animate-spin text-[#5b2342]" />
            <span>{progressMsg}</span>
          </div>
        )}

        {/* Error Banner */}
        {error && (
          <div className="mt-6 flex items-start gap-3 rounded-2xl border border-rose-300 bg-rose-50 px-5 py-4 text-sm text-rose-900">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
            <div>
              <p className="font-semibold">Unable to complete lookup</p>
              <p className="mt-0.5 text-rose-800">{error}</p>
            </div>
          </div>
        )}

        {/* Extracted Source Product */}
        {displayedSource && (
          <section className="mt-8 rounded-2xl border border-[#eadde4] bg-white p-6 shadow-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-semibold tracking-wider text-[#7c586c] uppercase">
                Amazon Source Product Detected
              </span>
              <div className="flex items-center gap-2 text-xs">
                <span className="rounded-full bg-[#f3e8ee] px-3 py-1 font-semibold text-[#5b2342] capitalize">
                  {displayedSource.category === 'apparel'
                    ? 'T-shirts, polos & jerseys'
                    : displayedSource.category}
                </span>
                <span className="rounded-full border border-[#eadde4] px-3 py-1 text-[#6d455b]">
                  Rule: {CATEGORY_RULE_LABEL[displayedSource.category]}
                </span>
              </div>
            </div>

            <div className="mt-4 flex flex-col gap-4 sm:flex-row sm:items-center">
              {displayedSource.image_url && (
                <img
                  src={displayedSource.image_url}
                  alt={displayedSource.title}
                  className="h-24 w-24 shrink-0 rounded-xl border border-[#eadde4] bg-white object-contain p-2"
                />
              )}
              <div className="min-w-0 flex-1">
                <h3 className="text-base font-bold text-[#2a1521]">{displayedSource.title}</h3>
                <div className="mt-2.5 flex flex-wrap gap-2 text-xs">
                  <span className="rounded-lg bg-[#faf7f5] px-2.5 py-1 font-medium text-[#4a263a]">
                    Brand: <strong>{displayedSource.brand}</strong>
                  </span>
                  <span className="rounded-lg bg-[#faf7f5] px-2.5 py-1 font-medium text-[#4a263a]">
                    Model: <strong>{displayedSource.model_name}</strong>
                  </span>
                  {displayedSource.model_code && (
                    <span className="rounded-lg bg-[#faf7f5] px-2.5 py-1 font-medium text-[#4a263a]">
                      Code: <strong>{displayedSource.model_code}</strong>
                    </span>
                  )}
                  {displayedSource.ram_gb || displayedSource.storage_gb ? (
                    <span className="rounded-lg bg-[#f3e8ee] px-2.5 py-1 font-semibold text-[#5b2342]">
                      {[
                        displayedSource.ram_gb ? `${displayedSource.ram_gb} GB RAM` : null,
                        displayedSource.storage_gb ? `${displayedSource.storage_gb} GB Storage` : null,
                      ]
                        .filter(Boolean)
                        .join(' / ')}
                    </span>
                  ) : null}
                  {displayedSource.screen_size_inches && (
                    <span className="rounded-lg bg-[#f3e8ee] px-2.5 py-1 font-semibold text-[#5b2342]">
                      Screen: {displayedSource.screen_size_inches}"
                    </span>
                  )}
                  {displayedSource.colour && (
                    <span className="rounded-lg bg-[#f3e8ee] px-2.5 py-1 font-semibold text-[#5b2342]">
                      Colour: {displayedSource.colour}
                    </span>
                  )}
                </div>
              </div>
            </div>
          </section>
        )}

        {/* Platform Results */}
        {response && (
          <section className="mt-8">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-lg font-bold text-[#2a1521]">Results on Other Platforms</h2>
              <div className="flex items-center gap-3 text-xs text-[#7c586c]">
                {response.cached && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-[#f3e8ee] px-2.5 py-1 font-medium text-[#5b2342]">
                    <RefreshCw className="h-3 w-3" /> Cached
                  </span>
                )}
                <span>Completed in {(response.elapsed_ms / 1000).toFixed(2)}s</span>
              </div>
            </div>

            <div className="grid gap-5 md:grid-cols-2">
              {response.results.map((r) => (
                <StatusCard key={r.platform} result={r} />
              ))}
            </div>
          </section>
        )}
      </main>

      {/* ELI5 Modal */}
      {showEli5 && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-xs">
          <div className="max-h-[85vh] w-full max-w-xl overflow-y-auto rounded-3xl bg-white p-7 shadow-2xl">
            <div className="flex items-center justify-between">
              <h3 className="text-xl font-bold text-[#5b2342]">
                How Matching Works (Explained Like You&apos;re 5)
              </h3>
              <button
                type="button"
                onClick={() => setShowEli5(false)}
                className="rounded-full p-1.5 text-[#7c586c] hover:bg-[#f3e8ee]"
              >
                <X className="h-5 w-5" />
              </button>
            </div>
            <div className="mt-4 space-y-4 text-sm leading-relaxed text-[#3b2030]">
              <p>
                <strong>1. Read the toy&apos;s nametag:</strong> You hand us a toy from Amazon. First,
                we read its label carefully so we know <em>who made it</em> (the Brand),{' '}
                <em>its exact name</em> (the Model), and its <em>special rule</em> (memory size for
                phones, TV width in inches, or colour for shoes &amp; shirts).
              </p>
              <p>
                <strong>2. Walk to the right two stores:</strong> Phones and TVs live in{' '}
                <em>Flipkart &amp; Croma</em>. Shoes and shirts live in{' '}
                <em>Flipkart &amp; Myntra</em>.
              </p>
              <p>
                <strong>3. Don&apos;t get tricked by lookalikes!</strong> If you showed us a{' '}
                <em>blue</em> sneaker or a <em>128GB</em> phone, a <em>red</em> sneaker or{' '}
                <em>256GB</em> phone doesn&apos;t count—even if it looks almost the same. We check
                both the numbers and the pictures to be sure.
              </p>
              <p>
                <strong>4. Peek at the shelf tag:</strong>
              </p>
              <ul className="list-disc space-y-1 pl-5">
                <li>
                  <strong className="text-emerald-700">In stock:</strong> We found the exact twin and
                  there&apos;s a &ldquo;Buy&rdquo; button!
                </li>
                <li>
                  <strong className="text-amber-700">Out of stock:</strong> We found the exact twin,
                  but the shelf is empty right now.
                </li>
                <li>
                  <strong className="text-[#5b2342]">Not listed:</strong> That store doesn&apos;t
                  sell this exact item at all.
                </li>
                <li>
                  <strong className="text-[#5b2342]">Couldn&apos;t check:</strong> The store blocked
                  us from looking, so we won&apos;t guess. Try again in a minute.
                </li>
              </ul>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
