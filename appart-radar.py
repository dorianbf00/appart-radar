#!/usr/bin/env python3
"""Appart Radar : récupère les locations qui collent à nos critères et génère la page.

Source : Bien'ici (reprend les annonces de la plupart des agences, interrogeable sans compte).
Les annonces déjà vues sont gardées dans data/annonces.json (date de 1re apparition, disparition).
Sortie : <outdir>/index.html (page-template.html + données) et, si demandé, la liste des nouveautés.

Usage : python3 appart-radar.py --outdir site [--new-out nouveautes.json]
Python 3.9+, aucune dépendance.
"""
import argparse, json, math, re, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
import sources  # noqa: E402
import alertes  # noqa: E402
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
DB = ROOT / "data" / "annonces.json"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
KEEP_GONE_DAYS = 30  # une annonce disparue reste visible (grisée) 30 jours


def km(a, b):
    """Distance à vol d'oiseau entre deux points (lat, lon), en km."""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def fetch_bienici():
    c = CONFIG["criteres"]
    ads, page = [], 1
    while True:
        filters = {
            "size": 100, "from": (page - 1) * 100, "page": page,
            "filterType": "rent", "propertyType": ["flat"],
            "minRooms": c["chambresMin"], "minArea": c["surfaceMin"],
            "sortBy": "publicationDate", "sortOrder": "desc", "onTheMarket": [True],
            "zoneIdsByTypes": {"zoneIds": [z["bienici"] for z in CONFIG["arrondissements"]]},
        }
        if c.get("loyerMax"):  # un peu au-dessus du budget, pour les pépites
            filters["maxPrice"] = round(c["loyerMax"] * (1 + CONFIG.get("pepites", {}).get("depassementLoyer", 0)))
        url = "https://www.bienici.com/realEstateAds.json?" + urllib.parse.urlencode({"filters": json.dumps(filters)})
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.load(r)
        ads += d.get("realEstateAds", [])
        if len(ads) >= d.get("total", 0) or not d.get("realEstateAds") or page >= 20:
            return ads
        page += 1
        time.sleep(1)


RDC_RE = re.compile(r"\b(rez[- ]de[- ]chauss[ée]e|r\.?d\.?c\.?)\b", re.I)
SURELEVE_RE = re.compile(r"sur[ée]lev[ée]", re.I)


def niveau(ad):
    """'rdc', 'rdc-sureleve', un numéro d'étage, ou None si inconnu."""
    if ad.get("floor") is not None:
        return "rdc" if ad["floor"] == 0 else ad["floor"]
    txt = f"{ad.get('title') or ''} {ad.get('description') or ''}"
    m = RDC_RE.search(txt)
    if m:
        around = txt[max(0, m.start() - 40): m.end() + 40]
        return "rdc-sureleve" if SURELEVE_RE.search(around) else "rdc"
    m = re.search(r"\b(\d{1,2})\s*(?:e|ème|eme|er|ère)\s+(?:et dernier\s+)?étage", txt, re.I)
    return int(m.group(1)) if m else None


MOIS = r"(?:janvier|f[ée]vrier|mars|avril|mai|juin|juillet|ao[uû]t|septembre|octobre|novembre|d[ée]cembre)"
EXCLUSIONS = [  # (raison, motif) : coloc et baux à durée limitée
    # Une chambre dans une coloc (pas « colocation acceptée / non acceptée », qui concerne tout l'appart)
    ("colocation", r"chambres? (?:meubl[ée]e |priv[ée]e |disponible |libre )?(?:à louer |à pourvoir )?(?:dans|en) (?:une |la |notre )?coloc"
                   r"|chambres? (?:à|a) louer|loyer par (?:personne|colocataire|chambre)|par colocataire|\bcoloc(?:ation)? de \d"
                   r"|cherch(?:e|ons) (?:un|une|des) colocataires?|nouveau colocataire|nouvelle colocataire"),
    ("bail mobilité", r"bail (?:de |dit )?mobilit[ée]"),
    ("bail étudiant", r"bail (?:[ée]tudiant|de 9 mois|9 mois)"),
    ("courte durée", r"réserver pour (?:un|deux|trois|\d+) mois|courte dur[ée]e|location saisonni[èe]re|\bsaisonni[èe]re?\b|moyenne dur[ée]e"),
    ("durée limitée", r"(?:pour|durée(?: de)?|bail(?: de)?|location(?: de)?|maximum|max\.?|séjour(?: de)?|p[ée]riode(?: de)?)\s+"
                      r"(?:\d|1[0-1]|un|deux|trois|quatre|cinq|six|sept|huit|neuf|dix|onze)\s+mois\b"),
    ("durée limitée", rf"\b(?:de|du|d[ée]but)\s+{MOIS}(?:\s+\d{{4}})?\s*(?:à|au|a|-|–|jusqu'(?:à|au|en))\s*(?:fin\s+)?{MOIS}"),
    ("durée limitée", rf"\bdu\s+\d{{1,2}}(?:er)?(?:\s+{MOIS}|/\d{{1,2}})(?:\s+\d{{4}}|/\d{{2,4}})?\s*(?:au|jusqu'au|-|–)\s*\d{{1,2}}(?:er)?(?:\s+{MOIS}|/\d{{1,2}})"),
    ("durée limitée", rf"\bjusqu'(?:à|au|en)\s+(?:fin\s+)?{MOIS}(?:\s+\d{{4}})?\b(?!.{{0,40}}(?:dossier|candidature|visite))"),
    ("durée limitée", r"\bdur[ée]e (?:d[ée]termin[ée]e|limit[ée]e)|bail d[ée]rogatoire|non renouvelable"),
]
EXCLUSIONS = [(r, re.compile(m, re.I)) for r, m in EXCLUSIONS]


def exclusion(ad):
    """Raison d'écarter l'annonce (coloc, bail court…), ou None."""
    txt = f"{ad.get('title') or ''} {ad.get('description') or ''}"
    for raison, rx in EXCLUSIONS:
        for m in rx.finditer(txt):
            if re.match(r"\s*[:|?]", txt[m.end():]) or re.search(r"(?:guide|conseils?|article|faq|tout savoir)\W*$", txt[max(0, m.start() - 40):m.start()], re.I):
                continue  # titre d'un article du site (« Bail étudiant : bien choisir »), pas l'annonce
            return raison, txt[max(0, m.start() - 30): m.end() + 30].replace("\n", " ")
    return None


def normalize(ad):
    pos = (ad.get("blurInfo") or {}).get("position") or {}
    loc = (pos.get("lat"), pos.get("lon")) if pos else None
    near = None
    if loc and loc[0]:
        near = min(({"nom": q["nom"], "km": round(km(loc, (q["lat"], q["lon"])), 2)} for q in CONFIG["quartiers"]),
                   key=lambda x: x["km"])
    photos = [p.get("url") or p.get("url_photo") for p in ad.get("photos") or []][:12]
    surf = ad.get("surfaceArea")
    return {
        "id": "bienici:" + ad["id"],
        "source": "Bien'ici",
        "url": f"https://www.bienici.com/annonce/{ad['id']}",
        "titre": (ad.get("title") or "").strip(),
        "loyer": ad.get("price"),
        "charges": ad.get("charges"),
        "surface": surf,
        "pieces": ad.get("roomsQuantity"),
        "chambres": ad.get("bedroomsQuantity"),
        "etage": niveau(ad),
        "ascenseur": ad.get("hasElevator"),
        "meuble": ad.get("isFurnished"),
        "balcon": ad.get("hasBalcony"),
        "dpe": ad.get("energyClassification"),
        "honoraires": ad.get("agencyRentalFee"),
        "particulier": ad.get("adCreatedByPro") is False,
        "exclu": exclusion(ad),
        "cp": ad.get("postalCode"),
        "secteur": ((ad.get("district") or {}).get("libelle")),
        "proche": near,
        "loc": loc,
        "photos": photos,
        "description": (ad.get("description") or "")[:3000],
        "publie": ad.get("publicationDate"),
    }


def proche_de(loc):
    if not loc or not loc[0]:
        return None
    return min(({"nom": q["nom"], "km": round(km(loc, (q["lat"], q["lon"])), 2)} for q in CONFIG["quartiers"]), key=lambda x: x["km"])


STATIONS = json.loads((ROOT / "data" / "stations.json").read_text(encoding="utf-8")) if (ROOT / "data" / "stations.json").exists() else {}


def station_citee(txt):
    """Station de métro/RER citée dans l'annonce (« M° Michel Bizot », « métro Laumière ») -> (nom, (lat, lon))."""
    import unicodedata
    t = unicodedata.normalize("NFKD", txt.lower())
    t = re.sub(r"[^a-z0-9]+", " ", "".join(c for c in t if not unicodedata.combining(c)))
    best = None
    for m in re.finditer(r"\b(?:m|metro|metros|station|stations|rer|ligne \d+|proche(?: de| du| de la)?|pres(?: de| du)|a deux pas(?: de| du)|quartier(?: de| du)?)\s+(?:ligne \d+ )?", t):
        tail = t[m.end(): m.end() + 40]
        for name, ll in STATIONS.items():
            if tail.startswith(name + " ") or tail == name:
                if not best or len(name) > len(best[0]):
                    best = (name, tuple(ll))
        if best:
            return best
    return None


def completer(a):
    """Annonces Orpi / sites d'agences : étage, exclusions et quartier à partir du texte de la fiche."""
    txt = a.pop("texte", "") or ""
    if a.get("etage") is None:
        a["etage"] = niveau({"title": a.get("titre"), "description": txt})
    a["exclu"] = exclusion({"title": a.get("titre"), "description": txt})
    st = station_citee(f"{a.get('titre') or ''} {txt}")
    if st and (not a.get("loc") or km(a["loc"], st[1]) > 0.7):
        a["loc"] = st[1]  # la position de la page est souvent celle de l'agence : on se fie au métro cité
        a["metro"] = st[0].title()
    a["proche"] = proche_de(a.get("loc"))
    if not a["proche"] and a.get("loc_agence"):  # position inconnue : on prend celle de l'agence
        a["proche"] = proche_de(a["loc_agence"])
        if a["proche"]:
            a["proche"]["approx"] = True
    a.pop("loc_agence", None)
    if a.get("meuble") is None and re.search(r"\bmeubl[ée]e?\b(?! ?: ?non)", txt, re.I) and not re.search(r"non meubl|vide", txt, re.I):
        a["meuble"] = True
    if a.get("loyer") and a.get("surface") and not 12 <= a["loyer"] / a["surface"] <= 90:
        a["surface"] = None  # surface mal lue (ex. 308 m² pour 1 110 €) : on ne s'y fie pas
    a["incomplet"] = not (a.get("loyer") and a.get("surface") and (a.get("chambres") or a.get("pieces")))
    a.setdefault("photos", [])
    return a


def meme_bien(a, b):
    """Même appartement publié sur deux sources (même arrondissement, surface et loyer proches)."""
    if a["cp"] != b["cp"] or not (a.get("surface") and b.get("surface") and a.get("loyer") and b.get("loyer")):
        return False
    return abs(a["surface"] - b["surface"]) <= 1.5 and abs(a["loyer"] - b["loyer"]) <= max(30, 0.03 * a["loyer"])


def keep(a):
    """Nos critères : T3 / 2 chambres, 40 m² mini, pas de rez-de-chaussée, bon secteur."""
    c = CONFIG["criteres"]
    if a["exclu"] or a["etage"] == "rdc":
        return False
    if a.get("chambres") is None and a.get("pieces") is None:
        return False
    if (a["chambres"] or 0) < c["chambresMin"] and (a["pieces"] or 0) < c["chambresMin"] + 1:
        return False
    if a["surface"] is not None and a["surface"] < c["surfaceMin"]:
        return False
    if c.get("loyerMax") and a["loyer"] and a["loyer"] > c["loyerMax"]:
        return False
    if a["loyer"] and a["loyer"] < 400:  # loyer manifestement faux (parking, erreur de saisie)
        return False
    arr = next((z for z in CONFIG["arrondissements"] if z["cp"] == a["cp"]), None)
    if not arr:
        return False
    if arr["entier"]:
        return True
    # Arrondissement « à moitié » : seulement près d'un des quartiers qu'on aime
    if not a["proche"] and a["id"].startswith("mail:"):
        a["secteur_inconnu"] = True  # alerte e-mail sans adresse précise : on la montre, à vérifier
        return True
    return bool(a["proche"] and a["proche"]["km"] <= CONFIG["rayonQuartierKm"])


def pepite(a):
    """Hors critères stricts mais intéressante : renvoie les raisons (affichées dans l'app), sinon None.
    Jamais pour un rez-de-chaussée, une coloc ou un bail court (critères éliminatoires)."""
    c, pp = CONFIG["criteres"], CONFIG.get("pepites")
    if not pp or a["exclu"] or a["etage"] == "rdc" or not a.get("loyer") or a["loyer"] < 400 or not a.get("surface"):
        return None
    if not any(z["cp"] == a["cp"] for z in CONFIG["arrondissements"]):
        return None
    if not a["proche"] or a["proche"]["km"] > pp["rayonKm"]:
        return None
    ecarts, atouts = [], []
    t3 = (a["chambres"] or 0) >= c["chambresMin"] or (a["pieces"] or 0) >= c["chambresMin"] + 1
    if not t3:
        if a["surface"] < pp["t2SurfaceMin"]:
            return None
        ecarts.append(f"T2 de {round(a['surface'])} m² (assez grand pour un bureau ou une 2e chambre ?)")
    if a["surface"] < c["surfaceMin"]:
        return None
    if c.get("loyerMax") and a["loyer"] > c["loyerMax"]:
        if a["loyer"] > c["loyerMax"] * (1 + pp["depassementLoyer"]):
            return None
        ecarts.append(f"{round(a['loyer'] - c['loyerMax'])} € au-dessus du budget")
    arr = next(z for z in CONFIG["arrondissements"] if z["cp"] == a["cp"])
    if not arr["entier"] and a["proche"]["km"] > CONFIG["rayonQuartierKm"]:
        ecarts.append(f"à {round(a['proche']['km'] * 1000 / 50) * 50} m de {a['proche']['nom']}, un peu hors secteur")
    m2 = a["loyer"] / a["surface"]
    if m2 <= pp["prixM2Max"]:
        atouts.append(f"{round(m2)} €/m², bien sous les prix du quartier")
    if a["surface"] >= pp["surfaceGrand"]:
        atouts.append(f"grand : {round(a['surface'])} m²")
    if a["proche"].get("approx"):
        ecarts.append("position exacte inconnue (distance mesurée depuis l'agence)")
    if not ecarts or not atouts:  # il faut un vrai atout pour compenser
        return None
    return {"ecarts": ecarts, "atouts": atouts}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--outdir", default="site")
    p.add_argument("--new-out")
    args = p.parse_args()

    now = datetime.now(timezone.utc).replace(microsecond=0)
    old = {a["id"]: a for a in json.loads(DB.read_text(encoding="utf-8"))} if DB.exists() else {}

    every = list(map(normalize, fetch_bienici()))
    print(f"Bien'ici : {len(every)} annonces")
    try:
        o = [completer(a) for a in sources.orpi(CONFIG["arrondissements"])]
        print(f"Orpi : {len(o)} annonces")
        every += o
    except Exception as e:
        print(f"Orpi : erreur {e!r}")
    try:
        f_ = [completer(a) for a in sources.foncia(CONFIG["arrondissements"])]
        print(f"Foncia : {len(f_)} annonces")
        every += f_
    except Exception as e:
        print(f"Foncia : erreur {e!r}")
    try:
        print("Sites d'agences et bailleurs :")
        s_ = [completer(a) for a in sources.collecter_sites([z["cp"] for z in CONFIG["arrondissements"]])]
        print(f"   -> {len(s_)} fiches de location lues")
        every += s_
    except Exception as e:
        print(f"Sites : erreur {e!r}")
    try:
        print("Alertes e-mail :")
        m_ = [completer(a) for a in alertes.lire_alertes()]
        every += m_
    except Exception as e:
        print(f"Alertes e-mail : erreur {e!r}")
    kept = []
    for a in every:
        if keep(a):
            kept.append(a)
        else:
            pp = pepite(a)
            if pp:
                a["pepite"] = pp
                kept.append(a)
    # Doublons : on garde la 1re source (Bien'ici, puis Orpi, puis sites) et on note les autres
    found = []
    for a in kept:
        twin = next((f for f in found if f["source"] != a["source"] and meme_bien(f, a)), None)
        if twin:
            twin.setdefault("aussi", []).append({"source": a["source"], "url": a["url"]})
        else:
            found.append(a)
    for a in every:  # trace des exclusions dans le journal de la tâche GitHub, pour repérer les erreurs
        if a["exclu"]:
            print(f" - écartée ({a['exclu'][0]}) : « {a['exclu'][1].strip()} » {a['url']}")
    for a in found:
        a.pop("exclu")
    seen_ids, new = set(), []
    for a in found:
        seen_ids.add(a["id"])
        prev = old.get(a["id"])
        a["vu"] = prev["vu"] if prev else now.isoformat()
        if prev and prev.get("loyer") and a["loyer"] and a["loyer"] < prev["loyer"]:
            a["baisse"] = prev["loyer"]
        elif prev and prev.get("baisse"):
            a["baisse"] = prev["baisse"]
        if not prev:
            new.append(a)
        old[a["id"]] = a
    for a in old.values():  # disparues : on les garde un moment, marquées
        if a["id"] not in seen_ids and not a.get("parti"):
            a["parti"] = now.isoformat()
        elif a["id"] in seen_ids:
            a.pop("parti", None)
    cutoff = (now - timedelta(days=KEEP_GONE_DAYS)).isoformat()
    db = sorted((a for a in old.values() if not a.get("parti") or a["parti"] > cutoff),
                key=lambda a: a["vu"], reverse=True)

    DB.parent.mkdir(exist_ok=True)
    DB.write_text(json.dumps(db, ensure_ascii=False, indent=1), encoding="utf-8")

    data = {"genere": now.isoformat(), "criteres": CONFIG["criteres"], "quartiers": CONFIG["quartiers"],
            "arrondissements": CONFIG["arrondissements"], "annonces": db}
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    tpl = (ROOT / "page-template.html").read_text(encoding="utf-8")
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    (out / "index.html").write_text(tpl.replace("/*__DATA__*/null", js), encoding="utf-8")
    if args.new_out:
        Path(args.new_out).write_text(json.dumps(new, ensure_ascii=False), encoding="utf-8")

    actives = sum(1 for a in db if not a.get("parti"))
    print(f"{actives} annonce(s) en ligne, {len(new)} nouvelle(s) -> {out / 'index.html'}")
    for a in new[:20]:
        print(f" + {a['loyer']} € · {a['surface']} m² · {a['cp']} · {a['proche'] and a['proche']['nom']} · {a['url']}")


if __name__ == "__main__":
    main()
