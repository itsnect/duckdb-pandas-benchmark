#!/bin/sh
set -e

DATA_PATH="${DATA_PATH:-data/movimientos.parquet}"

if [ ! -f "$DATA_PATH" ]; then
  echo ""
  echo "  no hay backup en $DATA_PATH — generando ${ROWS:-100000000} filas"
  echo "  (esto pasa una sola vez; queda en el volumen)"
  echo ""
  python scripts/generate_data.py
fi

if [ ! -f "${GLOSAS_PATH:-data/glosas.parquet}" ]; then
  python scripts/build_embeddings.py
fi

echo "  levantando el servicio en http://localhost:8000"
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
