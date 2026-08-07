from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db
from .queries import PRESETS, PRESETS_POR_ID

ESTATICOS = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    estado = db.inicializar()
    if estado.error:
        print(f"\n  !!  {estado.error}\n")
    else:
        print(
            f"\n  backup listo en modo {estado.modo}"
            f"\n  {estado.filas:,} filas · {estado.columnas} columnas"
            f" · {estado.tamano_archivo_bytes / 1024**3:.2f} GB en disco"
            f"\n  arranque: {estado.tiempo_arranque_ms:.0f} ms\n"
        )
    yield


app = FastAPI(
    title="Consultas sobre backups historicos",
    description="Un servicio liviano que consulta backups historicos con DuckDB, sin levantar una base de datos.",
    version="1.0.0",
    lifespan=lifespan,
)


class Consulta(BaseModel):
    sql: str = Field(..., description="Una sola sentencia de lectura.")
    limite: int | None = Field(None, ge=1, le=config.MAX_ROWS_RESPONSE)


@app.get("/api/estado")
def estado():
    e = db.estado
    return {
        "listo": e.listo,
        "error": e.error,
        "modo": e.modo,
        "filas": e.filas,
        "columnas": e.columnas,
        "tamano_archivo_bytes": e.tamano_archivo_bytes,
        "tiempo_arranque_ms": round(e.tiempo_arranque_ms, 1),
        "fuente": e.fuente,
        "perfil_columnas": e.perfil_columnas,
        "perfil_logico": e.perfil_logico,
        "busqueda_lista": e.busqueda_lista,
        "glosas": e.glosas,
        "embed_proveedor": e.embed_proveedor,
        "embed_dim": e.embed_dim,
    }


@app.get("/api/presets")
def presets():
    return PRESETS


@app.get("/api/esquema")
def esquema():
    if not db.estado.listo:
        raise HTTPException(503, db.estado.error or "El backup todavia no esta cargado.")
    r = db.ejecutar("DESCRIBE movimientos")
    idx = r["columnas"].index("column_name")
    tipo = r["columnas"].index("column_type")
    return [
        {
            "columna": f[idx],
            "tipo": f[tipo],
            "bytes": db.estado.perfil_columnas.get(f[idx], 0),
        }
        for f in r["filas"]
    ]


@app.post("/api/consulta")
def consulta(cuerpo: Consulta):
    if not db.estado.listo:
        raise HTTPException(503, db.estado.error or "El backup todavia no esta cargado.")
    try:
        resultado = db.ejecutar(cuerpo.sql, cuerpo.limite)
    except db.ConsultaRechazada as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"DuckDB: {e}")
    resultado["costo_bigquery"] = db.costo_estimado(cuerpo.sql)
    return resultado


@app.get("/api/consulta/{preset_id}")
def consulta_preset(preset_id: str):
    preset = PRESETS_POR_ID.get(preset_id)
    if not preset:
        raise HTTPException(404, f"No existe el preset '{preset_id}'.")
    return consulta(Consulta(sql=preset["sql"]))


@app.get("/api/buscar")
def buscar(q: str, k: int = 8):
    if not db.estado.busqueda_lista:
        raise HTTPException(
            503,
            "El indice de glosas no esta construido. Corre: python scripts/build_embeddings.py",
        )
    if not q.strip():
        raise HTTPException(400, "Escribe algo que buscar.")
    return db.buscar(q.strip(), k)


@app.get("/salud")
def salud():
    return {"ok": db.estado.listo}


@app.get("/")
def consola():
    return FileResponse(ESTATICOS / "index.html")


app.mount("/static", StaticFiles(directory=ESTATICOS), name="static")
