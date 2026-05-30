"""
交易可视化面板 - FastAPI 后端
纯静态HTML + REST API，无模板引擎依赖
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__))))

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
import uvicorn
import asyncio
import time
from datetime import date
import ccxt.async_support as ccxt
from dotenv import load_dotenv

load_dotenv()

from src.data_store import store as db

# === 运行天数计算 ===
START_DATE = date(2026, 5, 26)  # Day 1
RUN_DAY = (date.today() - START_DATE).days + 1

app = FastAPI(title=f"shi里淘金 · 第{RUN_DAY}天 · 100U翻身之路")

# 缓存交易所实例（懒加载）
_exchange = None
_price_cache = {}  # {symbol: (price, timestamp)}
_PRICE_CACHE_TTL = 60  # 60秒TTL

async def get_exchange():
    global _exchange
    if _exchange is None:
        _exchange = ccxt.binanceusdm({
            "apiKey": os.getenv("BINANCE_API_KEY"),
            "secret": os.getenv("BINANCE_SECRET_KEY"),
            "enableRateLimit": True,
            "options": {"defaultType": "future", "adjustForTimeDifference": True},
        })
    return _exchange

async def get_current_prices(symbols: list) -> dict:
    """批量获取当前市价（60秒TTL缓存，减少交易所调用）"""
    if not symbols:
        return {}
    now = time.time()
    
    # 检查缓存
    cached = {}
    uncached = []
    for s in symbols:
        if s in _price_cache:
            price, ts = _price_cache[s]
            if now - ts < _PRICE_CACHE_TTL:
                cached[s] = price
                continue
        uncached.append(s)
    
    if not uncached:
        return cached
    
    # 只在缓存过期时才调交易所
    try:
        ex = await get_exchange()
        ccxt_symbols = [s if '/' in s else f"{s[:-4]}/{s[-4:]}:USDT" for s in uncached]
        tickers = await ex.fetch_tickers(ccxt_symbols)
        for orig, ccxt_sym in zip(uncached, ccxt_symbols):
            t = tickers.get(ccxt_sym, {})
            price = t.get("last", 0) or 0
            cached[orig] = price
            _price_cache[orig] = (price, now)
    except:
        # 交易所挂了就用缓存中过期的价格兜底
        for s in uncached:
            if s in _price_cache:
                cached[s] = _price_cache[s][0]
    
    return cached

# 挂载静态文件
static_dir = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(static_dir, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")


# ===== API 接口 =====

@app.get("/api/health")
async def api_health():
    """引擎健康检查 — 面板顶部状态条数据源"""
    import sqlite3, time as _time
    conn = sqlite3.connect("trading_data.db")
    conn.row_factory = sqlite3.Row
    
    # 引擎心跳（system_status 最后更新时间）
    ss = conn.execute(
        "SELECT status, uptime_seconds, created_at, evolution_count FROM system_status ORDER BY id DESC LIMIT 1"
    ).fetchone()
    
    alive = False
    uptime_sec = 0
    last_seen_sec = 999
    evolution = 0
    if ss:
        uptime_sec = ss["uptime_seconds"] or 0
        evolution = ss["evolution_count"] or 0
        # 解析 created_at 计算距上次更新多久
        try:
            from datetime import datetime
            last_dt = datetime.strptime(ss["created_at"], "%Y-%m-%d %H:%M:%S")
            last_seen_sec = (_time.time() - last_dt.timestamp())
        except:
            last_seen_sec = 999
        alive = last_seen_sec < 120  # 2分钟内更新过=活着
    
    # 持仓止损覆盖率
    positions = conn.execute(
        "SELECT symbol, side, stop_loss FROM trades WHERE status='open'"
    ).fetchall()
    total_pos = len(positions)
    with_stop = sum(1 for p in positions if p["stop_loss"] and p["stop_loss"] > 0)
    
    conn.close()
    
    return {
        "alive": alive,
        "uptime_min": uptime_sec // 60,
        "evolution": evolution,
        "last_seen_sec": int(last_seen_sec),
        "positions_total": total_pos,
        "positions_with_stop": with_stop,
        "stop_coverage_pct": round(with_stop / total_pos * 100) if total_pos > 0 else 100,
    }


@app.get("/api/stats")
async def api_stats():
    return db.get_stats()


@app.get("/api/trades")
async def api_trades(limit: int = 50):
    open_trades = db.get_open_trades()
    closed_trades = db.get_recent_trades(limit)
    
    # 去重：同一币种只保留最新一条持仓
    seen = set()
    deduped = []
    for t in open_trades:
        sym = t.get("symbol", "")
        if sym not in seen:
            seen.add(sym)
            deduped.append(t)
    open_trades = deduped
    
    # 为持仓中的交易添加实时市价和盈亏
    if open_trades:
        symbols = [t["symbol"] for t in open_trades if t.get("symbol")]
        prices = await get_current_prices(symbols)
        for t in open_trades:
            sym = t.get("symbol", "")
            cur_price = prices.get(sym, 0)
            t["current_price"] = cur_price
            if cur_price > 0 and t.get("entry_price", 0) > 0 and t.get("quantity", 0) > 0:
                entry = t["entry_price"]
                qty = t["quantity"]
                side = t.get("side", "LONG")
                if side == "LONG":
                    t["real_pnl"] = round((cur_price - entry) * qty, 2)
                else:
                    t["real_pnl"] = round((entry - cur_price) * qty, 2)
            else:
                t["real_pnl"] = 0
            t["leverage"] = t.get("leverage", 10)
    
    return {"open": open_trades, "closed": closed_trades}


@app.get("/api/balance")
async def api_balance():
    return db.get_balance_history()


@app.get("/api/signals")
async def api_signals(limit: int = 100):
    return db.get_recent_signals(limit)


@app.get("/api/daily")
async def api_daily():
    return db.get_daily_summaries()


@app.get("/api/logs")
async def api_logs(limit: int = 50):
    return db.get_system_logs(limit)


# ===== 实时文件日志 =====

LOG_BASE = os.path.join(os.path.dirname(__file__), "..", "logs")
LOG_BASE_V5 = "/home/ubuntu/crypto-trading-bot-sub/logs"


def _tail_file(filepath: str, lines: int = 60) -> list:
    """读取日志文件最后 N 行"""
    if not os.path.exists(filepath):
        return []
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
        return all_lines[-lines:]
    except Exception:
        return []


def _format_log_level(line: str) -> str:
    """给日志行标记级别"""
    upper = line.upper()
    if any(kw in upper for kw in ["ERROR", "❌", "EXCEPTION", "TRACEBACK"]):
        return "error"
    if any(kw in upper for kw in ["WARNING", "WARN", "⚠"]):
        return "warn"
    if any(kw in upper for kw in ["✅", "SUCCESS", "DONE"]):
        return "success"
    if any(kw in upper for kw in ["📡", "🔄", "🔍", "SCAN"]):
        return "info"
    return "normal"


@app.get("/api/logs/live")
async def api_logs_live(source: str = "main", lines: int = 60):
    """读取原始日志文件（main=主账户, v5=子账户, watchdog=看门狗）"""
    if source == "v5":
        fp = os.path.join(LOG_BASE_V5, "live_trading.log")
    elif source == "watchdog":
        fp = os.path.join(LOG_BASE, "watchdog.log")
    else:
        fp = os.path.join(LOG_BASE, "live_trading.log")

    raw = _tail_file(fp, lines)
    entries = [
        {"text": ln.rstrip(), "level": _format_log_level(ln)}
        for ln in raw
    ]
    return {"source": source, "file": fp, "lines": len(entries), "entries": entries}


# ===== 交易事件日志（DB查询，今日永久保留） =====

import re as _re

_TRADE_PATTERNS = [
    r'开仓|平仓|止盈|止损|保本|蚂蚁|落袋|已平仓|全部平仓',
    r'🛡️|💰|🐜',
    r'止损移至|止盈移至',
    r'追踪止损',
    r'部分止盈',
    r'启用自盯盘',
    r'以优换劣',
]


def _is_trade_event(message: str) -> bool:
    """判断是否为交易相关事件"""
    for pat in _TRADE_PATTERNS:
        if _re.search(pat, message):
            return True
    return False


@app.get("/api/trades/log")
async def api_trades_log(source: str = "main", date: str = ""):
    """获取今日交易事件（从DB system_logs查询，按时序排列）"""
    if source == "v5":
        import sqlite3 as _sql
        v5_db = os.path.join(LOG_BASE_V5, "..", "trading_data.db")
        if not os.path.exists(v5_db):
            return {"source": "v5", "date": date, "total": 0, "entries": []}
        conn = _sql.connect(v5_db)
        conn.row_factory = _sql.Row
    else:
        conn = db._get_conn()
        conn.row_factory = lambda cursor, row: dict(zip([col[0] for col in cursor.description], row))

    try:
        if date:
            rows = conn.execute(
                "SELECT id, level, message, created_at FROM system_logs "
                "WHERE date(created_at) = ? ORDER BY id ASC",
                (date,)
            ).fetchall()
        else:
            # 默认今天
            rows = conn.execute(
                "SELECT id, level, message, created_at FROM system_logs "
                "WHERE date(created_at) = date('now', 'localtime') ORDER BY id ASC"
            ).fetchall()
    finally:
        if source == "v5":
            conn.close()

    # 过滤：只保留交易事件
    entries = []
    for r in rows:
        msg = r["message"]
        if _is_trade_event(msg):
            entries.append({
                "text": msg,
                "level": (r["level"] or "INFO").lower(),
                "time": (r["created_at"] or "")[11:19],
            })

    return {
        "source": source,
        "date": date or "today",
        "total_raw": len(rows),
        "total_trade": len(entries),
        "entries": entries,
    }


# ===== 实时状态 =====

@app.get("/api/status")
async def api_status():
    return db.get_status()


# ===== BTC 趋势方向指示器 =====
_btc_trend_cache = {"state": "unknown", "ts": 0, "label": "计算中...", "icon": "⏳"}

@app.get("/api/btc_trend")
async def api_btc_trend():
    """BTC 1h 趋势方向（5分钟缓存）"""
    global _btc_trend_cache
    now = time.time()
    if now - _btc_trend_cache.get("ts", 0) < 300:
        return _btc_trend_cache

    try:
        exchange = await get_exchange()
        ohlcv = await exchange.fetch_ohlcv("BTC/USDT:USDT", "1h", limit=60)
        if ohlcv and len(ohlcv) >= 30:
            import pandas as pd
            import numpy as np
            from src.strategy.market_state import detect_market_state
            df_data = []
            for o in ohlcv:
                if isinstance(o, dict):
                    df_data.append([o['timestamp'], o['open'], o['high'], o['low'], o['close'], o['volume']])
                else:
                    df_data.append(o)
            df = pd.DataFrame(df_data, columns=['timestamp','open','high','low','close','volume'])
            ms = detect_market_state(df)
            state = ms.get("state", "unknown")

            if state == "trending_up":
                _btc_trend_cache = {"state": state, "ts": now, "label": "BTC上行 → 禁止做空", "icon": "🟢"}
            elif state == "trending_down":
                _btc_trend_cache = {"state": state, "ts": now, "label": "BTC下行 → 禁止做多", "icon": "🔴"}
            else:
                _btc_trend_cache = {"state": state, "ts": now, "label": "震荡/过渡 → 双向放行", "icon": "🟡"}
    except Exception:
        pass

    return _btc_trend_cache


# ===== 复盘日志 =====

@app.get("/api/analysis")
async def api_analysis(limit: int = 50):
    return db.get_recent_analysis(limit)


@app.get("/api/suggestions")
async def api_suggestions():
    return db.get_latest_suggestion()


# ===== 新闻面板数据 =====

@app.get("/api/news")
async def api_news():
    """聚合所有新闻相关数据：F&G、鲸鱼、动量、事件日历"""
    import sqlite3
    conn = sqlite3.connect(os.path.join(os.path.dirname(__file__), "..", "trading_data.db"))
    
    result = {
        "fear_greed": {"value": 50, "label": "加载中..."},
        "whale_alerts": [],
        "momentum_coins": [],
        "event_warnings": [],
    }
    
    # F&G 指数
    fg_rows = conn.execute(
        "SELECT message, created_at FROM system_logs WHERE level='INFO' AND message LIKE '%【恐惧贪婪】%' ORDER BY id DESC LIMIT 1"
    ).fetchall()
    if fg_rows:
        import re
        msg = fg_rows[0][0]
        m = re.search(r'(极度恐惧|恐惧|中性|贪婪|极度贪婪).*?(\d+)/100', msg)
        if m:
            result["fear_greed"]["label"] = m.group(1)
            result["fear_greed"]["value"] = int(m.group(2))
    
    # 鲸鱼警报
    whale_rows = conn.execute(
        "SELECT message, created_at FROM system_logs WHERE level='INFO' AND message LIKE '%【鲸鱼】%' ORDER BY id DESC LIMIT 5"
    ).fetchall()
    for w in whale_rows:
        result["whale_alerts"].append({"msg": w[0].replace("【鲸鱼】", ""), "time": w[1]})
    
    # 新闻动量高优先级币
    momentum_rows = conn.execute(
        "SELECT message, created_at FROM system_logs WHERE level='INFO' AND message LIKE '%【新闻动量】%' ORDER BY id DESC LIMIT 5"
    ).fetchall()
    for m in momentum_rows:
        result["momentum_coins"].append({"msg": m[0].replace("【新闻动量】", ""), "time": m[1]})
    
    # 事件日历
    event_rows = conn.execute(
        "SELECT message, created_at FROM system_logs WHERE level='WARNING' AND message LIKE '%【事件日历】%' ORDER BY id DESC LIMIT 3"
    ).fetchall()
    for e in event_rows:
        result["event_warnings"].append({"msg": e[0].replace("【事件日历】", ""), "time": e[1]})
    
    conn.close()
    return result


# ===== V5 子账户数据代理（避免跨域） =====

import aiohttp as _aiohttp

V5_BASE = "http://localhost:8766"

@app.get("/v5/{path:path}")
async def proxy_v5(path: str, request: Request):
    """代理 V5 子账户 API 请求"""
    url = f"{V5_BASE}/{path}"
    params = dict(request.query_params)
    try:
        async with _aiohttp.ClientSession() as sess:
            async with sess.get(url, params=params, timeout=_aiohttp.ClientTimeout(total=5)) as resp:
                data = await resp.json()
                return data
    except Exception:
        return {"error": "V5 子账户服务不可用"}


# ===== 前端页面 =====

@app.get("/", response_class=HTMLResponse)
async def dashboard():
    html_path = os.path.join(os.path.dirname(__file__), "unified.html")
    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()
    return HTMLResponse(content=content)


@app.get("/detail", response_class=HTMLResponse)
async def detail():
    html_path = os.path.join(os.path.dirname(__file__), "dashboard.html")
    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()
    return HTMLResponse(content=content)


@app.get("/unified", response_class=HTMLResponse)
async def unified():
    html_path = os.path.join(os.path.dirname(__file__), "unified.html")
    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()
    return HTMLResponse(content=content)


# ===== 启动 =====

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="启动交易面板")
    parser.add_argument("--port", type=int, default=8765, help="监听端口")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="监听地址")
    args = parser.parse_args()

    print(f"""
╔══════════════════════════════════╗
║   📊 交易面板已启动               ║
║   地址: http://{args.host}:{args.port}  ║
╚══════════════════════════════════╝
""")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
