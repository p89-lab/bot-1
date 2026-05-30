#!/usr/bin/env python3
"""
新闻情绪扫描脚本 - 每小时运行一次
使用 BlockBeats API 获取快讯 → 情绪分析 → 写入数据库
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))

import json
import asyncio
from datetime import datetime
from src.news.sentiment import NewsSentiment
from src.data_store import store as db
from src.config import Config


async def run_news_scan():
    print(f"📡 BlockBeats 快讯扫描...")

    analyzer = NewsSentiment(api_key=Config.BLOCKBEATS_API_KEY)
    result = await analyzer.analyze()

    if not result.get("total"):
        print(f"  ⚠️ 未获取到新闻")
        return result

    score = result["score"]
    label = result["label"]

    content = f"===== 市场情绪 @ {datetime.now().strftime('%Y-%m-%d %H:00')} =====\n\n"
    content += f"综合情绪: {label} ({score:+d}/10)\n"
    content += f"利好: {result['bullish_count']} | 利空: {result['bearish_count']} | 中性: {result['neutral_count']}\n"
    content += f"总快讯: {result['total']} 条\n\n"
    content += "【头条新闻】\n"
    for n in result.get("top_headlines", []):
        emoji = "🟢" if n.get("sentiment") == "bullish" else ("🔴" if n.get("sentiment") == "bearish" else "⚪")
        content += f"  {emoji} [{n.get('time','')[:16]}] {n['title']}\n"

    suggestions = json.dumps({
        "sentiment_score": score,
        "sentiment_label": label,
        "trade_filter": "LONG_ONLY" if score >= 7 else ("SHORT_ONLY" if score <= -7 else "NEUTRAL"),
        "top_headlines": [n["title"] for n in result.get("top_headlines", [])],
    }, ensure_ascii=False)

    db.record_analysis(
        type="sentiment",
        title=f"市场情绪 {label} ({score:+d})",
        content=content,
        suggestions=suggestions,
    )
    db.log("INFO", f"【情绪扫描】{label} 评分:{score:+d} 快讯:{result['total']}条")

    print(f"  情绪: {label} ({score:+d}/10)")
    print(f"  快讯: {result['total']}条 (利好{result['bullish_count']}/利空{result['bearish_count']})")
    return result


if __name__ == "__main__":
    result = asyncio.run(run_news_scan())
    now = datetime.now().strftime("%Y-%m-%d %H:00")
    label = result.get("label", "未知")
    score = result.get("score", 0)
    total = result.get("total", 0)
    bullish = result.get("bullish_count", 0)
    bearish = result.get("bearish_count", 0)
    neutral = result.get("neutral_count", 0)
    
    emoji = "🟢" if score >= 3 else ("🔴" if score <= -3 else "⚪")
    print(f"📰 市场情绪 @ {now}")
    print(f"━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"")
    print(f"{emoji} 综合情绪: {label} ({score:+d}/10)")
    print(f"  利好: {bullish} | 利空: {bearish} | 中性: {neutral}")
    print(f"  快讯扫描: {total} 条")
    print(f"")
    print(f"📌 【头条新闻】")
    for n in result.get("top_headlines", [])[:3]:
        e = "🟢" if n.get("sentiment") == "bullish" else ("🔴" if n.get("sentiment") == "bearish" else "⚪")
        print(f"  {e} {n['title']}")
        if n.get("summary"):
            print(f"     └ {n['summary'][:60]}")
    if result.get("top_headlines", []) and len(result["top_headlines"]) > 3:
        print(f"  ... 还有 {len(result['top_headlines'])-3} 条")
    print(f"")
    if score >= 7:
        print(f"💡 市场偏乐观，适合追多")
    elif score <= -7:
        print(f"💡 市场偏悲观，注意风险")
    else:
        print(f"💡 情绪中性，按策略正常执行")
    print(f"📡 下一轮扫描: 每小时:20分")
