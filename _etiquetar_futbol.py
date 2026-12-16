"""
Agrega la etiqueta "Fútbol" a todas las notas futbolísticas publicadas y,
si la nota nombra a un club, también la etiqueta de ese club.

La lista de notas y clubes está en etiquetas_futbol_plan.json
(revisable también en notas_futbol.csv del proyecto).

Uso:
    python _etiquetar_futbol.py            # simulación: muestra qué haría, no toca nada
    python _etiquetar_futbol.py --aplicar  # aplica las etiquetas en WordPress

Solo AGREGA etiquetas: conserva las que cada nota ya tiene.
"""
import json
import sys
import time

import requests

import config
from publishers.wordpress import _auth_header, get_or_create_tag

TAG_FUTBOL = "Fútbol"
PLAN = "etiquetas_futbol_plan.json"


def main(aplicar: bool) -> None:
    plan = json.load(open(PLAN, encoding="utf-8"))
    nombres = {TAG_FUTBOL} | {c for p in plan for c in p["clubs"]}
    print(f"{len(plan)} notas, {len(nombres)} etiquetas distintas")

    tag_ids = {}
    for n in sorted(nombres):
        if aplicar:
            tag_ids[n] = get_or_create_tag(n)
            if not tag_ids[n]:
                sys.exit(f"No se pudo obtener/crear la etiqueta '{n}'")
        else:
            tag_ids[n] = n

    base = f"{config.WP_URL}/wp-json/wp/v2/posts"
    hechas = errores = sin_cambios = 0
    for i, p in enumerate(plan, 1):
        quiere = [tag_ids[TAG_FUTBOL]] + [tag_ids[c] for c in p["clubs"]]
        if not aplicar:
            print(f"[{i}] post {p['id']}: + {', '.join([TAG_FUTBOL] + p['clubs'])}")
            continue
        try:
            r = requests.get(f"{base}/{p['id']}", headers=_auth_header(),
                             params={"context": "edit", "_fields": "id,tags"}, timeout=20)
            r.raise_for_status()
            actuales = r.json().get("tags", [])
            nuevas = actuales + [t for t in quiere if t not in actuales]
            if nuevas == actuales:
                sin_cambios += 1
                continue
            r = requests.post(f"{base}/{p['id']}", headers=_auth_header(),
                              json={"tags": nuevas}, timeout=30)
            r.raise_for_status()
            hechas += 1
            print(f"[{i}/{len(plan)}] post {p['id']} OK")
        except Exception as e:
            errores += 1
            print(f"[{i}/{len(plan)}] post {p['id']} ERROR: {e}")
        time.sleep(0.3)

    if aplicar:
        print(f"\nListo: {hechas} notas etiquetadas, {sin_cambios} ya estaban, {errores} errores")


if __name__ == "__main__":
    main("--aplicar" in sys.argv)
