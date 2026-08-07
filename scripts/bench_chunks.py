"""
pyarrow con iter_batches y acumuladores a mano, contra DuckDB.

Dos preguntas distintas a proposito:
  1. sum + count por canal      -> distributiva: los parciales se combinan solos
  2. mediana del monto por canal -> holistica: no hay parcial que combine
"""

import json
import resource
import subprocess
import sys
import time

RUTA = "data/movimientos.parquet"

# ── 1. distributiva: sum y count ─────────────────────────────────
ARROW_SUMA = """
import pyarrow.parquet as pq, resource, json, collections
pf = pq.ParquetFile("%s")
suma, cuenta = collections.defaultdict(int), collections.defaultdict(int)
for lote in pf.iter_batches(batch_size=200_000, columns=["canal","monto"]):
    canal = lote.column("canal").to_pylist()
    monto = lote.column("monto").to_pylist()
    for c, m in zip(canal, monto):
        suma[c] += m
        cuenta[c] += 1
print("__R__" + json.dumps({"grupos": len(suma),
    "ram": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}))
""" % RUTA

# la version que un ingeniero con oficio escribiria: agregar por lote en Arrow,
# no fila por fila en Python
ARROW_SUMA_RAPIDA = """
import pyarrow.parquet as pq, pyarrow.compute as pc, pyarrow as pa
import resource, json, collections
pf = pq.ParquetFile("%s")
suma, cuenta = collections.defaultdict(int), collections.defaultdict(int)
for lote in pf.iter_batches(batch_size=200_000, columns=["canal","monto"]):
    t = pa.Table.from_batches([lote])
    parcial = t.group_by("canal").aggregate([("monto","sum"),("monto","count")])
    for c, s, n in zip(parcial.column("canal").to_pylist(),
                       parcial.column("monto_sum").to_pylist(),
                       parcial.column("monto_count").to_pylist()):
        suma[c] += s
        cuenta[c] += n
print("__R__" + json.dumps({"grupos": len(suma),
    "ram": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}))
""" % RUTA

DUCK_SUMA = """
import duckdb, resource, json
r = duckdb.sql('''SELECT canal, sum(monto), count(*)
                  FROM read_parquet("%s") GROUP BY canal''').fetchall()
print("__R__" + json.dumps({"grupos": len(r),
    "ram": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}))
""" % RUTA

# ── 2. holistica: mediana ────────────────────────────────────────
ARROW_MEDIANA = """
import pyarrow.parquet as pq, resource, json, collections, statistics
pf = pq.ParquetFile("%s")
# no hay parcial que combine: hay que guardar TODOS los valores de cada grupo
acum = collections.defaultdict(list)
for lote in pf.iter_batches(batch_size=200_000, columns=["canal","monto"]):
    canal = lote.column("canal").to_pylist()
    monto = lote.column("monto").to_pylist()
    for c, m in zip(canal, monto):
        acum[c].append(m)
r = {c: statistics.median(v) for c, v in acum.items()}
print("__R__" + json.dumps({"grupos": len(r),
    "ram": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}))
""" % RUTA

DUCK_MEDIANA = """
import duckdb, resource, json
r = duckdb.sql('''SELECT canal, median(monto)
                  FROM read_parquet("%s") GROUP BY canal''').fetchall()
print("__R__" + json.dumps({"grupos": len(r),
    "ram": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}))
""" % RUTA


def correr(nombre, codigo):
    t0 = time.perf_counter()
    p = subprocess.run([sys.executable, "-c", codigo], capture_output=True, text=True)
    seg = time.perf_counter() - t0
    ram = None
    for l in (p.stdout or "").splitlines():
        if l.startswith("__R__"):
            ram = json.loads(l[5:])["ram"]
    if ram is None:
        causa = "sin memoria" if p.returncode in (-9, 137) else (p.stderr or "").strip()[-90:]
        print(f"    {nombre:<44}  MURIO  {causa}")
        return
    print(f"    {nombre:<44} {seg:7.2f} s   {ram:>7,.0f} MB")


import duckdb
from pathlib import Path

_p = Path(RUTA)
if not _p.exists():
    sys.exit(f"no existe {RUTA}. Corre: python scripts/generate_data.py")
_filas = duckdb.sql(f"SELECT count(*) FROM read_parquet('{RUTA}')").fetchone()[0]
print(f"\n  MISMO ARCHIVO: {_filas:,} filas · {_p.stat().st_size / 1024**3:.2f} GB\n")
print("  1. sum + count por canal   (distributiva: los parciales se combinan)")
correr("pyarrow chunks, loop en Python", ARROW_SUMA)
correr("pyarrow chunks, agregando por lote", ARROW_SUMA_RAPIDA)
correr("DuckDB", DUCK_SUMA)

print("\n  2. mediana por canal   (holistica: no hay parcial que combine)")
correr("pyarrow chunks, acumulando todo", ARROW_MEDIANA)
correr("DuckDB", DUCK_MEDIANA)
print()
