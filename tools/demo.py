"""Serve a disposable dashboard with invented data, without importing the bot."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for name in ("mt5_dashboard.py", "dashboard.html", "icon.svg", "manifest.json"):
            (folder / name).write_bytes((ROOT / name).read_bytes())
        html = folder / "dashboard.html"
        banner = '<div style="background:#ffd166;color:#142134;text-align:center;padding:10px;font:bold 15px sans-serif">DEMO • Synthetic data only • No broker connection</div>'
        html.write_text(html.read_text(encoding="utf8").replace("<body>", "<body>" + banner), encoding="utf8")
        (folder / "sw.js").write_text("// No caching in preview")
        env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "PATH") if k in os.environ}
        subprocess.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", SERVER],
                       cwd=tmp, env=env, check=True)


SERVER = """
import runpy
from datetime import datetime
from pathlib import Path
from http.server import ThreadingHTTPServer

app = runpy.run_path("mt5_dashboard.py")
for i, bot in enumerate(app["BOTS"]):
    rows = []
    for j, value in enumerate((2.75, -3.25, 0.5)):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        pnl = value * (1 if i % 2 else -1)
        result = 'WIN' if pnl > 0 else 'LOSS'
        rows.append(f"{stamp},123 [INFO] CLOSED #{100+i*10+j} | BUY XAUUSD | Entry:4000.0 | PnL:{pnl:+.2f} | {result} | CH:Demo {i+1} [ID:-1001] | OpenTime:{stamp} | CloseTime:{stamp}")
    Path(bot["log"]).write_text(chr(10).join(rows) + chr(10), encoding="utf8")
with ThreadingHTTPServer(("127.0.0.1", 0), app["Handler"]) as http:
    print(f"http://127.0.0.1:{http.server_port}", flush=True)
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        pass
"""

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
