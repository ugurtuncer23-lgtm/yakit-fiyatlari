#!/usr/bin/env python3
"""EPDK il bazli akaryakit fiyatlarini toplar ve data/fiyatlar.json uretir.

Kaynak: EPDK "Illere Gore Akaryakit Bayi Fiyatlari" web servisi
(GET, ilPlakaKodu parametresi, dakikada 1 sorgu siniri).
Istanbul: 341 = Anadolu, 342 = Avrupa.

Ortam degiskenleri (opsiyonel):
  EPDK_BASE_URL   servis adresi (varsayilan asagida)
  EPDK_DELAY      istekler arasi bekleme saniyesi (varsayilan 65)
  EPDK_ONLY       virgullu plaka kodlari, ornek "6,341" (deneme icin)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE_URL = os.environ.get(
    "EPDK_BASE_URL",
    "https://apigateway.epdk.gov.tr/petrolPiyasasiIllereGoreAkaryakitFiyatlari",
)
DELAY = float(os.environ.get("EPDK_DELAY", "65"))
OUT_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "fiyatlar.json")
STALE_DAYS = 14  # bir markanin kaydi en yeni kayittan bu kadar eskiyse sayilmaz

CODES = [c for c in range(1, 82) if c != 34] + [341, 342]


def norm(text):
    """Turkce buyuk/kucuk harf farklarini silip karsilastirmayi kolaylastirir."""
    t = (text or "").replace("İ", "i").replace("I", "i").replace("ı", "i")
    return t.lower().replace("ş", "s").replace("ğ", "g").replace("ü", "u") \
        .replace("ö", "o").replace("ç", "c").strip()


def classify(yakit_tipi):
    n = norm(yakit_tipi)
    if "lpg" in n or "otogaz" in n:
        return "lpg"
    if "benzin" in n and "95" in n:
        return "benzin"
    if n.startswith("motorin") and not any(w in n for w in ("premium", "ultra", "pro", "super", "plus")):
        return "motorin"
    return None


def parse_date(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).date()
    except Exception:
        return None


def http_get(url, body=None, timeout=60):
    headers = {"Accept": "application/json", "User-Agent": "yakit-fiyatlari/1.0"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_province(code):
    """Once ?ilPlakaKodu=, olmazsa JSON govdeli GET dener. Liste dondurur."""
    attempts = [
        (BASE_URL + "?" + urllib.parse.urlencode({"ilPlakaKodu": code}), None),
        (BASE_URL + "?" + urllib.parse.urlencode({"ilPlakakodu": code}), None),
        (BASE_URL, {"ilPlakaKodu": code}),
    ]
    last_err = None
    for url, body in attempts:
        try:
            data = http_get(url, body)
            if isinstance(data, dict):  # bazi servisler {"data":[...]} sarar
                data = data.get("data") or data.get("Data") or []
            if isinstance(data, list) and data:
                return data
            last_err = "bos veya beklenmeyen cevap"
        except urllib.error.HTTPError as e:
            last_err = "HTTP %s" % e.code
            if e.code == 429:
                time.sleep(70)
        except Exception as e:  # ag hatasi, bozuk JSON
            last_err = repr(e)
    raise RuntimeError(last_err)


def summarize(rows, seen_types):
    """Marka basina en yeni kaydi alir, eski kayitlari eler, markalarin ortalamasini verir."""
    latest = {}  # (yakit, marka) -> (tarih, fiyat)
    for r in rows:
        seen_types.add(r.get("YakitTipi"))
        kind = classify(r.get("YakitTipi"))
        d = parse_date(r.get("GecerlilikTarihi"))
        p = r.get("OrtalamaFiyat")
        if kind is None or d is None or not isinstance(p, (int, float)) or p <= 0:
            continue
        key = (kind, norm(r.get("Marka")))
        if key not in latest or d > latest[key][0]:
            latest[key] = (d, float(p))
    out = {}
    for kind in ("benzin", "motorin", "lpg"):
        items = [v for (k, _), v in latest.items() if k == kind]
        if not items:
            continue
        newest = max(d for d, _ in items)
        fresh = [p for d, p in items if (newest - d).days <= STALE_DAYS]
        out[kind] = round(sum(fresh) / len(fresh), 2)
        out[kind + "_tarih"] = newest.isoformat()
    return out


def main():
    only = os.environ.get("EPDK_ONLY")
    codes = [int(c) for c in only.split(",")] if only else CODES

    previous = {}
    try:
        with open(OUT_PATH, encoding="utf-8") as f:
            previous = json.load(f).get("iller", {})
    except Exception:
        pass

    iller = dict(previous)
    seen_types = set()
    failed = []
    for i, code in enumerate(codes):
        if i:
            time.sleep(DELAY)
        try:
            rows = fetch_province(code)
            summary = summarize(rows, seen_types)
            if not summary:
                raise RuntimeError("taninan yakit turu yok")
            iller[str(code)] = summary
            print("OK  ", code, summary, flush=True)
        except Exception as e:
            failed.append(code)
            print("HATA", code, e, flush=True)

    print("Gorulen yakit turleri:", sorted(t for t in seen_types if t), flush=True)
    if len(failed) == len(codes):
        print("Hicbir il alinamadi; dosya degistirilmedi.", file=sys.stderr)
        sys.exit(1)

    # Turkiye geneli: illerin ortalamasi (il verisi yoksa yedek)
    ulusal = {}
    for kind in ("benzin", "motorin", "lpg"):
        vals = [v[kind] for v in iller.values() if kind in v]
        if vals:
            ulusal[kind] = round(sum(vals) / len(vals), 2)

    result = {
        "guncelleme": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kaynak": "EPDK - Illere Gore Akaryakit Bayi Fiyatlari (marka ortalamasi)",
        "not": "Il ortalamasidir; istasyon fiyati farkli olabilir. 341=Istanbul Anadolu, 342=Istanbul Avrupa.",
        "ulusal": ulusal,
        "iller": iller,
        "alinamayan": failed,
    }
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1, sort_keys=True)
    print("Yazildi:", os.path.abspath(OUT_PATH), "alinamayan:", failed, flush=True)


if __name__ == "__main__":
    main()
