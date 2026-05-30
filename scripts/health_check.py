#!/usr/bin/env python3
"""
系统健康检查 — 每10分钟运行一次
- 检查主账户+子账户引擎/看门狗/面板进程
- 检查日志更新和近期错误
- 检查账户余额和持仓数
- ⚠️ 不再包含止盈止损自愈（已统一到watchdog_daemon.py）
"""
import os, sys, time, subprocess, json, sqlite3
from datetime import datetime

BASE = "/home/ubuntu/crypto-trading-bot"
SUB_BASE = "/home/ubuntu/crypto-trading-bot-sub"
LOG_FILE = f"{BASE}/logs/live_trading.log"
SUB_LOG_FILE = f"{SUB_BASE}/logs/live_trading.log"
ALERT_FILE = f"{BASE}/logs/health_alerts.log"


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(ALERT_FILE, "a") as f:
        f.write(f"[{ts}] {msg}\n")


def check_process(name_pattern):
    """检查进程是否存在"""
    r = subprocess.run(["pgrep", "-f", name_pattern], capture_output=True, text=True)
    return r.returncode == 0


def check_log_age(path):
    """检查日志是否在正常更新"""
    if not os.path.exists(path):
        return False, "日志文件不存在"
    age = time.time() - os.path.getmtime(path)
    return age < 300, f"日志{int(age)}秒未更新"


def check_recent_errors(path):
    """检查最近50行是否有429或异常"""
    if not os.path.exists(path):
        return False, []
    errors = []
    try:
        r = subprocess.run(["tail", "-50", path], capture_output=True, text=True)
        for line in r.stdout.split("\n"):
            if "429" in line or "Too Many" in line:
                errors.append("API限频429")
            elif "异常" in line or "Traceback" in line:
                errors.append("运行异常")
    except:
        pass
    return len(errors) == 0, errors[:3]


def check_balance(db_path):
    """检查账户余额（通过数据库最新快照）"""
    try:
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT balance FROM balance_snapshots ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        if row:
            return True, row[0]
        return False, 0
    except:
        return False, 0


def get_open_positions(db_path):
    """获取当前持仓数"""
    try:
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT COUNT(*) FROM trades WHERE status='open'").fetchone()
        conn.close()
        return row[0] if row else 0
    except:
        return -1


def main():
    issues = []

    # ===== 主账户 =====
    # 1. 检查引擎进程
    if not check_process("main.py --live"):
        issues.append("❌ [主账户] 交易引擎未运行")

    # 2. 检查看门狗
    if not check_process("watchdog_daemon"):
        issues.append("❌ 看门狗未运行")

    # 3. 检查面板
    if not check_process("dashboard.server:app"):
        issues.append("❌ 可视化面板未运行")

    # 4. 检查日志更新
    ok, msg = check_log_age(LOG_FILE)
    if not ok:
        issues.append(f"⚠️ [主账户] {msg}")

    # 5. 检查最近错误
    ok, errors = check_recent_errors(LOG_FILE)
    if not ok:
        for e in errors:
            issues.append(f"⚠️ [主账户] 最近发现: {e}")

    # 6. 获取持仓数
    positions = get_open_positions(f"{BASE}/trading_data.db")

    # 7. 获取余额
    _, balance = check_balance(f"{BASE}/trading_data.db")

    # ===== 子账户 V5 =====
    v5_issues = []
    v5_positions = 0
    v5_balance = 0

    ok, msg = check_log_age(SUB_LOG_FILE)
    if not ok:
        v5_issues.append(f"⚠️ [V5] {msg}")

    ok, errors = check_recent_errors(SUB_LOG_FILE)
    if not ok:
        for e in errors:
            v5_issues.append(f"⚠️ [V5] 最近发现: {e}")

    v5_positions = get_open_positions(f"{SUB_BASE}/trading_data.db")
    _, v5_balance = check_balance(f"{SUB_BASE}/trading_data.db")

    # 输出结果
    lines = []

    if issues or v5_issues:
        for i in issues:
            lines.append(i)
        for i in v5_issues:
            lines.append(i)
        lines.append(f"📊 主账户 | 持仓{positions}个 | 余额${balance:.0f}")
        lines.append(f"📊 子账户V5 | 持仓{v5_positions}个 | 余额${v5_balance:.0f}")

        for issue in issues + v5_issues:
            log(f"[ALERT] {issue}")
        log(f"主账户: {len(issues)}个问题,{positions}持仓,${balance:.0f} | V5: {len(v5_issues)}个问题,{v5_positions}持仓,${v5_balance:.0f}")

    if lines:
        print("\n".join(lines))
    # 一切正常时静默（cron友好）


if __name__ == "__main__":
    main()
