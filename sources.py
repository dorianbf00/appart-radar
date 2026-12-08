"""Sources d'annonces en plus de Bien'ici : Orpi (tout le réseau), puis tous les sites lisibles
de data/agences.json (agences indépendantes, in'li, CDC Habitat…) via un lecteur de fiches générique.

Lecteur générique : on ouvre la page « nos locations » du site, on repère les liens vers les fiches,
et on lit chaque NOUVELLE fiche (loyer, surface, pièces, chambres, étage, texte, photos, position).
Les fiches déjà lues sont gardées dans data/fiches.json : on ne les relit pas à chaque passage.
"""
import concurrent.futures as cf
import html as H
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
CACHE = ROOT / "data" / "fiches.json"
MAX_FICHES_PAR_SITE = 30
NOMBRES = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6}


def get(url, timeout=20, limit=2_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "fr-FR,fr;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.geturl(), r.read(limit).decode("utf-8", "ignore")


def num(s):
    s = re.sub(r"[\s\u00a0\u202f]", "", s)
    m = re.fullmatch(r"([\d.,]*?)[.,](\d{1,2})", s)  # « 83.00 », « 2 730,50 » : décimales
    if m:
        s = re.sub(r"[.,]", "", m.group(1)) + "." + m.group(2)
    else:  # « 1.500 », « 1,500 » : séparateurs de milliers
        s = re.sub(r"[.,]", "", s)
    try:
        return float(s)
    except ValueError:
        return None


# --- Orpi : une recherche couvre toutes les agences du réseau -------------------------------
def orpi(arrondissements):
    p = [("realEstateTypes[0]", "appartement"), ("transaction", "rent"), ("sort", "date-down")]
    for i, z in enumerate(arrondissements):
        slug = f"paris-{int(z['cp'][-2:])}"
        p += [(f"locations[{i}][value]", slug), (f"locations[{i}][label]", slug)]
    _, h = get("https://www.orpi.com/recherche?" + urllib.parse.urlencode(p))
    i = h.find('"items":[')
    if i < 0:
        return []
    items, _ = json.JSONDecoder().raw_decode(h[i + 8:])
    out = []
    for it in items:
        tags = " ".join(it.get("tags") or [])
        ch = re.search(r"(\d+)\s*chambre", tags)
        et = re.search(r"Etage\s*:\s*(\w+)", tags, re.I)
        etage = None
        if et:
            etage = "rdc" if re.match(r"(0|rdc|rez)", et.group(1), re.I) else (int(et.group(1)) if et.group(1).isdigit() else None)
        cp = re.search(r"750\d\d", it.get("slug", ""))
        out.append({
            "id": f"orpi:{it['id']}", "source": f"Orpi {(it.get('agency') or {}).get('name', '')}".strip(),
            "url": f"https://www.orpi.com/annonce-location-{it['slug']}/",
            "titre": (it.get("longAd") or "").split(".")[0][:120], "loyer": it.get("price"), "surface": it.get("surface"),
            "pieces": max(it.get("nbRooms") or 0, int(ch.group(1)) + 1 if ch else 0) or None,
            "chambres": int(ch.group(1)) if ch else None, "etage": etage,
            "meuble": True if "Meublé" in tags and "Non meublé" not in tags else (False if "Non meublé" in tags else None),
            "cp": cp.group(0) if cp else None, "loc": (it.get("latitude"), it.get("longitude")) if it.get("latitude") else None,
            "photos": (it.get("images") or [])[:6], "description": (it.get("longAd") or "")[:3000],
            "texte": f"{it.get('longAd') or ''} {tags}",
        })
    return out


# --- Lecteur générique de fiches -------------------------------------------------------------
DETAIL = re.compile(r"(annonce|bien|propriete|property|detail|fiche|location-|/louer/|/location/|/rent/|ref|offre|logement|appartement)", re.I)
NOT_DETAIL = re.compile(r"(mettre|confier|gestion-locative|estim|vendre|achat|acheter|contact|agence|equipe|blog|actualit|mentions|cookies|"
                        r"recrut|honoraires|faq|login|compte|favoris|alerte|\.pdf|\.jpg|\.png|\.css|\.js\b|mailto:|tel:|javascript:|#|page=|/page/|tri=|sort=|lang=)", re.I)



def foncia(arrondissements):
    """Foncia (administrateur de biens, beaucoup de locations à Paris) : le site appelle une recherche publique."""
    out, page = [], 1
    slugs = [f"paris-{z['cp']}" for z in arrondissements]
    while True:
        body = {"type": "location", "filters": {"localities": {"slugs": slugs}, "typesBien": ["appartement"]}, "size": 100, "page": page}
        req = urllib.request.Request("https://fnc-api.prod.fonciatech.net/annonces/annonces/search", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA,
                                              "Origin": "https://fr.foncia.com", "Referer": "https://fr.foncia.com/"})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.load(r)
        fresh = [it for it in d.get("annonces") or [] if f"foncia:{it.get('reference')}" not in {a["id"] for a in out}]
        for it in fresh:
            if it.get("status") not in (None, "active"):
                continue
            desc = it.get("description") or ""
            ch = re.search(r"\b(une|un|deux|trois|quatre|\d)\s+(?:belles?\s+|grandes?\s+|vraies?\s+)?chambres?\b", desc, re.I)
            surf = (it.get("surface") or {})
            out.append({
                "id": f"foncia:{it['reference']}", "source": "Foncia", "url": "https://fr.foncia.com" + it["canonicalUrl"],
                "titre": (it.get("titles") or {}).get("main", ""), "loyer": it.get("loyer"),
                "surface": surf.get("habitable") or surf.get("carrez") or surf.get("totale"), "pieces": it.get("nbPiece"),
                "chambres": (NOMBRES.get(ch.group(1).lower()) or int(ch.group(1))) if ch else None,
                "cp": (it.get("localisation") or {}).get("codePostal"), "loc": None,
                "photos": (it.get("mediasCDN") or it.get("medias") or [])[:12], "description": desc[:3000], "texte": desc,
            })
        if len(out) >= d.get("total", 0) or not fresh or page >= 10:
            return out
        page += 1



def liens_fiches(page_url, html):
    base = urllib.parse.urlparse(page_url)
    host = base.netloc.replace("www.", "")
    seen, out = set(), []
    for href in re.findall(r'href="([^"]+)"', html):
        u = urllib.parse.urljoin(page_url, H.unescape(href)).split("#")[0]
        p = urllib.parse.urlparse(u)
        if p.netloc.replace("www.", "") != host or u.rstrip("/") == page_url.rstrip("/"):
            continue
        path = p.path + ("?" + p.query if p.query else "")
        if NOT_DETAIL.search(path) or not DETAIL.search(path) or not re.search(r"\d{3,}", re.sub(r"750\d\d|ville_bien|/\d{1,2}/\d{1,2}/?$", "", path)):
            continue
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out[:MAX_FICHES_PAR_SITE]


def texte(html):
    html = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    html = re.sub(r"<(nav|footer|header)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    return re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", html))).strip()


def meta(html, prop):
    m = re.search(rf'<meta[^>]+(?:property|name)="{prop}"[^>]+content="([^"]*)"', html, re.I) or \
        re.search(rf'<meta[^>]+content="([^"]*)"[^>]+(?:property|name)="{prop}"', html, re.I)
    return H.unescape(m.group(1)) if m else ""


NON_LOGEMENT = re.compile(r"parking|\bbox\b|garage|\bcave\b|boutique|commerce|local[- ]commercial|locaux|bureaux?\b|entrep[oô]t|terrain|"
                         r"fonds de commerce|murs commerciaux", re.I)
PAGE_LISTE = re.compile(r"^(nos annonces|nos biens|nos locations|r[ée]sultats?|liste des|recherche|\d+ (biens|annonces|r[ée]sultats))|"
                        r"cr[ée]ation de compte|connexion|se connecter", re.I)
PRIX = r"(\d[\d\s\u00a0\u202f.]{2,7}(?:,\d+)?)\s*(?:€|euros?)"


def premier(pats, textes, lo, hi):
    for t in textes:
        for pat in pats:
            for m in re.finditer(pat, t or "", re.I):
                v = num(m.group(1))
                if v and lo <= v <= hi:
                    return v
    return None


def lire_fiche(url, html):
    """Extrait ce qu'on peut d'une fiche d'annonce, quel que soit le site. None si ce n'est pas un logement à louer."""
    def clean(x):
        return re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", x or ""))).strip()
    cands = [meta(html, "og:title"), (re.search(r"<title>(.*?)</title>", html, re.S | re.I) or [None, ""])[1],
             (re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I) or [None, ""])[1]]
    cands = [clean(c) for c in cands if clean(c)]
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path).replace("-", " ").replace("_", " ").replace("/", " ")
    if cands and re.search(r"^(nos annonces|nos biens|nos locations|r[ée]sultats?|liste des|\d+ (biens|annonces))", cands[0], re.I):
        return None  # page de liste, pas une fiche
    title = next((c for c in cands if not PAGE_LISTE.search(c)), "")
    if not title:  # titre inutilisable (ex. « Création de compte ») : l'adresse de la page décrit souvent le bien
        slug = re.sub(r"\.html?$|\b\d[\d ]{4,}\b", " ", path.split(" fiches ")[-1]).strip()
        if len(slug) < 15:
            return None
        title = re.sub(r"\s+", " ", slug)[:140]
    desc = meta(html, "og:description") or meta(html, "description")
    if NON_LOGEMENT.search(title) or NON_LOGEMENT.search(path):
        return None
    t = texte(html)
    h1 = t.find(title[:30]) if title else -1
    main = t[h1:] if h1 > 0 else t
    alltxt = f"{title} {desc} {main}"
    if re.search(r"prix de vente|honoraires? (?:à la )?charge (?:de l')?acqu[ée]reur|\bFAI\b|à vendre|en vente", f"{title} {path} {desc}", re.I):
        return None
    if not re.search(r"/\s*mois|par mois|charges comprises|\bCC\b|loyer|à louer|location|louer", f"{title} {path} {desc} {main[:3000]}", re.I):
        return None

    # L'adresse de la page donne souvent le prix (« ...-881-00-euros-cc ») : plus fiable que le reste de la page
    upath = re.sub(r"(\d) 00 euros", r"\1 euros", path)
    loyer = premier([r"(?<![\d.,])(\d{1,2}[\s\u00a0\u202f.]?\d{3}(?:,\d+)?)\s*(?:€|euros?)\s*(?:/\s*mois\s*|par mois\s*)?(?:cc|c\.c\.|charges comprises)",
                     PRIX + r"\s*(?:cc|c\.c\.|charges comprises|/\s*mois|par mois|mensuel|hc)",
                     r"loyer(?: mensuel)?(?: charges comprises| cc)?\s*:?\s*" + PRIX], [title, upath, desc, main[:6000]], 400, 8000) \
        or premier([PRIX], [title, upath, desc, main[:3000]], 400, 8000)
    m = re.search(r"\b(\d{3,4}) euros\b", upath)
    if m and 400 <= int(m.group(1)) <= 8000:
        loyer = float(m.group(1))
    hc = re.search(r"loyer (?:hors charges|hc)\s*:?\s*" + PRIX, alltxt, re.I)
    ch = re.search(r"(?:provisions? (?:sur|de|pour) )?charges\s*(?:mensuelles)?\s*:?\s*(\d[\d\s\u00a0\u202f.]{1,5}(?:,\d+)?)\s*€", alltxt, re.I)
    if hc and ch and not re.search(r"\bcc\b|charges comprises", f"{title} {desc} {main[:1500]}", re.I):
        a, b = num(hc.group(1)), num(ch.group(1))
        if a and b and b < a and loyer and abs(loyer - a) < 1:
            loyer = a + b

    M2 = r"(\d{2,3}(?:[.,]\d{1,2})?)\s*(?:m²|m2|m\s?²|&sup2;|mètres carrés)"
    surface = premier([r"surface(?: habitable| loi carrez| totale)?\s*:?\s*" + M2, M2], [title, path, desc, main[:5000]], 12, 400)
    P = r"\b(\d)\s*pi[èe]ces?\b|\b[TF](\d)\b|\b(studio|studette)\b"
    pieces = None
    for tx in (title, path, desc, main[:5000]):
        m = re.search(P, tx or "", re.I)
        if m:
            pieces = 1 if m.group(3) else int(m.group(1) or m.group(2))
            break
    chambres = re.search(r"\b(\d|une|deux|trois|quatre|cinq)\s+(?:grandes?\s+|belles?\s+)?chambres?\b", alltxt, re.I)
    chambres = (int(chambres.group(1)) if chambres.group(1).isdigit() else NOMBRES.get(chambres.group(1).lower())) if chambres else None
    if chambres and pieces and chambres >= pieces:  # « 2 pièces » + « 2 chambres » = incohérent, on se fie aux pièces
        chambres = pieces - 1 if pieces > 1 else None
    # Code postal : d'abord titre / adresse de la page / résumé. Un code hors Paris (ou une ville de banlieue) => pas Paris.
    cp = None
    head = f"{url} {title} {path} {desc}"
    codes = re.findall(r"\b((?:75|77|78|91|92|93|94|95)\d{3})\b", head)
    if codes:
        cp = codes[0]
    else:
        m = re.search(r"paris\s*[- ]?\s*(\d{1,2})\s*(?:e|è|ème|eme|er|ème arrondissement)?\b(?!\s*(?:pi[èe]ce|m²|m2|chambre))", head, re.I)
        if m and 1 <= int(m.group(1)) <= 20:
            cp = f"750{int(m.group(1)):02d}"
        elif not re.search(r"\bparis\b", head, re.I) and re.search(r"\b(pantin|montreuil|bagnolet|vincennes|saint[- ]mand[ée]|aubervilliers|lilas|pr[ée] saint gervais|boulogne|levallois|ivry|issy|clichy|neuilly|saint[- ]ouen|charenton|courbevoie|puteaux|nanterre)\b", head, re.I):
            cp = None
        else:
            m = re.findall(r"\b750(\d{2})\b", main[:1500])
            if m:
                cp = "750" + max(set(m), key=m.count)
    lat = re.search(r'"?lat(?:itude)?"?\s*[:=]\s*"?(48\.\d{3,})', html)
    lon = re.search(r'"?(?:lng|lon|longitude)"?\s*[:=]\s*"?(2\.\d{3,})', html)
    photos = [meta(html, "og:image")] + re.findall(r'(?:src|data-src|href)="(https?://[^"]+\.(?:jpe?g|webp)(?:\?[^"]*)?)"', html, re.I)
    photos = [p for p in dict.fromkeys(photos) if p and not re.search(r"logo|icon|favicon|avatar|picto|banner|sprite", p, re.I)][:12]
    return {
        "url": url, "titre": title[:140], "loyer": loyer, "surface": surface, "pieces": pieces, "chambres": chambres, "cp": cp,
        "loc": (float(lat.group(1)), float(lon.group(1))) if lat and lon else None, "photos": photos,
        "description": (desc if len(desc) > 80 else main[:3000])[:3000], "texte": alltxt[:6000],
    }



# Grands réseaux : leurs pages de recherche sont lisibles. {cp} = chaque code postal de nos arrondissements.
# « lien » repère les fiches ; on écarte d'avance, d'après l'adresse de la fiche, les autres arrondissements et les studios.
RESEAUX = [
    {"nom": "Century 21", "pages": ["https://www.century21.fr/annonces/location-appartement/cp-{cp}/"],
     "lien": r"/trouver_logement/detail/\d+/"},
    {"nom": "Laforêt", "pages": ["https://www.laforet.com/ville/location-appartement-paris-75000",
                                  "https://www.laforet.com/ville/location-appartement-paris-75000?page=2",
                                  "https://www.laforet.com/ville/location-appartement-paris-75000?page=3"],
     "lien": r"https://www\.laforet\.com/agence-immobiliere/[^\"'/]+/louer/[^\"'/]+/appartement-[^\"'/\\]+"},
    {"nom": "Citya", "pages": ["https://www.citya.com/annonces/location/appartement/paris-75"],
     "lien": r"https://www\.citya\.com/annonces/location/appartement/paris-[^\"'/]+/[A-Z0-9-]+"},
    {"nom": "Guy Hoquet", "pages": ["https://www.guy-hoquet.com/recherche/location?cp={cp}"],
     "lien": r"/agence/[^\"'\\]+/location/appartement-[^\"'\\]+"},
    {"nom": "L'Adresse", "pages": ["https://www.ladresse.com/recherche/location/appartement/paris-{cp}"],
     "lien": r"/annonce/location/appartement/paris-750\d\d/\d+"},
]


def garder_lien(url, cps):
    """D'après l'adresse seule : hors de nos arrondissements ou studio -> inutile d'ouvrir la fiche."""
    u = url.lower()
    m = re.search(r"\b(750\d\d)\b", u) or re.search(r"paris-(\d{1,2})(?:e|er|eme)?(?:-arrondissement)?\b", u)
    if m:
        cp = m.group(1) if len(m.group(1)) == 5 else f"750{int(m.group(1)):02d}"
        if cp not in cps:
            return False
    elif re.search(r"/louer/[^/]+/", u) and "paris" not in u:
        return False  # Laforêt : ville hors Paris
    m = re.search(r"(\d+)-pi[eè]ces?", u)
    return not (m and int(m.group(1)) < 2)


def liens_reseau(src, cps):
    liens = []
    for modele in src["pages"]:
        for page in ([modele.format(cp=cp) for cp in cps] if "{cp}" in modele else [modele]):
            try:
                page_url, html = get(page)
            except Exception:
                continue
            for l in re.findall(src["lien"], html):
                u = urllib.parse.urljoin(page_url, H.unescape(l)).split("#")[0]
                if u not in liens and garder_lien(u, cps):
                    liens.append(u)
            time.sleep(0.3)
    return liens


def lire_site(src, cache):
    """Page « nos locations » d'un site -> fiches (nouvelles lues, anciennes reprises du cache)."""
    if src.get("pages"):
        liens = liens_reseau(src, src["cps"])
    else:
        try:
            page_url, html = get(src["annonces"])
        except Exception as e:
            return src, [], f"page inaccessible ({type(e).__name__})"
        liens = liens_fiches(page_url, html)
    fiches = []
    for u in liens:
        if u in cache:
            if cache[u]:
                fiches.append(cache[u])
            continue
        try:
            _, h = get(u, timeout=15, limit=1_500_000)
            f = lire_fiche(u, h)
        except Exception:
            continue  # on réessaiera au prochain passage
        cache[u] = f
        if f:
            fiches.append(f)
        time.sleep(0.3)
    return src, fiches, f"{len(liens)} liens, {len(fiches)} locations"


def sites_lisibles():
    d = json.loads((ROOT / "data" / "agences.json").read_text(encoding="utf-8"))
    out, seen = [], set()
    for s in d["sources"]:
        if s.get("lecture") == "ok" and s.get("modele") in ("inli", "cdc"):
            out.append({"nom": s["nom"], "annonces": s["annonces"], "type": s["type"]})
    for a in d["agences"]:
        if a["type"] == "independante" and a.get("lecture") in ("ok", "page location sans prix (js ?)") and a.get("annonces") and a["annonces"] not in seen \
                and not re.search(r"foncia|orpi|century21|laforet|guy-hoquet|stephaneplaza|nestenn|era-immobilier|citya|nexity", a["annonces"]):
            seen.add(a["annonces"])
            out.append({"nom": a["nom"], "annonces": a["annonces"], "type": "agence", "agence_loc": (a.get("lat"), a.get("lon"))})
    for s in out:
        seen.add(s["annonces"])
    return out


def collecter_sites(cps=(), log=print):
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    sites = [dict(r, type="reseau", cps=list(cps)) for r in RESEAUX] + sites_lisibles()
    res = []
    with cf.ThreadPoolExecutor(10) as ex:
        for src, fiches, msg in ex.map(lambda s: lire_site(s, cache), sites):
            log(f"   {src['nom'][:40]:40} {msg}")
            for f in fiches:
                f = dict(f)
                f["id"] = "site:" + f["url"]
                f["source"] = src["nom"]
                if not f.get("loc") and src.get("agence_loc") and src["agence_loc"][0]:
                    f["loc_agence"] = src["agence_loc"]
                res.append(f)
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    return res
