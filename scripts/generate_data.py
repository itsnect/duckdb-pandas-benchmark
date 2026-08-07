"""
Genera un backup sintetico de movimientos contables, con la forma en que salen
de una base de datos legacy: fechas codificadas como entero, montos enteros,
codigos cortos.

Escribe Parquet por chunks para no cargar nada completo en memoria.

    python scripts/generate_data.py                 # 100.000.000 filas
    ROWS=5000000 python scripts/generate_data.py    # version rapida para probar
"""

import os
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ROWS = int(os.getenv("ROWS", 100_000_000))
CHUNK = int(os.getenv("CHUNK", 2_000_000))
OUT = Path(os.getenv("DATA_PATH", "data/movimientos.parquet"))
SEED = int(os.getenv("SEED", 42))

CANALES = ["ATM", "WEB", "APP", "CAJA", "POS", "TEF"]
MONEDAS = ["CLP", "USD"]
TIPOS = ["CARGO", "ABONO"]
# Un sistema viejo no guarda glosas limpias. Guarda lo que cabia en el campo,
# con abreviaturas distintas segun el ano, el sistema origen y quien lo tipeo.
# Cada tupla es (concepto, variantes que conviven en el mismo backup).
GLOSAS_POR_CONCEPTO = [
    ("transferencia", [
        "TRANSFERENCIA ELECTRONICA", "TRANSF ELECTRONICA", "TRANSFER ELECTRON",
        "TRANSFERENC ELEC", "TEF ENVIADA", "TRANSF ELEC TERCEROS",
    ]),
    ("giro_cajero", [
        "GIRO CAJERO AUTOMATICO", "GIRO CAJERO AUTOM", "GIRO CAJERO",
        "GIRO EFECTIVO CAJERO", "GIRO EFVO CAJERO AUT",
    ]),
    ("pago_tarjeta", [
        "PAGO TARJETA CREDITO", "PAGO TARJ CREDITO", "PAGO TARJETA CRED",
        "PGO TARJ CRED", "PAGO T CREDITO",
    ]),
    ("remuneracion", [
        "ABONO REMUNERACION", "ABONO REMUNERAC", "ABONO SUELDO",
        "ABONO REMUN MENSUAL", "DEPOSITO REMUNERACION",
    ]),
    ("servicios", [
        "PAGO CUENTA SERVICIOS", "PAGO CTA SERVICIOS", "PAGO SERVICIOS BASICOS",
        "PAGO CTAS SERV", "PAGO SERV BASICOS",
    ]),
    ("comision", [
        "COMISION MANTENCION", "COMIS MANTENCION", "COMISION MANT CUENTA",
        "COM MANTENCION MENS", "COMISION ADMINISTRAC",
    ]),
    ("deposito", [
        "DEPOSITO EFECTIVO", "DEPOSITO EFVO", "DEPOSITO EN EFECTIVO",
        "DEP EFECTIVO CAJA", "DEPOSITO CAJA",
    ]),
    ("seguro", [
        "CARGO AUTOMATICO SEGURO", "CARGO AUTOM SEGURO", "CARGO SEGURO DESGRAVAMEN",
        "CGO AUTOM SEGURO", "DESCUENTO SEGURO",
    ]),
    ("reversa", [
        "REVERSA MOVIMIENTO", "REVERSA MOVIM", "REVERSO OPERACION",
        "ANULACION MOVIMIENTO", "REV MOVIMIENTO",
    ]),
    ("interes", [
        "INTERES CUENTA AHORRO", "INTERES CTA AHORRO", "ABONO INTERESES",
        "INT CUENTA AHORRO", "INTERESES GANADOS",
    ]),
]

GLOSAS = [g for _, variantes in GLOSAS_POR_CONCEPTO for g in variantes]
CONCEPTO_DE_GLOSA = {
    g: concepto for concepto, variantes in GLOSAS_POR_CONCEPTO for g in variantes
}

SCHEMA = pa.schema(
    [
        ("id_movimiento", pa.int64()),
        ("fecha_codificada", pa.int32()),   # entero con digito de siglo: 1YYMMDD
        ("hora_hhmmss", pa.int32()),
        ("num_cuenta", pa.int64()),
        ("rut_cliente", pa.int32()),
        ("cod_sucursal", pa.int16()),
        ("canal", pa.dictionary(pa.int8(), pa.string())),
        ("cod_moneda", pa.dictionary(pa.int8(), pa.string())),
        ("tipo_movimiento", pa.dictionary(pa.int8(), pa.string())),
        ("monto", pa.int64()),
        ("saldo_posterior", pa.int64()),
        ("glosa", pa.dictionary(pa.int8(), pa.string())),
    ]
)


def to_cyymmdd(year: np.ndarray, month: np.ndarray, day: np.ndarray) -> np.ndarray:
    """
    Un digito de siglo + YYMMDD, en un solo entero.
    1 = 20xx, 0 = 19xx. Fue una solucion comun para el Y2K: en vez de ampliar el
    campo a cuatro digitos de ano, se agrego un digito adelante. Por eso un
    backup viejo mal leido convierte 2003 en 1903.
    """
    siglo = np.where(year >= 2000, 1, 0)
    yy = year % 100
    return (siglo * 1_000_000 + yy * 10_000 + month * 100 + day).astype(np.int32)


def chunk_arrays(rng, n, offset):
    year = rng.integers(2019, 2027, n)
    month = rng.integers(1, 13, n)
    day = rng.integers(1, 29, n)

    canal_idx = rng.integers(0, len(CANALES), n).astype(np.int8)
    # 97% CLP: el peso de la moneda local es realista y hace que los filtros importen
    moneda_idx = (rng.random(n) > 0.97).astype(np.int8)
    tipo_idx = rng.integers(0, 2, n).astype(np.int8)
    glosa_idx = rng.integers(0, len(GLOSAS), n).astype(np.int8)

    # montos con cola larga: muchos chicos, pocos grandes
    monto = (np.exp(rng.normal(9.5, 1.6, n)) + 500).astype(np.int64)
    signo = np.where(tipo_idx == 0, -1, 1)

    return {
        "id_movimiento": np.arange(offset, offset + n, dtype=np.int64),
        "fecha_codificada": to_cyymmdd(year, month, day),
        "hora_hhmmss": (
            rng.integers(0, 24, n) * 10_000
            + rng.integers(0, 60, n) * 100
            + rng.integers(0, 60, n)
        ).astype(np.int32),
        "num_cuenta": rng.integers(1_000_000_0, 9_999_999_9, n, dtype=np.int64),
        "rut_cliente": rng.integers(5_000_000, 26_000_000, n).astype(np.int32),
        "cod_sucursal": rng.integers(1, 421, n).astype(np.int16),
        "canal": (CANALES, canal_idx),
        "cod_moneda": (MONEDAS, moneda_idx),
        "tipo_movimiento": (TIPOS, tipo_idx),
        "monto": monto * signo,
        "saldo_posterior": (rng.integers(0, 40_000_000, n) + monto).astype(np.int64),
        "glosa": (GLOSAS, glosa_idx),
    }


def to_table(cols: dict) -> pa.Table:
    arrays = []
    for field in SCHEMA:
        value = cols[field.name]
        if isinstance(value, tuple):
            categories, indices = value
            arrays.append(
                pa.DictionaryArray.from_arrays(
                    pa.array(indices, type=pa.int8()), pa.array(categories)
                )
            )
        else:
            arrays.append(pa.array(value, type=field.type))
    return pa.Table.from_arrays(arrays, schema=SCHEMA)


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        print(f"ya existe {OUT} — borralo si quieres regenerarlo")
        return

    rng = np.random.default_rng(SEED)
    started = time.perf_counter()
    written = 0

    writer = pq.ParquetWriter(
        OUT,
        SCHEMA,
        compression="zstd",
        compression_level=3,
        use_dictionary=True,
    )
    try:
        while written < ROWS:
            n = min(CHUNK, ROWS - written)
            writer.write_table(to_table(chunk_arrays(rng, n, written)), row_group_size=n)
            written += n
            pct = written / ROWS * 100
            elapsed = time.perf_counter() - started
            sys.stdout.write(
                f"\r  {written:>13,} / {ROWS:,} filas  ({pct:5.1f}%)  {elapsed:6.1f}s"
            )
            sys.stdout.flush()
    finally:
        writer.close()

    size_gb = OUT.stat().st_size / 1024**3
    print(
        f"\n\nlisto: {OUT}"
        f"\n  filas    {ROWS:,}"
        f"\n  tamano   {size_gb:.2f} GB"
        f"\n  tiempo   {time.perf_counter() - started:.1f}s"
    )


if __name__ == "__main__":
    main()
