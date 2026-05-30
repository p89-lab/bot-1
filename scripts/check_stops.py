#!/usr/bin/env python3
"""检查自盯盘止损状态"""
import asyncio, os, sqlite3
from dotenv import load_dotenv
load_dotenv()
import ccxt.async_support as ccxt

async def main():
    ex = ccxt.binanceusdm({
        'apiKey': os.getenv('BINANCE_API_KEY'),
        'secret': os.getenv('BINANCE_SECRET_KEY'),
        'enableRateLimit': True,
        'options': {'defaultType': 'future', 'adjustForTimeDifference': True},
    })
    
    positions = await ex.fetch_positions()
    open_p = [p for p in positions if float(p.get('contracts',0) or 0) != 0]
    
    conn = sqlite3.connect('trading_data.db')
    conn.row_factory = sqlite3.Row
    
    print(f'{"币种":25s} {"方向":4s} {"当前价":>10s} {"入场价":>10s} {"止损价":>10s} {"盈亏%":>7s} {"距止损%":>9s} {"自盯盘":>5s}')
    print('-'*85)
    
    self_track = 0
    near_stop = 0
    
    for p in open_p:
        sym = p['symbol']
        side = 'LONG' if p.get('side','long') == 'long' else 'SHORT'
        entry = float(p.get('entryPrice',0) or 0)
        mark = float(p.get('markPrice',0) or 0)
        
        row = conn.execute(
            'SELECT stop_loss, reason FROM trades WHERE symbol=? AND side=? AND status="open" ORDER BY id DESC LIMIT 1',
            (sym, side)
        ).fetchone()
        
        sl = float(row['stop_loss']) if row and row['stop_loss'] else 0
        reason = row['reason'] if row else ''
        is_self = '自盯盘' in reason or '上限' in reason or '巡检' in reason
        
        if side == 'LONG':
            pnl_pct = (mark - entry) / entry * 100
            dist_to_sl = (mark - sl) / sl * 100 if sl > 0 else 0
        else:
            pnl_pct = (entry - mark) / entry * 100
            dist_to_sl = (sl - mark) / sl * 100 if sl > 0 else 0
        
        sl_s = f'${sl:.4f}' if sl > 0 else 'N/A'
        self_s = 'Y' if is_self else ('N' if sl > 0 else '-')
        
        if is_self: self_track += 1
        if sl > 0 and dist_to_sl < 5: near_stop += 1
        
        print(f'{sym:25s} {side:4s} ${mark:<8.4f} ${entry:<8.4f} {sl_s:>10s} {pnl_pct:+6.2f}% {dist_to_sl:+8.2f}% {self_s:>5s}')
    
    conn.close()
    await ex.close()
    print(f'\n持仓: {len(open_p)} | 自盯盘: {self_track}/{len(open_p)} | 距止损<5%: {near_stop}')

asyncio.run(main())
