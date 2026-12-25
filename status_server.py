"""Lightweight stdlib HTTP server for 24/7 cloud health checks (/health) and mobile status dashboard (/)."""

from __future__ import annotations

import html
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable


def _render_dashboard(status: dict[str, Any]) -> bytes:
    paused = status.get("paused", False)
    badge = "PAUSED" if paused else "LIVE 24/7"
    badge_color = "#f59e0b" if paused else "#10b981"

    alerts_html = ""
    for a in status.get("recent_alerts", [])[:15]:
        color = "#ef4444" if a.get("direction") == "SELL" else "#10b981"
        alerts_html += (
            f"<tr>"
            f"<td><b>{html.escape(str(a.get('symbol', '')))}</b></td>"
            f"<td style='color:{color};font-weight:600'>{html.escape(str(a.get('direction', '')))}</td>"
            f"<td>{html.escape(str(a.get('probability', '')))}%</td>"
            f"<td>{html.escape(str(a.get('touch', '')))}</td>"
            f"<td>{html.escape(str(a.get('time', '')))}</td>"
            f"</tr>"
        )
    if not alerts_html:
        alerts_html = "<tr><td colspan='5' style='color:#94a3b8;text-align:center'>No 70%+ alerts triggered yet — scanning every 5m close.</td></tr>"

    crypto_list = ", ".join(status.get("crypto_pairs", [])) or "None"
    forex_list = ", ".join(status.get("forex_pairs", [])) or "None"

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Shahzeb S&amp;R Alert Bot</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background:#0b1120; color:#e2e8f0; margin:0; padding:16px; }}
  .wrap {{ max-width:760px; margin:0 auto; }}
  .card {{ background:#111827; border:1px solid #1e293b; border-radius:14px; padding:16px; margin-bottom:14px; }}
  .row {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; }}
  .badge {{ background:{badge_color}22; color:{badge_color}; border:1px solid {badge_color}66; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:700; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:10px; margin-top:12px; }}
  .stat {{ background:#0f172a; border:1px solid #1e293b; border-radius:10px; padding:10px; }}
  .stat .k {{ font-size:11px; color:#94a3b8; text-transform:uppercase; letter-spacing:0.04em; }}
  .stat .v {{ font-size:18px; font-weight:700; margin-top:4px; color:#f8fafc; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ text-align:left; padding:8px 6px; border-bottom:1px solid #1e293b; }}
  th {{ color:#94a3b8; font-weight:600; font-size:11px; text-transform:uppercase; }}
  .muted {{ color:#94a3b8; font-size:12px; line-height:1.5; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <div class="row">
      <div>
        <h2 style="margin:0;font-size:18px">PREMIUM LEVEL | SHAHZEB TRADES</h2>
        <div class="muted">5m Real-Time Crypto &amp; Forex High-Probability Telegram Scanner</div>
      </div>
      <span class="badge">{badge}</span>
    </div>
    <div class="grid">
      <div class="stat"><div class="k">Total Pairs</div><div class="v">{status.get('total_pairs', 0)}</div></div>
      <div class="stat"><div class="k">Min Score</div><div class="v">{status.get('min_probability', 70)}%</div></div>
      <div class="stat"><div class="k">Alerts Sent</div><div class="v">{status.get('total_alerts_sent', 0)}</div></div>
      <div class="stat"><div class="k">Last Scan (UTC)</div><div class="v" style="font-size:13px">{html.escape(str(status.get('last_scan_utc', 'Starting...')))}</div></div>
      <div class="stat"><div class="k">Scan Duration</div><div class="v" style="font-size:14px">{status.get('last_scan_seconds', 0):.1f}s</div></div>
      <div class="stat"><div class="k">Telegram</div><div class="v" style="font-size:14px">{'Connected' if status.get('telegram_configured') else 'Dry-Run'}</div></div>
    </div>
  </div>
  <div class="card">
    <h3 style="margin:0 0 10px 0;font-size:15px">Recent High-Probability Alerts</h3>
    <table>
      <thead><tr><th>Pair</th><th>Side</th><th>Score</th><th>Touch</th><th>Time (UTC)</th></tr></thead>
      <tbody>{alerts_html}</tbody>
    </table>
  </div>
  <div class="card">
    <h3 style="margin:0 0 6px 0;font-size:14px">Monitored Crypto (High Volume Binance)</h3>
    <div class="muted">{html.escape(crypto_list)}</div>
    <h3 style="margin:12px 0 6px 0;font-size:14px">Monitored Forex &amp; Metals (CME/COMEX Volume)</h3>
    <div class="muted">{html.escape(forex_list)}</div>
  </div>
</div>
</body>
</html>"""
    return page.encode("utf-8")


def start_status_server(port: int, get_status: Callable[[], dict[str, Any]]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            status = get_status()
            if path in ("/health", "/healthz", "/ping"):
                body = json.dumps(
                    {
                        "status": "ok",
                        "paused": status.get("paused", False),
                        "pairs": status.get("total_pairs", 0),
                        "last_scan_utc": status.get("last_scan_utc"),
                        "total_alerts_sent": status.get("total_alerts_sent", 0),
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            body = _render_dashboard(status)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Keep cloud logs clean

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    thread = threading.Thread(target=server.serve_forever, name="status-http", daemon=True)
    thread.start()
    return server
