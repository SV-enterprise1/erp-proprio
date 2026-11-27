"""Lojas e fornecedores perto da empresa ou da obra.

Grátis e sem chave: o endereço vira coordenada no Nominatim (OpenStreetMap) e as lojas vêm do Overpass (os pontos
do OpenStreetMap: ferragens, materiais de construção, distribuidores de aço, tintas). Com a chave
GOOGLE_MAPS_API_KEY configurada, a busca usa o Google Places (mais lojas, telefone e nota), e o OpenStreetMap fica
de reserva. O link "ver no mapa" abre o Google Maps no navegador e não precisa de chave.

Regras de uso do OpenStreetMap: no máximo 1 consulta por segundo e um nome de aplicativo no cabeçalho; os
endereços já procurados ficam guardados na memória do servidor."""
import math
import re
import threading
import time
from urllib.parse import quote_plus

import requests
from flask import current_app

AGENTE = "erp-proprio/1.0 (cotacao de materiais)"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS = "https://overpass-api.de/api/interpreter"
GOOGLE = "https://places.googleapis.com/v1/places:searchText"

# o que procurar: (rótulo, filtros do OpenStreetMap, texto para o Google)
TIPOS = {
    "aco": ("Aço e metais", ['["shop"="trade"]', '["shop"="metal"]', '["industrial"="steel"]',
                             '["name"~"[Aa][çc]o|[Ff]erro|[Mm]eta(l|is)|[Ss]ider[úu]rg", i]["shop"]',
                             '["name"~"[Aa][çc]o|[Ff]erro|[Mm]eta(l|is)|[Ss]ider[úu]rg", i]["office"="company"]'],
            "distribuidora de aço e ferro"),
    "ferragens": ("Ferragens e parafusos", ['["shop"="hardware"]', '["shop"="doityourself"]',
                                            '["shop"="fasteners"]', '["name"~"[Pp]arafus|[Ff]errage", i]["shop"]'],
                  "loja de ferragens e parafusos"),
    "construcao": ("Materiais de construção", ['["shop"="building_materials"]', '["shop"="doityourself"]',
                                               '["shop"="trade"]'], "loja de materiais de construção"),
    "tintas": ("Tintas", ['["shop"="paint"]'], "loja de tintas"),
    "ferramentas": ("Ferramentas e solda", ['["shop"="tool_hire"]', '["shop"="tools"]',
                                            '["name"~"[Ss]old|[Ff]erramenta", i]["shop"]'],
                    "loja de ferramentas e solda"),
}
RAIOS = (5, 10, 20, 40)

_cache_endereco = {}
_trava = threading.Lock()
_ultima = [0.0]


class ErroLojas(Exception):
    pass


def _espera_osm():
    """No máximo 1 consulta por segundo aos servidores do OpenStreetMap."""
    with _trava:
        falta = 1.05 - (time.monotonic() - _ultima[0])
        if falta > 0:
            time.sleep(falta)
        _ultima[0] = time.monotonic()


def _get(url, **kw):
    kw.setdefault("timeout", 20)
    kw.setdefault("headers", {})["User-Agent"] = AGENTE
    return requests.get(url, **kw)


def localizar(endereco):
    """Endereço → (lat, lon, endereço como o mapa entendeu). Tenta o endereço inteiro e, se não achar, só o fim
    (bairro, cidade, UF)."""
    endereco = " ".join((endereco or "").split())
    if len(endereco) < 4:
        raise ErroLojas("Informe o endereço (rua, número, cidade e UF).")
    chave = endereco.lower()
    if chave in _cache_endereco:
        return _cache_endereco[chave]
    tentativas = [endereco]
    partes = [p.strip() for p in re.split(r"[,\-–]", endereco) if p.strip()]
    if len(partes) > 2:
        tentativas.append(", ".join(partes[-2:]))
    for texto in tentativas:
        _espera_osm()
        try:
            r = _get(NOMINATIM, params={"q": texto, "format": "jsonv2", "limit": 1, "countrycodes": "br",
                                        "accept-language": "pt-BR"})
            r.raise_for_status()
            achados = r.json()
        except (requests.RequestException, ValueError):
            raise ErroLojas("O mapa (OpenStreetMap) não respondeu agora; tente de novo em instantes.")
        if achados:
            a = achados[0]
            res = (float(a["lat"]), float(a["lon"]), a.get("display_name", texto), texto != endereco)
            _cache_endereco[chave] = res
            return res
    raise ErroLojas(f"Não achei \"{endereco}\" no mapa. Confira a cidade e a UF.")


def distancia_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    f1, f2 = math.radians(lat1), math.radians(lat2)
    df, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(df / 2) ** 2 + math.cos(f1) * math.cos(f2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def link_mapa(nome, endereco="", lat=None, lon=None):
    if lat is not None and lon is not None and not endereco:
        consulta = f"{nome} {lat:.6f},{lon:.6f}"
    else:
        consulta = " ".join(x for x in (nome, endereco) if x)
    return "https://www.google.com/maps/search/?api=1&query=" + quote_plus(consulta)


def link_rota(origem, destino):
    return ("https://www.google.com/maps/dir/?api=1&origin=" + quote_plus(origem)
            + "&destination=" + quote_plus(destino))


def _endereco_osm(t):
    rua = ", ".join(x for x in (t.get("addr:street", ""), t.get("addr:housenumber", "")) if x)
    return ", ".join(x for x in (rua, t.get("addr:suburb", ""), t.get("addr:city", ""), t.get("addr:state", ""))
                     if x)


def _osm(lat, lon, tipo, raio_km):
    filtros = TIPOS[tipo][1]
    raio = int(raio_km * 1000)
    corpo = "".join(f"nwr{f}(around:{raio},{lat:.6f},{lon:.6f});" for f in filtros)
    consulta = f"[out:json][timeout:25];({corpo});out center tags 200;"
    _espera_osm()
    try:
        r = requests.post(OVERPASS, data={"data": consulta}, timeout=35, headers={"User-Agent": AGENTE})
        r.raise_for_status()
        elementos = r.json().get("elements", [])
    except (requests.RequestException, ValueError):
        raise ErroLojas("A busca de lojas do OpenStreetMap não respondeu agora; tente de novo em instantes.")
    lojas, vistos = [], set()
    for el in elementos:
        t = el.get("tags") or {}
        nome = (t.get("name") or t.get("brand") or "").strip()
        la = el.get("lat") or (el.get("center") or {}).get("lat")
        lo = el.get("lon") or (el.get("center") or {}).get("lon")
        if not nome or la is None or lo is None:
            continue
        chave = (nome.lower(), round(la, 3), round(lo, 3))
        if chave in vistos:
            continue
        vistos.add(chave)
        lojas.append({"nome": nome[:120], "endereco": _endereco_osm(t)[:300], "lat": la, "lon": lo,
                      "telefone": (t.get("phone") or t.get("contact:phone") or "")[:30],
                      "site": (t.get("website") or t.get("contact:website") or "")[:200],
                      "cidade": (t.get("addr:city") or "")[:60], "uf": "", "nota": None,
                      "horario": (t.get("opening_hours") or "")[:120], "fonte": "OpenStreetMap"})
    return lojas


def _google(lat, lon, tipo, raio_km, chave):
    campos = ("places.displayName,places.formattedAddress,places.location,places.nationalPhoneNumber,"
              "places.websiteUri,places.rating,places.addressComponents")
    corpo = {"textQuery": TIPOS[tipo][2], "languageCode": "pt-BR", "regionCode": "BR", "pageSize": 20,
             "locationBias": {"circle": {"center": {"latitude": lat, "longitude": lon},
                                         "radius": min(raio_km * 1000.0, 50000.0)}}}
    try:
        r = requests.post(GOOGLE, json=corpo, timeout=20,
                          headers={"X-Goog-Api-Key": chave, "X-Goog-FieldMask": campos})
        r.raise_for_status()
        lugares = r.json().get("places", [])
    except (requests.RequestException, ValueError):
        return None  # cai para o OpenStreetMap
    lojas = []
    for p in lugares:
        loc = p.get("location") or {}
        if "latitude" not in loc:
            continue
        comp = {t: c.get("shortText") or c.get("longText", "") for c in p.get("addressComponents", [])
                for t in c.get("types", [])}
        lojas.append({"nome": ((p.get("displayName") or {}).get("text") or "")[:120],
                      "endereco": (p.get("formattedAddress") or "")[:300], "lat": loc["latitude"],
                      "lon": loc["longitude"], "telefone": (p.get("nationalPhoneNumber") or "")[:30],
                      "site": (p.get("websiteUri") or "")[:200],
                      "cidade": (comp.get("administrative_area_level_2") or "")[:60],
                      "uf": (comp.get("administrative_area_level_1") or "")[:2], "nota": p.get("rating"),
                      "horario": "", "fonte": "Google"})
    return lojas


def procurar(endereco, tipo="aco", raio_km=10, limite=25):
    """Lojas do tipo perto do endereço, da mais perto para a mais longe. Devolve dict com a origem e as lojas;
    se não achar nada no raio, amplia até 40 km."""
    if tipo not in TIPOS:
        tipo = "aco"
    lat, lon, entendido, aproximado = localizar(endereco)
    chave = current_app.config.get("GOOGLE_MAPS_API_KEY") or ""
    raios = [r for r in RAIOS if r >= raio_km] or [RAIOS[-1]]
    lojas, raio_usado, fonte = [], raios[0], "OpenStreetMap"
    for raio in raios:
        achadas = _google(lat, lon, tipo, raio, chave) if chave else None
        if achadas is None:
            achadas = _osm(lat, lon, tipo, raio)
        else:
            fonte = "Google"
        for x in achadas:
            x["km"] = round(distancia_km(lat, lon, x["lat"], x["lon"]), 1)
        lojas, raio_usado = [x for x in achadas if x["km"] <= raio * 1.2], raio
        if lojas:
            break
    lojas.sort(key=lambda x: x["km"])
    lojas = lojas[:limite]
    for n, x in enumerate(lojas, start=1):
        x["n"] = n
        x["mapa"] = link_mapa(x["nome"], x["endereco"], x["lat"], x["lon"])
        x["rota"] = link_rota(entendido, f"{x['lat']:.6f},{x['lon']:.6f}")
    return {"lat": lat, "lon": lon, "origem": entendido, "aproximado": aproximado, "lojas": lojas,
            "raio": raio_usado, "tipo": tipo, "rotulo": TIPOS[tipo][0], "fonte": fonte,
            "desenho": desenho(lat, lon, lojas, raio_usado)}


def desenho(lat, lon, lojas, raio_km, tamanho=320):
    """Pontos do mapa em coordenadas do desenho (SVG): a origem no centro, as lojas em volta, na escala do raio."""
    meio = tamanho / 2
    escala = (meio - 16) / max(raio_km, max((x["km"] for x in lojas), default=1), 0.5)
    pontos = []
    for x in lojas:
        dx = distancia_km(lat, lon, lat, x["lon"]) * (1 if x["lon"] >= lon else -1)
        dy = distancia_km(lat, lon, x["lat"], lon) * (1 if x["lat"] >= lat else -1)
        pontos.append({"n": x["n"], "x": round(meio + dx * escala, 1), "y": round(meio - dy * escala, 1)})
    aneis = [{"r": round(k * escala, 1), "km": k} for k in (1, 2, 5, 10, 20, 40)
             if k * escala < meio - 4 and k * escala > 14][-3:]
    return {"tamanho": tamanho, "meio": meio, "pontos": pontos, "aneis": aneis}


def endereco_empresa(e):
    return ", ".join(x for x in ((e.endereco or "").strip(), (e.uf or "").strip()) if x)


def endereco_obra(o):
    if (o.local_obra or "").strip():
        return o.local_obra.strip()
    c = o.cliente
    if not c:
        return ""
    rua = " ".join(x for x in ((c.endereco or "").strip(), (c.numero or "").strip()) if x)
    return ", ".join(x for x in (rua, c.bairro, c.municipio, c.uf) if x)
