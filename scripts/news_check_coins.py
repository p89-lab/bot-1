#!/usr/bin/env python3
"""
新闻提及币种检查脚本
1. 获取BlockBeats新闻 → 提取币种
2. 检查每个币是否符合开单条件（成交量、波动率、趋势）
"""
import sys, os, json, re, asyncio, math
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
os.chdir(os.path.join(os.path.dirname(os.path.dirname(__file__))))

import aiohttp
import ccxt.async_support as ccxt
from dotenv import load_dotenv
load_dotenv()

COMMON_COINS = {
    'BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'ADA', 'DOGE', 'AVAX', 'DOT', 'LINK',
    'MATIC', 'UNI', 'SHIB', 'ATOM', 'ETC', 'XLM', 'ALGO', 'NEAR', 'FIL', 'APT',
    'LTC', 'ARB', 'OP', 'SUI', 'PEPE', 'INJ', 'TIA', 'SEI', 'WIF', 'BONK',
    'JUP', 'RUNE', 'FET', 'AGIX', 'RNDR', 'GRT', 'AAVE', 'MKR', 'CRV',
    'IMX', 'SAND', 'MANA', 'AXS', 'GALA', 'ENJ',
    'FTM', 'ICP', 'EGLD', 'KAS', 'CRO', 'VET', 'THETA', 'TRX', 'TON',
    'NOT', 'ENA', 'ZRO', 'BLAST', 'ZK', 'STRK',
    'WLD', 'TAO', 'PENDLE', 'PYTH', 'TNSR', 'ETHFI', 'ALT',
    'STX', 'ORDI', '1000SATS',
    'PEOPLE', 'BOME', 'MYRO', 'FLOKI', 'TURBO',
    'NEO', 'ONT', 'ZIL', 'PHB',
    'ACE', 'PORTAL', 'AEVO', 'MANTA', 'PIXEL', 'XAI',
    'BCH', 'BSV', 'ZEC', 'KAVA', 'ANKR', 'BAT',
    '1INCH', 'LDO', 'FXS', 'GMX', 'RDNT', 'MINA',
    'CFX', 'ACH', 'TLM', 'AR', 'HNT',
    'LISTA', 'IO', 'BB',
    'PENGU', 'VANA', 'MOVE', 'ME',
    'MORPHO', 'USUAL', 'VIRTUAL',
    'GRASS', 'EIGEN', 'LIT', 'DRIFT', 'UB', 'PUMP', 'GENIUS',
    'PHA', 'LAB', 'CL', 'BZ', 'RENDER', 'PENGU',
}

async def get_news():
    api_key = os.getenv("BLOCKBEATS_API_KEY", "")
    if not api_key:
        print("⚠️ 未配置BLOCKBEATS_API_KEY")
        return []
    url = "https://api-pro.theblockbeats.info/v1/newsflash?page=1&size=30&lang=cn"
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(url, headers={"api-key": api_key}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                data = await resp.json()
                items = data.get("data", {}).get("data", [])
                return [{"id": i["id"], "title": i.get("title",""), "content": i.get("content",""), "time": i.get("create_time","")} for i in items]
    except Exception as e:
        print(f"❌ BlockBeats请求失败: {e}")
        return []

async def check_coins(coins):
    """检查币种是否适合开单"""
    if not coins:
        return []
    
    ex = ccxt.binanceusdm({
        "apiKey": os.getenv("BINANCE_API_KEY"),
        "secret": os.getenv("BINANCE_SECRET_KEY"),
        "enableRateLimit": True,
        "options": {"defaultType": "future", "adjustForTimeDifference": True},
    })
    
    try:
        tickers = await ex.fetch_tickers()
    except:
        await ex.close()
        return []
    
    results = []
    for coin in sorted(coins):
        sym = f"{coin}/USDT:USDT"
        t = tickers.get(sym)
        if not t or not t.get('active', True):
            continue
        
        vol = t.get('quoteVolume', 0) or 0
        last = t.get('last', 0) or 0
        change = t.get('percentage', 0) or 0
        
        if vol < 5_000_000 or last < 0.0001:
            continue
        
        # ATR波动率检查
        try:
            ohlcv = await ex.fetch_ohlcv(sym, '4h', limit=20)
            if len(ohlcv) >= 14:
                closes = [x[4] for x in ohlcv]
                highs = [x[2] for x in ohlcv]
                lows = [x[3] for x in ohlcv]
                tr = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])) for i in range(1, len(closes))]
                atr = sum(tr) / len(tr)
                atr_pct = atr / closes[-1] * 100
            else:
                atr_pct = 999
        except:
            atr_pct = 999
        
        status = "✅" if (vol >= 5_000_000 and atr_pct <= 8) else "⏭️"
        reason = []
        if vol < 5_000_000: reason.append(f"成交量{vol/1e6:.1f}M<5M")
        if atr_pct > 8: reason.append(f"ATR{atr_pct:.1f}%>8%")
        
        results.append({
            "coin": coin,
            "price": last,
            "change_24h": change,
            "volume_m": round(vol / 1_000_000, 1),
            "atr_pct": round(atr_pct, 1),
            "status": status,
            "reason": "; ".join(reason) if reason else "符合条件",
        })
    
    await ex.close()
    return results

async def main():
    print("=" * 60)
    print("📡 新闻币种扫描")
    print("=" * 60)
    
    news = await get_news()
    if not news:
        print("❌ 未获取到新闻")
        return
    
    print(f"✅ 获取到 {len(news)} 条快讯\n")
    print("【最新快讯】")
    for n in news[:8]:
        print(f"  [{n['time'][:16]}] {n['title'][:90]}")
    
    # 提取币种
    mentioned = set()
    for n in news:
        text = (n['title'] + ' ' + n.get('content', ''))[:300]
        dollars = re.findall(r'\$([A-Za-z0-9]+)', text)
        for d in dollars:
            if d.upper() in COMMON_COINS:
                mentioned.add(d.upper())
        for coin in COMMON_COINS:
            if re.search(r'\b' + coin + r'\b', text, re.IGNORECASE):
                mentioned.add(coin)
    
    if not mentioned:
        print("\n⚠️ 新闻中未提及具体币种")
        return
    
    print(f"\n🔍 共提到 {len(mentioned)} 个币种: {', '.join(sorted(mentioned))}")
    
    # 检查开单条件
    print(f"\n{'='*60}")
    print("📊 开单条件检查")
    print(f"{'='*60}")
    
    results = await check_coins(mentioned)
    
    if not results:
        print("\n❌ 没有找到符合条件的币种")
        return
    
    print(f"\n{'币种':<8} {'价格':<12} {'24h涨跌':<10} {'成交量':<10} {'ATR':<8} {'结果'}")
    print("-" * 60)
    
    suitable = [r for r in results if r['status'] == '✅']
    not_suitable = [r for r in results if r['status'] == '⏭️']
    
    for r in suitable:
        print(f"{r['coin']:<8} ${r['price']:<10.4f} {r['change_24h']:>+7.1f}% {r['volume_m']:>5.1f}M {r['atr_pct']:>5.1f}% ✅")
    
    for r in not_suitable:
        print(f"{r['coin']:<8} ${r['price']:<10.4f} {r['change_24h']:>+7.1f}% {r['volume_m']:>5.1f}M {r['atr_pct']:>5.1f}% ⏭️ {r['reason'][:30]}")
    
    print(f"\n📊 汇总: {len(suitable)} 个符合条件 / {len(results)} 个可查")
    
    if suitable:
        print(f"\n💡 推荐关注: {', '.join([r['coin'] for r in suitable])}")
        
        # 检查趋势方向
        print(f"\n{'='*60}")
        print("📈 SuperTrend方向检查")
        print(f"{'='*60}")
        
        ex = ccxt.binanceusdm({
            "apiKey": os.getenv("BINANCE_API_KEY"),
            "secret": os.getenv("BINANCE_SECRET_KEY"),
            "enableRateLimit": True,
            "options": {"defaultType": "future", "adjustForTimeDifference": True},
        })
        
        for r in suitable:
            try:
                sym = f"{r['coin']}/USDT:USDT"
                ohlcv = await ex.fetch_ohlcv(sym, '15m', limit=100)
                if len(ohlcv) >= 50:
                    closes = [x[4] for x in ohlcv]
                    highs = [x[2] for x in ohlcv]
                    lows = [x[2] for x in ohlcv]
                    # 简单SuperTrend计算
                    period, multiplier = 10, 3.0
                    atr_list = []
                    for i in range(1, len(closes)):
                        tr = max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1]))
                        atr_list.append(tr)
                    atr = sum(atr_list[-period:]) / period if len(atr_list) >= period else 0
                    
                    hl2 = (highs[-1] + lows[-1]) / 2
                    upper = hl2 + multiplier * atr
                    lower = hl2 - multiplier * atr
                    
                    ema50 = sum(closes[-50:]) / 50
                    last_close = closes[-1]
                    
                    trend = "🟢多头" if last_close > ema50 and last_close > lower else ("🔴空头" if last_close < ema50 and last_close < upper else "⚪震荡")
                    r['trend'] = trend
                    print(f"  {r['coin']:<8} {trend}  EMA50=${ema50:.4f} 当前${last_close:.4f}")
                else:
                    print(f"  {r['coin']:<8} ⚪ 数据不足")
            except:
                print(f"  {r['coin']:<8} ⚪ 获取失败")
        
        await ex.close()

asyncio.run(main())
