"""AutoHunter PL: fetch fresh OLX car listings into listings.json.

Run: py update_listings.py
The mini-app loads listings.json automatically when it sits next to it.
"""
import json
import ssl
import urllib.parse
import urllib.request

QUERIES = ["BMW", "Mercedes-Benz", "Audi", "Volkswagen", "Toyota",
           "Honda", "Ford", "Opel", "Kia", "Hyundai", "Skoda",
           "Nissan", "Mazda", "Mitsubishi", "Subaru", "Peugeot",
           "Renault", "Seat", "Volvo", "Fiat"]
MAX_PRICE = 60000
PER_QUERY = 50


def ssl_context():
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return ssl.create_default_context()


def fetch(query):
    params = urllib.parse.urlencode({
        "offset": 0, "limit": PER_QUERY, "category_id": 84,
        "filter_float_price:from": 500, "filter_float_price:to": MAX_PRICE, "query": query,
        "sort_by": "created_at:desc",
    })
    req = urllib.request.Request(
        f"https://www.olx.pl/api/v1/offers/?{params}",
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/131.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Accept-Language": "pl-PL,pl;q=0.9",
            "Referer": "https://www.olx.pl/motoryzacja/samochody/",
        })
    with urllib.request.urlopen(req, timeout=30,
                                context=ssl_context()) as resp:
        return json.load(resp).get("data", [])


def param(offer, key):
    for p in offer.get("params", []):
        if p["key"] == key:
            return p["value"]
    return {}


def to_card(offer, idx):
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
    import re as _re
    oc = bool(_re.search(r"\boc\b|ubezpiecz", desc))
    tech = bool(_re.search(r"przegl|badania techniczne|\bbt\b", desc))
    docs_line = ("<br>🛡 Страховка OC: " + ("есть" if oc else "неизвестно")
                 + " · 🔧 Техосмотр: " + ("есть" if tech else "неизвестно"))
    return {
        "id": 1000 + idx,
        "name": offer["title"][:60],
        "price": int(price),
        "city": "Katowice" if city in ("Katowice",) else city,
        "photo": photo,
        "url": offer["url"],
        "meta": f"{year} · {fuel} · {gear}<br>{mileage} · {city}{docs_line}",
        "badge": "Повреждена по объявлению" if damaged else "Свежее объявление",
        "cls": "warn" if damaged else "good",
    }


def main():
    cards, seen = [], set()
    for query in QUERIES:
        try:
            offers = fetch(query)
        except Exception as exc:
            print(f"{query}: ошибка {exc}")
            continue
        for offer in offers:
            if offer["id"] in seen:
                continue
            seen.add(offer["id"])
            card = to_card(offer, len(cards))
            if card["price"] and card["photo"]:
                cards.append(card)
        print(f"{query}: всего {len(cards)}")
    if not cards:
        print("OLX не отдала данные — старый listings.json не трогаю")
        return
    with open("listings.json", "w", encoding="utf-8") as fh:
        json.dump(cards, fh, ensure_ascii=False)
    print(f"Готово: {len(cards)} машин в listings.json")


if __name__ == "__main__":
    main()
