"""
La carrera. Misma pregunta, tres formas de responderla.

Cada competidor corre en su propio proceso: si pandas se come la RAM y el
kernel lo mata, el resto de la carrera sigue y queda registrado que murio.

    python scripts/benchmark.py
    python scripts/benchmark.py --solo duckdb
    python scripts/benchmark.py --bq-bytes 1400000000   # bytes reales de tu dry run
"""

import argparse
import json
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("DATA_PATH", RAIZ / "data/movimientos.parquet"))
BQ_USD_PER_TIB = float(os.getenv("BQ_USD_PER_TIB", 6.25))

PREGUNTA = "neto y ticket promedio por canal, sobre el backup completo"

SQL = """
SELECT canal,
       count(*)               AS movimientos,
       sum(monto)             AS neto,
       round(avg(abs(monto))) AS ticket_promedio
FROM read_parquet('{ruta}')
GROUP BY canal
ORDER BY movimientos DESC
"""

_REPORTA = """
import resource, json, sys
def reportar(n):
    print("__RES__" + json.dumps({
        "grupos": n,
        "pico_ram_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
    }))
"""

HIJO_PANDAS = _REPORTA + """
import pandas as pd
df = pd.read_parquet(sys.argv[1], columns=["canal","monto"])
reportar(len(df.groupby("canal")["monto"].agg(["count","sum"])))
"""

HIJO_PANDAS_COMPLETO = _REPORTA + """
import pandas as pd
df = pd.read_parquet(sys.argv[1])          # sin columns=: como lo escribe casi todo el mundo
reportar(len(df.groupby("canal")["monto"].agg(["count","sum"])))
"""

HIJO_DUCKDB = _REPORTA + """
import duckdb
reportar(len(duckdb.sql(sys.argv[2]).fetchall()))
"""


def correr_hijo(codigo: str, args: list[str]) -> dict:
    """
    Corre el competidor aislado. Cada hijo mide su propio pico de RSS y lo
    reporta antes de salir; si lo mata el kernel no reporta nada, y eso
    tambien es un resultado.
    """
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-c", codigo, *args], capture_output=True, text=True
    )
    segundos = time.perf_counter() - t0

    pico_mb = None
    for linea in (proc.stdout or "").splitlines():
        if linea.startswith("__RES__"):
            pico_mb = json.loads(linea[7:])["pico_ram_mb"]

    return {
        "ok": proc.returncode == 0 and pico_mb is not None,
        "codigo_salida": proc.returncode,
        "segundos": segundos,
        "pico_ram_mb": round(pico_mb, 1) if pico_mb else None,
        "error": (proc.stderr or "").strip().splitlines()[-1] if proc.returncode else "",
    }


def bytes_columnas(ruta: Path, columnas: set[str]) -> int:
    """
    Tamano LOGICO de esas columnas, que es lo que factura BigQuery on-demand.
    No es el tamano comprimido en disco: para enteros son 8 bytes por fila
    independiente de como quede comprimido el Parquet.
    """
    import duckdb

    filas = duckdb.sql(f"SELECT count(*) FROM read_parquet('{ruta}')").fetchone()[0]
    total = 0
    for nombre, tipo, *_ in duckdb.sql(
        f"DESCRIBE SELECT * FROM read_parquet('{ruta}')"
    ).fetchall():
        if nombre not in columnas:
            continue
        t = tipo.upper()
        if t.startswith("VARCHAR"):
            largo = duckdb.sql(
                f"""SELECT avg(strlen("{nombre}")) FROM (
                      SELECT * FROM read_parquet('{ruta}') USING SAMPLE 20000 ROWS)"""
            ).fetchone()[0] or 0
            total += int((2 + largo) * filas)
        elif t in ("BOOLEAN",):
            total += filas
        else:
            total += 8 * filas
    return total


def barra(valor: float, maximo: float, ancho: int = 34) -> str:
    if maximo <= 0:
        return ""
    n = max(1, round(valor / maximo * ancho))
    return "\u2588" * n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--solo", choices=["pandas", "pandas-completo", "duckdb"])
    ap.add_argument("--bq-bytes", type=int, help="bytes facturados reales de un dry run")
    args = ap.parse_args()

    if not DATA.exists():
        sys.exit(f"no existe {DATA}. Corre: python scripts/generate_data.py")

    tamano_gb = DATA.stat().st_size / 1024**3
    filas = None
    try:
        import duckdb

        filas = duckdb.sql(f"SELECT count(*) FROM read_parquet('{DATA}')").fetchone()[0]
    except Exception:
        pass

    print()
    print("  LA CARRERA")
    print(f"  pregunta   {PREGUNTA}")
    print(f"  archivo    {DATA.name} · {tamano_gb:.2f} GB" + (f" · {filas:,} filas" if filas else ""))
    print("  " + "\u2500" * 62)

    competidores = [
        ("pandas (todas las columnas)", "pandas-completo", HIJO_PANDAS_COMPLETO, [str(DATA)]),
        ("pandas (solo 2 columnas)", "pandas", HIJO_PANDAS, [str(DATA)]),
        ("DuckDB", "duckdb", HIJO_DUCKDB, [str(DATA), SQL.format(ruta=DATA)]),
    ]

    resultados = []
    for etiqueta, clave, codigo, argv in competidores:
        if args.solo and args.solo != clave:
            continue
        print(f"\n  {etiqueta}")
        sys.stdout.write("    corriendo... ")
        sys.stdout.flush()
        r = correr_hijo(codigo, argv)
        r["etiqueta"] = etiqueta
        resultados.append(r)

        if r["ok"]:
            print(f"\r    {r['segundos']:7.2f} s   ·   RAM maxima {r['pico_ram_mb']:>8,.0f} MB")
        else:
            causa = "lo mato el kernel por memoria" if r["codigo_salida"] in (-9, 137) else r["error"][:80]
            print(f"\r    MURIO despues de {r['segundos']:.1f} s   ·   {causa}")

    # ── costo que habria cobrado BigQuery ────────────────────────
    print("\n  " + "\u2500" * 62)
    try:
        bq_bytes = args.bq_bytes or bytes_columnas(DATA, {"canal", "monto"})
        usd = bq_bytes / 1024**4 * BQ_USD_PER_TIB
        fuente = "dry run real" if args.bq_bytes else "ESTIMADO, no se ejecuto nada en BigQuery"
        print(f"\n  BigQuery on-demand   ({fuente})")
        print(f"    escanea    {bq_bytes / 1024**2:,.0f} MB logicos de las columnas canal, monto")
        print(f"    cobra      ${usd:.4f} USD   ({BQ_USD_PER_TIB} USD por TiB)")
        print(f"    tiempo     depende de la nube, no de tu maquina")
        print(f"\n    Se factura el tamano logico de cada columna (8 bytes por entero y")
        print(f"    por fila), no el comprimido en disco. Si tienes cuenta, pasa los")
        print(f"    bytes reales de un dry run con --bq-bytes.")
    except Exception as e:
        print(f"\n  (no se pudo estimar el costo de BigQuery: {e})")

    # ── tabla final para la camara ───────────────────────────────
    vivos = [r for r in resultados if r["ok"]]
    if vivos:
        peor = max(r["segundos"] for r in vivos)
        print("\n  " + "\u2500" * 62)
        print("\n  RESULTADO\n")
        print(f"    {'':<30} {'tiempo':>8}  {'RAM':>9}")
        for r in resultados:
            if r["ok"]:
                print(
                    f"    {r['etiqueta']:<30} {r['segundos']:7.2f}s"
                    f" {r['pico_ram_mb']:>8,.0f}MB  {barra(r['segundos'], peor, 22)}"
                )
            else:
                print(f"    {r['etiqueta']:<30}    murio     ---   sin memoria")
        rapido = min(vivos, key=lambda r: r["segundos"])
        print(f"\n    gana {rapido['etiqueta']} con {rapido['segundos']:.2f} s"
              f" y {rapido['pico_ram_mb']:,.0f} MB de RAM\n")

    salida = RAIZ / "data" / "benchmark.json"
    salida.write_text(json.dumps({"pregunta": PREGUNTA, "resultados": resultados}, indent=2))
    print(f"  detalle en {salida.relative_to(RAIZ)}\n")


if __name__ == "__main__":
    main()
