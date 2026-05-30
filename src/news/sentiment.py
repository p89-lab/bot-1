"""
市场情绪分析模块（BlockBeats API版）
- 使用 BlockBeats 免费API获取实时币圈快讯
- 关键词情绪评分
- 产出综合市场情绪分数 (-10 ~ +10)
"""
import sys
import os
import json
import asyncio
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))
from src.data_store import store as db
from src.config import Config


BLOCKBEATS_API = "https://api-pro.theblockbeats.info/v1/newsflash"

_BULLISH_KEYWORDS = [
    "bullish", "breakout", "surge", "rally", "soar", "boom", "moon",
    "all-time high", "new high", "ATH", "institutional", "adoption",
    "ETF", "halving", "upgrade", "partnership", "launch", "positive",
    "growth", "buy", "accumulation", "demand", "inflow", "whale buying",
    "approve", "greenlight", "利好", "突破", "大涨", "创新高", "牛市",
    "fed rate cut", "rate cut", "stimulus", "strategic reserve",
    "空头挤压", "轧空", "暴力上涨", "上涨", "反弹",
    "上线", "上币", "上线合约", "Pre-IPO",
]

_BEARISH_KEYWORDS = [
    "bearish", "crash", "plunge", "dump", "decline", "sell-off",
    "liquidation", "ban", "crackdown", "regulate", "SEC lawsuit",
    "hack", "exploit", "fraud", "scam", "bankrupt", "fear", "panic",
    "capitulation", "outflow", "whale selling", "recession",
    "interest rate hike", "rate hike", "利空", "暴跌", "崩盘",
    "监管", "打击", "熊市", "强平", "爆仓",
    "下跌", "回调", "战争", "冲突", "油价",
]


def score_headline(title: str) -> int:
    """对一条新闻标题进行情绪打分 (-2 ~ +2)"""
    title_lower = title.lower()
    score = 0
    for kw in _BULLISH_KEYWORDS:
        if kw.lower() in title_lower:
            score += 1
            break
    for kw in _BEARISH_KEYWORDS:
        if kw.lower() in title_lower:
            score -= 1
            break
    return score


class NewsSentiment:
    """新闻情绪分析器（BlockBeats API）"""

    def __init__(self, api_key: str = ""):
        self.api_key = api_key or Config.BLOCKBEATS_API_KEY

    async def fetch_blockbeats(self, limit: int = 20) -> list:
        """从BlockBeats API获取快讯"""
        if not self.api_key:
            print("  ⚠️ 未配置 BlockBeats API Key")
            return []

        import aiohttp
        url = f"{BLOCKBEATS_API}?page=1&size={limit}&lang=cn"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    url,
                    headers={"api-key": self.api_key},
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    if resp.status != 200:
                        print(f"  ⚠️ BlockBeats API返回 {resp.status}")
                        return []
                    data = await resp.json()
                    if data.get("status") != 0:
                        print(f"  ⚠️ BlockBeats API错误: {data}")
                        return []
                    items = []
                    for item in data.get("data", {}).get("data", []):
                        items.append({
                            "id": item.get("id"),
                            "title": item.get("title", ""),
                            "content": item.get("content", ""),
                            "time": item.get("create_time", ""),
                            "link": item.get("link", ""),
                            "source": "BlockBeats",
                        })
                    return items
        except Exception as e:
            print(f"  ⚠️ BlockBeats请求失败: {e}")
            return []

    async def analyze(self) -> dict:
        """执行新闻情绪分析"""
        news = await self.fetch_blockbeats(30)

        if not news:
            return {
                "score": 0, "label": "➡️ 无数据",
                "bullish_count": 0, "bearish_count": 0,
                "neutral_count": 0, "total": 0,
                "top_headlines": [], "error": "未获取到新闻",
            }

        bullish, bearish, neutral, total_score = 0, 0, 0, 0
        scored = []

        for n in news:
            s = score_headline(n["title"])
            total_score += s
            if s > 0: bullish += 1
            elif s < 0: bearish += 1
            else: neutral += 1
            sent = "bullish" if s > 0 else ("bearish" if s < 0 else "neutral")
            scored.append({**n, "score": s, "sentiment": sent})

        total = len(news)
        avg = total_score / total if total > 0 else 0
        normalized = max(-10, min(10, round(avg * 5)))

        top = sorted(scored, key=lambda x: abs(x["score"]), reverse=True)[:5]

        return {
            "score": normalized,
            "label": self._label(normalized),
            "bullish_count": bullish,
            "bearish_count": bearish,
            "neutral_count": neutral,
            "total": total,
            "top_headlines": [
                {"title": n["title"], "sentiment": n["sentiment"], "time": n.get("time","")}
                for n in top
            ],
        }

    def _label(self, score: int) -> str:
        if score >= 7: return "🔥 极度看多"
        if score >= 4: return "📈 偏多"
        if score >= 1: return "↗️ 略多"
        if score >= -1: return "➡️ 中性"
        if score >= -4: return "↘️ 略空"
        if score >= -7: return "📉 偏空"
        return "⛈️ 极度看空"
