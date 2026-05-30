"""
DB重同步脚本：
从交易所读取真实持仓，同步到DB（不修改交易所仓位）
在引擎关闭状态下运行
"""
import os
import sys
import ccxt
import sqlite3

# 读取API密钥
with open(os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env')) as f:
    env = f.read()
api_key = env.split('BINANCE_API_KEY=')[1].split('\n')[0].strip()
api_secret = env.split('BINANCE_SECRET_KEY=')[1].split('\n')[0].strip()

# 连接交易所
exchange = ccxt.binance({
    'apiKey': api_key,
    'secret': api_secret,
    'options': {'defaultType': 'future'},
    'enableRateLimit': False,
})

print("📡 读取交易所真实持仓...")
positions = exchange.fetch_positions()
ex_positions = []
for p in positions:
    size = float(p.get('contracts', 0) or 0)
    if size == 0:
        continue
    sym = p['symbol']
    side = 'LONG' if p.get('side', 'long') == 'long' else 'SHORT'
    entry = float(p.get('entryPrice', 0) or 0)
    qty = abs(size)
    mark = float(p.get('markPrice', 0) or 0)
    notional = qty * mark
    upnl = float(p.get('unrealizedPnl', 0) or 0)
    ex_positions.append((sym, side, entry, qty, mark, notional, upnl))
    print(f'  {sym:25s} | {side:5s} | qty={qty:>10.4f} | entry={entry:>8.4f} | mark={mark:>8.4f} | notional={notional:>8.2f} | upnl={upnl:>+.2f}')

print(f'\n交易所真实持仓: {len(ex_positions)}个')

# 连接DB
db_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'trading_data.db')
conn = sqlite3.connect(db_path)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

# 检查当前DB open记录
current_open = cur.execute(
    "SELECT id, symbol, side, entry_price, quantity, entry_time FROM trades WHERE status='open'"
).fetchall()
print(f'\nDB当前open记录: {len(current_open)}条')
for r in current_open:
    print(f'  {r["symbol"]:25s} | {r["side"]:5s} | qty={r["quantity"]:>10.4f} | entry={r["entry_price"]:>8.4f} | time={r["entry_time"]}')

# 检查是否有幽灵关闭记录（没有exit_time但状态是closed）
ghost_closed = cur.execute(
    "SELECT id, symbol, side, entry_price, quantity, entry_time FROM trades WHERE status='closed' AND exit_time IS NULL"
).fetchall()
if ghost_closed:
    print(f'\n⚠️ 发现幽灵closed记录（无exit_time）: {len(ghost_closed)}条')
    for r in ghost_closed:
        print(f'  {r["symbol"]:25s} | {r["side"]:5s} | qty={r["quantity"]:>10.4f} | entry={r["entry_price"]:>8.4f}')
    # 删除这些不完整记录
    cur.execute("DELETE FROM trades WHERE status='closed' AND exit_time IS NULL")
    print(f'  ✅ 已清理{len(ghost_closed)}条幽灵记录')

# 检查是否有被误关闭的仓位（reason含"启动同步"且pnl=0）
misclosed = cur.execute(
    "SELECT id, symbol, side, entry_price, quantity, entry_time FROM trades WHERE status='closed' AND (reason LIKE '%启动同步%' OR reason LIKE '%交易所已无仓位%') AND pnl=0 AND exit_price=0"
).fetchall()
print(f'\n检查误关闭记录: {len(misclosed)}条')
for r in misclosed:
    print(f'  {r["symbol"]:25s} | {r["side"]:5s} | qty={r["quantity"]:>10.4f} | entry={r["entry_price"]:>8.4f} | time={r["entry_time"]}')

# 主同步逻辑
print('\n===== 开始同步 =====')
synced = 0

for ex_sym, ex_side, ex_entry, ex_qty, ex_mark, ex_notional, ex_upnl in ex_positions:
    # 1. 检查是否有已存在的open记录（symbol+side匹配）
    existing_open = cur.execute(
        "SELECT id FROM trades WHERE symbol=? AND side=? AND status='open'",
        (ex_sym, ex_side)
    ).fetchone()
    
    if existing_open:
        print(f'  ✅ {ex_sym} {ex_side} 已在DB中为open，跳过')
        continue
    
    # 2. 检查是否有被误关闭的记录，如果有则重新open
    closed = cur.execute(
        "SELECT id, entry_price, quantity, entry_time FROM trades WHERE symbol=? AND side=? AND status='closed' ORDER BY entry_time DESC LIMIT 1",
        (ex_sym, ex_side)
    ).fetchone()
    
    if closed:
        print(f'  🔄 {ex_sym} {ex_side} 重新open（原closed记录 entry={closed["entry_price"]}, qty={closed["quantity"]}）')
        cur.execute(
            "UPDATE trades SET status='open', exit_time=NULL, exit_price=NULL, pnl=NULL, reason='重同步:恢复交易所持仓' WHERE id=?",
            (closed['id'],)
        )
        synced += 1
    else:
        # 3. 全新插入
        cur.execute(
            "INSERT INTO trades (symbol, side, entry_time, entry_price, quantity, status, reason, leverage) VALUES (?, ?, datetime('now','localtime'), ?, ?, 'open', '重同步:交易所继承', 10)",
            (ex_sym, ex_side, ex_entry, ex_qty)
        )
        print(f'  ➕ {ex_sym} {ex_side} 新增open记录')
        synced += 1

# 4. 清理DB中open但交易所不存在的仓位（如INJ被引擎新开但交易所无）
current_open_after = cur.execute(
    "SELECT id, symbol, side FROM trades WHERE status='open'"
).fetchall()
ex_set = {(s[0], s[1]) for s in ex_positions}
for r in current_open_after:
    if (r['symbol'], r['side']) not in ex_set:
        print(f'  🗑️ DB有open但交易所无: {r["symbol"]} {r["side"]} → 标记为closed')
        cur.execute(
            "UPDATE trades SET status='closed', exit_time=datetime('now','localtime'), exit_price=0, pnl=0, reason='重同步:交易所无此仓位' WHERE id=?",
            (r['id'],)
        )
        synced += 1

conn.commit()
conn.close()

print(f'\n✅ DB同步完成! 处理 {synced} 条记录')
print(f'   DB现在应有 {len([s for s in ex_positions if s])} 个open仓位')
