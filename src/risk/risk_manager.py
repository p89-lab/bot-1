"""
风控管理模块
- 仓位计算（固定比例仓位管理）
- 止损止盈（基于ATR动态设置）
- 总风控（每日回撤限制、最大回撤限制）
- 持仓数量限制
- 🧊 冻结自动解冻：触发后24小时自动恢复
"""
import time
from datetime import datetime
from typing import Optional
from src.config import Config


class RiskManager:
    """风控管理器"""

    def __init__(self):
        # 风控状态
        self._daily_pnl = 0.0
        self._peak_balance = 0.0
        self._initial_balance = 0.0
        self._day_start_balance = 0.0
        self._last_day_str = ""         # 日期字符串，用于每日重置
        self._is_frozen = False          # 是否触发风控冻结
        self._frozen_at = 0.0            # 冻结时间戳（用于24h自动解冻）
        self._total_trades = 0
        self._winning_trades = 0

    def update_balance(self, total_balance: float):
        """更新账户余额并检查风控"""
        now = time.time()
        today_str = datetime.now().strftime("%Y%m%d")

        # 每日重置（基于日期字符串，重启也不会丢）
        if self._last_day_str and self._last_day_str != today_str:
            self._daily_pnl = 0.0
            self._day_start_balance = total_balance
        self._last_day_str = today_str

        if self._initial_balance == 0:
            self._initial_balance = total_balance
            self._day_start_balance = total_balance

        self._peak_balance = max(self._peak_balance, total_balance)

        # 🧊 自动解冻：冻结超过24小时自动恢复
        if self._is_frozen and self._frozen_at > 0:
            if now - self._frozen_at > 86400:  # 24小时
                self.unfreeze()

    def calculate_position_size(self, total_balance: float, current_price: float, atr: float, fg_multiplier: float = 1.0) -> float:
        """
        计算开仓数量（张数）

        基于固定比例仓位管理:
        - 按账户余额的 POSITION_SIZE_PERCENT% 开仓
        - 再根据ATR动态调整，波动大时降低仓位
        - 恐惧贪婪指数调节：恐惧加仓，贪婪减仓
        """
        if self._is_frozen:
            return 0.0

        base_amount = total_balance * (Config.POSITION_SIZE_PERCENT / 100)

        # ATR动态调整：ATR越大仓位越小
        if atr > 0 and current_price > 0:
            atr_percent = (atr / current_price) * 100
            if atr_percent > 2.0:  # 波动 > 2%
                adjustment = 2.0 / atr_percent
                base_amount *= min(adjustment, 1.0)

        # 恐惧贪婪指数调节
        if fg_multiplier != 1.0:
            base_amount *= fg_multiplier

        # 杠杆放大
        position_value = base_amount * Config.LEVERAGE

        # 转换为合约张数
        quantity = position_value / current_price

        # 最小下单量限制（币安合约最小0.001 BTC）
        min_qty = 0.001
        quantity = max(quantity, min_qty)

        # 精度限制（币安合约精度）
        return round(quantity, 3)

    def calculate_stop_loss(self, entry_price: float, atr: float, side: str) -> float:
        """计算动态止损价"""
        distance = atr * Config.STOP_LOSS_ATR_MULTIPLIER
        if side == "LONG":
            return entry_price - distance
        else:
            return entry_price + distance

    def calculate_take_profit(self, entry_price: float, stop_price: float, side: str) -> float:
        """计算动态止盈价（基于风险回报比）"""
        risk_distance = abs(entry_price - stop_price)
        reward_distance = risk_distance * Config.TAKE_PROFIT_RATIO

        if side == "LONG":
            return entry_price + reward_distance
        else:
            return entry_price - reward_distance

    def check_drawdown(self, current_balance: float) -> tuple[bool, str]:
        """
        检查回撤限制
        返回: (是否触发风控, 说明文字)
        """
        if self._initial_balance == 0:
            return False, ""

        # 累计回撤
        total_drawdown = ((self._initial_balance - current_balance) / self._initial_balance) * 100
        if total_drawdown >= Config.MAX_TOTAL_DRAWDOWN:
            self._is_frozen = True
            self._frozen_at = time.time()
            return True, f"🔥 累计回撤 {total_drawdown:.1f}%，超过限制 {Config.MAX_TOTAL_DRAWDOWN}%，系统冻结！24h后自动解冻"

        # 每日回撤
        if self._day_start_balance > 0:
            day_drawdown = ((self._day_start_balance - current_balance) / self._day_start_balance) * 100
            if day_drawdown >= Config.MAX_DAILY_DRAWDOWN:
                self._is_frozen = True
                self._frozen_at = time.time()
                return True, f"🔥 当日回撤 {day_drawdown:.1f}%，超过限制 {Config.MAX_DAILY_DRAWDOWN}%，系统冻结！24h后自动解冻"

        return False, ""

    def can_open_position(self, current_positions: int) -> tuple[bool, str]:
        """检查是否可以开新仓"""
        if self._is_frozen:
            return False, "系统已冻结"

        if current_positions >= Config.MAX_POSITIONS:
            return False, f"已达最大持仓数 ({Config.MAX_POSITIONS})"

        return True, "OK"

    def record_trade(self, pnl: float):
        """记录交易结果"""
        self._total_trades += 1
        if pnl > 0:
            self._winning_trades += 1
        self._daily_pnl += pnl

    def unfreeze(self):
        """手动/自动解除冻结"""
        if self._is_frozen:
            from datetime import datetime
            frozen_duration = time.time() - self._frozen_at if self._frozen_at > 0 else 0
            self._is_frozen = False
            self._frozen_at = 0.0
            self._peak_balance = 0.0
            # 重置基准，避免解冻后立即再次触发
            if hasattr(self, '_initial_balance') and self._initial_balance > 0:
                pass  # 保留 initial_balance 用于累计统计
            print(f"  🧊 风控已解冻（冻结时长: {frozen_duration/3600:.1f}小时）")

    @property
    def stats(self) -> dict:
        """获取风控统计"""
        win_rate = (self._winning_trades / self._total_trades * 100) if self._total_trades > 0 else 0
        return {
            "total_trades": self._total_trades,
            "win_rate": round(win_rate, 1),
            "daily_pnl": round(self._daily_pnl, 2),
            "is_frozen": self._is_frozen,
            "peak_balance": round(self._peak_balance, 2),
        }

    @property
    def is_frozen(self) -> bool:
        return self._is_frozen
