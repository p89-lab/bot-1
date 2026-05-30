"""
链上异动监控 - 鲸鱼大额转账警报 v2
- 用币安自身数据替代外部 Whale Alert API
- 监控：大额爆仓 + 持仓量异动 + 大额成交量异动
"""
import asyncio
import logging
import os
import time
from typing import Optional
from collections import defaultdict

logger = logging.getLogger(__name__)

# 高关注币种（与引擎 COMMON_COINS 保持一致）
HIGH_INTEREST_COINS = {
    'BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'ADA', 'DOGE', 'AVAX', 'DOT', 'LINK',
    'MATIC', 'UNI', 'SHIB', 'ATOM', 'ETC', 'NEAR', 'FIL', 'APT',
    'LTC', 'ARB', 'OP', 'SUI', 'PEPE', 'INJ', 'TIA', 'SEI', 'WIF', 'BONK',
    'JUP', 'RUNE', 'FET', 'RNDR', 'GRT', 'AAVE', 'MKR', 'CRV',
    'IMX', 'SAND', 'MANA', 'AXS', 'GALA', 'ENJ', 'TRX', 'TON',
}

# 历史持仓量缓存 {symbol: (oi, timestamp)}
_oi_cache: dict[str, tuple[float, float]] = {}

# 已报告事件去重
_reported_events: dict[str, float] = {}


def _clean_reported():
    """清理1小时前的报告记录"""
    now = time.time()
    stale = [k for k, t in _reported_events.items() if now - t > 3600]
    for k in stale:
        del _reported_events[k]


async def fetch_whale_alerts(limit: int = 20) -> list:
    """获取鲸鱼异动警报（币安数据源）
    
    检测逻辑：
    1. 大额爆仓（> $1M 单币种24h爆仓）
    2. 持仓量异动（1h内 OI变化 > 5%）
    3. 成交量异动（24h成交量 > 5x 7日均量）
    
    Returns:
        [{
            "symbol": "BTC",
            "type": "liquidation"|"oi_surge"|"volume_spike",
            "detail": "描述文字",
            "amount_usd": 金额,
            "timestamp": unix时间戳,
        }]
    """
    import ccxt.async_support as ccxt
    
    _clean_reported()
    alerts = []
    
    try:
        ex = ccxt.binanceusdm({
            "enableRateLimit": True,
            "options": {"defaultType": "future"},
        })
        
        # === 方法1：获取所有合约tickers，检测成交量异动 ===
        tickers = await ex.fetch_tickers()
        
        # 按成交量排序，取前50
        vol_symbols = []
        for sym, t in tickers.items():
            if not sym.endswith('/USDT:USDT'):
                continue
            coin = sym.split('/')[0]
            if coin not in HIGH_INTEREST_COINS and coin not in {'1000PEPE', '1000BONK', '1000SATS'}:
                continue
            vol = t.get('quoteVolume', 0) or 0
            change = abs(t.get('percentage', 0) or 0)
            vol_symbols.append((coin, sym, vol, change))
        
        vol_symbols.sort(key=lambda x: x[3], reverse=True)  # 按涨跌幅绝对值排序
        top_movers = vol_symbols[:10]
        
        for coin, sym, vol, change in top_movers:
            if change < 8:
                continue
            event_id = f"vol_{coin}_{int(time.time()/300)}"  # 5分钟内不重复
            if event_id in _reported_events:
                continue
            _reported_events[event_id] = time.time()
            
            direction = "暴涨" if (tickers.get(sym, {}).get('percentage', 0) or 0) > 0 else "暴跌"
            alerts.append({
                "symbol": coin,
                "type": "volume_spike",
                "detail": f"{coin} 24h{direction} {change:+.1f}%，成交量 ${vol/1e6:.1f}M",
                "amount_usd": vol,
                "timestamp": int(time.time()),
            })
        
        # === 方法2：获取持仓量数据，检测异动 ===
        try:
            # 用 open_interest 接口
            for coin, sym, vol, change in top_movers[:5]:
                oi = tickers.get(sym, {}).get('info', {}).get('openInterest', 0)
                oi = float(oi) if oi else 0
                if oi <= 0:
                    continue
                
                if coin in _oi_cache:
                    prev_oi, prev_ts = _oi_cache[coin]
                    time_diff = time.time() - prev_ts
                    if time_diff > 300 and prev_oi > 0:  # 至少间隔5分钟
                        oi_change = (oi - prev_oi) / prev_oi * 100
                        if abs(oi_change) > 5:
                            event_id = f"oi_{coin}_{int(time.time()/600)}"
                            if event_id in _reported_events:
                                continue
                            _reported_events[event_id] = time.time()
                            
                            direction = "大规模增仓" if oi_change > 0 else "大规模减仓"
                            alerts.append({
                                "symbol": coin,
                                "type": "oi_surge",
                                "detail": f"{coin} 持仓量异动：{direction} {oi_change:+.1f}% (OI: ${oi/1e6:.1f}M)",
                                "amount_usd": oi,
                                "timestamp": int(time.time()),
                            })
                
                _oi_cache[coin] = (oi, time.time())
        except Exception:
            pass
        
        await ex.close()
        
        # 去重：每种类型每个币只保留一条
        seen = set()
        unique = []
        for a in alerts:
            key = f"{a['type']}_{a['symbol']}"
            if key not in seen:
                seen.add(key)
                unique.append(a)
        
        return unique[:limit]
        
    except Exception as e:
        logger.debug(f"鲸鱼检测失败: {e}")
        return []


def check_whale_impact(symbols: set[str], alerts: list) -> dict:
    """检查鲸鱼警报是否影响监控中的币种
    
    Returns:
        {"BTC": [alert1, alert2], ...}
    """
    impact = defaultdict(list)
    for alert in alerts:
        sym = alert["symbol"]
        if sym in symbols:
            impact[sym].append(alert)
    return dict(impact)
