#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""正确版：1个$100账户，复利，共享资金，含SL/TP检查"""
import sys, os, json, glob
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import pandas as pd
import numpy as np
from datetime import datetime

INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
SL_PCT = 4.0
TP_PCT = 19.0
MIN_HOLD = 2
MAX_POS = 20
BATCH_DIR = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"


def prep_coin(df):
    """预计算指标，生成所有事件带价格轨迹"""
    c=df['close'].values; h=df['high'].values; l_=df['low'].values; v=df['volume'].values
    ts=df['ts'].values; n=len(c)

    # SuperTrend
    hl2=(h+l_)/2
    tr=np.maximum(h-l_,np.maximum(np.abs(h-np.roll(c,1)),np.abs(l_-np.roll(c,1))))
    tr[0]=h[0]-l_[0]; atr=np.zeros(n); atr[0]=tr[0]
    for i in range(1,n): atr[i]=(atr[i-1]*9+tr[i])/10
    trend=np.ones(n); up=np.zeros(n); lo=np.zeros(n)
    for i in range(10,n):
        bu=hl2[i]+3*atr[i]; bl=hl2[i]-3*atr[i]
        if i==10: up[i]=bu; lo[i]=bl; trend[i]=1 if c[i]>bu else -1
        else:
            up[i]=bu if bu<up[i-1] or c[i-1]>up[i-1] else up[i-1]
            lo[i]=bl if bl>lo[i-1] or c[i-1]<lo[i-1] else lo[i-1]
            if trend[i-1]==1: trend[i]=-1 if c[i]<lo[i] else 1
            else: trend[i]=1 if c[i]>up[i] else -1

    # EMA + RSI
    ema=pd.Series(c).ewm(span=50,adjust=False).mean().values
    d=np.diff(c,prepend=c[0]); g=np.maximum(d,0); ls=np.maximum(-d,0)
    ag=pd.Series(g).ewm(span=14,adjust=False).mean().values
    al_=pd.Series(ls).ewm(span=14,adjust=False).mean().values
    rsi=np.full(n,50.0)
    for i in range(14,n): rsi[i]=100-100/(1+ag[i]/al_[i]) if al_[i]>0 else 100.0

    # 生成信号并记录OHLC轨迹（为SL/TP检查准备）
    ip=None; ep=0; ei=0; events=[]
    for i in range(50,n):
        sd=trend[i]; prev=trend[i-1]; pr=c[i]; t=ts[i]
        et="UP" if ema[i]>ema[i-1] else "DOWN"; ae=pr>ema[i]
        long=sd==1 and prev==-1 and et=="UP" and ae and rsi[i]<90
        short=sd==-1 and prev==1 and et=="DOWN" and not ae and rsi[i]>10

        if long and ip is None:
            ip='LONG'; ep=pr; ei=i; events.append({'ts':t,'type':'OPEN','side':'LONG','price':pr,'idx':i})
        elif short and ip is None:
            ip='SHORT'; ep=pr; ei=i; events.append({'ts':t,'type':'OPEN','side':'SHORT','price':pr,'idx':i})

        if ip=='LONG' and sd==-1:
            events.append({'ts':t,'type':'EXIT','side':'LONG','price':pr,'idx':i,'reason':'反转'}); ip=None
        elif ip=='SHORT' and sd==1:
            events.append({'ts':t,'type':'EXIT','side':'SHORT','price':pr,'idx':i,'reason':'反转'}); ip=None

    if ip:
        events.append({'ts':ts[-1],'type':'EXIT','side':ip,'price':c[-1],'idx':n-1,'reason':'期末'})

    # 补充到每个EXIT之间的OHLC轨迹，用于SL/TP检查
    result = []
    i=0
    while i < len(events):
        if events[i]['type'] == 'OPEN':
            open_e = events[i]
            # 找对应的EXIT
            entry_idx = open_e['idx']
            exit_e = None
            for j in range(i+1, len(events)):
                if events[j]['type'] == 'EXIT':
                    exit_e = events[j]
                    i = j
                    break
            if exit_e:
                exit_idx = exit_e['idx']
                # 取这期间的OHLC数据
                seg_c = c[entry_idx:exit_idx+1]
                seg_h = h[entry_idx:exit_idx+1]
                seg_l = l_[entry_idx:exit_idx+1]
                seg_ts = ts[entry_idx:exit_idx+1]
                result.append({
                    'open': open_e, 'exit': exit_e,
                    'prices': seg_c, 'highs': seg_h, 'lows': seg_l,
                    'timestamps': seg_ts,
                })
        i += 1

    return result


def main():
    cache_files = sorted(glob.glob(f"{BATCH_DIR}/*_6m.pkl")) + sorted(glob.glob(f"{BATCH_DIR}/out_*_6m.pkl"))
    all_trades = []
    for cf in cache_files:
        sym = os.path.basename(cf).replace('_6m.pkl','').replace('out_','').replace('_','/')
        if 'RIVER' in sym.upper(): continue
        df = pd.read_pickle(cf)
        trades = prep_coin(df)
        for t in trades:
            t['symbol'] = sym
        all_trades.extend(trades)

    print(f"📦 加载 {len(all_trades)} 笔潜在交易\n")

    # ===== 按开仓时间排序 =====
    all_trades.sort(key=lambda t: t['open']['ts'])

    balance = INITIAL_BALANCE
    peak = INITIAL_BALANCE
    max_dd = 0
    open_positions = {}  # symbol -> {side, entry, qty, size_u, sl, tp}
    completed = []
    balance_points = [(all_trades[0]['open']['ts'] if all_trades else 0, balance)]

    print(f"开始模拟...\n")

    for trade in all_trades:
        sym = trade['symbol']
        o = trade['open']
        e = trade['exit']
        side = o['side']
        entry_price = o['price']
        exit_price = e['price']
        exit_reason = e.get('reason', '反转')

        # ===== 检查是否能开仓 =====
        if sym in open_positions:
            continue
        if len(open_positions) >= MAX_POS:
            continue

        # 开仓 = 当前余额的5%
        pos_size_u = balance * POSITION_PCT
        if pos_size_u <= 0.01:
            continue
        qty = pos_size_u / entry_price * LEVERAGE
        sl_price = entry_price * (1 - SL_PCT/100) if side == 'LONG' else entry_price * (1 + SL_PCT/100)
        tp_price = entry_price * (1 + TP_PCT/100) if side == 'LONG' else entry_price * (1 - TP_PCT/100)

        open_positions[sym] = {
            'side': side, 'entry': entry_price, 'qty': qty,
            'size_u': pos_size_u, 'sl': sl_price, 'tp': tp_price,
            'ts': o['ts'],
        }

        # ===== 检查SL/TP是否在持仓期间触发 =====
        # 遍历这段期间的OHLC
        actual_exit_price = exit_price
        actual_reason = exit_reason
        actual_exit_idx = len(trade['prices']) - 1  # default to end
        triggered = False

        for idx in range(len(trade['prices'])):
            high = trade['highs'][idx]
            low = trade['lows'][idx]

            if side == 'LONG':
                if low <= sl_price:
                    actual_exit_price = sl_price
                    actual_reason = '止损'
                    actual_exit_idx = idx
                    triggered = True
                    break
                if high >= tp_price:
                    actual_exit_price = tp_price
                    actual_reason = '止盈'
                    actual_exit_idx = idx
                    triggered = True
                    break
            else:  # SHORT
                if high >= sl_price:
                    actual_exit_price = sl_price
                    actual_reason = '止损'
                    actual_exit_idx = idx
                    triggered = True
                    break
                if low <= tp_price:
                    actual_exit_price = tp_price
                    actual_reason = '止盈'
                    actual_exit_idx = idx
                    triggered = True
                    break

        # ===== 平仓 =====
        # 算PnL
        pnl = (actual_exit_price/entry_price - 1) * pos_size_u * LEVERAGE if side == 'LONG' else (entry_price/actual_exit_price - 1) * pos_size_u * LEVERAGE
        balance += pnl
        if balance > peak:
            peak = balance
        dd = (peak - balance) / peak * 100
        if dd > max_dd: max_dd = dd

        hold_ts = trade['exit']['ts'] if not triggered else trade['timestamps'][min(actual_exit_idx, len(trade['timestamps'])-1)]
        hold_seconds = (hold_ts - o['ts']) / 1000 if hold_ts > o['ts'] else 0

        completed.append({
            'symbol': sym, 'side': side,
            'entry': entry_price, 'exit': actual_exit_price,
            'qty': qty, 'size_u': pos_size_u,
            'pnl': round(pnl,2), 'reason': actual_reason,
            'hold_min': round(hold_seconds/60, 1),
        })

        del open_positions[sym]

    # ===== 期末统计 =====
    total_pnl = balance - INITIAL_BALANCE
    pa = np.array([t['pnl'] for t in completed])
    wins = pa[pa > 0]; losses = pa[pa < 0]
    wr = round(len(wins)/len(pa)*100,1) if len(pa)>0 else 0
    avg_w = round(np.mean(wins),2) if len(wins)>0 else 0
    avg_l = round(np.mean(losses),2) if len(losses)>0 else 0
    pf = round(abs(avg_w/avg_l),2) if avg_l!=0 else 999

    con_l=0; max_cl=0
    for t in completed:
        if t['pnl']<0: con_l+=1; max_cl=max(max_cl,con_l)
        else: con_l=0

    # 出场分布
    reasons = {}
    for t in completed:
        reasons[t['reason']] = reasons.get(t['reason'],0)+1

    print(f"\n{'='*70}")
    print(f"💰 $100单账户模拟 (复利5%/笔, {SL_PCT:.0f}%止损/{TP_PCT:.0f}%止盈)")
    print(f"{'='*70}")
    print(f"  初始:  ${INITIAL_BALANCE:.2f}")
    print(f"  最终:  ${balance:.2f}")
    print(f"  盈亏:  ${total_pnl:<+7.2f} ({total_pnl/INITIAL_BALANCE*100:+.1f}%)")
    print(f"  交易:  {len(completed)}笔")
    print(f"  胜率:  {wr}% ({len(wins)}胜/{len(losses)}负)")
    print(f"  平均:  盈${avg_w:+.2f} / 亏${avg_l:.2f} | PF{pf:.1f}")
    print(f"  回撤:  {max_dd:.1f}% | 最大连亏{max_cl}笔")
    print(f"  出场:  {' | '.join(f'{r}:{c}' for r,c in sorted(reasons.items(),key=lambda x:-x[1]))}")

    # 分不同参数对比
    print(f"\n  {'─'*70}")
    print(f"  🔄 不同参数对比")
    print(f"  {'─'*70}")
    for sl, tp in [(2,6),(3,19),(4,19),(5,27),(4,24),(3,24)]:
        # 重新计算
        bal2 = INITIAL_BALANCE; pk2=INITIAL_BALANCE; dd2=0; tr2=[]; cl2=0; mcl2=0
        for trade in all_trades:
            sym2 = trade['symbol']
            if sym2 in [t.get('_sym') for t in tr2]: continue
            # 简化版：直接基于原始trade的OHLC算SL/TP
            o2 = trade['open']; e2 = trade['exit']
            side2 = o2['side']; ep2 = o2['price']
            sz2 = bal2 * POSITION_PCT
            if sz2 <= 0.01: continue
            sl2 = ep2*(1-sl/100) if side2=='LONG' else ep2*(1+sl/100)
            tp2 = ep2*(1+tp/100) if side2=='LONG' else ep2*(1-tp/100)
            ep2_=ep2
            exit_p2 = e2['price']
            reason2 = e2.get('reason','反转')
            for idx in range(len(trade['prices'])):
                h2=trade['highs'][idx]; l2=trade['lows'][idx]
                if side2=='LONG':
                    if l2<=sl2: exit_p2=sl2; reason2='止损'; break
                    if h2>=tp2: exit_p2=tp2; reason2='止盈'; break
                else:
                    if h2>=sl2: exit_p2=sl2; reason2='止损'; break
                    if l2<=tp2: exit_p2=tp2; reason2='止盈'; break
            pnl2 = (exit_p2/ep2_-1)*sz2*LEVERAGE if side2=='LONG' else (ep2_/exit_p2-1)*sz2*LEVERAGE
            bal2+=pnl2
            if bal2>pk2: pk2=bal2
            dd2_=(pk2-bal2)/pk2*100
            if dd2_>dd2: dd2=dd2_
            if pnl2<0: cl2+=1; mcl2=max(mcl2,cl2)
            else: cl2=0

        ret2 = (bal2/INITIAL_BALANCE-1)*100
        print(f"  SL={sl:3.0f}%/TP={tp:2d}% → ${bal2:<7.2f} ({ret2:+.1f}%) | DD{dd2:.0f}% | 连亏{mcl2}笔")

    print(f"\n  {'─'*70}")
    print(f"  ✅ 最终: V5入场+SL{SL_PCT:.0f}%/TP{TP_PCT:.0f}%")
    print(f"     $100→${balance:.2f} | {total_pnl/INITIAL_BALANCE*100:+.1f}% | 回撤{max_dd:.1f}%")
    print(f"  {'─'*70}")

    out = f"{BATCH_DIR}/real_account_done.json"
    with open(out,'w') as f:
        json.dump({'final':round(balance,2),'pnl':round(total_pnl,2),'return_pct':round(total_pnl/INITIAL_BALANCE*100,1),'trades':len(completed),'win_rate':wr,'max_dd':max_dd,'max_consecutive_loss':max_cl},f)
    print(f"\n  📄 已保存: {out}")


if __name__=="__main__":
    main()
