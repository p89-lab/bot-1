"""
工具函数模块
"""
from datetime import datetime
import json


def timestamp_to_str(ts: int) -> str:
    """时间戳转可读字符串"""
    return datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d %H:%M:%S")


def format_price(price: float) -> str:
    """格式化价格显示"""
    if price >= 10000:
        return f"${price:,.2f}"
    elif price >= 1:
        return f"${price:.4f}"
    else:
        return f"${price:.6f}"


def truncate_float(value: float, decimals: int = 3) -> float:
    """截断小数，不四舍五入"""
    factor = 10 ** decimals
    return int(value * factor) / factor
