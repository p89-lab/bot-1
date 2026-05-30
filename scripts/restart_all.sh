#!/bin/bash
# 安全重启：先停引擎和面板
echo "=== 停服务 ==="
sudo systemctl stop trading-engine 2>/dev/null || true
sleep 2
# 找到面板PID（排除自身）
PANEL_PID=$(pgrep -f "server.py" | grep -v $$ || true)
if [ -n "$PANEL_PID" ]; then
    kill $PANEL_PID 2>/dev/null || true
    echo "已停面板 PID=$PANEL_PID"
fi
sleep 1
echo "=== 启动面板 ==="
cd /home/ubuntu/crypto-trading-bot
nohup python3 -m uvicorn dashboard.server:app --host 0.0.0.0 --port 8765 --log-level info > /tmp/panel.log 2>&1 &
echo "面板PID: $!"
sleep 2
echo "=== 启动引擎 ==="
sudo systemctl start trading-engine
sleep 1
echo "=== 状态 ==="
sudo systemctl status trading-engine --no-pager | grep Active
echo "面板进程: $(pgrep -f 'server.py' | head -3)"
echo "✅ 完成"
