import os
from pathlib import Path

DATA_PATH = Path(os.getenv("DATA_PATH", "data/movimientos.parquet"))

# direct : DuckDB consulta el Parquet donde esta. No carga nada de antemano.
# memory : al arrancar copia el Parquet completo a una tabla en RAM.
#
# El video compara los dos. 'direct' es lo que conviene casi siempre;
# 'memory' solo gana si el archivo entra holgado en RAM y se consulta mucho.
LOAD_MODE = os.getenv("LOAD_MODE", "direct").lower()

# Indice vectorial de glosas. Opcional: si el archivo no existe, el servicio
# arranca igual y la busqueda queda deshabilitada.
GLOSAS_PATH = Path(os.getenv("GLOSAS_PATH", "data/glosas.parquet"))
EMBED_PROVIDER = os.getenv("EMBED_PROVIDER", "hash")

THREADS = int(os.getenv("DUCKDB_THREADS", 0)) or None
MEMORY_LIMIT = os.getenv("DUCKDB_MEMORY_LIMIT", "")

MAX_ROWS_RESPONSE = int(os.getenv("MAX_ROWS_RESPONSE", 500))
QUERY_TIMEOUT_S = int(os.getenv("QUERY_TIMEOUT_S", 60))

# Precio on-demand de BigQuery por TiB escaneado, para el estimador de costo.
# El estimador es local: NO se ejecuta nada en BigQuery ni se necesita cuenta.
# Ajusta este valor al precio de tu region antes de mostrarlo en camara.
BQ_USD_PER_TIB = float(os.getenv("BQ_USD_PER_TIB", 6.25))
USD_CLP = float(os.getenv("USD_CLP", 950))
