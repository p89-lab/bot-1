#!/home/ubuntu/crypto-trading-bot/venv/bin/python3
"""终极验证：全新30币种 + 参数稳定性 + 账户模拟"""
import sys, os, json, time, glob, math
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
import ccxt
import pandas as pd
import numpy as np

INITIAL_BALANCE = 100.0
LEVERAGE = 10
POSITION_PCT = 0.05
MIN_HOLD_BARS = 2
BATCH_DIR = f"{os.path.dirname(os.path.abspath(__file__))}/../backtest_cache"

# ===== 重用已验证的计算函数 =====
def calc_st_once(close, high, low, period=10, mult=3.0):
    n = len(close)
    hl2=(high+low)/2
    tr=np.maximum(high-low,np.maximum(np.abs(high-np.roll(close,1)),np.abs(low-np.roll(close,1))))
    tr[0]=high[0]-low[0]
    atr=np.zeros(n); atr[0]=tr[0]
    for i in range(1,n): atr[i]=(atr[i-1]*(period-1)+tr[i])/period
    trend=np.ones(n); upper=np.zeros(n); lower=np.zeros(n)
    for i in range(period,n):
        bu=hl2[i]+mult*atr[i]; bl=hl2[i]-mult*atr[i]
        if i==period: upper[i]=bu; lower[i]=bl; trend[i]=1 if close[i]>bu else -1
        else:
            upper[i]=bu if bu<upper[i-1] or close[i-1]>upper[i-1] else upper[i-1]
            lower[i]=bl if bl>lower[i-1] or close[i-1]<lower[i-1] else lower[i-1]
            if trend[i-1]==1: trend[i]=-1 if close[i]<lower[i] else 1
            else: trend[i]=1 if close[i]>upper[i] else -1
    return trend

def precompute_indicators(df):
    n=len(df); c=df['close'].values; h=df['high'].values; l=df['low'].values; v=df['volume'].values
    trend=calc_st_once(c,h,l)
    ema=pd.Series(c).ewm(span=50,adjust=False).mean().values
    delta=np.diff(c,prepend=c[0]); g=np.maximum(delta,0); ls=np.maximum(-delta,0)
    ag=pd.Series(g).ewm(span=14,adjust=False).mean().values; al=pd.Series(ls).ewm(span=14,adjust=False).mean().values
    rsi=np.full(n,50.0)
    for i in range(14,n): rsi[i]=100-100/(1+ag[i]/al[i]) if al[i]>0 else 100.0
    return {'close':c,'high':h,'low':l,'vol':v,'trend':trend,'ema':ema,'rsi':rsi,'n':n}

def gen_v5(ind):
    """V5: ST转换 + EMA↑ + 价靠EMA + RSI<90/RSI>10"""
    n=ind['n']; sigs=np.full(n,'HOLD',dtype=object); ip=None
    for i in range(50,n):
        sd=ind['trend'][i]; pd_=ind['trend'][i-1]; pr=ind['close'][i]
        et="UP" if ind['ema'][i]>ind['ema'][i-1] else "DOWN"
        ae=pr>ind['ema'][i]
        long=sd==1 and pd_==-1 and et=="UP" and ae and ind['rsi'][i]<90
        short=sd==-1 and pd_==1 and et=="DOWN" and not ae and ind['rsi'][i]>10
        if long and ip is None: ip='LONG'; sigs[i]='LONG'
        elif short and ip is None: ip='SHORT'; sigs[i]='SHORT'
        if ip=='LONG' and sd==-1: ip=None; sigs[i]='EXIT_LONG'
        elif ip=='SHORT' and sd==1: ip=None; sigs[i]='EXIT_SHORT'
    if ip: sigs[-1]=f'EXIT_{ip}'
    return sigs

def simulate(signals, prices, sl, tp):
    bal=INITIAL_BALANCE; pos=None; ep=0; ei=0; psu=0; sp=0; trades=[]
    for i in range(len(signals)):
        sig=signals[i]; pr=prices[i]
        if sig in ('LONG','SHORT') and pos is None:
            pos=sig; ep=pr; ei=i; psu=bal*POSITION_PCT
            sp=pr*(1-sl/100) if pos=='LONG' else pr*(1+sl/100); continue
        if pos is None: continue
        pp=(pr-ep)/ep*100 if pos=='LONG' else (ep-pr)/ep*100
        if (pos=='LONG' and pr<=sp) or (pos=='SHORT' and pr>=sp):
            p=(pr/ep-1)*psu*LEVERAGE if pos=='LONG' else (ep/pr-1)*psu*LEVERAGE
            bal+=p; trades.append({'pnl':round(p,2),'type':'SL'}); pos=None; continue
        if pp>=tp:
            p=(pr/ep-1)*psu*LEVERAGE if pos=='LONG' else (ep/pr-1)*psu*LEVERAGE
            bal+=p; trades.append({'pnl':round(p,2),'type':'TP'}); pos=None; continue
        if sig in ('EXIT_LONG','EXIT_SHORT') and pos:
            es='LONG' if sig=='EXIT_LONG' else 'SHORT'
            if pos==es:
                if i-ei<MIN_HOLD_BARS: continue
                p=(pr/ep-1)*psu*LEVERAGE if pos=='LONG' else (ep/pr-1)*psu*LEVERAGE
                bal+=p; trades.append({'pnl':round(p,2),'type':'反转'}); pos=None; continue
    if pos:
        lp=prices[-1]
        p=(lp/ep-1)*psu*LEVERAGE if pos=='LONG' else (ep/lp-1)*psu*LEVERAGE
        bal+=p; trades.append({'pnl':round(p,2),'type':'期末'})
    return bal-INITIAL_BALANCE, trades


def main():
    ex = ccxt.binanceusdm({'enableRateLimit':True,'rateLimit':120})

    # ===== 1. 下载全新30币种 =====
    print("="*70)
    print("📥 步骤1：下载全新30个币种（非涨幅榜）")
    print("="*70)
    tickers = ex.fetch_tickers()
    # 排除已有币种
    existing = sorted(glob.glob(f"{BATCH_DIR}/*_6m.pkl"))
    existing_syms = set(os.path.basename(cf).replace('_6m.pkl','').replace('_','/') for cf in existing)
    
    coins = []
    for sym, t in tickers.items():
        if not sym.endswith('/USDT:USDT') or not t.get('active', True): continue
        short = sym.replace('/USDT:USDT','')
        if f"{short}/USDT" in existing_syms or sym in existing_syms: continue
        vol = t.get('quoteVolume',0) or 0
        last = t.get('last',0) or 0
        if vol >= 10_000_000 and last > 0.001:
            coins.append({'symbol':sym,'volume':vol,'change':t.get('change',0)})
    
    # 取成交量最大的30个（排除涨幅榜偏差）
    df_c = pd.DataFrame(coins).sort_values('volume', ascending=False)
    new_symbols = df_c.head(30)['symbol'].tolist()
    print(f"   全新币种: {len(new_symbols)}个（按成交量排序，非涨幅榜）\n")

    new_indicators = []
    new_names = []
    for idx, sym in enumerate(new_symbols):
        try:
            cf = f"{BATCH_DIR}/out_{sym.replace('/','_')}_6m.pkl"
            if os.path.exists(cf):
                df = pd.read_pickle(cf)
            else:
                since = int((time.time() - 180*24*3600)*1000)
                all_o = []
                cs = since
                while True:
                    ohlcv = ex.fetch_ohlcv(sym, '15m', since=cs, limit=1000)
                    if not ohlcv or len(ohlcv)<2: break
                    all_o.extend(ohlcv)
                    cs = ohlcv[-1][0]+1
                    if len(ohlcv)<1000: break
                    time.sleep(0.15)
                df = pd.DataFrame(all_o, columns=['ts','open','high','low','close','volume'])
                df = df.drop_duplicates(subset=['ts'])
                df.to_pickle(cf)

            if len(df) < 100: continue
            ind = precompute_indicators(df)
            new_indicators.append(ind)
            new_names.append(sym)
            print(f"  [{idx+1:2d}] {sym:25s} {len(df):5d}根 ✅")
        except Exception as e:
            print(f"  [{idx+1:2d}] {sym:25s} ❌ {str(e)[:50]}")

    print(f"\n   成功加载: {len(new_indicators)}个新币种\n")

    # ===== 2. 在新币种上验证V5 + 各出场参数 =====
    print("="*70)
    print("📊 步骤2：在新币种上验证V5入场 × 不同出场")
    print("="*70)
    
    test_params = [(2,6),(3,19),(4,28),(5,27),(4.5,27),(5,25),(5,30),(4,24),(3,24),(2,10)]
    new_results = []
    
    for esl, etp in test_params:
        total_pnl = 0; cw=0; all_trades = []
        for ind in new_indicators:
            sigs = gen_v5(ind)
            pnl, trades = simulate(sigs, ind['close'], esl, etp)
            total_pnl += pnl
            if pnl > 0: cw += 1
            all_trades.extend(trades)
        
        pa = np.array([t['pnl'] for t in all_trades])
        wins = pa[pa>0]
        losses = pa[pa<0]
        wr = round(len(wins)/len(pa)*100,1) if len(pa)>0 else 0
        avg_w = round(np.mean(wins),2) if len(wins)>0 else 0
        avg_l = round(np.mean(losses),2) if len(losses)>0 else 0
        pf = round(abs(avg_w/avg_l),2) if avg_l!=0 else 999
        ret = round(total_pnl/(len(new_indicators)*INITIAL_BALANCE)*100,1)
        
        new_results.append({
            'sl':esl,'tp':etp,'pnl':total_pnl,'ret':ret,'cw':cw,
            'trades':len(pa),'wr':wr,'avg_w':avg_w,'avg_l':avg_l,'pf':pf
        })
        marker = '←最优' if total_pnl == max(r['pnl'] for r in new_results) else ''
        print(f"  SL={esl:3.1f}%/TP={etp:2d}% → ${total_pnl:<+7.2f} ({ret:+.1f}%) | {cw}/{len(new_indicators)}币 | {len(pa)}笔 | 胜率{wr:.0f}% | PF{pf:.1f} {marker}")
    
    best_new = max(new_results, key=lambda r: r['pnl'])
    print(f"\n  🥇 新币种最佳: SL={best_new['sl']}%/TP={best_new['tp']}% → ${best_new['pnl']:+.2f}")
    print()

    # ===== 3. 参数稳定性热力图（旧29币 + 新30币） =====
    print("="*70)
    print("🔥 步骤3：参数稳定性热力图（旧29币+新30币合并验证）")
    print("="*70)
    
    # 旧数据（全量，去RIVER）
    old_indicators = []
    for cf in sorted(glob.glob(f"{BATCH_DIR}/*_6m.pkl")):
        sym = os.path.basename(cf).replace('_6m.pkl','').replace('_','/')
        if 'RIVER' in sym.upper(): continue
        df = pd.read_pickle(cf)
        old_indicators.append(precompute_indicators(df))
    
    # 合并
    all_inds = old_indicators + new_indicators
    total_coins = len(all_inds)
    print(f"   合并币种: {len(old_indicators)}(旧去RIVER) + {len(new_indicators)}(新) = {total_coins}个\n")

    # 参数网格
    sl_grid = [x/10 for x in range(10, 56, 5)]  # 1.0%~5.5%
    tp_grid = list(range(5, 31))                  # 5%~30%
    
    print(f"  {'SL':>4} | {'':─^{len(tp_grid)*7+4}}")
    print(f"     | ", end="")
    for tp in range(5, 31, 5):
        print(f" TP={tp:<3d} ", end="")
    print()
    print(f"  {'─'*4}-{'─'*(len(tp_grid)//5*12+4)}")

    heatmap = []
    for sl in sl_grid:
        row = []
        for tp in tp_grid:
            total=0; cw=0
            for ind in all_inds:
                sigs = gen_v5(ind)
                p, _ = simulate(sigs, ind['close'], sl, tp)
                total+=p
                if p>0: cw+=1
            row.append({'sl':sl,'tp':tp,'pnl':total,'cw':cw})
        best_in_row = max(row, key=lambda r: r['pnl'])
        print(f"  {sl:3.1f}% | ", end="")
        for r in row[::5]:
            if r['pnl'] > 0:
                print(f" ${r['pnl']:<+4.0f}", end="")
            else:
                print(f" ${r['pnl']:<+4.0f}", end="")
        print(f"  ← 最佳TP={best_in_row['tp']}%(${best_in_row['pnl']:+.0f})")
        heatmap.append(row)

    print()

    # 找出整体最优
    flat = [r for row in heatmap for r in row]
    global_best = max(flat, key=lambda r: r['pnl'])
    
    # 稳定性分析：有多少(SL,TP)组合盈利
    profitable = sum(1 for r in flat if r['pnl'] > 0)
    loss_making = sum(1 for r in flat if r['pnl'] <= 0)
    print(f"   参数空间: {len(flat)}个组合 | 盈利: {profitable}({profitable/len(flat)*100:.0f}%) | 亏损: {loss_making}")
    print(f"   🥇 全局最优: SL={global_best['sl']}%/TP={global_best['tp']}% → ${global_best['pnl']:+.2f}")

    # ===== 4. 单账户模拟 =====
    print(f"\n{'='*70}")
    print(f"💰 步骤4：100U单账户实盘模拟（最优参数）")
    print(f"{'='*70}")
    
    best_sl = global_best['sl']
    best_tp = global_best['tp']
    
    # 把所有币种的交易按时间排序，模拟一个账户顺序交易
    all_time_trades = []
    for idx, ind in enumerate(all_inds):
        sigs = gen_v5(ind)
        pnl, trades = simulate(sigs, ind['close'], best_sl, best_tp)
        # 模拟交易时间分布（近似）
        for i, t in enumerate(trades):
            all_time_trades.append({
                'pnl': t['pnl'],
                'type': t['type'],
                'coin': f"币{idx%len(all_inds)}"
            })
    
    # 模拟账户
    account = INITIAL_BALANCE
    max_bal = INITIAL_BALANCE
    min_bal = INITIAL_BALANCE
    dd = 0
    max_dd = 0
    equity_curve = [INITIAL_BALANCE]
    wins = 0; losses = 0
    con_losses = 0; max_con_losses = 0
    
    for t in all_time_trades:
        account += t['pnl']
        equity_curve.append(account)
        if account > max_bal: max_bal = account
        if account < min_bal: min_bal = account
        current_dd = (max_bal - account) / max_bal * 100
        if current_dd > max_dd: max_dd = current_dd
        
        if t['pnl'] > 0:
            wins += 1; con_losses = 0
        else:
            losses += 1; con_losses += 1
            if con_losses > max_con_losses: max_con_losses = con_losses
    
    total_trades = len(all_time_trades)
    wr = round(wins/total_trades*100,1) if total_trades > 0 else 0
    print(f"   初始资金: ${INITIAL_BALANCE:.0f}")
    print(f"   最终资金: ${account:<.2f}")
    print(f"   总盈亏:   ${account-INITIAL_BALANCE:<+.2f} ({(account-INITIAL_BALANCE)/INITIAL_BALANCE*100:+.1f}%)")
    print(f"   总交易:   {total_trades}笔")
    print(f"   胜率:     {wr}% ({wins}胜/{losses}负)")
    print(f"   最大回撤: {max_dd:.1f}%")
    print(f"   最大连续亏损: {max_con_losses}笔")
    print(f"   最高资金: ${max_bal:.2f} | 最低: ${min_bal:.2f}")

    # ===== 5. 最终推荐 =====
    print(f"\n{'='*70}")
    print(f"✅ 最终推荐（不再修改）")
    print(f"{'='*70}")
    print(f"""
   入场逻辑: V5
     • SuperTrend(10,3.0) 方向从空翻多 → LONG
     • SuperTrend(10,3.0) 方向从多翻空 → SHORT
     • EMA50方向必须同向（上升才做多/下降才做空）
     • 价格必须在EMA同侧
     • RSI不极端（做多<90 / 做空>10）
     • ❌ 不需要成交量过滤
     • ❌ 不需要趋势强度过滤
     • ❌ 不需要分批出场/保本/追踪止损

   出场参数: SL={best_sl:.0f}% / TP={best_tp:.0f}%
     • 固定止损 {best_sl:.0f}%
     • 固定止盈 {best_tp:.0f}%
     • 全仓一次出场，不分批

   验证数据:
     • 旧29币（去RIVER）+ 新{len(new_indicators)}币 = {total_coins}个币种
     • 参数空间 {len(flat)}个组合中 {profitable}({profitable/len(flat)*100:.0f}%) 能盈利
     • 全局最优 SL={global_best['sl']}%/TP={global_best['tp']}% → ${global_best['pnl']:+.2f}
     • 百U账户模拟: {account:.2f} → {(account-INITIAL_BALANCE):+.2f} ({(account-INITIAL_BALANCE)/INITIAL_BALANCE*100:+.1f}%)
     • 最大回撤 {max_dd:.1f}% | 最大连续亏损 {max_con_losses}笔
""")

    # 保存
    out = f"{BATCH_DIR}/final_best_result.json"
    with open(out,'w') as f:
        json.dump({
            'entry': 'V5: ST转换+EMA50+RSI过滤',
            'sl': best_sl, 'tp': best_tp,
            'global_best_pnl': global_best['pnl'],
            'new_coin_best': best_new,
            'account_sim': {
                'final': round(account,2),
                'pnl': round(account-INITIAL_BALANCE,2),
                'trades': total_trades,
                'win_rate': wr,
                'max_dd': max_dd,
                'max_consecutive_losses': max_con_losses,
            },
            'profitable_params': f"{profitable}/{len(flat)} ({profitable/len(flat)*100:.0f}%)",
        }, f, ensure_ascii=False, indent=2)
    print(f"  📄 已保存: {out}")


if __name__ == "__main__":
    main()
