#!/usr/bin/env python3
"""
币安自动交易系统 - 主入口

Usage:
    python main.py                # 正常启动
    python main.py --testnet      # 测试网模式（默认）
    python main.py --live         # 主网模式（真实交易）
    python main.py --check        # 仅检查配置和环境
"""
import asyncio
import sys
import os
import fcntl
import signal
from dotenv import load_dotenv

# 加载 .env
load_dotenv()

# ===== PID 锁文件：防止多实例 =====
LOCK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".engine.lock")

def acquire_lock() -> bool:
    """获取进程锁，防止重复启动"""
    global _lock_fd
    _lock_fd = open(LOCK_FILE, "w")
    try:
        fcntl.flock(_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _lock_fd.write(str(os.getpid()))
        _lock_fd.flush()
        return True
    except (IOError, OSError):
        # 锁已被占用，检查进程是否还活着
        try:
            with open(LOCK_FILE) as f:
                old_pid = int(f.read().strip())
            os.kill(old_pid, 0)  # 信号0只检查进程是否存在
            print(f"❌ 引擎已在运行中 (PID: {old_pid})，拒绝重复启动")
            return False
        except (ValueError, ProcessLookupError, FileNotFoundError):
            # 旧进程已死，强制获取锁
            _lock_fd.close()
            _lock_fd = open(LOCK_FILE, "w")
            fcntl.flock(_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _lock_fd.write(str(os.getpid()))
            _lock_fd.flush()
            print(f"⚠️ 清理僵尸锁 (原PID {old_pid} 已不存在)，重新获取锁")
            return True

def release_lock():
    """释放进程锁"""
    try:
        fcntl.flock(_lock_fd, fcntl.LOCK_UN)
        _lock_fd.close()
        os.remove(LOCK_FILE)
    except:
        pass

# ===== 全局抑制 numpy 警告（日志噪音） =====
import warnings
warnings.filterwarnings("ignore")
import numpy as np
np.seterr(all="ignore")

from src.config import Config
from src.engine import TradingEngine


async def check_config():
    """检查配置完整性"""
    print("🔍 系统检查中...\n")

    # 检查 .env 文件
    if not os.path.exists(".env"):
        print("❌ .env 文件不存在！")
        print("   请复制 .env.example 为 .env 并填入配置")
        if not os.path.exists(".env.example"):
            print("   .env.example 也不存在，请重新克隆项目")
        return False

    # 检查 API Key
    missing = Config.validate()
    if missing:
        print(f"❌ 缺少必要配置: {', '.join(missing)}")
        print("   请编辑 .env 文件填入配置")
        return False

    print("✅ API Key 已配置")
    print(f"✅ 交易对: {', '.join(Config.SYMBOLS)}")
    print(f"✅ 杠杆: {Config.LEVERAGE}x")
    print(f"✅ 策略: SuperTrend({Config.SUPERTREND_PERIOD}, {Config.SUPERTREND_MULTIPLIER})")
    print(f"✅ 模式: {'测试网 (无风险)' if Config.TESTNET else '⚠️ 主网 (真实交易)'}")
    print()

    # 检查Telegram配置
    if Config.TELEGRAM_BOT_TOKEN and Config.TELEGRAM_CHAT_ID:
        print("✅ Telegram 告警已配置")
    else:
        print("⚠️ Telegram 未配置，告警仅输出到终端")

    return True


async def main():
    # 获取进程锁
    if not acquire_lock():
        sys.exit(1)

    print("""
╔══════════════════════════════════╗
║     🤖 币圈自动交易系统 v1.0     ║
║     奀奀专属 · 7×24 运行         ║
╚══════════════════════════════════╝
""")

    # 检查参数
    if "--check" in sys.argv:
        await check_config()
        print("\n✅ 检查完成")
        return

    if "--live" in sys.argv:
        Config.TESTNET = False

    # 配置检查
    if not await check_config():
        print("\n❌ 配置不完整，请修复后重试")
        return

    # 启动交易引擎
    engine = TradingEngine()
    try:
        await engine.start()
    except KeyboardInterrupt:
        print("\n\n🛑 收到退出信号...")
    finally:
        await engine.stop()
        release_lock()


if __name__ == "__main__":
    asyncio.run(main())
