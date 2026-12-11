"""Canlı skor yerel sunucusu.

API anahtarını .env dosyasından okur, tarayıcıya hiç göndermez.
API-Football isteklerini önbellekler (ücretsiz paket: günde 100 istek).
Yerelde:   python3 server.py   →   http://localhost:8787
İnternette: PORT ve API_FOOTBALL_KEY ortam değişkenleriyle çalışır (Render vb.).
"""
import json, os, ssl, time, threading, urllib.request, urllib.parse, urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://v3.football.api-sports.io/"
PORT = int(os.environ.get("PORT", "8787"))
HOST = "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1"  # internette herkese, yerelde sadece bu bilgisayara
# İzin verilen uç noktalar ve önbellek süreleri (saniye)
ALLOWED = {"fixtures": 300, "predictions": 12 * 3600, "players/topscorers": 12 * 3600,
           "players/topassists": 12 * 3600, "status": 300, "standings": 6 * 3600}

CTX = ssl.create_default_context(cafile="/etc/ssl/cert.pem") if os.path.exists("/etc/ssl/cert.pem") else ssl.create_default_context()
cache, lock = {}, threading.Lock()
remaining = {"v": None}
limit = {"until": 0.0}  # günlük hak bitince yarın 00:00 UTC'ye (03:00 TR) kadar veri servisine hiç gitme
LIMIT_MSG = "Bugünkü ücretsiz veri hakkı (günde 100 istek) doldu. Saat 03:00'te yenilenir."


def next_utc_midnight():
    t = time.gmtime()
    return time.time() + (86400 - (t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec)) + 60


def body_errors(body):
    try:
        e = json.loads(body).get("errors")
    except Exception:
        return None
    if not e:
        return None
    vals = list(e.values()) if isinstance(e, dict) else list(e)
    txt = " · ".join(str(v) for v in vals)
    if "request limit" in txt or "requests" in (e if isinstance(e, dict) else {}):
        limit["until"] = next_utc_midnight()
        remaining["v"] = "0"
    return txt


def key():
    if os.environ.get("API_FOOTBALL_KEY"):
        return os.environ["API_FOOTBALL_KEY"].strip()
    try:
        with open(os.path.join(HERE, ".env"), encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("API_FOOTBALL_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return ""


def ttl_for(path, qs):
    t = ALLOWED[path]
    if path == "fixtures" and "id" in qs:
        t = 120  # tek maç detayı
    elif path == "fixtures" and "date" in qs:
        import datetime as _dt
        d, today = qs["date"][0], _dt.date.today().isoformat()
        t = 12 * 3600 if d < today else 3600 if d > today else 300  # geçmiş gün değişmez, yarın az değişir
    return t


tlock = threading.Lock()
last_call = {"t": 0.0}
MIN_GAP = 6.5  # ücretsiz paket: dakikada en fazla ~10 istek


def call(url):
    """Veri servisine tek istek (sıraya sokulmuş). (kod, gövde) döndürür."""
    k = key()
    if not k:
        return 503, json.dumps({"hata": "API anahtarı yok. Yerelde .env dosyasına, internette (Render) Environment bölümüne API_FOOTBALL_KEY ekle."}).encode()
    if time.time() < limit["until"]:
        return 429, json.dumps({"hata": LIMIT_MSG}, ensure_ascii=False).encode()
    with tlock:
        wait = MIN_GAP - (time.time() - last_call["t"])
        if wait > 0:
            time.sleep(wait)
        last_call["t"] = time.time()
    req = urllib.request.Request(url, headers={"x-apisports-key": k, "User-Agent": "canli-skor-prototip/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25, context=CTX) as r:
            body = r.read()
            rem = r.headers.get("x-ratelimit-requests-remaining")
            if rem is not None:
                remaining["v"] = rem
            body_errors(body)  # hak bittiyse işaretle
            return 200, body
    except urllib.error.HTTPError as e:
        return e.code, json.dumps({"hata": f"Veri servisi {e.code} döndü: {e.reason}"}).encode()
    except Exception as e:
        return 502, json.dumps({"hata": f"Veri servisine ulaşılamadı: {e}"}).encode()


def fetch(path, query):
    qs = urllib.parse.parse_qs(query)
    url = BASE + path + ("?" + query if query else "")
    now = time.time()
    with lock:
        hit = cache.get(url)
        if hit and now - hit[0] < ttl_for(path, qs):
            return 200, hit[1]
    code, body = call(url)
    err = body_errors(body) if code == 200 else "x"
    if not err:
        with lock:
            cache[url] = (now, body)
        save_stale(url, body)
        return code, body
    # Hata: varsa son sağlam veriyi göster (hak bitince site boş kalmasın)
    old = hit[1] if hit else load_stale(url)
    if old:
        return 200, old
    if time.time() < limit["until"]:
        return 429, json.dumps({"hata": LIMIT_MSG}, ensure_ascii=False).encode()
    return code, body


import hashlib
STALE = os.path.join(HERE, "veri", "son")
os.makedirs(STALE, exist_ok=True)


def _sp(url):
    return os.path.join(STALE, hashlib.sha1(url.encode()).hexdigest() + ".json")


def save_stale(url, body):
    try:
        with open(_sp(url), "wb") as f:
            f.write(body)
    except OSError:
        pass


def load_stale(url):
    try:
        with open(_sp(url), "rb") as f:
            return f.read()
    except OSError:
        return None


# ---------- Geçmiş maç analizi (diskte kalıcı önbellek) ----------
import datetime as dt
DATA = os.path.join(HERE, "veri")
os.makedirs(DATA, exist_ok=True)
DONE = {"FT", "AET", "PEN"}
oldest_ok = {"d": None}  # ücretsiz paket eski günleri vermiyor: bir kez öğrenince bir daha sorma
jobs, jlock = {}, threading.Lock()


class ApiError(Exception):
    pass


def api_json(path):
    code, body = call(BASE + path)
    d = json.loads(body or b"{}")
    if code != 200 or d.get("hata"):
        raise ApiError(d.get("hata") or f"HTTP {code}")
    errs = d.get("errors")
    if errs:
        raise ApiError("Veri servisi: " + " · ".join(errs.values() if isinstance(errs, dict) else errs))
    return d.get("response") or []


def disk(name, make, keep):
    fp = os.path.join(DATA, name)
    if os.path.exists(fp):
        with open(fp, encoding="utf-8") as f:
            return json.load(f), True
    data = make()
    if keep(data):
        with open(fp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    return data, False


def day_list(d):
    def make():
        out = []
        for x in api_json(f"fixtures?date={d.isoformat()}&timezone=Europe%2FIstanbul"):
            out.append({"id": x["fixture"]["id"], "ts": x["fixture"]["timestamp"], "lg": x["league"]["id"],
                        "st": x["fixture"]["status"]["short"], "h": x["teams"]["home"]["id"], "a": x["teams"]["away"]["id"]})
        return out
    return disk(f"gun_{d.isoformat()}.json", make, lambda _: d < dt.date.today())


def fixture(fid):
    def make():
        r = api_json(f"fixtures?id={fid}")
        return r[0] if r else None
    return disk(f"mac_{fid}.json", make, lambda r: bool(r) and r["fixture"]["status"]["short"] in DONE)


def num(v):
    try:
        return float(str(v).replace("%", ""))
    except (TypeError, ValueError):
        return 0.0


STAT = {"sh": "Total Shots", "sot": "Shots on Goal", "cor": "Corner Kicks", "foul": "Fouls", "yel": "Yellow Cards",
        "red": "Red Cards", "off": "Offsides", "poss": "Ball Possession", "save": "Goalkeeper Saves"}


def aggregate(tid, fixtures):
    t = {"mac": 0, "gf": 0, "ga": 0, "maclar": [], "oyuncular": {}}
    for k in STAT:
        t[k] = 0.0
        t[k + "_a"] = 0.0
    for r in fixtures:
        home = r["teams"]["home"]["id"] == tid
        me, op = ("home", "away") if home else ("away", "home")
        gf, ga = r["goals"][me] or 0, r["goals"][op] or 0
        t["mac"] += 1; t["gf"] += gf; t["ga"] += ga
        t["ad"] = r["teams"][me]["name"]
        st = {s["team"]["id"]: {x["type"]: x["value"] for x in s["statistics"]} for s in (r.get("statistics") or [])}
        mine = st.get(tid, {}); theirs = next((v for k2, v in st.items() if k2 != tid), {})
        for k, name in STAT.items():
            t[k] += num(mine.get(name)); t[k + "_a"] += num(theirs.get(name))
        t["maclar"].append({"ts": r["fixture"]["timestamp"], "rakip": r["teams"][op]["name"], "ev": home,
                            "skor": f"{gf}-{ga}", "sonuc": "G" if gf > ga else "B" if gf == ga else "M",
                            "istatistik": bool(mine)})
        for tp in r.get("players") or []:
            if tp["team"]["id"] != tid:
                continue
            for p in tp["players"]:
                s = p["statistics"][0]; mn = s["games"]["minutes"] or 0
                if not mn:
                    continue
                o = t["oyuncular"].setdefault(str(p["player"]["id"]), {"ad": p["player"]["name"], "poz": s["games"]["position"], "mac": 0, "dk": 0, "gol": 0, "ast": 0, "sut": 0, "isabet": 0, "kp": 0, "puan": 0.0, "puan_n": 0})
                o["mac"] += 1; o["dk"] += mn
                o["gol"] += s["goals"]["total"] or 0; o["ast"] += s["goals"]["assists"] or 0
                o["sut"] += s["shots"]["total"] or 0; o["isabet"] += s["shots"]["on"] or 0
                o["kp"] += s["passes"]["key"] or 0
                if s["games"]["rating"]:
                    o["puan"] += num(s["games"]["rating"]); o["puan_n"] += 1
    t["maclar"].sort(key=lambda m: -m["ts"])
    t["oyuncular"] = list(t["oyuncular"].values())
    return t


def run_job(key_, home, away, league, n):
    j = jobs[key_]
    try:
        found = {home: [], away: []}
        today = dt.date.today(); notes = []
        for i in range(1, 71):
            d = today - dt.timedelta(days=i)
            j.update(mesaj=f"Geçmiş günler taranıyor: {d.strftime('%d.%m')}", adim=i, toplam=70)
            if oldest_ok["d"] and d < oldest_ok["d"] and not os.path.exists(os.path.join(DATA, f"gun_{d.isoformat()}.json")):
                notes.append(f"{d.isoformat()} ve öncesi alınamadı (ücretsiz paket eski günleri vermiyor)"); break
            try:
                lst, _ = day_list(d)
            except ApiError as e:
                if "request limit" not in str(e) and "hakkı" not in str(e):
                    oldest_ok["d"] = d + dt.timedelta(days=1)
                notes.append(f"{d.isoformat()} ve öncesi alınamadı ({e})"); break
            for f in lst:
                if f["st"] not in DONE:  # rakip ve turnuva fark etmez: takımın son maçları
                    continue
                for tm in (home, away):
                    if tm in (f["h"], f["a"]) and len(found[tm]) < n and f["id"] not in [x["id"] for x in found[tm]]:
                        found[tm].append(f)
            if all(len(v) >= n for v in found.values()):
                break
        ids = sorted({f["id"] for v in found.values() for f in v})
        det = {}
        for k2, fid in enumerate(ids, 1):
            j.update(mesaj=f"Maç detayları çekiliyor: {k2}/{len(ids)}", adim=k2, toplam=len(ids))
            r, _ = fixture(fid)
            if r:
                det[fid] = r
        out = {}
        for side, tm in (("ev", home), ("dep", away)):
            out[side] = aggregate(tm, [det[f["id"]] for f in found[tm] if f["id"] in det])
        j.update(durum="hazir", veri={"takimlar": out, "notlar": notes, "kalan": remaining["v"]})
    except Exception as e:
        j.update(durum="hata", mesaj=str(e))


def analiz(qs):
    try:
        home, away, league = int(qs["home"][0]), int(qs["away"][0]), int(qs["league"][0])
    except (KeyError, ValueError):
        return 400, {"hata": "home, away, league gerekli"}
    n = 5
    key_ = f"{home}-{away}-{league}-{dt.date.today()}"
    with jlock:
        j = jobs.get(key_)
        if not j or j["durum"] == "hata":
            j = jobs[key_] = {"durum": "calisiyor", "mesaj": "Başlıyor", "adim": 0, "toplam": 1}
            threading.Thread(target=run_job, args=(key_, home, away, league, n), daemon=True).start()
    return 200, j


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        print("  ", self.command, self.path.split("?")[0], fmt % a if "%" in fmt else "")

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        if remaining["v"] is not None:
            self.send_header("X-Kalan", str(remaining["v"]))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/yerel/analiz":
            code, obj = analiz(urllib.parse.parse_qs(u.query))
            return self.send(code, json.dumps(obj, ensure_ascii=False).encode())
        if u.path.startswith("/api/"):
            path = u.path[5:]
            if path not in ALLOWED:
                return self.send(404, b'{"hata":"bilinmeyen uc nokta"}')
            code, body = fetch(path, u.query)
            return self.send(code, body)
        self.send(404, b'{"hata":"yok"}')


if __name__ == "__main__":
    print(f"Canlı skor çalışıyor: http://{HOST}:{PORT}  (durdurmak için Ctrl+C)", flush=True)
    if not key():
        print("UYARI: API_FOOTBALL_KEY tanımlı değil (.env dosyası ya da ortam değişkeni).", flush=True)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
