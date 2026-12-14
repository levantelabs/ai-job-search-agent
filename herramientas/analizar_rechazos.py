"""Busca patrones en los rechazos: tipo de puesto, años pedidos, país y días hasta la respuesta.

Uso: PYTHONPATH=. python herramientas/analizar_rechazos.py
Compara cada grupo con el conjunto de lo enviado. Con menos de MINIMO rechazos solo da el recuento: no hay base para más.
"""
import re
import sqlite3
import sys
from collections import Counter
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lugares import situar  # noqa: E402

MINIMO = 15        # rechazos necesarios para hablar de patrones
MIN_GRUPO = 5      # rechazos de un grupo para señalarlo
VECES = 1.5        # cuánto más que la media tiene que rechazarse

TIPOS = [
    ("Forward Deployed / despliegue", r"forward.?deploy|\bFDE\b|deployment"),
    ("Dirección, producto o consultoría", r"\b(head|manager|owner|director)\b|consult|analyst|strateg"),
    ("Arquitectura o soluciones", r"architect|arquitect|solutions?\b"),
    ("Datos y ciencia de datos", r"data scien|machine learning|\bML\b|\bdata\b|\bdatos\b"),
    ("Ingeniería de IA", r"\bAI\b|\bIA\b|\bKI\b|genai|llm|agent|engineer|developer|ingenier"),
]
EXPERIENCIA = re.compile(r"experien|experiencia|erfahrung|expérience|ervaring|erfaring|erfarenhet", re.I)
ANOS = re.compile(r"(\d{1,2})\s*(?:\+|(?:-|–|to|a|bis|à|tot)\s*\d{1,2})?\s*\+?\s*(?:years?|yrs|años|jahre\w*|ans|jaar|anni)\b", re.I)


def tipo(titulo: str) -> str:
    return next((n for n, p in TIPOS if re.search(p, titulo or "", re.I)), "Otros")


def anos(descripcion: str) -> str:
    """El requisito de experiencia más alto que pide la oferta, por tramos."""
    d = descripcion or ""
    vistos = [int(m[1]) for m in ANOS.finditer(d)
              if int(m[1]) <= 15 and ("+" in m[0] or EXPERIENCIA.search(d[max(0, m.start() - 60):m.end() + 60]))]
    if not vistos:
        return "no lo dice"
    n = max(vistos)
    return "hasta 3 años" if n <= 3 else "4 a 6 años" if n <= 6 else "7 años o más"


def dias(enviada: str | None, respuesta: str | None) -> int | None:
    if not enviada or not respuesta:
        return None
    return max(0, (date.fromisoformat(respuesta[:10]) - date.fromisoformat(enviada[:10])).days)


def patrones(filas: list[dict]) -> list[str]:
    rechazos = [f for f in filas if f["rechazada"]]
    if len(rechazos) < MINIMO:
        return []
    media = len(rechazos) / len(filas)
    out = []
    for campo in ("puesto", "años", "país"):
        todos, malos = Counter(f[campo] for f in filas), Counter(f[campo] for f in rechazos)
        for grupo, n in malos.most_common():
            tasa = n / todos[grupo]
            if n >= MIN_GRUPO and tasa >= VECES * media:
                out.append(f"{campo} «{grupo}»: {n} rechazos de {todos[grupo]} enviadas ({tasa:.0%}; media {media:.0%})")
    return out


def main() -> None:
    c = sqlite3.connect("data/jobhunt.db")
    c.row_factory = sqlite3.Row
    filas = [{
        "id": j["id"], "empresa": j["company"], "titulo": j["title"], "puesto": tipo(j["title"]),
        "años": anos(j["description"]), "país": situar(j["id"], j["location"])["pais"] or "sin país",
        "rechazada": j["status"] == "rechazada", "días": dias(j["applied_at"], j["correo_at"]),
        "entrevista": bool(j["entrevista_at"]), "motivo": j["correo_resumen"] or "",
    } for j in c.execute("SELECT * FROM jobs WHERE status IN ('aplicada', 'entrevista', 'oferta', 'rechazada')")]
    rechazos = [f for f in filas if f["rechazada"]]
    print(f"{len(rechazos)} rechazos de {len(filas)} enviadas")
    for f in rechazos:
        print(f"- #{f['id']} {f['empresa']} · {f['titulo'][:55]} · {f['puesto']} · pide: {f['años']} · {f['país']} · "
              f"{f['días']} días · {'tras entrevista' if f['entrevista'] else 'sin entrevista'} · {f['motivo']}")
    if len(rechazos) < MINIMO:
        print(f"Sin patrones todavía: hacen falta {MINIMO} rechazos (faltan {MINIMO - len(rechazos)}).")
        return
    hallados = patrones(filas)
    print("Patrones:" if hallados else "Ningún grupo se rechaza claramente más que la media.")
    for p in hallados:
        print("-", p)


if __name__ == "__main__":
    main()
