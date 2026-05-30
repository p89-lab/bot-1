"""
主交易引擎
- 统筹策略、风控、执行、告警
- 主循环：数据获取 → 策略分析 → 风控检查 → 执行交易 → 告警通知
- 支持多交易对并发运行
"""
import asyncio
import json
import os
import random
import pandas as pd
import time
from datetime import datetime, timedelta
from typing import Optional

from src.config import Config
from src.strategy.supertrend import SuperTrendStrategy, calculate_atr
from src.strategy.atr_breakout import ATRBreakoutStrategy
from src.exchange.binance_client import BinanceClient
from src.risk.risk_manager import RiskManager
from src.alerts.notifier import Notifier
from src.data_store import store as db  # 数据库记录
from src.news.fear_greed import fetch_fear_greed, get_position_multiplier
from src.news.event_calendar import should_pause_trading, check_event_risk
from src.news.news_analyzer import analyze_news, heuristic_analyze


class TradingEngine:
    """主交易引擎"""

    def __init__(self):
        self.client = BinanceClient(testnet=Config.TESTNET)
        self.strategies: dict[str, SuperTrendStrategy | ATRBreakoutStrategy] = {}
        self.risk = RiskManager()
        self.notifier = Notifier()
        self._running = False
        self._tasks = []
        self._start_time = int(time.time())  # 引擎启动时间戳（用于计算运行时长）

        # 交易状态追踪
        self._positions: dict[str, dict] = {}
        self._klines: dict[str, pd.DataFrame] = {}
        self.tradeable_symbols: list[str] = []

        # 余额缓存（共享给所有币，避免每个币单独查）
        self._cached_balance = {"total": 0, "free": 0, "used": 0}
        self._last_balance_time = 0

        # 开仓失败黑名单（防无限重试刷屏）
        self._failed_coins: dict[str, float] = {}
        
        # 开仓前置锁：标记正在开仓的币种，防止 async 并发窗口导致重复开单
        self._opening_lock: set[str] = set()  # symbol -> 失败时间戳

        # 恐惧贪婪指数缓存（每2小时更新一次）
        self._fg_multiplier = 1.0
        self._fg_data = {"value": 50, "label": "中性 😐", "multiplier": 1.0}

        # 🌊 并发限流：最多2个币同时拉K线，双引擎共享IP防限流
        self._ohlcv_semaphore = asyncio.Semaphore(2)

        # 🧠 market_state缓存：5分钟内不重复计算ADX
        self._market_state_cache: dict[str, tuple[float, dict]] = {}  # symbol -> (timestamp, result)

        # 📊 BTC趋势缓存：5分钟有效，用于宏观方向过滤
        self._btc_trend_cache: dict[str, any] = {"state": "unknown", "ts": 0}

        # 📈 SuperTrend 1h 缓存：5分钟有效，用于方向过滤
        self._supertrend_cache: dict[str, tuple[float, int]] = {}  # symbol -> (ts, direction)

        # 初始化策略（在 start() 中动态发现币种后初始化）

        # WebSocket 回调
        self._kline_buffer: dict[str, list] = {}

    async def start(self):
        """启动交易引擎"""
        print(f"\n{'='*50}")
        print(f"🚀 币安自动交易系统启动")
        print(f"   策略: {'ATR突破(14,2.0)' if Config.STRATEGY == 'atr_breakout' else f'SuperTrend({Config.SUPERTREND_PERIOD}, {Config.SUPERTREND_MULTIPLIER})'}")
        print(f"   杠杆: {Config.LEVERAGE}x | 仓位: {Config.POSITION_SIZE_PERCENT}%/笔")
        print(f"   选币: 成交量>{Config.MIN_VOLUME_USD/1e6:.0f}M | ATR<{Config.MAX_ATR_PERCENT}%")
        print(f"   模式: {'🟡 测试网' if Config.TESTNET else '🔴 主网'}")
        print(f"{'='*50}\n")

        await self.notifier.start()
        await self.client.start()

        # 引擎进化计数 +1（每次重启代码后记录进化）
        from src.data_store import store as _store
        evo_count = _store.increment_evolution()
        print("  ⚡ 引擎进化第 {} 次".format(evo_count))
        # 验证DB写入
        import sqlite3
        _conn = sqlite3.connect("trading_data.db")
        _row = _conn.execute("SELECT evolution_count FROM system_status ORDER BY id DESC LIMIT 1").fetchone()
        print("  🔍 DB验证: evolution_count = {}".format(_row[0] if _row else "无记录"))
        _conn.close()

        # 自动发现可交易币种
        self.tradeable_symbols = await self.client.discover_tradeable_coins()
        
        # 添加固定监控列表（不受涨幅榜限制）
        for sym in Config.FIXED_WATCHLIST:
            # 补全永续合约格式
            full_sym = sym if sym.endswith(':USDT') else sym + ':USDT'
            if full_sym not in self.tradeable_symbols:
                self.tradeable_symbols.append(full_sym)
                print(f"  📌 强制添加监控: {full_sym}")
        
        if not self.tradeable_symbols:
            print("❌ 没有找到可交易币种！")
            await self.stop()
            return
        
        # 继承已有持仓（引擎重启后仍能管理已开仓）
        try:
            existing = await self.client._call(self.client.rest.fetch_positions, None, timeout=30) or []
            for p in existing:
                size = float(p.get("contracts", 0) or 0)
                if size != 0:
                    sym = p["symbol"]
                    raw_side = p.get("side", "long")
                    side = "LONG" if raw_side == "long" else "SHORT"
                    entry = float(p.get("entryPrice", 0) or 0)
                    self._positions[sym] = {
                        "symbol": sym,
                        "side": side,
                        "entry_price": entry,
                        "quantity": abs(size),
                        "stop_loss": 0,
                        "trailing_stop": 0,
                        "entry_time": datetime.now() - timedelta(days=30),  # 继承持仓不触发最低持仓保护
                        "mark_price": float(p.get("markPrice", 0) or 0),
                    }
            if self._positions:
                print(f"  📌 继承 {len(self._positions)} 个已有持仓:")
                for s, p in self._positions.items():
                    print(f"    {s} {p['side']} {p['quantity']}张 @${p['entry_price']:.4f}")
                # 🔧 确保持仓币种都在监控列表中（防止ADX/ATR过滤导致丢失）
                added = 0
                for sym in self._positions:
                    if sym not in self.tradeable_symbols:
                        self.tradeable_symbols.append(sym)
                        added += 1
                if added:
                    print(f"  🔧 补充 {added} 个持仓币种到监控列表")
            
            # DB同步：清理幽灵记录 + 同步数量 + 补缺失仓位
            # 【安全防护】若交易所未返回任何持仓数据（API超时/限频），跳过同步
            # 防止误将DB中所有open仓位标记为幽灵清空
            if not self._positions:
                print("  ⚠️ 交易所未返回持仓数据，跳过DB同步（保护现有仓位不被误清）")
            else:
                try:
                    import sqlite3
                    _db_sync_conn = sqlite3.connect("trading_data.db")
                    _ex_symbols = {(sym, p['side'], p['entry_price'], p['quantity']) 
                                  for sym, p in self._positions.items()}
                    
                    # 查DB所有open记录
                    _db_opens = _db_sync_conn.execute(
                        "SELECT id, symbol, side, entry_price, quantity FROM trades WHERE status='open'"
                    ).fetchall()
                    
                    _synced = 0
                    for _row in _db_opens:
                        _id, _sym, _side, _db_entry, _db_qty = _row
                        # 找对应的交易所持仓
                        _match = None
                        for _ex_sym, _ex_side, _ex_entry, _ex_qty in _ex_symbols:
                            if _ex_sym == _sym and _ex_side == _side:
                                _match = (_ex_sym, _ex_side, _ex_entry, _ex_qty)
                                break
                        
                        if _match:
                            # 数量不一致 → 更新DB
                            _ex_qty = _match[3]
                            if abs(_db_qty - _ex_qty) > 0.01:
                                _db_sync_conn.execute(
                                    "UPDATE trades SET quantity=? WHERE id=?", (_ex_qty, _id)
                                )
                                print(f"    🔄 DB同步: {_sym} 数量 {_db_qty:.2f}→{_ex_qty:.2f}")
                                _synced += 1
                        else:
                            # DB有但交易所无 → 幽灵记录，关闭
                            _db_sync_conn.execute(
                                "UPDATE trades SET status='closed', exit_time=datetime('now','localtime'), exit_price=0, pnl=0, reason='启动同步:交易所已无仓位' WHERE id=?",
                                (_id,)
                            )
                            print(f"    🗑️ DB清理幽灵: {_sym} {_side}")
                            _synced += 1
                    
                    # DB无但交易所有 → 补插入
                    for _ex_sym, _ex_side, _ex_entry, _ex_qty in _ex_symbols:
                        _exists = _db_sync_conn.execute(
                            "SELECT id FROM trades WHERE symbol=? AND side=? AND status='open'",
                            (_ex_sym, _ex_side)
                        ).fetchone()
                        if not _exists:
                            _db_sync_conn.execute(
                                "INSERT INTO trades (symbol, side, entry_time, entry_price, quantity, status, reason) VALUES (?, ?, datetime('now','localtime'), ?, ?, 'open', '启动同步:交易所继承')",
                                (_ex_sym, _ex_side, _ex_entry, _ex_qty)
                            )
                            print(f"    ➕ DB新增: {_ex_sym} {_ex_side} {_ex_qty:.2f}张 @${_ex_entry:.4f}")
                            _synced += 1
                    
                    _db_sync_conn.commit()
                    _db_sync_conn.close()
                    if _synced > 0:
                        print(f"  📊 DB同步完成: 清理/更新 {_synced} 条记录")
                except Exception as _e:
                    print(f"  ⚠️ DB启动同步失败: {_e}")
            
            # 恢复 partial_tp_done 和 remaining_qty（防止重启后重复止盈）
            for sym, pos in list(self._positions.items()):
                trade_id = pos.get("trade_id")
                if not trade_id:
                    # 从DB找trade_id
                    import sqlite3 as _sql
                    _c = _sql.connect("trading_data.db")
                    _row = _c.execute(
                        "SELECT id, partial_tp_done FROM trades WHERE symbol=? AND side=? AND status='open' ORDER BY id DESC LIMIT 1",
                        (sym, pos["side"])
                    ).fetchone()
                    _c.close()
                    if _row:
                        trade_id = _row[0]
                        pos["trade_id"] = trade_id
                        pos["remaining_qty"] = pos.get("quantity", 0)
                        if _row[1]:
                            pos["partial_tp_done"] = True
                            print(f"    🔒 {sym} 已执行过部分止盈，跳过")
                elif trade_id:
                    if db.is_partial_tp_done(trade_id):
                        pos["partial_tp_done"] = True
                        pos.setdefault("remaining_qty", pos.get("quantity", 0))
                        print(f"    🔒 {sym} 已执行过部分止盈，跳过")

            # 减仓：每币保证金不超过总资产5%
            raw_balance = await self.client._call(self.client.rest.fetch_balance, timeout=30) or {}
            balance_total = raw_balance.get("USDT", {}).get("total", 0)
            if balance_total > 0:
                for sym, pos in list(self._positions.items()):
                    notional = pos["quantity"] * pos.get("mark_price", pos["entry_price"])
                    margin_used = notional / Config.LEVERAGE
                    margin_pct = margin_used / balance_total * 100
                    if margin_pct > 7.0:
                        # 计算需要减到7%的合约数量
                        target_margin = balance_total * 0.07
                        target_notional = target_margin * Config.LEVERAGE
                        target_qty = target_notional / pos.get("mark_price", pos["entry_price"])
                        reduce_qty = pos["quantity"] - target_qty
                        
                        # 获取精度信息
                        import math
                        markets = await self.client._call(self.client.rest.load_markets, timeout=60) or {}
                        mm = markets.get(sym, {})
                        step_size = mm.get("precision", {}).get("amount", 0.001)
                        if isinstance(step_size, int) or step_size >= 1:
                            step_size = 1.0 / (10 ** int(step_size))
                        reduce_qty = math.floor(reduce_qty / step_size) * step_size
                        
                        # 检查最小减仓量
                        min_qty = mm.get("limits", {}).get("amount", {}).get("min", 0)
                        if reduce_qty > 0 and reduce_qty >= min_qty:
                            reduce_side = "sell" if pos["side"] == "LONG" else "buy"
                            try:
                                await self.client.create_market_order(
                                    sym, reduce_side, reduce_qty,
                                    reduce_only=True,
                                    position_side=pos["side"],
                                )
                                pos["quantity"] -= reduce_qty
                                # 同步更新DB（从DB查trade_id）
                                try:
                                    from src.data_store import store as _local_db
                                    trade = _local_db._get_conn().execute(
                                        "SELECT id FROM trades WHERE symbol=? AND side=? AND status='open' ORDER BY id DESC LIMIT 1",
                                        (sym, pos["side"])
                                    ).fetchone()
                                    if trade:
                                        _local_db.update_trade_quantity(trade[0], pos["quantity"])
                                except Exception:
                                    pass
                                print(f"  ✂️ {sym} 减仓 {reduce_qty:.2f}张 (保证金{pos['side']}{margin_pct:.1f}%→5%)")
                            except Exception as e:
                                print(f"  ⚠️ {sym} 减仓失败: {e}")
                        else:
                            print(f"  ⚠️ {sym} 超标({margin_pct:.1f}%)但减仓量{reduce_qty:.2f}过小，跳过")
            else:
                print("  ⚠️ 无法获取余额，跳过减仓检查")

            # ===== 清理DB幽灵蚂蚁仓位（DB有但引擎不追踪的脏数据）=====
            try:
                import sqlite3
                _c = sqlite3.connect("trading_data.db")
                _ghosts = _c.execute("""
                    SELECT t.id, t.symbol, t.side, t.quantity, t.entry_price
                    FROM trades t
                    LEFT JOIN (
                        SELECT DISTINCT symbol, side FROM (
                            SELECT symbol, side FROM trades WHERE status='open' AND id IN (
                                SELECT MAX(id) FROM trades WHERE status='open' GROUP BY symbol
                            )
                        )
                    ) k ON t.symbol = k.symbol AND t.side = k.side
                    WHERE t.status='open' AND k.symbol IS NULL
                """).fetchall()
                for g in _ghosts:
                    _c.execute(
                        "UPDATE trades SET status='closed', exit_time=datetime('now','localtime'), exit_price=entry_price, pnl=0, reason='启动幽灵清理' WHERE id=?",
                        (g[0],)
                    )
                if _ghosts:
                    _c.commit()
                    print(f"  🧹 清理 {len(_ghosts)} 个DB幽灵持仓")
                    for g in _ghosts:
                        print(f"    ❌ {g[1]} {g[2]} (margin≈${g[3]*g[4]/10:.2f})")
                _c.close()
            except Exception:
                pass

            # 🧹 清理僵尸条件单（先释放 -4045 额度，再重置止损）
            print("  🧹 清理僵尸条件单...")
            purged = await self.client.purge_all_conditional_orders()
            if purged > 0:
                print(f"  ✅ 已清理 {purged} 个币种的残留条件单")

            # 重置老持仓的出场逻辑 → 取消旧单，挂2%止损，更新追踪状态
            print("  🔄 重置老持仓出场逻辑（新策略）...")
            import math
            markets = await self.client._call(self.client.rest.load_markets, timeout=60) or {}
            # 先为每个继承仓位查找DB trade_id
            import sqlite3
            _stop_conn = sqlite3.connect("trading_data.db")
            for sym, pos in list(self._positions.items()):
                # 查DB中的trade_id
                _row = _stop_conn.execute(
                    "SELECT id FROM trades WHERE symbol=? AND side=? AND status='open' ORDER BY id DESC LIMIT 1",
                    (sym, pos['side'])
                ).fetchone()
                if _row:
                    pos['trade_id'] = _row[0]
                # 尝试从DB恢复已保存的止损价（引擎重启后恢复自盯盘）
                _saved = db.get_trade_stop_loss(sym, pos['side'])
                if _saved and _saved.get('stop_loss', 0) > 0:
                    pos['stop_loss'] = _saved['stop_loss']
                    pos['stop_order_failed'] = _saved.get('stop_order_failed', True)
                    print(f"  🔄 {sym:25s} 从DB恢复止损=${_saved['stop_loss']:.4f}" +
                          (" [自盯盘]" if _saved.get('stop_order_failed') else " [交易所]"))
            _stop_conn.close()
            for sym, pos in list(self._positions.items()):
                try:
                    # 计算新2%止损价
                    if pos["side"] == "LONG":
                        new_stop = pos["entry_price"] * (1 - Config.STOP_LOSS_PERCENT / 100)
                    else:
                        new_stop = pos["entry_price"] * (1 + Config.STOP_LOSS_PERCENT / 100)

                    # 获取step_size
                    mm = markets.get(sym, {})
                    step_size = mm.get("precision", {}).get("amount", 0.001)
                    if isinstance(step_size, int) or step_size >= 1:
                        step_size = 1.0 / (10 ** int(step_size))
                    qty = math.floor(pos["quantity"] / step_size) * step_size

                    # 取消旧的所有挂单 & 挂新2%止损（原子操作）
                    close_side = "sell" if pos["side"] == "LONG" else "buy"
                    try:
                        await self.client.replace_stop_loss(
                            sym, close_side, qty, new_stop,
                            position_side=pos["side"],
                        )
                        # 更新状态追踪
                        pos.update({
                            "remaining_qty": qty,
                            "stop_loss": new_stop,
                            "breakeven_activated": False,
                            "partial_tp_done": False,
                            "peak_price": pos.get("mark_price", pos["entry_price"]),
                            "last_stop_update": time.time(),
                        })
                        pos.pop("trailing_stop", None)
                        pos.pop("mark_price", None)
                        print(f"    ✅ {sym:25s} 2%止损=${new_stop:.4f} | track字段已添加")
                        # 持久化止损价到DB
                        if pos.get("trade_id"):
                            db.update_trade_stop_loss(pos["trade_id"], new_stop)
                    except Exception as e:
                        print(f"    ⚠️ {sym} 重置失败: {e}")
                        # 止损单挂不上，设置自盯盘标记
                        if '-4045' in str(e) or 'timeout' in str(e).lower():
                            pos.update({
                                "remaining_qty": qty,
                                "stop_loss": new_stop,
                                "stop_order_failed": True,
                                "entry_time": pos.get("entry_time", datetime.now()),
                            })
                            print(f"    🔍 {sym:25s} 止损单超上限，启用自盯盘 止损=${new_stop:.4f}")
                            # 持久化自盯盘止损到DB（重启后可恢复）
                            if pos.get("trade_id"):
                                db.update_trade_stop_loss(pos["trade_id"], new_stop, stop_order_failed=True)
                except Exception as e:
                    print(f"    ⚠️ {sym} 重置失败: {e}")
                    # 止损单挂不上，设置自盯盘标记
                    if '-4045' in str(e) or 'timeout' in str(e).lower():
                        pos.update({
                            "remaining_qty": qty,
                            "stop_loss": new_stop,
                            "stop_order_failed": True,
                            "entry_time": pos.get("entry_time", datetime.now()),
                        })
                        print(f"    🔍 {sym:25s} 启用自盯盘止损 止损=${new_stop:.4f}")
                        # 持久化自盯盘止损到DB
                        if pos.get("trade_id"):
                            db.update_trade_stop_loss(pos["trade_id"], new_stop, stop_order_failed=True)
                except Exception as e:
                    print(f"    ⚠️ {sym} 重置失败: {e}")
                    if '-4045' in str(e) or 'timeout' in str(e).lower():
                        pos.update({
                            "remaining_qty": qty,
                            "stop_loss": new_stop,
                            "stop_order_failed": True,
                            "entry_time": pos.get("entry_time", datetime.now()),
                        })
                        print(f"    🔍 {sym:25s} 启用自盯盘止损 止损=${new_stop:.4f}")
                        if pos.get("trade_id"):
                            db.update_trade_stop_loss(pos["trade_id"], new_stop, stop_order_failed=True)
        except Exception as e:
            print(f"  ⚠️ 继承持仓失败: {e}")

        # ===== 启动时一次性止盈检查 =====
        print("  🔄 启动止盈检查：检查继承持仓是否已到止盈线...")
        try:
            _all_pos = await self.client._call(self.client.rest.fetch_positions, None, timeout=30) or []
            _price_map = {}
            for _p in _all_pos:
                _sz = float(_p.get("contracts", 0) or 0)
                if _sz != 0:
                    _price_map[_p["symbol"]] = float(_p.get("markPrice", 0) or 0)
            import math
            _markets = await self.client._call(self.client.rest.load_markets, timeout=60) or {}
            for sym, pos in list(self._positions.items()):
                mark_price = _price_map.get(sym, pos.get("mark_price", pos["entry_price"]))
                entry = pos["entry_price"]
                side = pos["side"]
                if side == "LONG":
                    pnl_pct = (mark_price - entry) / entry * 100
                else:
                    pnl_pct = (entry - mark_price) / entry * 100
                remaining = pos.get("remaining_qty", pos.get("quantity", 0))
                if remaining <= 0:
                    continue
                # ===== 启动蚂蚁清理：持仓价值<5U直接出清 =====
                pos_value = remaining * mark_price
                if pos_value < 5.0:
                    print(f"  🐜 {sym} 启动蚂蚁清理: 持仓价值${pos_value:.2f}<5U")
                    close_side = "sell" if side == "LONG" else "buy"
                    try:
                        await self.client.create_market_order(sym, close_side, remaining, position_side=side)
                        pnl = (mark_price - entry) * remaining if side == "LONG" else (entry - mark_price) * remaining
                        if pos.get("trade_id"):
                            db.record_trade_close(pos["trade_id"], mark_price, pnl)
                            db.log("INFO", f"{sym} 启动蚂蚁清理: ${pos_value:.2f}持仓, PnL=${pnl:+.2f}")
                        self._positions.pop(sym, None)
                        print(f"    ✅ 启动蚂蚁清理完成, PnL=${pnl:.2f}")
                    except Exception as e:
                        print(f"    ⚠️ 启动蚂蚁清理失败: {e}")
                    continue
                # ===== 启动保本 =====
                if not pos.get("breakeven_activated") and pnl_pct >= pos.get("be_pct", Config.BREAKEVEN_PERCENT):
                    pos["breakeven_activated"] = True
                    pos["stop_loss"] = entry
                    print(f"  🛡️ {sym} 启动保本: 浮盈{pnl_pct:.1f}%, 止损移至成本价${entry:.4f}")
                    if pos.get("trade_id"):
                        db.update_trade_stop_loss(pos["trade_id"], entry, stop_order_failed=True)
                if not pos.get("partial_tp_done") and pnl_pct >= pos.get("tp_pct", Config.TAKE_PROFIT_PERCENT):
                    mm = _markets.get(sym, {})
                    step_size = mm.get("precision", {}).get("amount", 0.001)
                    if isinstance(step_size, int) or step_size >= 1:
                        step_size = 1.0 / (10 ** int(step_size))
                    min_qty = mm.get("limits", {}).get("amount", {}).get("min", 0) or 0.001
                    tp_qty = math.floor(remaining * 0.3 / step_size) * step_size
                    if tp_qty >= min_qty:
                        try:
                            close_side = "sell" if side == "LONG" else "buy"
                            await self.client.create_market_order(sym, close_side, tp_qty, position_side=side)
                            new_remaining = remaining - tp_qty
                            pos["remaining_qty"] = new_remaining
                            pos["partial_tp_done"] = True
                            if pos.get("trade_id"):
                                db.update_trade_quantity(pos["trade_id"], new_remaining)
                                db.set_partial_tp_done(pos["trade_id"])  # 持久化，防重启后重复
                            print(f"  💰 {sym} 启动止盈: 浮盈{pnl_pct:.1f}% >= {Config.TAKE_PROFIT_PERCENT}%, 平30%({tp_qty:.2f}张)落袋, 剩余{new_remaining:.2f}张")
                            db.log("INFO", f"{sym} 启动止盈: 浮盈{pnl_pct:.1f}% 平30%({tp_qty:.2f}) @${mark_price:.4f}")
                        except Exception as e:
                            print(f"  ⚠️ {sym} 启动止盈失败: {e}")
                    else:
                        print(f"  ⏭️ {sym} 浮盈{pnl_pct:.1f}% 但50%仓位{tp_qty:.4f}<最小{min_qty}, 跳过")
        except Exception as e:
            print(f"  ⚠️ 启动止盈检查失败: {e}")

        # 初始化策略
        for symbol in self.tradeable_symbols:
            if Config.STRATEGY == "atr_breakout":
                self.strategies[symbol] = ATRBreakoutStrategy(
                    atr_period=Config.ATR_PERIOD,
                    channel_multiplier=Config.ATR_CHANNEL_MULTIPLIER,
                    volume_ratio=Config.ATR_VOLUME_RATIO,
                    momentum_candles=Config.ATR_MOMENTUM_CANDLES,
                )
            elif Config.STRATEGY == "mean_reversion":
                self.strategies[symbol] = MeanReversionStrategy(
                    rsi_period=Config.RSI_PERIOD,
                    rsi_oversold=Config.RSI_OVERSOLD,
                    rsi_overbought=Config.RSI_OVERBOUGHT,
                    bb_period=Config.BB_PERIOD,
                    bb_std=Config.BB_STD,
                )
            else:
                self.strategies[symbol] = SuperTrendStrategy(
                    period=Config.SUPERTREND_PERIOD,
                    multiplier=Config.SUPERTREND_MULTIPLIER,
                    trend_filter_period=Config.TREND_FILTER_PERIOD,
                )

        # 设置杠杆
        for symbol in self.tradeable_symbols:
            try:
                await self.client.set_leverage(Config.LEVERAGE, symbol)
            except:
                pass  # 测试网可能不支持所有币种，跳过
        print(f"  ✓ 杠杆 {Config.LEVERAGE}x 已设置")

        # 同步策略持仓状态（保证退出信号能正确发出）
        for sym, pos in self._positions.items():
            if sym in self.strategies:
                self.strategies[sym]._in_position = pos["side"]
                print(f"  🔄 同步策略状态: {sym} = {pos['side']}")

        print(f"\n📊 监控 {len(self.tradeable_symbols)} 个币种")
        for s in self.tradeable_symbols[:10]:
            print(f"   ├ {s}")
        if len(self.tradeable_symbols) > 10:
            print(f"   └ ... 还有 {len(self.tradeable_symbols)-10} 个")
        print()

        self._running = True

        # 每个币独立运行，错峰启动（间隔2秒，避免并发OHLCV请求死锁）
        for i, symbol in enumerate(self.tradeable_symbols):
            task = asyncio.create_task(self._run_symbol(symbol))
            self._tasks.append(task)
            await asyncio.sleep(2.0)  # 错峰延时（至少2秒，给前一个币足够时间完成首次K线获取）

        # 状态报告（30分钟一次）
        self._tasks.append(asyncio.create_task(self._status_reporter()))
        # 日报
        self._tasks.append(asyncio.create_task(self._daily_reporter()))
        # 新闻币种扫描（每小时）
        self._tasks.append(asyncio.create_task(self._news_scanner()))
        # 恐惧贪婪指数更新（每2小时）
        self._tasks.append(asyncio.create_task(self._fear_greed_updater()))
        # 币安公告监控（每30分钟）
        self._tasks.append(asyncio.create_task(self._announce_monitor()))
        # 鲸鱼警报监控（每20分钟）
        self._tasks.append(asyncio.create_task(self._whale_monitor()))
        # 事件日历检查（每15分钟）
        self._tasks.append(asyncio.create_task(self._event_calendar_check()))
        # 引擎心跳（每60秒，确保日志不"空空如也"）
        self._tasks.append(asyncio.create_task(self._heartbeat()))

        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def stop(self):
        """停止交易引擎"""
        self._running = False
        for task in self._tasks:
            task.cancel()
        await self.client.close()
        await self.notifier.close()
        print("\n🛑 交易引擎已停止")

    async def _run_symbol(self, symbol: str):
        """单个交易对的运行循环"""
        print(f"\n📡 初始化 {symbol}...")

        # 首次K线获取加超时保护（防止某个币卡死拖慢整个启动）
        try:
            async with self._ohlcv_semaphore:
                ohlcv = await asyncio.wait_for(
                    self.client.fetch_ohlcv(symbol, "15m", limit=200),
                    timeout=45
                )
        except (asyncio.TimeoutError, Exception) as e:
            print(f"  ⏰ {symbol} 首次K线获取失败({type(e).__name__}), 跳过此币")
            self._failed_coins[symbol] = time.time()
            return  # 不阻塞其他币，直接跳出此币

        while self._running:
            try:
                # ===== 1. 获取最新K线数据 =====
                async with self._ohlcv_semaphore:
                    ohlcv = await self.client.fetch_ohlcv(symbol, "15m", limit=200)
                df = pd.DataFrame(ohlcv)

                if len(df) < 100:
                    await asyncio.sleep(10)
                    continue

                self._klines[symbol] = df

                # ===== 2. 获取账户状态 =====
                now = time.time()
                if now - self._last_balance_time > 5:
                    self._cached_balance = await self.client.fetch_balance()
                    self._last_balance_time = now
                balance = self._cached_balance
                self.risk.update_balance(balance["total"])

                positions = await self.client.fetch_positions(symbol)
                current_position = positions[0] if positions else None

                # 检测交易所已平仓但DB未更新的情况（止损单触发等）
                if not current_position and symbol in self._positions:
                    my_pos = self._positions.pop(symbol, None)
                    if my_pos and my_pos.get("trade_id"):
                        try:
                            # 用收盘价估算盈亏
                            entry = my_pos["entry_price"]
                            side = my_pos["side"]
                            if side == "LONG":
                                pnl = (current_price - entry) * my_pos.get("remaining_qty", my_pos.get("quantity", 0))
                            else:
                                pnl = (entry - current_price) * my_pos.get("remaining_qty", my_pos.get("quantity", 0))
                            db.record_trade_close(my_pos["trade_id"], current_price, pnl)
                            self.risk.record_trade(pnl)
                            print(f"  🔄 {symbol} 已从交易所平仓，同步DB标记为closed")
                            db.log("INFO", f"{symbol} 交易所已平仓，DB状态更新为closed")
                        except Exception as e:
                            print(f"  ⚠️ {symbol} 同步平仓失败: {e}")

                # ===== 3. 更新风控 =====
                frozen, freeze_msg = self.risk.check_drawdown(balance["total"])
                if frozen:
                    await self.notifier.send_error(freeze_msg)
                    # 如果有持仓，全部平掉
                    if current_position:
                        await self._close_position(symbol, current_position)
                    break  # 冻结停止此交易对

                # ===== 4. 策略分析 =====
                current_price = df["close"].iloc[-1]

                # 计算ATR用于仓位管理
                atr_series = calculate_atr(df, Config.SUPERTREND_PERIOD)
                current_atr = atr_series.iloc[-1]

                # 获取交易信号（先同步策略持仓状态，防止重启后 _in_position 丢失）
                if symbol in self._positions and symbol in self.strategies:
                    actual_side = self._positions[symbol]["side"]
                    if self.strategies[symbol]._in_position != actual_side:
                        self.strategies[symbol]._in_position = actual_side
                signal = self.strategies[symbol].analyze(df)

                # 记录信号到数据库
                trend_info = self.strategies[symbol].get_current_trend(df)
                db.record_signal(
                    symbol, signal, current_price,
                    trend_info.get("direction", ""),
                    trend_info.get("strength", 0)
                )

                # 每15秒更新一次实时状态（零token成本）
                current_status = "分析中" if signal == "HOLD" else f"信号: {signal}"
                if current_position:
                    current_status = f"持仓{current_position['side']} {current_position.get('pnl_percent', 0):+.1f}%"
                db.update_status(
                    status=current_status,
                    symbol=symbol,
                    action=f"价格${current_price:,.2f} 信号:{signal}",
                    uptime=int(time.time() - self._start_time)
                )

                # 每60秒记录一次余额快照
                if int(time.time()) % 60 < 15:
                    db.record_balance(balance["total"], balance["total"], 0)

                # ===== 5. 市场状态检查（走缓存，5分钟内不重复算） =====
                market_state = None
                strategy_ok = True  # 默认允许
                try:
                    cached = self._market_state_cache.get(symbol)
                    if cached and time.time() - cached[0] < 300:  # 5分钟缓存
                        market_state = cached[1]
                        strategy_ok = market_state["strategy_ok"].get(
                            "atr_breakout" if Config.STRATEGY == "atr_breakout" else "mean_reversion" if Config.STRATEGY == "mean_reversion" else "supertrend", True
                        )
                    else:
                        from src.strategy.market_state import detect_market_state
                        market_state = detect_market_state(df)
                        self._market_state_cache[symbol] = (time.time(), market_state)
                        # 根据当前策略判断市场是否合适
                        if Config.STRATEGY == "atr_breakout":
                            strategy_ok = market_state["strategy_ok"]["atr_breakout"]
                        elif Config.STRATEGY == "mean_reversion":
                            strategy_ok = market_state["strategy_ok"]["mean_reversion"]
                        elif Config.STRATEGY == "supertrend":
                            strategy_ok = market_state["strategy_ok"].get("supertrend", True)

                    if not strategy_ok and signal in ("LONG", "SHORT"):
                        print(f"  🚫 {symbol} 市场状态不适配: {market_state['description']} → 跳过{signal}")
                        await asyncio.sleep(5)
                        continue
                except Exception as e:
                    pass  # 市场状态检测失败不阻塞交易

                # ===== 5b. BTC 宏观趋势过滤器（可通过 .env 开关） =====
                btc_filtered = False
                if Config.BTC_TREND_FILTER and signal in ("LONG", "SHORT") and symbol != "BTC/USDT:USDT":
                    btc_trend = await self._get_btc_trend()
                    if btc_trend == "trending_down" and signal == "LONG":
                        print(f"  🚫 {symbol} BTC下行趋势 → 禁止做多（保护本金）")
                        btc_filtered = True
                    elif btc_trend == "trending_up" and signal == "SHORT":
                        print(f"  🚫 {symbol} BTC上行趋势 → 禁止做空（保护本金）")
                        btc_filtered = True
                if btc_filtered:
                    # 回滚策略内部状态
                    if symbol in self.strategies and hasattr(self.strategies[symbol], '_in_position'):
                        actual_side = self._positions.get(symbol, {}).get("side")
                        self.strategies[symbol]._in_position = actual_side
                    await asyncio.sleep(3)
                    continue

                # ===== 5c. SuperTrend 1h 方向过滤器 =====
                # 新闻高优先级币种跳过ST过滤器（动量驱动，不做方向判断）
                st_filtered = False
                if Config.SUPERTREND_FILTER and signal in ("LONG", "SHORT"):
                    # 检查是否为新闻高优先级币
                    coin_name = symbol.split("/")[0] if "/" in symbol else symbol
                    if coin_name in getattr(self, '_high_priority_coins', set()):
                        print(f"  📡 {symbol} 新闻高优先级 → 跳过ST方向过滤")
                    else:
                        st_dir = await self._get_supertrend_direction(symbol)
                        if st_dir == -1 and signal == "LONG":
                            print(f"  🚫 {symbol} 1h ST空头趋势 → 禁止做多")
                            st_filtered = True
                        elif st_dir == 1 and signal == "SHORT":
                            print(f"  🚫 {symbol} 1h ST多头趋势 → 禁止做空")
                            st_filtered = True
                if st_filtered:
                    # 回滚策略内部状态（信号被过滤，_in_position 不能变）
                    if symbol in self.strategies and hasattr(self.strategies[symbol], '_in_position'):
                        actual_side = self._positions.get(symbol, {}).get("side")
                        self.strategies[symbol]._in_position = actual_side
                    await asyncio.sleep(3)
                    continue

                # ===== 5d. 事件日历检查（Fed/CPI临近 → 暂停开仓） =====
                if Config.EVENT_CALENDAR_ENABLED and signal in ("LONG", "SHORT"):
                    pause, reason = should_pause_trading()
                    if pause:
                        coin_name = symbol.split("/")[0]
                        print(f"  ⚠️ {coin_name} {reason[:50]}")
                        # 回滚策略内部状态
                        if symbol in self.strategies and hasattr(self.strategies[symbol], '_in_position'):
                            actual_side = self._positions.get(symbol, {}).get("side")
                            self.strategies[symbol]._in_position = actual_side
                        await asyncio.sleep(3)
                        continue

                # ===== 6. 执行交易 =====
                if signal in ("LONG", "SHORT"):
                    await self._execute_signal(symbol, signal, current_price, current_atr,
                                               balance, current_position)

                elif signal in ("EXIT_LONG", "EXIT_SHORT"):
                    if current_position:
                        side = "LONG" if signal == "EXIT_LONG" else "SHORT"
                        pos_side = current_position["side"]
                        if pos_side == side:
                            # 最低持仓时间保护：开仓15分钟内不执行退出，避免噪音平仓
                            if self._positions.get(symbol) and self._positions[symbol].get("entry_time"):
                                held_seconds = (datetime.now() - self._positions[symbol]["entry_time"]).total_seconds()
                                if held_seconds < 1800:  # 30分钟 = 1800秒
                                    print(f"  ⏳ {symbol} 开仓仅{int(held_seconds)}秒，不足30分钟最低持仓，跳过退出")
                                    # 记录但不执行
                                    db.log("INFO", f"{symbol} 退出信号被最低持仓保护过滤(持仓{int(held_seconds)}s)")
                                    await self.notifier.send_info(f"⏳ {symbol} 信号{signal}被最低持仓保护过滤(持仓{int(held_seconds)}s)")
                                else:
                                    await self._close_position(symbol, current_position,
                                                               reason=f"趋势反转: {signal}")
                            else:
                                await self._close_position(symbol, current_position,
                                                           reason=f"趋势反转: {signal}")

                # ===== 6. 追踪止损（已有持仓时） =====
                if current_position:
                    await self._trailing_stop_check(symbol, current_position, current_price)

                # ===== 6b. 自盯盘：蚂蚁仓位清理（持仓价值<5U） + 止损触发平仓 =====
                my_pos = self._positions.get(symbol)
                if my_pos:
                    remaining_qty = float(my_pos.get("remaining_qty", my_pos.get("quantity", 0)))
                    pos_value = remaining_qty * current_price
                    if pos_value < 5.0 and remaining_qty > 0:
                        import sqlite3
                        print(f"  🐜 {symbol} 自盯盘清理: 持仓价值${pos_value:.2f}<5U")
                        close_side = "sell" if my_pos.get("side") == "LONG" else "buy"
                        try:
                            await self.client.create_market_order(
                                symbol, close_side, remaining_qty,
                                position_side=my_pos.get("side"),
                            )
                            # 清理DB
                            pnl = 0
                            ep = float(my_pos.get("entry_price", 0))
                            if my_pos.get("side") == "LONG":
                                pnl = (current_price - ep) * remaining_qty
                            else:
                                pnl = (ep - current_price) * remaining_qty
                            tid = my_pos.get("trade_id")
                            if tid:
                                db.record_trade_close(tid, current_price, pnl)
                                db.log("INFO", f"{symbol} 自盯盘蚂蚁清理: ${pos_value:.2f}持仓, PnL=${pnl:+.2f}")
                                _c = sqlite3.connect("trading_data.db")
                                _other = _c.execute(
                                    "SELECT id FROM trades WHERE symbol=? AND status='open' AND id!=?",
                                    (symbol, tid)
                                ).fetchall()
                                for _o in _other:
                                    _c.execute(
                                        "UPDATE trades SET status='closed', exit_time=datetime('now','localtime'), exit_price=?, pnl=0, reason='幽灵清理' WHERE id=?",
                                        (current_price, _o[0])
                                    )
                                _c.commit(); _c.close()
                            self._positions.pop(symbol, None)
                            print(f"    ✅ 自盯盘蚂蚁清理完成, PnL=${pnl:.2f}")
                        except Exception as e:
                            print(f"    ⚠️ 自盯盘蚂蚁清理失败: {e}")
                        continue  # 清理完跳过后续检查

                if my_pos and my_pos.get("stop_loss", 0) > 0 and my_pos.get("stop_order_failed"):
                    sl = my_pos["stop_loss"]
                    side = my_pos["side"]
                    triggered = (side == "LONG" and current_price <= sl) or (side == "SHORT" and current_price >= sl)
                    if triggered:
                        print(f"  🚨 {symbol} 自盯盘止损触发! 止损价${sl:.4f}, 当前${current_price:.4f}")
                        close_side = "sell" if side == "LONG" else "buy"
                        try:
                            qty = my_pos.get("remaining_qty", my_pos.get("quantity", 0))
                            await self.client.create_market_order(
                                symbol, close_side, qty,
                                position_side=side,
                            )
                            print(f"    ✅ 自盯盘平仓成功")
                        except Exception as e:
                            print(f"    ⚠️ 自盯盘平仓失败: {e}")

                # ===== 等待下一次轮询 =====
                await asyncio.sleep(30 + random.uniform(0, 8))  # 30-38秒随机抖动，避免38币同时唤醒触发429限流

            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"  ⚠️ {symbol} 运行异常: {e}")
                await self.notifier.send_error(f"{symbol} 运行异常: {str(e)[:100]}")
                await asyncio.sleep(30 + random.uniform(0, 8))

    async def _execute_signal(
        self, symbol: str, signal: str, price: float, atr: float,
        balance: dict, current_position: Optional[dict]
    ):
        """执行交易信号"""
        # 开仓前置锁：防止同一币种同时在开
        if symbol in self._opening_lock:
            print(f"  🔒 {symbol} 正在开仓中，跳过重复信号")
            return
        self._opening_lock.add(symbol)
        try:
            # 风控检查
            can_open, reason = self.risk.can_open_position(
                len([p for p in self._positions.values() if p.get("symbol") == symbol])
            )
            if not can_open:
                return

            # 全局仓位上限检查（防止多币种同时开仓爆仓）
            active_count = len(self._positions)
            if active_count >= Config.MAX_POSITIONS:
                print(f"  ⏭️ {symbol} 全局持仓已达上限({active_count}/{Config.MAX_POSITIONS}), 跳过")
                return

            # 同币不重复开仓检查
            if symbol in self._positions:
                print(f"  ⏭️ {symbol} 已有持仓，不重复开仓")
                return

            # 开仓失败黑名单（防EWY等永久错误无限重试刷屏）
            if symbol in self._failed_coins:
                fail_since = self._failed_coins[symbol]
                elapsed = (datetime.now() - datetime.fromtimestamp(fail_since)).total_seconds()
                if elapsed < 3600:  # 1小时内不再重试
                    return
                else:
                    del self._failed_coins[symbol]  # 1小时后重置，允许重试

            # 检查保证金是否充足
            balance_total = balance.get("total", 0)
            pos_cost = 0
            for s, p in self._positions.items():
                pos_cost += p.get("entry_price", 0) * p.get("quantity", 0) / Config.LEVERAGE
            margin_used_pct = pos_cost / balance_total * 100 if balance_total > 0 else 100

            if margin_used_pct >= Config.MAX_TOTAL_MARGIN_PERCENT:
                # 总保证金超过上限，尝试以优换劣：砍掉最差的腾出仓位
                print(f"  ⏳ {symbol} 保证金使用率{margin_used_pct:.0f}%≥{Config.MAX_TOTAL_MARGIN_PERCENT:.0f}%，尝试以优换劣...")
                try:
                    # 获取所有持仓的实时盈亏，找出最差的
                    all_pos = await self.client._call(self.client.rest.fetch_positions, None, timeout=30) or []
                    candidates = []
                    for p in all_pos:
                        sz = float(p.get("contracts", 0) or 0)
                        if sz == 0:
                            continue
                        sym = p["symbol"]
                        if sym == symbol:
                            continue  # 不比对自己
                        raw_side = p.get("side", "long")
                        side = "LONG" if raw_side == "long" else "SHORT"
                        entry = float(p.get("entryPrice", 0) or 0)
                        mark = float(p.get("markPrice", 0) or 0)
                        upnl = float(p.get("unrealizedPnl", 0) or 0)
                        notional = abs(sz) * mark
                        margin = notional / Config.LEVERAGE
                        pnl_pct = (upnl / margin * 100) if margin > 0 else 0
                        candidates.append({"symbol": sym, "side": side, "entry": entry,
                                           "mark": mark, "quantity": abs(sz),
                                           "pnl": upnl, "pnl_pct": pnl_pct, "margin": margin})

                    if candidates:
                        # 按盈亏率排序，最差的排最前（最负的pnl_pct）
                        candidates.sort(key=lambda x: x["pnl_pct"])
                        worst = candidates[0]

                        if worst["pnl"] < 0:
                            print(f"  ✂️ 砍掉最差 {worst['symbol']}({worst['side']}) PnL:{worst['pnl']:+.2f}U({worst['pnl_pct']:+.1f}%), 腾出${worst['margin']:.1f}保证金给{symbol}")
                            # 平掉最差的仓位
                            close_side = "sell" if worst["side"] == "LONG" else "buy"
                            try:
                                await self.client.create_market_order(
                                    worst["symbol"], close_side, worst["quantity"],
                                    position_side=worst["side"],
                                )
                                # 记录数据库（删除前保存trade_id）
                                old_trade_id = 0
                                if worst["symbol"] in self._positions:
                                    old_trade_id = self._positions[worst["symbol"]].get("trade_id", 0)
                                    db.record_trade_close(old_trade_id, worst["mark"], worst["pnl"])
                                    del self._positions[worst["symbol"]]
                                db.log("INFO", f"以优换劣: 平{worst['symbol']}({worst['side']}) PnL:{worst['pnl']:+.2f} → 开{symbol}")
                            except Exception as e:
                                print(f"  ⚠️ 砍仓失败 {worst['symbol']}: {e}")
                                return
                        else:
                            print(f"  ⏭️ {symbol} 所有持仓都在盈利，不砍仓，跳过新机会")
                            return
                    else:
                        print(f"  ⏭️ {symbol} 找不到可替换的持仓，跳过")
                        return
                except Exception as e:
                    print(f"  ⚠️ 以优换劣评估失败: {e}")
                    return

            # 如果有反向持仓，先平仓
            if current_position:
                pos_side = current_position["side"]
                signal_side = "LONG" if signal == "LONG" else "SHORT"
                if pos_side != signal_side:
                    await self._close_position(symbol, current_position,
                                               reason=f"反向信号: {signal}")

            # 计算开仓数量（含恐惧贪婪仓位调节）
            quantity = self.risk.calculate_position_size(balance["total"], price, atr, self._fg_multiplier)
            if quantity <= 0:
                return

            # 获取合约精度信息（step size精确向下取整）
            import math
            market = await self.client._call(self.client.rest.load_markets, timeout=60) or {}
            symbol_market = market.get(symbol)
            if symbol_market:
                step_size = symbol_market.get("precision", {}).get("amount", 0.001)
                if isinstance(step_size, int) or step_size >= 1:
                    step_size = 1.0 / (10 ** int(step_size))
                quantity = math.floor(quantity / step_size) * step_size

                # 检查最小交易量
                min_qty = symbol_market.get("limits", {}).get("amount", {}).get("min", 0)
                if quantity < min_qty:
                    print(f"  ⏭️ {symbol} 数量{quantity:.4f} < 最小{min_qty}, 跳过")
                    return

            # 下单
            side = "buy" if signal == "LONG" else "sell"
            position_side = "LONG" if signal == "LONG" else "SHORT"
            try:
                order = await self.client.create_market_order(symbol, side, quantity, position_side=position_side)
                pnl_side = "LONG" if signal == "LONG" else "SHORT"

                close_side = "sell" if signal == "LONG" else "buy"

                # === ATR动态止损（自适应波动率） ===
                if Config.STRATEGY == "atr_breakout":
                    # ATR-based: 止损=入场价 ± ATR×2，止盈目标=ATR×3
                    atr_pct = (atr / price) * 100
                    sl_pct_used = min(atr_pct * Config.STOP_LOSS_ATR, 10.0)  # 止损上限10%
                    tp_pct_used = atr_pct * Config.TAKE_PROFIT_ATR
                    be_pct_used = atr_pct * Config.BREAKEVEN_ATR
                    strategy_name = "ATR突破"
                elif Config.STRATEGY == "mean_reversion":
                    # 均值回归: ATR动态止损，ATR×1.5止损 + ATR×1.2止盈（快进快出）
                    atr_pct = (atr / price) * 100
                    sl_pct_used = min(atr_pct * 1.5, 6.0)   # 止损=ATR×1.5，上限6%
                    tp_pct_used = atr_pct * 1.2              # 止盈=ATR×1.2
                    be_pct_used = atr_pct * 0.8              # 保本=ATR×0.8
                    strategy_name = "均值回归"
                else:
                    if Config.ATR_RISK_MODE and atr > 0 and price > 0:
                        atr_pct = (atr / price) * 100
                        sl_pct_used = min(atr_pct * Config.STOP_LOSS_ATR, 10.0)
                        tp_pct_used = atr_pct * Config.TAKE_PROFIT_ATR
                        be_pct_used = atr_pct * Config.BREAKEVEN_ATR
                        strategy_name = "ST+ATR"
                    else:
                        sl_pct_used = Config.STOP_LOSS_PERCENT
                        tp_pct_used = Config.TAKE_PROFIT_PERCENT
                        be_pct_used = Config.BREAKEVEN_PERCENT
                        strategy_name = "SuperTrend"

                if signal == "LONG":
                    stop_price = price * (1 - sl_pct_used / 100)
                else:
                    stop_price = price * (1 + sl_pct_used / 100)

                # 挂止损单
                try:
                    await self.client.create_stop_loss_order(symbol, close_side, quantity, stop_price, position_side=position_side)
                    print(f"  🛑 {symbol} 止损: ${stop_price:.4f} ({sl_pct_used:.1f}%) | ATR={atr_pct:.1f}% → SL=ATR×{Config.STOP_LOSS_ATR:.0f}" if Config.STRATEGY == "atr_breakout" else f"  🛑 {symbol} 全仓止损: ${stop_price:.4f} ({-sl_pct_used}%)")
                    stop_order_failed = False
                except Exception as e:
                    print(f"  ⚠️ 设置止损失败: {e}")
                    stop_order_failed = True

                # 记录持仓和数据库
                _existing = db._get_conn().execute(
                    "SELECT id FROM trades WHERE symbol=? AND side=? AND status='open' ORDER BY id DESC LIMIT 1",
                    (symbol, pnl_side)
                ).fetchone()
                if _existing:
                    trade_id = _existing[0]
                    db._get_conn().execute(
                        "UPDATE trades SET entry_price=?, quantity=?, reason=?, stop_loss=? WHERE id=?",
                        (price, quantity, f"{strategy_name}信号触发", stop_price, trade_id)
                    )
                    db._get_conn().commit()
                else:
                    trade_id = db.record_trade_open(
                        symbol, pnl_side, price, quantity,
                        f"{strategy_name}信号触发", stop_price, 0,
                        leverage=Config.LEVERAGE
                    )
                self._positions[symbol] = {
                    "symbol": symbol,
                    "side": pnl_side,
                    "entry_price": price,
                    "quantity": quantity,
                    "remaining_qty": quantity,
                    "stop_loss": stop_price,
                    "stop_order_failed": stop_order_failed,
                    "breakeven_activated": False,
                    "partial_tp_done": False,
                    "peak_price": price,
                    "entry_time": datetime.now(),
                    "trade_id": trade_id,
                    # ATR策略专属：存储动态百分比
                    "sl_pct": sl_pct_used,
                    "tp_pct": tp_pct_used,
                    "be_pct": be_pct_used,
                    "atr_pct": atr_pct,
                }

                db.log("INFO", f"开仓 {symbol} {pnl_side} {quantity}张 @${price:.2f} | 止损{sl_pct_used:.1f}%:${stop_price:.2f} | {strategy_name}")

                await self.notifier.send_order(
                    signal, symbol, pnl_side, price, quantity,
                    f"{strategy_name}触发 | 止损{sl_pct_used:.1f}%:${stop_price:.4f} | ATR={atr_pct:.1f}% → SL=ATR×{Config.STOP_LOSS_ATR:.0f} TP=ATR×{Config.TAKE_PROFIT_ATR:.1f}" if Config.STRATEGY == "atr_breakout" or Config.ATR_RISK_MODE else f"{strategy_name}触发 | 止损{sl_pct_used:.1f}%:${stop_price:.4f} | 策略:{be_pct_used:.1f}%保本→{tp_pct_used:.1f}%平30%→追踪止损"
                )

            except Exception as e:
                await self.notifier.send_error(f"开仓失败 {symbol}: {str(e)[:150]}")
                # 加入失败黑名单（防EWY等无限重试刷屏）
                self._failed_coins[symbol] = time.time()
                print(f"  ⏭️ {symbol} 已加入失败黑名单，1小时内不再尝试开仓")

        except Exception as e:
            # 外层异常捕获（所有return和try之前被跳过的）
            print(f"  ⚠️ {symbol} 开仓检查异常: {e}")
        finally:
            # 无论成功还是失败，释放开仓锁
            self._opening_lock.discard(symbol)

    async def _close_position(self, symbol: str, position: dict, reason: str = ""):
        """平仓"""
        side = "sell" if position["side"] == "LONG" else "buy"
        position_side = position["side"]
        try:
            # 取消所有现有挂单
            await self.client.cancel_all_orders(symbol)

            order = await self.client.create_market_order(
                symbol, side, position["size"], reduce_only=True,
                position_side=position_side
            )

            # 计算实际盈亏
            current_price = position.get("mark_price", position.get("entry_price", 0))
            entry_price = position["entry_price"]
            size = position["size"]

            if position["side"] == "LONG":
                pnl = (current_price - entry_price) * size
            else:
                pnl = (entry_price - current_price) * size

            self.risk.record_trade(pnl)

            # 记录到数据库（从self._positions找trade_id，API返回的position没有这个字段）
            trade_id = self._positions.get(symbol, {}).get("trade_id") if symbol in self._positions else None
            if trade_id:
                db.record_trade_close(trade_id, current_price, pnl)
            db.record_signal(symbol, f"EXIT_{position['side']}", current_price)
            db.log("INFO", f"平仓 {symbol} {position['side']} | PnL: ${pnl:+.2f}")

            await self.notifier.send_order(
                "EXIT_LONG" if position["side"] == "LONG" else "EXIT_SHORT",
                symbol, position["side"], current_price, size,
                f"{reason} | PnL: ${pnl:+.2f}"
            )

            self._positions.pop(symbol, None)

        except Exception as e:
            await self.notifier.send_error(f"平仓失败 {symbol}: {str(e)[:150]}")

    async def _trailing_stop_check(self, symbol: str, position: dict, current_price: float):
        """混合出场逻辑：
           1) 🐜 蚂蚁仓位清理（保证金<1U自动出清）
           2) 1%保本 → 止损移到成本价
           3) 2%平30%落袋
           4) 剩余70%分档追踪止损（3%→50%, 5%→70%, 10%→85%, 20%→95%）"""
        my_pos = self._positions.get(symbol)
        if not my_pos:
            return

        entry_price = float(my_pos.get("entry_price", 0))
        side = my_pos.get("side")
        remaining = float(my_pos.get("remaining_qty", 0))
        if entry_price == 0 or not side or remaining <= 0:
            return

        # 止损单防抖：距上次更新不足30秒则跳过
        now = time.time()
        last_stop_update = my_pos.get("last_stop_update", 0)
        if now - last_stop_update < 30:
            return

        # ===== 蚂蚁仓位清理：持仓价值<5U直接出清 =====
        import sqlite3  # 自盯盘SQLite操作
        position_value = remaining * current_price
        if position_value < 5.0:
            margin_used = position_value / Config.LEVERAGE
            print(f"  🐜 {symbol} 持仓价值${position_value:.2f}<5U，蚂蚁仓位出清（保证金${margin_used:.2f}）")
            try:
                close_side = "sell" if side == "LONG" else "buy"
                order = await self.client.create_market_order(
                    symbol, close_side, remaining,
                    position_side=side,
                )
                # 记录数据库
                pnl = 0
                entry_price_f = float(entry_price)
                if side == "LONG":
                    pnl = (current_price - entry_price_f) * remaining
                else:
                    pnl = (entry_price_f - current_price) * remaining
                trade_id = my_pos.get("trade_id")
                # 同时清理DB中该币种所有open记录（避免重复）
                if trade_id:
                    db.record_trade_close(trade_id, current_price, pnl)
                    db.log("INFO", f"{symbol} 蚂蚁仓位出清: ${margin_used:.2f}保证金, PnL=${pnl:+.2f}")
                    # 清理同币种其他幽灵open记录
                    _c = sqlite3.connect("trading_data.db")
                    _other_ids = _c.execute(
                        "SELECT id FROM trades WHERE symbol=? AND status='open' AND id!=?",
                        (symbol, trade_id)
                    ).fetchall()
                    for _oid in _other_ids:
                        _c.execute(
                            "UPDATE trades SET status='closed', exit_time=datetime('now','localtime'), exit_price=?, pnl=0, reason='幽灵清理' WHERE id=?",
                            (current_price, _oid[0])
                        )
                    _c.commit()
                    _c.close()
                self._positions.pop(symbol, None)
                print(f"    ✅ 已平仓 + 清理{len(_other_ids) if '_other_ids' in dir() else 0}个幽灵, PnL=${pnl:.2f}")
                return  # 直接返回，不再继续后续出场逻辑
            except Exception as e:
                print(f"    ⚠️ 蚂蚁仓位平仓失败: {e}")

        # 计算浮动盈亏百分比
        if side == "LONG":
            pnl_pct = (current_price - entry_price) / entry_price * 100
        else:
            pnl_pct = (entry_price - current_price) / entry_price * 100

        # 更新峰值
        if pnl_pct > my_pos.get("peak_pnl", -999):
            my_pos["peak_pnl"] = pnl_pct

        # ===== 阶段1：保本（仅一次） =====
        be_target = my_pos.get("be_pct", Config.BREAKEVEN_PERCENT)
        if not my_pos.get("breakeven_activated") and pnl_pct >= be_target:
            try:
                close_side = "sell" if side == "LONG" else "buy"
                await self.client.replace_stop_loss(
                    symbol, close_side, remaining, entry_price,
                    position_side=side,
                )
                my_pos["breakeven_activated"] = True
                my_pos["stop_loss"] = entry_price
                my_pos["last_stop_update"] = time.time()
                print(f"  🛡️ {symbol} 涨{be_target:.1f}%! 止损已移至保本价 ${entry_price:.4f} ({remaining:.2f}张)")
                db.log("INFO", f"{symbol} 保本激活: 止损移至{entry_price:.4f}")
                # 持久化止损到DB
                if my_pos.get("trade_id"):
                    db.update_trade_stop_loss(my_pos["trade_id"], entry_price)
            except Exception as e:
                print(f"  ⚠️ {symbol} 保本操作失败: {e}")
                if '-4045' in str(e) or 'timeout' in str(e).lower():
                    my_pos["breakeven_activated"] = True
                    my_pos["stop_loss"] = entry_price
                    my_pos["stop_order_failed"] = True
                    my_pos["last_stop_update"] = time.time()
                    print(f"    🔍 {symbol} 止损单超上限，标记保本完成+自盯盘")
                    # 持久化到DB
                    if my_pos.get("trade_id"):
                        db.update_trade_stop_loss(my_pos["trade_id"], entry_price, stop_order_failed=True)

        # ===== 阶段2：动态部分止盈（仅一次） =====
        tp_target = my_pos.get("tp_pct", Config.TAKE_PROFIT_PERCENT)
        if not my_pos.get("partial_tp_done") and pnl_pct >= tp_target:
            # 计算30%仓位
            import math
            market = await self.client._call(self.client.rest.load_markets, timeout=60) or {}
            mm = market.get(symbol, {})
            step_size = mm.get("precision", {}).get("amount", 0.001)
            if isinstance(step_size, int) or step_size >= 1:
                step_size = 1.0 / (10 ** int(step_size))
            min_qty = mm.get("limits", {}).get("amount", {}).get("min", 0)
            if not min_qty:
                min_qty = 0.001

            tp_qty = math.floor(remaining * 0.3 / step_size) * step_size
            if tp_qty < min_qty:
                print(f"  ⏭️ {symbol} 30%仓位{tp_qty:.4f} < 最小{min_qty}, 跳过部分止盈")
            else:
                try:
                    close_side = "sell" if side == "LONG" else "buy"
                    order = await self.client.create_market_order(
                        symbol, close_side, tp_qty,
                        position_side=side,
                    )
                    new_remaining = remaining - tp_qty

                    # 原子操作：取消旧单 + 更新止损单为剩余仓位
                    try:
                        await self.client.replace_stop_loss(
                            symbol, close_side, new_remaining, my_pos.get("stop_loss", entry_price),
                            position_side=side,
                        )
                    except Exception as e:
                        if '-4045' not in str(e):
                            print(f"  ⚠️ {symbol} 更新止损失败: {str(e)[:60]}")
                    
                    my_pos["remaining_qty"] = new_remaining
                    my_pos["partial_tp_done"] = True
                    my_pos["last_stop_update"] = time.time()
                    if "trade_id" in my_pos:
                        db.update_trade_quantity(my_pos["trade_id"], new_remaining)
                        db.set_partial_tp_done(my_pos["trade_id"])  # 持久化，防重启后重复
                    print(f"  💰 {symbol} 涨{tp_target:.1f}%! 平30%({tp_qty:.2f}张)落袋, 剩余{new_remaining:.2f}张继续跑")
                    db.log("INFO", f"{symbol} 部分止盈: 平30%({tp_qty:.2f}) @${current_price:.4f}, 剩余{new_remaining:.2f}")
                except Exception as e:
                    print(f"  ⚠️ {symbol} 部分止盈失败: {str(e)[:80]}")

        # ===== 阶段3：仅当已执行部分止盈后，启动追踪止损分档 =====
        if not my_pos.get("partial_tp_done"):
            return  # 还没到阶段3

        # 重新读取当前剩余数量和保本后止损价
        remaining = float(my_pos.get("remaining_qty", 0))
        if remaining <= 0:
            return

        if side == "LONG":
            pnl_pct = (current_price - entry_price) / entry_price * 100
        else:
            pnl_pct = (entry_price - current_price) / entry_price * 100

        # 更新峰值（未触发过的更高值）
        peak = my_pos.get("peak_pnl", pnl_pct)
        if pnl_pct > peak:
            my_pos["peak_pnl"] = pnl_pct
            peak = pnl_pct

        # 回撤触发检查：从峰值回撤超过锁定比例 → 平仓
        lock_pct = 0
        lock_reason = None
        if peak >= 20:
            lock_pct = 0.95  # 只回吐5%
            lock_reason = "🔒20%+"
        elif peak >= 10:
            lock_pct = 0.85  # 只回吐15%
            lock_reason = "🔒10%+"
        elif peak >= 5:
            lock_pct = 0.70  # 只回吐30%
            lock_reason = "🔒5%+"
        elif peak >= 3:
            lock_pct = 0.70  # 只回吐30%
            lock_reason = "🔒3%+"

        if lock_pct > 0:
            # 计算当前利润应该锁定的止损价位
            peak_price = entry_price * (1 + peak / 100) if side == "LONG" else entry_price * (1 - peak / 100)
            profit_amount = abs(peak_price - entry_price)
            if side == "LONG":
                desired_stop = peak_price - profit_amount * (1 - lock_pct)
                triggered = current_price <= desired_stop
                should_update_stop = desired_stop > my_pos.get("stop_loss", 0)
            else:
                desired_stop = peak_price + profit_amount * (1 - lock_pct)
                triggered = current_price >= desired_stop
                should_update_stop = desired_stop < my_pos.get("stop_loss", 999)

            # 止损位比当前更好，则更新交易所止损单
            if should_update_stop and not triggered:
                try:
                    close_side = "sell" if side == "LONG" else "buy"
                    await self.client.replace_stop_loss(
                        symbol, close_side, remaining, desired_stop,
                        position_side=side,
                    )
                    old_stop = my_pos.get("stop_loss", 0)
                    my_pos["stop_loss"] = desired_stop
                    my_pos["last_stop_update"] = time.time()
                    print(f"  📈 {symbol} {lock_reason} 追踪止损上移: ${old_stop:.4f} → ${desired_stop:.4f} (剩余{remaining:.2f}张)")
                    db.log("INFO", f"{symbol} 追踪止损 {old_stop:.4f}→{desired_stop:.4f} ({lock_reason})")
                    # 持久化到DB
                    if my_pos.get("trade_id"):
                        db.update_trade_stop_loss(my_pos["trade_id"], desired_stop, stop_order_failed=False)
                except Exception as e:
                    if '-4045' in str(e):
                        my_pos["stop_loss"] = desired_stop
                        my_pos["last_stop_update"] = time.time()
                        my_pos["stop_order_failed"] = True
                        print(f"  ⚠️ {symbol} 追踪止损超上限(-4045): 自盯盘追踪 ${desired_stop:.4f}")
                        # 持久化自盯盘到DB
                        if my_pos.get("trade_id"):
                            db.update_trade_stop_loss(my_pos["trade_id"], desired_stop, stop_order_failed=True)
                    else:
                        print(f"  ⚠️ {symbol} 更新追踪止损失败: {str(e)[:80]}")

            # 触发平仓
            if triggered:
                print(f"  🎯 {symbol} {lock_reason} 追踪止损触发! 峰{peak:.1f}%, 当前{pnl_pct:.1f}%")
                # 用API拉最新的持仓信息来平仓
                positions = await self.client.fetch_positions(symbol)
                if positions:
                    await self._close_position(symbol, positions[0], f"追踪止损({lock_reason})")
                else:
                    print(f"  ⚠️ {symbol} 找不到持仓信息来平仓")
                    self._positions.pop(symbol, None)

    async def _get_btc_trend(self) -> str:
        """获取BTC宏观趋势（5分钟缓存），用于方向过滤器"""
        now = time.time()
        cache = self._btc_trend_cache
        if now - cache["ts"] < 300:
            return cache["state"]

        try:
            ohlcv = await self.client.fetch_ohlcv("BTC/USDT:USDT", "1h", limit=60)
            if ohlcv and len(ohlcv) >= 30:
                import pandas as pd
                from src.strategy.market_state import detect_market_state
                df_data = []
                for o in ohlcv:
                    if isinstance(o, dict):
                        df_data.append([o['timestamp'], o['open'], o['high'], o['low'], o['close'], o['volume']])
                    else:
                        df_data.append(o)
                df = pd.DataFrame(df_data, columns=['timestamp','open','high','low','close','volume'])
                ms = detect_market_state(df)
                state = ms.get('state', 'unknown')
                cache["state"] = state
                cache["ts"] = now
                return state
        except Exception:
            pass
        return cache.get("state", "unknown")

    async def _get_supertrend_direction(self, symbol: str) -> int:
        """获取1h SuperTrend方向（5分钟缓存）。返回 1=多头, -1=空头, 0=未知"""
        now = time.time()
        cache = self._supertrend_cache
        if symbol in cache and now - cache[symbol][0] < 300:
            return cache[symbol][1]

        try:
            ohlcv = await self.client.fetch_ohlcv(symbol, "1h", limit=100)
            if ohlcv and len(ohlcv) >= 30:
                import pandas as pd
                from src.strategy.supertrend import calculate_supertrend
                df_data = []
                for o in ohlcv:
                    if isinstance(o, dict):
                        df_data.append([o['timestamp'], o['open'], o['high'], o['low'], o['close'], o['volume']])
                    else:
                        df_data.append(o)
                df = pd.DataFrame(df_data, columns=['timestamp','open','high','low','close','volume'])
                st_df = calculate_supertrend(df, Config.SUPERTREND_FILTER_PERIOD, Config.SUPERTREND_FILTER_MULTIPLIER)
                direction = int(st_df['supertrend_direction'].iloc[-1])
                self._supertrend_cache[symbol] = (now, direction)
                return direction
        except Exception:
            pass
        return 0  # 未知，放行

    async def _heartbeat(self):
        """引擎心跳（每60秒输出一行，并更新DB时间戳）"""
        while self._running:
            online_min = int((time.time() - self._start_time) / 60)
            n_positions = len(self._positions)
            n_coins = len(self.tradeable_symbols)
            print(f"  💓 心跳 | 在线 {online_min}min | 持仓 {n_positions} | 监控 {n_coins}币")
            self.db.touch_heartbeat()
            await asyncio.sleep(60)

    async def _status_reporter(self):
        """定时状态报告（每30分钟）"""
        while self._running:
            await asyncio.sleep(1800)
            try:
                balance = await self.client.fetch_balance()
                # 批量查所有持仓（一次API调用）
                positions = await self.client.fetch_positions()

                # 获取市场趋势
                trends = {}
                for symbol in self.tradeable_symbols[:10]:  # 只展示前10个的趋势
                    if symbol in self._klines and len(self._klines[symbol]) > 50:
                        df = self._klines[symbol]
                        trend_info = self.strategies[symbol].get_current_trend(df)
                        trends[symbol] = trend_info.get("direction", "N/A")

                await self.notifier.send_status({
                    "balance": balance["total"],
                    "positions": len(positions),
                    "daily_pnl": self.risk.stats["daily_pnl"],
                    "win_rate": self.risk.stats["win_rate"],
                    "trend": ", ".join(f"{s}={d}" for s, d in trends.items()),
                    "frozen": self.risk.is_frozen,
                    "fear_greed": self._fg_data.get("label", ""),
                })
            except Exception as e:
                print(f"  ⚠️ 状态报告失败: {e}")

    async def _daily_reporter(self):
        """每日报告（每天北京时间0点）"""
        while self._running:
            now_utc = datetime.utcnow()
            # 北京时间 = UTC+8，北京时间0点 = UTC 16:00（当天）
            bj_hour = (now_utc.hour + 8) % 24
            bj_day = now_utc.day
            if now_utc.hour + 8 >= 24:
                bj_day = now_utc.day + 1
            # 计算到下一个北京时间0点（UTC 16:00）的秒数
            target_utc_day = now_utc.day
            if now_utc.hour >= 16:  # 已经过了UTC16点，等明天
                target_utc_day = now_utc.day + 1
            next_run = datetime(now_utc.year, now_utc.month, target_utc_day, 16, 0, 0)
            seconds_until = (next_run - now_utc).total_seconds()
            if seconds_until <= 0:
                seconds_until += 86400  # 明天
            await asyncio.sleep(seconds_until)

            try:
                balance = await self.client.fetch_balance()
                initial = self.risk._initial_balance
                total_pnl = balance["total"] - initial if initial > 0 else 0
                return_pct = (total_pnl / initial * 100) if initial > 0 else 0

                # 批量查所有持仓（一次API调用）
                positions = await self.client.fetch_positions()

                # 北京时间0点跑，统计的是前一天的日期
                from datetime import timedelta as _td
                report_date = (datetime.now() - _td(days=1)).strftime("%Y-%m-%d")
                await self.notifier.send_daily_report({
                    "date": report_date,
                    "initial_balance": initial,
                    "current_balance": balance["total"],
                    "daily_pnl": self.risk.stats["daily_pnl"],
                    "total_pnl": total_pnl,
                    "return_pct": return_pct,
                    "total_trades": self.risk.stats["total_trades"],
                    "win_rate": self.risk.stats["win_rate"],
                    "max_drawdown": 0,
                    "open_positions": len(positions),
                    "market_trend": "N/A",
                    "fear_greed": self._fg_data.get("label", ""),
                })
                # 写每日汇总到DB（双重保障：引擎+日报cron都写）
                try:
                    from src.data_store import store as _store
                    from datetime import date as _date
                    _d = report_date  # 前一天的日期
                    _end_bal = balance["total"]
                    _store.update_daily_summary(
                        _d, initial if initial > 0 else _end_bal,
                        _end_bal,
                        self.risk.stats.get("total_trades", 0),
                        self.risk.stats.get("win_trades", 0)
                    )
                except Exception:
                    pass
            except Exception as e:
                print(f"  ⚠️ 日报生成失败: {e}")

    async def _fear_greed_updater(self):
        """每2小时更新恐惧贪婪指数，调节仓位系数"""
        await asyncio.sleep(180)  # 等3分钟让引擎先启动
        while self._running:
            try:
                if Config.FEAR_GREED_ENABLED:
                    fg = await fetch_fear_greed()
                    self._fg_multiplier = get_position_multiplier(fg)
                    self._fg_data = fg
                    print(f"  🧠 恐惧贪婪: {fg['label']} ({fg['value']}/100) | 仓位系数: ×{self._fg_multiplier:.2f}")
                    db.log("INFO", f"【恐惧贪婪】{fg['label']} {fg['value']}/100 系数×{self._fg_multiplier:.2f}")
                else:
                    self._fg_multiplier = 1.0
            except Exception as e:
                print(f"  ⚠️ F&G更新失败: {e}")
            await asyncio.sleep(7200)  # 2小时

    async def _news_scanner(self):
        """每小时扫描新闻提及币种，符合条件的自动加入监控
        v2: 加入新闻动量追踪 + CoinTelegraph英文源"""
        # 先等引擎完全启动
        await asyncio.sleep(120)
        
        import aiohttp, re, math, xml.etree.ElementTree as ET
        from collections import defaultdict
        
        # 新闻动量缓存: {coin: [timestamp1, timestamp2, ...]}
        self._news_momentum = defaultdict(list)
        # 高优先级币种: 2小时内被提及≥3次
        self._high_priority_coins: set[str] = set()
        
        COMMON_COINS = {
            'BTC','ETH','SOL','BNB','XRP','ADA','DOGE','AVAX','DOT','LINK',
            'UNI','SHIB','ATOM','ETC','XLM','ALGO','NEAR','FIL','APT',
            'LTC','ARB','OP','SUI','PEPE','INJ','TIA','SEI','WIF','BONK',
            'JUP','RUNE','FET','RNDR','GRT','AAVE','MKR','CRV',
            'IMX','SAND','MANA','AXS','GALA','ENJ',
            'FTM','ICP','KAS','TRX','TON',
            'ENA','ZRO','WLD','TAO','PENDLE','PYTH',
            'STX','ORDI','1000SATS',
            'FLOKI','TURBO',
            'ZIL','PHB',
            'AEVO','MANTA','PIXEL','XAI',
            'KAVA','ANKR','BAT','1INCH','LDO','FXS','MINA',
            'CFX','ACH','AR','HNT','IO','BB',
            'PENGU','MOVE','ME','VIRTUAL',
            'GRASS','EIGEN','LIT','DRIFT','UB','PUMP',
            'PHA','LAB','CL','BZ','RENDER','ZEC',
        }
        
        while self._running:
            try:
                api_key = os.getenv("BLOCKBEATS_API_KEY", "")
                mentioned = set()
                now_ts = time.time()
                
                # === 源1：BlockBeats 中文快讯 ===
                if api_key:
                    url = "https://api-pro.theblockbeats.info/v1/newsflash?page=1&size=30&lang=cn"
                    async with aiohttp.ClientSession() as sess:
                        async with sess.get(url, headers={"api-key": api_key}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                            data = await resp.json()
                            items = data.get("data", {}).get("data", [])
                    
                    for item in items:
                        text = (item.get("title","") + ' ' + item.get("content",""))[:300]
                        dollars = re.findall(r'\$([A-Za-z0-9]+)', text)
                        for d in dollars:
                            if d.upper() in COMMON_COINS:
                                mentioned.add(d.upper())
                        for coin in COMMON_COINS:
                            if re.search(r'\b' + coin + r'\b', text, re.IGNORECASE):
                                mentioned.add(coin)
                
                # === 源2：CoinTelegraph 英文 RSS ===
                try:
                    async with aiohttp.ClientSession() as sess:
                        async with sess.get(
                            "https://cointelegraph.com/rss", 
                            timeout=aiohttp.ClientTimeout(total=15)
                        ) as resp:
                            if resp.status == 200:
                                xml_text = await resp.text()
                                root = ET.fromstring(xml_text)
                                for item in root.iter('item'):
                                    title = (item.find('title').text or '') if item.find('title') is not None else ''
                                    desc = (item.find('description').text or '') if item.find('description') is not None else ''
                                    text = (title + ' ' + desc)[:300]
                                    # 提取 $SYMBOL 和常见币名
                                    dollars = re.findall(r'\$([A-Za-z0-9]+)', text)
                                    for d in dollars:
                                        if d.upper() in COMMON_COINS:
                                            mentioned.add(d.upper())
                                    for coin in COMMON_COINS:
                                        if re.search(r'\b' + coin + r'\b', text, re.IGNORECASE):
                                            mentioned.add(coin)
                except Exception:
                    pass  # CoinTelegraph 挂了不影响主流程
                
                # === 新闻动量追踪 ===
                for coin in mentioned:
                    self._news_momentum[coin].append(now_ts)
                    # 清理2小时前的记录
                    self._news_momentum[coin] = [t for t in self._news_momentum[coin] if now_ts - t < 7200]
                    # ≥2次提及 → 高优先级
                    if len(self._news_momentum[coin]) >= 2:
                        self._high_priority_coins.add(coin)
                        db.log("INFO", f"【新闻动量】{coin} 2h内被提及{len(self._news_momentum[coin])}次 → 高优先级")
                
                # === 新闻智能分析 ===
                if mentioned and Config.NEWS_LLM_ENABLED:
                    try:
                        # 取前5个被提及最多的币种做分析
                        top_coins = sorted(mentioned, 
                            key=lambda c: len(self._news_momentum.get(c, [])), reverse=True)[:5]
                        for coin in top_coins:
                            analysis = heuristic_analyze(f"{coin} 上新闻", "")
                            if analysis["trade_signal"]:
                                db.log("INFO", 
                                    f"【新闻解读】{coin}: {analysis['sentiment']} "
                                    f"(分{analysis['score']}) {analysis['reason']}")
                    except Exception:
                        pass
                
                if not mentioned:
                    await asyncio.sleep(3600)
                    continue
                
                # 检查每个币
                tickers = await self.client.fetch_tickers()
                if not tickers:
                    await asyncio.sleep(3600)
                    continue
                new_symbols = []
                for coin in sorted(mentioned):
                    sym = f"{coin}/USDT:USDT"
                    
                    # 跳过已在监控的
                    if sym in self.tradeable_symbols or sym in self._positions:
                        continue
                    
                    t = tickers.get(sym)
                    if not t:
                        continue
                    
                    vol = t.get('quoteVolume', 0) or 0
                    last = t.get('last', 0) or 0
                    if vol < Config.MIN_VOLUME_USD or last < 0.0001:
                        continue
                    
                    # ATR波动率检查
                    try:
                        ohlcv = await self.client.fetch_ohlcv_raw(sym, '4h', limit=20)
                        if len(ohlcv) >= 14:
                            closes = [x[4] for x in ohlcv]
                            highs = [x[2] for x in ohlcv]
                            lows = [x[3] for x in ohlcv]
                            tr = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])) for i in range(1, len(closes))]
                            atr = sum(tr) / len(tr)
                            atr_pct = atr / closes[-1] * 100
                            if atr_pct > Config.MAX_ATR_PERCENT:
                                continue
                        new_symbols.append(sym)
                    except:
                        continue
                
                if new_symbols:
                    print(f"\n📡 新闻发现 {len(new_symbols)} 个新币种，加入监控:")
                    for sym in new_symbols:
                        print(f"  ➕ {sym}")
                        self.tradeable_symbols.append(sym)
                        if Config.STRATEGY == "atr_breakout":
                            self.strategies[sym] = ATRBreakoutStrategy(
                                atr_period=Config.ATR_PERIOD,
                                channel_multiplier=Config.ATR_CHANNEL_MULTIPLIER,
                                volume_ratio=Config.ATR_VOLUME_RATIO,
                                momentum_candles=Config.ATR_MOMENTUM_CANDLES,
                            )
                        else:
                            self.strategies[sym] = SuperTrendStrategy(
                                period=Config.SUPERTREND_PERIOD,
                                multiplier=Config.SUPERTREND_MULTIPLIER,
                                trend_filter_period=Config.TREND_FILTER_PERIOD,
                            )
                        try:
                            await self.client.set_leverage(Config.LEVERAGE, sym)
                        except:
                            pass
                        # 启动该币种的交易循环
                        task = asyncio.create_task(self._run_symbol(sym))
                        self._tasks.append(task)
                        await asyncio.sleep(2.0)  # 错峰，避免并发死锁
                    
                    print(f"  ✅ 共 {len(self.tradeable_symbols)} 个币种在监控中")
                    db.log("INFO", f"【新闻扫描】新增 {len(new_symbols)} 个币种: {', '.join(new_symbols)}")
                
            except Exception as e:
                print(f"  ⚠️ 新闻扫描异常: {e}")
            
            # 每小时跑一次
            await asyncio.sleep(3600)

    async def _announce_monitor(self):
        """每30分钟检查币安新上架/下架合约"""
        from src.news.binance_announce import check_new_listings
        await asyncio.sleep(300)  # 等引擎启动5分钟
        while self._running:
            try:
                if not Config.BINANCE_ANNOUNCE_ENABLED:
                    await asyncio.sleep(1800)
                    continue
                
                changes = await check_new_listings(self.client)
                for c in changes:
                    if c["action"] == "listed":
                        sym = c["symbol"]
                        coin = c["coin"]
                        if sym not in self.tradeable_symbols and sym not in self._positions:
                            self.tradeable_symbols.append(sym)
                            # 初始化策略
                            if Config.STRATEGY == "atr_breakout":
                                self.strategies[sym] = ATRBreakoutStrategy(
                                    atr_period=Config.ATR_PERIOD,
                                    channel_multiplier=Config.ATR_CHANNEL_MULTIPLIER,
                                    volume_ratio=Config.ATR_VOLUME_RATIO,
                                    momentum_candles=Config.ATR_MOMENTUM_CANDLES,
                                )
                            else:
                                self.strategies[sym] = SuperTrendStrategy(
                                    period=Config.SUPERTREND_PERIOD,
                                    multiplier=Config.SUPERTREND_MULTIPLIER,
                                    trend_filter_period=Config.TREND_FILTER_PERIOD,
                                )
                            try:
                                await self.client.set_leverage(Config.LEVERAGE, sym)
                            except:
                                pass
                            task = asyncio.create_task(self._run_symbol(sym))
                            self._tasks.append(task)
                            print(f"  🆕 币安新合约上线: {sym} 已加入监控")
                            db.log("INFO", f"【币安公告】新合约上线: {sym}")
                    elif c["action"] == "delisted":
                        sym = c["symbol"]
                        if sym in self.tradeable_symbols:
                            self.tradeable_symbols.remove(sym)
                            if sym in self.strategies:
                                del self.strategies[sym]
                            print(f"  🗑️ 币安合约下架: {sym} 已移除监控")
                            db.log("INFO", f"【币安公告】合约下架: {sym}")
            except Exception as e:
                print(f"  ⚠️ 公告监控异常: {e}")
            await asyncio.sleep(1800)  # 30分钟

    async def _whale_monitor(self):
        """每20分钟检查鲸鱼大额转账"""
        from src.news.whale_alert import fetch_whale_alerts, check_whale_impact
        await asyncio.sleep(600)  # 等引擎启动10分钟
        while self._running:
            try:
                if not Config.WHALE_ALERT_ENABLED:
                    await asyncio.sleep(1200)
                    continue
                
                alerts = await fetch_whale_alerts(limit=20)
                if not alerts:
                    await asyncio.sleep(1200)
                    continue
                
                # 检查是否影响我们监控的币种
                monitored = {s.split("/")[0] for s in self.tradeable_symbols}
                monitored.update(self._positions.keys())
                impact = check_whale_impact(monitored, alerts)
                
                for coin, coin_alerts in impact.items():
                    for a in coin_alerts[:2]:  # 最多报2条
                        emoji = "🚨" if a["type"] == "liquidation" else ("📊" if a["type"] == "oi_surge" else "🐋")
                        msg = f"{emoji} 鲸鱼警报 {coin}: {a['detail']}"
                        print(f"  {msg[:100]}")
                        db.log("INFO", f"【鲸鱼】{msg[:120]}")
            except Exception as e:
                print(f"  ⚠️ 鲸鱼监控异常: {e}")
            await asyncio.sleep(1200)  # 20分钟

    async def _event_calendar_check(self):
        """每15分钟检查是否有高风险事件临近"""
        await asyncio.sleep(120)
        while self._running:
            try:
                if not Config.EVENT_CALENDAR_ENABLED:
                    await asyncio.sleep(900)
                    continue
                
                risk = check_event_risk()
                if risk:
                    print(f"  📅 高风险事件临近: {risk['label']} ({risk['date']})")
                    print(f"  ⛔ 暂停开新仓 {risk['pause_hours']} 小时")
                    db.log("WARNING", f"【事件日历】{risk['label']} {risk['date']} 临近，暂停开仓")
            except Exception as e:
                pass
            await asyncio.sleep(900)  # 15分钟
