"""
恐惧贪婪指数模块
- 从 alternative.me 免费 API 获取 Crypto Fear & Greed Index
- 返回 0-100 的数值和分类标签
- 用于动态调节仓位：恐惧时加仓，贪婪时减仓
"""
import aiohttp
import logging

logger = logging.getLogger(__name__)

FNG_API = "https://api.alternative.me/fng/?limit=1"

# 仓位调节系数表
FNG_MULTIPLIERS = {
    "extreme_fear": 1.30,      # 极度恐惧 → 加仓30%，别人恐惧我贪婪
    "fear": 1.15,               # 恐惧 → 加仓15%
    "neutral": 1.00,            # 中性 → 不动
    "greed": 0.85,              # 贪婪 → 减仓15%
    "extreme_greed": 0.70,      # 极度贪婪 → 减仓30%，别人贪婪我恐惧
}


async def fetch_fear_greed() -> dict:
    """获取恐惧贪婪指数
    
    Returns:
        {
            "value": 25,           # 0-100
            "classification": "Extreme Fear",
            "multiplier": 1.30,    # 仓位调节系数
            "label": "极度恐惧 🧊"
        }
    """
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(FNG_API, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    logger.warning(f"F&G API 返回 {resp.status}")
                    return _neutral()
                data = await resp.json()
        
        items = data.get("data", [])
        if not items:
            return _neutral()
        
        item = items[0]
        value = int(item.get("value", 50))
        classification = item.get("value_classification", "Neutral")
        
        # 映射到调节系数
        key = classification.lower().replace(" ", "_")
        multiplier = FNG_MULTIPLIERS.get(key, 1.0)
        
        # 中文标签
        labels = {
            "extreme_fear": "极度恐惧 🧊",
            "fear": "恐惧 😨",
            "neutral": "中性 😐",
            "greed": "贪婪 😎",
            "extreme_greed": "极度贪婪 🔥",
        }
        label = labels.get(key, classification)
        
        return {
            "value": value,
            "classification": classification,
            "multiplier": multiplier,
            "label": label,
        }
    except Exception as e:
        logger.warning(f"F&G 获取失败: {e}")
        return _neutral()


def _neutral() -> dict:
    return {
        "value": 50,
        "classification": "Neutral",
        "multiplier": 1.0,
        "label": "中性 😐",
    }


def get_position_multiplier(fg: dict) -> float:
    """从恐惧贪婪数据提取仓位系数"""
    return fg.get("multiplier", 1.0)
