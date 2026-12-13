"""
dashboard_api.py — Realtime MT5 Dashboard (FastAPI)
pip install fastapi uvicorn

تشغيل:
  uvicorn dashboard_api:app --host 0.0.0.0 --port 8080

افتح: http://localhost:8080
"""

import time
import logging
log = logging.getLogger("dashboard")

try:
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, JSONResponse
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False
    log.warning("pip install fastapi uvicorn")

try:
    import MetaTrader5 as mt5
    HAS_MT5 = True
except ImportError:
    HAS_MT5 = False

# ── Lazy MT5 init ──────────────────────────────────────────────────────────
# بدون ده كانت كل القيم بترجع أصفار (الـ dashboard مكنش بيعمل initialize أبداً)
# ملاحظة: process واحد يشوف terminal واحد فقط — للعرض متعدد البوتات استخدم
#         mt5_dashboard.py (file-based, port 8051)
_mt5_ready = False
def _ensure_mt5() -> bool:
    global _mt5_ready
    if not HAS_MT5:
        return False
    if _mt5_ready and mt5.terminal_info() is not None:
        return True
    try:
        _mt5_ready = bool(mt5.initialize())
    except Exception as _ie:
        log.debug(f"mt5 init: {_ie}")
        _mt5_ready = False
    return _mt5_ready

HTML = """<!DOCTYPE html>
<html>
<head>
  <title>MYBOT Dashboard</title>
  <meta charset="utf-8">
  <style>
    body{background:#111;color:#0f0;font-family:Arial;padding:20px;margin:0}
    h1{color:#0f0;border-bottom:1px solid #333;padding-bottom:10px}
    .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:15px;margin:20px 0}
    .card{background:#1a1a1a;padding:20px;border-radius:10px;border:1px solid #333}
    .card label{color:#666;font-size:12px;display:block;margin-bottom:5px}
    .card .val{font-size:28px;font-weight:bold}
    .positive{color:#0f0}
    .negative{color:#f44}
    .neutral{color:#0af}
    table{width:100%;border-collapse:collapse;margin-top:15px}
    th{background:#222;padding:8px;text-align:left;color:#888;font-size:12px}
    td{padding:8px;border-bottom:1px solid #222;font-size:13px}
    .status{padding:3px 8px;border-radius:4px;font-size:11px}
    .alive{background:#0a3;color:#0f0}
    .dead{background:#500;color:#f44}
  </style>
</head>
<body>
  <h1>🤖 MYBOT Realtime Dashboard</h1>
  <div class="grid">
    <div class="card"><label>Balance</label><div class="val neutral" id="balance">--</div></div>
    <div class="card"><label>Equity</label><div class="val neutral" id="equity">--</div></div>
    <div class="card"><label>Open Positions</label><div class="val" id="positions">--</div></div>
    <div class="card"><label>Daily P&L</label><div class="val" id="pnl">--</div></div>
    <div class="card"><label>MT5 Status</label><div class="val" id="mt5_status">--</div></div>
    <div class="card"><label>Last Update</label><div class="val neutral" id="last_update" style="font-size:14px">--</div></div>
  </div>
  <h2>Open Positions</h2>
  <table>
    <tr><th>Ticket</th><th>Symbol</th><th>Side</th><th>Entry</th><th>SL</th><th>TP</th><th>Profit</th></tr>
    <tbody id="pos_table"></tbody>
  </table>
  <script>
    async function update(){
      try{
        const r = await fetch('/api/stats')
        const d = await r.json()
        document.getElementById('balance').textContent = '$'+d.balance.toFixed(2)
        document.getElementById('equity').textContent  = '$'+d.equity.toFixed(2)
        document.getElementById('positions').textContent = d.positions
        const pnl = d.pnl.toFixed(2)
        const pe = document.getElementById('pnl')
        pe.textContent = (pnl>=0?'+':'')+pnl+'$'
        pe.className = 'val '+(pnl>=0?'positive':'negative')
        document.getElementById('mt5_status').innerHTML =
          '<span class="status '+(d.mt5?'alive':'dead')+'">'+(d.mt5?'ALIVE':'DEAD')+'</span>'
        document.getElementById('last_update').textContent = new Date().toLocaleTimeString()
        const tb = document.getElementById('pos_table')
        tb.innerHTML = (d.pos_list||[]).map(p=>`
          <tr>
            <td>${p.ticket}</td><td>${p.symbol}</td>
            <td style="color:${p.side=='BUY'?'#0f0':'#f44'}">${p.side}</td>
            <td>${p.entry}</td><td>${p.sl||'--'}</td><td>${p.tp||'--'}</td>
            <td style="color:${p.profit>=0?'#0f0':'#f44'}">${p.profit>=0?'+':''}${p.profit.toFixed(2)}$</td>
          </tr>`).join('')
      }catch(e){console.error(e)}
    }
    update(); setInterval(update, 2000)
  </script>
</body>
</html>"""

if HAS_FASTAPI:
    app = FastAPI(title="MYBOT Dashboard")

    @app.get("/", response_class=HTMLResponse)
    async def home():
        return HTMLResponse(HTML)

    @app.get("/api/stats")
    async def stats():
        if not _ensure_mt5():
            return JSONResponse({"error": "MT5 not available / not initialized"})
        try:
            positions = mt5.positions_get() or []
            account   = mt5.account_info()
            terminal  = mt5.terminal_info()
            from datetime import datetime as _dt
            now = _dt.now()
            deals = mt5.history_deals_get(
                _dt(now.year, now.month, now.day), now) or []
            closed_pnl = sum(d.profit for d in deals if d.entry == 1)
            float_pnl  = sum(p.profit for p in positions)
            return {
                "balance":   account.balance if account else 0,
                "equity":    account.equity  if account else 0,
                "positions": len(positions),
                "pnl":       round(closed_pnl + float_pnl, 2),
                "mt5":       terminal is not None,
                "pos_list": [{
                    "ticket": p.ticket,
                    "symbol": p.symbol,
                    "side":   "BUY" if p.type == 0 else "SELL",
                    "entry":  p.price_open,
                    "sl":     p.sl  or None,
                    "tp":     p.tp  or None,
                    "profit": round(p.profit, 2),
                } for p in positions],
            }
        except Exception as e:
            log.exception(f"stats error: {e}")
            return JSONResponse({"error": str(e)}, status_code=500)

    @app.get("/health")
    async def health():
        if not _ensure_mt5(): return {"status": "no_mt5"}
        terminal = mt5.terminal_info()
        return {"status": "alive" if terminal else "dead",
                "ts": time.time()}


if __name__ == "__main__":
    if HAS_FASTAPI:
        import uvicorn, os as _os
        try:
            from pathlib import Path as _P
            from dotenv import load_dotenv as _ld
            _ld(_P(__file__).parent / ".env")   # FIX 3/7: مسار صريح — مش CWD
        except ImportError:
            pass
        # FIX 3/7: كان hardcoded 127.0.0.1:8080 ومتجاهل الكونفيج —
        # دلوقتي بيقرا DASHBOARD_HOST/PORT من .env زي mt5_dashboard بالظبط
        uvicorn.run("dashboard_api:app",
                    host=_os.getenv("DASHBOARD_HOST", "127.0.0.1"),
                    port=int(_os.getenv("DASHBOARD_API_PORT", "8080")),
                    reload=False)
    else:
        print("pip install fastapi uvicorn")
