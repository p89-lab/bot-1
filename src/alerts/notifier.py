"""
告警推送模块
支持 Telegram 推送交易通知和状态报告
"""
import asyncio
import aiohttp
from typing import Optional
from datetime import datetime
from src.config import Config


class Notifier:
    """告警推送器"""

    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._enabled = bool(Config.TELEGRAM_BOT_TOKEN and Config.TELEGRAM_CHAT_ID)

    async def start(self):
        self._session = aiohttp.ClientSession()
        if self._enabled:
            await self._send("🤖 **币圈自动交易系统启动**\n系统已就绪，开始监控市场...")
        else:
            print("  ⚠️ Telegram告警未配置，仅终端输出")

    async def close(self):
        if self._session:
            await self._session.close()

    async def _send(self, message: str):
        """发送消息（支持Telegram和终端）"""
        # 终端输出（总是启用）
        timestamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{timestamp}] {message}")

        # Telegram推送
        if self._enabled and self._session:
            url = f"https://api.telegram.org/bot{Config.TELEGRAM_BOT_TOKEN}/sendMessage"
            payload = {
                "chat_id": Config.TELEGRAM_CHAT_ID,
                "text": message,
                "parse_mode": "Markdown",
                "disable_notification": False,
            }
            try:
                async with self._session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status != 200:
                        print(f"  ⚠️ Telegram推送失败: {await resp.text()}")
            except Exception as e:
                print(f"  ⚠️ Telegram连接失败: {e}")

    async def send_order(self, action: str, symbol: str, side: str, price: float,
                         quantity: float, reason: str = ""):
        """发送开仓/平仓通知"""
        emoji = {
            "LONG": "🟢", "SHORT": "🔴",
            "EXIT_LONG": "🔻", "EXIT_SHORT": "🔺",
        }.get(action, "⚪")

        msg = (
            f"{emoji} **{action}** {symbol}\n"
            f"┣ 方向: {side}\n"
            f"┣ 价格: ${price:,.2f}\n"
            f"┣ 数量: {quantity}\n"
            f"┗ 原因: {reason or '策略信号'}"
        )
        await self._send(msg)

    async def send_error(self, error_msg: str):
        """发送错误通知"""
        await self._send(f"❌ **系统错误**\n{error_msg}")

    async def send_info(self, info_msg: str):
        """发送信息通知"""
        await self._send(f"ℹ️ {info_msg}")

    async def send_status(self, status: dict):
        """发送状态报告"""
        msg = (
            f"📊 **交易状态报告**\n"
            f"┣ 余额: ${status.get('balance', 0):,.2f}\n"
            f"┣ 持仓: {status.get('positions', 0)}\n"
            f"┣ 当日盈亏: ${status.get('daily_pnl', 0):+,.2f}\n"
            f"┣ 胜率: {status.get('win_rate', 0)}%\n"
            f"┣ 趋势: {status.get('trend', 'N/A')}\n"
            f"┗ 冻结: {'⚠️ 是' if status.get('frozen') else '✅ 否'}"
        )
        await self._send(msg)

    async def send_daily_report(self, report: dict):
        """发送日报"""
        msg = (
            f"📈 **每日交易报告**\n"
            f"日期: {report.get('date', 'N/A')}\n\n"
            f"💰 资金\n"
            f"┣ 初始余额: ${report.get('initial_balance', 0):,.2f}\n"
            f"┣ 当前余额: ${report.get('current_balance', 0):,.2f}\n"
            f"┣ 当日盈亏: ${report.get('daily_pnl', 0):+,.2f}\n"
            f"┣ 累计盈亏: ${report.get('total_pnl', 0):+,.2f}\n"
            f"┗ 收益率: {report.get('return_pct', 0):+.2f}%\n\n"
            f"📊 交易统计\n"
            f"┣ 总交易: {report.get('total_trades', 0)}\n"
            f"┣ 胜率: {report.get('win_rate', 0)}%\n"
            f"┗ 最大回撤: {report.get('max_drawdown', 0):.2f}%\n\n"
            f"🏷 当前状态\n"
            f"┣ 持仓数: {report.get('open_positions', 0)}\n"
            f"┗ 市场趋势: {report.get('market_trend', 'N/A')}"
        )
        await self._send(msg)
