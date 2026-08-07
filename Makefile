.PHONY: help datos demo servir carrera chunks memoria vectores limpiar

ROWS ?= 100000000

help:
	@echo ""
	@echo "  make demo      genera 5M filas y levanta la consola (prueba rapida)"
	@echo "  make datos     genera el backup completo ($(ROWS) filas)"
	@echo "  make servir    levanta la consola en http://localhost:8000"
	@echo "  make vectores  construye el indice vectorial de glosas"
	@echo "  make chunks    compara pyarrow iter_batches contra DuckDB"
	@echo "  make carrera   corre el benchmark pandas vs DuckDB"
	@echo "  make memoria   levanta la variante que carga todo a RAM (:8001)"
	@echo "  make limpiar   borra el backup generado"
	@echo ""

datos:
	ROWS=$(ROWS) python scripts/generate_data.py

demo:
	ROWS=5000000 python scripts/generate_data.py
	python scripts/build_embeddings.py
	$(MAKE) servir

# Por si al descomprimir el repo entrypoint.sh perdio el permiso de ejecucion.
permisos:
	chmod +x entrypoint.sh

vectores:
	python scripts/build_embeddings.py

servir:
	uvicorn app.main:app --reload --port 8000

carrera:
	python scripts/benchmark.py

chunks:
	python scripts/bench_chunks.py

memoria:
	LOAD_MODE=memory uvicorn app.main:app --port 8001

limpiar:
	rm -f data/movimientos.parquet data/glosas.parquet data/glosas.meta data/benchmark.json
