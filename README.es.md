# Consultar un backup de 100 millones de filas sin base de datos

*[Read this in English](README.md)*

Una organización guarda décadas de backups de bases de datos. Alguien necesita
hacerles preguntas: qué pasó por esta cuenta, cuánto se movió por cada canal en
marzo. La respuesta por defecto es levantar un warehouse, cargar los archivos y
pagarlo para siempre — por datos que casi nadie toca.

Esta es la otra respuesta: un servicio chico que consulta los backups donde ya
están, con **DuckDB**, y responde en milisegundos. Sin servidor de base de datos,
sin cluster, sin proceso de ingesta.

![demo](docs/demo.gif)

---

## La carrera

La misma pregunta — neto y ticket promedio por canal — contra el mismo Parquet de
5.000.000 de filas. Cada competidor corre en su propio proceso: si uno se queda
sin memoria, el benchmark sobrevive para contarlo.

| | tiempo | RAM máxima |
|---|---:|---:|
| pandas, todas las columnas | 4,05 s | 717 MB |
| pandas, solo las 2 que necesita | 0,66 s | 286 MB |
| **DuckDB** | **0,23 s** | **62 MB** |

Se reproduce con `make carrera`.

Hay dos cosas que vale la pena leer dos veces. La primera: buena parte del
problema de pandas es cómo lo escribimos — `read_parquet` sin `columns=` se trae
las doce columnas. La segunda: aun escribiéndolo bien, sigue perdiendo en tiempo
*y* en memoria, porque DuckDB nunca materializa el archivo. Procesa por bloques y
lee solo las columnas que aparecen en tu consulta.

Lleva eso a 100 millones de filas y pandas necesita unos 14 GB para sostener lo
que cargó. DuckDB se queda plano, porque no hay nada que sostener.

El benchmark también imprime cuánto habría cobrado BigQuery on-demand por la
consulta idéntica. BigQuery factura por los bytes de las columnas que escanea: el
mismo principio columnar que hace rápido a DuckDB. La idea es la misma; uno de
los dos te manda la boleta.

**Ese número es una estimación calculada localmente.** No se ejecuta nada en
BigQuery y no necesitas cuenta. Sigue la regla de facturación de BigQuery: el
tamaño *lógico* de las columnas escaneadas — 8 bytes por entero y por fila, sin
importar cuánto comprima el Parquet en disco. Eso suele ser unas tres veces el
tamaño comprimido, así que estimar desde el peso del archivo subestimaría la
boleta. Si tienes cuenta, pasa los bytes reales de un dry run con `--bq-bytes`.

---

## Sobre el argumento "usa chunks"

Leer el Parquet por lotes y llevar tus propios acumuladores funciona. `make
chunks` lo mide honestamente contra DuckDB sobre el mismo archivo:

**Suma y conteo por canal** — agregacion distributiva, donde los parciales se
combinan solos:

| | tiempo | RAM maxima |
|---|---:|---:|
| pyarrow por lotes, loop en Python | 9,5 s | 143 MB |
| pyarrow por lotes, agregando por lote | 0,68 s | 162 MB |
| DuckDB | 0,24 s | 61 MB |

Bien escrito, el chunking es competitivo de verdad. Esa fila del medio es la
respuesta a quien diga que la comparacion era injusta.

**Mediana por canal** — agregacion holistica, donde ningun parcial combina:

| | tiempo | RAM maxima |
|---|---:|---:|
| pyarrow por lotes, acumulando todo | 12,1 s | 327 MB |
| DuckDB | 0,32 s | 99 MB |

Aca es donde el enfoque se queda sin camino. `sum`, `count`, `min` y `max` se
combinan entre lotes gratis. `avg` necesita dos acumuladores en vez de uno. Pero
mediana, percentiles y count distinct no tienen forma parcial: hay que guardar
todos los valores, y la memoria que ahorraste al chunkear vuelve entera.

Esa es la linea real. No es "pandas es lento" — es que agregaciones sobreviven a
que las cortes en pedazos, y quien escribe el codigo que las vuelve a juntar.

---

## Levantarlo

```bash
docker compose up
```

El primer arranque genera el backup (100M de filas, ~2,2 GB, unos tres minutos)
en un volumen, y después sirve la consola en **http://localhost:8000**. Los
arranques siguientes van directo a servir.

Más chico y más rápido:

```bash
ROWS=5000000 docker compose up
```

Si `docker compose up` reclama un error de permisos con `entrypoint.sh`, es que
el archivo perdio el bit de ejecucion al descomprimirse:

```bash
chmod +x entrypoint.sh
```

Sin Docker:

```bash
pip install -r requirements.txt
python scripts/generate_data.py     # ROWS=5000000 para una version rapida
python scripts/build_embeddings.py
uvicorn app.main:app --port 8000
```

O con los atajos:

```bash
make demo          # 5M de filas, vectores y consola de una
make datos         # el backup completo de 100M
make carrera       # el benchmark
make chunks        # pyarrow por lotes contra DuckDB
```

---

## La consola

Una sola página. Eliges una consulta a la izquierda o escribes la tuya, y el
tiempo de respuesta aparece al centro en el tamaño que se merece.

La barra lateral lista cada columna con su peso comprimido y marca en oliva las
que tu consulta leyó de verdad. Ese panel es la explicación completa: una
consulta que toca dos de doce columnas lee una fracción del archivo, y por eso
responde en milisegundos sin llenar la memoria.

Todo es de solo lectura. `INSERT`, `DROP`, `COPY`, `ATTACH` y varias sentencias
juntas se rechazan antes de llegar a DuckDB.

---

## El detalle de las fechas legacy

Las fechas no salen de un sistema antiguo como fechas. Salen empaquetadas en un
entero: un dígito de siglo, y después año, mes y día.

```
1250603  →  1 · 25 · 06 · 03  →  2025-06-03
```

El generador las emite exactamente así, y un macro de DuckDB las decodifica:

```sql
SELECT fecha_legacy(1031225);   -- 2003-12-25
SELECT fecha_legacy(31225);     -- 1903-12-25   ← se perdió el dígito de siglo
```

Esa segunda línea no es un ejemplo inventado. El dígito de siglo fue una
solución común para el Y2K: en vez de ampliar el campo del año a cuatro dígitos,
se agregó uno adelante. Si ese dígito se pierde en cualquier punto de la cadena
de exportación, una transacción de 2003 pasa a ser de 1903 en silencio. Es el
tipo de bug que sobrevive una migración y aparece como un outlier tres años
después.

---

## Dos formas de servirlo

`LOAD_MODE` elige entre las dos opciones reales, para que midas el trade-off en
vez de discutirlo.

**`direct`** (por defecto) — DuckDB lee el Parquet donde está. Arranque
instantáneo, memoria plana, y sumar réplicas no cuesta nada. Cada consulta paga
una lectura chica.

**`memory`** — el archivo completo se copia a RAM al arrancar. Las consultas
parten de una tabla ya materializada, pero el arranque es lento, la instancia
tiene que ser tan grande como los datos, y cada réplica guarda su propia copia.

```bash
docker compose --profile memoria up consulta-memoria   # puerto 8001
```

Medido lado a lado sobre el mismo archivo de 5M de filas:

| | `direct` | `memory` |
|---|---:|---:|
| arranque | 0,34 s | 8,8 s |
| neto por canal | 264 ms | 171 ms |
| agrupar por mes | 717 ms | 528 ms |
| top sucursales | 204 ms | 128 ms |

`memory` te compra alrededor de un tercio de cada consulta y lo paga con un
arranque 26 veces más lento — que a 100M de filas son minutos de arranque en frío
por cada réplica, cada una con su propia copia de los datos.

Para backups — solo lectura, consultados a ratos, viviendo en object storage —
`direct` casi siempre gana. `memory` se justifica cuando el archivo es chico
respecto a la RAM y hay suficientes consultas para amortizar la carga.

---

## Busqueda vectorial, en el mismo archivo

DuckDB trae `array_cosine_similarity` en el core — sin extension y sin base de
datos vectorial. `scripts/build_embeddings.py` vectoriza las glosas distintas y
las guarda como `FLOAT[256]` junto al conteo de movimientos.

El texto de un sistema antiguo es inconsistente por naturaleza. El mismo
concepto vive en el backup como `TRANSFERENCIA ELECTRONICA`, `TRANSF ELECTRONICA`,
`TRANSFER ELECTRON` y `TRANSFERENC ELEC`, porque eso fue lo que cupo en el campo
ese ano. `ILIKE` encuentra una. El coseno encuentra las cuatro.

La consola muestra las dos busquedas lado a lado, para que se vea donde falla
cada una.

**Lee esto antes de llamarlo busqueda semantica.** Los vectores por defecto son
lexicos: n-gramas de caracteres hasheados en 256 dimensiones. Son deterministas,
no necesitan red ni credenciales, y resuelven de verdad abreviaturas, truncados
y errores de tipeo. Lo que **no** hacen es entender significado — busca `sueldo`
y encuentra `ABONO SUELDO` pero no `ABONO REMUNERACION`, porque no comparten
letras. Para semantica de verdad, apuntalo a un modelo real:

```bash
python scripts/build_embeddings.py --proveedor vertex   # u openai
```

La consulta de similitud es la misma en los dos casos:

```sql
SELECT glosa, array_cosine_similarity(vector, $consulta::FLOAT[256]) AS similitud
FROM glosas
ORDER BY similitud DESC
LIMIT 8;
```

Fuerza bruta sobre unos miles de vectores ya responde en menos de 30 ms. Mas
alla de eso, la extension `vss` agrega un indice HNSW.

---

## API

| | |
|---|---|
| `GET /api/estado` | filas, columnas, tamaño, modo de carga, bytes por columna |
| `GET /api/presets` | las consultas incluidas |
| `GET /api/esquema` | columnas, tipos, peso comprimido |
| `POST /api/consulta` | `{"sql": "..."}` → filas, tiempo, costo estimado en BigQuery |
| `GET /api/consulta/{id}` | corre un preset |
| `GET /api/buscar?q=...` | vector + ILIKE search over descriptions |
| `GET /api/buscar?q=...` | busqueda vectorial + ILIKE sobre las glosas |
| `GET /salud` | health check |

```bash
curl -s localhost:8000/api/consulta \
  -H 'content-type: application/json' \
  -d '{"sql":"SELECT canal, count(*) FROM movimientos GROUP BY canal"}'
```

---

## Dónde esto no sirve

Ser claro con el techo es parte del proyecto.

- **Escrituras concurrentes.** DuckDB tiene un solo escritor. Este servicio es de
  solo lectura, y eso no es una limitación que se esté esquivando: es la forma
  del problema.
- **Muchos usuarios al mismo tiempo.** Un proceso, un archivo. Para cientos de
  analistas concurrentes quieres un warehouse, y conviene pagarlo.
- **Datos más grandes que la máquina.** DuckDB vuelca a disco y sigue, pero
  pasado cierto tamaño la respuesta honesta es un motor distribuido.
- **Datos operacionales vivos.** Esto es para backups que dejaron de cambiar.
  Todo lo transaccional va en una base de datos.

El caso que sí calza es angosto y extremadamente común: un archivo grande, de
solo lectura, consultado de vez en cuando, donde levantar infraestructura cuesta
más de lo que valen las preguntas.

---

## Configuración

| variable | por defecto | |
|---|---|---|
| `ROWS` | `100000000` | filas a generar |
| `DATA_PATH` | `data/movimientos.parquet` | dónde está el backup |
| `LOAD_MODE` | `direct` | `direct` o `memory` |
| `MAX_ROWS_RESPONSE` | `500` | tope de filas por respuesta |
| `BQ_USD_PER_TIB` | `6.25` | precio on-demand de BigQuery para el estimador |
| `DUCKDB_MEMORY_LIMIT` | — | por ejemplo `4GB` |
| `DUCKDB_THREADS` | todos los cores | |
| `EMBED_PROVIDER` | `hash` | `hash`, `vertex` u `openai` |

Verifica `BQ_USD_PER_TIB` contra el precio de tu región antes de citarlo.

---

## Estructura

```
app/
  main.py         endpoints FastAPI
  db.py           conexión DuckDB, macro de fecha, guardas de solo lectura
  queries.py      las ocho consultas incluidas
  embeddings.py   vectorizadores: hashing offline, Vertex, OpenAI
  static/         la consola, un archivo, sin build
scripts/
  generate_data.py    escritor de Parquet por chunks
  build_embeddings.py vectores de glosas, offline o desde un modelo real
  benchmark.py        la carrera, en procesos aislados
```

MIT.
