#!/bin/bash
cd /home/ubuntu/crypto-trading-bot
source venv/bin/activate
export PYTHONUNBUFFERED=1
python3 -u scripts/backtest_v3.py > /home/ubuntu/crypto-trading-bot/backtest_v3_result.txt 2>&1
