#!/bin/bash
cd ~/crypto-trading-bot
source venv/bin/activate
python3 -u main.py --live > logs/live_trading.log 2>&1
