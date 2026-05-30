"""
配置管理模块
从 .env 文件读取配置，提供统一的配置访问接口
"""
import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    """统一配置类"""

    # ===== 币安API =====
    BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "")
    BINANCE_SECRET_KEY = os.getenv("BINANCE_SECRET_KEY", "")

    # ===== 交易配置 =====
    SYMBOLS = os.getenv("SYMBOLS", "BTCUSDT").split(",")
    LEVERAGE = int(os.getenv("LEVERAGE", "10"))
    POSITION_SIZE_PERCENT = float(os.getenv("POSITION_SIZE_PERCENT", "5"))
    MAX_POSITIONS = int(os.getenv("MAX_POSITIONS", "15"))

    # ===== 策略选择 =====
    # "atr_breakout" 或 "supertrend"
    STRATEGY = os.getenv("STRATEGY", "atr_breakout")

    # ===== SuperTrend 参数（仅当 STRATEGY="supertrend" 时使用） =====
    SUPERTREND_PERIOD = int(os.getenv("SUPERTREND_PERIOD", "10"))
    SUPERTREND_MULTIPLIER = float(os.getenv("SUPERTREND_MULTIPLIER", "3.0"))
    TREND_FILTER_PERIOD = int(os.getenv("TREND_FILTER_PERIOD", "50"))

    # ===== ATR突破策略参数 =====
    ATR_PERIOD = int(os.getenv("ATR_PERIOD", "14"))
    ATR_CHANNEL_MULTIPLIER = float(os.getenv("ATR_CHANNEL_MULTIPLIER", "2.0"))
    ATR_VOLUME_RATIO = float(os.getenv("ATR_VOLUME_RATIO", "1.5"))
    ATR_MOMENTUM_CANDLES = int(os.getenv("ATR_MOMENTUM_CANDLES", "3"))

    # ===== ATR动态止损止盈（自适应各币种波动率）=====
    STOP_LOSS_ATR = float(os.getenv("STOP_LOSS_ATR", "2.0"))   # 止损=ATR×2
    TAKE_PROFIT_ATR = float(os.getenv("TAKE_PROFIT_ATR", "3.0"))  # 止盈目标=ATR×3
    BREAKEVEN_ATR = float(os.getenv("BREAKEVEN_ATR", "1.5"))  # 保本触发=ATR×1.5
    ATR_RISK_MODE = os.getenv("ATR_RISK_MODE", "false").lower() == "true"  # ST信号+ATR风控混合模式

    # ===== 固定百分比止损止盈（仅当 STRATEGY="supertrend" 时使用） =====
    STOP_LOSS_PERCENT = float(os.getenv("STOP_LOSS_PERCENT", "4.0"))    # 止损 4%
    TAKE_PROFIT_PERCENT = float(os.getenv("TAKE_PROFIT_PERCENT", "2.0")) # 2%平30%落袋
    BREAKEVEN_PERCENT = float(os.getenv("BREAKEVEN_PERCENT", "1.0"))    # 涨1%移止损到成本价

    # ===== 风控 =====
    STOP_LOSS_ATR_MULTIPLIER = float(os.getenv("STOP_LOSS_ATR_MULTIPLIER", "1.5"))
    TAKE_PROFIT_RATIO = float(os.getenv("TAKE_PROFIT_RATIO", "2.0"))
    MAX_TOTAL_MARGIN_PERCENT = float(os.getenv("MAX_TOTAL_MARGIN_PERCENT", "70"))

    MAX_DAILY_DRAWDOWN = float(os.getenv("MAX_DAILY_DRAWDOWN", "10"))
    MAX_TOTAL_DRAWDOWN = float(os.getenv("MAX_TOTAL_DRAWDOWN", "25"))

    # ===== 选币过滤 =====
    MIN_VOLUME_USD = float(os.getenv("MIN_VOLUME_USD", "5_000_000"))
    MAX_ATR_PERCENT = float(os.getenv("MAX_ATR_PERCENT", "8.0"))

    # TradFi/传统金融代币黑名单（需签币安额外协议才能交易）
    TRADFI_BLACKLIST = {
        "AAPL", "TSLA", "AMZN", "MSFT", "META", "GOOGL", "NVDA",
        "NFLX", "COIN", "MSTR", "BABA", "NIO", "SQ", "PYPL",
        "AMD", "INTC", "GME", "AMC", "SNAP", "UBER",
        "XAU",
        "PAXG",  # 黄金代币，需签币安协议
        # ETF/杠杆ETF（同样需签协议）
        "SOXL", "SOXS", "TQQQ", "SQQQ", "UVXY", "EWY",
        "SPY", "QQQ", "DIA", "IWM", "TLT", "GLD",
    }

    # ===== 固定监控列表 =====
    FIXED_WATCHLIST = [s.strip() for s in os.getenv("FIXED_WATCHLIST", "").split(",") if s.strip()]

    # ===== 告警配置 =====
    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

    # ===== 新闻情绪 =====
    BLOCKBEATS_API_KEY = os.getenv("BLOCKBEATS_API_KEY", "")

    # ===== 恐惧贪婪仓位调节 =====
    FEAR_GREED_ENABLED = os.getenv("FEAR_GREED_ENABLED", "true").lower() == "true"

    # ===== 事件日历预警 =====
    EVENT_CALENDAR_ENABLED = os.getenv("EVENT_CALENDAR_ENABLED", "true").lower() == "true"

    # ===== 币安公告监控 =====
    BINANCE_ANNOUNCE_ENABLED = os.getenv("BINANCE_ANNOUNCE_ENABLED", "true").lower() == "true"

    # ===== 鲸鱼警报 =====
    WHALE_ALERT_ENABLED = os.getenv("WHALE_ALERT_ENABLED", "true").lower() == "true"

    # ===== LLM新闻解读 =====
    NEWS_LLM_ENABLED = os.getenv("NEWS_LLM_ENABLED", "false").lower() == "true"

    # ===== BTC趋势过滤器 =====
    BTC_TREND_FILTER = os.getenv("BTC_TREND_FILTER", "false").lower() == "true"

    # ===== SuperTrend 1h 方向过滤器 =====
    SUPERTREND_FILTER = os.getenv("SUPERTREND_FILTER", "true").lower() == "true"
    SUPERTREND_FILTER_PERIOD = int(os.getenv("SUPERTREND_FILTER_PERIOD", "10"))
    SUPERTREND_FILTER_MULTIPLIER = float(os.getenv("SUPERTREND_FILTER_MULTIPLIER", "3.0"))

    # ===== 运行模式 =====
    TESTNET = os.getenv("TESTNET", "true").lower() == "true"

    @classmethod
    def validate(cls) -> list[str]:
        missing = []
        if not cls.BINANCE_API_KEY:
            missing.append("BINANCE_API_KEY")
        if not cls.BINANCE_SECRET_KEY:
            missing.append("BINANCE_SECRET_KEY")
        return missing
