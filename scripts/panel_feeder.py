#!/usr/bin/env python3
"""
新闻面板数据采集脚本 — 每30分钟通过 cron 运行
确保面板的「新闻动量」和「鲸鱼警报」始终有数据
"""
import sys, os, re, asyncio, time, json
from datetime import datetime
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
os.chdir(os.path.join(os.path.dirname(os.path.dirname(__file__))))

from dotenv import load_dotenv
load_dotenv()

from src.data_store import store as db

COMMON_COINS = {
    'BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'ADA', 'DOGE', 'AVAX', 'DOT', 'LINK',
    'MATIC', 'UNI', 'SHIB', 'ATOM', 'ETC', 'NEAR', 'FIL', 'APT',
    'LTC', 'ARB', 'OP', 'SUI', 'PEPE', 'INJ', 'TIA', 'SEI', 'WIF', 'BONK',
    'JUP', 'RUNE', 'FET', 'RNDR', 'GRT', 'AAVE', 'MKR', 'CRV',
    'IMX', 'SAND', 'MANA', 'AXS', 'GALA', 'ENJ', 'TRX', 'TON',
}


async def fetch_blockbeats_news():
    """拉取 BlockBeats 快讯并统计币种提及次数"""
    api_key = os.getenv("BLOCKBEATS_API_KEY", "")
    if not api_key:
        return {}
    
    import aiohttp
    url = "https://api-pro.theblockbeats.info/v1/newsflash?page=1&size=30&lang=cn"
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(url, headers={"api-key": api_key}, 
                              timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    return {}
                data = await resp.json()
                items = data.get("data", {}).get("data", [])
    except Exception:
        return {}
    
    # 统计币种提及次数
    mentions = defaultdict(int)
    for item in items:
        text = (item.get("title", "") + " " + item.get("content", ""))[:300]
        seen_in_article = set()
        for coin in COMMON_COINS:
            if re.search(r'\b' + coin + r'\b', text, re.IGNORECASE):
                seen_in_article.add(coin)
        # 也匹配 $SYMBOL 格式
        dollars = re.findall(r'\$([A-Za-z0-9]+)', text)
        for d in dollars:
            if d.upper() in COMMON_COINS:
                seen_in_article.add(d.upper())
        for coin in seen_in_article:
            mentions[coin] += 1
    
    return dict(mentions)


async def fetch_whale_data():
    """拉取鲸鱼异动数据"""
    from src.news.whale_alert import fetch_whale_alerts
    try:
        return await fetch_whale_alerts(limit=10)
    except Exception:
        return []


async def main():
    print(f"📡 面板数据采集 @ {datetime.now().strftime('%H:%M:%S')}")
    print("=" * 50)
    
    # === 新闻动量 ===
    mentions = await fetch_blockbeats_news()
    if mentions:
        # 按提及次数排序
        sorted_coins = sorted(mentions.items(), key=lambda x: x[1], reverse=True)
        top = sorted_coins[:5]
        
        # 写入 DB（>=2次才算高优先级）
        for coin, count in top:
            if count >= 2:
                db.log("INFO", f"【新闻动量】{coin} 近期被提及{count}次 → 高优先级")
                print(f"  📰 {coin}: {count}次提及 ✅")
            else:
                print(f"  📰 {coin}: {count}次提及 (未达阈值)")
    else:
        print(f"  ⚠️ BlockBeats 数据获取失败")
    
    # === 鲸鱼警报 ===
    alerts = await fetch_whale_data()
    if alerts:
        for a in alerts[:5]:
            emoji = "🚨" if a["type"] == "liquidation" else ("📊" if a["type"] == "oi_surge" else "🐋")
            db.log("INFO", f"【鲸鱼】{emoji} {a['symbol']}: {a['detail']}")
            print(f"  {emoji} {a['symbol']}: {a['detail']}")
    else:
        print(f"  🐋 当前无显著鲸鱼异动")
    
    print(f"\n✅ 面板数据同步完成")


if __name__ == "__main__":
    asyncio.run(main())
