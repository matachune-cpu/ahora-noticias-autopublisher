"""
Cobertura diaria del fútbol argentino (acuerdo con la AFA).

Corre aparte del autopublicador general (workflow futbol.yml) para no quitarle
tiempo. En cada ciclo:
  1. Lee las fuentes futboleras (AFA, Liga Profesional, medios deportivos y
     secciones de deportes de diarios nacionales y del interior) y busca
     noticias de una tanda rotativa de equipos del Pasaporte del Hincha
     (equipos_pasaporte.py).
  2. Agrupa las notas que hablan del mismo hecho y ordena los temas por
     cantidad de medios que los cubren (más medios = más importante).
  3. Por cada tema nuevo, junta el texto de hasta 3 medios y la IA escribe UNA
     nota propia de Ahora Noticias, redactada de cero y sin citar a los medios.
  4. Publica en WordPress en Deportes, con la etiqueta "Fútbol" y la de cada
     club que aparece en la nota.

Uso:
    python run_futbol.py               # publica
    python run_futbol.py --simular     # solo muestra fuentes y temas (sin IA ni WordPress)
"""
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import feedparser
import requests

import database
from equipos_pasaporte import EQUIPOS as EQUIPOS_PASAPORTE
from scraper import HEADERS, extract_article

logger = logging.getLogger("futbol")

TZ_AR = ZoneInfo("America/Argentina/Buenos_Aires")

FUTBOL_DB = "futbol_articles.db"        # base propia: no choca con el commit del bot general
GENERAL_DB = "published_articles.db"    # se lee para no repetir temas que ya publicó el bot general

MAX_POR_CICLO = 6            # temas nuevos por corrida (cada 30 min → hasta ~150/día si hay noticias)
MAX_POR_DIA = 100            # tope diario de notas de fútbol del bot
MAX_FUENTES_POR_NOTA = 3     # cuántos medios se cruzan para escribir cada nota
TIEMPO_MAX_SEG = 13 * 60     # no se empieza un tema nuevo pasado este tiempo
DEDUP_HORAS = 24
UMBRAL_MISMO_TEMA = 0.30     # similitud de títulos para agrupar notas de distintos medios
UMBRAL_YA_PUBLICADO = 0.38   # igual que el bot general

TAG_FUTBOL = "Fútbol"
CATEGORIA = "Deportes"

# ════════════════════════════════════════════════════════════════════════════
# FUENTES
#   filtrar=True  → la fuente mezcla deportes: se toma solo lo que parece fútbol
#   oficial=True  → fuente institucional (AFA / Liga): siempre se toma
# Una fuente que no responde se saltea sola; `python run_futbol.py --simular`
# muestra cuántas notas trae cada una. Probadas desde GitHub el 16-dic-2026: sin RSS
# utilizable ESPN, TN, Doble Amarilla, Página 12, La Voz, La Capital y Los Andes.
# AFA arma su web con JavaScript: hoy no trae notas (lo oficial llega por la Liga y los medios).
# ════════════════════════════════════════════════════════════════════════════
FUENTES = [
    # Institucionales
    {"name": "Liga Profesional", "rss": ["https://www.ligaprofesional.ar/feed/"], "oficial": True, "max": 8},
    {"name": "AFA", "rss": ["https://www.afa.com.ar/es/feed", "https://www.afa.com.ar/feed"],
     "url": "https://www.afa.com.ar/es/posts", "scrape_selector": "a[href*='/posts/']",
     "oficial": True, "max": 8},

    # Medios deportivos nacionales
    {"name": "Olé", "rss": ["https://www.ole.com.ar/rss/ultimas-noticias/"], "filtrar": True, "max": 20},
    {"name": "Bolavip", "rss": ["https://bolavip.com/ar/rss/feed"], "filtrar": True, "max": 15},
    {"name": "TyC Sports", "rss": ["https://www.tycsports.com/rss/futbol-argentino.xml",
                                  "https://www.tycsports.com/rss/ultimas-noticias.xml",
                                  "https://www.tycsports.com/feed"],
     "url": "https://www.tycsports.com",
     "scrape_selector": "a[href*='/futbol-argentino/'], a[href*='/seleccion-argentina/'], "
                        "a[href*='/ascenso/'], a[href*='/boca-juniors/'], a[href*='/river-plate/']",
     "max": 15},
    {"name": "442", "rss": ["https://442.perfil.com/feed", "https://442.perfil.com/rss/ultimo-momento.xml"],
     "filtrar": True, "max": 12},
    {"name": "Solo Ascenso", "rss": ["https://www.soloascenso.com.ar/rss", "https://soloascenso.com.ar/feed/"],
     "url": "https://www.soloascenso.com.ar", "scrape_selector": "article a, h2 a",
     "filtrar": True, "max": 10},

    # Deportes de diarios nacionales
    {"name": "Infobae", "rss": ["https://www.infobae.com/arc/outboundfeeds/rss/category/deportes/"],
     "filtrar": True, "max": 20},
    {"name": "La Nación", "rss": ["https://www.lanacion.com.ar/arc/outboundfeeds/rss/category/deportes/"],
     "filtrar": True, "max": 15},
    {"name": "Clarín", "rss": ["https://www.clarin.com/rss/deportes/"], "filtrar": True, "max": 15},

    # Interior (clubes de cada provincia, Federal A y ligas regionales)
    {"name": "El Liberal", "url": "https://www.elliberal.com.ar",
     "scrape_selector": "a[href*='/nota/']", "filtrar": True, "max": 30},
    {"name": "La Gaceta", "rss": ["https://www.lagaceta.com.ar/rss/"], "filtrar": True, "max": 30},
    {"name": "Diario de Cuyo", "rss": ["https://www.diariodecuyo.com.ar/rss/pages/pasion-deportiva.xml"],
     "filtrar": True, "max": 8},
]

# ════════════════════════════════════════════════════════════════════════════
# BÚSQUEDA POR EQUIPO (Pasaporte del Hincha)
# Además de las fuentes fijas, en cada ciclo se buscan noticias de unos pocos
# equipos de equipos_pasaporte.py, rotando: con 10 por ciclo (cada 30 min) se
# recorren los 310 equipos cada ~15 horas. Se toma solo lo que nombra al equipo.
# ════════════════════════════════════════════════════════════════════════════
EQUIPOS_POR_CICLO = 10
NOTAS_POR_EQUIPO = 4
BUSQUEDA_HORAS = 48          # notas más viejas que esto no se toman

# ════════════════════════════════════════════════════════════════════════════
# CLUBES → etiqueta de WordPress
# El nombre de la etiqueta es el que ya existe en el sitio (ver urls_etiquetas.csv).
# Los alias se buscan de más largo a más corto y el texto encontrado se "consume",
# así "Independiente Rivadavia" no suma también "Independiente".
# Nombres ambiguos ("Gimnasia", "Estudiantes", "Unión", "Instituto", "Sarmiento")
# solo se aceptan con su apellido.
# ════════════════════════════════════════════════════════════════════════════
CLUBES = {
    # Liga Profesional
    "Aldosivi": ["aldosivi", "el tiburón marplatense"],
    "Argentinos Juniors": ["argentinos juniors", "el bicho de la paternal"],
    "Atlético Tucumán": ["atlético tucumán", "atletico tucuman", "el decano"],
    "Banfield": ["banfield", "el taladro"],
    "Barracas Central": ["barracas central"],
    "Belgrano de Córdoba": ["belgrano de córdoba", "belgrano", "el pirata cordobés"],
    "Boca Juniors": ["boca juniors", "boca", "xeneize", "xeneizes", "la bombonera"],
    "Central Cordoba": ["central córdoba de santiago", "central córdoba", "central cordoba",
                        "el ferroviario santiagueño"],
    "Defensa y Justicia": ["defensa y justicia", "el halcón de varela"],
    "Deportivo Riestra": ["deportivo riestra", "riestra"],
    "Estudiantes de La Plata": ["estudiantes de la plata", "estudiantes (lp)", "pincharrata", "pincharratas"],
    "Estudiantes de Río Cuarto": ["estudiantes de río cuarto", "estudiantes de rio cuarto", "estudiantes (rc)"],
    "Gimnasia y Esgrima La Plata": ["gimnasia y esgrima la plata", "gimnasia de la plata", "gimnasia (lp)",
                                    "el lobo platense"],
    "Gimnasia de Mendoza": ["gimnasia y esgrima de mendoza", "gimnasia de mendoza", "gimnasia (m)"],
    "Huracán": ["huracán", "huracan", "el globo"],
    "Independiente": ["independiente", "el rojo de avellaneda"],
    "Independiente Rivadavia": ["independiente rivadavia", "la lepra mendocina"],
    "Instituto": ["instituto de córdoba", "instituto atlético central córdoba", "la gloria cordobesa"],
    "Lanús": ["lanús", "lanus", "el granate"],
    "Newell's Old Boys": ["newell's old boys", "newell's", "newells", "la lepra rosarina"],
    "Platense": ["platense", "el calamar"],
    "Racing Club": ["racing club", "racing", "la academia"],
    "River Plate": ["river plate", "river", "el millonario", "monumental"],
    "Rosario Central": ["rosario central", "el canalla"],
    "San Lorenzo": ["san lorenzo", "el ciclón", "el cuervo"],
    "Sarmiento de Junín": ["sarmiento de junín", "sarmiento de junin"],
    "Talleres de Córdoba": ["talleres de córdoba", "talleres", "la t cordobesa"],
    "Tigre": ["tigre", "el matador de victoria"],
    "Unión de Santa Fe": ["unión de santa fe", "union de santa fe", "el tatengue"],
    "Vélez Sarsfield": ["vélez sarsfield", "velez sarsfield", "vélez", "velez", "el fortín"],

    # Primera Nacional y ascenso
    "Godoy Cruz": ["godoy cruz", "el tomba"],
    "San Martín de San Juan": ["san martín de san juan", "san martin de san juan"],
    "San Martín de Tucumán": ["san martín de tucumán", "san martin de tucuman", "el santo tucumano"],
    "Colón de Santa Fe": ["colón de santa fe", "colon de santa fe", "colón", "el sabalero"],
    "Chacarita": ["chacarita juniors", "chacarita"],
    "Ferro Carril Oeste": ["ferro carril oeste", "ferro"],
    "Quilmes": ["quilmes atlético club", "quilmes"],
    "All Boys": ["all boys"],
    "Nueva Chicago": ["nueva chicago"],
    "Atlanta": ["club atlético atlanta", "atlanta de villa crespo"],
    "Almirante Brown": ["almirante brown"],
    "Temperley": ["temperley"],
    "Los Andes": ["club atlético los andes"],
    "Deportivo Morón": ["deportivo morón", "deportivo moron"],
    "Arsenal de Sarandí": ["arsenal de sarandí", "arsenal de sarandi"],
    "Patronato": ["patronato"],
    "Atlético de Rafaela": ["atlético de rafaela", "atletico de rafaela", "atlético rafaela"],
    "Agropecuario": ["agropecuario"],
    "Deportivo Madryn": ["deportivo madryn"],
    "Gimnasia y Tiro": ["gimnasia y tiro"],
    "Gimnasia de Jujuy": ["gimnasia y esgrima de jujuy", "gimnasia de jujuy"],
    "Chaco For Ever": ["chaco for ever"],
    "Tristán Suárez": ["tristán suárez", "tristan suarez"],
    "Brown de Adrogué": ["brown de adrogué", "brown de adrogue"],
    "Defensores de Belgrano": ["defensores de belgrano"],
    "Racing de Córdoba": ["racing de córdoba", "racing de cordoba"],
    "Deportivo Maipú": ["deportivo maipú", "deportivo maipu"],
    "Ciudad de Bolívar": ["ciudad de bolívar", "ciudad de bolivar"],
    "Midland": ["midland"],
    "Cipolletti": ["cipolletti"],
    "Central Norte": ["central norte"],
    "Tucumán Central": ["tucumán central", "tucuman central"],

    # Santiago del Estero
    "Mitre de Santiago del Estero": ["mitre de santiago", "mitre (sde)", "club atlético mitre"],
    "Güemes de Santiago del Estero": ["güemes de santiago", "guemes de santiago", "club atlético güemes"],
    "Sarmiento de La Banda": ["sarmiento de la banda"],
    "Central Argentino": ["central argentino de la banda", "central argentino"],
    "Comercio Central Unidos": ["comercio central unidos"],

    # Selección
    "Selección Argentina": ["selección argentina", "seleccion argentina", "la scaloneta", "scaloni",
                            "albiceleste", "sub 20 argentina", "sub-20 argentina", "sub 17 argentina"],
    "AFA": ["afa", "asociación del fútbol argentino", "chiqui tapia", "claudio tapia"],
}

# Equipos del Pasaporte del Hincha (Guardians): se suman sus etiquetas y alias
for _eq in EQUIPOS_PASAPORTE:
    _lista = CLUBES.setdefault(_eq["etiqueta"], [])
    for _a in _eq["alias"]:
        if _a not in _lista:
            _lista.append(_a)

def _sin_tildes(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")

# Cada alias también se busca sin tildes ("unión de santa fe" → "union de santa fe")
for _club, _aliases in CLUBES.items():
    for _a in list(_aliases):
        if _sin_tildes(_a) not in _aliases:
            _aliases.append(_sin_tildes(_a))

# Alias ordenados de más largo a más corto, con límites de palabra
_ALIAS = sorted(
    ((alias, club) for club, aliases in CLUBES.items() for alias in aliases),
    key=lambda x: len(x[0]), reverse=True,
)
_ALIAS_RE = [(re.compile(r"(?<![\w])" + re.escape(a) + r"(?![\w])", re.IGNORECASE), c) for a, c in _ALIAS]

_FUTBOL_RE = re.compile(
    r"f[uú]tbol|\bgol(es|eador)?\b|liga profesional|primera nacional|torneo (apertura|clausura|federal)|"
    r"copa (argentina|libertadores|sudamericana|de la liga)|supercopa|trofeo de campeones|ascenso|"
    r"primera b|federal a|\bdt\b|director t[eé]cnico|entrenador|hinchas?\b|barras? bravas?|"
    r"superclásico|cl[aá]sico|mercado de pases|refuerzo|arquero|delantero|mediocampista|defensor central|"
    r"\bvar\b|[aá]rbitro|penal(es)?\b|tarjeta roja|plantel|pretemporada|mundial|eliminatorias|messi|"
    r"selecci[oó]n",
    re.IGNORECASE,
)

def detectar_clubes(texto: str) -> list[str]:
    """Etiquetas de clubes/Selección nombrados en el texto, en orden de aparición."""
    texto = re.sub(r"<[^>]+>", " ", texto or "")
    encontrados = {}
    for patron, club in _ALIAS_RE:
        for m in patron.finditer(texto):
            # "AFA" solo en mayúsculas (evita palabras con "afa")
            if club == "AFA" and m.group(0) == "afa":
                continue
            encontrados.setdefault(club, m.start())
        texto = patron.sub(lambda m: " " * len(m.group(0)), texto)
    return [c for c, _ in sorted(encontrados.items(), key=lambda x: x[1])]

def parece_futbol(texto: str) -> bool:
    return bool(_FUTBOL_RE.search(texto or "")) or bool(detectar_clubes(texto))

# ── Similitud de títulos (misma lógica que main.py) ──────────────────────────

_STOP = {
    "el", "la", "los", "las", "un", "una", "de", "del", "al", "en", "con", "por", "para", "que",
    "se", "lo", "le", "su", "sus", "y", "o", "a", "es", "son", "fue", "no", "ya", "mas", "pero",
    "como", "muy", "sobre", "tras", "entre", "desde", "hasta", "este", "esta", "todo", "otro",
    "nuevo", "nueva", "cuando", "donde", "porque", "contra", "ante", "vs",
}

def _claves(titulo: str) -> set[str]:
    t = unicodedata.normalize("NFD", titulo or "")
    t = "".join(c for c in t if unicodedata.category(c) != "Mn").lower()
    t = re.sub(r"[^\w\s]", " ", t)
    return {p for p in t.split() if len(p) > 3 and p not in _STOP}

def _similitud(a: str, b: str) -> float:
    ca, cb = _claves(a), _claves(b)
    if not ca or not cb:
        return 0.0
    return len(ca & cb) / len(ca | cb)

# ── Lectura de fuentes ───────────────────────────────────────────────────────

def _leer_rss(fuente: dict, url: str) -> list[dict]:
    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)
    items = []
    for e in feed.entries[: fuente.get("max", 10)]:
        imagen = None
        for m in (e.get("media_content") or []) + (e.get("media_thumbnail") or []):
            if m.get("url"):
                imagen = m["url"]
                break
        items.append({
            "url": e.get("link", ""),
            "title": re.sub(r"\s+", " ", e.get("title", "")).strip(),
            "summary": re.sub(r"<[^>]+>", " ", e.get("summary", "") or ""),
            "image_url": imagen,
        })
    return items

def _leer_portada(fuente: dict) -> list[dict]:
    from bs4 import BeautifulSoup
    from urllib.parse import urljoin
    resp = requests.get(fuente["url"], headers=HEADERS, timeout=15)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or "utf-8"
    soup = BeautifulSoup(resp.text, "lxml")
    vistos, items = set(), []
    for a in soup.select(fuente["scrape_selector"]):
        href = urljoin(fuente["url"], a.get("href", ""))
        titulo = re.sub(r"\s+", " ", a.get_text(" ", strip=True) or a.get("title", "")).strip()
        if href in vistos or len(titulo) < 25:
            continue
        vistos.add(href)
        items.append({"url": href, "title": titulo, "summary": "", "image_url": None})
        if len(items) >= fuente.get("max", 10):
            break
    return items

def leer_fuente(fuente: dict) -> list[dict]:
    items = []
    # Se prueban los RSS en orden; el primero que trae notas gana
    for url in fuente.get("rss") or []:
        try:
            items = _leer_rss(fuente, url)
        except Exception as e:
            logger.warning(f"  {fuente['name']}: RSS falló ({e})")
            continue
        if items:
            break
        logger.warning(f"  {fuente['name']}: RSS sin notas ({url})")
    if not items and fuente.get("scrape_selector"):
        try:
            items = _leer_portada(fuente)
        except Exception as e:
            logger.warning(f"  {fuente['name']}: portada falló ({e})")
    items = [i for i in items if i["url"] and i["title"]]
    if fuente.get("filtrar"):
        items = [i for i in items if parece_futbol(i["title"] + " " + i["summary"][:300])]
    for i in items:
        i["source"] = fuente["name"]
        i["oficial"] = bool(fuente.get("oficial"))
    return items

EQUIPOS_FORZADOS: list[str] = []   # run_futbol.py --equipos "A,B": prueba esos en vez de la rotación

def equipos_del_ciclo(n: int = EQUIPOS_POR_CICLO) -> list[dict]:
    """Los equipos que tocan en esta media hora (rotación fija sobre la lista)."""
    if EQUIPOS_FORZADOS:
        return [e for e in EQUIPOS_PASAPORTE if e["etiqueta"] in EQUIPOS_FORZADOS]
    slot = int(time.time() // 1800)
    total = len(EQUIPOS_PASAPORTE)
    inicio = (slot * n) % total
    return [EQUIPOS_PASAPORTE[(inicio + i) % total] for i in range(n)]

def _reciente(entry) -> bool:
    t = entry.get("published_parsed") or entry.get("updated_parsed")
    if not t:
        return True
    return datetime(*t[:6]) > datetime.utcnow() - timedelta(hours=BUSQUEDA_HORAS)

def _buscar_bing(q: str) -> list[dict]:
    from urllib.parse import parse_qs, quote_plus, urlparse
    url = (f"https://www.bing.com/news/search?q={quote_plus(q)}"
           "&format=rss&setlang=es&cc=AR&qft=sortbydate%3d%221%22")
    # Bing comprime en brotli si se lo aceptamos y requests no lo descomprime
    resp = requests.get(url, headers={**HEADERS, "Accept-Encoding": "gzip, deflate"}, timeout=15)
    resp.raise_for_status()
    items = []
    for e in feedparser.parse(resp.content).entries:
        if not _reciente(e):
            continue
        link = e.get("link", "")
        real = parse_qs(urlparse(link).query).get("url", [""])[0] or link
        imagen = (e.get("news_image") or "").strip() or None
        items.append({
            "url": real,
            "title": re.sub(r"\s+", " ", e.get("title", "")).strip(),
            "summary": re.sub(r"<[^>]+>", " ", e.get("summary", "") or ""),
            "image_url": imagen if imagen and imagen.startswith("http") else None,
            "medio": (e.get("news_source") or "").strip(),
        })
    return items

def _buscar_google(q: str) -> list[dict]:
    """Google Noticias. Los links vienen cifrados: se abren después, solo los que sirven."""
    from urllib.parse import quote_plus
    url = f"https://news.google.com/rss/search?q={quote_plus(q + ' when:2d')}&hl=es-419&gl=AR&ceid=AR:es-419"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    items = []
    for e in feedparser.parse(resp.content).entries[:30]:
        if not _reciente(e):
            continue
        titulo = re.sub(r"\s+", " ", e.get("title", "")).strip()
        medio = (e.get("source") or {}).get("title", "")
        if medio and titulo.endswith(" - " + medio):
            titulo = titulo[: -len(medio) - 3]
        items.append({"url": e.get("link", ""), "title": titulo,
                      "summary": re.sub(r"<[^>]+>", " ", e.get("summary", "") or ""),
                      "image_url": None, "medio": medio})
    return items

def _abrir_link_google(link: str) -> str:
    if "news.google.com" not in link:
        return link
    try:
        from googlenewsdecoder import gnewsdecoder
        r = gnewsdecoder(link, interval=1)
        if r.get("status") or r.get("success"):
            return r.get("decoded_url") or ""
    except Exception as e:
        logger.warning(f"  No se pudo abrir el link de Google Noticias ({e})")
    return ""

def _clave_busqueda(eq: dict) -> str:
    """Palabra corta que alcanza para aceptar un resultado de la búsqueda de ESE equipo:
    "Brasil" para la Selección de Brasil, "Escorpión" para Escorpión de Río Gallegos."""
    e = eq["etiqueta"]
    if e.startswith("Selección de "):
        return e[len("Selección de "):]
    if eq["lista"] in ("Torneo Federal A", "Torneo Federal Amateur") and " de " in e:
        base = e.split(" de ")[0]
        if len(base) >= 5 and base.split()[0] not in ("Independiente", "Racing", "Talleres", "Huracán",
                                                      "Estudiantes", "Gimnasia", "Ferro", "Quilmes"):
            return base
    return ""

def _es_del_equipo(eq: dict, texto: str) -> bool:
    if eq["etiqueta"] in detectar_clubes(texto):
        return True
    clave = _clave_busqueda(eq)
    if not clave or not parece_futbol(texto):
        return False
    return re.search(r"(?<![\w])" + re.escape(_sin_tildes(clave)) + r"(?![\w])",
                     _sin_tildes(texto), re.IGNORECASE) is not None

def buscar_equipo(eq: dict) -> list[dict]:
    """Noticias recientes que nombran al equipo (Bing Noticias; si no trae nada útil, Google Noticias)."""
    propios = []
    for buscador in (_buscar_bing, _buscar_google):
        try:
            items = buscador(eq["busqueda"])
        except Exception as e:
            logger.warning(f"  Búsqueda {eq['etiqueta']}: {buscador.__name__} falló ({e})")
            continue
        for it in items:
            if not it["url"] or not it["title"] or "ahoranoticias.com.ar" in it["url"]:
                continue
            if not _es_del_equipo(eq, it["title"] + " " + it["summary"][:400]):
                continue
            it["url"] = _abrir_link_google(it["url"])
            if not it["url"] or _url_vista(it["url"]):
                continue
            it["source"] = it.pop("medio") or f"Búsqueda {eq['etiqueta']}"
            it["oficial"] = False
            it["equipo"] = eq["etiqueta"]
            propios.append(it)
            if len(propios) >= NOTAS_POR_EQUIPO:
                break
        logger.info(f"  Búsqueda {eq['etiqueta']}: {buscador.__name__} trajo {len(items)}, sirven {len(propios)}")
        if propios:
            break
    return propios

def agrupar_temas(items: list[dict]) -> list[list[dict]]:
    """Agrupa notas de distintos medios sobre el mismo hecho. Más medios primero."""
    temas: list[list[dict]] = []
    for it in items:
        for tema in temas:
            if any(_similitud(it["title"], o["title"]) >= UMBRAL_MISMO_TEMA for o in tema):
                if it["source"] not in {o["source"] for o in tema}:
                    tema.append(it)
                break
        else:
            temas.append([it])
    # Importancia: cantidad de medios; a igualdad, las institucionales primero
    temas.sort(key=lambda t: (len({o["source"] for o in t}), any(o["oficial"] for o in t)), reverse=True)
    return temas

# ── Base de datos ────────────────────────────────────────────────────────────

def _titulos_db(path: str, horas: int) -> list[str]:
    import os
    import sqlite3
    if not os.path.exists(path):
        return []
    corte = (datetime.utcnow() - timedelta(hours=horas)).isoformat()
    try:
        with sqlite3.connect(path) as conn:
            return [r[0] for r in conn.execute(
                "SELECT title FROM articles WHERE published_at > ? AND title IS NOT NULL", (corte,))]
    except Exception:
        return []

def _url_vista(url: str) -> bool:
    import os
    import sqlite3
    h = database.url_hash(url)
    for path in (FUTBOL_DB, GENERAL_DB):
        if not os.path.exists(path):
            continue
        try:
            with sqlite3.connect(path) as conn:
                if conn.execute("SELECT 1 FROM articles WHERE url_hash = ?", (h,)).fetchone():
                    return True
        except Exception:
            pass
    return False

def _publicadas_hoy() -> int:
    import sqlite3
    inicio_ar = datetime.now(TZ_AR).replace(hour=0, minute=0, second=0, microsecond=0)
    corte = inicio_ar.astimezone(ZoneInfo("UTC")).replace(tzinfo=None).isoformat()
    with sqlite3.connect(FUTBOL_DB) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM articles WHERE wp_post_id IS NOT NULL AND published_at > ?", (corte,)
        ).fetchone()[0]

def _marcar_vistas(tema: list[dict], titulo: str, wp_post_id=None):
    for i, it in enumerate(tema):
        if i == 0 and wp_post_id:
            database.mark_published(url=it["url"], title=titulo, source=it["source"],
                                    wp_post_id=str(wp_post_id))
        else:
            database.mark_seen(it["url"], titulo, it["source"])

# ── Ciclo ────────────────────────────────────────────────────────────────────

def recolectar() -> list[dict]:
    todos = []
    for f in FUENTES:
        items = leer_fuente(f)
        logger.info(f"Fuente {f['name']:<18} {len(items):>3} notas de fútbol")
        todos.extend(items)
    for eq in equipos_del_ciclo():
        items = buscar_equipo(eq)
        logger.info(f"Equipo {eq['etiqueta']:<30} {len(items):>3} notas ({eq['lista']})")
        todos.extend(items)
    return todos

def simular():
    database.DB_PATH = FUTBOL_DB
    database.init_db()
    items = [i for i in recolectar() if not _url_vista(i["url"])]
    recientes = _titulos_db(GENERAL_DB, DEDUP_HORAS) + _titulos_db(FUTBOL_DB, DEDUP_HORAS)
    temas = agrupar_temas(items)
    logger.info(f"{len(items)} notas nuevas → {len(temas)} temas")
    for t in temas[:40]:
        ya = max((_similitud(t[0]["title"], r) for r in recientes), default=0) >= UMBRAL_YA_PUBLICADO
        clubes = detectar_clubes(" ".join(o["title"] for o in t))
        logger.info(f"  [{len(t)} medios]{' (YA CUBIERTO)' if ya else ''} {t[0]['title'][:90]} "
                    f"| {', '.join(o['source'] for o in t)} | {', '.join(clubes) or '-'}")

def run():
    from image_resolver import resolve_news_image
    from publishers import wordpress
    from rewriter import rewrite_futbol

    inicio = time.time()
    database.DB_PATH = FUTBOL_DB
    database.init_db()

    hoy = _publicadas_hoy()
    if hoy >= MAX_POR_DIA:
        logger.info(f"Tope diario alcanzado ({hoy}/{MAX_POR_DIA}).")
        return
    if not wordpress.check_wp_api():
        logger.error("WordPress no acepta al bot: no se procesa fútbol en este ciclo (las notas quedan para el próximo).")
        return

    items = [i for i in recolectar() if not _url_vista(i["url"])]
    temas = agrupar_temas(items)
    recientes = _titulos_db(GENERAL_DB, DEDUP_HORAS) + _titulos_db(FUTBOL_DB, DEDUP_HORAS)
    logger.info(f"{len(items)} notas nuevas → {len(temas)} temas | publicadas hoy: {hoy}/{MAX_POR_DIA}")

    tag_futbol = wordpress.get_or_create_tag(TAG_FUTBOL)
    cat_id = wordpress.get_or_create_category(CATEGORIA)

    publicadas = 0
    for tema in temas:
        if publicadas >= MAX_POR_CICLO or hoy + publicadas >= MAX_POR_DIA:
            break
        if time.time() - inicio > TIEMPO_MAX_SEG:
            logger.info("Tiempo del ciclo agotado: el resto queda para el próximo.")
            break
        if not wordpress.wp_disponible():
            break

        principal = tema[0]["title"]
        sim = max((_similitud(principal, r) for r in recientes), default=0)
        if sim >= UMBRAL_YA_PUBLICADO:
            logger.info(f"  [YA CUBIERTO] {principal[:80]}")
            _marcar_vistas(tema, principal)
            continue

        # Texto completo de hasta 3 medios (institucionales primero)
        tema.sort(key=lambda o: not o["oficial"])
        textos = []
        for it in tema:
            art = extract_article(it["url"], it["source"], it["title"], it["summary"],
                                  image_url=it.get("image_url"))
            if art:
                textos.append({"source": it["source"], "url": it["url"], "title": art.title,
                               "text": art.full_text, "image_url": art.image_url})
            if len(textos) >= MAX_FUENTES_POR_NOTA:
                break
        if not textos:
            logger.info(f"  [SIN TEXTO] {principal[:80]}")
            _marcar_vistas(tema, principal)
            continue

        nota = rewrite_futbol(textos)
        if nota.get("error_temporal"):
            logger.info(f"  [IA NO DISPONIBLE] se reintenta luego: {principal[:70]}")
            continue
        if not nota.get("es_publicable"):
            logger.info(f"  [NO PUBLICABLE / NO ES FÚTBOL ARGENTINO] {principal[:70]}")
            _marcar_vistas(tema, principal)
            continue
        if max((_similitud(nota["title"], r) for r in recientes), default=0) >= UMBRAL_YA_PUBLICADO:
            logger.info(f"  [YA CUBIERTO tras reescribir] {nota['title'][:70]}")
            _marcar_vistas(tema, nota["title"])
            continue

        # Imagen: la primera que valide, de cualquiera de los medios
        media_id = None
        for t in textos:
            img = resolve_news_image(title=nota["title"], summary=nota.get("bajada", ""),
                                     article_url=t["url"], article_image_url=t.get("image_url"))
            if img["status"] == "VALIDATED":
                media_id, _ = wordpress.upload_image(
                    image_url=img["image_url"],
                    filename=f"futbol-{datetime.now().strftime('%Y%m%d%H%M%S')}.jpg")
                break

        clubes = detectar_clubes(nota["title"] + " " + nota["body_html"])
        # El equipo que se buscó lleva su etiqueta aunque la nota lo nombre corto ("Brasil")
        for it in tema:
            if it.get("equipo") and it["equipo"] not in clubes:
                clubes.append(it["equipo"])
        nombres = [TAG_FUTBOL] + clubes + [t for t in nota.get("tags", []) if t not in clubes]
        tag_ids = [tag_futbol] if tag_futbol else []
        for n in nombres[1:8]:
            tid = wordpress.get_or_create_tag(n)
            if tid and tid not in tag_ids:
                tag_ids.append(tid)

        post_id, post_url = wordpress.create_post(
            title=nota["title"],
            body_html=nota["body_html"],
            original_url=textos[0]["url"],
            source_name=textos[0]["source"],
            featured_media_id=media_id,
            categories=[cat_id] if cat_id else None,
            tags=tag_ids or None,
            sin_fuente=True,
        )
        if not post_id:
            logger.error(f"  WordPress falló: '{nota['title'][:60]}' queda para el próximo ciclo.")
            continue

        _marcar_vistas(tema, nota["title"], wp_post_id=post_id)
        recientes.append(nota["title"])
        publicadas += 1
        logger.info(f"  ✓ Publicada ({len(textos)} medios, clubes: {', '.join(clubes) or '-'}): "
                    f"{nota['title'][:80]} → {post_url}")
        time.sleep(3)

    logger.info(f"━━━ FÚTBOL ━━━ publicadas en este ciclo: {publicadas} | hoy: {hoy + publicadas}/{MAX_POR_DIA}")
