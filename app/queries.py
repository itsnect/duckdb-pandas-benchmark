"""
Consultas de la consola. Cada una existe para mostrar una cosa distinta:
que el filtro es barato, que agrupar 100 millones de filas es rapido,
o que las fechas del sistema origen vienen codificadas como entero.
"""

PRESETS = [
    {
        "id": "conteo",
        "titulo": "Cuantos movimientos hay",
        "nota": "Parquet guarda el conteo en sus metadatos: no lee ni una fila.",
        "sql": "SELECT count(*) AS movimientos FROM movimientos",
    },
    {
        "id": "por_canal",
        "titulo": "Neto por canal",
        "nota": "Agrupa el backup completo leyendo solo 3 de 12 columnas.",
        "sql": """SELECT
    canal,
    count(*)                        AS movimientos,
    sum(monto)                      AS neto,
    round(avg(abs(monto)))          AS ticket_promedio
FROM movimientos
GROUP BY canal
ORDER BY movimientos DESC""",
    },
    {
        "id": "fechas",
        "titulo": "Fechas como vienen del origen",
        "nota": "1250603 no es un numero: es 1 de siglo + 25 + 06 + 03.",
        "sql": """SELECT
    fecha_codificada                   AS crudo_origen,
    fecha_legacy(fecha_codificada)       AS fecha,
    canal,
    monto
FROM movimientos
LIMIT 20""",
    },
    {
        "id": "siglo",
        "titulo": "El bug del digito de siglo",
        "nota": "Si el backup pierde el primer digito, 2003 se lee como 1903.",
        "sql": """SELECT
    1031225                         AS con_siglo,
    fecha_legacy(1031225)             AS se_lee_como,
    31225                           AS sin_siglo,
    fecha_legacy(31225)               AS se_lee_como_2""",
    },
    {
        "id": "mes",
        "titulo": "Movimientos por mes",
        "nota": "Decodifica la fecha de cada fila y agrupa. Sigue en milisegundos.",
        "sql": """SELECT
    date_trunc('month', fecha_legacy(fecha_codificada)) AS mes,
    count(*)                                       AS movimientos,
    sum(monto)                                     AS neto
FROM movimientos
GROUP BY mes
ORDER BY mes""",
    },
    {
        "id": "sucursales",
        "titulo": "Top 10 sucursales por monto cargado",
        "nota": "Filtra, agrupa y ordena sin indices ni tuning.",
        "sql": """SELECT
    cod_sucursal,
    count(*)                        AS cargos,
    sum(abs(monto))                 AS total_cargado
FROM movimientos
WHERE tipo_movimiento = 'CARGO'
GROUP BY cod_sucursal
ORDER BY total_cargado DESC
LIMIT 10""",
    },
    {
        "id": "cuenta",
        "titulo": "Cartola de una cuenta",
        "nota": "El caso real: buscar una aguja en el pajar sin indice.",
        "sql": """SELECT
    fecha_legacy(fecha_codificada)       AS fecha,
    tipo_movimiento,
    canal,
    glosa,
    monto,
    saldo_posterior
FROM movimientos
WHERE num_cuenta = (SELECT num_cuenta FROM movimientos LIMIT 1)
ORDER BY fecha_codificada DESC, hora_hhmmss DESC
LIMIT 50""",
    },
    {
        "id": "dolares",
        "titulo": "Movimientos en dolares sobre el promedio",
        "nota": "Subconsulta sobre el backup entero, dos veces, sin materializar nada.",
        "sql": """SELECT
    fecha_legacy(fecha_codificada)       AS fecha,
    canal,
    monto
FROM movimientos
WHERE cod_moneda = 'USD'
  AND abs(monto) > (SELECT avg(abs(monto)) FROM movimientos WHERE cod_moneda = 'USD')
ORDER BY abs(monto) DESC
LIMIT 25""",
    },
]

PRESETS_POR_ID = {p["id"]: p for p in PRESETS}
