"""
SuperTrend 趋势跟踪策略
- 核心指标：SuperTrend (ATR-based trailing stop)
- 辅助过滤：EMA趋势过滤，避免震荡期假信号
- 信号输出：LONG / SHORT / EXIT
"""
import numpy as np
import pandas as pd
from typing import Tuple


def calculate_atr(df: pd.DataFrame, period: int = 10) -> pd.Series:
    """计算 ATR (Average True Range)"""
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

    # Wilder's smoothed ATR
    atr = np.zeros_like(tr)
    atr[0] = tr[0]
    for i in range(1, len(tr)):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period

    return pd.Series(atr, index=df.index)


def calculate_supertrend(
    df: pd.DataFrame, period: int = 10, multiplier: float = 3.0
) -> pd.DataFrame:
    """
    计算 SuperTrend 指标

    返回:
        df 新增列:
        - supertrend_upper: 上轨（做空参考线）
        - supertrend_lower: 下轨（做多参考线）
        - supertrend_direction: 1=多头趋势, -1=空头趋势
        - supertrend_signal: BUY / SELL / HOLD
    """
    df = df.copy()
    atr = calculate_atr(df, period)
    hl2 = (df["high"] + df["low"]) / 2

    upper_band = hl2 + multiplier * atr
    lower_band = hl2 - multiplier * atr

    supertrend = np.zeros(len(df))
    direction = np.zeros(len(df))

    for i in range(1, len(df)):
        # 上轨计算
        if direction[i - 1] == -1:  # 之前是空头
            upper_band.iloc[i] = min(upper_band.iloc[i], upper_band.iloc[i - 1])
        else:
            upper_band.iloc[i] = upper_band.iloc[i]

        # 下轨计算
        if direction[i - 1] == 1:  # 之前是多头
            lower_band.iloc[i] = max(lower_band.iloc[i], lower_band.iloc[i - 1])
        else:
            lower_band.iloc[i] = lower_band.iloc[i]

        # 趋势判定
        close = df["close"].iloc[i]
        if direction[i - 1] == 1:  # 之前多头
            if close < supertrend[i - 1]:
                direction[i] = -1  # 转空
            else:
                direction[i] = 1
        else:  # 之前空头
            if close > supertrend[i - 1]:
                direction[i] = 1  # 转多
            else:
                direction[i] = -1

        supertrend[i] = lower_band.iloc[i] if direction[i] == 1 else upper_band.iloc[i]

    df["supertrend"] = supertrend
    df["supertrend_direction"] = direction
    df["supertrend_upper"] = upper_band
    df["supertrend_lower"] = lower_band

    # 生成信号
    df["supertrend_signal"] = "HOLD"
    df.loc[(df["supertrend_direction"] == 1) & (df["supertrend_direction"].shift(1) == -1), "supertrend_signal"] = "BUY"
    df.loc[(df["supertrend_direction"] == -1) & (df["supertrend_direction"].shift(1) == 1), "supertrend_signal"] = "SELL"

    return df


class SuperTrendStrategy:
    """
    SuperTrend 趋势跟踪策略

    使用方法:
        strategy = SuperTrendStrategy(period=10, multiplier=3.0, trend_filter_period=50)
        signal = strategy.analyze(df)  # 返回 'LONG', 'SHORT', 'EXIT_LONG', 'EXIT_SHORT', 'HOLD'
    """

    def __init__(
        self,
        period: int = 10,
        multiplier: float = 3.0,
        trend_filter_period: int = 50,
    ):
        self.period = period
        self.multiplier = multiplier
        self.trend_filter_period = trend_filter_period
        self._in_position: str | None = None  # 'LONG' or 'SHORT' or None

    def analyze(self, df: pd.DataFrame) -> str:
        """
        分析K线数据，返回交易信号

        参考指标：
        - SuperTrend(10, 3.0)：主趋势方向
        - EMA50：趋势过滤，只顺大势
        - 成交量确认：Volume > SMA20(volume)×0.5，避免死寂行情入场
        - RSI(14)：超买>70不做多，超卖<30不做空

        参数:
            df: 包含 open, high, low, close, volume 的 DataFrame

        返回:
            'LONG' | 'SHORT' | 'EXIT_LONG' | 'EXIT_SHORT' | 'HOLD'
        """
        if len(df) < max(self.period * 2, self.trend_filter_period + 10):
            return "HOLD"

        df_st = calculate_supertrend(df, self.period, self.multiplier)

        # 获取最新信号
        last = df_st.iloc[-1]
        prev = df_st.iloc[-2]

        # ===== 1. EMA 趋势过滤（大方向判断） =====
        ema = df["close"].ewm(span=self.trend_filter_period, adjust=False).mean()
        current_ema = ema.iloc[-1]
        prev_ema = ema.iloc[-2]
        ema_trend = "UP" if current_ema > prev_ema else "DOWN"

        # 价格相对EMA的位置（确认趋势强度）
        current_close = df["close"].iloc[-1]
        above_ema = current_close > current_ema

        # ===== 2. 成交量确认 =====
        current_vol = df["volume"].iloc[-1]
        vol_sma20 = df["volume"].rolling(20).mean().iloc[-1]
        vol_ratio = current_vol / vol_sma20 if vol_sma20 > 0 else 1.0
        # 成交量不足30%均量 → 死寂行情，不入场（从50%放宽到30%）
        volume_ok = vol_ratio >= 0.3

        # ===== 3. RSI 极端超买超卖过滤（只拦极端情况） =====
        delta = df["close"].diff()
        gain = delta.clip(lower=0)
        loss = (-delta).clip(lower=0)
        avg_gain = gain.rolling(14).mean().iloc[-1]
        avg_loss = loss.rolling(14).mean().iloc[-1]
        if avg_loss == 0:
            rsi = 100.0
        else:
            rs = avg_gain / avg_loss
            rsi = 100 - (100 / (1 + rs))
        # 只拦极端情况：RSI>90不做多，RSI<10不做空
        not_extreme_overbought = rsi < 90
        not_extreme_oversold = rsi > 10

        # ===== 4. 趋势强度过滤（价格远离SuperTrend线才入场） =====
        atr = calculate_atr(df, self.period).iloc[-1]
        st_line = last["supertrend"]
        strength = abs(current_close - st_line) / atr if atr > 0 else 0
        # 强度>0.5ATR才算有效突破（过滤刚翻多就翻回来的假信号）
        strength_ok = strength > 0.5

        # SuperTrend 方向变化
        st_direction = last["supertrend_direction"]
        prev_direction = prev["supertrend_direction"]
        signal = "HOLD"

        # ===== 入场信号（检测 SuperTrend 方向转换） =====

        # 做多信号：SuperTrend 从空翻多
        if st_direction == 1 and prev_direction == -1:
            # 已有空头持仓 → ST翻转是退出信号，不是入场
            if self._in_position == "SHORT":
                self._in_position = None
                signal = "EXIT_SHORT"
            elif ema_trend == "UP" and above_ema and not_extreme_overbought and volume_ok and strength_ok:
                self._in_position = "LONG"
                signal = "LONG"

        # 做空信号：SuperTrend 从多翻空
        elif st_direction == -1 and prev_direction == 1:
            # 已有多头持仓 → ST翻转是退出信号，不是入场
            if self._in_position == "LONG":
                self._in_position = None
                signal = "EXIT_LONG"
            elif ema_trend == "DOWN" and not above_ema and not_extreme_oversold and volume_ok and strength_ok:
                self._in_position = "SHORT"
                signal = "SHORT"

        # ===== 退出信号（持仓状态下检测趋势反转） =====
        if self._in_position == "LONG" and st_direction == -1:
            self._in_position = None
            signal = "EXIT_LONG"

        elif self._in_position == "SHORT" and st_direction == 1:
            self._in_position = None
            signal = "EXIT_SHORT"

        return signal

    def get_current_trend(self, df: pd.DataFrame) -> dict:
        """返回当前趋势状态详情"""
        if len(df) < self.period * 2:
            return {"direction": "UNKNOWN", "strength": 0}

        df_st = calculate_supertrend(df, self.period, self.multiplier)
        last = df_st.iloc[-1]
        atr = calculate_atr(df, self.period).iloc[-1]
        current_price = df["close"].iloc[-1]

        # 趋势强度：价格与SuperTrend线的距离（ATR倍数）
        distance = abs(current_price - last["supertrend"]) / atr if atr > 0 else 0

        # 成交量
        vol_sma20 = df["volume"].rolling(20).mean().iloc[-1] if len(df) >= 20 else 0
        vol_ratio = (df["volume"].iloc[-1] / vol_sma20) if vol_sma20 > 0 else 1.0

        return {
            "direction": "UP" if last["supertrend_direction"] == 1 else "DOWN",
            "price": current_price,
            "supertrend_line": last["supertrend"],
            "atr": atr,
            "strength": round(distance, 2),
            "signal": last["supertrend_signal"],
            "volume_ratio": round(vol_ratio, 2),
        }
