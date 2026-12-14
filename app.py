"""
Finance Dashboard - Backend Server
Fetches exchange rates, gold prices, and Austrian Mint product prices.
"""

import json
import time
import threading
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup
from flask import Flask, jsonify, render_template, request, send_from_directory

app = Flask(__name__, static_folder="static", template_folder="templates")

# --- Cache ---
_cache = {}
_cache_lock = threading.Lock()
CACHE_TTL = 60  # 1 minute - prices refresh on nearly every page open


def _get_cached(key):
    with _cache_lock:
        entry = _cache.get(key)
        if entry and (time.time() - entry["ts"]) < CACHE_TTL:
            return entry["data"]
    return None


def _set_cached(key, data):
    with _cache_lock:
        _cache[key] = {"data": data, "ts": time.time()}


# --- Headers for scraping ---
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}


# --- Data fetchers ---


def fetch_exchange_rates():
    """Fetch EUR/EGP and USD/EGP from multiple free API sources."""
    cached = _get_cached("exchange_rates")
    if cached:
        return cached

    rates = {}

    # Try primary source: Frankfurter API (ECB data, free, no key)
    try:
        resp = requests.get(
            "https://api.frankfurter.app/latest",
            params={"from": "USD", "to": "EGP,EUR"},
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            if "rates" in data:
                usd_to_egp = data["rates"].get("EGP")
                usd_to_eur = data["rates"].get("EUR")
                if usd_to_egp:
                    rates["usd_egp"] = round(usd_to_egp, 4)
                if usd_to_eur and usd_to_egp:
                    # EUR to EGP = (1/USD_to_EUR) * USD_to_EGP
                    rates["eur_egp"] = round(usd_to_egp / usd_to_eur, 4)
                rates["exchange_source"] = "European Central Bank"
    except Exception as e:
        print(f"Frankfurter API error: {e}")

    # Fallback: ExchangeRate-API (free tier)
    if "usd_egp" not in rates:
        try:
            resp = requests.get(
                "https://open.er-api.com/v6/latest/USD", timeout=10
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("result") == "success":
                    egp = data["rates"].get("EGP")
                    eur = data["rates"].get("EUR")
                    if egp:
                        rates["usd_egp"] = round(egp, 4)
                    if eur and egp:
                        rates["eur_egp"] = round(egp / eur, 4)
                    rates["exchange_source"] = "ExchangeRate-API"
        except Exception as e:
            print(f"ExchangeRate-API error: {e}")

    # Also try to get EUR->EGP directly
    if "eur_egp" not in rates:
        try:
            resp = requests.get(
                "https://api.frankfurter.app/latest",
                params={"from": "EUR", "to": "EGP"},
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                if "rates" in data:
                    rates["eur_egp"] = round(data["rates"].get("EGP", 0), 4)
        except Exception as e:
            print(f"EUR/EGP direct fetch error: {e}")

    rates["updated_at"] = datetime.now(timezone.utc).isoformat()

    if rates.get("usd_egp") or rates.get("eur_egp"):
        _set_cached("exchange_rates", rates)
    return rates


def fetch_gold_price():
    """Fetch gold spot price from goldprice.org JSON API."""
    cached = _get_cached("gold_price")
    if cached:
        return cached

    gold_data = {}

    # Primary: goldprice.org direct JSON API (best source, structured data)
    try:
        resp = requests.get(
            "https://data-asg.goldprice.org/dbXRates/USD",
            headers={
                **HEADERS,
                "Referer": "https://goldprice.org/",
                "Origin": "https://goldprice.org",
            },
            timeout=10,
        )
        if resp.status_code == 200:
            data = resp.json()
            if "items" in data and data["items"]:
                item = data["items"][0]
                if "xauPrice" in item:
                    gold_data["usd_oz"] = round(item["xauPrice"], 2)
                    gold_data["usd_gram"] = round(item["xauPrice"] / 31.1035, 2)
                    gold_data["change_usd"] = round(item.get("chgXau", 0), 2)
                    gold_data["change_pct"] = round(item.get("pcXau", 0), 2)
                    gold_data["prev_close"] = round(item.get("xauClose", 0), 2)
                    # Silver data as bonus
                    if "xagPrice" in item:
                        gold_data["silver_usd_oz"] = round(item["xagPrice"], 2)
                        gold_data["silver_change_pct"] = round(
                            item.get("pcXag", 0), 2
                        )
                if "date" in data:
                    gold_data["market_time"] = data["date"]
    except Exception as e:
        print(f"goldprice.org API error: {e}")

    # Also fetch EUR gold price for direct comparison
    if "usd_oz" in gold_data:
        try:
            resp = requests.get(
                "https://data-asg.goldprice.org/dbXRates/EUR",
                headers={
                    **HEADERS,
                    "Referer": "https://goldprice.org/",
                    "Origin": "https://goldprice.org",
                },
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                if "items" in data and data["items"]:
                    item = data["items"][0]
                    if "xauPrice" in item:
                        gold_data["eur_oz"] = round(item["xauPrice"], 2)
                        gold_data["eur_gram"] = round(
                            item["xauPrice"] / 31.1035, 2
                        )
        except Exception as e:
            print(f"goldprice.org EUR API error: {e}")

    # Fallback: free exchange rate API for metals
    if "usd_oz" not in gold_data:
        try:
            resp = requests.get(
                "https://api.metalpriceapi.com/v1/latest",
                params={"api_key": "demo", "base": "USD", "currencies": "XAU"},
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("success") and "rates" in data:
                    xau = data["rates"].get("XAU") or data["rates"].get("USDXAU")
                    if xau and xau > 0:
                        gold_data["usd_oz"] = round(1.0 / xau, 2)
                        gold_data["usd_gram"] = round(gold_data["usd_oz"] / 31.1035, 2)
        except Exception as e:
            print(f"metalpriceapi fallback error: {e}")

    gold_data["updated_at"] = datetime.now(timezone.utc).isoformat()
    gold_data["source"] = "goldprice.org"

    if gold_data.get("usd_oz"):
        _set_cached("gold_price", gold_data)
    return gold_data


_last_good_mint = {}


def _parse_mint_number(raw_str):
    """Parse both English (2,278.64) and German (3.423,06) price strings into float."""
    import re
    m = re.search(r"[\d.,]+", raw_str)
    if not m:
        return None
    s = m.group().strip(".")
    # If both '.' and ',' exist, whichever appears last is the decimal separator
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        # e.g. "2278,64" vs "2,278"
        parts = s.split(",")
        s = s.replace(",", ".") if len(parts[-1]) == 2 else s.replace(",", "")
    try:
        val = float(s)
        return val if val > 100 else None
    except ValueError:
        return None


def _fetch_austrian_mint_product(cache_key, url, name, weight):
    """Fetch live Austrian Mint product price with retry and last-known-good fallback."""
    cached = _get_cached(cache_key)
    if cached:
        return cached

    product = {
        "name": name,
        "weight": weight,
        "purity": "999.9",
        "currency": "EUR",
        "url": url,
    }

    last_err = None
    for attempt in range(2):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=5)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code}"
                continue

            soup = BeautifulSoup(resp.text, "lxml")

            # 1. Primary: Live visible .product-price element (most up-to-date)
            price_el = soup.select_one('.product-price, .price, [class*="price"], [data-price]')
            if price_el:
                price_text = price_el.get_text(strip=True)
                product["price_text"] = price_text
                parsed = _parse_mint_number(price_text)
                if parsed:
                    product["price"] = str(round(parsed, 2))

            # 2. Fallback: meta tags (only if live element didn't yield price)
            if "price" not in product:
                meta_price = soup.find("meta", {"property": "product:price:amount"})
                if meta_price and meta_price.get("content"):
                    parsed = _parse_mint_number(meta_price.get("content", ""))
                    if parsed:
                        product["price"] = str(round(parsed, 2))

            meta_currency = soup.find("meta", {"property": "product:price:currency"})
            if meta_currency and meta_currency.get("content"):
                product["currency"] = meta_currency.get("content", "EUR")

            # 3. Fallback: JSON-LD structured data
            if "price" not in product:
                for script in soup.find_all("script", type="application/ld+json"):
                    try:
                        ld_data = json.loads(script.string)
                        items = ld_data if isinstance(ld_data, list) else [ld_data]
                        for item in items:
                            if not isinstance(item, dict):
                                continue
                            offers = item.get("offers", {})
                            if isinstance(offers, list):
                                offers = offers[0] if offers else {}
                            if isinstance(offers, dict) and "price" in offers:
                                product["price"] = str(offers["price"])
                                product["currency"] = offers.get("priceCurrency", "EUR")
                                break
                        if "price" in product:
                            break
                    except (json.JSONDecodeError, TypeError):
                        pass

            # 4. Fallback: body text regex
            if "price" not in product:
                import re
                body_text = soup.get_text()
                eur_prices = (
                    re.findall(r"€\s*([\d.,]+)", body_text)
                    or re.findall(r"([\d.,]+)\s*€", body_text)
                    or re.findall(r"EUR\s*([\d.,]+)", body_text)
                )
                parsed_list = [p for p in (_parse_mint_number(x) for x in eur_prices) if p]
                if parsed_list:
                    product["price"] = str(round(max(parsed_list), 2))

            if product.get("price"):
                break
        except Exception as e:
            last_err = str(e)
            print(f"Austrian Mint ({cache_key}) attempt {attempt + 1} error: {e}")

    product["updated_at"] = datetime.now(timezone.utc).isoformat()
    if product.get("price"):
        _set_cached(cache_key, product)
        _last_good_mint[cache_key] = dict(product)
        return product

    if cache_key in _last_good_mint:
        fallback = dict(_last_good_mint[cache_key])
        fallback["stale"] = True
        return fallback

    if last_err:
        product["error"] = last_err
    return product


def fetch_mint_20g_bar():
    """Fetch price of 20g gold bar from Austrian Mint."""
    return _fetch_austrian_mint_product(
        "mint_20g",
        "https://www.muenzeoesterreich.com/en/products/20-gram-gold-muenze-oesterreich-minted-bar",
        "20 Gram Gold Bar (Austrian Mint)",
        "20g",
    )


def fetch_mint_philharmoniker():
    """Fetch price of 1oz Vienna Philharmoniker from Austrian Mint."""
    return _fetch_austrian_mint_product(
        "mint_phil",
        "https://www.muenzeoesterreich.at/produkte/1-unze-gold-wiener-philharmoniker",
        "1 oz Vienna Philharmoniker Gold",
        "1 oz (31.1g)",
    )


_last_good_philoro = {}


def _fetch_philoro_api_skus(skus, headers):
    """Fetch buy and sell prices for one or more Philoro AT SKUs in a single API call with retry."""
    sku_str = ",".join(skus) if isinstance(skus, (list, tuple)) else str(skus)
    api_url = f"https://api.prod-eu.philoro.ch/api/prices/products?skus={sku_str}&country=AT&currency=EUR"
    for attempt in range(2):
        results = {}
        try:
            resp = requests.get(api_url, headers=headers, timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                for prod in data.get("products", []):
                    sku = str(prod.get("sku") or prod.get("id") or "")
                    entry = {}
                    for p in prod.get("prices", []):
                        if p.get("country") == "AT" and p.get("type") == "buy":
                            val = round(int(p["centAmount"]) / 100.0, 2)
                            entry["price"] = str(val)
                            entry["buy_price"] = str(val)
                        elif p.get("country") == "AT" and p.get("type") == "sell":
                            val = round(int(p["centAmount"]) / 100.0, 2)
                            entry["sell_price"] = str(val)
                    if sku and entry:
                        results[sku] = entry
                if results:
                    return results
        except Exception as e:
            print(f"Philoro API attempt {attempt + 1} error (SKUs {skus}): {e}")
    return {}


def fetch_philoro_20g_bar():
    """Fetch live real-time price of 20g Philoro Gold Bar (Origin) & Münze Österreich (SKU 2005) in one batch call."""
    cached = _get_cached("philoro_20g")
    if cached:
        return cached

    product = {
        "name": "20g Goldbarren philoro Origin",
        "weight": "20g",
        "purity": "999.9",
        "currency": "EUR",
        "url": "https://philoro.at/produkt/goldbarren-20-g-philoro-origin-2445v",
    }

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Origin": "https://philoro.at",
        "Referer": "https://philoro.at/",
        "Accept": "application/json, text/plain, */*",
    }

    # Primary: Direct dynamic price API (batch 2445, 2005, 1506 in one request)
    batch = _fetch_philoro_api_skus(["2445", "2005", "1506"], headers)
    if "2445" in batch:
        product.update(batch["2445"])
    if "2005" in batch:
        mint_entry = {
            "name": "Goldbarren 20 g - Münze Österreich (philoro)",
            "weight": "20g",
            "purity": "999.9",
            "currency": "EUR",
            "url": "https://philoro.at/produkt/goldbarren-20-g-muenze-oesterreich-2005v",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            **batch["2005"],
        }
        _set_cached("philoro_mint_20g", mint_entry)
        _last_good_philoro["philoro_mint_20g"] = dict(mint_entry)
    if "1506" in batch:
        phil_entry = {
            "name": "Gold Philharmoniker 1 oz (philoro)",
            "weight": "1oz (31.1035g)",
            "purity": "999.9",
            "currency": "EUR",
            "url": "https://philoro.at/produkt/gold-philharmoniker-1-oz-1506v",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            **batch["1506"],
        }
        _set_cached("philoro_mint_phil", phil_entry)
        _last_good_philoro["philoro_mint_phil"] = dict(phil_entry)

    # If live API succeeded for 2445, save as last-known-good and return
    if product.get("price"):
        product["updated_at"] = datetime.now(timezone.utc).isoformat()
        _set_cached("philoro_20g", product)
        _last_good_philoro["philoro_20g"] = dict(product)
        return product

    # Prefer last-known-good live API price over stale SSR HTML/Nuxt snapshot
    if "philoro_20g" in _last_good_philoro:
        fallback = dict(_last_good_philoro["philoro_20g"])
        fallback["stale"] = True
        return fallback

    # Cold-boot fallback 1: Extract from page HTML regex
    try:
        resp = requests.get(product["url"], headers=headers, timeout=10)
        if resp.status_code == 200:
            import re
            matches = re.findall(r"(\d{1,3}(?:\.\d{3})+,\d{2})\s*€", resp.text)
            if matches:
                def parse_eur(s):
                    return float(s.replace(".", "").replace(",", "."))
                product["price"] = str(parse_eur(matches[0]))
                product["buy_price"] = str(parse_eur(matches[0]))
                if len(matches) > 1:
                    product["sell_price"] = str(parse_eur(matches[1]))
    except Exception as e:
        print(f"Philoro HTML scrape fallback error: {e}")

    # Cold-boot fallback 2: Nuxt data script (do NOT cache so next refresh retries live API)
    if "price" not in product:
        try:
            resp = requests.get(product["url"], headers=headers, timeout=10)
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "lxml")
                script = soup.find("script", id="__NUXT_DATA__")
                if script and script.string:
                    data = json.loads(script.string)
                    for item in data:
                        if isinstance(item, dict) and "price" in item and "priceCurrency" in item:
                            price_idx = item["price"]
                            curr_idx = item["priceCurrency"]
                            price_val = data[price_idx] if isinstance(price_idx, int) and price_idx < len(data) else None
                            curr_val = data[curr_idx] if isinstance(curr_idx, int) and curr_idx < len(data) else "EUR"
                            if isinstance(price_val, (int, float)) and price_val > 500:
                                product["price"] = str(round(price_val, 2))
                                product["currency"] = str(curr_val)
                                product["stale"] = True
                                break
        except Exception as e:
            print(f"Philoro Nuxt fallback error: {e}")

    product["updated_at"] = datetime.now(timezone.utc).isoformat()
    return product


def _fetch_philoro_single_sku(cache_key, sku, name, weight, url):
    """Return cached Philoro SKU or fetch it directly as a fallback."""
    cached = _get_cached(cache_key)
    if cached:
        return cached
    product = {
        "name": name,
        "weight": weight,
        "purity": "999.9",
        "currency": "EUR",
        "url": url,
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Origin": "https://philoro.at",
        "Referer": "https://philoro.at/",
        "Accept": "application/json, text/plain, */*",
    }
    batch = _fetch_philoro_api_skus([sku], headers)
    if sku in batch:
        product.update(batch[sku])
    product["updated_at"] = datetime.now(timezone.utc).isoformat()
    if product.get("price"):
        _set_cached(cache_key, product)
        _last_good_philoro[cache_key] = dict(product)
        return product
    if cache_key in _last_good_philoro:
        fallback = dict(_last_good_philoro[cache_key])
        fallback["stale"] = True
        return fallback
    return product


def fetch_philoro_mint_20g_bar():
    """Fetch live Philoro price for the 20g Münze Österreich Gold Bar (SKU 2005)."""
    return _fetch_philoro_single_sku(
        "philoro_mint_20g",
        "2005",
        "Goldbarren 20 g - Münze Österreich (philoro)",
        "20g",
        "https://philoro.at/produkt/goldbarren-20-g-muenze-oesterreich-2005v",
    )


def fetch_philoro_mint_phil():
    """Fetch live Philoro price for the 1 oz Wiener Philharmoniker (SKU 1506)."""
    return _fetch_philoro_single_sku(
        "philoro_mint_phil",
        "1506",
        "Gold Philharmoniker 1 oz (philoro)",
        "1oz (31.1035g)",
        "https://philoro.at/produkt/gold-philharmoniker-1-oz-1506v",
    )


_last_good_stocks = {}


def _fetch_yahoo_quote(cache_key, symbol):
    """Fetch live stock/ETF quote and daily stats from Yahoo Finance."""
    cached = _get_cached(cache_key)
    if cached:
        return cached

    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}
    try:
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=2d",
            headers=headers,
            timeout=5,
        )
        if r.status_code == 200:
            res = r.json()["chart"]["result"][0]
            meta = res.get("meta", {})
            price = meta.get("regularMarketPrice")
            prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
            day_high = meta.get("regularMarketDayHigh")
            day_low = meta.get("regularMarketDayLow")
            if price is not None:
                price = round(float(price), 2)
                change_val = round(price - float(prev_close), 2) if prev_close else None
                change_pct = round((change_val / float(prev_close)) * 100, 2) if (change_val is not None and prev_close) else None
                stock = {
                    "symbol": symbol,
                    "price": price,
                    "prev_close": round(float(prev_close), 2) if prev_close else None,
                    "change_usd": change_val,
                    "change_pct": change_pct,
                    "day_high": round(float(day_high), 2) if day_high else None,
                    "day_low": round(float(day_low), 2) if day_low else None,
                    "market_state": meta.get("marketState", "REGULAR"),
                    "currency": meta.get("currency", "USD"),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
                _set_cached(cache_key, stock)
                _last_good_stocks[cache_key] = dict(stock)
                return stock
    except Exception as e:
        print(f"{symbol} stock fetch error: {e}")

    if cache_key in _last_good_stocks:
        return dict(_last_good_stocks[cache_key], stale=True)
    return {"symbol": symbol, "error": "Unavailable"}


def fetch_nvda_stock():
    return _fetch_yahoo_quote("nvda_stock", "NVDA")


def fetch_islamic_etf_stock():
    return _fetch_yahoo_quote("igda_stock", "IGDA.L")


def fetch_ryanair_stock():
    return _fetch_yahoo_quote("rya_stock", "RYA.IR")


def fetch_sparklines():
    """Fetch 7-day historical closing prices for sparklines."""
    cached = _get_cached("sparklines")
    if cached:
        return cached

    history = {}
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

    # Helper for Yahoo chart endpoint
    def get_closes(symbol):
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=7d",
                headers=headers,
                timeout=5,
            )
            if r.status_code == 200:
                data = r.json()
                quotes = data["chart"]["result"][0]["indicators"]["quote"][0]["close"]
                return [round(p, 2) for p in quotes if p is not None]
        except Exception as e:
            print(f"Error fetching sparkline for {symbol}: {e}")
        return []

    gold_closes = get_closes("GC=F")
    if gold_closes:
        history["gold"] = gold_closes
    usd_closes = get_closes("USDEGP=X")
    if usd_closes:
        history["usd_egp"] = usd_closes
    eur_closes = get_closes("EUREGP=X")
    if eur_closes:
        history["eur_egp"] = eur_closes
    nvda_closes = get_closes("NVDA")
    if nvda_closes:
        history["nvda"] = nvda_closes
    igda_closes = get_closes("IGDA.L")
    if igda_closes:
        history["igda"] = igda_closes
    rya_closes = get_closes("RYA.IR")
    if rya_closes:
        history["rya"] = rya_closes

    if history:
        _set_cached("sparklines", history)
    return history


def fetch_history(asset="gold", period="30d"):
    """Fetch historical daily series (7d, 30d, 90d, 1y) for interactive charts."""
    period_map = {"7d": "7d", "30d": "1mo", "90d": "3mo", "1y": "1y"}
    yf_range = period_map.get(period, "1mo")
    cache_key = f"history_{asset}_{period}"
    cached = _get_cached(cache_key)
    if cached:
        return cached

    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}

    def get_series(symbol):
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range={yf_range}",
            headers=headers,
            timeout=6,
        )
        if r.status_code != 200:
            return {}
        res = r.json()["chart"]["result"][0]
        timestamps = res.get("timestamp", [])
        closes = res["indicators"]["quote"][0].get("close", [])
        series = {}
        for ts, val in zip(timestamps, closes):
            if val is not None:
                date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                series[date_str] = float(val)
        return series

    try:
        dates = []
        values = []

        if asset == "gold":
            s = get_series("GC=F")
            dates = sorted(s.keys())
            values = [round(s[d], 2) for d in dates]
        elif asset == "nvda":
            s = get_series("NVDA")
            dates = sorted(s.keys())
            values = [round(s[d], 2) for d in dates]
        elif asset == "igda":
            s = get_series("IGDA.L")
            dates = sorted(s.keys())
            values = [round(s[d], 2) for d in dates]
        elif asset == "rya":
            s = get_series("RYA.IR")
            dates = sorted(s.keys())
            values = [round(s[d], 2) for d in dates]
        elif asset == "usd_egp":
            s = get_series("USDEGP=X")
            dates = sorted(s.keys())
            values = [round(s[d], 4) for d in dates]
        elif asset == "eur_egp":
            s = get_series("EUREGP=X")
            dates = sorted(s.keys())
            values = [round(s[d], 4) for d in dates]
        elif asset == "eur_usd":
            s = get_series("EURUSD=X")
            dates = sorted(s.keys())
            values = [round(s[d], 4) for d in dates]
        elif asset in ("mint_20g", "philoro_20g", "mint_phil"):
            gold_s = get_series("GC=F")
            fx_s = get_series("EURUSD=X")
            last_fx = 1.08
            for d in sorted(gold_s.keys()):
                if d in fx_s and fx_s[d] > 0:
                    last_fx = fx_s[d]
                oz_eur = gold_s[d] / last_fx
                val = oz_eur if asset == "mint_phil" else (oz_eur / 31.1035) * 20
                dates.append(d)
                values.append(round(val, 2))
        elif asset == "gold_egp":
            gold_s = get_series("GC=F")
            usd_s = get_series("USDEGP=X")
            last_usd = 50.0
            if usd_s:
                last_usd = list(usd_s.values())[0]
            for d in sorted(gold_s.keys()):
                if d in usd_s and usd_s[d] > 0:
                    last_usd = usd_s[d]
                dates.append(d)
                values.append(round((gold_s[d] / 31.1035) * last_usd, 2))

        if not values:
            return {"asset": asset, "period": period, "labels": [], "values": []}

        first_v, last_v = values[0], values[-1]
        change_pct = ((last_v - first_v) / first_v * 100) if first_v else 0.0
        payload = {
            "asset": asset,
            "period": period,
            "labels": dates,
            "values": values,
            "min": min(values),
            "max": max(values),
            "avg": round(sum(values) / len(values), 4 if asset in ("usd_egp", "eur_egp", "eur_usd") else 2),
            "change_pct": round(change_pct, 2),
        }
        _set_cached(cache_key, payload)
        return payload
    except Exception as e:
        print(f"Error fetching history for {asset} ({period}): {e}")
        return {"asset": asset, "period": period, "labels": [], "values": [], "error": str(e)}


def fetch_all_data():
    """Fetch all data sources concurrently using threads."""
    results = {}
    errors = []

    def run(key, func):
        try:
            results[key] = func()
        except Exception as e:
            errors.append(f"{key}: {e}")
            results[key] = {"error": str(e)}

    threads = [
        threading.Thread(target=run, args=("exchange_rates", fetch_exchange_rates)),
        threading.Thread(target=run, args=("gold_price", fetch_gold_price)),
        threading.Thread(target=run, args=("mint_20g_bar", fetch_mint_20g_bar)),
        threading.Thread(
            target=run, args=("mint_philharmoniker", fetch_mint_philharmoniker)
        ),
        threading.Thread(target=run, args=("philoro_20g_bar", fetch_philoro_20g_bar)),
        threading.Thread(target=run, args=("nvda_stock", fetch_nvda_stock)),
        threading.Thread(target=run, args=("igda_stock", fetch_islamic_etf_stock)),
        threading.Thread(target=run, args=("rya_stock", fetch_ryanair_stock)),
        threading.Thread(target=run, args=("sparklines", fetch_sparklines)),
    ]

    for t in threads:
        t.daemon = True
        t.start()

    deadline = time.time() + 10.0
    for t in threads:
        remaining = deadline - time.time()
        if remaining > 0:
            t.join(timeout=remaining)

    # Ensure timed-out threads fall back to last-known-good instead of missing keys
    if "mint_20g_bar" not in results and "mint_20g" in _last_good_mint:
        results["mint_20g_bar"] = dict(_last_good_mint["mint_20g"], stale=True)
    if "mint_philharmoniker" not in results and "mint_phil" in _last_good_mint:
        results["mint_philharmoniker"] = dict(_last_good_mint["mint_phil"], stale=True)
    if "philoro_20g_bar" not in results and "philoro_20g" in _last_good_philoro:
        results["philoro_20g_bar"] = dict(_last_good_philoro["philoro_20g"], stale=True)

    results["philoro_mint_20g_bar"] = (
        _get_cached("philoro_mint_20g")
        or _last_good_philoro.get("philoro_mint_20g")
        or {}
    )
    results["philoro_mint_philharmoniker"] = (
        _get_cached("philoro_mint_phil")
        or _last_good_philoro.get("philoro_mint_phil")
        or {}
    )
    results["fetched_at"] = datetime.now(timezone.utc).isoformat()
    if errors:
        results["errors"] = errors

    return results


# --- Routes ---


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/data")
def api_data():
    data = fetch_all_data()
    return jsonify(data)


@app.route("/api/refresh")
def api_refresh():
    # Clear cache
    with _cache_lock:
        _cache.clear()
    data = fetch_all_data()
    return jsonify(data)


@app.route("/api/history")
def api_history():
    asset = request.args.get("asset", "gold")
    period = request.args.get("period", "30d")
    return jsonify(fetch_history(asset=asset, period=period))


@app.route("/health")
def health():
    """Lightweight health check for uptime monitors without triggering data scrapes."""
    return jsonify({"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()})


@app.route("/static/<path:filename>")
def static_files(filename):
    return send_from_directory("static", filename)


if __name__ == "__main__":
    print("🚀 Finance Dashboard starting on http://localhost:5050")
    app.run(host="0.0.0.0", port=5050, debug=True)
