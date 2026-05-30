#!/bin/bash
# ============================================
# 币安自动交易系统 - 部署脚本
# 用法: bash deploy.sh
# ============================================

set -e

PROJECT_DIR="$HOME/crypto-trading-bot"
SERVICE_NAME="crypto-trading-bot"

echo "╔══════════════════════════════════════╗"
echo "║   🤖 币安自动交易系统 - 一键部署     ║"
echo "╚══════════════════════════════════════╝"
echo ""

# 检查Python
if ! command -v python3 &>/dev/null; then
    echo "❌ 未安装 Python3，请先安装"
    exit 1
fi
echo "✅ Python3 $(python3 --version | cut -d' ' -f2)"

# 1. 创建 .env 配置
if [ ! -f "$PROJECT_DIR/.env" ]; then
    if [ -f "$PROJECT_DIR/.env.example" ]; then
        cp "$PROJECT_DIR/.env.example" "$PROJECT_DIR/.env"
        echo "📝 已创建 .env 配置文件，请编辑填入API信息"
        echo "   编辑: nano $PROJECT_DIR/.env"
    fi
fi

# 2. 创建日志目录
mkdir -p "$PROJECT_DIR/logs"
echo "✅ 日志目录已创建"

# 3. 安装依赖
echo "📦 安装Python依赖..."
cd "$PROJECT_DIR"
source venv/bin/activate
pip install -r requirements.txt -q
echo "✅ 依赖安装完成"

# 4. 检查配置文件
echo ""
echo "🔍 运行配置检查..."
python3 main.py --check
echo ""

# 5. 部署 systemd 服务
echo "🛠️  部署 systemd 服务..."
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

cat << EOF | sudo tee "$SERVICE_FILE" > /dev/null
[Unit]
Description=币安自动交易系统 (Crypto Trading Bot)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$PROJECT_DIR
Environment=PATH=$PROJECT_DIR/venv/bin:/usr/bin:/bin
ExecStart=$PROJECT_DIR/venv/bin/python3 $PROJECT_DIR/main.py --testnet
Restart=always
RestartSec=30
StandardOutput=append:$PROJECT_DIR/logs/system.log
StandardError=append:$PROJECT_DIR/logs/error.log

# 资源限制
CPUQuota=80%
MemoryMax=1G
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
echo "✅ systemd 服务文件已创建"

echo ""
echo "╔══════════════════════════════════════╗"
echo "║   部署完成！使用以下命令管理服务     ║"
echo "╚══════════════════════════════════════╝"
echo ""
echo "   📋 常用命令:"
echo "      启动服务: sudo systemctl start $SERVICE_NAME"
echo "      停止服务: sudo systemctl stop $SERVICE_NAME"
echo "      查看状态: sudo systemctl status $SERVICE_NAME"
echo "      查看日志: tail -f $PROJECT_DIR/logs/system.log"
echo "      重启服务: sudo systemctl restart $SERVICE_NAME"
echo "      开机自启: sudo systemctl enable $SERVICE_NAME"
echo ""
echo "   ⚙️  配置:"
echo "      编辑配置: nano $PROJECT_DIR/.env"
echo "      检查配置: cd $PROJECT_DIR && python3 main.py --check"
echo ""
echo "   ⚡ 快速启动测试:"
echo "       cd $PROJECT_DIR && python3 main.py --testnet"
echo ""
