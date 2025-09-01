#!/usr/bin/env python3
import os, time, hmac, hashlib
from urllib.parse import urlencode
import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler
from telegram.request import HTTPXRequest
from dotenv import load_dotenv

# --- Load environment ---
load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_BETA_TOKEN")
TELEGRAM_CHAT_ID = int(os.getenv("TELEGRAM_CHAT_BETA_ID"))
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY")
BINANCE_API_SECRET = os.getenv("BINANCE_API_SECRET")
IS_TESTNET = os.getenv("BINANCE_TESTNET", "false").lower() == "true"
BINANCE_BASE_URL = "https://testnet.binance.vision/api/v3" if IS_TESTNET else "https://api.binance.com/api/v3"

# ---- async HTTP client and simple cache ----
HTTP_TIMEOUT = httpx.Timeout(connect=10, read=10, write=10, pool=10)
client: httpx.AsyncClient | None = None
_exchange_info_cache: dict | None = None
_exchange_info_ts: float = 0.0

# Predefined trading pairs
SYMBOLS = [
    'BTCUSDT', 'ETHUSDT', 'ADAUSDT', 'XRPUSDT', 'SOLUSDT',
    'PYTHUSDT', 'AVAXUSDT', 'DOTUSDT', 'LINKUSDT', 'UNIUSDT',
    'DOGEUSDT', 'BONKUSDT'
]

# ------------------- BINANCE HELPERS -------------------

def create_signature(qs: str) -> str:
    return hmac.new(BINANCE_API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()

async def get_price(symbol: str) -> float | None:
    try:
        r = await client.get(f"{BINANCE_BASE_URL}/ticker/price", params={"symbol": symbol})
        r.raise_for_status()
        return float(r.json()["price"])
    except Exception as e:
        print(f"Error get_price({symbol}): {e}")
        return None

async def get_exchange_info() -> dict | None:
    global _exchange_info_cache, _exchange_info_ts
    if _exchange_info_cache and (time.time() - _exchange_info_ts) < 600:
        return _exchange_info_cache
    try:
        r = await client.get(f"{BINANCE_BASE_URL}/exchangeInfo")
        r.raise_for_status()
        _exchange_info_cache = r.json()
        _exchange_info_ts = time.time()
        return _exchange_info_cache
    except Exception as e:
        print(f"Error exchangeInfo: {e}")
        return None

async def get_symbol_info(symbol: str) -> dict | None:
    data = await get_exchange_info()
    if not data:
        return None
    for s in data.get("symbols", []):
        if s.get("symbol") == symbol:
            return s
    return None

async def adjust_quantity(symbol: str, qty: float) -> str:
    info = await get_symbol_info(symbol)
    if not info:
        return str(qty)
    lot = next((f for f in info["filters"] if f["filterType"] == "LOT_SIZE"), None)
    if not lot:
        return str(qty)
    min_qty = float(lot["minQty"])
    step = float(lot["stepSize"])
    steps = round(qty / step)
    qty = steps * step
    if qty < min_qty:
        raise ValueError(f"Quantity {qty} below minQty {min_qty}")
    decimals = 0 if step >= 1 else len(str(step).split(".")[-1].rstrip("0"))
    qty = round(qty, decimals)
    return f"{qty:.{decimals}f}".rstrip("0").rstrip(".")

async def get_account_balances() -> dict[str, float]:
    if not BINANCE_API_KEY or not BINANCE_API_SECRET:
        return {}
    try:
        ts = int(time.time() * 1000)
        params = {"timestamp": ts, "recvWindow": 60000}
        qs = urlencode(params)
        sig = create_signature(qs)
        url = f"{BINANCE_BASE_URL}/account?{qs}&signature={sig}"
        headers = {"X-MBX-APIKEY": BINANCE_API_KEY}
        r = await client.get(url, headers=headers)
        if r.status_code != 200:
            print(f"Failed balances: {r.text}")
            return {}
        data = r.json()
        out = {}
        for bal in data.get("balances", []):
            free_bal = float(bal["free"])
            if free_bal > 0:
                out[bal["asset"]] = free_bal
        return out
    except Exception as e:
        print(f"Error balances: {e}")
        return {}

async def place_order(symbol: str, side: str, quantity: str):
    try:
        ts = int(time.time() * 1000)
        params = {"symbol": symbol, "side": side, "type": "MARKET", "quantity": quantity, "timestamp": ts, "recvWindow": 60000}
        qs = urlencode(params)
        sig = create_signature(qs)
        url = f"{BINANCE_BASE_URL}/order?{qs}&signature={sig}"
        headers = {"X-MBX-APIKEY": BINANCE_API_KEY}
        r = await client.post(url, headers=headers)
        if r.status_code != 200:
            return {"error": r.text}
        return r.json()
    except Exception as e:
        return {"error": str(e)}

# ------------------- TELEGRAM HANDLERS -------------------

async def buy(update, context):
    if update.effective_chat.id != TELEGRAM_CHAT_ID:
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /buy <symbol> <usdt_amount>")
        return
    asset = context.args[0].upper()
    usdt_amount = float(context.args[1])
    symbol = f"{asset}USDT"
    price = await get_price(symbol)
    if not price:
        await update.message.reply_text(f"Failed to fetch price for {symbol}")
        return
    try:
        quantity = await adjust_quantity(symbol, usdt_amount / price)
    except ValueError as e:
        await update.message.reply_text(str(e))
        return
    result = await place_order(symbol, "BUY", quantity)
    await update.message.reply_text("Failed to place BUY: " + result["error"] if "error" in result else f"Bought ~${usdt_amount} of {asset} (≈ {quantity} {asset})")

async def sell(update, context):
    if update.effective_chat.id != TELEGRAM_CHAT_ID:
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /sell <symbol> <usdt_amount>")
        return
    asset = context.args[0].upper()
    usdt_amount = float(context.args[1])
    symbol = f"{asset}USDT"
    price = await get_price(symbol)
    if not price:
        await update.message.reply_text(f"Failed to fetch price for {symbol}")
        return
    try:
        quantity = await adjust_quantity(symbol, usdt_amount / price)
    except ValueError as e:
        await update.message.reply_text(str(e))
        return
    result = await place_order(symbol, "SELL", quantity)
    await update.message.reply_text("Failed to place SELL: " + result["error"] if "error" in result else f"Sold ~${usdt_amount} of {asset} (≈ {quantity} {asset})")

async def balance(update, context):
    if update.effective_chat.id != TELEGRAM_CHAT_ID:
        return
    balances = await get_account_balances()
    if not balances:
        await update.message.reply_text("No balances found")
        return
    lines = ["<b>Balances</b>"]
    for asset, amount in balances.items():
        usd = amount
        if asset != "USDT":
            p = await get_price(f"{asset}USDT")
            if p:
                usd = p * amount
        lines.append(f"${usd:,.2f} | {asset} {amount:.6f}")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")

# ---------- TRADE MENU ----------
async def trade(update: Update, context):
    if update.effective_chat.id != TELEGRAM_CHAT_ID:
        return
    keyboard = [
        [InlineKeyboardButton("💰 Balance", callback_data="trade_balance")],
        [InlineKeyboardButton("🟢 Buy", callback_data="trade_buy"),
         InlineKeyboardButton("🔴 Sell", callback_data="trade_sell")],
        [InlineKeyboardButton("📈 Price", callback_data="trade_price")],  # NEW BUTTON
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text("Choose an action:", reply_markup=reply_markup)

# ---------- CALLBACK HANDLER ----------
async def trade_callback(update: Update, context):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "trade_balance":
        balances = await get_account_balances()
        lines = ["<b>Tracked Balances</b>"]
        for sym in SYMBOLS:
            asset = sym.replace("USDT", "")
            amt = balances.get(asset, 0.0)
            if amt > 0:
                price = await get_price(sym)
                usd = amt if asset == "USDT" else (price * amt if price else 0)
                lines.append(f"${usd:,.2f} | {asset} {amt:.6f}")
        await query.edit_message_text("\n".join(lines) if len(lines) > 1 else "No balances found", parse_mode="HTML")
        return

    if data in ["trade_buy", "trade_sell", "trade_price"]:
        if data == "trade_buy":
            action = "buy"
            msg = "Select a coin to BUY:"
        elif data == "trade_sell":
            action = "sell"
            msg = "Select a coin to SELL:"
        else:
            action = "price"
            msg = "Select a coin to view PRICE:"

        keyboard = [[InlineKeyboardButton(sym, callback_data=f"{action}:{sym}")] for sym in SYMBOLS]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text(msg, reply_markup=reply_markup)
        return

    # Handle price check
    if data.startswith("price:"):
        _, symbol = data.split(":")
        price = await get_price(symbol)
        if price:
            await query.edit_message_text(f"💲 Current price of {symbol}: {price:.6f} USDT")
        else:
            await query.edit_message_text(f"❌ Failed to fetch price for {symbol}")
        return

    # User picked a symbol → show amount options for buy/sell
    if (data.startswith("buy:") or data.startswith("sell:")) and data.count(":") == 1:
        action, symbol = data.split(":")
        keyboard = [
            [InlineKeyboardButton("$10", callback_data=f"{action}:{symbol}:10"),
             InlineKeyboardButton("$25", callback_data=f"{action}:{symbol}:25")],
            [InlineKeyboardButton("$50", callback_data=f"{action}:{symbol}:50"),
             InlineKeyboardButton("$100", callback_data=f"{action}:{symbol}:100")]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text(f"Select amount to {action.upper()} {symbol}:", reply_markup=reply_markup)
        return

    # Final step: action + symbol + amount
    if (data.startswith("buy:") or data.startswith("sell:")) and data.count(":") == 2:
        action, symbol, usdt_amount = data.split(":")
        asset = symbol.replace("USDT", "")
        usdt_amount = float(usdt_amount)

        price = await get_price(symbol)
        if not price:
            await query.edit_message_text(f"Failed to fetch price for {symbol}")
            return
        try:
            quantity = await adjust_quantity(symbol, usdt_amount / price)
        except ValueError as e:
            await query.edit_message_text(str(e))
            return

        result = await place_order(symbol, action.upper(), quantity)
        if "error" in result:
            await query.edit_message_text(f"❌ Failed to place {action.upper()} order: {result['error']}")
        else:
            balances = await get_account_balances()
            new_amt = balances.get(asset, 0.0)
            usd_value = new_amt if asset == "USDT" else (price * new_amt if price else 0)

            await query.edit_message_text(
                f"✅ {action.upper()} order executed:\n"
                f"{asset} ≈ {quantity} | {usdt_amount} USDT\n"
                f"TOTAL ≈ ${usd_value:,.2f} USDT"
            )
        return

# ------------------- MAIN -------------------

async def main():
    global client
    client = httpx.AsyncClient(timeout=HTTP_TIMEOUT, http2=True)
    request = HTTPXRequest(connect_timeout=30, read_timeout=30)
    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).request(request).build()
    app.add_h_
