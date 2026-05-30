#!/bin/bash
cd /home/ubuntu/crypto-trading-bot
source venv/bin/activate
exec python3 -u main.py --live > logs/live_trading.log 2>&1
