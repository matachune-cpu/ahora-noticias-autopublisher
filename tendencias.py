"""
Puntaje de tendencia para elegir qué notas de la web van a Instagram.

La web publica todo lo que pasa los filtros. Instagram, en cambio, recibe solo
lo que más se está hablando. El puntaje se calcula al momento de publicar en IG
(no cuando la nota sale en la web), porque la cobertura de un tema crece con las
horas: a las 10:00 lo publicó un medio y a las 11:00 ya lo tienen seis.

    puntaje = relevancia IA (1-10)
            + 1.5 por cada OTRO medio que cubre el mismo tema en las últimas 6 h (tope +6)
            + 3   si el tema coincide con una búsqueda en tendencia de Google Trends Argentina

Ejemplos:
    relevancia 6, la cubren 4 medios, está en Trends  → 6 + 4.5 + 3 = 13.5  ✓
    relevancia 7, nadie más la cubre                  → 7                  ✗ (umbral 8)
    relevancia 7, la cubre 1 medio más                → 8.5                ✓
"""
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET

import requests

import database

logger = logging.getLogger(__name__)

COBERTURA_HORAS = 6
COBERTURA_SIMILITUD = 0.25      # Jaccard mínimo para considerar "mismo tema"
COBERTURA_MIN_COMUNES = 2       # y al menos 2 palabras clave en común
BONUS_POR_MEDIO = 1.5
BONUS_MEDIOS_TOPE = 6.0
BONUS_GOOGLE_TRENDS = 3.0

TRENDS_RSS = "https://trends.google.com/trending/rss?geo=AR"

_STOPWORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "al", "en",
    "con", "por", "para", "que", "segun", "se", "lo", "le", "les", "su", "sus", "y",
    "o", "a", "e", "es", "son", "fue", "era", "ha", "han", "hay", "no", "ni", "si",
    "ya", "mas", "pero", "como", "muy", "bien", "cuando", "donde", "quien", "cual",
    "sobre", "ante", "tras", "entre", "durante", "desde", "hasta", "tambien", "este",
    "esta", "estos", "estas", "ese", "esa", "todo", "toda", "todos", "todas", "otro",
    "otra", "cada", "nuevo", "nueva", "gran", "solo", "vs", "contra", "hoy", "dia",
}


def _normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFD", texto or "")
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"[^\w\s]", " ", t.lower())


def palabras_clave(texto: str, min_len: int = 4) -> set[str]:
    return {p for p in _normalizar(texto).split() if len(p) >= min_len and p not in _STOPWORDS}


# ── Cobertura entre medios ───────────────────────────────────────────────────

def medios_que_cubren(titulo: str, medio_propio: str, vistos: list[tuple[str, str]]) -> set[str]:
    """Medios distintos (excluyendo el propio) con un título del mismo tema."""
    a = palabras_clave(titulo)
    if not a:
        return set()
    medios = set()
    for otro_titulo, medio in vistos:
        if not medio or medio == medio_propio:
            continue
        b = palabras_clave(otro_titulo)
        if not b:
            continue
        comunes = a & b
        if len(comunes) >= COBERTURA_MIN_COMUNES and len(comunes) / len(a | b) >= COBERTURA_SIMILITUD:
            medios.add(medio)
    return medios


# ── Google Trends ────────────────────────────────────────────────────────────

_trends_cache: list[set[str]] | None = None


def google_trends() -> list[set[str]]:
    """
    Búsquedas en tendencia en Argentina ahora mismo, como conjuntos de palabras.
    Se consulta una vez por ciclo. Si falla, devuelve [] y el puntaje sigue sin el bonus.
    """
    global _trends_cache
    if _trends_cache is not None:
        return _trends_cache
    _trends_cache = []
    try:
        r = requests.get(TRENDS_RSS, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for item in root.iter("item"):
            titulo = item.findtext("title") or ""
            palabras = palabras_clave(titulo, min_len=3)
            if palabras:
                _trends_cache.append(palabras)
        logger.info(f"Google Trends AR: {len(_trends_cache)} búsquedas en tendencia")
    except Exception as e:
        logger.warning(f"Google Trends no disponible: {e}")
    return _trends_cache


def coincide_con_trends(titulo: str, trends: list[set[str]] | None = None) -> bool:
    """True si TODAS las palabras de alguna búsqueda en tendencia están en el título."""
    trends = google_trends() if trends is None else trends
    palabras = palabras_clave(titulo, min_len=3)
    return any(t and t <= palabras for t in trends)


# ── Puntaje final ────────────────────────────────────────────────────────────

def puntaje(titulo: str, medio: str, relevancia_ia: float,
            vistos: list[tuple[str, str]] | None = None,
            trends: list[set[str]] | None = None) -> tuple[float, dict]:
    if vistos is None:
        vistos = database.get_recent_titles_with_source(hours=COBERTURA_HORAS)
    medios = medios_que_cubren(titulo, medio, vistos)
    bonus_medios = min(len(medios) * BONUS_POR_MEDIO, BONUS_MEDIOS_TOPE)
    en_trends = coincide_con_trends(titulo, trends)
    total = float(relevancia_ia or 0) + bonus_medios + (BONUS_GOOGLE_TRENDS if en_trends else 0)
    return round(total, 1), {"medios": sorted(medios), "google_trends": en_trends}
