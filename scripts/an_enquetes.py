#!/usr/bin/env python3
"""Assemblée nationale : travaux de contrôle qui n'ont pas d'organe propre dans l'open data.

1. Les enquêtes des commissions permanentes dotées des prérogatives d'une commission d'enquête
   (article 5 ter de l'ordonnance n° 58-1100 du 17 novembre 1958). Exemple : la commission des lois
   et les manifestations du 17 octobre 2026. Aucun organe « CNPE » n'est créé : les réunions sont
   celles de la commission permanente, on les retrouve dans son agenda.
2. Les missions « flash » des commissions permanentes (pas d'organe non plus).

Et la vérification de la publication des comptes rendus de réunion : l'agenda open data donne la
référence du compte rendu (compteRenduRef) avant sa mise en ligne, on teste donc l'adresse.
"""
import json
import os
import urllib.error
import re
import unicodedata
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

AN = "https://www.assemblee-nationale.fr"

ENQ_RE = re.compile(r"5\s*ter\b|prérogatives (?:attribuées|dévolues|conférées) aux commissions d.enquête|rapporteurs? d.enquête|travaux d.enquête", re.I)
STRONG = [
    re.compile(r"travaux d.enquête menés sur (.+?)\s*(?:\(article|\(art\.|,\s*de\s*:|$)", re.I),
    re.compile(r"rapporteurs? d.enquête sur (.+?)\s*(?:\.|;|\(|$)", re.I),
    re.compile(r"5 ter de l.ordonnance[^)]*?(?:relative au fonctionnement des assemblées parlementaires)?\)?,?\s*(?:pour une durée[^,]*,\s*)?sur (.+?)\s*(?:\.|;|\(|$)", re.I),
]
FLASH_RE = re.compile(r"mission\s+(?:d.information\s+)?[«\"“]?\s*flash\s*[»\"”]?", re.I)
FLASH_SUBJ = re.compile(r"flash\s*[»\"”]?\s*(?:commune\s+)?(?:sur|relative aux?|relative à|consacrée aux?|consacrée à|portant sur|concernant)\s+(.+)", re.I)
POINT = re.compile(r"^(?:audition|table ronde|nomination|examen|communication|désignation|présentation|réunion|échange|déplacement|questions? diverses|adoption|vote|saisine|demande)", re.I)
STOP = {"les", "des", "sur", "aux", "dans", "pour", "avec", "liés", "liées", "lies", "lie", "leurs", "leur", "une", "relative", "mission", "flash",
        "information", "enquete", "travaux", "menes", "commission", "rapport", "conclusions", "conclusion", "entre", "ainsi", "que", "par", "est"}


def _n(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn").replace("’", "'")


def toks(s):
    return {w for w in re.findall(r"[a-z0-9]{3,}", _n(s))} - STOP


def overlap(a, b):
    return len(a & b) / max(1, min(len(a), len(b)))


def _clean(s):
    s = re.sub(r"&#\d+;", "-", s or "")
    return re.sub(r"\s+", " ", s.replace("\r", " ").replace("\xa0", " ")).strip(" ;,:-–‐•\t")


def _items(r):
    odj = r.get("ODJ") or {}
    it = (odj.get("convocationODJ") or {}).get("item") or (odj.get("resumeODJ") or {}).get("item") or []
    it = [it] if isinstance(it, str) else [x for x in it if isinstance(x, str)]
    out = []
    for x in it:
        x = re.sub(r"&#8208;|&#8209;", "-", x)
        # un même élément peut contenir plusieurs points de l'ordre du jour
        out += [p for p in re.split(r"\r\n?|\n|;\s*(?=[-–‐]?\s*[A-ZÉÀ])|\s[–‐]\s*(?=[A-ZÉÀ][a-zé])|(?<=\))\s*[–‐-]+\s*(?=[A-ZÉ])", x) if p.strip(" -–‐;")]
    return out


def _merge_lists(items):
    """« Audition de : » suivi des personnes auditionnées sur les lignes suivantes."""
    out, inlist = [], False
    for x in items:
        c = re.sub(r"\s+", " ", x.replace("\xa0", " ")).strip(" ;,-–‐•\t")
        if out and (inlist or out[-1].endswith(":")) and not POINT.match(c):
            out[-1] = out[-1] + (" " if out[-1].endswith(":") else " ; ") + c
            inlist = True
            continue
        inlist = False
        out.append(c)
    return [_clean(o) for o in out]


def _short(t):
    if re.match(r"demande d.attribution", t, re.I):
        return "Demande des prérogatives d'une commission d'enquête (article 5 ter de l'ordonnance de 1958)"
    t = re.sub(r"^sous réserve [^,]*,\s*", "", t, flags=re.I)
    t = re.sub(r"(rapporteur(?:e|s|es)? d.enquête) sur .*$", r"\1", t, flags=re.I)
    t = re.sub(r"(du rapport)(?:,? de la commission,? exerçant les prérogatives d.une commission d.enquête,?| présenté en conclusion des travaux d.enquête)? sur [^(]+", r"\1 ", t, flags=re.I)
    t = re.sub(r",?\s*dans le cadre (?:de l.enquête|des travaux d.enquête)(?: menés)? sur (?:(?!,| de M\.| de Mme| de MM\.| \(art).)+,?\s*", " ", t, flags=re.I)
    t = re.sub(r",?\s*dans le cadre des travaux d.enquête menés sur .+?\(article 5 ter[^)]*\)\)?", "", t, flags=re.I)
    t = re.sub(r"\s*\(art(?:icle|\.)\s*5 ter[^)]*\)\)?", "", t, flags=re.I)
    t = re.sub(r"\s*,\s*de\s*:\s*", " de ", t)
    t = re.sub(r"\s+:\s*$|\s+(avec|de)\s*$", "", t)
    t = re.sub(r"\s*[-–‐]\s*(?=M\.|Mme|MM\.|Maître)", ", ", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ,;:")
    return t[:1].upper() + t[1:] if t else t


def _people(s):
    s = re.sub(r"\b(?:MM\.|Mmes|M\.|Mme)\s*", "", s)
    out = []
    for x in re.split(r",\s*|\s+et\s+", s):
        x = x.strip(" .;:()")
        if 3 <= len(x) <= 60 and re.match(r"[A-ZÉÈ]", x) and len(x.split()) <= 5 and not re.search(r"rapporteu|commission|mission", x, re.I):
            out.append(x)
    return out


def _flash_people(t):
    m = re.search(r"\((?:rapporteur(?:e|s|es)?\s*:\s*)?((?:MM?\.|Mmes?\.?)[^()]{3,200}?)(?:,\s*rapporteu[^)]*)?\)", t)
    if m and (re.search(r"rapporteu", m.group(0), re.I) or re.search(r"\bet\b", m.group(1))):
        return _people(m.group(1))
    m = re.search(r"(?:communication|rapport) de ((?:MM?\.|Mmes?\.?)\s.{3,200}?),\s*rapporteu", t, re.I)
    if m:
        return _people(m.group(1))
    return []


def scan(reunion_files, load, organes, ctl_ids, since):
    """Retourne ({id: mission}, {uid réunion: id}) pour les enquêtes 5 ter et les missions flash."""
    enq = {}     # (organe, n°) -> {"subj": str, "tk": set, "raw": Counter}
    flash = {}   # n° -> {...}
    reus = []
    for f in reunion_files:
        raw = open(f, encoding="utf-8").read()
        if not (ENQ_RE.search(raw) or FLASH_RE.search(raw)):
            continue
        r = load(f)["reunion"]
        start = r.get("timeStampDebut") or ""
        oref = r.get("organeReuniRef")
        if start[:10] < since or not oref or oref in ctl_ids or r.get("@xsi:type") == "seance_type":
            continue
        etat = (r.get("cycleDeVie") or {}).get("etat")
        if etat == "Supprimé":
            continue
        reus.append((start, oref, r, etat, _merge_lists(_items(r))))
    reus.sort(key=lambda x: x[0])
    # 1. sujets d'enquête (formulations explicites)
    for start, oref, r, etat, items in reus:
        for it in items:
            if not ENQ_RE.search(it):
                continue
            for rx in STRONG:
                m = rx.search(it)
                if m:
                    subj = _clean(m.group(1))
                    subj = re.sub(r"\s*\(.*$", "", subj).strip(" ,.;")
                    tk = toks(subj)
                    if len(tk) < 2:
                        continue
                    key = next((k for k, v in enq.items() if k[0] == oref and overlap(v["tk"], tk) >= 0.6), None)
                    if not key:
                        key = (oref, len(enq))
                        enq[key] = {"subj": subj, "tk": tk, "tk0": set(tk), "forms": {}, "deb": start[:10]}
                    v = enq[key]
                    v["forms"][subj] = v["forms"].get(subj, 0) + 1
                    v["tk"] |= tk
                    break
    out, reu_map = {}, {}

    def base(id_, ty, tl, title, par, deb):
        return {"id": id_, "ch": "AN", "ty": ty, "tl": tl, "t": title, "par": par, "deb": deb, "fin": None,
                "pres": [], "rap": [], "nm": 0, "ev": [], "rp": []}

    for key, v in enq.items():
        oref = key[0]
        subj = max(v["forms"], key=lambda s: (v["forms"][s], -len(s)))
        subj = re.sub(r"^(?:les )?év[eé]nements", "les évènements", subj)
        # identifiant stable (suivis, alertes) : organe et sujet de la première réunion
        id_ = "AN-ENQ-" + format(zlib.crc32((oref + "|" + " ".join(sorted(v["tk0"]))[:200]).encode()), "08x")
        o = organes.get(oref) or {}
        out[id_] = base(id_, "CNPE", "Enquête d'une commission permanente",
                        "Enquête sur " + subj, o.get("libelle"), v["deb"])
        out[id_]["org"] = oref
        v["id"] = id_
    # 2. missions flash
    for start, oref, r, etat, items in reus:
        for it in items:
            if not FLASH_RE.search(it):
                continue
            m = FLASH_SUBJ.search(it)
            if not m:
                continue
            subj = re.split(r"\s*-(?=[A-ZÉ])|\s*\(|,\s*en conclusion|,\s*rapporteu|\s+présentée? par|\s+[-–]\s+|;|\.\s*$", m.group(1))[0]
            subj = _clean(subj).rstrip(".")
            tk = toks(subj)
            if len(tk) < 2:
                continue
            k = next((k for k, v in flash.items() if overlap(v["tk"], tk) >= 0.7), None)
            if not k:
                k = len(flash)
                flash[k] = {"forms": {}, "tk": tk, "tk0": set(tk), "orgs": [], "deb": start[:10], "rap": [], "fin": None}
            v = flash[k]
            v["forms"][subj] = v["forms"].get(subj, 0) + 1
            v["tk"] |= tk
            if oref not in v["orgs"]:
                v["orgs"].append(oref)
            v["rap"] += [p for p in _flash_people(it) if p not in v["rap"]]
            if re.search(r"conclusion|communication|examen du rapport|présentation du rapport|adoption du rapport|autorisation de publication", it, re.I) and etat != "Annulé":
                v["fin"] = max(v["fin"] or "", start[:10])
    for k, v in flash.items():
        subj = max(v["forms"], key=lambda s: (v["forms"][s], len(s)))
        id_ = "AN-FL-" + format(zlib.crc32(" ".join(sorted(v["tk0"]))[:200].encode()), "08x")
        par = ", ".join(filter(None, ((organes.get(o) or {}).get("libelle") for o in v["orgs"])))
        mo = base(id_, "FLASH", "Mission flash" + (" commune" if len(v["orgs"]) > 1 else ""), "Mission flash sur " + subj, par, v["deb"])
        mo["rap"] = [{"n": p} for p in v["rap"]][:6]
        mo["fin"] = v["fin"]
        mo["orgs"] = v["orgs"]
        v["id"] = id_
        out[id_] = mo
    # 3. réunions
    for start, oref, r, etat, items in reus:
        hits = {}
        for it in items:
            mid = None
            if ENQ_RE.search(it) or (FLASH_RE.search(it) is None and any(k[0] == oref for k in enq) and re.search(r"5 ter", it)):
                tk = toks(it)
                cands = [(overlap(v["tk"], tk), v["id"]) for k, v in enq.items() if k[0] == oref]
                cands.sort(reverse=True)
                if cands and (cands[0][0] >= 0.5 or len(cands) == 1):
                    mid = cands[0][1]
            elif FLASH_RE.search(it):
                tk = toks(it)
                best = max(((overlap(v["tk"], tk), v["id"]) for v in flash.values() if oref in v["orgs"]), default=None)
                if best and best[0] >= 0.6:
                    mid = best[1]
            if mid:
                hits.setdefault(mid, []).append(_short(it))
                mo = out[mid]
                if mo["ty"] == "CNPE":
                    for p in _flash_people(it):
                        if p not in [x["n"] for x in mo["rap"]]:
                            mo["rap"].append({"n": p})
                    if re.search(r"examen[^.]{0,60}du rapport|adoption du rapport", it, re.I) and etat != "Annulé" and start[:10] < date.today().isoformat():
                        mo["fin"] = max(mo["fin"] or "", start[:10])
        for mid, L in hits.items():
            t = " · ".join(dict.fromkeys(x for x in L if x))[:700] or "Réunion"
            e = {"d": start[:16], "k": "audition" if re.search(r"audition|table ronde|entendre", t, re.I) else "reunion", "t": t}
            if etat == "Annulé":
                e["x"] = 1
            if r.get("compteRenduRef"):
                e["crref"] = r["compteRenduRef"]
            if r.get("captationVideo") == "true":
                e["v"] = 1
            if r.get("ouverturePresse") == "false":
                e["hc"] = 1
            e["uid"] = r.get("uid")
            out[mid]["ev"].append(e)
            reu_map.setdefault(r.get("uid"), mid)
    return {k: v for k, v in out.items() if v["ev"]}, reu_map


# ------------------------------------------------------------------ comptes rendus publiés
def _head(url):
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(url, method=method, headers={"User-Agent": "Legitrack (veille open data)"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.status == 200
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            if e.code == 405 and method == "HEAD":
                continue
            return None
        except Exception:
            return None
    return None


def cr_url(ref):
    return f"{AN}/dyn/opendata/{ref}.html"


def cr_publies(events, cache_path, today=None, max_checks=1500):
    """events : liste de (date de la réunion AAAA-MM-JJ, compteRenduRef). Retourne l'ensemble des références publiées.
    Le cache garde les comptes rendus trouvés (définitif) et la date du dernier essai pour les autres."""
    today = today or date.today()
    ts = today.isoformat()
    try:
        cache = json.load(open(cache_path, encoding="utf-8"))
    except Exception:
        cache = {}
    if os.environ.get("CR_CHECK", "1") == "0":
        return {ref for d, ref in events if cache.get(ref) == 1 or d < (today - timedelta(days=30)).isoformat()}, 0
    todo = []
    for d, ref in sorted(set(events), reverse=True):
        c = cache.get(ref)
        if c == 1 or d > ts:
            continue
        recent = d >= (today - timedelta(days=120)).isoformat()
        if c and not recent and c >= (today - timedelta(days=7)).isoformat():
            continue
        todo.append((d, ref))
    checked = todo[:max_checks]
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda x: _head(cr_url(x[1])), checked))
    for (d, ref), ok in zip(checked, res):
        if ok:
            cache[ref] = 1
        elif ok is False:
            cache[ref] = ts
    try:
        os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
        json.dump(cache, open(cache_path, "w", encoding="utf-8"))
    except OSError:
        pass
    pending = {ref for d, ref in todo[max_checks:]}
    # non vérifiés faute de temps : on suppose publiés ceux de plus d'un mois
    return {ref for d, ref in events if cache.get(ref) == 1 or (ref in pending and d < (today - timedelta(days=30)).isoformat())}, len(checked)


def rapporteurs_cr(ref, cache_path):
    """Rapporteurs nommés, lus dans le compte rendu de la réunion de nomination."""
    try:
        cache = json.load(open(cache_path, encoding="utf-8"))
    except Exception:
        cache = {}
    k = "rap:" + ref
    if k in cache:
        return cache[k]
    try:
        with urllib.request.urlopen(urllib.request.Request(cr_url(ref), headers={"User-Agent": "Legitrack (veille open data)"}), timeout=30) as r:
            h = r.read().decode("utf-8", "replace")
    except Exception:
        return []
    import html as H
    t = re.sub(r"\s+", " ", H.unescape(re.sub(r"<[^>]+>", " ", h)))
    names = []
    for m in re.finditer(r"(?:M\.|Mme)\s+([A-ZÉÈ][\w'’ -]{2,50}?),?\s*(?:ayant obtenu[^.]{0,120}?,\s*)?est nommée? rapporteure?", t):
        if m.group(1).strip() not in names:
            names.append(m.group(1).strip())
    cache[k] = names
    cache.pop(ref, None) if not names else None
    try:
        json.dump(cache, open(cache_path, "w", encoding="utf-8"))
    except OSError:
        pass
    return names
