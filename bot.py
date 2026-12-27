#!/usr/bin/env python3
"""AutoHunter PL - Telegram bot MVP.

Finds cheap cars in Poland for Russian/Ukrainian speakers:
- user sets filters (budget, city, gearbox)
- user sends a listing link and gets a quick risk check
- premium plan stub for instant alerts

Run: BOT_TOKEN=... python3 bot.py
No external dependencies: uses Telegram Bot API over HTTPS + sqlite3.
"""
import json
import logging
import os
import ssl
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("autohunter")

TOKEN = os.environ.get("BOT_TOKEN", "")
# HTTPS URL of the hosted mini-app, e.g. https://autohunter.example.com
WEBAPP_URL = os.environ.get("WEBAPP_URL", "")
API = f"https://api.telegram.org/bot{TOKEN}"
DB = os.path.join(os.path.dirname(__file__), "autohunter.db")

RED_FLAGS = [
    ("bez ekologii", "экология/DPF вырезаны"),
    ("ekologia off", "экология выключена"),
    ("stage", "чип-тюнинг, проверяй мотор и сцепление"),
    ("mapa", "прошивка, проверяй мотор"),
    ("uszkodzony", "машина повреждена"),
    ("na części", "продаётся на запчасти"),
    ("brak przeglądu", "нет техосмотра"),
    ("brak oc", "нет страховки OC"),
    ("korozja", "есть коррозия"),
    ("rdza", "есть ржавчина"),
    ("spawany dyfer", "заваренный дифференциал, дрифт-корч"),
    ("drift", "дрифт-проект, смотри кузов и пол"),
]


def db():
    conn = sqlite3.connect(DB)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY, budget INTEGER, city TEXT,
        gearbox TEXT, premium INTEGER DEFAULT 0, created_at INTEGER)"""
    )
    conn.commit()
    return conn


def _ssl_context():
    """Prefer OS trust store (antivirus CA on Windows), then certifi."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        pass
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


SSL_CONTEXT = _ssl_context()


def call(method, **params):
    """Telegram Bot API call with retries on network errors / 5xx."""
    params = {k: (json.dumps(v) if isinstance(v, (list, dict)) else v)
              for k, v in params.items()}
    data = urllib.parse.urlencode(params).encode()
    last_exc = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(f"{API}/{method}", data=data)
            with urllib.request.urlopen(req, timeout=35,
                                        context=SSL_CONTEXT) as resp:
                result = json.loads(resp.read().decode())
            if not result.get("ok", True):
                log.warning("API %s not ok: %s", method, result)
            return result
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = exc
            log.warning("API %s attempt %d failed: %s", method, attempt + 1, exc)
            time.sleep(2 ** attempt)
    raise last_exc


def send(chat_id, text, keyboard=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        params["reply_markup"] = json.dumps(keyboard)
    return call("sendMessage", **params)


def main_menu():
    rows = []
    if WEBAPP_URL:
        rows.append([{"text": "🚗 Открыть приложение",
                      "web_app": {"url": WEBAPP_URL}}])
    rows += [
        [{"text": "🔎 Настроить поиск", "callback_data": "setup"}],
        [{"text": "🧪 Проверить объявление", "callback_data": "check"}],
        [{"text": "⭐ Premium — мгновенные алерты", "callback_data": "premium"}],
        [{"text": "👤 Мой профиль", "callback_data": "profile"}],
    ]
    return {"inline_keyboard": rows}


SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")


def _sb(method, path, body=None):
    req = urllib.request.Request(
        f"{SUPABASE_URL}/rest/v1/{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"apikey": SUPABASE_KEY,
                 "Authorization": f"Bearer {SUPABASE_KEY}",
                 "Content-Type": "application/json",
                 "Prefer": "resolution=merge-duplicates,return=representation"})
    with urllib.request.urlopen(req, timeout=20, context=SSL_CONTEXT) as r:
        return json.loads(r.read().decode() or "[]")


def upsert_user(user_id):
    if SUPABASE_URL:
        try:
            _sb("POST", "users", {"user_id": user_id})
            return
        except Exception as exc:
            log.warning("supabase upsert failed: %s", exc)
    conn = db()
    conn.execute(
        "INSERT OR IGNORE INTO users(user_id, created_at) VALUES(?, ?)",
        (user_id, int(time.time())),
    )
    conn.commit()
    conn.close()


def set_field(user_id, field, value):
    assert field in {"budget", "city", "gearbox", "premium", "premium_until"}
    if SUPABASE_URL:
        try:
            _sb("POST", "users", {"user_id": user_id, field: value})
            return
        except Exception as exc:
            log.warning("supabase set failed: %s", exc)
    conn = db()
    conn.execute(f"UPDATE users SET {field}=? WHERE user_id=?", (value, user_id))
    conn.commit()
    conn.close()


def grant_premium(user_id):
    grant_premium(user_id)
    set_field(user_id, "premium_until", int(time.time()) + 30 * 86400)


def get_user(user_id):
    if SUPABASE_URL:
        try:
            rows = _sb("GET", f"users?user_id=eq.{user_id}&select=budget,city,gearbox,premium,premium_until")
            if rows:
                r = rows[0]
                until = r.get("premium_until") or 0
                active = 1 if (r.get("premium") and
                               (not until or until > int(time.time()))) else 0
                return (r.get("budget"), r.get("city"), r.get("gearbox"),
                        active, until)
            return (None, None, None, 0, 0)
        except Exception as exc:
            log.warning("supabase get failed: %s", exc)
    conn = db()
    row = conn.execute(
        "SELECT budget, city, gearbox, premium FROM users WHERE user_id=?",
        (user_id,),
    ).fetchone()
    conn.close()
    return (row + (0,)) if row else (None, None, None, 0, 0)


def score_listing(text):
    """0-100: higher is safer. Each red flag costs points."""
    low = text.lower()
    score = 100
    for needle, _ in RED_FLAGS:
        if needle in low:
            score -= 18
    mileage = re.search(r"(\d[\d\s]{2,})\s*(km|тыс)", low)
    if mileage:
        km = int(re.sub(r"\D", "", mileage.group(1)))
        if km > 400_000:
            score -= 20
        elif km > 300_000:
            score -= 10
    return max(0, score)


def check_listing(text):
    low = text.lower()
    flags = [msg for needle, msg in RED_FLAGS if needle in low]
    price = re.search(r"(\d[\d\s]{2,})\s*(zł|pln)", low)
    mileage = re.search(r"(\d[\d\s]{2,})\s*(km|тыс)", low)
    lines = ["🧪 <b>Быстрая проверка</b>",
             f"📊 Оценка безопасности: {score_listing(text)}/100"]
    if price:
        lines.append(f"💰 Цена в тексте: {price.group(1).strip()} zł")
    if mileage:
        lines.append(f"🛣 Пробег в тексте: {mileage.group(1).strip()} км")
    if flags:
        lines.append("⚠️ Красные флаги:")
        lines += [f"• {f}" for f in flags]
        lines.append("Вердикт: смотреть только вживую и торговаться.")
    else:
        lines.append("✅ Явных красных флагов в тексте нет.")
        lines.append("Вердикт: можно ехать смотреть, но проверяй VIN, пороги и документы.")
    return "\n".join(lines)


# Simple per-user conversation state kept in memory for the MVP.
STATE = {}
CHECK_COUNT = {}


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    user_id = msg["from"]["id"]
    text = (msg.get("text") or "").strip()
    upsert_user(user_id)

    if msg.get("successful_payment"):
        grant_premium(user_id)
        send(chat_id, "⭐ Premium включён на 30 дней! Алерты о новых машинах "
                      "теперь приходят сразу.", main_menu())
        return

    if text.startswith("/stats"):
        owner = os.environ.get("OWNER_ID")
        if not owner or str(user_id) != owner:
            return
        try:
            users = _sb("GET", "users?select=user_id,premium")
            from datetime import datetime, timezone, timedelta
            today = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d")
            events = _sb("GET", f"events?select=user_id,event&created_at=gte.{today}T00:00:00Z&limit=1000")
        except Exception as exc:
            send(chat_id, f"Статистика пока недоступна: {exc}")
            return
        premium = sum(1 for u in users if u.get("premium"))
        uniq = len({e.get("user_id") for e in events if e.get("user_id")})
        from collections import Counter
        top = Counter(e.get("event") for e in events).most_common(6)
        lines = ["📊 <b>Статистика AutoHunter</b>",
                 f"👥 Пользователей всего: {len(users)}",
                 f"⭐ Premium: {premium}",
                 f"📅 Сегодня активных: {uniq}, действий: {len(events)}"]
        for name, count in top:
            lines.append(f"• {name}: {count}")
        send(chat_id, "\n".join(lines))
        return

    if text.startswith("/logs"):
        owner = os.environ.get("OWNER_ID")
        if not owner or str(user_id) != owner:
            return
        try:
            rows = _sb("GET", "events?select=username,event,detail,created_at"
                              "&order=created_at.desc&limit=30")
        except Exception as exc:
            send(chat_id, f"Логи пока недоступны: {exc}")
            return
        if not rows:
            send(chat_id, "Логов пока нет.")
            return
        lines = ["📋 <b>Последние действия</b>"]
        for r in rows:
            when = (r.get("created_at") or "")[11:16]
            detail = (r.get("detail") or "")[:80]
            lines.append(f"{when} {r.get('username') or '?'} — "
                         f"{r.get('event')}" + (f": {detail}" if detail else ""))
        send(chat_id, "\n".join(lines))
        return

    if text.startswith("/start premium"):
        handle_callback({"id": "0", "from": msg["from"],
                         "message": {"chat": {"id": chat_id}},
                         "data": "premium"})
        return
    if text.startswith("/start"):
        owner = os.environ.get("OWNER_ID")
        if owner and str(user_id) != owner:
            u = msg["from"]
            name = u.get("first_name", "")
            uname = "@" + u["username"] if u.get("username") else "без юзернейма"
            try:
                send(int(owner),
                     f"👤 Новый пользователь нажал /start\n"
                     f"{name} {uname}\nID: {user_id}")
            except Exception:
                pass
        send(chat_id,
             "🚗 <b>AutoHunter PL</b>\n"
             "Нахожу дешёвые живые машины в Польше и предупреждаю о хламе до поездки.\n\n"
             "Настрой поиск один раз — и получай только подходящие варианты.",
             main_menu())
        return

    state = STATE.get(user_id)
    if state == "budget":
        digits = re.sub(r"\D", "", text)
        if digits:
            set_field(user_id, "budget", int(digits))
            STATE[user_id] = "city"
            send(chat_id, "🏙 В каком городе ищем? Например: Katowice")
        else:
            send(chat_id, "Напиши бюджет цифрами, например 10000")
        return
    if state == "city":
        set_field(user_id, "city", text)
        STATE[user_id] = "gearbox"
        send(chat_id, "⚙️ Коробка?", {"inline_keyboard": [[
            {"text": "Механика", "callback_data": "gear_manual"},
            {"text": "Автомат", "callback_data": "gear_auto"},
            {"text": "Любая", "callback_data": "gear_any"},
        ]]})
        return
    if state == "check":
        STATE.pop(user_id, None)
        _, _, _, premium = get_user(user_id)
        today = time.strftime("%Y-%m-%d")
        key = (user_id, today)
        CHECK_COUNT[key] = CHECK_COUNT.get(key, 0) + 1
        if not premium and CHECK_COUNT[key] > 3:
            send(chat_id,
                 "🔒 Бесплатный лимит проверок на сегодня закончился (3/день).\n"
                 "⭐ С Premium проверки без лимита + мгновенные алерты "
                 "о новых машинах.", main_menu())
            return
        send(chat_id, check_listing(text), main_menu())
        return

    send(chat_id, "Выбери действие 👇", main_menu())


def handle_callback(cb):
    chat_id = cb["message"]["chat"]["id"]
    user_id = cb["from"]["id"]
    data = cb.get("data", "")
    upsert_user(user_id)
    call("answerCallbackQuery", callback_query_id=cb["id"])

    if data == "setup":
        STATE[user_id] = "budget"
        send(chat_id, "💰 Какой бюджет в zł? Например: 10000")
    elif data.startswith("gear_"):
        gear = {"gear_manual": "manual", "gear_auto": "auto", "gear_any": "any"}[data]
        set_field(user_id, "gearbox", gear)
        STATE.pop(user_id, None)
        budget, city, _, _ = get_user(user_id)
        send(chat_id,
             f"✅ Поиск настроен: до {budget} zł, {city}, коробка: {gear}.\n"
             "Бесплатно: подборка раз в день. Premium: алерт сразу, как появится машина.",
             main_menu())
    elif data == "check":
        STATE[user_id] = "check"
        send(chat_id, "Пришли ссылку или текст объявления — проверю красные флаги.")
    elif data == "premium":
        send(chat_id,
             "⭐ <b>Premium — 300 ⭐ или 8 USDT / 30 дней</b>\n"

"\n"
             "🆓 <b>Без Premium:</b>\n"
"\n"
             "• Лента машин и поиск\n"
"\n"
             "• Проверка объявлений: 3 в день\n"
"\n"
             "• Новые машины видишь в общей ленте\n"

"\n"
             "⭐ <b>С Premium:</b>\n"
"\n"
             "• 🔔 Алерт СРАЗУ, как появилась машина под твой поиск — "
             "хорошие варианты уходят за часы, ты первый\n"
"\n"
             "• 🧪 Проверка объявлений без лимита\n"
"\n"
             "• 💰 Оценка цены: дорого / нормально / халява\n"

"\n"
             "💡 <b>Почему это того стоит:</b>\n"
             "Хорошая машина по честной цене уходит за 2–3 часа. "
             "Пока обычный человек вечером зайдёт полистать ленту — "
             "её уже забрали. С Premium ты узнаёшь о ней первым "
             "и успеваешь позвонить продавцу раньше всех.\n"
             "Одна удачная покупка экономит 1000–2000 zł на торге "
             "и ремонте. "
             "Выбери способ оплаты ниже.",
             {"inline_keyboard": [
                 [{"text": "⭐ Купить Premium — 300 Stars",
                   "callback_data": "buy_premium"}],
                 [{"text": "₿ Купить Premium — крипта (USDT)",
                   "callback_data": "buy_crypto"}]]})
    elif data == "buy_premium":
        call("sendInvoice", chat_id=chat_id,
             title="AutoHunter PL Premium",
             description="Мгновенные алерты о новых машинах на 30 дней",
             payload="premium_30d", currency="XTR",
             prices=[{"label": "Premium 30 дней", "amount": 300}])

    elif data == "buy_crypto":
        token = os.environ.get("CRYPTO_PAY_TOKEN", "")
        if not token:
            send(chat_id, "Крипто-оплата скоро подключится. Пока доступна "
                          "оплата Stars ⭐", main_menu())
            return
        try:
            req = urllib.request.Request(
                "https://pay.crypt.bot/api/createInvoice",
                data=json.dumps({
                    "asset": "USDT", "amount": "8",
                    "description": "AutoHunter PL Premium 30 дней",
                    "payload": f"premium:{user_id}",
                    "paid_btn_name": "callback",
                    "paid_btn_url": "https://t.me/auto_hunter_pl_bot",
                }).encode(),
                headers={"Crypto-Pay-API-Token": token,
                         "Content-Type": "application/json",
                         "User-Agent": "AutoHunterPL/1.0"})
            with urllib.request.urlopen(req, timeout=20,
                                        context=_ssl_context()) as resp:
                result = json.loads(resp.read().decode())["result"]
            send(chat_id, "₿ Оплата криптой: 8 USDT за 30 дней Premium.\n"
                          "После оплаты Premium включится автоматически.",
                 {"inline_keyboard": [[{"text": "💳 Оплатить 8 USDT",
                                        "url": result["bot_invoice_url"]}]]})
        except Exception as exc:
            print("crypto invoice error:", exc)
            send(chat_id, f"Не удалось создать счёт: {exc}. "
                          "Попробуй Stars ⭐", main_menu())
    elif data == "profile":
        budget, city, gear, premium = get_user(user_id)
        send(chat_id,
             f"👤 Бюджет: {budget or '—'} zł\n🏙 Город: {city or '—'}\n"
             f"⚙️ Коробка: {gear or '—'}\n⭐ Premium: {'да' if premium else 'нет'}",
             main_menu())


def run_webhook(port):
    """Webhook mode for free hosting (Render): Telegram pushes updates."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/premium"):
                from urllib.parse import urlparse, parse_qs
                uid = parse_qs(urlparse(self.path).query).get("uid", ["0"])[0]
                try:
                    user = get_user(int(uid))
                    prem, until = user[3], user[4]
                except Exception:
                    prem, until = 0, 0
                body = json.dumps({"premium": bool(prem),
                                   "until": until}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"AutoHunter PL bot is alive")

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            try:
                upd = json.loads(self.rfile.read(length) or b"{}")
                if upd.get("update_type") == "invoice_paid":
                    payload = upd["payload"].get("payload", "")
                    if payload.startswith("premium:"):
                        uid = int(payload.split(":")[1])
                        upsert_user(uid)
                        grant_premium(uid)
                        send(uid, "⭐ Premium включён на 30 дней! "
                                  "Спасибо за оплату криптой.")
                    self.send_response(200); self.end_headers()
                    self.wfile.write(b"ok"); return
                if "pre_checkout_query" in upd:
                    call("answerPreCheckoutQuery",
                         pre_checkout_query_id=upd["pre_checkout_query"]["id"],
                         ok=True)
                elif "message" in upd:
                    handle_message(upd["message"])
                elif "callback_query" in upd:
                    handle_callback(upd["callback_query"])
            except Exception as exc:
                print("webhook error:", exc)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    base = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    if base:
        try:
            call("setWebhook", url=f"{base}/webhook")
            print("Webhook set:", base)
        except Exception as exc:
            print("setWebhook error:", exc)
    print("AutoHunter PL bot started (webhook)")
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()


_alert_watermark = int(time.time())


def alert_loop():
    """Notify Premium users about fresh cars from the database."""
    global _alert_watermark
    while True:
        time.sleep(600)
        try:
            if not SUPABASE_URL:
                continue
            cars = _sb("GET", "cars?select=id,name,price,city,url,source,created,brand"
                              f"&created=gt.{_alert_watermark}"
                              "&order=created.asc&limit=100")
            if not cars:
                continue
            _alert_watermark = max(c.get("created") or _alert_watermark
                                   for c in cars)
            rows = _sb("GET", "users?premium=eq.1&select=user_id,budget,city,brand,premium_until")
            for r in rows:
                if r.get("premium_until") and r["premium_until"] < int(time.time()):
                    continue
                sent = 0
                for car in cars:
                    if sent >= 5:
                        break
                    if r.get("budget") and car.get("price", 0) > r["budget"]:
                        continue
                    if r.get("city") and r["city"].lower() not in (
                            car.get("city", "").lower()):
                        continue
                    if r.get("brand") and r["brand"] != car.get("brand"):
                        continue
                    send(r["user_id"],
                         f"🔔 Новая машина под твой поиск!\n"
                         f"🚗 {car.get('name','')}\n"
                         f"💰 {car.get('price','')} zł · "
                         f"📍 {car.get('city','')} · {car.get('source','')}\n"
                         f"{car.get('url','')}")
                    sent += 1
            # price_drop: favorites whose price went down
            favs = _sb("GET", "favorites?select=user_id,car_id,price&limit=500")
            for fav in favs:
                cars = _sb("GET", f"cars?id=eq.{fav['car_id']}"
                                  "&select=name,price,url,city")
                if not cars:
                    continue
                car = cars[0]
                if car["price"] < fav["price"]:
                    send(fav["user_id"],
                         f"💸 Цена упала на машину из избранного!\n"
                         f"🚗 {car['name']}\n"
                         f"Была {fav['price']} zł, стала {car['price']} zł\n"
                         f"📍 {car.get('city','')}\n{car.get('url','')}")
                    _sb("POST", "favorites", {"user_id": fav["user_id"],
                        "car_id": fav["car_id"], "price": car["price"]})
        except Exception as exc:
            print("alert loop error:", exc)


def fetch_listings():
    req = urllib.request.Request(LISTINGS_URL,
                                 headers={"User-Agent": "AutoHunterPL/1.0"})
    with urllib.request.urlopen(req, timeout=20,
                                context=_ssl_context()) as resp:
        return json.loads(resp.read().decode("utf-8"))


def alert_loop():
    """Notify users about fresh listings matching budget/city."""
    global _seen_ids
    while True:
        try:
            cars = fetch_listings()
            fresh = [c for c in cars if c.get("id") not in _seen_ids]
            if _seen_ids and fresh:
                if SUPABASE_URL:
                    rows = _sb("GET", "users?premium=eq.1&select=user_id,budget,city,brand,premium_until")
                    users = [(r["user_id"], r.get("budget"), r.get("city"))
                             for r in rows]
                else:
                    conn = db()
                    users = conn.execute(
                        "SELECT user_id, budget, city FROM users WHERE premium=1").fetchall()
                    conn.close()
                for user_id, budget, city in users:
                    for car in fresh[:20]:
                        if budget and car.get("price", 0) > budget:
                            continue
                        if city and city.lower() not in (
                                car.get("city", "").lower()):
                            continue
                        send(user_id,
                             f"🔔 Новая машина под твой поиск!\n"
                             f"🚗 {car.get('name','')}\n"
                             f"💰 {car.get('price','')} zł · "
                             f"📍 {car.get('city','')}\n{car.get('url','')}")
            _seen_ids = {c.get("id") for c in cars}
            # price_drop: favorites whose price went down
            favs = _sb("GET", "favorites?select=user_id,car_id,price&limit=500")
            for fav in favs:
                cars = _sb("GET", f"cars?id=eq.{fav['car_id']}"
                                  "&select=name,price,url,city")
                if not cars:
                    continue
                car = cars[0]
                if car["price"] < fav["price"]:
                    send(fav["user_id"],
                         f"💸 Цена упала на машину из избранного!\n"
                         f"🚗 {car['name']}\n"
                         f"Была {fav['price']} zł, стала {car['price']} zł\n"
                         f"📍 {car.get('city','')}\n{car.get('url','')}")
                    _sb("POST", "favorites", {"user_id": fav["user_id"],
                        "car_id": fav["car_id"], "price": car["price"]})
        except Exception as exc:
            print("alert loop error:", exc)
        time.sleep(600)



def main():
    if not TOKEN:
        raise SystemExit("Set BOT_TOKEN env var first (from @BotFather).")
    threading.Thread(target=alert_loop, daemon=True).start()
    port = os.environ.get("PORT")
    if port:
        run_webhook(int(port))
        return
    offset = 0
    print("AutoHunter PL bot started")
    while True:
        try:
            resp = call("getUpdates", offset=offset, timeout=30)
            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                if "pre_checkout_query" in upd:
                    call("answerPreCheckoutQuery",
                         pre_checkout_query_id=upd["pre_checkout_query"]["id"],
                         ok=True)
                elif "message" in upd:
                    handle_message(upd["message"])
                elif "callback_query" in upd:
                    handle_callback(upd["callback_query"])
        except Exception as exc:  # keep the MVP alive
            print("error:", exc)
            time.sleep(3)


if __name__ == "__main__":
    main()
