"""
Vectores para las glosas.

Hay dos caminos y conviene tener claro cual estas usando:

  hash    (por defecto) vectores lexicos por n-gramas de caracteres. No bajan
          nada, son deterministas y funcionan en cualquier maquina. Capturan
          abreviaturas, truncados, tildes y errores de tipeo. NO capturan
          significado: "RETIRO ATM" y "GIRO CAJERO" no se parecen para este
          metodo, porque no comparten letras.

  vertex  embeddings reales de Vertex AI. Ahi si hay semantica.
  openai  embeddings reales de OpenAI.

El demo offline usa 'hash' para que el repo corra sin credenciales. Si vas a
hablar de busqueda semantica en serio, usa un proveedor real.
"""

import hashlib
import os
import re
import unicodedata

import numpy as np

DIMENSIONES_HASH = 256


def normalizar(texto: str) -> str:
    """Mayusculas, sin tildes, sin puntuacion, espacios colapsados."""
    t = unicodedata.normalize("NFKD", texto.upper())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^A-Z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _ngramas(texto: str, minimo: int = 3, maximo: int = 5) -> list[str]:
    marcado = f" {texto} "
    salida = []
    for n in range(minimo, maximo + 1):
        salida += [marcado[i : i + n] for i in range(len(marcado) - n + 1)]
    return salida


def vector_hash(texto: str, dim: int = DIMENSIONES_HASH) -> np.ndarray:
    """
    Vectorizador por hashing sobre n-gramas de caracteres.

    Dos glosas que comparten fragmentos de texto caen en las mismas posiciones.
    Por eso 'TRANSF ELECTRON' y 'TRANSFERENCIA ELECTRONICA' quedan cerca aunque
    ningun LIKE las relacione.
    """
    v = np.zeros(dim, dtype=np.float32)
    for gram in _ngramas(normalizar(texto)):
        h = hashlib.blake2b(gram.encode(), digest_size=8).digest()
        indice = int.from_bytes(h[:4], "little") % dim
        signo = 1.0 if h[4] & 1 else -1.0
        v[indice] += signo
    norma = np.linalg.norm(v)
    return v / norma if norma else v


# ── proveedores reales ────────────────────────────────────────────────

def vectores_vertex(textos: list[str]) -> np.ndarray:
    from vertexai.language_models import TextEmbeddingModel

    modelo = TextEmbeddingModel.from_pretrained(
        os.getenv("VERTEX_EMBED_MODEL", "text-multilingual-embedding-002")
    )
    salida = []
    for i in range(0, len(textos), 100):
        salida += [e.values for e in modelo.get_embeddings(textos[i : i + 100])]
    return _normalizar_filas(np.array(salida, dtype=np.float32))


def vectores_openai(textos: list[str]) -> np.ndarray:
    from openai import OpenAI

    cliente = OpenAI()
    modelo = os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small")
    salida = []
    for i in range(0, len(textos), 256):
        r = cliente.embeddings.create(model=modelo, input=textos[i : i + 256])
        salida += [d.embedding for d in r.data]
    return _normalizar_filas(np.array(salida, dtype=np.float32))


def _normalizar_filas(m: np.ndarray) -> np.ndarray:
    normas = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(normas == 0, 1, normas)


PROVEEDORES = {
    "hash": lambda ts: _normalizar_filas(np.stack([vector_hash(t) for t in ts])),
    "vertex": vectores_vertex,
    "openai": vectores_openai,
}


def construir(textos: list[str], proveedor: str = "hash") -> np.ndarray:
    if proveedor not in PROVEEDORES:
        raise ValueError(f"proveedor desconocido: {proveedor}. Usa {list(PROVEEDORES)}")
    return PROVEEDORES[proveedor](textos)


def vector_consulta(texto: str, proveedor: str = "hash") -> np.ndarray:
    """Un solo texto, con el mismo proveedor que se uso al construir el indice."""
    return construir([texto], proveedor)[0]
