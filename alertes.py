"""Alertes e-mail : Leboncoin, SeLoger, PAP, Jinka, Logic-Immo… bloquent les robots, mais envoient
leurs nouvelles annonces par e-mail. On lit une boîte mail dédiée (IMAP) et on en tire les annonces.

Réglages (secrets GitHub, jamais dans le code) :
  IMAP_USER      adresse de la boîte dédiée (ex. une adresse Gmail créée pour l'occasion)
  IMAP_PASSWORD  mot de passe d'application de cette boîte (pas le mot de passe principal)
  IMAP_HOST      facultatif, imap.gmail.com par défaut
Sans ces réglages, cette source est simplement ignorée.

Le lecteur est générique : dans chaque e-mail d'alerte, il repère les liens vers des annonces et lit le
texte autour (loyer, surface, pièces, ville). Il sera affiné sur les premiers vrais e-mails reçus.
"""
import email
import email.header
import hashlib
import html as H
import imaplib
import os
import re
from datetime import datetime, timedelta

SITES = {  # domaine de l'expéditeur ou du lien -> nom affiché
    "leboncoin": "Leboncoin", "seloger": "SeLoger", "pap.fr": "PAP", "jinka": "Jinka", "logic-immo": "Logic-Immo",
    "bienici": "Bien'ici", "figaro": "Figaro Immo", "lesiteimmo": "LeSiteImmo", "paruvendu": "ParuVendu", "avendrealouer": "AVendreALouer",
}
LIEN_ANNONCE = re.compile(r"leboncoin\.fr/(?:ad|locations|vi)/|seloger\.com/annonces|pap\.fr/annonces?/|jinka\.fr/|logic-immo\.com/(?:detail|location)|"
                          r"bienici\.com/annonce|figaro\.fr/annonces|click\.|clic\.|links?\.|trk\.|track", re.I)
PRIX = r"(\d[\d\s  .]{2,6})\s*(?:€|euros?)"


def _txt(s):
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</(p|div|td|tr|li|h\d)>", "\n", s, flags=re.I)
    return re.sub(r"[ \t ]+", " ", H.unescape(re.sub(r"<[^>]+>", " ", s)))


def _num(s):
    try:
        return float(re.sub(r"[\s  .]", "", s).replace(",", "."))
    except ValueError:
        return None


def _site(sender, url):
    for k, v in SITES.items():
        if k in (sender or "").lower() or k in (url or "").lower():
            return v
    return "Alerte e-mail"


def annonces_du_mail(sender, subject, body_html):
    """Découpe l'e-mail en blocs « une annonce » autour de chaque lien d'annonce."""
    out, seen = [], set()
    # Chaque annonce = le morceau d'e-mail entre son premier lien et le premier lien d'une AUTRE annonce
    anchors = [(m.start(), H.unescape(m.group(1))) for m in re.finditer(r'<a\s[^>]*href="([^"]+)"', body_html, re.I)]
    anchors = [(pos, u) for pos, u in anchors if LIEN_ANNONCE.search(u) and not re.search(
        r"unsubscribe|desinscri|d%C3%A9sinscri|preferences|alerte|mes-recherches|mon-compte|account|aide|help|privacy|cgu", u, re.I)]
    blocs = []
    for pos, u in anchors:
        if blocs and blocs[-1][1] == u:
            continue
        blocs.append((pos, u))
    for k, (pos, url) in enumerate(blocs):
        fin = blocs[k + 1][0] if k + 1 < len(blocs) else min(len(body_html), pos + 6000)
        ctx = _txt(body_html[pos:fin])[:1800]
        loyer = next((v for m in re.finditer(PRIX, ctx) if (v := _num(m.group(1))) and 300 <= v <= 8000), None)
        surf = next((v for m in re.finditer(r"(\d{2,3}(?:[.,]\d+)?)\s*m(?:²|2)", ctx) if (v := _num(m.group(1))) and 9 <= v <= 400), None)
        p = re.search(r"\b(\d)\s*pi[èe]ces?|\b[TF](\d)\b|\b(studio)\b", ctx, re.I)
        pieces = (1 if p.group(3) else int(p.group(1) or p.group(2))) if p else None
        ch = re.search(r"\b(\d)\s*chambres?", ctx, re.I)
        cp = re.search(r"\b(75\d{3}|9[1-5]\d{3}|7[78]\d{3})\b", ctx)
        if not cp:
            m = re.search(r"paris\s*(\d{1,2})\s*(?:e|è|ème|eme|er)?\b", ctx, re.I)
            cp = f"750{int(m.group(1)):02d}" if m and 1 <= int(m.group(1)) <= 20 else None
        else:
            cp = cp.group(1)
        if not (loyer or surf):
            continue
        sig = f"{loyer}|{surf}|{pieces}|{cp}"
        if sig in seen:  # même annonce, plusieurs liens (photo + titre)
            continue
        seen.add(sig)
        site = _site(sender, url)
        out.append({
            "id": "mail:" + hashlib.sha1(f"{site}|{sig}".encode()).hexdigest()[:16],
            "source": f"{site} (alerte)", "url": url, "titre": re.sub(r"\s+", " ", ctx.strip())[:140],
            "loyer": loyer, "surface": surf, "pieces": pieces, "chambres": int(ch.group(1)) if ch else None,
            "cp": cp, "loc": None, "photos": [], "description": re.sub(r"\s+", " ", ctx)[-600:], "texte": ctx,
        })
    return out


def lire_alertes(jours=3, log=print):
    user, pwd = os.environ.get("IMAP_USER"), os.environ.get("IMAP_PASSWORD")
    if not (user and pwd):
        log("Alertes e-mail : pas de boîte configurée (secrets IMAP_USER / IMAP_PASSWORD), ignoré")
        return []
    host = os.environ.get("IMAP_HOST", "imap.gmail.com")
    res = []
    with imaplib.IMAP4_SSL(host) as M:
        M.login(user, pwd)
        M.select("INBOX", readonly=True)
        since = (datetime.now() - timedelta(days=jours)).strftime("%d-%b-%Y")
        _, ids = M.search(None, f'(SINCE "{since}")')
        for mid in ids[0].split():
            _, data = M.fetch(mid, "(RFC822)")
            msg = email.message_from_bytes(data[0][1])
            sender = str(email.header.make_header(email.header.decode_header(msg.get("From", ""))))
            subject = str(email.header.make_header(email.header.decode_header(msg.get("Subject", ""))))
            body = ""
            for part in msg.walk():
                if part.get_content_type() == "text/html":
                    body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "ignore")
                    break
            if not body:
                continue
            got = annonces_du_mail(sender, subject, body)
            log(f"   {sender[:40]:40} « {subject[:40]} » -> {len(got)} annonce(s)")
            res += got
    return res
