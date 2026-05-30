"""
数据存储模块
使用 SQLite 记录所有交易操作、账户快照、策略信号
供可视化面板查询展示
"""
import sqlite3
import json
import os
import threading
from datetime import datetime
from typing import Optional


DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "trading_data.db")


class DataStore:
    """交易数据存储（线程安全）"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self._local = threading.local()
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        """获取当前线程的数据库连接"""
        if not hasattr(self._local, "conn") or self._local.conn is None:
            self._local.conn = sqlite3.connect(DB_PATH)
            self._local.conn.row_factory = sqlite3.Row
            self._local.conn.execute("PRAGMA journal_mode=WAL")
        return self._local.conn

    def _init_db(self):
        """初始化数据库表结构"""
        conn = self._get_conn()
        conn.executescript("""
            -- 交易记录
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,          -- LONG / SHORT
                entry_time TEXT NOT NULL,
                entry_price REAL NOT NULL,
                quantity REAL NOT NULL,
                leverage INTEGER DEFAULT 10,  -- 杠杆倍数
                exit_time TEXT,
                exit_price REAL,
                pnl REAL,                    -- 实际盈亏
                pnl_percent REAL,            -- 盈亏百分比
                status TEXT DEFAULT 'open',  -- open / closed
                reason TEXT,                 -- 开仓/平仓原因
                stop_loss REAL,
                take_profit REAL,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );

            -- 账户余额快照（每5分钟记录）
            CREATE TABLE IF NOT EXISTS balance_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                balance REAL NOT NULL,
                equity REAL NOT NULL,         -- 含未实现盈亏的总权益
                unrealized_pnl REAL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );

            -- 策略信号日志
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                signal TEXT NOT NULL,          -- LONG / SHORT / HOLD / EXIT
                price REAL NOT NULL,
                trend_direction TEXT,           -- UP / DOWN
                trend_strength REAL,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );

            -- 每日汇总
            CREATE TABLE IF NOT EXISTS daily_summary (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT UNIQUE NOT NULL,
                start_balance REAL NOT NULL,
                end_balance REAL NOT NULL,
                daily_pnl REAL NOT NULL,
                daily_pnl_percent REAL,
                total_trades INTEGER DEFAULT 0,
                win_trades INTEGER DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );

            -- 系统日志
            CREATE TABLE IF NOT EXISTS system_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT NOT NULL,          -- INFO / WARN / ERROR
                message TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );

            CREATE INDEX IF NOT EXISTS idx_trades_entry ON trades(entry_time);
            CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
            CREATE INDEX IF NOT EXISTS idx_signals_created ON signals(created_at);
            CREATE INDEX IF NOT EXISTS idx_balance_ts ON balance_snapshots(timestamp);

            -- 实时系统状态（只有最新一条）
            CREATE TABLE IF NOT EXISTS system_status (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL,           -- 当前状态描述
                symbol TEXT,                    -- 正在操作的交易对
                action TEXT,                    -- 正在执行的动作
                uptime_seconds INTEGER DEFAULT 0,
                evolution_count INTEGER DEFAULT 0,  -- 引擎进化次数
                last_trade_time TEXT,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );

            -- 策略复盘日志（每小时一份思考记录）
            CREATE TABLE IF NOT EXISTS analysis_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                type TEXT NOT NULL DEFAULT 'hourly',  -- hourly / daily / weekly / suggestion
                title TEXT NOT NULL,
                content TEXT NOT NULL,           -- 完整复盘分析内容
                suggestions TEXT,                -- 参数建议（JSON）
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            );

            CREATE INDEX IF NOT EXISTS idx_analysis_type ON analysis_logs(type);
            CREATE INDEX IF NOT EXISTS idx_analysis_time ON analysis_logs(created_at);
        """)
        conn.commit()

    # ===== 交易记录 =====

    def record_trade_open(self, symbol: str, side: str, price: float,
                          quantity: float, reason: str = "",
                          stop_loss: float = 0, take_profit: float = 0,
                          leverage: int = 10) -> int:
        """记录开仓"""
        conn = self._get_conn()
        cursor = conn.execute(
            """INSERT INTO trades 
               (symbol, side, entry_time, entry_price, quantity, leverage, reason, stop_loss, take_profit)
               VALUES (?, ?, datetime('now', 'localtime'), ?, ?, ?, ?, ?, ?)""",
            (symbol, side, price, quantity, leverage, reason, stop_loss, take_profit)
        )
        conn.commit()
        return cursor.lastrowid

    def record_trade_close(self, trade_id: int, exit_price: float, pnl: float):
        """记录平仓"""
        conn = self._get_conn()
        # 计算盈亏百分比
        trade = conn.execute("SELECT * FROM trades WHERE id=?", (trade_id,)).fetchone()
        if trade:
            pnl_percent = (pnl / (trade["entry_price"] * trade["quantity"])) * 100
            conn.execute(
                """UPDATE trades SET 
                   exit_time=datetime('now', 'localtime'),
                   exit_price=?, pnl=?, pnl_percent=?, status='closed'
                   WHERE id=?""",
                (exit_price, pnl, pnl_percent, trade_id)
            )
            conn.commit()

    def update_trade_quantity(self, trade_id: int, new_quantity: float):
        """部分平仓后更新DB中的持仓数量（同步内存remaining_qty→DB quantity）"""
        conn = self._get_conn()
        conn.execute(
            "UPDATE trades SET quantity=? WHERE id=? AND status='open'",
            (new_quantity, trade_id)
        )
        conn.commit()

    def set_partial_tp_done(self, trade_id: int):
        """标记部分止盈已完成（持久化到DB，防止重启后重复执行）"""
        conn = self._get_conn()
        conn.execute(
            "UPDATE trades SET partial_tp_done=1 WHERE id=?",
            (trade_id,)
        )
        conn.commit()

    def is_partial_tp_done(self, trade_id: int) -> bool:
        """查询是否已执行过部分止盈"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT partial_tp_done FROM trades WHERE id=?",
            (trade_id,)
        ).fetchone()
        return bool(row and row[0])

    def update_trade_stop_loss(self, trade_id: int, stop_loss: float, take_profit: float = 0, stop_order_failed: bool = False):
        """持久化止损止盈价到DB（引擎重启后自盯盘止损可恢复）"""
        conn = self._get_conn()
        # 直接写入带标记的reason，覆盖旧的（不用COALESCE，否则已有reason不会被标记上）
        tag = " [自盯盘]" if stop_order_failed else ""
        conn.execute(
            "UPDATE trades SET stop_loss=?, take_profit=?, reason=? WHERE id=? AND status='open'",
            (stop_loss, take_profit, f'sl={stop_loss:.4f}{tag}', trade_id)
        )
        conn.commit()

    def get_trade_stop_loss(self, symbol: str, side: str) -> tuple:
        """从DB读取已保存的止损状态（用于引擎重启恢复）"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT id, stop_loss, take_profit, reason FROM trades WHERE symbol=? AND side=? AND status='open' ORDER BY id DESC LIMIT 1",
            (symbol, side)
        ).fetchone()
        if row and row["stop_loss"] and float(row["stop_loss"]) > 0:
            is_self_watch = "[自盯盘]" in (row["reason"] or "")
            return {
                "trade_id": row["id"],
                "stop_loss": float(row["stop_loss"]),
                "take_profit": float(row["take_profit"]) if row["take_profit"] else 0,
                "stop_order_failed": is_self_watch,
            }
        return None

    # ===== 账户快照 =====

    def record_balance(self, balance: float, equity: float, unrealized_pnl: float = 0):
        """记录账户余额快照"""
        conn = self._get_conn()
        conn.execute(
            "INSERT INTO balance_snapshots (timestamp, balance, equity, unrealized_pnl) VALUES (datetime('now', 'localtime'), ?, ?, ?)",
            (balance, equity, unrealized_pnl)
        )
        conn.commit()

    # ===== 信号日志 =====

    def record_signal(self, symbol: str, signal: str, price: float,
                      trend_direction: str = "", trend_strength: float = 0):
        """记录策略信号"""
        conn = self._get_conn()
        conn.execute(
            """INSERT INTO signals (symbol, signal, price, trend_direction, trend_strength)
               VALUES (?, ?, ?, ?, ?)""",
            (symbol, signal, price, trend_direction, trend_strength)
        )
        conn.commit()

    # ===== 系统日志 =====

    def log(self, level: str, message: str):
        """记录系统日志"""
        conn = self._get_conn()
        conn.execute(
            "INSERT INTO system_logs (level, message) VALUES (?, ?)",
            (level, message)
        )
        conn.commit()

    # ===== 每日汇总 =====

    def update_daily_summary(self, date: str, start_balance: float,
                             end_balance: float, total_trades: int, win_trades: int):
        """更新或创建每日汇总"""
        conn = self._get_conn()
        daily_pnl = end_balance - start_balance
        pnl_percent = (daily_pnl / start_balance * 100) if start_balance > 0 else 0
        conn.execute(
            """INSERT OR REPLACE INTO daily_summary 
               (date, start_balance, end_balance, daily_pnl, daily_pnl_percent, total_trades, win_trades)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (date, start_balance, end_balance, daily_pnl, pnl_percent, total_trades, win_trades)
        )
        conn.commit()

    # ===== 查询接口（供面板使用） =====

    def get_recent_trades(self, limit: int = 50) -> list:
        """获取最近交易记录"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_open_trades(self) -> list:
        """获取当前持仓"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM trades WHERE status='open' ORDER BY entry_time DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_balance_history(self, limit: int = 500) -> list:
        """获取余额历史"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM balance_snapshots ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        rows.reverse()
        return [dict(r) for r in rows]

    def get_latest_balance(self) -> dict:
        """获取最新余额"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM balance_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else {"balance": 0, "equity": 0}

    def get_daily_summaries(self, limit: int = 30) -> list:
        """获取每日汇总"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM daily_summary ORDER BY date DESC LIMIT ?", (limit,)
        ).fetchall()
        rows.reverse()
        return [dict(r) for r in rows]

    def get_recent_signals(self, limit: int = 100) -> list:
        """获取最近信号"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM signals ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_system_logs(self, limit: int = 100) -> list:
        """获取系统日志"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM system_logs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_stats(self) -> dict:
        """获取汇总统计"""
        conn = self._get_conn()
        stats = {}

        # 总交易数
        row = conn.execute(
            "SELECT COUNT(*) as total, SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) as wins "
            "FROM trades WHERE status='closed'"
        ).fetchone()
        stats["total_trades"] = row["total"]
        stats["win_trades"] = row["wins"] or 0
        stats["win_rate"] = round((row["wins"] / row["total"] * 100), 1) if row["total"] > 0 else 0

        # 当前持仓数
        row = conn.execute("SELECT COUNT(*) as cnt FROM trades WHERE status='open'").fetchone()
        stats["open_positions"] = row["cnt"]

        # 最新余额
        row = conn.execute("SELECT balance FROM balance_snapshots ORDER BY id DESC LIMIT 1").fetchone()
        latest_balance = row["balance"] if row else 0
        stats["latest_balance"] = latest_balance

        # 总盈亏 = 当前余额 - 初始本金100U（比SUM已平仓更准确，含浮动盈亏和手续费）
        INITIAL_CAPITAL = 100.0
        stats["total_pnl"] = round(latest_balance - INITIAL_CAPITAL, 2)

        return stats

    # ===== 实时状态 =====

    def update_status(self, status: str, symbol: str = "", action: str = "", uptime: int = 0):
        """更新实时系统状态（保留最新一条，进化计数持久保留）"""
        conn = self._get_conn()
        # 先保留当前进化次数
        current = conn.execute(
            "SELECT evolution_count FROM system_status ORDER BY id DESC LIMIT 1"
        ).fetchone()
        evo = current["evolution_count"] if current else 0
        conn.execute("DELETE FROM system_status")
        conn.execute(
            """INSERT INTO system_status (status, symbol, action, uptime_seconds, evolution_count)
               VALUES (?, ?, ?, ?, ?)""",
            (status, symbol, action, uptime, evo)
        )
        conn.commit()

    def touch_heartbeat(self, engine_id: str = ""):
        """轻量心跳：仅更新 system_status.created_at，不改变其他字段"""
        conn = self._get_conn()
        conn.execute(
            "UPDATE system_status SET created_at = datetime('now', 'localtime') "
            "WHERE id = (SELECT id FROM system_status ORDER BY id DESC LIMIT 1)"
        )
        conn.commit()

    def increment_evolution(self):
        """引擎进化次数 +1（每次更新代码重启后调用）"""
        conn = self._get_conn()
        # 先检查是否有行，没有则INSERT，有则UPDATE
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM system_status"
        ).fetchone()
        if row and row["cnt"] > 0:
            conn.execute(
                "UPDATE system_status SET evolution_count = COALESCE(evolution_count, 0) + 1"
            )
        else:
            conn.execute(
                "INSERT INTO system_status (status, symbol, action, uptime_seconds, evolution_count) "
                "VALUES ('启动中', '', '', 0, 1)"
            )
        conn.commit()
        row = conn.execute(
            "SELECT evolution_count FROM system_status ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row["evolution_count"] if row else 1

    def get_status(self) -> dict:
        """获取最新系统状态"""
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM system_status ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else {"status": "未启动", "action": ""}

    # ===== 复盘分析日志 =====

    def record_analysis(self, type: str, title: str, content: str, suggestions: str = ""):
        """记录复盘分析"""
        conn = self._get_conn()
        conn.execute(
            """INSERT INTO analysis_logs (type, title, content, suggestions)
               VALUES (?, ?, ?, ?)""",
            (type, title, content, suggestions)
        )
        conn.commit()

    def get_recent_analysis(self, limit: int = 50) -> list:
        """获取最新分析记录"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM analysis_logs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_latest_suggestion(self) -> dict:
        """获取最新参数建议"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM analysis_logs WHERE suggestions != '' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else {}


# 全局单例
store = DataStore()
