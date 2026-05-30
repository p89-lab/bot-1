#!/usr/bin/env python3
import sqlite3
conn = sqlite3.connect("trading_data.db")
conn.row_factory = sqlite3.Row
rows = conn.execute("SELECT symbol, side, stop_loss, reason FROM trades WHERE status='open'").fetchall()
print("币种                        方向    止损价      自盯盘")
print("-"*48)
y = 0
for r in rows:
    sl = float(r["stop_loss"]) if r["stop_loss"] else 0
    has_tag = "[自盯盘]" in (r["reason"] or "")
    if has_tag: y += 1
    sl_s = f"${sl:.4f}" if sl > 0 else "N/A"
    tag = "Y" if has_tag else "-"
    print(f"{r['symbol']:25s} {r['side']:4s} {sl_s:>10s} {tag:>6s}")
conn.close()
print(f"\n自盯盘: {y}/{len(rows)}")
