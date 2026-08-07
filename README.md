# Query a 100M-row database backup without a database

*[Léeme en español](README.es.md)*

An organisation keeps decades of database backups. Someone needs to answer
questions about them: what moved through this account, how much went through
each channel last March. The default answer is to stand up a warehouse, load the
files, and pay for it forever — for data nobody touches most weeks.

This is the other answer: a small service that queries the backup files where
they already live, with **DuckDB**, and returns in milliseconds. No database
server, no cluster, no ingestion job.

![demo](docs/demo.gif)

---

## The race

Same question — net amount and average ticket per channel — against the same
5,000,000-row Parquet file. Each contender runs in its own process, so when one
runs out of memory the benchmark survives to report it.

| | time | peak RAM |
|---|---:|---:|
| pandas, all columns | 4.05 s | 717 MB |
| pandas, only the 2 columns it needs | 0.66 s | 286 MB |
| **DuckDB** | **0.23 s** | **62 MB** |

Reproduce it with `make carrera`.

Two things worth reading twice. First, most of pandas' problem is how we write
it: `read_parquet` without `columns=` pulls in all twelve. Second, even written
correctly, it still loses on both axes — because DuckDB never materialises the
file at all. It streams row groups and touches only the columns in your query.

Scale that to 100 million rows and pandas needs roughly 14 GB to hold what it
loaded. DuckDB stays flat, because there is nothing to hold.

The benchmark also prints what BigQuery on-demand would have charged for the
identical query. BigQuery bills by the bytes in the columns you scan — the exact
columnar principle that makes DuckDB fast. Same idea; one of them sends an
invoice.

**That number is an estimate computed locally.** Nothing runs on BigQuery and no
account is needed. It follows BigQuery's own billing rule: the *logical* size of
the columns scanned — 8 bytes per integer per row, regardless of how well Parquet
compresses them on disk. That is typically around three times the compressed
size, so estimating from file size alone would understate the bill. If you do
have an account, pass the real billed bytes from a dry run with `--bq-bytes`.

---

## About the "just use chunks" argument

Reading a Parquet file in batches and keeping your own accumulators does work.
`make chunks` measures it honestly against DuckDB on the same file:

**Sum and count per channel** — a distributive aggregation, where partial
results combine on their own:

| | time | peak RAM |
|---|---:|---:|
| pyarrow batches, Python loop | 9.5 s | 143 MB |
| pyarrow batches, aggregating per batch | 0.68 s | 162 MB |
| DuckDB | 0.24 s | 61 MB |

Written well, batching is genuinely competitive. That middle row is the answer
to anyone saying the comparison was unfair.

**Median per channel** — a holistic aggregation, where no partial result
combines:

| | time | peak RAM |
|---|---:|---:|
| pyarrow batches, accumulating everything | 12.1 s | 327 MB |
| DuckDB | 0.32 s | 99 MB |

This is where the approach runs out of road. `sum`, `count`, `min` and `max`
combine across batches for free. `avg` needs two accumulators instead of one.
But median, percentiles and count-distinct have no partial form: you have to
hold every value, and the memory you saved by batching comes straight back.

That is the real line. Not "pandas is slow" — it is which aggregations survive
being cut into pieces, and who writes the code that puts them back together.

---

## Run it

```bash
docker compose up
```

First boot generates the backup (100M rows, ~2.2 GB, about three minutes) into a
named volume, then serves the console at **http://localhost:8000**. Later boots
skip straight to serving.

Smaller and faster:

```bash
ROWS=5000000 docker compose up
```

If `docker compose up` reports a permission error on `entrypoint.sh`, the file
lost its executable bit in transit:

```bash
chmod +x entrypoint.sh
```

Without Docker at all:

```bash
pip install -r requirements.txt
python scripts/generate_data.py     # ROWS=5000000 for a quick one
python scripts/build_embeddings.py
uvicorn app.main:app --port 8000
```

Or with the shortcuts:

```bash
make demo          # 5M rows, embeddings and console in one go
make datos         # the full 100M-row backup
make carrera       # the benchmark
make chunks        # pyarrow batches vs DuckDB
```

---

## The console

One page. Pick a query on the left or write your own, and the response time
lands in the middle at the size it deserves.

The sidebar lists every column with its compressed weight, and marks in olive
the ones your query actually read. That panel is the whole explanation: a query
touching two of twelve columns reads a sliver of the file, which is why it
returns in milliseconds and why it never fills memory.

Everything is read-only. `INSERT`, `DROP`, `COPY`, `ATTACH` and multi-statement
input are rejected before they reach DuckDB.

---

## The legacy date detail

Dates do not come out of an old system as dates. They come out packed into an
integer — one century digit, then the year, month and day:

```
1250603  →  1 · 25 · 06 · 03  →  2025-06-03
```

The generator emits them exactly that way, and a DuckDB macro decodes them:

```sql
SELECT fecha_legacy(1031225);   -- 2003-12-25
SELECT fecha_legacy(31225);     -- 1903-12-25   ← century digit lost
```

That second line is not a contrived example. The leading century digit was a
common Y2K workaround: rather than widening the year field to four digits,
systems added one digit in front. Drop it anywhere in the export chain and a 2003
transaction quietly becomes a 1903 one. It is the kind of bug that survives a
migration and shows up as an outlier three years later.

---

## Two ways to serve it

`LOAD_MODE` picks between the two real options, so you can measure the trade-off
instead of arguing about it.

**`direct`** (default) — DuckDB reads the Parquet in place. Startup is instant,
memory stays flat, and adding replicas costs nothing. Every query pays a small
read.

**`memory`** — the whole file is copied into RAM at startup. Queries start from a
materialised table, but startup is slow, the instance needs to be as large as the
data, and every replica holds its own copy.

```bash
docker compose --profile memoria up consulta-memoria   # port 8001
```

Measured side by side on the same 5M-row file:

| | `direct` | `memory` |
|---|---:|---:|
| startup | 0.34 s | 8.8 s |
| net per channel | 264 ms | 171 ms |
| group by month | 717 ms | 528 ms |
| top branches | 204 ms | 128 ms |

`memory` buys roughly a third off each query and pays for it with a 26× slower
start — which at 100M rows means minutes of cold start on every replica, each
holding its own copy of the data.

For backups — read-only, queried in bursts, sitting in object storage — `direct`
is almost always right. `memory` earns its keep when the file is small relative
to RAM and the query rate is high enough to amortise the load.

---

## Vector search, in the same file

DuckDB ships `array_cosine_similarity` in core — no extension, no vector
database. `scripts/build_embeddings.py` embeds the distinct transaction
descriptions and stores them as `FLOAT[256]` next to the row counts.

Text from an old system is inconsistent by nature. The same concept lives in a
backup as
`TRANSFERENCIA ELECTRONICA`, `TRANSF ELECTRONICA`, `TRANSFER ELECTRON` and
`TRANSFERENC ELEC`, because that is what fit in the field that year. `ILIKE`
finds one of them. Cosine similarity finds all four.

The console shows both side by side so you can see where each one breaks.

**Read this before you call it semantic search.** The default embeddings are
lexical: character n-grams hashed into 256 dimensions. They are deterministic,
need no network and no credentials, and they genuinely handle abbreviations,
truncations and typos. They do **not** understand meaning — search `sueldo` and
it finds `ABONO SUELDO` but not `ABONO REMUNERACION`, because those two share
no letters. For actual semantics, point it at a real model:

```bash
python scripts/build_embeddings.py --proveedor vertex   # or openai
```

The similarity query is the same either way:

```sql
SELECT glosa, array_cosine_similarity(vector, $consulta::FLOAT[256]) AS similitud
FROM glosas
ORDER BY similitud DESC
LIMIT 8;
```

Brute force over a few thousand vectors is already sub-30 ms. Past that, the
`vss` extension adds an HNSW index.

---

## API

| | |
|---|---|
| `GET /api/estado` | rows, columns, file size, load mode, per-column bytes |
| `GET /api/presets` | the built-in queries |
| `GET /api/esquema` | columns, types, compressed size |
| `POST /api/consulta` | `{"sql": "..."}` → rows, timing, estimated BigQuery cost |
| `GET /api/consulta/{id}` | run a preset |
| `GET /api/buscar?q=...` | vector + ILIKE search over descriptions |
| `GET /salud` | health check |

```bash
curl -s localhost:8000/api/consulta \
  -H 'content-type: application/json' \
  -d '{"sql":"SELECT canal, count(*) FROM movimientos GROUP BY canal"}'
```

---

## Where this does not work

Being clear about the ceiling is the point of the project.

- **Concurrent writes.** DuckDB is single-writer. This service is read-only and
  that is not a limitation being worked around — it is the shape of the problem.
- **Many users hammering it.** One process, one file. For hundreds of concurrent
  analysts you want a warehouse, and you should pay for one.
- **Data that outgrows the machine.** DuckDB spills to disk and keeps going, but
  past some size a distributed engine is the honest answer.
- **Live operational data.** This is for backups that stopped changing. Anything
  transactional belongs in a database.

The case this fits is narrow and extremely common: a large file, read-only,
queried occasionally, where standing up infrastructure costs more than the
questions are worth.

---

## Configuration

| variable | default | |
|---|---|---|
| `ROWS` | `100000000` | rows to generate |
| `DATA_PATH` | `data/movimientos.parquet` | backup location |
| `LOAD_MODE` | `direct` | `direct` or `memory` |
| `MAX_ROWS_RESPONSE` | `500` | response cap |
| `BQ_USD_PER_TIB` | `6.25` | BigQuery on-demand price for the estimate |
| `DUCKDB_MEMORY_LIMIT` | — | e.g. `4GB` |
| `DUCKDB_THREADS` | all cores | |
| `EMBED_PROVIDER` | `hash` | `hash`, `vertex` or `openai` |

Check `BQ_USD_PER_TIB` against your region before quoting it anywhere.

---

## Layout

```
app/
  main.py         FastAPI endpoints
  db.py           DuckDB connection, date macro, read-only guards
  queries.py      the eight built-in queries
  embeddings.py   vectorizers: offline hashing, Vertex, OpenAI
  static/         the console, one file, no build step
scripts/
  generate_data.py    chunked Parquet writer
  build_embeddings.py glosa vectors, offline or from a real model
  benchmark.py        the race, in isolated processes
```

MIT.
