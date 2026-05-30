"""
查询脚本：对比交易所持仓 vs DB持仓
1. 用 ccxt 读取 Binance 主网合约所有有持仓的币种
2. 从 trading_data.db 读取 status='open' 的持仓
"""
import sys, os, sqlite3

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from dotenv import load_dotenv
load_dotenv(os.path.join(ROOT, ".env"))

DB_PATH = os.path.join(ROOT, "trading_data.db")

# ===== 1. 交易所持仓 =====
print("=" * 80)
print("\U0001F534 一、币安主网交易所持仓 (Binance USDT-M Futures)")
print("=" * 80)

import ccxt

exchange = ccxt.binanceusdm({
    "apiKey": os.getenv("BINANCE_API_KEY"),
    "secret": os.getenv("BINANCE_SECRET_KEY"),
    "options": {
        "defaultType": "future",
        "adjustForTimeDifference": True,
    },
})

try:
    positions = exchange.fetch_positions()
except Exception as e:
    print("  \u274C 获取持仓失败:", e)
    positions = []

active_positions = [p for p in positions if float(p.get("contracts", 0) or 0) != 0]

if not active_positions:
    print("  (无持仓)")
else:
    print("  \U0001F4CA 共 %d 个持仓:\n" % len(active_positions))
    print("  %-14s %-8s %-14s %-16s %-16s %-16s %-10s %-16s" % (
        "交易对", "方向", "数量", "开仓价", "标记价", "未实现盈亏", "盈亏%", "强平价"))
    print("  " + "-"*14 + " " + "-"*8 + " " + "-"*14 + " " + "-"*16 + " " + "-"*16 + " " + "-"*16 + " " + "-"*10 + " " + "-"*16)
    total_upnl = 0
    for p in active_positions:
        size = float(p.get("contracts", 0) or 0)
        side = "LONG" if size > 0 else "SHORT"
        entry = float(p.get("entryPrice", 0) or 0)
        mark = float(p.get("markPrice", 0) or 0)
        upnl = float(p.get("unrealizedPnl", 0) or 0)
        pnl_pct = float(p.get("percentage", 0) or 0)
        liq = float(p.get("liquidationPrice", 0) or 0)
        total_upnl += upnl
        sym = p["symbol"].replace("/USDT:USDT", "/USDT")
        print("  %-14s %-8s %-14.6f %-16.8f %-16.8f %+16.2f %+10.2f%% %-16.8f" % (
            sym, side, abs(size), entry, mark, upnl, pnl_pct, liq))
    print("\n  \U0001F4B0 总未实现盈亏: %+.2f USDT" % total_upnl)

print()

try:
    bal = exchange.fetch_balance()
    usdt = bal.get("USDT", {})
    print("  \U0001F4B3 账户余额: Total=%.2f | Free=%.2f | Used=%.2f USDT" % (
        usdt.get("total", 0), usdt.get("free", 0), usdt.get("used", 0)))
except Exception as e:
    print("  \u274C 获取余额失败:", e)

# ===== 2. DB持仓 =====
print()
print("=" * 80)
print("\U0001F4E6 二、DB trading_data.db - Open持仓记录")
print("=" * 80)

if not os.path.exists(DB_PATH):
    print("  \u274C 数据库文件不存在:", DB_PATH)
else:
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        open_trades = conn.execute(
            "SELECT * FROM trades WHERE status=? ORDER BY entry_time DESC",
            ("open",)
        ).fetchall()
        conn.close()
    except Exception as e:
        print("  \u274C 读取DB失败:", e)
        open_trades = []

if not open_trades:
    print("  (无 open 持仓记录)")
else:
    print("  \U0001F4CA 共 %d 条 open 记录:\n" % len(open_trades))
    print("  %-6s %-14s %-8s %-22s %-16s %-14s %-6s %-14s %-14s %s" % (
        "ID", "交易对", "方向", "开仓时间", "开仓价", "数量", "杠杆", "止损", "止盈", "原因"))
    print("  " + "-"*6 + " " + "-"*14 + " " + "-"*8 + " " + "-"*22 + " " + "-"*16 + " " + "-"*14 + " " + "-"*6 + " " + "-"*14 + " " + "-"*14 + " " + "-"*20)
    for t in open_trades:
        sl = str(t["stop_loss"]) if t["stop_loss"] else "-"
        tp = str(t["take_profit"]) if t["take_profit"] else "-"
        reason = (t["reason"] or "")[:20]
        print("  %-6d %-14s %-8s %-22s %-16.8f %-14.6f %-6d %-14s %-14s %s" % (
            t["id"], t["symbol"], t["side"], t["entry_time"],
            t["entry_price"], t["quantity"], t["leverage"],
            sl, tp, reason))

print()

# ===== 3. 对比分析 =====
print("=" * 80)
print("\U0001F50D 三、对比分析")
print("=" * 80)

exch_symbols = set()
for p in active_positions:
    sym = p["symbol"].replace("/USDT:USDT", "/USDT")
    side = "LONG" if float(p.get("contracts", 0) or 0) > 0 else "SHORT"
    exch_symbols.add((sym, side))

db_symbols = set()
for t in open_trades:
    db_symbols.add((t["symbol"], t["side"]))

only_exch = exch_symbols - db_symbols
only_db = db_symbols - exch_symbols
both = exch_symbols & db_symbols

if both:
    print("  \u2705 一致: %d 个持仓两边一致" % len(both))
    for sym, side in sorted(both):
        print("     \u2713 %s %s" % (sym, side))

if only_exch:
    print("\n  \u26A0\uFE0F 交易所持有但DB缺失: %d 个" % len(only_exch))
    for sym, side in sorted(only_exch):
        print("     \u26A0\uFE0F  %s %s" % (sym, side))

if only_db:
    print("\n  \u26A0\uFE0F DB记录但交易所无持仓: %d 个" % len(only_db))
    for sym, side in sorted(only_db):
        print("     \u26A0\uFE0F  %s %s" % (sym, side))

if not only_exch and not only_db:
    print("  \u2705 完全一致，无差异")

print()
print("=" * 80)
