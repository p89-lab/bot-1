"""
ATR通道突破策略 - 替代SuperTrend
核心：价格突破ATR通道（SMA20±ATR×2）+ 量能确认 + 动量确认
输出：LONG / SHORT / HOLD（不输出EXIT，由引擎出场逻辑统一管理）
"""
import numpy as np
import pandas as pd


def calculate_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder's smoothed ATR"""
    high = df["high"].values
    low = df["low"].values
    close = df["close"].values

    prev_close = np.roll(close, 1)
    prev_close[0] = close[0]

    tr = np.maximum(
        high - low,
        np.maximum(
            np.abs(high - prev_close),
            np.abs(low - prev_close),
        ),
    )

    atr = np.zeros_like(tr)
    atr[0] = tr[:period].mean()  # 初始用简单均值
    for i in range(1, len(tr)):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period

    return pd.Series(atr, index=df.index)


class ATRBreakoutStrategy:
    """
    ATR通道突破策略

    入场条件：
    1. 价格突破SMA20 ± ATR×2 通道
    2. 成交量 ≥ SMA20(成交量) × 1.5（强势突破）
    3. 连续3根K线同向（确认趋势）
    4. 突破时K线力度：收盘价距通道线 > ATR×0.3（有效突破）

    不输出EXIT信号，统一由引擎出场逻辑管理。
    """

    def __init__(
        self,
        atr_period: int = 14,
        channel_multiplier: float = 2.0,
        volume_ratio: float = 1.5,
        momentum_candles: int = 3,
    ):
        self.atr_period = atr_period
        self.channel_multiplier = channel_multiplier
        self.volume_ratio = volume_ratio
        self.momentum_candles = momentum_candles
        self._in_position: str | None = None

    def analyze(self, df: pd.DataFrame) -> str:
        """
        返回: 'LONG' | 'SHORT' | 'HOLD'
        不返回EXIT - 由引擎统一出场逻辑处理
        """
        min_bars = max(self.atr_period * 2, 21)
        if len(df) < min_bars:
            return "HOLD"

        # ===== 1. 计算指标 =====
        atr = calculate_atr(df, self.atr_period)
        sma20 = df["close"].rolling(20).mean()
        current_atr = atr.iloc[-1]
        current_sma = sma20.iloc[-1]
        current_close = df["close"].iloc[-1]
        current_vol = df["volume"].iloc[-1]

        # 通道
        upper_band = current_sma + current_atr * self.channel_multiplier
        lower_band = current_sma - current_atr * self.channel_multiplier

        # 前一根
        prev_close = df["close"].iloc[-2]
        prev_upper = sma20.iloc[-2] + atr.iloc[-2] * self.channel_multiplier
        prev_lower = sma20.iloc[-2] - atr.iloc[-2] * self.channel_multiplier

        # ===== 2. 突破检测 =====
        # LONG: 当前收盘突破上轨 且 前一根在上轨下方
        breakout_up = current_close > upper_band and prev_close <= prev_upper
        # SHORT: 当前收盘跌破下轨 且 前一根在下轨上方
        breakout_down = current_close < lower_band and prev_close >= prev_lower

        if not breakout_up and not breakout_down:
            return "HOLD"

        # ===== 3. 成交量确认 =====
        vol_sma20 = df["volume"].rolling(20).mean().iloc[-1]
        vol_ok = (current_vol / vol_sma20) >= self.volume_ratio if vol_sma20 > 0 else False
        if not vol_ok:
            return "HOLD"

        # ===== 4. 动量确认：连续N根K线同向 =====
        n = self.momentum_candles
        momentum_ok = False
        if breakout_up:
            # 最近N根K线收盘价连续上涨
            momentum_ok = all(
                df["close"].iloc[-(i)] > df["close"].iloc[-(i + 1)]
                for i in range(1, n)
            )
        elif breakout_down:
            momentum_ok = all(
                df["close"].iloc[-(i)] < df["close"].iloc[-(i + 1)]
                for i in range(1, n)
            )
        if not momentum_ok:
            return "HOLD"

        # ===== 5. 突破力度确认：K线实体够大 =====
        if breakout_up:
            breakout_strength = (current_close - upper_band) / current_atr
            if breakout_strength < 0.3:  # 突破太浅，假信号
                return "HOLD"
            self._in_position = "LONG"
            return "LONG"

        elif breakout_down:
            breakout_strength = (lower_band - current_close) / current_atr
            if breakout_strength < 0.3:
                return "HOLD"
            self._in_position = "SHORT"
            return "SHORT"

        return "HOLD"

    def get_current_trend(self, df: pd.DataFrame) -> dict:
        """返回当前趋势状态，用于面板展示"""
        if len(df) < self.atr_period:
            return {"direction": "UNKNOWN", "strength": 0}

        atr = calculate_atr(df, self.atr_period)
        sma20 = df["close"].rolling(20).mean()
        current_close = df["close"].iloc[-1]
        current_sma = sma20.iloc[-1]
        current_atr = atr.iloc[-1]

        upper_band = current_sma + current_atr * self.channel_multiplier
        lower_band = current_sma - current_atr * self.channel_multiplier

        # 方向：价格在SMA上方 → UP
        direction = "UP" if current_close > current_sma else "DOWN"

        # 强度：价格距SMA的ATR倍数
        strength = abs(current_close - current_sma) / current_atr if current_atr > 0 else 0

        # 距通道距离
        dist_to_upper = (upper_band - current_close) / current_atr if current_atr > 0 else 0
        dist_to_lower = (current_close - lower_band) / current_atr if current_atr > 0 else 0

        vol_sma20 = df["volume"].rolling(20).mean().iloc[-1] if len(df) >= 20 else 0
        vol_ratio = (df["volume"].iloc[-1] / vol_sma20) if vol_sma20 > 0 else 1.0

        return {
            "direction": direction,
            "price": current_close,
            "sma20": current_sma,
            "upper_band": upper_band,
            "lower_band": lower_band,
            "atr": current_atr,
            "strength": round(strength, 2),
            "dist_upper": round(dist_to_upper, 2),
            "dist_lower": round(dist_to_lower, 2),
            "volume_ratio": round(vol_ratio, 2),
            "signal": f"{direction} 上轨{dist_to_upper:.1f}ATR 下轨{dist_to_lower:.1f}ATR",
        }
