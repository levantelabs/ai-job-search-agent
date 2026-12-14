from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

ESTADOS = ["nueva", "interesante", "aplicada", "entrevista", "oferta", "rechazada", "descartada"]
ESTADOS_ACTIVOS = {"aplicada", "entrevista"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT,
    title TEXT NOT NULL,
    company TEXT,
    location TEXT,
    posted_at TEXT,
    dedupe_key TEXT,
    search_label TEXT,
    description TEXT,
    criteria TEXT,              -- JSON: seniority, tipo de empleo, sector...
    applicants TEXT,
    offsite INTEGER,            -- 1 si LinkedIn manda a la web de la empresa
    ats TEXT,                   -- greenhouse | lever | ashby | workable | manual
    ats_url TEXT,               -- página de la oferta en la web de la empresa
    apply_url TEXT,             -- formulario de candidatura
    ats_match REAL,             -- parecido del título LinkedIn <-> ATS (0-1)
    ats_questions TEXT,         -- JSON con las preguntas del formulario, si el ATS las expone
    ats_slug TEXT,              -- portal de la empresa en ese ATS (para comprobar si sigue abierta)
    ats_job_id TEXT,
    reposts INTEGER NOT NULL DEFAULT 0,  -- veces que LinkedIn la ha vuelto a publicar
    closed_at TEXT,             -- cuándo detectamos que ya no admite candidaturas
    enriched_at TEXT,
    score INTEGER,
    score_json TEXT,
    scored_at TEXT,
    status TEXT NOT NULL DEFAULT 'nueva',
    notes TEXT DEFAULT '',
    applied_at TEXT,
    next_action_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_dedupe ON jobs(dedupe_key);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,         -- cv | carta | respuestas
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ats_boards (
    company_key TEXT PRIMARY KEY,
    ats TEXT,                   -- NULL si no se encontró en ningún ATS conocido
    slug TEXT,
    checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS respuestas_guardadas (
    clave TEXT PRIMARY KEY,     -- pregunta normalizada
    pregunta TEXT NOT NULL,
    respuesta TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'en curso',
    summary TEXT
);
"""


# Columnas añadidas después de la primera versión: se crean al abrir una base antigua.
MIGRATIONS = {
    "ats_slug": "TEXT", "ats_job_id": "TEXT", "reposts": "INTEGER NOT NULL DEFAULT 0", "closed_at": "TEXT",
    # Envío automático: estado (ENVIO_ESTADOS), último detalle (error, qué falta…) y cuándo cambió.
    "envio_estado": "TEXT", "envio_detalle": "TEXT", "envio_at": "TEXT",
    # Seguimiento: entrevista (fecha y hora ISO), persona de contacto, último correo de la empresa y qué te toca hacer.
    "entrevista_at": "TEXT", "contacto": "TEXT", "correo_at": "TEXT", "correo_resumen": "TEXT", "correo_url": "TEXT",
    "pendiente": "TEXT",
}

# preparando → lista (esperando tu visto bueno) | necesita_datos → aprobada (en cola) → enviando → enviada
# Y si algo falla: error | captcha. no_soportado = su formulario no se puede rellenar solo.
ENVIO_ESTADOS = ["preparando", "necesita_datos", "lista", "aprobada", "enviando", "enviada", "error", "captcha",
                 "no_soportado", "sin_confirmar"]

COMPANY_SUFFIXES = {
    "inc", "llc", "ltd", "limited", "gmbh", "sl", "slu", "sa", "s", "l", "u", "bv", "ag", "plc", "corp",
    "corporation", "co", "company", "group", "technologies", "technology", "labs", "hq",
}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def company_key(company: str) -> str:
    """«Docker, Inc» y «Docker» son la misma empresa."""
    words = normalize(company).split()
    return " ".join(w for w in words if w not in COMPANY_SUFFIXES) or " ".join(words)


def dedupe_key(company: str, title: str) -> str:
    """Misma empresa + mismo título = misma oferta aunque se publique varias veces o en varios sitios."""
    return f"{company_key(company)}|{normalize(title)}"


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(jobs)")}
        for col, decl in MIGRATIONS.items():
            if col not in cols:
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {decl}")
        # Si cambia la forma de calcular la clave de duplicados, se recalcula para las ofertas ya guardadas.
        for r in self.conn.execute("SELECT id, company, title, dedupe_key FROM jobs").fetchall():
            key = dedupe_key(r["company"] or "", r["title"])
            if key != r["dedupe_key"]:
                self.conn.execute("UPDATE jobs SET dedupe_key = ? WHERE id = ?", (key, r["id"]))
        self.conn.commit()

    # ---------- ofertas ----------
    def upsert_listing(self, job: dict[str, Any], search_label: str) -> tuple[int, bool]:
        """Guarda una oferta del listado. Devuelve (id, es_nueva). No pisa el estado ni las notas."""
        row = self.conn.execute(
            "SELECT id FROM jobs WHERE source = ? AND source_id = ?", (job["source"], job["source_id"])
        ).fetchone()
        if row:
            return row["id"], False
        key = dedupe_key(job.get("company", ""), job["title"])
        dup = self.conn.execute("SELECT id, source, location FROM jobs WHERE dedupe_key = ?", (key,)).fetchone()
        lugar = " ".join((job.get("location") or "").lower().split())
        if dup and dup["source"] == job["source"] == "ats" and lugar != " ".join((dup["location"] or "").lower().split()):
            # En el portal de la empresa, el mismo puesto en otra ciudad es otra oferta (otro formulario).
            key = f"{key}|{lugar}"
            dup = self.conn.execute("SELECT id, source, location FROM jobs WHERE dedupe_key = ?", (key,)).fetchone()
        if dup:
            # Misma oferta con otro ID en la misma fuente = republicada (posible oferta fantasma o difícil de cubrir).
            # La misma oferta vista en LinkedIn y en la web de la empresa no cuenta.
            if dup["source"] == job["source"]:
                self.conn.execute("UPDATE jobs SET reposts = reposts + 1 WHERE id = ?", (dup["id"],))
                self.conn.commit()
            return dup["id"], False
        ts = now()
        cur = self.conn.execute(
            """INSERT INTO jobs (source, source_id, url, title, company, location, posted_at, dedupe_key,
                                 search_label, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                job["source"], job["source_id"], job.get("url"), job["title"], job.get("company"),
                job.get("location"), job.get("posted_at"), key, search_label, ts, ts,
            ),
        )
        self.conn.commit()
        self.add_event(cur.lastrowid, "encontrada", search_label)
        return cur.lastrowid, True

    def update_job(self, job_id: int, **fields: Any) -> None:
        if not fields:
            return
        for k, v in list(fields.items()):
            if isinstance(v, (dict, list)):
                fields[k] = json.dumps(v, ensure_ascii=False)
        fields["updated_at"] = now()
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE jobs SET {cols} WHERE id = ?", (*fields.values(), job_id))
        self.conn.commit()

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _job_dict(row) if row else None

    def jobs_needing_enrichment(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM jobs WHERE enriched_at IS NULL AND status != 'descartada' AND source = 'linkedin' ORDER BY id"
        ).fetchall()
        return [_job_dict(r) for r in rows]

    def jobs_needing_score(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT * FROM jobs WHERE score IS NULL AND description IS NOT NULL
               AND status != 'descartada' AND closed_at IS NULL ORDER BY posted_at IS NULL, posted_at DESC, id DESC"""
        ).fetchall()
        return [_job_dict(r) for r in rows]

    def list_jobs(
        self, status: str | None = None, min_score: int | None = None, q: str | None = None,
        order: str = "score",
    ) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        if status == "activas":
            sql += " AND status NOT IN ('descartada', 'rechazada')"
        elif status:
            sql += " AND status = ?"
            args.append(status)
        if min_score is not None:
            sql += " AND score >= ?"
            args.append(min_score)
        if q:
            sql += " AND (title LIKE ? OR company LIKE ? OR location LIKE ?)"
            args += [f"%{q}%"] * 3
        sql += {
            "score": " ORDER BY score IS NULL, score DESC, id DESC",
            "fecha": " ORDER BY posted_at IS NULL, posted_at DESC, id DESC",
            "actualizada": " ORDER BY updated_at DESC",
        }.get(order, " ORDER BY id DESC")
        return [_job_dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def set_status(self, job_id: int, status: str, follow_up_days: int) -> None:
        if status not in ESTADOS:
            raise ValueError(f"Estado desconocido: {status}")
        job = self.get_job(job_id)
        if not job or job["status"] == status:
            return
        fields: dict[str, Any] = {"status": status}
        if status in ("aplicada", "entrevista", "oferta", "rechazada"):  # cuenta para los topes aunque te saltes «aplicada»
            fields["applied_at"] = job["applied_at"] or date.today().isoformat()
        if status in ESTADOS_ACTIVOS:
            fields["next_action_at"] = (date.today() + timedelta(days=follow_up_days)).isoformat()
        else:
            fields["next_action_at"] = None
        self.update_job(job_id, **fields)
        self.add_event(job_id, "estado", f"{job['status']} → {status}")

    def mark_closed(self, job_id: int, where: str) -> None:
        self.update_job(job_id, closed_at=now())
        self.add_event(job_id, "cerrada", f"ya no admite candidaturas ({where})")

    def jobs_to_check_liveness(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT * FROM jobs WHERE closed_at IS NULL AND ats_slug IS NOT NULL AND ats_job_id IS NOT NULL
               AND status IN ('nueva', 'interesante')"""
        ).fetchall()
        return [_job_dict(r) for r in rows]

    def snooze(self, job_id: int, days: int) -> None:
        self.update_job(job_id, next_action_at=(date.today() + timedelta(days=days)).isoformat())
        self.add_event(job_id, "seguimiento", f"recordatorio en {days} días")

    def follow_ups_due(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT * FROM jobs WHERE status IN ('aplicada', 'entrevista')
               AND next_action_at IS NOT NULL AND next_action_at <= ? ORDER BY next_action_at""",
            (date.today().isoformat(),),
        ).fetchall()
        return [_job_dict(r) for r in rows]

    def counts_by_status(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()
        counts = {s: 0 for s in ESTADOS}
        counts.update({r["status"]: r["n"] for r in rows})
        return counts

    # ---------- historial y documentos ----------
    def add_event(self, job_id: int, kind: str, detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO events (job_id, at, kind, detail) VALUES (?, ?, ?, ?)", (job_id, now(), kind, detail)
        )
        self.conn.commit()

    def events(self, job_id: int) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM events WHERE job_id = ? ORDER BY id DESC", (job_id,)).fetchall()

    def save_document(self, job_id: int, kind: str, content: str) -> None:
        self.conn.execute(
            "INSERT INTO documents (job_id, kind, content, created_at) VALUES (?, ?, ?, ?)",
            (job_id, kind, content, now()),
        )
        self.conn.commit()
        self.add_event(job_id, "documento", kind)

    def latest_documents(self, job_id: int) -> dict[str, str]:
        rows = self.conn.execute(
            "SELECT kind, content FROM documents WHERE job_id = ? ORDER BY id", (job_id,)
        ).fetchall()
        return {r["kind"]: r["content"] for r in rows}  # el último de cada tipo gana

    # ---------- seguimiento de candidaturas ----------
    def candidaturas(self) -> list[dict[str, Any]]:
        """Todo lo que está en marcha: enviadas, en entrevistas o con oferta."""
        rows = self.conn.execute(
            """SELECT * FROM jobs WHERE status IN ('aplicada', 'entrevista', 'oferta')
               ORDER BY entrevista_at IS NULL, entrevista_at, applied_at DESC"""
        ).fetchall()
        return [_job_dict(r) for r in rows]

    def registrar(self, job_id: int, *, estado: str | None = None, correo: str | None = None,
                  correo_url: str | None = None, correo_fecha: str | None = None, contacto: str | None = None,
                  entrevista: str | None = None, pendiente: str | None = None, nota: str | None = None,
                  follow_up_days: int = 7) -> dict[str, Any]:
        """Apunta una novedad de una candidatura (correo recibido, entrevista, cambio de estado…).
        Cadena vacía en entrevista o pendiente = borrarlo. None = no tocar."""
        job = self.get_job(job_id)
        if not job:
            raise ValueError(f"No existe la oferta {job_id}")
        fields: dict[str, Any] = {}
        if correo is not None:
            fields.update(correo_resumen=correo, correo_at=correo_fecha or now(), correo_url=correo_url or job.get("correo_url"))
            self.add_event(job_id, "correo", correo[:500])
        if contacto is not None:
            fields["contacto"] = contacto
        if entrevista is not None:
            if entrevista:
                datetime.fromisoformat(entrevista)  # valida el formato
            fields["entrevista_at"] = entrevista or None
            self.add_event(job_id, "entrevista", entrevista.replace("T", " ") if entrevista else "sin fecha")
        if pendiente is not None:
            fields["pendiente"] = pendiente or None
            if pendiente:
                self.add_event(job_id, "te toca", pendiente[:300])
        if nota:
            fields["notes"] = ((job.get("notes") or "").rstrip() + f"\n[{date.today().isoformat()}] {nota}").strip()
        self.update_job(job_id, **fields)
        if estado:
            self.set_status(job_id, estado, follow_up_days)
        return self.get_job(job_id)

    def proximas_entrevistas(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT * FROM jobs WHERE entrevista_at IS NOT NULL AND entrevista_at >= ?
               AND status NOT IN ('rechazada', 'descartada') ORDER BY entrevista_at""",
            (date.today().isoformat(),),
        ).fetchall()
        return [_job_dict(r) for r in rows]

    def con_pendiente(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM jobs WHERE pendiente IS NOT NULL AND pendiente != '' AND status NOT IN ('rechazada', 'descartada') ORDER BY correo_at DESC"
        ).fetchall()
        return [_job_dict(r) for r in rows]

    # ---------- envío automático ----------
    def set_envio(self, job_id: int, estado: str | None, detalle: str = "") -> None:
        if estado is not None and estado not in ENVIO_ESTADOS:
            raise ValueError(f"Estado de envío desconocido: {estado}")
        self.update_job(job_id, envio_estado=estado, envio_detalle=detalle, envio_at=now())
        self.add_event(job_id, "envío", f"{estado or 'quitada'}" + (f" · {detalle[:300]}" if detalle else ""))

    def jobs_por_envio(self, *estados: str) -> list[dict[str, Any]]:
        marks = ",".join("?" * len(estados))
        rows = self.conn.execute(
            f"SELECT * FROM jobs WHERE envio_estado IN ({marks}) ORDER BY score IS NULL, score DESC, id", estados
        ).fetchall()
        return [_job_dict(r) for r in rows]

    def candidatas_a_preparar(self, nota_minima: int, ats: tuple[str, ...]) -> list[dict[str, Any]]:
        marks = ",".join("?" * len(ats))
        rows = self.conn.execute(
            f"""SELECT * FROM jobs WHERE envio_estado IS NULL AND COALESCE(score, 0) >= ? AND ats IN ({marks})
                AND apply_url IS NOT NULL AND closed_at IS NULL AND status IN ('nueva', 'interesante')
                ORDER BY score DESC, id""",
            (nota_minima, *ats),
        ).fetchall()
        return [_job_dict(r) for r in rows]

    def enviadas_desde(self, desde: str, company: str | None = None) -> int:
        """Candidaturas enviadas (solas o a mano) desde una fecha ISO; opcionalmente de una empresa."""
        rows = self.conn.execute(
            """SELECT company FROM jobs WHERE (envio_estado = 'enviada' AND envio_at >= ?)
               OR (status IN ('aplicada', 'entrevista', 'oferta', 'rechazada') AND applied_at >= ?)""",
            (desde, desde[:10]),
        ).fetchall()
        if company is None:
            return len(rows)
        key = company_key(company)
        return sum(1 for r in rows if company_key(r["company"] or "") == key)

    def respuestas_guardadas(self) -> dict[str, str]:
        rows = self.conn.execute("SELECT pregunta, respuesta FROM respuestas_guardadas ORDER BY pregunta").fetchall()
        return {r["pregunta"]: r["respuesta"] for r in rows}

    def guardar_respuesta(self, pregunta: str, respuesta: str) -> None:
        if not normalize(pregunta):  # sin etiqueta legible no hay a qué pregunta asociarla
            return
        self.conn.execute(
            "INSERT OR REPLACE INTO respuestas_guardadas (clave, pregunta, respuesta, updated_at) VALUES (?, ?, ?, ?)",
            (normalize(pregunta), pregunta, respuesta, now()),
        )
        self.conn.commit()

    def borrar_respuesta(self, pregunta: str) -> None:
        self.conn.execute("DELETE FROM respuestas_guardadas WHERE clave = ?", (normalize(pregunta),))
        self.conn.commit()

    # ---------- caché de ATS por empresa ----------
    def get_board(self, company_key: str, max_age_days: int = 14) -> sqlite3.Row | None:
        row = self.conn.execute("SELECT * FROM ats_boards WHERE company_key = ?", (company_key,)).fetchone()
        if row and datetime.fromisoformat(row["checked_at"]) > datetime.now() - timedelta(days=max_age_days):
            return row
        return None

    def set_board(self, company_key: str, ats: str | None, slug: str | None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO ats_boards (company_key, ats, slug, checked_at) VALUES (?, ?, ?, ?)",
            (company_key, ats, slug, now()),
        )
        self.conn.commit()

    # ---------- ejecuciones ----------
    def start_run(self) -> int:
        cur = self.conn.execute("INSERT INTO runs (started_at) VALUES (?)", (now(),))
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, status: str, summary: str) -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at = ?, status = ?, summary = ? WHERE id = ?", (now(), status, summary, run_id)
        )
        self.conn.commit()

    def last_run(self) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()


def _job_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for k in ("criteria", "score_json", "ats_questions"):
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except json.JSONDecodeError:
                pass
    return d

