"""
Una sola conexion DuckDB para todo el servicio.

DuckDB es de un proceso, pero maneja lecturas concurrentes con cursores.
Cada consulta usa su propio cursor sobre la misma conexion.
"""

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import duckdb

from . import config

_MACRO_FECHA = """
CREATE OR REPLACE MACRO fecha_legacy(c) AS make_date(
  1900 + (c // 1000000) * 100 + (c % 1000000) // 10000,
  (c % 10000) // 100,
  c % 100
)
"""

# Solo lectura. Bloquea todo lo que pueda escribir, montar o salir del sandbox.
_PROHIBIDO = re.compile(
    r"\b(attach|detach|copy|insert|update|delete|drop|create|alter|truncate|"
    r"install|load|export|import|pragma|set|call|checkpoint)\b",
    re.IGNORECASE,
)


class ConsultaRechazada(Exception):
    pass


@dataclass
class Estado:
    modo: str = config.LOAD_MODE
    filas: int = 0
    columnas: int = 0
    tamano_archivo_bytes: int = 0
    tiempo_arranque_ms: float = 0.0
    fuente: str = ""
    listo: bool = False
    error: str | None = None
    perfil_columnas: dict[str, int] = field(default_factory=dict)
    perfil_logico: dict[str, int] = field(default_factory=dict)
    # indice vectorial de glosas (opcional)
    busqueda_lista: bool = False
    glosas: int = 0
    embed_proveedor: str = "hash"
    embed_dim: int = 0


estado = Estado()
_lock = threading.Lock()
_con: duckdb.DuckDBPyConnection | None = None


def _configurar(con: duckdb.DuckDBPyConnection) -> None:
    if config.THREADS:
        con.execute(f"SET threads={config.THREADS}")
    if config.MEMORY_LIMIT:
        con.execute(f"SET memory_limit='{config.MEMORY_LIMIT}'")
    con.execute(_MACRO_FECHA)


def _perfil_columnas(con: duckdb.DuckDBPyConnection, ruta: str) -> dict[str, int]:
    """Bytes comprimidos por columna. Es lo que explica por que leer 2 de 12
    columnas cuesta una fraccion de leer la tabla entera."""
    try:
        filas = con.execute(
            """
            SELECT path_in_schema, sum(total_compressed_size)::BIGINT
            FROM parquet_metadata(?)
            GROUP BY 1 ORDER BY 2 DESC
            """,
            [ruta],
        ).fetchall()
        return {nombre: int(bytes_) for nombre, bytes_ in filas}
    except Exception:
        return {}


# BigQuery on-demand no factura bytes comprimidos: factura el tamano LOGICO de
# las columnas que la consulta escanea, segun el tipo de dato y la cantidad de
# filas. Estas son las reglas publicadas.
#   https://cloud.google.com/bigquery/docs/reference/standard-sql/data-types
_BYTES_LOGICOS = {
    "BOOLEAN": 1, "TINYINT": 8, "SMALLINT": 8, "INTEGER": 8, "BIGINT": 8,
    "HUGEINT": 16, "FLOAT": 8, "DOUBLE": 8, "DATE": 8, "TIME": 8,
    "TIMESTAMP": 8, "TIMESTAMP WITH TIME ZONE": 8, "INTERVAL": 16,
    "DECIMAL": 16, "UUID": 16,
}
_BYTES_VARCHAR_FIJO = 2  # STRING = 2 bytes + el largo real en UTF-8


def _perfil_logico(
    con: duckdb.DuckDBPyConnection, fuente: str, filas: int
) -> dict[str, int]:
    """
    Tamano logico por columna, con las reglas de facturacion de BigQuery.

    Para los tipos de ancho fijo es el ancho por la cantidad de filas. Para
    VARCHAR hay que medir el largo promedio, asi que se estima con una muestra.
    """
    try:
        descripcion = con.execute(f"DESCRIBE SELECT * FROM {fuente}").fetchall()
    except Exception:
        return {}

    variables = [r[0] for r in descripcion if r[1].upper().startswith("VARCHAR")]
    largos: dict[str, float] = {}
    if variables:
        # Una muestra alcanza: el promedio de largo es muy estable.
        seleccion = ", ".join(f'avg(strlen("{c}"))' for c in variables)
        try:
            fila = con.execute(
                f"SELECT {seleccion} FROM (SELECT * FROM {fuente} USING SAMPLE 20000 ROWS)"
            ).fetchone()
            largos = {c: float(v or 0) for c, v in zip(variables, fila)}
        except Exception:
            largos = dict.fromkeys(variables, 0.0)

    perfil = {}
    for nombre, tipo, *_ in descripcion:
        t = tipo.upper()
        if t.startswith("VARCHAR"):
            ancho = _BYTES_VARCHAR_FIJO + largos.get(nombre, 0.0)
        elif t.startswith("DECIMAL"):
            ancho = 16
        else:
            ancho = _BYTES_LOGICOS.get(t, 8)
        perfil[nombre] = int(ancho * filas)
    return perfil


def inicializar() -> Estado:
    global _con
    ruta = str(config.DATA_PATH)

    if not config.DATA_PATH.exists():
        estado.error = (
            f"no existe {ruta}. Genera el backup con: python scripts/generate_data.py"
        )
        return estado

    t0 = time.perf_counter()
    con = duckdb.connect(":memory:")
    _configurar(con)

    if estado.modo == "memory":
        con.execute(f"CREATE TABLE movimientos AS SELECT * FROM read_parquet('{ruta}')")
        estado.fuente = "movimientos"
    else:
        con.execute(
            f"CREATE OR REPLACE VIEW movimientos AS SELECT * FROM read_parquet('{ruta}')"
        )
        estado.fuente = f"read_parquet('{ruta}')"

    estado.filas = con.execute("SELECT count(*) FROM movimientos").fetchone()[0]
    estado.columnas = len(con.execute("DESCRIBE movimientos").fetchall())
    estado.tamano_archivo_bytes = config.DATA_PATH.stat().st_size
    estado.perfil_columnas = _perfil_columnas(con, ruta)
    estado.perfil_logico = _perfil_logico(con, "movimientos", estado.filas)

    _montar_glosas(con)

    estado.tiempo_arranque_ms = (time.perf_counter() - t0) * 1000
    estado.listo = True

    _con = con
    return estado


def _montar_glosas(con: duckdb.DuckDBPyConnection) -> None:
    """
    El indice vectorial es opcional: si no se construyo, el resto del servicio
    funciona igual y la busqueda queda deshabilitada.
    """
    if not config.GLOSAS_PATH.exists():
        return
    meta = config.GLOSAS_PATH.with_suffix(".meta")
    if meta.exists():
        proveedor, dim = meta.read_text().split()
        estado.embed_proveedor, estado.embed_dim = proveedor, int(dim)
    else:
        estado.embed_dim = con.execute(
            f"SELECT len(vector) FROM read_parquet('{config.GLOSAS_PATH}') LIMIT 1"
        ).fetchone()[0]

    # Parquet devuelve FLOAT[]; array_cosine_similarity necesita el tamano fijo.
    con.execute(
        f"""
        CREATE OR REPLACE VIEW glosas AS
        SELECT glosa, n_movimientos, neto,
               vector::FLOAT[{estado.embed_dim}] AS vector
        FROM read_parquet('{config.GLOSAS_PATH}')
        """
    )
    estado.glosas = con.execute("SELECT count(*) FROM glosas").fetchone()[0]
    estado.busqueda_lista = True


def buscar(texto: str, k: int = 8) -> dict[str, Any]:
    """
    Busca glosas parecidas de dos formas, para poder compararlas.

    LIKE encuentra subcadenas exactas. El coseno encuentra vecinos en el espacio
    de vectores, que es lo que rescata las abreviaturas y los truncados.
    """
    if _con is None or not estado.busqueda_lista:
        raise RuntimeError("El indice de glosas no esta construido.")

    from .embeddings import vector_consulta

    k = max(1, min(k, 25))
    cursor = _con.cursor()
    try:
        t0 = time.perf_counter()
        vector = vector_consulta(texto, estado.embed_proveedor).tolist()
        ms_embed = (time.perf_counter() - t0) * 1000

        t1 = time.perf_counter()
        vecinos = cursor.execute(
            f"""
            SELECT glosa, n_movimientos,
                   array_cosine_similarity(vector, ?::FLOAT[{estado.embed_dim}])::DOUBLE AS similitud
            FROM glosas
            ORDER BY similitud DESC
            LIMIT {k}
            """,
            [vector],
        ).fetchall()
        ms_busqueda = (time.perf_counter() - t1) * 1000

        t2 = time.perf_counter()
        exactas = cursor.execute(
            """
            SELECT glosa, n_movimientos
            FROM glosas
            WHERE glosa ILIKE '%' || ? || '%'
            ORDER BY n_movimientos DESC
            """,
            [texto],
        ).fetchall()
        ms_like = (time.perf_counter() - t2) * 1000
    finally:
        cursor.close()

    return {
        "consulta": texto,
        "proveedor": estado.embed_proveedor,
        "dimensiones": estado.embed_dim,
        "glosas_indexadas": estado.glosas,
        "vectorial": [
            {"glosa": g, "movimientos": n, "similitud": round(s, 3)}
            for g, n, s in vecinos
        ],
        "like": [{"glosa": g, "movimientos": n} for g, n in exactas],
        "ms_vector_consulta": round(ms_embed, 1),
        "ms_busqueda": round(ms_busqueda, 1),
        "ms_like": round(ms_like, 1),
    }


def validar(sql: str) -> str:
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise ConsultaRechazada("La consulta esta vacia.")
    if ";" in sql:
        raise ConsultaRechazada("Una consulta por vez: saca el punto y coma.")
    if not re.match(r"^\s*(select|with|describe|summarize|explain)\b", sql, re.I):
        raise ConsultaRechazada("Solo lectura: la consulta debe empezar con SELECT o WITH.")
    if (m := _PROHIBIDO.search(sql)) :
        raise ConsultaRechazada(f"'{m.group(0).upper()}' no esta permitido en este servicio.")
    return sql


def ejecutar(sql: str, limite: int | None = None) -> dict[str, Any]:
    if _con is None:
        raise RuntimeError("El servicio todavia no cargo el backup.")

    sql = validar(sql)
    limite = min(limite or config.MAX_ROWS_RESPONSE, config.MAX_ROWS_RESPONSE)

    cursor = _con.cursor()
    try:
        t0 = time.perf_counter()
        resultado = cursor.execute(f"SELECT * FROM ({sql}) LIMIT {limite}")
        filas = resultado.fetchall()
        ms = (time.perf_counter() - t0) * 1000
        columnas = [d[0] for d in resultado.description]
    finally:
        cursor.close()

    return {
        "columnas": columnas,
        "filas": [_serializar(f) for f in filas],
        "n_filas": len(filas),
        "truncado": len(filas) >= limite,
        "ms": round(ms, 1),
        "filas_escaneadas": estado.filas,
    }


def costo_estimado(sql: str) -> dict[str, Any]:
    """
    Cuanto cobraria BigQuery on-demand por la misma consulta.

    Es una ESTIMACION calculada localmente: no se ejecuta nada en BigQuery.
    BigQuery factura por el tamano logico de las columnas que la consulta
    escanea, no por el tamano comprimido en disco, asi que el calculo usa el
    ancho de cada tipo por la cantidad de filas.

    El principio de fondo es el mismo que hace rapido a DuckDB: solo se toca lo
    que la consulta pide. La diferencia es quien te pasa la boleta.
    """
    if not estado.perfil_logico:
        return {"disponible": False}

    sql_low = sql.lower()
    tocadas = {
        col: b
        for col, b in estado.perfil_logico.items()
        if re.search(rf"\b{re.escape(col.lower())}\b", sql_low)
    }
    # 'SELECT *' lee todo. 'count(*)' no lee ninguna columna: Parquet ya guarda
    # el conteo en sus metadatos, y BigQuery tampoco cobra por eso.
    if re.search(r"select\s+\*|\w+\.\*", sql_low):
        tocadas = estado.perfil_logico

    bytes_ = sum(tocadas.values())
    usd = bytes_ / 1024**4 * config.BQ_USD_PER_TIB
    comprimidos = sum(estado.perfil_columnas.get(c, 0) for c in tocadas)
    return {
        "disponible": True,
        "es_estimacion": True,
        "columnas_tocadas": sorted(tocadas),
        "columnas_totales": len(estado.perfil_logico),
        "bytes_escaneados": bytes_,
        "bytes_comprimidos": comprimidos,
        "usd": round(usd, 4),
        "clp": round(usd * config.USD_CLP),
        "usd_por_tib": config.BQ_USD_PER_TIB,
    }


def _serializar(fila: tuple) -> list:
    salida = []
    for v in fila:
        if hasattr(v, "isoformat"):
            salida.append(v.isoformat())
        elif isinstance(v, (bytes, bytearray)):
            salida.append(v.decode("utf-8", "replace"))
        elif v is not None and not isinstance(v, (int, float, str, bool)):
            salida.append(str(v))
        else:
            salida.append(v)
    return salida
