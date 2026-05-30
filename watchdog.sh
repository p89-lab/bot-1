#!/bin/bash
# ==============================================================
# shi里淘金 · 看门狗监控脚本
# 每2分钟检查一次，监控引擎、面板、网络、余额
# 异常自动修复 + 告警
# ==============================================================

set -e

BASE_DIR="/home/ubuntu/crypto-trading-bot"
LOG_FILE="$BASE_DIR/logs/watchdog.log"
ENGINE_LOG="$BASE_DIR/logs/live_trading.log"
VENV="$BASE_DIR/venv"
ALERT_LOG="$BASE_DIR/logs/alerts.log"
TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')

mkdir -p "$BASE_DIR/logs"

log() {
    echo "[$TIMESTAMP] $1" >> "$LOG_FILE"
}

alert() {
    echo "[$TIMESTAMP] ⚠️ $1" >> "$ALERT_LOG"
    echo "[$TIMESTAMP] ⚠️ $1"
}

# ============ 1. 检查交易引擎 ============
ENGINE_PID=$(ps aux | grep "main.py --live" | grep -v grep | awk '{print $2}')
if [ -z "$ENGINE_PID" ]; then
    alert "交易引擎已停止！正在重启..."
    cd "$BASE_DIR"
    nohup "$VENV/bin/python3" -u main.py --live > "$ENGINE_LOG" 2>&1 &
    ENGINE_PID=$!
    sleep 3
    if kill -0 $ENGINE_PID 2>/dev/null; then
        log "✅ 交易引擎重启成功 (PID: $ENGINE_PID)"
    else
        alert "❌ 交易引擎重启失败！"
    fi
else
    # 检查是否卡死（日志超过5分钟没更新）
    LAST_MOD=$(stat -c %Y "$ENGINE_LOG" 2>/dev/null || echo 0)
    NOW=$(date +%s)
    AGE=$((NOW - LAST_MOD))
    if [ $AGE -gt 300 ]; then
        alert "交易引擎疑似卡死（日志${AGE}秒未更新），正在重启..."
        kill -9 $ENGINE_PID 2>/dev/null
        sleep 2
        cd "$BASE_DIR"
        nohup "$VENV/bin/python3" -u main.py --live > "$ENGINE_LOG" 2>&1 &
        log "✅ 交易引擎已强制重启"
    else
        log "✅ 交易引擎运行正常 (PID: $ENGINE_PID, 日志${AGE}秒前更新)"
    fi
fi

# ============ 2. 检查面板 (FastAPI) ============
PANEL_PID=$(ps aux | grep "dashboard/server.py\|uvicorn.*dashboard" | grep -v grep | awk '{print $2}')
PANEL_HTTP=$(curl -s -o /dev/null -w "%{http_code}" --connect-timeout 5 http://localhost:8765/ 2>/dev/null)

if [ "$PANEL_HTTP" != "200" ] || [ -z "$PANEL_PID" ]; then
    alert "面板异常 (HTTP: $PANEL_HTTP)！正在重启..."
    kill -9 $PANEL_PID 2>/dev/null
    sleep 1
    cd "$BASE_DIR"
    nohup "$VENV/bin/python3" -u dashboard/server.py > "$BASE_DIR/logs/dashboard.log" 2>&1 &
    log "✅ 面板已重启"
else
    log "✅ 面板运行正常 (PID: $PANEL_PID, HTTP: $PANEL_HTTP)"
fi

# ============ 3. 检查币安API连接 ============
API_OK=$(cd "$BASE_DIR" && "$VENV/bin/python3" -c "
import asyncio, os, sys
from dotenv import load_dotenv
load_dotenv()
import ccxt.async_support as ccxt

async def check():
    try:
        ex = ccxt.binanceusdm({
            'apiKey': os.getenv('BINANCE_API_KEY'),
            'secret': os.getenv('BINANCE_SECRET_KEY'),
            'enableRateLimit': True,
            'options': {'defaultType': 'future', 'adjustForTimeDifference': True},
        })
        b = await ex.fetch_balance()
        usdt = b.get('USDT', {})
        total = usdt.get('total', 0)
        free = usdt.get('free', 0)
        await ex.close()
        print(f'OK|{total:.2f}|{free:.2f}')
    except Exception as e:
        print(f'FAIL|{str(e)[:80]}')

print(asyncio.run(check()))
" 2>/dev/null)

if echo "$API_OK" | grep -q "^OK"; then
    BALANCE=$(echo "$API_OK" | cut -d'|' -f2)
    FREE=$(echo "$API_OK" | cut -d'|' -f3)
    log "✅ 币安API连接正常 | 余额: $BALANCE USDT | 可用: $FREE USDT"
    
    # 余额告警（低于10U报警）
    BAL_INT=$(echo "$BALANCE" | cut -d'.' -f1)
    if [ "$BAL_INT" -lt 10 ] 2>/dev/null; then
        alert "⚠️ 余额不足: $BALANCE USDT！"
    fi
else
    alert "❌ 币安API连接异常: $API_OK"
fi

# ============ 4. 检查磁盘空间 ============
DISK_USAGE=$(df /home/ubuntu | tail -1 | awk '{print $5}' | sed 's/%//')
if [ "$DISK_USAGE" -gt 85 ]; then
    alert "⚠️ 磁盘使用率已达 ${DISK_USAGE}%，建议清理！"
else
    log "✅ 磁盘使用率: ${DISK_USAGE}%"
fi

# ============ 5. 日志轮转（超过100MB自动归档） ============
for f in "$ENGINE_LOG" "$BASE_DIR/logs/dashboard.log"; do
    if [ -f "$f" ]; then
        SIZE=$(stat -c%s "$f" 2>/dev/null || echo 0)
        if [ "$SIZE" -gt 104857600 ]; then  # 100MB
            gzip -c "$f" > "${f}.$(date +%Y%m%d).gz"
            > "$f"
            log "✅ 日志轮转完成: $(basename $f)"
        fi
    fi
done

echo "[$TIMESTAMP] 看门狗检查完成" >> "$LOG_FILE"
