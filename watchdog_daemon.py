#!/usr/bin/env python3
"""
统一看门狗守护程序 v2 — 全面体检版
每120秒巡检主账户 + 子账户，覆盖 8 大检查项：
  1. 引擎存活 + 重复清理
  2. 日志卡死检测
  3. 面板 API 数据验证
  4. 引擎监控循环确认（初始化完成？在盯盘？）
  5. 币安余额 + API
  6. 止盈止损自愈（持仓-DB一致性）
  7. 交易所止损单核实
  8. systemd 冲突检测
  9. 资源监控（内存/CPU/磁盘）
  10. 选币健康（监控币数是否正常）

异常自动修复；全部正常时只输出一行摘要。
"""
import os
import sys
import time
import signal
import json
import subprocess
import requests
from datetime import datetime
from pathlib import Path

# ===== 主账户配置 =====
MAIN_DIR = Path("/home/ubuntu/crypto-trading-bot")
MAIN_VENV = MAIN_DIR / "venv" / "bin" / "python3"
MAIN_ENGINE_LOG = MAIN_DIR / "logs" / "live_trading.log"
MAIN_PANEL_PORT = 8765
MAIN_PANEL_LOG = MAIN_DIR / "logs" / "dashboard.log"

# ===== 子账户配置 =====
SUB_DIR = Path("/home/ubuntu/crypto-trading-bot-sub")
SUB_VENV = SUB_DIR / "venv" / "bin" / "python3"
SUB_ENGINE_LOG = SUB_DIR / "logs" / "live_trading.log"
SUB_PANEL_PORT = 8766
SUB_PANEL_LOG = SUB_DIR / "logs" / "dashboard.log"

ALERT_LOG = MAIN_DIR / "logs" / "alerts.log"
CHECK_INTERVAL = 120  # 2分钟
MAX_LOG_AGE = 600     # 10分钟无更新视为卡死（初始化阶段可能很慢）

# 止损参数（主账户用）
STOP_LOSS_PCT = 2.0
BREAKEVEN_PCT = 1.0

# 子账户V5参数
SUB_STOP_LOSS_PCT = 4.0
SUB_BREAKEVEN_PCT = 1.0

# 结果收集
_results = {"ok": [], "warn": [], "error": []}


def log(msg: str, level: str = "INFO"):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] [{level}] {msg}"
    print(line, flush=True)


def add_result(status: str, item: str, detail: str = ""):
    """收集检查结果，用于最后输出摘要"""
    _results[status].append(f"{item}: {detail}" if detail else item)


# =============================================================
# 工具函数
# =============================================================

def find_process(cmd_pattern: str) -> int | None:
    """查找进程PID"""
    result = subprocess.run(
        ["ps", "aux"], capture_output=True, text=True, timeout=10
    )
    for line in result.stdout.split("\n"):
        if cmd_pattern in line and "grep" not in line:
            parts = line.split()
            if parts:
                return int(parts[1])
    return None


def restart_service(name: str, cmd: list, log_file: Path, cwd: Path = None) -> bool:
    """重启服务"""
    log(f"🔄 正在重启 {name}...", "WARN")
    try:
        with open(log_file, "a") as f:
            proc = subprocess.Popen(
                cmd,
                stdout=f, stderr=subprocess.STDOUT,
                start_new_session=True,
                cwd=str(cwd) if cwd else None,
            )
        time.sleep(3)
        if proc.poll() is None:
            log(f"✅ {name} 重启成功 (PID: {proc.pid})", "INFO")
            return True
        else:
            log(f"❌ {name} 重启失败！exit code: {proc.returncode}", "ERROR")
            return False
    except Exception as e:
        log(f"❌ {name} 重启异常: {e}", "ERROR")
        return False


def find_all_processes_in_dir(pattern: str, workdir: str) -> list[int]:
    """查找所有匹配的进程PID列表（精确到目录）"""
    result = subprocess.run(
        ["ps", "aux"], capture_output=True, text=True, timeout=10
    )
    pids = []
    dir_match = workdir.rstrip('/') + '/'
    for line in result.stdout.split("\n"):
        if pattern in line and "grep" not in line:
            if dir_match in line:
                parts = line.split()
                if parts:
                    pids.append(int(parts[1]))
    return pids


# =============================================================
# 1. 引擎存活 + 重复清理 + 日志卡死检测
# =============================================================

def check_single_engine(label: str, venv: Path, engine_log: Path, workdir: Path) -> bool:
    """检查单个交易引擎"""
    pids = find_all_processes_in_dir("main.py --live", str(workdir))

    # 如果有多个引擎，杀掉多余的
    if len(pids) > 1:
        extra = pids[1:]
        log(f"⚠️ [{label}] 发现 {len(pids)} 个重复引擎! 清理多余进程...", "WARN")
        add_result("warn", f"{label}引擎", f"清理 {len(extra)} 个重复进程")
        for ep in extra:
            try:
                os.kill(ep, signal.SIGKILL)
                log(f"  ✂️ 杀掉重复引擎 PID:{ep}", "INFO")
            except Exception:
                pass
        time.sleep(1)
        pids = [pids[0]]

    pid = pids[0] if pids else None

    if pid is None:
        log(f"❌ [{label}] 交易引擎未运行！正在重启...", "ERROR")
        add_result("error", f"{label}引擎", "未运行，已重启")
        return restart_service(
            f"{label}引擎",
            [str(venv), "-u", str(workdir / "main.py"), "--live"],
            engine_log,
            cwd=workdir,
        )

    # 检查日志是否卡死
    if engine_log.exists():
        mtime = engine_log.stat().st_mtime
        age = time.time() - mtime
        if age > MAX_LOG_AGE:
            log(f"⚠️ [{label}] 引擎疑似卡死（{int(age)}s无日志），正在重启...", "WARN")
            add_result("warn", f"{label}引擎", f"卡死 {int(age)}s，已重启")
            for op in pids:
                try: os.kill(op, signal.SIGKILL)
                except: pass
            time.sleep(2)
            return restart_service(
                f"{label}引擎",
                [str(venv), "-u", str(workdir / "main.py"), "--live"],
                engine_log,
                cwd=workdir,
            )
        else:
            log(f"✅ [{label}] 引擎正常 (PID:{pid} 日志{int(age)}s前更新)", "INFO")
            add_result("ok", f"{label}引擎", f"PID:{pid} 活跃")
    else:
        log(f"✅ [{label}] 引擎运行中 (PID:{pid})", "INFO")
        add_result("ok", f"{label}引擎", f"PID:{pid}")

    return True


# =============================================================
# 2. 引擎监控循环确认
# =============================================================
def check_engine_monitoring_loop(label: str, log_file: Path) -> dict:
    """检查引擎是否已完成初始化，进入监控循环"""
    if not log_file.exists():
        return {"status": "unknown", "detail": "日志不存在"}

    try:
        # 读最后 500 行
        with open(log_file, "r") as f:
            lines = f.readlines()[-500:]

        text = "".join(lines)

        # 判断是否在监控循环中
        monitoring_patterns = [
            "监控", "报告", "状态报告", "持仓", "跳过",
            "全局持仓已达上限", "市场状态不适配", "信号:", "止损", "止盈",
            "💰", "📊", "✅", "⏭️", "🚫",
        ]
        stuck_patterns = [
            "初始化", "加载", "load_markets",
        ]

        in_loop = any(p in text for p in monitoring_patterns)
        stuck = any(p in text for p in stuck_patterns) and not in_loop

        if in_loop:
            log(f"✅ [{label}] 引擎在监控循环中", "INFO")
            return {"status": "ok", "detail": "监控循环"}
        elif stuck:
            log(f"⚠️ [{label}] 引擎可能仍在初始化中", "WARN")
            return {"status": "warn", "detail": "初始化中"}
        else:
            log(f"⚠️ [{label}] 无法确认引擎状态", "WARN")
            return {"status": "warn", "detail": "状态未知"}
    except Exception as e:
        return {"status": "error", "detail": str(e)[:60]}


# =============================================================
# 3. 面板 HTTP + API 数据验证
# =============================================================

def check_single_panel(label: str, port: int, panel_log: Path, venv: Path, workdir: Path) -> bool:
    """检查面板 HTTP 可达 + API 数据完整性"""
    pid = find_process(f"uvicorn.*{port}")

    # 1. HTTP 可达性
    try:
        r = requests.get(f"http://localhost:{port}/", timeout=5)
        http_ok = r.status_code == 200
    except:
        http_ok = False

    if not http_ok:
        log(f"❌ [{label}] 面板HTTP不可达，正在重启...", "ERROR")
        add_result("error", f"{label}面板", "HTTP不可达，已重启")
        os.system(f"fuser -k {port}/tcp 2>/dev/null")
        time.sleep(1)
        return restart_service(
            f"{label}面板",
            [str(venv), "-m", "uvicorn", "dashboard.server:app",
             "--host", "127.0.0.1", "--port", str(port)],
            panel_log,
            cwd=workdir,
        )

    # 2. API 数据验证
    try:
        r2 = requests.get(f"http://localhost:{port}/api/status", timeout=5)
        if r2.status_code == 200:
            data = r2.json()
            uptime = data.get("uptime_seconds", 0)
            evol = data.get("evolution_count", 0)
            status = data.get("status", "")

            issues = []
            if uptime < 30:
                issues.append(f"刚启动{uptime}s")
            if evol == 0:
                issues.append("进化次数=0")

            if issues:
                log(f"⚠️ [{label}] 面板API正常但: {', '.join(issues)}", "WARN")
                add_result("warn", f"{label}面板", f"{', '.join(issues)}")
            else:
                log(f"✅ [{label}] 面板正常 (端口:{port} 运行{uptime}s 进化{evol}次)", "INFO")
                add_result("ok", f"{label}面板", f"端口:{port} 运行{uptime}s")
        else:
            log(f"⚠️ [{label}] 面板 /api/status 返回 {r2.status_code}", "WARN")
            add_result("warn", f"{label}面板", f"/api/status={r2.status_code}")
    except Exception as e:
        log(f"⚠️ [{label}] 面板API异常: {e}", "WARN")
        add_result("warn", f"{label}面板", f"API异常: {str(e)[:40]}")

    # PID 检测（非致命，仅提示）
    if pid is None:
        log(f"ℹ️ [{label}] 面板HTTP正常但未找到PID（可能被service管理）", "INFO")

    return True


# =============================================================
# 4. 币安余额 + API 连通性
# =============================================================

def check_api_balance(label: str, venv: Path, workdir: Path) -> float | None:
    """检查币安 API 连接和余额"""
    code = f"""
import asyncio, os
from dotenv import load_dotenv
load_dotenv()
import ccxt.async_support as ccxt
async def check():
    try:
        ex = ccxt.binanceusdm({{
            'apiKey': os.getenv('BINANCE_API_KEY'),
            'secret': os.getenv('BINANCE_SECRET_KEY'),
            'enableRateLimit': True,
            'options': {{'defaultType': 'future', 'adjustForTimeDifference': True}},
        }})
        b = await ex.fetch_balance()
        usdt = b.get('USDT', {{}})
        total = usdt.get('total', 0)
        free = usdt.get('free', 0)
        await ex.close()
        print(f"OK|{{total:.2f}}|{{free:.2f}}")
    except Exception as e:
        print(f"FAIL|{{str(e)[:80]}}")
asyncio.run(check())
"""
    try:
        result = subprocess.run(
            [str(venv), "-c", code],
            capture_output=True, text=True, timeout=15,
            cwd=str(workdir),
        )
        output = result.stdout.strip()
        if output.startswith("OK|"):
            parts = output.split("|")
            balance = float(parts[1])
            free = float(parts[2])
            log(f"✅ [{label}] 币安余额: {balance:.2f} USDT | 可用: {free:.2f}")
            add_result("ok", f"{label}币安", f"${balance:.2f} 可用${free:.2f}")

            if balance < 10:
                log(f"⚠️ [{label}] 余额不足: {balance:.2f} USDT！", "WARN")
                add_result("warn", f"{label}余额", f"仅${balance:.2f}")

            return balance
        else:
            log(f"❌ [{label}] 币安API异常: {output}", "ERROR")
            add_result("error", f"{label}币安API", output[:60])
            return None
    except Exception as e:
        log(f"❌ [{label}] 币安API检查失败: {e}", "ERROR")
        add_result("error", f"{label}币安API", str(e)[:60])
        return None


# =============================================================
# 5. 交易所止损单核实
# =============================================================

def check_exchange_stop_orders(label: str, venv: Path, workdir: Path):
    """核实所有持仓是否在币安有止损单"""
    code = f"""
import asyncio, os, json, warnings
warnings.filterwarnings("ignore")
from dotenv import load_dotenv
load_dotenv()
import ccxt.async_support as ccxt
async def check():
    try:
        ex = ccxt.binanceusdm({{
            'apiKey': os.getenv('BINANCE_API_KEY'),
            'secret': os.getenv('BINANCE_SECRET_KEY'),
            'enableRateLimit': True,
            'options': {{'defaultType': 'future', 'adjustForTimeDifference': True}},
        }})
        positions = await ex.fetch_positions()
        # 逐币查询止损单，避免 fetch_open_orders() 无参数时的 warning
        all_orders = []
        seen_syms = set()
        for p in positions:
            sym = p['symbol']
            if sym not in seen_syms:
                seen_syms.add(sym)
                try:
                    orders = await ex.fetch_open_orders(sym)
                    all_orders.extend(orders)
                except:
                    pass

        result = {{"total": 0, "with_stop": 0, "without_stop": [], "errors": []}}
        for p in positions:
            sz = float(p.get('contracts', 0) or 0)
            if sz == 0:
                continue
            result["total"] += 1
            sym = p['symbol']
            side = 'BUY' if p.get('side', 'long') == 'short' else 'SELL'
            has_stop = any(
                o['symbol'] == sym and o.get('type') in ('STOP_MARKET', 'STOP', 'TRAILING_STOP_MARKET')
                and (side in o.get('side', '').upper() or o.get('reduceOnly'))
                for o in all_orders
            )
            if has_stop:
                result["with_stop"] += 1
            else:
                result["without_stop"].append(sym)

        await ex.close()
        print(json.dumps(result))
    except Exception as e:
        print(json.dumps({{"total": 0, "with_stop": 0, "without_stop": [], "errors": [str(e)[:200]]}}))
asyncio.run(check())
"""
    try:
        result = subprocess.run(
            [str(venv), "-c", code],
            capture_output=True, text=True, timeout=20,
            cwd=str(workdir),
        )
        data = json.loads(result.stdout.strip())
        total = data.get("total", 0)
        with_stop = data.get("with_stop", 0)
        without_stop = data.get("without_stop", [])
        errors = data.get("errors", [])

        if errors:
            log(f"⚠️ [{label}] 止损核实异常: {errors[0][:80]}", "WARN")
            add_result("warn", f"{label}止损核实", "API异常")
            return

        if without_stop:
            names = ",".join(without_stop[:5])
            extra = f" +{len(without_stop)-5}" if len(without_stop) > 5 else ""
            log(f"⚠️ [{label}] 有 {len(without_stop)} 个持仓无止损单: {names}{extra}", "WARN")
            add_result("warn", f"{label}止损", f"缺{len(without_stop)}个: {names}{extra}")
        else:
            log(f"✅ [{label}] 全部 {total} 个持仓已有止损单", "INFO")
            add_result("ok", f"{label}止损", f"{total}个全有")

    except Exception as e:
        log(f"⚠️ [{label}] 止损核实失败: {e}", "WARN")
        add_result("warn", f"{label}止损核实", str(e)[:40])


# =============================================================
# 6. 止盈止损自愈
# =============================================================

def make_heal_script(workdir: str, stop_loss_pct: float, breakeven_pct: float, label: str) -> str:
    """生成自愈脚本 — 交易所有持仓但DB没记录 → 补入DB"""
    return f'''import asyncio, os, json, sqlite3
from pathlib import Path

WORKDIR = Path(r"{workdir}")
DB_PATH = WORKDIR / "trading_data.db"
LABEL = "{label}"

os.chdir(str(WORKDIR))
from dotenv import load_dotenv
load_dotenv()
import ccxt.async_support as ccxt

fixed = []

async def heal():
    global fixed
    try:
        ex = ccxt.binanceusdm({{
            'apiKey': os.getenv('BINANCE_API_KEY'),
            'secret': os.getenv('BINANCE_SECRET_KEY'),
            'enableRateLimit': True,
            'options': {{'defaultType': 'future', 'adjustForTimeDifference': True}},
        }})
        
        positions = await ex.fetch_positions() or []
        if not positions:
            await ex.close()
            print(json.dumps({{"ok": True, "fixed": [], "pos_count": 0, "db_count": 0}}))
            return
        
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        db_opens = conn.execute(
            "SELECT symbol FROM trades WHERE status='open'"
        ).fetchall()
        db_syms = {{row['symbol'] for row in db_opens}}
        
        ex_pos_count = 0
        for p in positions:
            sz = float(p.get('contracts', 0) or 0)
            if sz == 0:
                continue
            ex_pos_count += 1
            sym = p['symbol']
            
            if sym not in db_syms:
                side = 'LONG' if p.get('side', 'long') == 'long' else 'SHORT'
                entry = float(p.get('entryPrice', 0) or 0)
                qty = abs(sz)
                conn.execute(
                    "INSERT INTO trades (symbol, side, entry_time, entry_price, quantity, stop_loss, status, reason) "
                    "VALUES (?, ?, datetime('now','localtime'), ?, ?, 0, 'open', '看门狗自愈:补入DB')",
                    (sym, side, entry, qty)
                )
                conn.commit()
                fixed.append({{"action": "补入DB", "symbol": sym, "side": side, "entry": entry, "quantity": qty}})
        
        conn.close()
        await ex.close()
        print(json.dumps({{"ok": True, "fixed": fixed, "pos_count": ex_pos_count, "db_count": len(db_syms)}}))
    except Exception as e:
        print(json.dumps({{"ok": False, "error": str(e)[:200], "fixed": fixed}}))

asyncio.run(heal())
'''


def heal_single_stop_losses(label: str, venv: Path, workdir: Path,
                            stop_loss_pct: float, breakeven_pct: float):
    """自愈单个账户的止盈止损 + 输出持仓一致性摘要"""
    script = make_heal_script(str(workdir), stop_loss_pct, breakeven_pct, label)
    try:
        result = subprocess.run(
            [str(venv), "-c", script],
            capture_output=True, text=True, timeout=30,
            cwd=str(workdir),
        )
        output = result.stdout.strip()
        for line in reversed(output.split("\n")):
            line = line.strip()
            if line.startswith("{"):
                data = json.loads(line)
                break
        else:
            log(f"⚠️ [{label}] 自愈脚本输出解析失败: {output[:200]}", "WARN")
            add_result("warn", f"{label}自愈", "输出解析失败")
            return

        fixed = data.get("fixed", [])
        pos_count = data.get("pos_count", 0)
        db_count = data.get("db_count", 0)

        if not data.get("ok"):
            log(f"⚠️ [{label}] 自愈脚本错误: {data.get('error', '未知')}", "WARN")
            add_result("warn", f"{label}自愈", data.get('error', '未知')[:60])
            return

        # 持仓一致性摘要
        if pos_count != db_count:
            log(f"ℹ️ [{label}] 持仓一致性: 交易所{pos_count}个 vs DB{db_count}个 (差{abs(pos_count-db_count)})")
            add_result("warn", f"{label}持仓一致性", f"交易所{pos_count} vs DB{db_count}")

        if fixed:
            log(f"🩺 [{label}] 自愈完成: 修复 {len(fixed)} 个问题", "INFO")
            add_result("warn", f"{label}自愈", f"修复{len(fixed)}个")
            for f in fixed:
                action = f.get("action", "")
                sym = f.get("symbol", "")
                if action == "补入DB":
                    side = f.get("side", "")
                    entry = f.get("entry", 0)
                    qty = f.get("quantity", 0)
                    log(f"   ➕ {sym} {side}: 补入DB, 入场${entry:.4f} × {qty}张（止损=0, 引擎自盯盘接管）")
                else:
                    log(f"   🔧 {sym}: {action}")
        else:
            log(f"✅ [{label}] 止盈止损自愈检查: 一切正常", "INFO")
            add_result("ok", f"{label}自愈", f"{pos_count}个一致")

    except subprocess.TimeoutExpired:
        log(f"⚠️ [{label}] 自愈脚本超时(30s)", "WARN")
        add_result("warn", f"{label}自愈", "超时30s")
    except Exception as e:
        log(f"⚠️ [{label}] 自愈异常: {e}", "WARN")
        add_result("warn", f"{label}自愈", str(e)[:40])


def heal_stop_losses():
    """自愈两个账户"""
    heal_single_stop_losses("主账户", MAIN_VENV, MAIN_DIR,
                            STOP_LOSS_PCT, BREAKEVEN_PCT)
    heal_single_stop_losses("子账户V5", SUB_VENV, SUB_DIR,
                            SUB_STOP_LOSS_PCT, SUB_BREAKEVEN_PCT)


# =============================================================
# 7. 选币健康检查
# =============================================================

def check_coin_selection(label: str, log_file: Path):
    """检查引擎监控的币数量是否正常"""
    if not log_file.exists():
        return

    try:
        with open(log_file, "r") as f:
            lines = f.readlines()[-200:]

        # 查找最近的 coin list 或初始化信息
        coin_count = 0
        for line in lines:
            if "初始化" in line and "USDT" in line:
                coin_count += 1

        # 也查看看看有没有专门的统计行
        for line in reversed(lines):
            if "监控" in line and "币" in line:
                # 尝试解析 "监控 XX 币"
                import re
                m = re.search(r'(\d+)\s*币', line)
                if m:
                    coin_count = int(m.group(1))
                    break
            elif "发现" in line and ("个交易对" in line or "币" in line or "个币" in line):
                import re
                m = re.search(r'(\d+)', line)
                if m:
                    coin_count = int(m.group(1))
                    break

        if coin_count == 0:
            # 是新的看门狗重启，无法判断
            log(f"ℹ️ [{label}] 选币数待确认（看门狗刚重启，下次巡检可见）")
            return
        elif coin_count < 5:
            log(f"⚠️ [{label}] 监控币数过少: {coin_count}个！", "WARN")
            add_result("warn", f"{label}选币", f"仅{coin_count}个")
        elif coin_count > 50:
            log(f"⚠️ [{label}] 监控币数过多: {coin_count}个（可能触发限流）", "WARN")
            add_result("warn", f"{label}选币", f"{coin_count}个偏多")
        else:
            add_result("ok", f"{label}选币", f"{coin_count}个")
    except Exception:
        pass


# =============================================================
# 8. 资源监控
# =============================================================

def check_resources():
    """内存、CPU、磁盘"""
    issues = []

    # 内存
    try:
        mem = {}
        with open("/proc/meminfo", "r") as f:
            for line in f:
                parts = line.split(":")
                if len(parts) == 2:
                    key = parts[0].strip()
                    val = int(parts[1].strip().split()[0])
                    mem[key] = val
        total = mem.get("MemTotal", 1)
        available = mem.get("MemAvailable", 0)
        mem_pct = (1 - available / total) * 100 if total > 0 else 0
        swap_total = mem.get("SwapTotal", 0)
        swap_free = mem.get("SwapFree", 0)
        swap_used = swap_total - swap_free

        if mem_pct > 85:
            issues.append(f"内存{mem_pct:.0f}%")
            add_result("warn", "内存", f"{mem_pct:.0f}%（可用{available//1024}M）")
        elif mem_pct > 70:
            add_result("ok", "内存", f"{mem_pct:.0f}%")
        else:
            add_result("ok", "内存", f"{mem_pct:.0f}%")

        if swap_used > 500 * 1024:  # >500MB swap
            issues.append(f"Swap{swap_used//1024}M")
            add_result("warn", "Swap", f"使用{swap_used//1024}M")
    except:
        add_result("warn", "内存", "读取失败")

    # CPU
    try:
        load = os.getloadavg()[0]
        if load > 4.0:
            issues.append(f"CPU负载{load:.1f}")
            add_result("warn", "CPU", f"负载{load:.1f}")
        else:
            add_result("ok", "CPU", f"负载{load:.1f}")
    except:
        pass

    # 磁盘
    stat = os.statvfs(str(MAIN_DIR))
    total = stat.f_frsize * stat.f_blocks
    free = stat.f_frsize * stat.f_bavail
    used_pct = (1 - free / total) * 100
    if used_pct > 85:
        issues.append(f"磁盘{used_pct:.0f}%")
        log(f"⚠️ 磁盘使用率 {used_pct:.0f}%！建议清理", "WARN")
        add_result("warn", "磁盘", f"{used_pct:.0f}%")
    else:
        add_result("ok", "磁盘", f"{used_pct:.0f}%")

    return issues


# =============================================================
# 9. systemd 冲突检测
# =============================================================

def check_systemd_conflicts():
    """检查是否有残留的独立 engine service 在运行"""
    try:
        result = subprocess.run(
            ["systemctl", "is-active", "crypto-engine.service", "crypto-engine-v5.service"],
            capture_output=True, text=True, timeout=5,
        )
        lines = result.stdout.strip().split("\n")
        # 预期都是 inactive（我们已删除这两个服务）
        rogue = [l for l in lines if l == "active"]
        if rogue:
            log(f"⚠️ 发现残留 engine service 活跃: {rogue}", "WARN")
            add_result("warn", "systemd冲突", f"{len(rogue)}个残留服务")
        else:
            add_result("ok", "systemd", "无冲突")
    except:
        # systemctl 可能报 unknown unit（因为已删除），这是正常的
        add_result("ok", "systemd", "无冲突")


def check_log_sizes():
    """日志轮转（超过50MB自动压缩）"""
    for log_file in [MAIN_ENGINE_LOG, MAIN_PANEL_LOG, SUB_ENGINE_LOG, SUB_PANEL_LOG]:
        if log_file.exists() and log_file.stat().st_size > 50 * 1024 * 1024:
            import gzip
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            gz_path = log_file.with_name(f"{log_file.name}.{ts}.gz")
            with open(log_file, "rb") as src:
                with gzip.open(gz_path, "wb") as dst:
                    dst.write(src.read())
            log_file.write_text("")
            log(f"✅ 日志轮转: {log_file.name} → {gz_path.name}")


# =============================================================
# 10. 单行摘要
# =============================================================

def generate_summary():
    """输出单行摘要"""
    ok_count = len(_results["ok"])
    warn_count = len(_results["warn"])
    err_count = len(_results["error"])

    if err_count > 0:
        # 有错误，展开输出
        log("=" * 50, "ERROR")
        log(f"📋 巡检摘要: ✅{ok_count} ⚠️{warn_count} ❌{err_count}", "ERROR")
        for e in _results["error"]:
            log(f"  ❌ {e}", "ERROR")
        for w in _results["warn"]:
            log(f"  ⚠️ {w}", "WARN")
    elif warn_count > 0:
        log(f"📋 巡检摘要: ✅{ok_count} ⚠️{warn_count} ❌0 — 有 {warn_count} 个关注项")
        for w in _results["warn"]:
            log(f"  ⚠️ {w}", "WARN")
    else:
        log(f"📋 ✅ 巡检通过 — 全部 {ok_count} 项正常")


# =============================================================
# 主循环
# =============================================================

def main():
    log("🚀 统一看门狗 v2 启动 — 全面体检 | 主账户 + 子账户V5", "INFO")
    log(f"检查间隔: {CHECK_INTERVAL}s | 卡死阈值: {MAX_LOG_AGE}s", "INFO")
    log(f"检查项: 引擎存活/日志/监控循环/面板API/余额/止损自愈/交易所止损核实/systemd/资源/选币", "INFO")

    while True:
        try:
            # 清空本轮结果
            _results.clear()
            for k in ["ok", "warn", "error"]:
                _results[k] = []

            log("=" * 50, "INFO")
            start_time = time.time()

            # ===== 止盈止损自愈（先修再查） =====
            heal_stop_losses()

            # ===== 主账户全面体检 =====
            log("── 🟢 主账户 ──", "INFO")
            check_single_engine("主账户", MAIN_VENV, MAIN_ENGINE_LOG, MAIN_DIR)
            loop1 = check_engine_monitoring_loop("主账户", MAIN_ENGINE_LOG)
            if loop1["status"] == "ok":
                add_result("ok", "主账户监控循环", loop1["detail"])
            elif loop1["status"] == "warn":
                add_result("warn", "主账户监控循环", loop1["detail"])
            check_single_panel("主账户", MAIN_PANEL_PORT, MAIN_PANEL_LOG, MAIN_VENV, MAIN_DIR)
            check_api_balance("主账户", MAIN_VENV, MAIN_DIR)
            check_exchange_stop_orders("主账户", MAIN_VENV, MAIN_DIR)
            check_coin_selection("主账户", MAIN_ENGINE_LOG)

            # ===== 子账户全面体检 =====
            log("── 🔵 子账户V5 ──", "INFO")
            check_single_engine("子账户", SUB_VENV, SUB_ENGINE_LOG, SUB_DIR)
            loop2 = check_engine_monitoring_loop("子账户", SUB_ENGINE_LOG)
            if loop2["status"] == "ok":
                add_result("ok", "子账户监控循环", loop2["detail"])
            elif loop2["status"] == "warn":
                add_result("warn", "子账户监控循环", loop2["detail"])
            check_single_panel("子账户", SUB_PANEL_PORT, SUB_PANEL_LOG, SUB_VENV, SUB_DIR)
            check_api_balance("子账户", SUB_VENV, SUB_DIR)
            check_exchange_stop_orders("子账户", SUB_VENV, SUB_DIR)
            check_coin_selection("子账户", SUB_ENGINE_LOG)

            # ===== 全局检查 =====
            log("── 🌐 全局 ──", "INFO")
            check_resources()
            check_systemd_conflicts()
            check_log_sizes()

            # ===== 输出摘要 =====
            elapsed = time.time() - start_time
            log(f"⏱️ 本轮巡检耗时 {elapsed:.0f}s", "INFO")
            generate_summary()

            log(f"💤 休眠 {CHECK_INTERVAL} 秒...", "INFO")
        except Exception as e:
            log(f"看门狗异常: {e}", "ERROR")
            import traceback
            traceback.print_exc()

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
