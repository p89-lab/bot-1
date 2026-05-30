#!/usr/bin/env python3
"""验证配置"""
import sys
sys.path.insert(0, '/home/ubuntu/crypto-trading-bot')
from src.config import Config
print('✅ API Key:', Config.BINANCE_API_KEY[:12] + '...')
print('✅ Secret Key:', Config.BINANCE_SECRET_KEY[:8] + '...')
print(f'✅ 模式: {"测试网" if Config.TESTNET else "主网"}')

# 清除测试数据
from src.data_store import store
c = store._get_conn()
for t in ['trades','balance_snapshots','signals','system_logs','daily_summary']:
    c.execute(f'DELETE FROM {t}')
c.commit()
print('✅ 测试数据已清除')
print('✅ 配置完成，可以启动了！')
