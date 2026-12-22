/* Pharaoh Exchange Dashboard front end. No framework; uPlot for charts. All dates are UTC days ("YYYY-MM-DD"). */
(function () {
  'use strict';
  const D = {};                 // loaded data files
  const charts = new Map();     // id -> {u, el, spec}
  const S = { range: 365, grain: 'd', markers: true };
  const Q = new URLSearchParams(location.search);
  const EAGER = Q.get('render') === 'all';   // test mode: draw every chart at once, no lazy loading
  const $ = (s, r = document) => r.querySelector(s);
  const DAY = 86400;

  // ------------------------------------------------------------------ formatting
  const cmp = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 2 });
  const int = new Intl.NumberFormat('en', { maximumFractionDigits: 0 });
  function num(v) {
    if (v == null || !isFinite(v)) return 'n/a';
    const a = Math.abs(v);
    if (a === 0) return '0';
    if (a < 1) return v.toPrecision(2);
    if (a < 1000) return (Math.round(v * 100) / 100).toString();
    return cmp.format(v);
  }
  function fmt(v, unit) {
    if (v == null || !isFinite(v)) return 'n/a';
    switch (unit) {
      case 'usd': return '$' + num(v);
      case 'price': return '$' + (v < 1 ? v.toPrecision(3) : v.toFixed(2));
      case 'phar': return num(v) + ' PHAR';
      case 'xphar': return num(v) + ' xPHAR';
      case 'pct': return v.toFixed(2) + '%';
      case 'bps': return v.toFixed(2) + ' bps';
      case 'ratio': return v.toFixed(4);
      case 'x': return v.toFixed(2) + 'x';
      case 'count': return Math.abs(v) < 1000 ? int.format(v) : cmp.format(v);
      default: return num(v);
    }
  }
  const tsOf = d => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10)) / 1000;
  const dOf = ts => new Date(ts * 1000).toISOString().slice(0, 10);
  const addDays = (d, n) => dOf(tsOf(d) + n * DAY);
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  // Fixed order, validated for colour vision deficiency; slot 9 is the neutral.
  const COLORS = ['--s1', '--s2', '--s3', '--s4', '--s5', '--s6', '--s7', '--s8', '--s9'];
  const fade = color => u => { const b = u.bbox; if (!b || !isFinite(b.top) || !isFinite(b.height) || b.height <= 0) return color + '20'; const g = u.ctx.createLinearGradient(0, b.top, 0, b.top + b.height); g.addColorStop(0, color + '40'); g.addColorStop(1, color + '00'); return g; };

  // ------------------------------------------------------------------ chart specs
  // agg: how a daily column becomes weekly. sum = flows; mean = daily distinct counts and rates; last = levels.
  const M = (def, src, notes) => ({ def, src, notes });
  const SRC = {
    llama: 'DefiLlama, api.llama.fi (Pharaoh V3, V3 Legacy, DLMM, CL and Legacy adapters)',
    dex: "V3, V3 Legacy and DLMM: Pharaoh's public indexer (gateway.kingdom.dev), with fees of the two big DLMM pools decoded from raw Swap logs (Routescan). CL (2023) and Legacy (2024): DefiLlama (api.llama.fi)",
    llamaAvax: 'DefiLlama, api.llama.fi/overview/dexs/Avalanche',
    ix: "Pharaoh's public indexer, gateway.kingdom.dev/avalanche/subgraph/v1/graphql",
    rpc: 'Avalanche C-Chain public RPC (archive), api.avax.network/ext/bc/C/rpc',
    rs: 'Routescan (Snowtrace) logs API',
    gt: 'GeckoTerminal daily pool candles',
    cg: 'CoinGecko',
  };
  const V = [['vol_v3', 'V3 (CL)'], ['vol_dlmm', 'DLMM'], ['vol_v3_legacy', 'V3 Legacy'], ['vol_cl_old', 'CL (2023)'], ['vol_legacy_old', 'Legacy (2024)']];
  const SPECS = {
    volume_by: { file: 'dex', title: 'Trading volume', unit: 'usd', type: 'stack', wide: true, split: 'By deployment',
      total: { k: 'volume', label: 'Total volume', agg: 'sum' },
      series: [{ k: 'vol_v3', label: 'V3 (CL)', agg: 'sum' }, { k: 'vol_dlmm', label: 'DLMM', agg: 'sum' }, { k: 'vol_v3_legacy', label: 'V3 Legacy', agg: 'sum' }, { k: 'vol_cl_old', label: 'CL (2023)', agg: 'sum' }, { k: 'vol_legacy_old', label: 'Legacy (2024)', agg: 'sum' }],
      m: M('Spot swap volume in USD per UTC day for each Pharaoh deployment on Avalanche. V3 (concentrated liquidity) and V3 Legacy (classic pools) launched 2025-10-08, DLMM (liquidity book) 2026-05-13. CL (2023) and Legacy (2024) are the earlier deployments.', SRC.dex,
        'Each swap counted once. Checked every run against GeckoTerminal candles for the three busiest V3 and two busiest DLMM pools over 7 days (tolerance 5%), and against DefiLlama over 30 days (5%). The indexer is used instead of DefiLlama for current deployments because DefiLlama has had single days far off (DLMM on 2026-11-27: 8.5M vs 13.1M; GeckoTerminal agreed with the indexer). Small test volume before the 2025-10-08 launch is not counted.') },
    volume_cum: { file: 'dex', title: 'Trading volume, all time', unit: 'usd', series: [{ k: 'volume_cum', label: 'Cumulative volume', agg: 'last' }],
      m: M('Running total of daily volume across all deployments since 2023-12-12.', SRC.dex, 'Sum of the daily series above; no separate all-time source.') },
    share: { file: 'dex', title: 'Share of Avalanche DEX volume', unit: 'pct', series: [{ k: 'share_pct', label: 'Pharaoh share', agg: 'mean', wk: A => ratio(A('volume_defillama', 'sum'), A('avax_dex', 'sum'), 100) }],
      m: M('Pharaoh volume as DefiLlama reports it, divided by the volume of every DEX DefiLlama tracks on Avalanche, same day.', SRC.llamaAvax, 'Both numbers come from DefiLlama, so they use the same method (the volume charts use the indexer, which can differ on single days). Aggregator routing is not volume; it shows up at the DEX that filled the trade. Weekly view divides weekly totals.') },
    turnover: { file: 'dex', title: 'Volume to TVL', unit: 'x', series: [{ k: 'turnover', label: 'Daily volume / TVL', agg: 'mean', wk: A => ratio(A('volume', 'sum'), A('tvl', 'mean'), 1 / 7) }],
      m: M('Daily volume divided by TVL at the end of the day: how many times the liquidity traded over in a day.', 'Volume: ' + SRC.dex + '. TVL: see the Total value locked chart', 'High values mean liquidity is used intensively (concentrated liquidity and stablecoin pools trade over many times a day). Weekly view is the weekly average daily volume divided by the weekly average TVL.') },

    tvl_by: { file: 'dex', title: 'Total value locked', unit: 'usd', type: 'stack', wide: true, split: 'By deployment',
      total: { k: 'tvl', label: 'Total TVL', agg: 'last' },
      series: [{ k: 'tvl_v3', label: 'V3 (CL)', agg: 'last' }, { k: 'tvl_dlmm', label: 'DLMM', agg: 'last' }, { k: 'tvl_v3_legacy', label: 'V3 Legacy', agg: 'last' }, { k: 'tvl_cl_old', label: 'CL (2023)', agg: 'last' }, { k: 'tvl_legacy_old', label: 'Legacy (2024)', agg: 'last' }],
      m: M('USD value of tokens held in Pharaoh pools at the end of each UTC day, from on-chain balances.', 'V3: sum of all V3 pools in the Pharaoh indexer. Other deployments: ' + SRC.llama,
        'Moves with token prices as well as deposits. DefiLlama starts DLMM TVL on 2026-06-15; the month from the DLMM launch (2026-05-13) uses the Pharaoh indexer instead. V3 is summed pool by pool because both ready-made totals had errors: DefiLlama had no price for UTY on many days before 2026-09-18 (up to $8M too low), and the indexer total left out savUSD/avUSD from 2026-09-18 to 09-29. The EUROP/EURC pool uses the DefiLlama value where the indexer prices it at zero. Token balances read from the chain on sample days match the sum of pools within 1%. The Dune version showed only the earlier deployments.') },

    fees: { file: 'dex', title: 'Swap fees and the share paid to xPHAR voters', unit: 'usd', series: [{ k: 'fees', label: 'Swap fees', agg: 'sum' }, { k: 'holders_revenue', label: 'To xPHAR voters', agg: 'sum' }],
      m: M('Swap fees paid by traders per day, all deployments. "To xPHAR voters" is the part of the fees paid to xPHAR holders who voted for the pools (vote incentives not included).', SRC.dex,
        'On Pharaoh almost all swap fees go to voters rather than to liquidity providers, who are paid in emissions instead. A small part goes to the treasury. DLMM fees of the two big DLMM pools (about 99% of DLMM volume) are decoded from their raw Swap logs, each swap priced at its own execution price: the indexer overstated them by up to 16% on some days (2026-10-15, 2026-10-18), while its DLMM volume matches the logs exactly. DLMM voter fees are scaled by the same factor.') },
    fees_cum: { file: 'dex', title: 'Swap fees, all time', unit: 'usd', series: [{ k: 'fees_cum', label: 'Cumulative fees', agg: 'last' }],
      m: M('Running total of daily swap fees across all deployments.', SRC.dex, 'Sum of the daily series; vote incentives are not fees and are not included.') },
    fee_bps: { file: 'dex', title: 'Average fee rate', unit: 'bps', series: [{ k: 'fee_bps', label: 'Fees / volume', agg: 'mean', wk: A => ratio(A('fees', 'sum'), A('volume', 'sum'), 1e4) }],
      m: M('Fees divided by volume, in basis points (1 bps = 0.01%).', SRC.dex, 'A volume-weighted average across all pools: stablecoin pools charge far less than volatile pairs. Weekly view divides weekly totals.') },
    holders_share: { file: 'dex', title: 'Voter share of fees', unit: 'pct', series: [{ k: 'holders_share_pct', label: 'To voters / fees', agg: 'mean', wk: A => ratio(A('holders_revenue', 'sum'), A('fees', 'sum'), 100) }],
      m: M('Fees paid to xPHAR voters divided by swap fees.', SRC.dex, 'The rest goes to the protocol treasury (and, for the 2023 and 2024 deployments, to liquidity providers). Weekly view divides weekly totals.') },

    swaps_by: { file: 'trades', title: 'Trades per day', unit: 'count', type: 'stack', wide: true, split: 'By pool type',
      total: { k: 'swaps', label: 'Total trades', agg: 'sum' },
      series: [{ k: 'swaps_cl', label: 'V3 CL', agg: 'sum' }, { k: 'swaps_dlmm', label: 'DLMM', agg: 'sum' }, { k: 'swaps_legacy', label: 'V3 Legacy', agg: 'sum' }],
      m: M('Swap events in Pharaoh pools per UTC day, since the V3 launch (2025-10-08). One trade routed through three pools counts three swaps.', SRC.ix,
        'Every run, the swaps of the busiest V3 pool on the last day are counted from raw Swap logs (Routescan) and must match the indexer exactly. The earlier 2023/2024 deployments are not indexed and not included.') },
    traders: { file: 'trades', title: 'Unique traders per day', unit: 'count', series: [{ k: 'traders', label: 'Traders', agg: 'mean' }],
      m: M('Distinct transaction senders (tx.origin) that swapped in a V3 CL or V3 Legacy pool that day.', SRC.ix,
        'DLMM swaps are not included: the indexer does not store the transaction sender for them (about a fifth of volume). Bots and aggregator executors count as traders. Weekly view is the average of daily values, because summing would count the same address once per day.') },
    new_traders: { file: 'trades', title: 'New traders per day', unit: 'count', type: 'bar', series: [{ k: 'new_traders', label: 'New traders', agg: 'sum' }],
      m: M('Addresses that swapped in V3 CL or V3 Legacy for the first time since 2025-10-08.', SRC.ix, 'Same scope as unique traders. Each address is counted on its first day only, from a first-seen list kept in the repository.') },
    cum_traders: { file: 'trades', title: 'Traders, all time', unit: 'count', series: [{ k: 'cum_traders', label: 'Distinct traders', agg: 'last' }],
      m: M('Running count of distinct addresses that have swapped in V3 CL or V3 Legacy since 2025-10-08.', SRC.ix, 'Reconciled every run with the size of the first-seen list.') },
    avg_trade: { file: 'trades', title: 'Average swap size', unit: 'usd', series: [{ k: 'avg_trade_usd', label: 'Volume per swap', agg: 'mean', wk: A => ratio(A('volume_indexed', 'sum'), A('swaps', 'sum')) }],
      m: M('Indexer volume (V3 CL, V3 Legacy, DLMM) divided by the number of swaps.', SRC.ix, 'A mean: a few very large swaps pull it up. The trade size distribution from the Dune version is not shown, because the indexer stores swap sizes as text and cannot bucket them. Weekly view divides weekly totals.') },

    price: { file: 'token', title: 'PHAR price', unit: 'price', series: [{ k: 'price', label: 'PHAR-USD close', agg: 'last' }], log: true,
      m: M('Last PHAR price in USD of each UTC day, as the Pharaoh indexer derives it from trades in Pharaoh pools.', SRC.ix + '. Cross-checked every run against ' + SRC.cg + ' over 90 days (tolerance 5%).', 'Log scale. A thin market: large trades move the price.') },
    fdv: { file: 'token', title: 'PHAR fully diluted value', unit: 'usd', series: [{ k: 'fdv', label: 'Price x supply', agg: 'last' }],
      m: M('PHAR price times PHAR total supply at the end of the day.', 'Price from ' + SRC.ix + '; supply from ' + SRC.rpc, 'Total supply includes the PHAR held by the xPHAR contract as backing. Market cap sites use other circulating-supply definitions.') },
    supply: { file: 'token', title: 'PHAR minted, supply and burned', unit: 'phar', series: [{ k: 'minted_cum', label: 'Minted, all time', agg: 'last' }, { k: 'phar_supply', label: 'Supply now', agg: 'last' }, { k: 'burned_cum', label: 'Burned, all time', agg: 'last' }],
      m: M('Minted: PHAR created by the minter (Transfer from the zero address). Supply: PHAR totalSupply at the end of the day. Burned: minted minus supply.', SRC.rpc + '; mints from ' + SRC.rs,
        'Exact on-chain values. Daily burns are checked against burn Transfer logs every run. The cap is 1 billion PHAR.') },
    burned: { file: 'token', title: 'PHAR burned per day', unit: 'phar', type: 'bar', series: [{ k: 'burned', label: 'PHAR burned', agg: 'sum' }],
      m: M('PHAR minted that day minus the change in PHAR supply, which equals PHAR destroyed that day.', SRC.rpc, 'Almost all of it is the 50% penalty burned when PHAR is converted to xPHAR. Linear scale (the Dune version used log scale, which hid the size of the launch-week burns).') },
    convert: { file: 'token', title: 'PHAR converted to xPHAR, and xPHAR exited', unit: 'phar', series: [{ k: 'converted', label: 'PHAR converted', agg: 'sum' }, { k: 'exited', label: 'PHAR paid out on exit', agg: 'sum' }],
      m: M('Converted: PHAR sent to xPHAR (1 xPHAR minted per PHAR, half the PHAR burned). Exited: PHAR returned to holders who exit xPHAR instantly (half of the xPHAR burned).', SRC.ix,
        'Checked daily: the PHAR burned by the xPHAR contract equals half of the PHAR converted (tolerance 0.1%).') },
    xphar: { file: 'token', title: 'xPHAR supply and xPHAR in p33', unit: 'xphar', series: [{ k: 'xphar_supply', label: 'xPHAR supply', agg: 'last' }, { k: 'p33_assets', label: 'xPHAR held by p33', agg: 'last' }],
      m: M('xPHAR totalSupply and p33 totalAssets (the xPHAR the p33 vault holds) at the end of each UTC day.', SRC.rpc, 'xPHAR supply is checked against the Pharaoh indexer every run (tolerance 0.5%). Emissions are paid in xPHAR, so its supply can exceed PHAR supply.') },
    p33_ratio: { file: 'token', title: 'p33 exchange rate', unit: 'ratio', series: [{ k: 'p33_ratio', label: 'xPHAR per p33', agg: 'last' }],
      m: M('p33 totalAssets divided by totalSupply: how much xPHAR one p33 is worth. It rises when the vault compounds voting rewards.', SRC.rpc, 'Checked against the indexer ratio every run (tolerance 0.5%).') },
    p33_share: { file: 'token', title: 'Share of xPHAR in p33', unit: 'pct', series: [{ k: 'p33_share_pct', label: 'p33 / xPHAR supply', agg: 'last' }],
      m: M('xPHAR held by the p33 vault divided by total xPHAR supply.', SRC.rpc, 'The rest is held directly, mostly staked for voting.') },
  };

  // Single-line UTC tick labels.
  const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function xVal(u, splits, ai, space, incr) {
    return splits.map(ts => {
      const d = new Date(ts * 1000), m = d.getUTCMonth();
      if (incr < 28 * DAY) return `${MON[m]} ${d.getUTCDate()}`;
      if (incr >= 365 * DAY) return String(d.getUTCFullYear());
      return m === 0 ? String(d.getUTCFullYear()) : MON[m];
    });
  }

  function ratio(a, b, k = 1) { return a.map((v, i) => (v == null || !b[i]) ? null : v / b[i] * k); }

  // ------------------------------------------------------------------ data
  const cache = {};
  function load(name) {
    if (!cache[name]) cache[name] = fetch('data/' + name + '.json', { cache: 'no-cache' }).then(r => {
      if (!r.ok) throw new Error(name + ': HTTP ' + r.status);
      return r.json();
    }).then(j => (D[name] = j));
    return cache[name];
  }
  // Column access fails loudly with the missing name instead of a vague TypeError.
  function cols(spec) {
    const f = D[spec.file], c = spec.path ? f && f[spec.path] : f;
    if (!c || !c.dates) throw new Error(`${spec.file}.json has no ${spec.path || 'dates'} block`);
    return new Proxy(c, { get: (t, k) => {
      if (typeof k === 'string' && !(k in t)) throw new Error(`column '${k}' missing in ${spec.file}.json${spec.path ? ' / ' + spec.path : ''}`);
      return t[k];
    } });
  }

  // Weekly: ISO weeks (Mon-Sun), complete weeks only.
  function weekly(dates, col, how) {
    const out = new Map();
    for (let i = 0; i < dates.length; i++) {
      const d = dates[i], wd = (new Date(tsOf(d) * 1000).getUTCDay() + 6) % 7, wk = addDays(d, -wd);
      if (!out.has(wk)) out.set(wk, []);
      out.get(wk).push(col[i]);
    }
    const keys = [], vals = [];
    for (const [wk, v] of out) {
      if (v.length !== 7 || v.some(x => x == null)) { keys.push(wk); vals.push(null); continue; }
      keys.push(wk);
      vals.push(how === 'sum' ? v.reduce((a, b) => a + b, 0) : how === 'mean' ? v.reduce((a, b) => a + b, 0) / 7 : v[6]);
    }
    return { keys, vals };
  }
  window.__weekly = weekly; // exposed for tests

  // Charts with a breakdown open on the total; "split" stacks the parts and keeps the total as a line on top.
  const modes = {};
  const isSplit = id => !!(SPECS[id] && SPECS[id].total && modes[id] === 'split');
  function seriesOf(spec, id) {
    if (!spec.total) return spec.series;
    return isSplit(id) ? [...spec.series, { ...spec.total, overlay: true }] : [spec.total];
  }

  function frame(spec, id) {
    const c = cols(spec);
    let dates = c.dates;
    const end = spec.endKey && D[spec.file][spec.endKey];
    if (end) dates = dates.filter(d => d <= end);
    const n = dates.length;
    const ser = seriesOf(spec, id);
    let x, ys;
    if (S.grain === 'w') {
      const wk = weekly(dates, c[ser[0].k].slice(0, n), 'sum').keys;
      const A = (k, how) => weekly(dates, c[k].slice(0, n), how).vals;
      x = wk; ys = ser.map(s => s.wk ? s.wk(A) : A(s.k, s.agg));
      while (x.length && ys.every(y => y[x.length - 1] == null)) { x = x.slice(0, -1); ys = ys.map(y => y.slice(0, -1)); }
    } else {
      x = dates; ys = ser.map(s => c[s.k].slice(0, n));
    }
    if (S.range) {
      const last = dates[n - 1], cutoff = addDays(last, -(S.range - 1));
      const from = S.grain === 'w' ? addDays(cutoff, -6) : cutoff;
      const i0 = x.findIndex(d => d >= from);
      if (i0 > 0) { x = x.slice(i0); ys = ys.map(y => y.slice(i0)); }
    }
    let first = 0;
    while (first < x.length && ys.every(y => y[first] == null || y[first] === 0)) first++;
    x = x.slice(first); ys = ys.map(y => y.slice(first));
    return { x, ys, ser };
  }

  // ------------------------------------------------------------------ rendering
  function markersPlugin() {
    return {
      hooks: {
        draw: u => {
          if (!S.markers || !D.events) return;
          const ctx = u.ctx, { top, height, left, width } = u.bbox, dpr = devicePixelRatio || 1;
          ctx.save();
          ctx.strokeStyle = css('--muted'); ctx.fillStyle = css('--muted');
          ctx.setLineDash([4 * dpr, 4 * dpr]); ctx.lineWidth = dpr;
          ctx.font = `${11 * dpr}px system-ui,sans-serif`;
          let lastX = -1e9;
          for (const ev of D.events) {
            const px = u.valToPos(tsOf(ev.date), 'x', true);
            if (px < left || px > left + width) continue;
            ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + height); ctx.stroke();
            if (px - lastX > 70 * dpr) { ctx.fillText(ev.name.replace(' launch', ''), px + 3 * dpr, top + 12 * dpr); lastX = px; }
          }
          ctx.restore();
        },
      },
    };
  }

  function render(id) {
    const rec = charts.get(id); if (!rec) return;
    const { spec, plotEl } = rec;
    if (rec.u) { rec.u.destroy(); rec.u = null; }
    const f = frame(spec, id);
    plotEl.innerHTML = '';
    if (!f.x.length) { plotEl.innerHTML = '<p class="note">No data in this range.</p>'; return; }
    const xs = f.x.map(tsOf);
    const stacked = spec.type === 'stack' && (!spec.total || isSplit(id));
    let ys = f.ys;
    if (stacked) {
      const acc = new Array(xs.length).fill(0);
      ys = f.ys.map((y, si) => f.ser[si].overlay ? y : y.map((v, i) => (acc[i] += (v || 0))));
    }
    const raw = f.ys;
    const muted = css('--muted'), grid = css('--grid');
    const bar = uPlot.paths && uPlot.paths.bars ? uPlot.paths.bars({ size: [0.85, 24], gap: 1 }) : null;
    const series = [{ label: 'Date (UTC)', value: (u, v) => v == null ? '' : (S.grain === 'w' ? 'Week of ' : '') + dOf(v) }];
    f.ser.forEach((s, i) => {
      const color = css(s.overlay ? '--s9' : COLORS[i % COLORS.length]);
      const isBar = spec.type === 'bar' && bar;
      series.push({
        label: s.label, stroke: color, width: isBar ? 0 : (s.overlay ? 1.5 : 2),
        fill: s.overlay ? undefined : isBar ? color : (stacked ? color + '55' : (f.ser.length === 1 ? fade(color) : undefined)),
        paths: isBar ? bar : undefined, points: { show: false },
        value: (u, v, si, di) => di == null ? '' : fmt(raw[si - 1][di], spec.unit),
      });
    });
    const axisVal = (u, vals) => vals.map(v => v == null ? '' : fmt(v, spec.unit).replace(' PHAR', '').replace(' xPHAR', '').replace(' bps', ''));
    const axes = [
      { stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { stroke: grid }, size: 34, values: xVal },
      { stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { show: false }, size: 62, values: axisVal },
    ];
    const scales = { x: { time: true }, y: spec.log ? { distr: 3 } : { range: (u, mn, mx) => [Math.min(0, mn), mx * 1.05 || 1] } };
    const opts = {
      width: plotEl.clientWidth || 600, height: window.innerWidth < 560 ? 210 : 240,
      tzDate: ts => uPlot.tzDate(new Date(ts * 1000), 'Etc/UTC'),
      scales, axes, series,
      cursor: { drag: { x: false, y: false }, points: { size: 6 } },
      legend: { live: true },
      plugins: [markersPlugin()],
    };
    const data = [xs, ...ys];
    if (stacked) { // draw top layer first so lower layers stay visible
      // parts drawn top layer first; the total line (if any) last, on top of everything
      const order = ys.map((_, i) => i).filter(i => !f.ser[i].overlay).reverse().concat(ys.map((_, i) => i).filter(i => f.ser[i].overlay));
      opts.series = [series[0], ...order.map(i => series[i + 1])];
      const rawRev = order.map(i => raw[i]);
      opts.series.slice(1).forEach(s => { s.value = (u, v, si, di) => di == null ? '' : fmt(rawRev[si - 1][di], spec.unit); });
      data.splice(1, data.length - 1, ...order.map(i => ys[i]));
    }
    rec.u = new uPlot(opts, data, plotEl);
    const lastI = f.x.length - 1;
    rec.card.querySelector('.plot').setAttribute('aria-label',
      `${spec.title}. ${f.x[0]} to ${f.x[lastI]}. Latest: ` + f.ser.map((s, i) => `${s.label} ${fmt(raw[i][lastI], spec.unit)}`).join(', '));
    rec.card.querySelector('.unit').textContent = unitLabel(spec) + (S.grain === 'w' ? ' · weekly' : ' · daily');
    // headline number: the total where there is one, else the first series, at the last point shown
    const hi = Math.max(0, f.ser.findIndex(s => s.overlay || s === spec.total));
    const hv = raw[hi][lastI];
    rec.card.querySelector('.latest').innerHTML = hv == null ? '' :
      `<b>${fmt(hv, spec.unit)}</b><span>${f.ser[hi].label} · ${S.grain === 'w' ? 'week of ' : ''}${f.x[lastI]}</span>`;
  }

  function unitLabel(spec) {
    return { usd: 'USD', price: 'USD per PHAR', phar: 'PHAR', xphar: 'xPHAR', pct: 'percent', bps: 'basis points', ratio: 'xPHAR per p33', x: 'times per day', count: 'count' }[spec.unit] || '';
  }

  function csv(id) {
    const { spec } = charts.get(id), f = frame(spec, id);
    const head = ['date_utc', ...f.ser.map(s => s.label.replace(/,/g, ''))];
    const lines = [head.join(',')].concat(f.x.map((d, i) => [d, ...f.ys.map(y => y[i] == null ? '' : y[i])].join(',')));
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/csv' }));
    a.download = `pharaoh-${id}-${S.grain === 'w' ? 'weekly' : 'daily'}.csv`;
    a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function card(id) {
    const spec = SPECS[id];
    const el = document.createElement('article');
    el.className = 'card' + (spec.wide ? ' wide' : '');
    el.id = 'c-' + id;
    const toggle = spec.total ? `<div class="seg seg-sm" role="radiogroup" aria-label="${spec.title}: view"><button type="button" role="radio" data-m="total" aria-checked="true">Total</button><button type="button" role="radio" data-m="split" aria-checked="false">${spec.split}</button></div>` : '';
    el.innerHTML = `<div class="card-head"><div><h3>${spec.title}</h3><div class="unit">${unitLabel(spec)}</div></div>${toggle}</div><div class="latest"></div>
      <div class="plot" role="img" aria-label="${spec.title}"><div class="skel"></div></div>
      <div class="tools"><details><summary>Method</summary>
        <p><b>Definition.</b> ${spec.m.def}</p><p><b>Source.</b> ${spec.m.src}</p><p><b>Grain.</b> UTC day; weekly view uses complete ISO weeks.</p><p><b>Notes.</b> ${spec.m.notes}</p></details>
        <button class="csv" type="button">CSV</button></div>`;
    el.querySelector('.csv').addEventListener('click', () => csv(id));
    el.querySelectorAll('[data-m]').forEach(b => b.addEventListener('click', () => {
      modes[id] = b.dataset.m;
      el.querySelectorAll('[data-m]').forEach(x => x.setAttribute('aria-checked', String(x === b)));
      try { render(id); } catch (e) { fail(id, e); }
    }));
    charts.set(id, { spec, card: el, plotEl: el.querySelector('.plot') });
    return el;
  }

  // Draw a chart only when its card nears the viewport, one per idle slot, so first load stays responsive.
  const queue = [];
  let pumping = false;
  function pump() {
    if (!queue.length) { pumping = false; return; }
    pumping = true;
    const id = queue.shift();
    try { render(id); } catch (e) { fail(id, e); }
    if (window.requestIdleCallback) requestIdleCallback(pump, { timeout: 120 }); else setTimeout(pump, 16);
  }
  function fail(id, e) {
    console.error('chart ' + id + ':', e);
    const r = charts.get(id); if (!r) return;
    if (r.u) { try { r.u.destroy(); } catch (_) { /* ignore */ } r.u = null; }
    r.plotEl.innerHTML = '<p class="err chart-error">This chart could not be drawn. The other charts are not affected.</p>';
  }
  function enqueue(id) { if (!queue.includes(id)) queue.push(id); if (!pumping) pump(); }
  const cardIO = 'IntersectionObserver' in window ? new IntersectionObserver(es => es.forEach(e => {
    if (!e.isIntersecting) return;
    const id = e.target.id.slice(2);
    cardIO.unobserve(e.target);
    charts.get(id).seen = true;
    enqueue(id);
  }), { rootMargin: '200px 0px' }) : null;
  function lazyRender(id) { const r = charts.get(id); if (cardIO && !EAGER) cardIO.observe(r.card); else { r.seen = true; enqueue(id); } }
  function renderAll() { for (const [id, r] of charts) if (D[r.spec.file] && (r.seen || !cardIO || EAGER)) enqueue(id); }

  // ------------------------------------------------------------------ sections
  function initSection(sec) {
    const grid = sec.querySelector('.grid');
    if (grid) grid.dataset.charts.split(',').forEach(id => grid.appendChild(card(id)));
    let started = false;
    const go = () => {
      if (started) return; started = true;
      const files = (sec.dataset.files || '').split(',').filter(Boolean);
      Promise.all(files.concat(['events']).map(load)).then(() => {
        if (grid) grid.dataset.charts.split(',').forEach(lazyRender);
        extras(sec.id);
      }).catch(e => { sec.insertAdjacentHTML('beforeend', `<p class="err">Could not load data: ${e.message}</p>`); });
    };
    if ('IntersectionObserver' in window && !EAGER) {
      const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { go(); io.disconnect(); } }, { rootMargin: '400px 0px' });
      io.observe(sec);
    } else go();
    if (location.hash === '#' + sec.id) go();
  }

  const fact = (v, label) => `<div class="fact"><b>${v}</b><span>${label}</span></div>`;
  function table(caption, head, rows, note) {
    return `<div class="card"><table><caption>${caption}</caption><thead><tr>${head.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>${note ? `<p class="note">${note}</p>` : ''}</div>`;
  }
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const lastOf = (f, k) => { const c = D[f][k]; for (let i = c.length - 1; i >= 0; i--) if (c[i] != null) return c[i]; return null; };
  const short = a => a.slice(0, 6) + '...' + a.slice(-4);

  function extras(id) {
    if (id === 'token') {
      const t = D.token;
      $('#token-facts').innerHTML =
        fact(fmt(lastOf('token', 'phar_supply'), 'phar'), 'PHAR supply, end of last day') +
        fact(fmt(lastOf('token', 'burned_cum'), 'phar'), `PHAR burned, all time (${(lastOf('token', 'burned_cum') / lastOf('token', 'minted_cum') * 100).toFixed(1)}% of minted)`) +
        fact(fmt(lastOf('token', 'xphar_supply'), 'xphar'), 'xPHAR supply') +
        fact((lastOf('token', 'phar_backing') / lastOf('token', 'xphar_supply')).toFixed(4), 'PHAR held per xPHAR (exit pays 0.5)') +
        fact(fmt(lastOf('token', 'p33_ratio'), 'ratio'), 'xPHAR per p33') +
        fact(fmt(lastOf('token', 'p33_share_pct'), 'pct'), 'Share of xPHAR in p33') +
        `<p class="note" style="grid-column:1/-1">State read from the contracts at the first block of the next UTC day. PHAR ${short('0x13a466998ce03db73abc2d4df3bbd845ed1f28e7')}, xPHAR ${short('0xe8164ea89665dab7a553e667f81f30cfda736b9a')}, p33 ${short('0x26e9dbe75aed331e41272bece932ff1b48926ca9')}.</p>`;
    }
    if (id === 'pools') {
      const p = D.pools;
      $('#pools-table').innerHTML = table(`Largest pools by TVL, ${p.as_of}`, ['Pool', 'Type', 'Fee', 'TVL', 'Volume 30d', 'Fees 30d', 'Volume / TVL'],
        p.top.map(r => [esc(r.name) + ` <span class="addr">${short(r.pool)}</span>`, esc(r.type),
          r.fee_tier ? (r.fee_tier / 1e4).toFixed(r.fee_tier < 100 ? 3 : 2) + '%' : (r.bin_step ? 'bin ' + esc(r.bin_step) : ''),
          fmt(r.tvl, 'usd'), r.volume_30d == null ? 'n/a' : fmt(r.volume_30d, 'usd'), r.fees_30d == null ? 'n/a' : fmt(r.fees_30d, 'usd'), r.tvl && r.volume_30d != null ? (r.volume_30d / r.tvl).toFixed(1) + 'x' : 'n/a']),
        "Current deployments (V3 CL, V3 Legacy, DLMM). TVL now and 30-day volume and fees from the Pharaoh indexer's pool day data. EUROP/EURC is valued by DefiLlama and has no volume here, because the indexer has no price for it. Fee is the pool's base fee; DLMM fees vary with volatility.");
    }
  }

  // ------------------------------------------------------------------ KPIs and health
  function chg(p, label) {
    if (p == null) return `<span class="sub">${label}</span>`;
    const cls = p > 0 ? 'up' : p < 0 ? 'down' : '';
    return `<span class="sub"><span class="${cls}">${p > 0 ? '+' : ''}${p.toFixed(1)}%</span> ${label}</span>`;
  }
  function kpis() {
    const k = D.kpis, m = D.meta;
    const cards = [
      ['Trading volume, last 30 days', fmt(k.volume_30d.value, 'usd'), chg(k.volume_30d.change_pct, 'vs prior 30 days')],
      ['Share of Avalanche DEX volume', fmt(k.share_30d.value, 'pct'), chg(k.share_30d.change_pct, 'last 30 days vs prior 30')],
      ['Total value locked', fmt(k.tvl.value, 'usd'), chg(k.tvl.change_pct, 'vs 30 days ago')],
      ['Swap fees, last 30 days', fmt(k.fees_30d.value, 'usd'), chg(k.fees_30d.change_pct, `vs prior 30 days · ${k.fees_30d.holders_pct}% to voters`)],
      ['Trades per day', fmt(k.swaps_30d_avg.value, 'count'), chg(k.swaps_30d_avg.change_pct, '30-day average vs prior 30 days')],
      ['Traders per day', fmt(k.traders_30d_avg.value, 'count'), chg(k.traders_30d_avg.change_pct, `30-day average · ${int.format(k.traders_all_time.value)} all time`)],
      ['PHAR price', fmt(k.price.value, 'price'), chg(k.price.change_pct, `vs 30 days ago · FDV ${fmt(k.price.fdv, 'usd')}`)],
      ['PHAR burned, last 30 days', fmt(k.burned_30d.value, 'phar'), chg(k.burned_30d.change_pct, `vs prior 30 days · ${fmt(k.burned_all_time.value, 'count')} all time`)],
    ];
    $('#kpis').innerHTML = cards.map(([t, v, s]) => `<div class="kpi"><h2>${t}</h2><div class="v">${v}</div>${s}</div>`).join('');
    $('#through').textContent = m.last_complete_day;
  }
  function health(h) {
    const el = $('#health');
    if (!h) { el.textContent = 'Health unknown'; return; }
    if (h.status === 'ok') { el.className = 'pill ' + (h.warnings ? 'warn' : 'ok'); el.textContent = h.warnings ? `Checks passed, ${h.warnings} notes` : 'All checks passed'; }
    else { el.className = 'pill bad'; el.textContent = 'Last refresh failed, showing last good data'; }
    el.title = `Checked ${h.checked_at} UTC. Last success ${h.last_success || 'never'} UTC.`;
  }
  function checksTable(v) {
    const rows = v.checks.map(c => {
      const d = c.max_diff_pct != null ? c.max_diff_pct.toFixed(3) + '%' : c.diff_pct != null ? c.diff_pct.toFixed(3) + '%' : '';
      return [`<span class="st ${c.status}">${c.status.toUpperCase()}</span>`, esc(c.name), d, c.tolerance_pct != null ? c.tolerance_pct + '%' : ''];
    });
    $('#checks').innerHTML = `<div class="card chk">` + table(`Validation report for ${v.last_complete_day} (${v.summary.pass} passed, ${v.summary.warn} notes, ${v.summary.fail} failed)`,
      ['Status', 'Check', 'Largest difference', 'Tolerance'], rows,
      'FAIL blocks publishing. WARN is informational (a check that compares one provider with a source it reads from). Full details: data/validation.json.').replace('<div class="card">', '<div>') + '</div>';
  }

  // ------------------------------------------------------------------ controls
  function seg(id, key, parse) {
    const g = $('#' + id);
    const sync = () => g.querySelectorAll('button').forEach(b => b.setAttribute('aria-checked', String(parse(b.dataset.v) === S[key])));
    g.addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; S[key] = parse(b.dataset.v); sync(); save(); renderAll(); });
    g.addEventListener('keydown', e => {
      if (!['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
      const bs = [...g.querySelectorAll('button')], i = bs.indexOf(document.activeElement);
      const n = bs[(i + (e.key === 'ArrowRight' ? 1 : bs.length - 1)) % bs.length]; n.focus(); n.click();
    });
    sync();
  }
  function save() { try { localStorage.setItem('ph-view', JSON.stringify(S)); } catch (e) { /* private mode */ } }
  function restore() { try { Object.assign(S, JSON.parse(localStorage.getItem('ph-view') || '{}')); } catch (e) { /* ignore */ } }

  function theme() {
    const btn = $('#theme');
    const cur = () => document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
    const label = () => btn.setAttribute('aria-label', cur() === 'dark' ? 'Switch to light theme' : 'Switch to dark theme');
    btn.addEventListener('click', () => {
      const t = cur() === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = t;
      try { localStorage.setItem('theme', t); } catch (e) { /* ignore */ }
      label(); renderAll();
    });
    label();
  }

  function init() {
    restore();
    if (Q.has('grain')) S.grain = Q.get('grain') === 'w' ? 'w' : 'd';
    if (Q.has('range')) S.range = Number(Q.get('range')) || 0;
    seg('range', 'range', Number); seg('grain', 'grain', String);
    const mk = $('#markers'); mk.checked = S.markers; mk.addEventListener('change', () => { S.markers = mk.checked; save(); renderAll(); });
    theme();
    Promise.all([load('meta'), load('kpis')]).then(kpis).catch(e => { $('#kpis').innerHTML = `<p class="err">Could not load data: ${e.message}</p>`; });
    fetch('data/health.json', { cache: 'no-cache' }).then(r => r.ok ? r.json() : null).then(health).catch(() => health(null));
    document.querySelectorAll('section.sec[data-files]').forEach(initSection);
    const checks = () => load('validation').then(checksTable).catch(e => { $('#checks').innerHTML = `<p class="err">Could not load the validation report: ${e.message}</p>`; });
    if (EAGER || !('IntersectionObserver' in window)) checks();
    else {
      const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { checks(); io.disconnect(); } }, { rootMargin: '300px 0px' });
      io.observe($('#method'));
    }
    let rt; window.addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(() => { for (const r of charts.values()) if (r.u) r.u.setSize({ width: r.plotEl.clientWidth, height: window.innerWidth < 560 ? 210 : 240 }); }, 150); });
    const links = [...document.querySelectorAll('.nav a')];
    const so = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) links.forEach(a => a.toggleAttribute('aria-current', a.getAttribute('href') === '#' + e.target.id)); }), { rootMargin: '-40% 0px -55% 0px' });
    document.querySelectorAll('main section[id]').forEach(s => so.observe(s));
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
