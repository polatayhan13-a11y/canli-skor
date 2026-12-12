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
           "players/topassists": 12 * 3600, "status": 300, "standings": 6 * 3600,
           # takım ve oyuncu sayfaları (geçmiş sezon verisi değişmez, uzun saklanır)
           "teams": 7 * 86400, "players/profiles": 7 * 86400, "players/squads": 86400,
           "leagues": 7 * 86400, "teams/statistics": 7 * 86400, "players": 7 * 86400,
           "injuries": 3 * 3600}

CTX = ssl.create_default_context(cafile="/etc/ssl/cert.pem") if os.path.exists("/etc/ssl/cert.pem") else ssl.create_default_context()
cache, lock = {}, threading.Lock()
remaining = {"v": None}
limit = {"until": 0.0}
relay = {"url": "", "t": 0.0}  # Render'da: evdeki Mac'in güncel tünel adresi
MAC_MSG = "Veri bilgisayarı (evdeki Mac) şu an kapalı ya da internete bağlı değil. Açılınca veriler birkaç dakika içinde geri gelir."  # günlük hak bitince yarın 00:00 UTC'ye (03:00 TR) kadar veri servisine hiç gitme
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
    if "suspended" in txt.lower():
        limit["askida"] = time.time() + 600  # 10 dk boyunca ana servisi boşuna sorma
        return "askida"
    if "request limit" in txt or "requests" in (e if isinstance(e, dict) else {}):
        limit["until"] = next_utc_midnight()
        remaining["v"] = "0"
    return txt


def env(name):
    if os.environ.get(name):
        return os.environ[name].strip()
    for fn in (".env", ".aracı"):  # .aracı: Mac aracısının ayarları (TextEdit ile açılmasın diye ayrı dosya)
        try:
            with open(os.path.join(HERE, fn), encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith(name + "="):
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
        except FileNotFoundError:
            pass
    return ""


def key():
    return env("API_FOOTBALL_KEY")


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
    relaying = bool(env("RELAY_SECRET") and os.environ.get("PORT"))
    if not k and not relaying:
        return 503, json.dumps({"hata": "API anahtarı yok. Yerelde .env dosyasına, internette (Render) Environment bölümüne API_FOOTBALL_KEY ekle."}).encode()
    if time.time() < limit["until"]:
        return 429, json.dumps({"hata": LIMIT_MSG}, ensure_ascii=False).encode()
    if time.time() < limit.get("askida", 0):
        return 503, json.dumps({"hata": ASKIDA_MSG}, ensure_ascii=False).encode()
    with tlock:
        wait = MIN_GAP - (time.time() - last_call["t"])
        if wait > 0:
            time.sleep(wait)
        last_call["t"] = time.time()
    if relaying:
        # İnternetteki sunucu (Render): API-Football'a kendisi gitmez, evdeki Mac'e sorar (paylaşımlı IP askıya aldırıyordu)
        r_url = relay["url"] if time.time() - relay["t"] < 600 else ""
        if not r_url:
            return 503, json.dumps({"hata": MAC_MSG}, ensure_ascii=False).encode()
        url = r_url + "/relay/" + url[len(BASE):]
        req = urllib.request.Request(url, headers={"X-Relay-Secret": env("RELAY_SECRET"), "User-Agent": "canli-skor/1.0"})
    else:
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
        if "/relay/" in url:
            try:
                return e.code, e.read()
            except Exception:
                pass
            return 503, json.dumps({"hata": MAC_MSG}, ensure_ascii=False).encode()
        return e.code, json.dumps({"hata": f"Veri servisi {e.code} döndü: {e.reason}"}).encode()
    except Exception as e:
        if "/relay/" in url:
            return 503, json.dumps({"hata": MAC_MSG}, ensure_ascii=False).encode()
        return 502, json.dumps({"hata": f"Veri servisine ulaşılamadı: {e}"}).encode()


ASKIDA_MSG = "Ana veri servisi hesabı şu an kapalı (askıya alındı). Destek ekibinden cevap bekleniyor."


def fetch(path, query):
    qs = urllib.parse.parse_qs(query)
    if path == "fixtures" and "id" in qs and qs["id"][0].isdigit() and int(qs["id"][0]) >= FD_OFF:
        return fd_detail(int(qs["id"][0]) - FD_OFF)
    if path == "predictions" and "fixture" in qs and qs["fixture"][0].isdigit() and int(qs["fixture"][0]) >= FD_OFF:
        return 200, json.dumps({"hata": "Yedek kaynakta bu maç için tahmin verisi yok. Ana servis açılınca Oranlar ve Tahmin geri gelecek."}, ensure_ascii=False).encode()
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
    # Hata: önce yedek kaynak (büyük ligler, canlı skor), yoksa son sağlam veri
    if path == "fixtures" and "date" in qs and env("FOOTBALL_DATA_KEY"):
        c2, b2 = fd_day(qs["date"][0])
        if c2 == 200:
            return c2, b2
    old = hit[1] if hit else load_stale(url)
    if old:
        return 200, old
    if err == "askida" or time.time() < limit.get("askida", 0):
        return 503, json.dumps({"hata": ASKIDA_MSG}, ensure_ascii=False).encode()
    if time.time() < limit["until"]:
        return 429, json.dumps({"hata": LIMIT_MSG}, ensure_ascii=False).encode()
    return code, body


# ---------- Yedek kaynak: football-data.org (ücretsiz: 12 büyük turnuva, dakikada 10 istek) ----------
FD = "https://api.football-data.org/v4/"
FD_OFF = 900_000_000  # yedek maç/takım numaraları ana servisinkilerle karışmasın
FD_LIG = {"PL": 39, "PD": 140, "SA": 135, "BL1": 78, "FL1": 61, "CL": 2, "EC": 4, "WC": 1,
          "DED": 88, "PPL": 94, "ELC": 40, "BSA": 71}
FD_ST = {"SCHEDULED": "NS", "TIMED": "NS", "IN_PLAY": "LIVE", "PAUSED": "HT", "FINISHED": "FT",
         "POSTPONED": "PST", "SUSPENDED": "SUSP", "CANCELLED": "CANC", "AWARDED": "AWD"}
fd_last = {"t": 0.0}


def fd_get(path, ttl):
    url = FD + path
    now = time.time()
    with lock:
        hit = cache.get(url)
        if hit and now - hit[0] < ttl:
            return hit[1]
    with tlock:
        wait = 6.5 - (time.time() - fd_last["t"])
        if wait > 0:
            time.sleep(wait)
        fd_last["t"] = time.time()
    req = urllib.request.Request(url, headers={"X-Auth-Token": env("FOOTBALL_DATA_KEY"), "User-Agent": "canli-skor/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=25, context=CTX) as r:
            d = json.loads(r.read())
    except Exception as e:
        if hit:
            return hit[1]
        raise ApiError(f"Yedek kaynağa ulaşılamadı: {e}")
    with lock:
        cache[url] = (now, d)
    return d


def fd_conv(m):
    import datetime as _dt
    c, a = m.get("competition") or {}, m.get("area") or {}
    t = _dt.datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00"))
    sc = m.get("score") or {}
    ft, ht = sc.get("fullTime") or {}, sc.get("halfTime") or {}
    st = FD_ST.get(m.get("status"), "NS")
    if st == "FT" and sc.get("duration") == "PENALTY_SHOOTOUT":
        st = "PEN"
    elif st == "FT" and sc.get("duration") == "EXTRA_TIME":
        st = "AET"
    team = lambda x: {"id": FD_OFF + (x.get("id") or 0), "name": x.get("shortName") or x.get("name") or "?", "logo": x.get("crest") or ""}
    played = st not in ("NS", "PST", "CANC")
    rnd = f"Hafta {m['matchday']}" if m.get("matchday") else (m.get("stage") or "").replace("_", " ").title()
    return {
        "fixture": {"id": FD_OFF + m["id"], "date": t.isoformat(), "timestamp": int(t.timestamp()),
                    "status": {"short": st, "long": m.get("status"), "elapsed": m.get("minute")},
                    "venue": {"name": m.get("venue")}, "referee": ", ".join(r.get("name", "") for r in (m.get("referees") or [])[:1]) or None},
        "league": {"id": FD_LIG.get(c.get("code"), FD_OFF + (c.get("id") or 0)), "name": c.get("name") or "",
                   "country": a.get("name") or "", "logo": c.get("emblem") or "", "flag": a.get("flag") or "", "round": rnd},
        "teams": {"home": team(m.get("homeTeam") or {}), "away": team(m.get("awayTeam") or {})},
        "goals": {"home": ft.get("home") if played else None, "away": ft.get("away") if played else None},
        "score": {"halftime": {"home": ht.get("home"), "away": ht.get("away")}},
        "events": [], "statistics": [], "lineups": [], "players": [], "yedek": True}


def fd_day(day):
    import datetime as _dt
    try:
        d = _dt.date.fromisoformat(day)
    except ValueError:
        return 400, b'{"hata":"tarih"}'
    today = _dt.date.today().isoformat()
    ttl = 12 * 3600 if day < today else 3600 if day > today else 120
    try:
        r = fd_get(f"matches?dateFrom={(d - _dt.timedelta(days=1)).isoformat()}&dateTo={(d + _dt.timedelta(days=1)).isoformat()}", ttl)
    except ApiError as e:
        return 502, json.dumps({"hata": str(e)}, ensure_ascii=False).encode()
    if r.get("errorCode") or r.get("message") and not r.get("matches"):
        return 502, json.dumps({"hata": "Yedek kaynak: " + str(r.get("message"))}, ensure_ascii=False).encode()
    out = []
    for m in r.get("matches") or []:
        f = fd_conv(m)
        local = _dt.datetime.fromtimestamp(f["fixture"]["timestamp"], _dt.timezone(_dt.timedelta(hours=3))).date().isoformat()
        if local == day:
            out.append(f)
    return 200, json.dumps({"response": out, "errors": [], "yedek": True}, ensure_ascii=False).encode()


def fd_detail(mid):
    if not env("FOOTBALL_DATA_KEY"):
        return 503, json.dumps({"hata": ASKIDA_MSG}, ensure_ascii=False).encode()
    try:
        m = fd_get(f"matches/{mid}", 60)
    except ApiError as e:
        return 502, json.dumps({"hata": str(e)}, ensure_ascii=False).encode()
    if not m.get("id"):
        return 502, json.dumps({"hata": "Yedek kaynak: " + str(m.get("message") or "maç bulunamadı")}, ensure_ascii=False).encode()
    return 200, json.dumps({"response": [fd_conv(m)], "errors": [], "yedek": True}, ensure_ascii=False).encode()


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


# ---------- Muhtemel 11, sakatlar ve takım kimliği (evdeki Mac'te çalışır, diskte birikir) ----------
GECEN = 2024  # ücretsiz paketin verdiği en son tamamlanan sezon
KSTAT = {"poss": "Ball Possession", "pas": "Total passes", "pasy": "Passes %", "sh": "Total Shots",
         "sot": "Shots on Goal", "ic": "Shots insidebox", "cor": "Corner Kicks", "foul": "Fouls",
         "yel": "Yellow Cards", "red": "Red Cards", "xg": "expected_goals"}


def sezon_list(tid):
    def make():
        out = []
        for x in api_json(f"fixtures?team={tid}&season={GECEN}"):
            out.append({"id": x["fixture"]["id"], "ts": x["fixture"]["timestamp"], "lg": x["league"]["id"],
                        "st": x["fixture"]["status"]["short"]})
        return out
    return disk(f"sezon{GECEN}_{tid}.json", make, lambda _: True)[0]


def yakin_maclar(tid, n):
    """Bu sezondan diskte biriken günlerdeki son maçlar (her gün dünün listesi saklanıyor)."""
    out, today = [], dt.date.today().isoformat()
    files = sorted((f for f in os.listdir(DATA) if f.startswith("gun_") and f[4:14] < today), reverse=True)
    for fn in files:
        try:
            with open(os.path.join(DATA, fn), encoding="utf-8") as fh:
                lst = json.load(fh)
        except Exception:
            continue
        for f in sorted(lst, key=lambda f: -f["ts"]):
            if f["st"] in DONE and tid in (f["h"], f["a"]) and f["id"] not in [x["id"] for x in out]:
                out.append(f)
        if len(out) >= n:
            break
    return out[:n]


def kadro(tid):
    try:
        r = api_json(f"players/squads?team={tid}")
        return {p["id"]: p for p in (r[0]["players"] if r else [])}
    except ApiError:
        return None


def takim_kimligi(tid, j, etiket):
    maclar = []  # (fixture, bu_sezon_mi)
    for f in yakin_maclar(tid, 3):
        j.update(mesaj=f"{etiket}: bu sezonki maçlar okunuyor")
        try:
            r, _ = fixture(f["id"])
        except ApiError:
            j["eksik"] = True; continue
        if r:
            maclar.append((r, True))
    if len(maclar) < 3:
        j.update(mesaj=f"{etiket}: geçen sezonun maçları aranıyor")
        try:
            sl = [f for f in sezon_list(tid) if f["st"] in DONE]
        except ApiError:
            sl = []; j["eksik"] = True
        if sl:
            from collections import Counter
            ana_lig = Counter(f["lg"] for f in sl).most_common(1)[0][0]
            for f in sorted((f for f in sl if f["lg"] == ana_lig), key=lambda f: -f["ts"])[:5 - len(maclar)]:
                j.update(mesaj=f"{etiket}: geçen sezondan maç detayı")
                try:
                    r, _ = fixture(f["id"])
                except ApiError:
                    j["eksik"] = True; continue
                if r:
                    maclar.append((r, False))
    t = {"mac": 0, "bu_sezon": 0, "dizilis": {}, "oyuncu": {}, "son11": None, "hoca": None, "stil": {}, "stil_n": 0, "rakip_pasy": 0.0, "maclar": []}
    for r, yeni in maclar:
        w = 2 if yeni else 1
        t["mac"] += 1; t["bu_sezon"] += 1 if yeni else 0
        me = "home" if r["teams"]["home"]["id"] == tid else "away"
        op = "away" if me == "home" else "home"
        t["maclar"].append({"ts": r["fixture"]["timestamp"], "rakip": r["teams"][op]["name"], "skor": f'{r["goals"][me]}-{r["goals"][op]}', "bu_sezon": yeni})
        lu = next((x for x in (r.get("lineups") or []) if x["team"]["id"] == tid), None)
        if lu and lu.get("startXI"):
            fm = lu.get("formation") or "?"
            t["dizilis"][fm] = t["dizilis"].get(fm, 0) + w
            if not t["hoca"] and lu.get("coach"):
                t["hoca"] = lu["coach"].get("name")
            for x in lu["startXI"]:
                p = x["player"]
                o = t["oyuncu"].setdefault(str(p["id"]), {"id": p["id"], "ad": p["name"], "no": p["number"], "poz": p["pos"], "n": 0, "grid": {}})
                o["n"] += w
                if p.get("grid"):
                    o["grid"][fm + "|" + p["grid"]] = o["grid"].get(fm + "|" + p["grid"], 0) + w
            if t["son11"] is None:
                t["son11"] = {"formation": fm, "xi": [{"id": x["player"]["id"], "grid": x["player"].get("grid"), "pos": x["player"]["pos"]} for x in lu["startXI"]]}
        st = {s["team"]["id"]: {x["type"]: x["value"] for x in s["statistics"]} for s in (r.get("statistics") or [])}
        mine = st.get(tid)
        theirs = next((v for k2, v in st.items() if k2 != tid), None)
        if mine:
            t["stil_n"] += 1
            for k, name in KSTAT.items():
                t["stil"][k] = t["stil"].get(k, 0.0) + num(mine.get(name))
            t["rakip_pasy"] += num((theirs or {}).get("Passes %"))
    if t["stil_n"]:
        t["stil"] = {k: round(v / t["stil_n"], 2) for k, v in t["stil"].items()}
        t["stil"]["rakip_pasy"] = round(t["rakip_pasy"] / t["stil_n"], 1)
    del t["rakip_pasy"]
    t["maclar"].sort(key=lambda m: -m["ts"])
    return t


SAKAT_TR = {"Missing Fixture": "Oynamayacak", "Questionable": "Şüpheli"}


def muhtemel_11(t, squad, out_ids):
    """En çok kullanılan dizilişte, her mevkiye en sık oynayan uygun oyuncuyu koy."""
    if not t["dizilis"] or not t["oyuncu"]:
        return None
    fm = max(t["dizilis"], key=t["dizilis"].get)
    oy = t["oyuncu"]
    uygun = lambda pid: pid not in out_ids and (squad is None or pid in squad)
    # şablon: bu dizilişin grid yerleri (en sık görülenler)
    slots = {}
    for o in oy.values():
        for g, c in o["grid"].items():
            f2, grid = g.split("|")
            if f2 == fm:
                slots.setdefault(grid, []).append((c, o))
    rows = sorted(slots, key=lambda g: tuple(int(x) for x in g.split(":")))
    if len(rows) > 11:
        rows = sorted(rows, key=lambda g: -sum(c for c, _ in slots[g]))[:11]
        rows.sort(key=lambda g: tuple(int(x) for x in g.split(":")))
    kullanilan, xi, degisen = set(), [], []
    for g in rows:
        aday = sorted(slots[g], key=lambda co: -co[0])
        ilk = aday[0][1]
        sec = next((o for c, o in aday if uygun(o["id"]) and o["id"] not in kullanilan), None)
        if not sec:  # aynı mevkiden en çok oynayan başka uygun oyuncu
            pos = ilk["poz"]
            sec = next((o for o in sorted(oy.values(), key=lambda o: -o["n"]) if o["poz"] == pos and uygun(o["id"]) and o["id"] not in kullanilan), None)
        if not sec and squad:
            POSMAP = {"G": "Goalkeeper", "D": "Defender", "M": "Midfielder", "F": "Attacker"}
            sp = next((p for p in squad.values() if p.get("position") == POSMAP.get(ilk["poz"]) and p["id"] not in out_ids and p["id"] not in kullanilan), None)
            if sp:
                sec = {"id": sp["id"], "ad": sp["name"], "no": sp.get("number"), "poz": ilk["poz"], "n": 0}
        if not sec:
            continue
        if sec["id"] != ilk["id"]:
            degisen.append({"cikan": ilk["ad"], "giren": sec["ad"], "neden": "sakat/cezalı" if ilk["id"] in out_ids else "artık kadroda değil" if squad is not None and ilk["id"] not in squad else "değişiklik"})
        kullanilan.add(sec["id"])
        guven = min(99, round(100 * sec["n"] / max(1, max(o["n"] for o in oy.values()))))
        xi.append({"id": sec["id"], "ad": sec["ad"], "no": (squad or {}).get(sec["id"], {}).get("number") or sec.get("no"), "grid": g, "guven": guven})
    return {"formation": fm, "xi": xi, "degisen": degisen}


def run_kimlik(key_, home, away, fid):
    j = jobs[key_]
    try:
        j.update(mesaj="Sakat ve cezalı oyuncular alınıyor")
        sakat = []
        try:
            for x in api_json(f"injuries?fixture={fid}"):
                sakat.append({"id": x["player"]["id"], "ad": x["player"]["name"], "foto": x["player"].get("photo"), "takim": x["team"]["id"],
                              "durum": SAKAT_TR.get(x["player"].get("type"), x["player"].get("type") or ""), "neden": x["player"].get("reason") or ""})
        except ApiError as e:
            j["not_sakat"] = str(e); j["eksik"] = True
        out = {}
        for side, tm in (("ev", home), ("dep", away)):
            et = "Ev sahibi" if side == "ev" else "Deplasman"
            t = takim_kimligi(tm, j, et)
            j.update(mesaj=f"{et}: güncel kadro")
            sq = kadro(tm)
            disari = {s["id"] for s in sakat if s["takim"] == tm and s["durum"] == "Oynamayacak"}
            t["muhtemel"] = muhtemel_11(t, sq, disari)
            t["sakat"] = [s for s in sakat if s["takim"] == tm]
            del t["oyuncu"]
            out[side] = t
        veri = {"takimlar": out, "kalan": remaining["v"], "zaman": time.time()}
        eski = son_kimlik(fid)
        if j.get("eksik") and eski:
            veri = eski  # hak bitti ya da veri gelmedi: son eksiksiz sonucu göster
        elif sum(t["mac"] for t in out.values()) == 0:
            raise ApiError(LIMIT_MSG if time.time() < limit["until"] else "Bu maç için geçmiş veri bulunamadı.")
        else:
            with open(os.path.join(DATA, f"kimlik_{fid}_{dt.date.today()}.json"), "w", encoding="utf-8") as fh:
                json.dump(veri, fh, ensure_ascii=False)
        j.update(durum="hazir", veri=veri)
    except Exception as e:
        j.update(durum="hata", mesaj=str(e))


def son_kimlik(fid):
    """Bu maç için diskteki en yeni hesap (gün fark etmez)."""
    fs = sorted(f for f in os.listdir(DATA) if f.startswith(f"kimlik_{fid}_"))
    if not fs:
        return None
    try:
        with open(os.path.join(DATA, fs[-1]), encoding="utf-8") as fh:
            v = json.load(fh)
        v["tarih"] = fs[-1].rsplit("_", 1)[1][:10]
        return v
    except Exception:
        return None


def kimlik(qs):
    try:
        home, away, fid = int(qs["home"][0]), int(qs["away"][0]), int(qs["fixture"][0])
    except (KeyError, ValueError):
        return 400, {"hata": "home, away, fixture gerekli"}
    if fid >= FD_OFF:
        return 200, {"durum": "hata", "mesaj": "Yedek kaynaktaki maçlar için bu analiz yapılamıyor."}
    key_ = f"kimlik-{fid}-{dt.date.today()}"
    fp = os.path.join(DATA, f"kimlik_{fid}_{dt.date.today()}.json")
    with jlock:
        j = jobs.get(key_)
        if not j or j["durum"] == "hata":
            v = son_kimlik(fid)
            if v and (os.path.exists(fp) or not qs.get("basla") or time.time() < limit["until"]):
                j = jobs[key_] = {"durum": "hazir", "veri": v}
        if not j or j["durum"] == "hata":
            if not qs.get("basla"):
                return 200, j or {"durum": "yok"}
            j = jobs[key_] = {"durum": "calisiyor", "mesaj": "Başlıyor"}
            threading.Thread(target=run_kimlik, args=(key_, home, away, fid), daemon=True).start()
    return 200, j


ONCELIK = [203, 204, 206, 2, 3, 848, 39, 140, 135, 78, 61, 88, 94]  # Türkiye, Avrupa kupaları, büyük ligler


def kalan_hak():
    try:
        code, body = call(BASE + "status")  # bu istek günlük haktan düşmez
        r = json.loads(body).get("response") or {}
        q = r.get("requests") or {}
        return int(q.get("limit_day", 0)) - int(q.get("current", 0))
    except Exception:
        return 0


def gece_hazirla():
    """Saat 03:00'te hak sıfırlanır; artan haklarla bugünün büyük maçlarını önceden hesapla."""
    bugun = dt.date.today().isoformat()
    code, body = fetch("fixtures", f"date={bugun}&timezone=Europe%2FIstanbul")
    if code != 200:
        return
    fx = [f for f in (json.loads(body).get("response") or []) if f["league"]["id"] in ONCELIK and f["fixture"]["status"]["short"] == "NS"]
    fx.sort(key=lambda f: (ONCELIK.index(f["league"]["id"]), f["fixture"]["timestamp"]))
    for f in fx:
        now = time.localtime()
        if not (now.tm_hour == 1 or (now.tm_hour == 2 and now.tm_min < 55)):
            break
        fid = f["fixture"]["id"]
        if son_kimlik(fid) and os.path.exists(os.path.join(DATA, f"kimlik_{fid}_{bugun}.json")):
            continue
        if kalan_hak() < 16:
            break
        key_ = f"kimlik-{fid}-{dt.date.today()}"
        jobs[key_] = {"durum": "calisiyor", "mesaj": "Gece hazırlanıyor"}
        run_kimlik(key_, f["teams"]["home"]["id"], f["teams"]["away"]["id"], fid)
        print("   gece hazırlandı:", f["teams"]["home"]["name"], "-", f["teams"]["away"]["name"], jobs[key_]["durum"], flush=True)


def gunluk_kayit():
    """Mac: her gün dünün maç listesini diske yazar; böylece bu sezonun geçmişi zamanla birikir (günde 1 istek)."""
    while True:
        try:
            d = dt.date.today() - dt.timedelta(days=1)
            if not os.path.exists(os.path.join(DATA, f"gun_{d.isoformat()}.json")) and time.time() >= limit["until"]:
                day_list(d)
                print("   dünün maç listesi kaydedildi:", d, flush=True)
        except Exception as e:
            print("   günlük kayıt olmadı:", e, flush=True)
        try:
            h = time.localtime()
            if h.tm_hour == 1 or (h.tm_hour == 2 and h.tm_min < 50):
                gece_hazirla()
        except Exception as e:
            print("   gece hazırlığı olmadı:", e, flush=True)
        time.sleep(600)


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

    def secret_ok(self, given):
        import hmac
        want = env("RELAY_SECRET")
        return bool(want) and hmac.compare_digest(want.encode(), (given or "").encode())

    def notlar(self, yerel_dosya=False):
        """Araştırılıp yazılan maç öncesi notlar (veri hakkı harcamaz). Render önce Mac'teki güncel dosyayı ister."""
        if not yerel_dosya and env("RELAY_SECRET") and os.environ.get("PORT"):
            r_url = relay["url"] if time.time() - relay["t"] < 600 else ""
            if r_url:
                try:
                    req = urllib.request.Request(r_url + "/relay-yerel/notlar", headers={"X-Relay-Secret": env("RELAY_SECRET"), "User-Agent": "canli-skor/1.0"})
                    with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
                        body = r.read()
                    if b'"maclar"' in body:
                        return self.send(200, body)
                except Exception:
                    pass
        try:
            with open(os.path.join(HERE, "notlar.json"), "rb") as f:
                return self.send(200, f.read())
        except OSError:
            return self.send(200, b'{"maclar":[]}')

    def yerel(self, u):
        qs = urllib.parse.parse_qs(u.query)
        code, obj = (kimlik if u.path.endswith("kimlik") else analiz)(qs)
        return self.send(code, json.dumps(obj, ensure_ascii=False).encode())

    def yerel_ilet(self, u):
        r_url = relay["url"] if time.time() - relay["t"] < 600 else ""
        if not r_url:
            return self.send(200, json.dumps({"durum": "hata", "mesaj": MAC_MSG}, ensure_ascii=False).encode())
        req = urllib.request.Request(r_url + "/relay-yerel/" + u.path.rsplit("/", 1)[1] + ("?" + u.query if u.query else ""),
                                     headers={"X-Relay-Secret": env("RELAY_SECRET"), "User-Agent": "canli-skor/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=25, context=CTX) as r:
                return self.send(200, r.read())
        except Exception:
            return self.send(200, json.dumps({"durum": "hata", "mesaj": MAC_MSG}, ensure_ascii=False).encode())

    def relay_out(self, u):
        """Evdeki Mac: Render'ın isteğini kendi internetinden API-Football'a iletir."""
        if os.environ.get("PORT") or not self.secret_ok(self.headers.get("X-Relay-Secret")):
            return self.send(403, b'{"hata":"izin yok"}')
        path = u.path[len("/relay/"):]
        if path not in ALLOWED:
            return self.send(404, b'{"hata":"bilinmeyen uc nokta"}')
        url = BASE + path + ("?" + u.query if u.query else "")
        code, body = call(url)
        if code == 200 and not body_errors(body):
            save_stale(url, body)  # Mac diski kalıcı: hak bitince son hali buradan verilir
        else:
            old = load_stale(url)
            if old:
                code, body = 200, old
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if remaining["v"] is not None:
            self.send_header("x-ratelimit-requests-remaining", str(remaining["v"]))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        """Render: Mac her birkaç dakikada bir güncel tünel adresini bildirir."""
        import re
        if urllib.parse.urlsplit(self.path).path != "/relay-kayit":
            return self.send(404, b'{"hata":"yok"}')
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 2000)
            d = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self.send(400, b'{"hata":"bozuk"}')
        if not self.secret_ok(d.get("secret")):
            return self.send(403, b'{"hata":"izin yok"}')
        url = str(d.get("url") or "")
        if not re.fullmatch(r"https://[a-z0-9-]+\.trycloudflare\.com", url):
            return self.send(400, b'{"hata":"adres"}')
        if url != relay["url"]:
            limit["askida"] = 0  # yeni yol: ana servisi tekrar dene
        relay.update(url=url, t=time.time())
        return self.send(200, b'{"tamam":true}')

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if u.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/yerel/notlar":
            return self.notlar()
        if u.path in ("/yerel/analiz", "/yerel/kimlik"):
            if env("RELAY_SECRET") and os.environ.get("PORT"):
                return self.yerel_ilet(u)  # Render: hesaplamayı diski kalıcı olan evdeki Mac yapar
            return self.yerel(u)
        if u.path == "/relay-yerel/notlar":
            if os.environ.get("PORT") or not self.secret_ok(self.headers.get("X-Relay-Secret")):
                return self.send(403, b'{"hata":"izin yok"}')
            return self.notlar(yerel_dosya=True)
        if u.path in ("/relay-yerel/analiz", "/relay-yerel/kimlik"):
            if os.environ.get("PORT") or not self.secret_ok(self.headers.get("X-Relay-Secret")):
                return self.send(403, b'{"hata":"izin yok"}')
            return self.yerel(u)
        if u.path.startswith("/relay/"):
            return self.relay_out(u)
        if u.path.startswith("/api/"):
            path = u.path[5:]
            if path not in ALLOWED:
                return self.send(404, b'{"hata":"bilinmeyen uc nokta"}')
            code, body = fetch(path, u.query)
            return self.send(code, body)
        self.send(404, b'{"hata":"yok"}')


def kayit_dongusu():
    """Evdeki Mac: cloudflared günlüğünden tünel adresini okuyup Render'a bildirir."""
    import re
    log, hedef = env("TUNNEL_LOG"), env("RENDER_URL").rstrip("/")
    son = ""
    while True:
        try:
            with open(log, encoding="utf-8", errors="ignore") as f:
                m = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", f.read())
            if m:
                req = urllib.request.Request(hedef + "/relay-kayit", method="POST",
                                             data=json.dumps({"url": m[-1], "secret": env("RELAY_SECRET")}).encode(),
                                             headers={"Content-Type": "application/json", "User-Agent": "canli-skor-mac/1.0"})
                with urllib.request.urlopen(req, timeout=60, context=CTX) as r:
                    r.read()
                if m[-1] != son:
                    print("Render'a bildirildi:", m[-1], flush=True)
                    son = m[-1]
        except Exception as e:
            print("Render'a bildirilemedi (tekrar denenecek):", e, flush=True)
        time.sleep(120 if son else 10)  # adres bulunana kadar sık dene


if __name__ == "__main__":
    if not os.environ.get("PORT") and env("RENDER_URL") and env("TUNNEL_LOG"):
        threading.Thread(target=kayit_dongusu, daemon=True).start()
    if not os.environ.get("PORT"):
        threading.Thread(target=gunluk_kayit, daemon=True).start()
    print(f"Canlı skor çalışıyor: http://{HOST}:{PORT}  (durdurmak için Ctrl+C)", flush=True)
    if not key():
        print("UYARI: API_FOOTBALL_KEY tanımlı değil (.env dosyası ya da ortam değişkeni).", flush=True)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
