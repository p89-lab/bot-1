#!/usr/bin/env python3
"""
自动复盘脚本 - 每小时运行一次
分析交易表现、市场状态、给出参数优化建议
写入数据库 analysis_logs 表，面板上展示
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))

import json
from datetime import datetime
from src.data_store import store as db


def get_performance_summary() -> dict:
    """分析近期交易表现"""
    trades = db.get_recent_trades(200)
    closed = [t for t in trades if t["status"] == "closed"]

    if not closed:
        return {"总交易": 0}

    total = len(closed)
    wins = sum(1 for t in closed if t.get("pnl") is not None and t["pnl"] > 0)
    losses = total - wins
    total_pnl = sum(t.get("pnl") or 0 for t in closed)
    win_rate = wins / total * 100 if total > 0 else 0

    # 平均值
    avg_win = sum(t["pnl"] for t in closed if t.get("pnl") is not None and t["pnl"] > 0) / wins if wins > 0 else 0
    avg_loss = sum(t["pnl"] for t in closed if t.get("pnl") is not None and t["pnl"] < 0) / losses if losses > 0 else 0

    # 最大/最小
    max_profit = max((t["pnl"] for t in closed if t.get("pnl") is not None and t["pnl"] > 0), default=0)
    max_loss = min((t["pnl"] for t in closed if t.get("pnl") is not None and t["pnl"] < 0), default=0)

    # 盈亏比
    profit_factor = abs(avg_win / avg_loss) if avg_loss != 0 else float("inf")

    # 最近10笔
    recent_10 = closed[-10:] if len(closed) >= 10 else closed
    recent_wins = sum(1 for t in recent_10 if t.get("pnl", 0) > 0)

    return {
        "总交易": total,
        "盈利交易": wins,
        "亏损交易": losses,
        "胜率": round(win_rate, 1),
        "总盈亏": round(total_pnl, 2),
        "平均盈利": round(avg_win, 2),
        "平均亏损": round(avg_loss, 2),
        "盈亏比": round(profit_factor, 2),
        "最大盈利": round(max_profit, 2),
        "最大亏损": round(max_loss, 2),
        "最近10笔胜率": round(recent_wins / len(recent_10) * 100, 1),
    }


def get_market_analysis() -> dict:
    """分析市场状态"""
    from src.config import Config
    symbols_analyzed = {}

    # 从信号表分析市场
    signals = db.get_recent_signals(200)
    for sym in Config.SYMBOLS:
        sym_signals = [s for s in signals if s.get("symbol") == sym]
        if not sym_signals:
            symbols_analyzed[sym] = {"状态": "数据不足"}
            continue

        # 最新趋势方向
        latest = sym_signals[0]
        direction = latest.get("trend_direction", "未知")
        strength = latest.get("trend_strength", 0)

        # 统计最近信号分布
        longs = sum(1 for s in sym_signals if s["signal"] == "LONG")
        shorts = sum(1 for s in sym_signals if s["signal"] == "SHORT")
        holds = sum(1 for s in sym_signals if s["signal"] == "HOLD")

        symbols_analyzed[sym] = {
            "方向": direction,
            "强度": f"{strength}x ATR",
            "多头信号": longs,
            "空头信号": shorts,
            "持有": holds,
        }

    return symbols_analyzed


def generate_suggestions(perf: dict, market: dict) -> list:
    """基于数据生成参数优化建议"""
    suggestions = []

    # 1. 胜率建议
    win_rate = perf.get("胜率", 0)
    if win_rate < 30 and perf["总交易"] >= 5:
        suggestions.append({
            "参数": "SUPERTREND_MULTIPLIER",
            "当前值": 3.0,
            "建议值": 3.5,
            "原因": f"胜率{win_rate}%偏低，建议放宽乘数减少假信号",
            "风险": "中等-可能会延迟入场"
        })
    elif win_rate > 70 and perf["总交易"] >= 5:
        suggestions.append({
            "参数": "SUPERTREND_MULTIPLIER",
            "当前值": 3.0,
            "建议值": 2.5,
            "原因": f"胜率{win_rate}%偏高，收紧参数捕捉更多机会",
            "风险": "低-可能增加假信号"
        })

    # 2. 盈亏比建议
    pf = perf.get("盈亏比", 0)
    if pf < 1.0 and perf["总交易"] >= 5:
        suggestions.append({
            "参数": "TAKE_PROFIT_RATIO",
            "当前值": 2.0,
            "建议值": 2.5,
            "原因": f"盈亏比{pf}偏低，建议提高止盈目标",
            "风险": "低"
        })

    # 3. 波动率建议
    for sym, info in market.items():
        strength_str = info.get("强度", "0")
        try:
            strength = float(strength_str.replace("x ATR", ""))
        except:
            strength = 0
        if strength > 3.0:
            suggestions.append({
                "参数": f"{sym}杠杆",
                "当前值": 5,
                "建议值": 3,
                "原因": f"{sym}波动剧烈(强度{strength})，建议降杠杆控风险",
                "风险": "低-减少回撤"
            })

    if not suggestions:
        suggestions.append({
            "参数": "无",
            "当前值": "-",
            "建议值": "-",
            "原因": "当前参数表现良好，暂无需调整",
            "风险": "无"
        })

    return suggestions


def run_hourly_analysis():
    """执行每小时复盘"""
    now = datetime.now().strftime("%Y-%m-%d %H:00")

    # 获取数据
    perf = get_performance_summary()
    market = get_market_analysis()
    suggestions = generate_suggestions(perf, market)

    # 构建分析内容
    content = f"===== 奀奀小时复盘 @ {now} =====\n\n"
    content += "【交易表现】\n"
    for k, v in perf.items():
        content += f"  {k}: {v}\n"
    content += "\n"

    content += "【市场状态】\n"
    for sym, info in market.items():
        content += f"  {sym}:\n"
        for k, v in info.items():
            content += f"    {k}: {v}\n"
    content += "\n"

    content += "【策略思考】\n"
    content += f"  当前使用 SuperTrend(10, 3.0) + EMA50过滤\n"
    if perf["总交易"] >= 3:
        content += f"  总交易{perf['总交易']}笔，胜率{perf['胜率']}%，盈亏比{perf['盈亏比']}\n"
        if perf['胜率'] >= 50 and perf['盈亏比'] >= 1.5:
            content += "  ✅ 策略表现健康，继续观察\n"
        elif perf['胜率'] < 40:
            content += "  ⚠️ 胜率偏低，关注是否处于震荡行情\n"
        else:
            content += "  📊 策略表现中等，等待更多数据\n"
    else:
        content += "  📝 交易样本不足，积累数据中...\n"

    # 写入数据库
    suggestions_json = json.dumps(suggestions, ensure_ascii=False, indent=2)
    db.record_analysis(
        type="hourly",
        title=f"小时复盘 {now}",
        content=content,
        suggestions=suggestions_json,
    )

    # 也记一条系统日志
    trade_count = perf.get("总交易", 0)
    pnl = perf.get("总盈亏", 0)
    db.log("INFO", f"【小时复盘】{now} 总交易:{trade_count} 盈亏:{pnl:+.2f}")

    return {"perf": perf, "market": market, "suggestions": suggestions}


if __name__ == "__main__":
    import asyncio
    
    async def main():
        result = run_hourly_analysis()
        perf = result['perf']
        market = result['market']
        suggestions = result['suggestions']

        # 获取当前持仓
        from src.config import Config
        try:
            exchange = __import__('src.exchange.binance_client', fromlist=['']).BinanceClient(Config())
            positions = await exchange.fetch_positions()
            open_positions = [p for p in positions if abs(float(p.get('positionAmt', 0))) > 0]
            total_pos = len(open_positions)
            total_margin_used = sum(float(p.get('isolatedWallet', 0)) for p in open_positions)
        except:
            open_positions = []
            total_pos = 0
            total_margin_used = 0

        now = datetime.now().strftime("%Y-%m-%d %H:00")

        print(f"🕐 奀奀小时复盘 @ {now}")
        print(f"━━━━━━━━━━━━━━━━━━━━━━━━")
        print(f"")
        print(f"📊 【交易表现】")
        print(f"  总交易: {perf.get('总交易', 0)} 笔")
        print(f"  总盈亏: ${perf.get('总盈亏', 0):+.2f}")
        if perf.get('总交易', 0) > 0:
            print(f"  胜率: {perf.get('胜率', 0)}% ({perf.get('盈利交易', 0)}胜/{perf.get('亏损交易', 0)}负)")
            print(f"  盈亏比: {perf.get('盈亏比', 0)}")
            print(f"  最近10笔胜率: {perf.get('最近10笔胜率', 0)}%")
        print(f"")
        print(f"💰 【持仓状态】")
        print(f"  当前持仓: {total_pos} 个币")
        print(f"  占用保证金: ${total_margin_used:.2f}")
        if open_positions:
            for p in open_positions[:5]:
                symbol = p.get('symbol', '?')
                side = "🟢多头" if float(p.get('positionAmt', 0)) > 0 else "🔴空头"
                amt = abs(float(p.get('positionAmt', 0)))
                upnl = float(p.get('unRealizedProfit', 0))
                emoji = "🟢" if upnl > 0 else ("🔴" if upnl < 0 else "⚪")
                print(f"  {symbol} {side} | {amt:.4f}张 | {emoji}${upnl:+.2f}")
        print(f"")
        print(f"💡 【策略建议】")
        for s in suggestions:
            print(f"  {s['原因']}")
            print(f"  → 建议: {s['参数']} = {s['当前值']} → {s['建议值']} (风险:{s['风险']})")
        print(f"")
        print(f"📡 下一轮复盘: 整点自动执行")
        print(f"🌐 面板: http://43.155.238.53:8765")

        # 清理资源
        try:
            await exchange.close()
        except:
            pass

    asyncio.run(main())
