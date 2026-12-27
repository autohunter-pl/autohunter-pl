"""Load OLX cars into Supabase cars table, page by page."""
import json
import os
import re
import ssl
import time
import urllib.parse
import urllib.request

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
BRANDS = ["BMW", "Mercedes-Benz", "Audi", "Volkswagen", "Toyota",
          "Honda", "Ford", "Opel", "Kia", "Hyundai", "Skoda",
          "Nissan", "Mazda", "Mitsubishi", "Subaru", "Peugeot",
          "Renault", "Seat", "Volvo", "Fiat", "Citroen", "Dacia",
          "Suzuki", "Chevrolet", "Alfa Romeo", "Mini", "Jeep",
          "Land Rover", "Porsche", "Lexus", "Mitsubishi"]
PAGES = int(os.environ.get("PAGES", "20"))
PER_PAGE = 50


def param(offer, key):
    for p in offer.get("params", []):
        if p["key"] == key:
            return p["value"]
    return {}


def fetch(query, offset):
    params = urllib.parse.urlencode({
        "offset": offset, "limit": PER_PAGE, "category_id": 84,
        "filter_float_price:from": 500, "filter_float_price:to": 60000,
        "query": query, "sort_by": "created_at:desc",
    })
    req = urllib.request.Request(
        f"https://www.olx.pl/api/v1/offers/?{params}",
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 Chrome/131.0.0.0",
                 "Accept": "application/json",
                 "Referer": "https://www.olx.pl/motoryzacja/samochody/"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp).get("data", [])


def to_row(offer, brand):
    price = param(offer, "price").get("value") or 0
    year = param(offer, "year").get("label", "").strip()
    fuel = param(offer, "petrol").get("label", "")
    gear = param(offer, "transmission").get("label", "")
    mileage = param(offer, "milage").get("label", "")
    city = offer.get("location", {}).get("city", {}).get("name", "Polska")
    photos = offer.get("photos") or []
    photo = (photos[0]["link"].replace("{width}", "800")
             .replace("{height}", "600")) if photos else ""
    damaged = param(offer, "condition").get("key") == "damaged"
    desc = (offer.get("description") or "").lower()
    oc = bool(re.search(r"\boc\b|ubezpiecz", desc))
    tech = bool(re.search(r"przegl|badania techniczne|\bbt\b", desc))
    docs = ("<br>🛡 Страховка OC: " + ("есть" if oc else "неизвестно")
            + " · 🔧 Техосмотр: " + ("есть" if tech else "неизвестно"))
    return {
        "id": int(offer["id"]), "name": offer["title"][:80],
        "brand": brand, "price": int(price), "city": city,
        "photo": photo, "url": offer["url"], "source": "OLX",
        "meta": f"{year} · {fuel} · {gear}<br>{mileage} · {city}{docs}",
        "badge": ("⚠️ Повреждена по объявлению" if damaged
                  else "✅ Без повреждений в объявлении"),
        "cls": "warn" if damaged else "good",
    }


def upsert(rows):
    req = urllib.request.Request(
        f"{SUPABASE_URL}/rest/v1/cars",
        data=json.dumps(rows).encode(), method="POST",
        headers={"apikey": SUPABASE_KEY,
                 "Authorization": f"Bearer {SUPABASE_KEY}",
                 "Content-Type": "application/json",
                 "Prefer": "resolution=merge-duplicates"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        resp.read()


def main():
    total = 0
    for brand in BRANDS:
        for page in range(PAGES):
            try:
                offers = fetch(brand, page * PER_PAGE)
            except Exception as exc:
                print(brand, page, "ошибка", exc)
                break
            if not offers:
                break
            rows = [r for r in (to_row(o, brand) for o in offers)
                    if r["price"] >= 500 and r["photo"]
                    and not re.search(r"na części|skup|rozbiór|części",
                                      r["name"].lower())]
            if rows:
                upsert(rows)
                total += len(rows)
            print(brand, "страница", page + 1, "всего", total)
            time.sleep(0.5)
    print("Готово:", total)


if __name__ == "__main__":
    main()
