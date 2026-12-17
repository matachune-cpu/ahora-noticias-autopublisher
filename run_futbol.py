"""
Un ciclo de cobertura de fútbol argentino (ver futbol.py). Usado por futbol.yml.
    python run_futbol.py            # publica
    python run_futbol.py --simular  # solo lista fuentes y temas, sin IA ni WordPress
    python run_futbol.py --simular --equipos "Boca Juniors,Douglas Haig"  # prueba la búsqueda de esos equipos
"""
import logging
import platform
import signal
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)

if platform.system() != "Windows":
    def _corte(signum, frame):
        logging.getLogger("futbol").warning("Tiempo límite alcanzado. Saliendo.")
        sys.exit(0)
    signal.signal(signal.SIGALRM, _corte)
    signal.alarm(16 * 60)

import futbol

if "--equipos" in sys.argv:
    futbol.EQUIPOS_FORZADOS = [e.strip() for e in sys.argv[sys.argv.index("--equipos") + 1].split(",")]

if "--simular" in sys.argv:
    futbol.simular()
else:
    futbol.run()
