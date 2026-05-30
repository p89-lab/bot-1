"""
市场状态识别模块
判断当前市场是趋势市还是震荡市，指导策略选择

指标：
- ADX (Average Directional Index): >25趋势, <20震荡
- DI+/DI- 方向: +DI > -DI 为上涨趋势，反之下跌趋势
- 价格与MA关系: 辅助确认

输出：
- "trending_up": 上涨趋势 → ATR突破可以做多
- "trending_down": 下跌趋势 → ATR突破可以做空
- "ranging": 震荡 → 均值回归策略适用
- "transition": 方向不明 → 暂停交易
"""

import numpy as np
import pandas as pd
import warnings


def calculate_adx(df: pd.DataFrame, period: int = 14) -> dict:
    """
    计算 ADX 及相关指标

    Returns:
        {
            "adx": float,          # ADX值
            "plus_di": float,      # +DI
            "minus_di": float,     # -DI
            "trend_strength": str, # "strong" / "moderate" / "weak"
            "direction": str,      # "up" / "down"
        }
    """
    high = df["high"].values
    low = df["low"].values
    close = df["close"].values

    # True Range
    prev_close = np.roll(close, 1)
    prev_close[0] = close[0]
    tr = np.maximum(
        high - low,
        np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)),
    )

    # Directional Movement
    up_move = high - np.roll(high, 1)
    down_move = np.roll(low, 1) - low
    up_move[0] = 0
    down_move[0] = 0

    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0)

    # Wilder's smoothing
    atr = np.zeros_like(tr)
    atr[:period] = np.nan
    atr[period - 1] = tr[:period].mean()

    plus_di = np.zeros_like(tr)
    plus_di[:period] = np.nan
    plus_di[period - 1] = 100 * plus_dm[:period].sum() / tr[:period].sum()

    minus_di = np.zeros_like(tr)
    minus_di[:period] = np.nan
    minus_di[period - 1] = 100 * minus_dm[:period].sum() / tr[:period].sum()

    for i in range(period, len(tr)):
        with np.errstate(divide='ignore', invalid='ignore', over='ignore'):
            atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
            plus_di[i] = (plus_di[i - 1] * (period - 1) + plus_dm[i]) / period
            plus_di[i] = 100 * plus_di[i] / atr[i] if atr[i] > 0 else 0
            minus_di[i] = (minus_di[i - 1] * (period - 1) + minus_dm[i]) / period
            minus_di[i] = 100 * minus_di[i] / atr[i] if atr[i] > 0 else 0

    # ADX = smoothed average of DX
    dx = np.abs(plus_di - minus_di) / (plus_di + minus_di + 1e-10) * 100
    adx = np.zeros_like(dx)
    adx[:period * 2 - 2] = np.nan
    adx[period * 2 - 2] = dx[period - 1 : period * 2 - 1].mean()

    for i in range(period * 2 - 1, len(dx)):
        with np.errstate(divide='ignore', invalid='ignore', over='ignore'):
            adx[i] = (adx[i - 1] * (period - 1) + dx[i]) / period

    current_adx = adx[-1]
    current_plus = plus_di[-1]
    current_minus = minus_di[-1]

    # 趋势强度
    if current_adx > 40:
        strength = "strong"
    elif current_adx > 25:
        strength = "moderate"
    else:
        strength = "weak"

    # 方向
    if current_plus > current_minus:
        direction = "up"
    else:
        direction = "down"

    return {
        "adx": round(float(current_adx), 2),
        "plus_di": round(float(current_plus), 2),
        "minus_di": round(float(current_minus), 2),
        "trend_strength": strength,
        "direction": direction,
    }


def detect_market_state(df: pd.DataFrame, adx_period: int = 14) -> dict:
    """
    检测市场状态

    Returns:
        {
            "state": "trending_up" | "trending_down" | "ranging" | "transition",
            "adx": float,
            "confidence": float,     # 0-1, 状态置信度
            "description": str,      # 中文描述
            "strategy_ok": {         # 各策略是否适用
                "atr_breakout": bool,
                "mean_reversion": bool,
            }
        }
    """
    adx_data = calculate_adx(df, adx_period)
    adx = adx_data["adx"]
    direction = adx_data["direction"]
    strength = adx_data["trend_strength"]

    # 价格距离MA20的位置（辅助判断）
    close = df["close"].values
    ma20 = np.mean(close[-20:]) if len(close) >= 20 else close[-1]
    price_vs_ma = (close[-1] - ma20) / ma20 * 100  # 百分比

    # === 状态判定 ===
    # NaN保护：ADX计算异常时默认放行（不拦截信号）
    if np.isnan(adx):
        state = "transition"
        confidence = 0.5
        desc = f"ADX计算异常(NaN)，默认放行"
    elif adx >= 25:
        # 趋势市
        state = f"trending_{direction}"
        if strength == "strong":
            confidence = 0.9
            desc = f"强{'上涨' if direction == 'up' else '下跌'}趋势 (ADX={adx})"
        else:
            # 检查价格是否与DI方向一致
            if (direction == "up" and price_vs_ma > 0) or (direction == "down" and price_vs_ma < 0):
                confidence = 0.75
                desc = f"{'上涨' if direction == 'up' else '下跌'}趋势 (ADX={adx}, 价格确认)"
            else:
                confidence = 0.55
                desc = f"{'上涨' if direction == 'up' else '下跌'}趋势 (ADX={adx}, 价格背离)"
    else:
        # ADX < 25 → 震荡/过渡 → 均值回归适用
        state = "ranging"
        confidence = 0.8 if adx < 15 else 0.55
        desc = f"震荡/过渡 (ADX={adx})"

    return {
        "state": state,
        "adx": adx,
        "adx_data": adx_data,
        "confidence": round(confidence, 2),
        "description": desc,
        "strategy_ok": {
            # NaN时全放行，不拦信号；正常情况按状态判断
            "atr_breakout": True if np.isnan(adx) else state in ("trending_up", "trending_down"),
            "mean_reversion": True if np.isnan(adx) else state == "ranging",
        },
    }
