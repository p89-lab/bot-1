"""
币安合约API客户端
基于 ccxt 实现，支持 REST API + WebSocket 实时行情
"""
import asyncio
import json
import random
import time
import hmac
import hashlib
from typing import Optional, Callable
from decimal import Decimal

import ccxt.pro as ccxtpro
import ccxt.async_support as ccxt
from src.config import Config


class BinanceClient:
    """
    币安合约客户端

    提供:
    - REST API: 获取K线、账户信息、下单、查询持仓
    - WebSocket: 实时K线流、账户更新推送
    """

    # 并发控制信号量：最多3个并发API请求，防止CCXT rate limiter内部死锁
    _api_semaphore = asyncio.Semaphore(3)

    def __init__(self, testnet: bool = True):
        self.testnet = testnet
        exchange_id = "binanceusdm"  # 币安USDT-M合约

        exchange_config = {
            "apiKey": Config.BINANCE_API_KEY,
            "secret": Config.BINANCE_SECRET_KEY,
            "enableRateLimit": False,  # 关闭CCXT内置rate limiter（防止asyncio死锁），用Semaphore代替
            "timeout": 30000,  # CCXT原生HTTP超时30秒（替代asyncio.wait_for，避免任务取消导致CLOSE_WAIT泄漏）
            "options": {
                "defaultType": "future",
                "adjustForTimeDifference": True,
            },
        }

        if testnet:
            exchange_config["urls"] = {
                "api": {
                    "public": "https://testnet.binancefuture.com",
                    "private": "https://testnet.binancefuture.com",
                },
            }
            exchange_config["options"]["sandboxMode"] = True

        self.rest: ccxt.Exchange = getattr(ccxt, exchange_id)(exchange_config)
        self.ws: ccxtpro.Exchange = getattr(ccxtpro, exchange_id)(exchange_config)

        # 连接状态
        self._running = False
        self._ws_tasks = []
        self._on_orderbook: Optional[Callable] = None
        self._on_ticker: Optional[Callable] = None
        self._on_kline: Optional[Callable] = None

    async def start(self):
        """初始化连接，设置杠杆"""
        if self.testnet:
            print("🟡 运行在币安测试网模式")
        else:
            print("🔴 运行在币安主网模式 - 注意风险！")

        # 杠杆在引擎运行时按需设置（每个币种独立设置）

        self._running = True

    async def close(self):
        """关闭连接"""
        self._running = False
        for task in self._ws_tasks:
            task.cancel()
        await self.rest.close()
        await self.ws.close()

    # ===== 统一调用保护 =====

    async def _call(self, fn, *args, **kwargs):
        """统一API调用包装：并发控制Semaphore + asyncio.wait_for强制超时 + 429退避"""
        timeout = kwargs.pop('timeout', 30)  # 默认30秒
        max_retries = 3
        for attempt in range(max_retries):
            async with self._api_semaphore:
                try:
                    return await asyncio.wait_for(fn(*args, **kwargs), timeout=timeout)
                except asyncio.TimeoutError:
                    func_name = getattr(fn, '__name__', 'api_call')
                    print(f"  ⏰ API超时({func_name} {timeout}s)")
                    return None
                except Exception as e:
                    etype = type(e).__name__
                    func_name = getattr(fn, '__name__', 'api_call')
                    if 'Timeout' in etype or 'timeout' in str(e).lower():
                        print(f"  ⏰ API超时({func_name})")
                        return None
                    # 429 / DDoSProtection / rate limit → 指数退避
                    msg = str(e).lower()
                    if any(kw in msg for kw in ['429', 'too many requests', 'ddosprotection', 'rate limit', 'ip banned', '-1003']):
                        wait = (2 ** attempt) + random.uniform(0.5, 2.0)
                        if attempt < max_retries - 1:
                            print(f"  🔄 429限流({func_name})，第{attempt+1}次退避 {wait:.1f}s...")
                            await asyncio.sleep(wait)
                            continue
                        else:
                            print(f"  ❌ 429限流({func_name})，已重试{max_retries}次放弃")
                            return None
                    raise

    # ===== REST API =====

    async def fetch_ohlcv(self, symbol: str, timeframe: str = "1h", limit: int = 200) -> list:
        """获取K线数据（带30秒超时 + Semaphore并发控制）"""
        ohlcv = await self._call(self.rest.fetch_ohlcv, symbol, timeframe, limit=limit)
        if ohlcv is None:
            print(f"  ⏰ {symbol} OHLCV获取超时")
            return []
        return [
            {"timestamp": o[0], "open": o[1], "high": o[2],
             "low": o[3], "close": o[4], "volume": o[5]}
            for o in ohlcv
        ]

    async def fetch_ohlcv_raw(self, symbol: str, timeframe: str = "4h", limit: int = 30) -> list:
        """获取原始K线数据（用于ATR过滤等）"""
        ohlcv = await self._call(self.rest.fetch_ohlcv, symbol, timeframe, limit=limit)
        return ohlcv or []

    async def fetch_balance(self) -> dict:
        """获取账户余额"""
        balance = await self._call(self.rest.fetch_balance, timeout=30)
        if balance is None:
            return {"total": 0, "free": 0, "used": 0}
        return {
            "total": balance.get("USDT", {}).get("total", 0),
            "free": balance.get("USDT", {}).get("free", 0),
            "used": balance.get("USDT", {}).get("used", 0),
        }

    async def fetch_positions(self, symbol: str = None) -> list:
        """获取持仓信息"""
        result_raw = await self._call(self.rest.fetch_positions, [symbol] if symbol else None, timeout=30)
        if result_raw is None:
            return []
        result = []
        for p in result_raw:
            contracts = float(p.get("contracts", 0) or 0)
            if contracts != 0:
                # 双向持仓模式下 contracts 永远是正数，方向在 side 字段
                side = "LONG" if p.get("side", "long") == "long" else "SHORT"
                result.append({
                    "symbol": p["symbol"],
                    "side": side,
                    "size": abs(contracts),
                    "entry_price": float(p.get("entryPrice", 0) or 0),
                    "mark_price": float(p.get("markPrice", 0) or 0),
                    "pnl": float(p.get("unrealizedPnl", 0) or 0),
                    "pnl_percent": float(p.get("percentage", 0) or 0),
                    "liquidation_price": float(p.get("liquidationPrice", 0) or 0),
                })
        return result

    async def load_markets(self) -> dict:
        """加载市场信息（带超时保护）"""
        result = await self._call(self.rest.load_markets, timeout=60)
        return result or {}

    async def fetch_tickers(self) -> dict:
        """获取所有Ticker（带超时保护）"""
        result = await self._call(self.rest.fetch_tickers, timeout=60)
        return result or {}

    async def set_leverage(self, leverage: int, symbol: str = None):
        """设置杠杆（带超时保护）"""
        try:
            if symbol:
                await self._call(self.rest.set_leverage, leverage, symbol, timeout=15)
            else:
                await self._call(self.rest.set_leverage, leverage, timeout=15)
        except Exception:
            pass  # 测试网或某些币种不支持

    async def create_market_order(self, symbol: str, side: str, amount: float, reduce_only: bool = False, position_side: str = None) -> dict:
        """开市价单"""
        params = {"reduceOnly": reduce_only} if (reduce_only and not position_side) else {}
        if position_side:
            params["positionSide"] = position_side
        order = await self._call(self.rest.create_order, symbol, "MARKET", side, amount, timeout=30, params=params)
        if order is None:
            return {"id": "", "status": "timeout", "error": "API超时"}
        return {
            "id": order["id"],
            "symbol": order["symbol"],
            "side": order["side"],
            "amount": order["amount"],
            "price": order.get("price"),
            "status": order["status"],
            "timestamp": order["timestamp"],
        }

    async def create_stop_loss_order(
        self, symbol: str, side: str, amount: float, stop_price: float,
        position_side: str = None
    ) -> dict:
        """创建止损单（双向仓模式不需要reduceOnly，positionSide已指明方向）"""
        params = {
            "stopPrice": stop_price,
            "workingType": "MARK_PRICE",
        }
        if position_side:
            params["positionSide"] = position_side
        else:
            params["reduceOnly"] = True
        order = await self._call(self.rest.create_order, symbol, "STOP_MARKET", side, amount, timeout=30, params=params)
        if order is None:
            return {"id": "", "status": "timeout", "error": "API超时"}
        return {
            "id": order["id"],
            "symbol": order["symbol"],
            "side": order["side"],
            "amount": order["amount"],
            "stop_price": stop_price,
            "status": order["status"],
            "timestamp": order["timestamp"],
        }

    async def create_take_profit_order(
        self, symbol: str, side: str, amount: float, trigger_price: float,
        position_side: str = None
    ) -> dict:
        """创建止盈单（双向仓模式不需要reduceOnly）"""
        params = {
            "triggerPrice": trigger_price,
            "workingType": "MARK_PRICE",
        }
        if position_side:
            params["positionSide"] = position_side
        else:
            params["reduceOnly"] = True
        order = await self._call(self.rest.create_order, symbol, "TAKE_PROFIT_MARKET", side, amount, timeout=30, params=params)
        if order is None:
            return {"id": "", "status": "timeout", "error": "API超时"}
        return {
            "id": order["id"],
            "symbol": order["symbol"],
            "side": order["side"],
            "amount": order["amount"],
            "trigger_price": trigger_price,
            "status": order["status"],
            "timestamp": order["timestamp"],
        }

    async def cancel_all_orders(self, symbol: str):
        """取消所有挂单（含条件单：止损/止盈）"""
        try:
            await self._call(self.rest.cancel_all_orders, symbol, timeout=15)
        except Exception:
            pass
        try:
            await self._call(self.rest.cancel_all_orders, symbol, {"stop": True}, timeout=15)
        except Exception:
            pass

    async def replace_stop_loss(self, symbol: str, side: str, amount: float, stop_price: float, position_side: str = None) -> dict:
        """原子操作：先取消旧止损单 → 再创建新止损单（同一Semaphore内完成，防并发冲突）"""
        async with self._api_semaphore:
            try:
                # 取消旧的
                try:
                    await self.rest.cancel_all_orders(symbol, {"stop": True})
                except Exception:
                    pass
                # 立即创建新的（同一信号量内，无并发窗口）
                params = {"stopPrice": stop_price, "workingType": "MARK_PRICE"}
                if position_side:
                    params["positionSide"] = position_side
                    params["closePosition"] = True     # hedged模式：全平，不传quantity
                    order = await self.rest.create_order(
                        symbol, "STOP_MARKET", side, None, params=params
                    )
                else:
                    params["reduceOnly"] = True
                    order = await self.rest.create_order(
                        symbol, "STOP_MARKET", side, amount, params=params
                    )
                return {
                    "id": order["id"],
                    "symbol": order["symbol"],
                    "side": order["side"],
                    "amount": order["amount"],
                    "stop_price": stop_price,
                    "status": order["status"],
                    "timestamp": order["timestamp"],
                }
            except Exception as e:
                err = str(e)
                if 'timeout' in err.lower() or 'timeout' in type(e).__name__.lower():
                    return {"id": "", "status": "timeout", "error": "API超时"}
                raise  # 其他异常向上抛

    async def purge_all_conditional_orders(self, symbols: list[str] = None) -> int:
        """清理所有条件单（止损/止盈），释放币安 -4045 额度限制。
        使用 stop=True 参数取消的是 algo/conditional 订单，而非普通限价单。"""
        cancelled = 0
        if symbols is None:
            if getattr(self, '_markets_cache', None):
                symbols = list(self._markets_cache.keys())
            else:
                try:
                    await self.rest.load_markets()
                    symbols = list(self.rest.markets.keys())
                except Exception:
                    symbols = []
        for sym in symbols:
            if "/" not in sym:
                continue
            try:
                await self.rest.cancel_all_orders(sym, {"stop": True})
                cancelled += 1
            except Exception:
                pass
        return cancelled

    async def get_position_size(self, symbol: str) -> float:
        # main
        balance = await self._call(self.rest.fetch_balance, timeout=30)
        if balance is None:
            return 0.0
        info = balance["info"]
        for pos in info.get("positions", []):
            if pos.get("symbol") == symbol:
                return float(pos.get("positionAmt", 0))
        return 0.0

    async def discover_tradeable_coins(self, mode: str = "breakout") -> list[str]:
        """
        发现可交易币种
        mode: "breakout" = 涨幅榜前25（趋势跟踪）
              "reversion" = 涨幅前13 + 跌幅前12（均值回归，多空双吃）
        过滤条件：成交量 > MIN_VOLUME_USD
        """
        print(f"  🔍 扫描可交易币种 (模式:{mode})...")
        tickers = await self.fetch_tickers()
        if not tickers:
            print("  ⚠️ 获取币种列表超时，返回空列表")
            return []
        candidates = []
        
        for sym, t in tickers.items():
            if not sym.endswith('/USDT:USDT') or not t.get('active', True):
                continue
            # 过滤需签协议的TradFi代币
            base = sym.split('/')[0]
            if base in Config.TRADFI_BLACKLIST:
                continue
            vol = t.get('quoteVolume', 0) or 0
            last = t.get('last', 0) or 0
            if vol >= Config.MIN_VOLUME_USD and last > 0.0001:
                candidates.append({
                    'symbol': sym,
                    'volume': vol,
                    'change': t.get('change', 0) or 0,
                    'last': last,
                })
        
        if mode == "reversion":
            # 均值回归：全量扫描，只留ADX<20的震荡币（涨跌各半）
            candidates.sort(key=lambda x: x['volume'], reverse=True)
            top = candidates[:80]  # 成交量前80做候选池（扩大选币池）
            print(f"  📊 全量扫描 {len(top)} 个候选币，筛选震荡币(ADX<20)...")
        else:
            # ATR突破：全量扫描，只留ADX>25的趋势币
            candidates.sort(key=lambda x: x['volume'], reverse=True)
            top = candidates[:80]  # 成交量前80做候选池（扩大选币池）
            print(f"  📊 全量扫描 {len(top)} 个候选币，筛选趋势币(ADX>25)...")
        
        # ATR波动率 + 市场状态双重过滤
        from src.strategy.market_state import detect_market_state
        import pandas as pd
        filtered = []
        for c in top:
            try:
                ohlcv = await self.fetch_ohlcv_raw(c['symbol'], '1h', limit=60)
                if not ohlcv or len(ohlcv) < 30:
                    continue
                # ATR计算
                closes = [x[4] for x in ohlcv[-20:]]
                highs = [x[2] for x in ohlcv[-20:]]
                lows = [x[3] for x in ohlcv[-20:]]
                tr = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])) for i in range(1, len(closes))]
                atr = sum(tr) / len(tr)
                atr_pct = atr / closes[-1] * 100
                if atr_pct > Config.MAX_ATR_PERCENT:
                    continue  # 波动过大，跳过
                
                # 市场状态判断
                df = pd.DataFrame(ohlcv, columns=['timestamp','open','high','low','close','volume'])
                ms = detect_market_state(df)
                adx = ms['adx']
                
                if mode == "reversion":
                    # 均值回归：ADX<25（震荡+过渡期）
                    if adx < 25:
                        filtered.append(c['symbol'])
                    else:
                        pass  # 跳过趋势币
                else:
                    # ATR突破：只要趋势币 ADX>25
                    if adx > 25:
                        filtered.append(c['symbol'])
                    else:
                        pass  # 跳过震荡币
                
                if len(filtered) >= 40:  # 上限40个，防过量
                    break
            except Exception:
                continue
            await asyncio.sleep(0.15)  # 防API限频
        
        print(f"  ✅ 可交易币种: {len(filtered)}个 (趋势={mode!='reversion'} 震荡={mode=='reversion'})")
        return filtered

    # ===== WebSocket 实时行情 =====

    async def subscribe_kline(self, symbol: str, timeframe: str = "1m", callback: Callable = None):
        """订阅实时K线"""
        while self._running:
            try:
                async for ohlcv in self.ws.watch_ohlcv(symbol, timeframe):
                    if callback:
                        await callback({
                            "symbol": symbol,
                            "timestamp": ohlcv[0],
                            "open": ohlcv[1],
                            "high": ohlcv[2],
                            "low": ohlcv[3],
                            "close": ohlcv[4],
                            "volume": ohlcv[5],
                        })
            except Exception as e:
                print(f"  ⚠️ K线WebSocket断开 ({symbol}): {e}")
                if self._running:
                    await asyncio.sleep(5)

    async def subscribe_ticker(self, symbol: str, callback: Callable = None):
        """订阅实时Ticker"""
        while self._running:
            try:
                async for ticker in self.ws.watch_ticker(symbol):
                    if callback:
                        await callback({
                            "symbol": ticker["symbol"],
                            "bid": ticker.get("bid"),
                            "ask": ticker.get("ask"),
                            "last": ticker.get("last"),
                            "change": ticker.get("percentage"),
                            "timestamp": ticker["timestamp"],
                        })
            except Exception as e:
                print(f"  ⚠️ Ticker WebSocket断开 ({symbol}): {e}")
                if self._running:
                    await asyncio.sleep(5)

    async def subscribe_all(self, kline_callback: Callable = None, ticker_callback: Callable = None):
        """订阅所有交易对的实时数据"""
        for symbol in Config.SYMBOLS:
            for tf in ["1m", "5m", "15m", "1h"]:
                task = asyncio.create_task(
                    self.subscribe_kline(symbol, tf, kline_callback)
                )
                self._ws_tasks.append(task)

            task = asyncio.create_task(
                self.subscribe_ticker(symbol, ticker_callback)
            )
            self._ws_tasks.append(task)

        print(f"  ✓ WebSocket订阅已启动: {len(self._ws_tasks)} 个数据流")
