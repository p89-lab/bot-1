"""
宏观经济事件日历 + Token解锁预警模块
- Fed FOMC 议息会议日期（2025-2026硬编码）
- CPI/PPI 数据发布日期
- Token 解锁日历（CoinGecko/TokenUnlocks API）
- 事件前 2 小时自动暂停开新仓
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

# ===== 2025-2026 FOMC 议息日期（UTC+0，提前到北京时间凌晨） =====
FOMC_DATES = [
    "2025-06-18",  # Jun 17-18
    "2025-07-30",  # Jul 29-30
    "2025-09-17",  # Sep 16-17
    "2025-11-06",  # Nov 5-6
    "2025-12-17",  # Dec 16-17
    "2026-01-28",  # Jan 27-28
    "2026-03-18",  # Mar 17-18
    "2026-05-06",  # May 5-6
]

# CPI 数据发布日期（北京时间，通常每月中旬）
CPI_DATES_2025 = [
    "2025-06-12", "2025-07-15", "2025-08-13",
    "2025-09-11", "2025-10-15", "2025-11-13", "2025-12-11",
]

CPI_DATES_2026 = [
    "2026-01-14", "2026-02-12", "2026-03-12",
    "2026-04-15", "2026-05-13", "2026-06-11",
]

ALL_CPI = CPI_DATES_2025 + CPI_DATES_2026

# 高风险事件列表
HIGH_IMPACT_EVENTS = {
    "FOMC": {"dates": FOMC_DATES, "pause_hours": 4, "label": "🇺🇸 美联储议息"},
    "CPI": {"dates": ALL_CPI, "pause_hours": 2, "label": "📊 美国CPI"},
}


async def fetch_token_unlocks(limit: int = 20) -> list:
    """获取即将到来的 Token 解锁事件（免费API）
    
    使用 CoinGecko 免费API近似替代（TokenUnlocks 收费）
    """
    import aiohttp
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(
                "https://api.coingecko.com/api/v3/coins/markets",
                params={
                    "vs_currency": "usd",
                    "order": "volume_desc",
                    "per_page": limit,
                    "sparkline": "false",
                },
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    results = []
                    for coin in data:
                        # CoinGecko免费版无精确解锁数据，返回高市值币供参考
                        results.append({
                            "symbol": coin["symbol"].upper(),
                            "name": coin["name"],
                            "market_cap": coin.get("market_cap", 0),
                            "price_change_24h": coin.get("price_change_percentage_24h", 0),
                        })
                    return results[:limit]
    except Exception as e:
        logger.warning(f"Token解锁API失败: {e}")
    return []


def check_event_risk() -> Optional[dict]:
    """检查当前是否接近高风险事件
    
    Returns:
        None 如果安全
        {"event": "FOMC", "label": "🇺🇸 美联储议息", "pause_hours": 4} 如果危险
    """
    now = datetime.now()
    
    for event_key, event_data in HIGH_IMPACT_EVENTS.items():
        pause_hours = event_data["pause_hours"]
        for date_str in event_data["dates"]:
            try:
                event_date = datetime.strptime(date_str, "%Y-%m-%d")
                # 事件前 pause_hours 小时 → 标记为危险
                dangerous_start = event_date - timedelta(hours=pause_hours)
                dangerous_end = event_date + timedelta(hours=4)  # 事件后4小时也危险
                
                if dangerous_start <= now <= dangerous_end:
                    return {
                        "event": event_key,
                        "label": event_data["label"],
                        "date": date_str,
                        "pause_hours": pause_hours,
                    }
            except ValueError:
                continue
    
    return None


def should_pause_trading() -> tuple[bool, str]:
    """是否应暂停开仓
    
    Returns:
        (True, "原因") 如果应该暂停
        (False, "") 如果可以开仓
    """
    risk = check_event_risk()
    if risk:
        return True, f"{risk['label']} ({risk['date']}) 临近，暂停开新仓 {risk['pause_hours']} 小时"
    return False, ""
