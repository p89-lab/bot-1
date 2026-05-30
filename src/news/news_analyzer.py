"""
新闻智能解读模块 - 判断新闻是否有交易价值

双模式：
1. LLM 模式（需配置 LLM_API_KEY）：用 AI 判断新闻对交易的影响
2. 启发式模式（默认）：关键词 + 规则引擎打分
"""
import asyncio
import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

# ===== 启发式评分规则（离线模式） =====
# 高影响关键词（+分）
BULLISH_KEYWORDS = [
    "launch", "listing", "etf", "approve", "approved", "partnership",
    "mainnet", "upgrade", "burn", "buyback", "acquisition",
    "上线", "上市", "获批", "合作", "主网", "升级", "销毁", "回购",
    "纪录", "新高", "突破", "利好",
]

BEARISH_KEYWORDS = [
    "hack", "exploit", "ban", "lawsuit", "sec", "fine", "arrest",
    "delist", "suspension", "bankruptcy", "crash",
    "黑客", "被黑", "禁止", "诉讼", "罚款", "逮捕",
    "下架", "暂停", "破产", "崩盘", "利空",
]

# 交易信号关键词（直接可操作）
TRADE_SIGNALS = [
    "breakout", "rally", "surge", "dump", "plunge", "pump",
    "暴涨", "暴跌", "拉升", "砸盘", "突破",
]


def heuristic_analyze(title: str, content: str = "") -> dict:
    """启发式分析新闻标题，无需LLM
    
    Returns:
        {
            "score": -2 to +2,       # 影响评分
            "sentiment": "bullish"/"bearish"/"neutral",
            "trade_signal": True/False,  # 是否有交易信号
            "reason": "说明文字"
        }
    """
    text = (title + " " + content).lower()
    
    bullish_score = sum(1 for kw in BULLISH_KEYWORDS if kw.lower() in text)
    bearish_score = sum(1 for kw in BEARISH_KEYWORDS if kw.lower() in text)
    trade_score = sum(1 for kw in TRADE_SIGNALS if kw.lower() in text)
    
    net = bullish_score - bearish_score
    
    if net >= 2:
        sentiment = "bullish"
        score = min(net, 3)
    elif net <= -2:
        sentiment = "bearish"
        score = max(net, -3)
    else:
        sentiment = "neutral"
        score = net
    
    # 交易信号：有明确方向且出现交易关键词
    trade_signal = trade_score > 0 and sentiment != "neutral"
    
    reasons = []
    if bullish_score > 0:
        reasons.append(f"利好{bullish_score}")
    if bearish_score > 0:
        reasons.append(f"利空{bearish_score}")
    if trade_score > 0:
        reasons.append(f"交易信号")
    
    return {
        "score": score,
        "sentiment": sentiment,
        "trade_signal": trade_signal,
        "reason": ", ".join(reasons) if reasons else "无明确信号",
    }


async def llm_analyze(title: str, content: str = "") -> Optional[dict]:
    """用 LLM 分析新闻（需配置 LLM_API_KEY 和 LLM_BASE_URL）
    
    Returns None 如果没有配置 API
    """
    api_key = os.getenv("LLM_API_KEY", "")
    base_url = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
    
    if not api_key:
        return None
    
    import aiohttp
    
    prompt = f"""分析这条加密货币新闻对交易的影响。只返回JSON格式：{{"score": 数字(-3到+3), "sentiment": "bullish/bearish/neutral", "trade_signal": true/false, "reason": "10字简短理由"}}

新闻：{title}
{content[:200] if content else ""}
"""
    
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.post(
                f"{base_url}/chat/completions",
                json={
                    "model": os.getenv("LLM_MODEL", "deepseek-chat"),
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 100,
                    "temperature": 0.1,
                },
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    text = data["choices"][0]["message"]["content"].strip()
                    # 提取JSON
                    import re, json
                    m = re.search(r'\{[^}]+\}', text)
                    if m:
                        return json.loads(m.group())
    except Exception as e:
        logger.debug(f"LLM分析失败: {e}")
    
    return None


async def analyze_news(title: str, content: str = "") -> dict:
    """分析新闻（自动选择LLM或启发式模式）"""
    # 优先尝试LLM
    if os.getenv("LLM_API_KEY"):
        result = await llm_analyze(title, content)
        if result:
            return result
    
    # 回退到启发式
    return heuristic_analyze(title, content)
