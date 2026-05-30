"""
币安公告监控模块
- 检测新上架合约交易对 → 自动加入监控
- 检测下架公告 → 自动移除监控
- 每30分钟扫描一次
"""
import asyncio
import logging
import re
from typing import Optional, Set

logger = logging.getLogger(__name__)

KNOWN_SYMBOLS: Set[str] = set()  # 当前已知的合约交易对


async def fetch_binance_futures_symbols(client) -> list:
    """获取币安当前所有U本位合约交易对"""
    try:
        markets = await client._call(client.rest.load_markets, timeout=30)
        futures_symbols = [
            sym for sym, info in (markets or {}).items()
            if sym.endswith("/USDT:USDT") and info.get("active", False)
        ]
        return futures_symbols
    except Exception as e:
        logger.warning(f"获取合约列表失败: {e}")
        return []


async def check_new_listings(client) -> list:
    """检查新上架的合约交易对
    
    Returns:
        [{"symbol": "NEW/USDT:USDT", "coin": "NEW"}, ...]
    """
    current = await fetch_binance_futures_symbols(client)
    
    if not KNOWN_SYMBOLS:
        # 首次运行，初始化缓存
        KNOWN_SYMBOLS.update(current)
        return []
    
    new_symbols = [s for s in current if s not in KNOWN_SYMBOLS]
    removed = [s for s in KNOWN_SYMBOLS if s not in current]
    
    # 更新缓存
    KNOWN_SYMBOLS.clear()
    KNOWN_SYMBOLS.update(current)
    
    results = []
    for sym in new_symbols:
        coin = sym.split("/")[0]
        results.append({"symbol": sym, "coin": coin, "action": "listed"})
        logger.info(f"🆕 新合约上线: {sym}")
    
    for sym in removed:
        coin = sym.split("/")[0]
        results.append({"symbol": sym, "coin": coin, "action": "delisted"})
        logger.info(f"🗑️ 合约下架: {sym}")
    
    return results


async def fetch_binance_announcements() -> list:
    """抓取币安公告列表（公开页面，无需认证）"""
    import aiohttp
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(
                "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query",
                params={
                    "type": "1",
                    "catalogId": "48",  # 最新公告分类
                    "pageNo": "1",
                    "pageSize": "20",
                },
                headers={
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    articles = data.get("data", {}).get("articles", [])
                    results = []
                    for a in articles:
                        title = a.get("title", "")
                        # 筛选合约相关公告
                        if any(kw in title.lower() for kw in [
                            "futures", "perpetual", "launch", "delist",
                            "合约", "永续", "上线", "下架", "移除"
                        ]):
                            results.append({
                                "title": title,
                                "code": a.get("code", ""),
                                "release_date": a.get("releaseDate", 0),
                            })
                    return results
    except Exception as e:
        logger.debug(f"公告抓取失败: {e}")
    return []


def extract_coin_from_announcement(title: str) -> Optional[str]:
    """从公告标题提取币种名"""
    # 匹配常见模式
    patterns = [
        r'(\w+)USDT\s+Perpetual',
        r'(\w+)/USDT',
        r'(\w+)永续合约',
        r'上线\s*(\w+)',
        r'下架\s*(\w+)',
    ]
    for p in patterns:
        m = re.search(p, title, re.IGNORECASE)
        if m:
            coin = m.group(1).upper()
            if len(coin) >= 2 and len(coin) <= 10:
                return coin
    return None
