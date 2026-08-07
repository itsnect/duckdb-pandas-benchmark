"""
Construye el indice vectorial de glosas a partir del backup.

Saca las glosas distintas del Parquet, las vectoriza y las guarda en
data/glosas.parquet con el vector como FLOAT[D] nativo de DuckDB.

    python scripts/build_embeddings.py
    python scripts/build_embeddings.py --proveedor vertex
"""

import argparse
import os
import sys
import time
from pathlib import Path

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.embeddings import construir  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("DATA_PATH", RAIZ / "data/movimientos.parquet"))
SALIDA = Path(os.getenv("GLOSAS_PATH", RAIZ / "data/glosas.parquet"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--proveedor", default=os.getenv("EMBED_PROVIDER", "hash"))
    args = ap.parse_args()

    if not DATA.exists():
        sys.exit(f"no existe {DATA}. Corre primero: python scripts/generate_data.py")

    con = duckdb.connect()
    filas = con.execute(
        f"""
        SELECT glosa, count(*)::BIGINT AS n_movimientos, sum(monto)::BIGINT AS neto
        FROM read_parquet('{DATA}')
        GROUP BY glosa
        ORDER BY n_movimientos DESC
        """
    ).fetchall()

    glosas = [f[0] for f in filas]
    print(f"  {len(glosas)} glosas distintas · proveedor '{args.proveedor}'")

    t0 = time.perf_counter()
    vectores = construir(glosas, args.proveedor)
    dim = vectores.shape[1]
    print(f"  vectores de {dim} dimensiones en {time.perf_counter() - t0:.2f}s")

    tabla = pa.table(
        {
            "glosa": pa.array(glosas),
            "n_movimientos": pa.array([f[1] for f in filas], pa.int64()),
            "neto": pa.array([f[2] for f in filas], pa.int64()),
            "vector": pa.FixedSizeListArray.from_arrays(
                pa.array(vectores.reshape(-1).astype(np.float32), pa.float32()), dim
            ),
        }
    )
    SALIDA.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(tabla, SALIDA, compression="zstd")

    meta = SALIDA.with_suffix(".meta")
    meta.write_text(f"{args.proveedor}\n{dim}\n")
    print(f"  listo: {SALIDA}  ({SALIDA.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
