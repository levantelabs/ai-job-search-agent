"""Seguir una oferta hasta la web de empleo de la empresa (ATS).

Cuando LinkedIn manda a la web de la empresa, el enlace exacto solo se ve con sesión iniciada.
Así que buscamos el portal de empleo de la empresa en los ATS más comunes (Ashby, Greenhouse,
Lever, Workable, SmartRecruiters), que tienen API pública, y localizamos la misma oferta por el título.
Si conoces el enlace, puedes pegarlo en el dashboard y se resuelve directamente.
"""
from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from typing import Any, Callable
from urllib.parse import urlparse

import httpx2 as httpx

from .db import COMPANY_SUFFIXES, company_key, normalize
from .linkedin import html_to_text

log = logging.getLogger(__name__)

MIN_MATCH = 0.85


@dataclass
class AtsJob:
    ats: str
    slug: str
    title: str
    url: str
    apply_url: str
    location: str = ""
    description: str = ""
    job_id: str = ""
    questions: list[dict[str, Any]] = field(default_factory=list)
    match: float = 1.0
    remote: bool = False
    posted: str = ""  # fecha de publicación AAAA-MM-DD, si el portal la da


# ---------------------------------------------------------------- boards por ATS
def _ashby(http: httpx.Client, slug: str, title: str = "") -> list[AtsJob]:
    r = http.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    if r.status_code != 200:
        return []
    return [
        AtsJob(
            ats="ashby", slug=slug, job_id=j.get("id", ""), title=j.get("title", ""),
            url=j.get("jobUrl", ""), apply_url=j.get("applyUrl") or j.get("jobUrl", ""),
            location=", ".join(filter(None, [j.get("location")] + [
                s.get("location") for s in j.get("secondaryLocations") or [] if isinstance(s, dict)
            ])),
            remote=bool(j.get("isRemote")), posted=(j.get("publishedAt") or "")[:10],
            description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", "")),
        )
        for j in r.json().get("jobs", [])
        if j.get("isListed", True)
    ]


def _greenhouse(http: httpx.Client, slug: str, title: str = "") -> list[AtsJob]:
    r = http.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", params={"content": "true"})
    if r.status_code != 200:
        return []
    import html as _html
    return [
        AtsJob(
            ats="greenhouse", slug=slug, job_id=str(j["id"]), title=j.get("title", ""),
            url=j.get("absolute_url", ""), apply_url=j.get("absolute_url", ""),
            location=(j.get("location") or {}).get("name", ""),
            description=html_to_text(_html.unescape(j.get("content") or "")),
            posted=(j.get("first_published") or "")[:10],
        )
        for j in r.json().get("jobs", [])
    ]


def _lever(http: httpx.Client, slug: str, title: str = "") -> list[AtsJob]:
    r = http.get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"})
    if r.status_code != 200 or not isinstance(r.json(), list):
        return []
    out = []
    for j in r.json():
        parts = [j.get("openingPlain"), j.get("descriptionBodyPlain") or j.get("descriptionPlain")]
        for lst in j.get("lists") or []:
            parts.append(f"{lst.get('text', '')}\n{html_to_text(lst.get('content', ''))}")
        parts.append(j.get("additionalPlain"))
        cats = j.get("categories") or {}
        out.append(AtsJob(
            ats="lever", slug=slug, job_id=j.get("id", ""), title=j.get("text", ""),
            url=j.get("hostedUrl", ""), apply_url=j.get("applyUrl") or j.get("hostedUrl", ""),
            location=", ".join(cats.get("allLocations") or [cats.get("location", "")]),
            description="\n\n".join(p for p in parts if p),
            posted=time.strftime("%Y-%m-%d", time.gmtime(j["createdAt"] / 1000)) if j.get("createdAt") else "",
        ))
    return out


def _workable(http: httpx.Client, slug: str, title: str = "") -> list[AtsJob]:
    r = http.get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", params={"details": "true"})
    if r.status_code != 200:
        return []
    out = []
    for j in r.json().get("jobs") or []:
        url = j.get("url") or j.get("application_url") or ""
        out.append(AtsJob(
            ats="workable", slug=slug, job_id=j.get("shortcode", ""), title=j.get("title", ""),
            url=url, apply_url=j.get("application_url") or url,
            location=", ".join(filter(None, [j.get("city"), j.get("country")])),
            description=html_to_text(j.get("description", "")), posted=(j.get("published_on") or "")[:10],
        ))
    return out


def _smartrecruiters(http: httpx.Client, slug: str, title: str = "") -> list[AtsJob]:
    # Boards grandes (cientos de ofertas): se filtra por el título en la propia API.
    # Su buscador es estricto con títulos largos: si el título entero no da nada, probamos con el inicio.
    words = [w for w in normalize(title).split() if len(w) > 2]
    queries = [title, " ".join(words[:3])] if title else [""]
    content: list[dict] = []
    for q in dict.fromkeys(queries):
        params = {"limit": 100, **({"q": q} if q else {})}
        r = http.get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings", params=params)
        if r.status_code != 200:
            return []
        content = r.json().get("content", [])
        if content:
            break
    out = []
    for j in content:
        loc = j.get("location") or {}
        url = f"https://jobs.smartrecruiters.com/{slug}/{j['id']}"
        out.append(AtsJob(ats="smartrecruiters", slug=slug, job_id=j["id"], title=j.get("name", ""), url=url,
                          apply_url=url, location=", ".join(filter(None, [loc.get("city"), loc.get("country")])),
                          posted=(j.get("releasedDate") or "")[:10]))
    return out


def smartrecruiters_detail(http: httpx.Client, job: AtsJob) -> None:
    r = http.get(f"https://api.smartrecruiters.com/v1/companies/{job.slug}/postings/{job.job_id}")
    if r.status_code != 200:
        return
    d = r.json()
    sections = (d.get("jobAd") or {}).get("sections") or {}
    job.description = "\n\n".join(
        f"{sec.get('title', '')}\n{html_to_text(sec.get('text', ''))}".strip()
        for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
        if (sec := sections.get(key)) and sec.get("text")
    )
    job.url = d.get("postingUrl") or job.url
    job.apply_url = d.get("applyUrl") or job.url


def _personio(http: httpx.Client, slug: str, title: str = "") -> list[AtsJob]:
    r = http.get(f"https://{slug}.jobs.personio.de/xml", params={"language": "en"})
    if r.status_code != 200 or "<position>" not in r.text:
        return []
    out = []
    for pos in ET.fromstring(r.content).iter("position"):
        jid = pos.findtext("id", "")
        offices = [pos.findtext("office", "")] + [o.text or "" for o in pos.findall("additionalOffices/office")]
        desc = "\n\n".join(
            f"{d.findtext('name', '')}\n{html_to_text(d.findtext('value', ''))}"
            for d in pos.findall("jobDescriptions/jobDescription")
        )
        url = f"https://{slug}.jobs.personio.de/job/{jid}"
        out.append(AtsJob(ats="personio", slug=slug, job_id=jid, title=pos.findtext("name", ""), url=url,
                          apply_url=url, location=", ".join(o for o in offices if o), description=desc,
                          posted=(pos.findtext("createdAt") or "")[:10]))
    return out


_TT = "{https://teamtailor.com/locations}"


def _teamtailor(http: httpx.Client, slug: str, title: str = "") -> list[AtsJob]:
    """Teamtailor. El «slug» es el dominio del portal (p. ej. careers.empresa.com)."""
    r = http.get(f"https://{slug}/jobs.rss", params={"per_page": 1000})
    if r.status_code != 200 or "<rss" not in r.text:
        return []
    out = []
    for item in ET.fromstring(r.content).iter("item"):
        url = item.findtext("link", "")
        m = re.search(r"/jobs/(\d+)", url)
        if not m:
            continue
        sitios = []
        for loc in item.iter(f"{_TT}location"):
            ciudad = loc.findtext(f"{_TT}city") or loc.findtext(f"{_TT}name") or ""
            sitios.append(", ".join(x for x in (ciudad, loc.findtext(f"{_TT}country") or "") if x))
        try:
            posted = parsedate_to_datetime(item.findtext("pubDate", "")).date().isoformat()
        except ValueError:
            posted = ""
        out.append(AtsJob(ats="teamtailor", slug=slug, job_id=m.group(1), title=item.findtext("title", "").strip(),
                          url=url, apply_url=url, location="; ".join(s for s in sitios if s), posted=posted,
                          remote=item.findtext("remoteStatus") == "fully",
                          description=html_to_text(item.findtext("description", ""))))
    return out


def _retrying(send, tries: int = 3):
    """Workday y algunos portales devuelven 429 si se les pregunta seguido: esperar y reintentar."""
    for attempt in range(tries):
        r = send()
        if r.status_code != 429:
            return r
        time.sleep(5 * (attempt + 1) ** 2)
    return r


def _workday_parts(slug: str) -> tuple[str, str, str]:
    """slug = «tenant.wdN/sitio», p. ej. «salesforce.wd12/External_Career_Site»."""
    host, site = slug.split("/", 1)
    tenant = host.split(".")[0]
    return f"https://{host}.myworkdayjobs.com", tenant, site


def _workday(http: httpx.Client, slug: str, title: str = "") -> list[AtsJob]:
    # Workday no tiene un listado completo barato: se busca por texto (el título o un término).
    base, tenant, site = _workday_parts(slug)
    r = _retrying(lambda: http.post(f"{base}/wday/cxs/{tenant}/{site}/jobs",
                                    json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": title}))
    if r.status_code != 200:
        return []
    return [
        AtsJob(ats="workday", slug=slug, job_id=j["externalPath"], title=j.get("title", ""),
               url=f"{base}/{site}{j['externalPath']}", apply_url=f"{base}/{site}{j['externalPath']}",
               location=j.get("locationsText", ""))
        for j in r.json().get("jobPostings", []) if j.get("externalPath")
    ]


def workday_detail(http: httpx.Client, job: AtsJob) -> bool | None:
    """Completa la oferta. True si admite candidaturas, False si está cerrada, None si no respondió."""
    base, tenant, site = _workday_parts(job.slug)
    r = _retrying(lambda: http.get(f"{base}/wday/cxs/{tenant}/{site}{job.job_id}"))
    if r.status_code == 404:
        return False
    if r.status_code != 200:
        return None
    info = r.json().get("jobPostingInfo") or {}
    job.title = info.get("title") or job.title
    job.description = html_to_text(info.get("jobDescription", ""))
    job.posted = (info.get("startDate") or "")[:10] or job.posted
    job.location = info.get("location") or job.location
    job.url = job.apply_url = info.get("externalUrl") or job.url
    return info.get("canApply", True) is not False


BOARDS: dict[str, Callable[..., list[AtsJob]]] = {
    "ashby": _ashby, "greenhouse": _greenhouse, "lever": _lever, "workable": _workable,
    "smartrecruiters": _smartrecruiters, "personio": _personio, "workday": _workday,
    "teamtailor": _teamtailor,
}
# Los que se pueden adivinar a partir del nombre de la empresa (Workday necesita tenant y sitio).
DISCOVERABLE = ["ashby", "greenhouse", "lever", "workable", "smartrecruiters", "personio"]
# Los que devuelven el portal completo de una vez (sirven para ver si una oferta sigue publicada).
FULL_LISTING = {"ashby", "greenhouse", "lever", "workable", "personio", "teamtailor"}


def greenhouse_questions(http: httpx.Client, slug: str, job_id: str) -> list[dict[str, Any]]:
    """Preguntas del formulario de Greenhouse (las únicas que expone una API pública)."""
    r = http.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}", params={"questions": "true"})
    if r.status_code != 200:
        return []
    basic = {"first_name", "last_name", "email", "phone", "resume", "resume_text", "cover_letter",
             "cover_letter_text"}
    out = []
    for q in r.json().get("questions", []):
        names = {f.get("name") for f in q.get("fields", [])}
        if names & basic:
            continue
        options = [v.get("label") for f in q.get("fields", []) for v in f.get("values", []) if v.get("label")]
        out.append({"label": q.get("label", ""), "required": bool(q.get("required")), "options": options})
    return out


# ---------------------------------------------------------------- resolución
def slug_candidates(company: str) -> list[str]:
    words = normalize(company).split()
    core = [w for w in words if w not in COMPANY_SUFFIXES] or words
    cands = ["".join(core), "-".join(core), "".join(words), "-".join(words)]
    if len(core) > 1:
        cands.append(core[0])
    seen, out = set(), []
    for c in cands:
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def title_similarity(a: str, b: str) -> float:
    na, nb = normalize(a), normalize(b)
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def best_match(jobs: list[AtsJob], title: str, location: str = "") -> AtsJob | None:
    best, best_score = None, 0.0
    loc_words = set(normalize(location).split()) - {"spain", "espana"}
    for j in jobs:
        s = title_similarity(title, j.title)
        if loc_words and loc_words & set(normalize(j.location).split()):
            s += 0.02  # a igualdad de título, preferir la misma ciudad
        if s > best_score:
            best, best_score = j, s
    if best and best_score >= MIN_MATCH:
        best.match = round(min(best_score, 1.0), 3)
        return best
    return None


def parse_ats_url(url: str) -> tuple[str, str, str] | None:
    """(ats, slug, job_id) a partir de un enlace de oferta pegado a mano."""
    p = urlparse(url)
    host, parts = p.netloc.lower(), [x for x in p.path.split("/") if x]
    if host in ("jobs.ashbyhq.com", "ashbyhq.com", "www.ashbyhq.com") and parts:
        return "ashby", parts[0], parts[1] if len(parts) > 1 else ""
    if (host == "greenhouse.io" or host.endswith(".greenhouse.io")) and parts:
        m = re.search(r"/jobs/(\d+)", p.path)
        gh_jid = re.search(r"gh_jid=(\d+)", p.query)
        return "greenhouse", parts[0], (m or gh_jid).group(1) if (m or gh_jid) else ""
    if host in ("jobs.lever.co", "jobs.eu.lever.co") and parts:
        return "lever", parts[0], parts[1] if len(parts) > 1 else ""
    if host.endswith(".myworkdayjobs.com") and "job" in parts:
        i = parts.index("job")
        site = next((x for x in parts[:i] if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", x)), "")
        return "workday", f"{host.removesuffix('.myworkdayjobs.com')}/{site}", "/" + "/".join(parts[i:])
    if host.endswith((".jobs.personio.de", ".jobs.personio.com")) and "job" in parts:
        i = parts.index("job")
        return "personio", host.split(".")[0], parts[i + 1] if len(parts) > i + 1 else ""
    if host == "jobs.smartrecruiters.com" and len(parts) > 1:
        return "smartrecruiters", parts[0], parts[1].split("-")[0]
    if host == "apply.workable.com" and parts:
        return "workable", parts[0], parts[2] if len(parts) > 2 and parts[1] == "j" else ""
    # Teamtailor usa el dominio de cada empresa: se reconoce por la ruta /jobs/<id de 7 cifras>-<título>
    if m := re.search(r"/jobs/(\d{7})-[a-z0-9]", p.path):
        return "teamtailor", host, m.group(1)
    return None


class AtsResolver:
    def __init__(self, db=None, client: httpx.Client | None = None):
        self.db = db
        self.http = client or httpx.Client(timeout=20, follow_redirects=True,
                                           headers={"User-Agent": "jobhunt/1.0"})

    def _board_jobs(self, ats: str, slug: str, title: str = "") -> list[AtsJob]:
        try:
            return BOARDS[ats](self.http, slug, title)
        except (httpx.HTTPError, ValueError) as e:
            log.debug("ATS %s/%s falló: %s", ats, slug, e)
            return []

    def find(self, company: str, title: str, location: str = "") -> AtsJob | None:
        """Busca la oferta en el portal de empleo de la empresa. None si no aparece."""
        key = company_key(company)
        if not key:
            return None
        cached = self.db.get_board(key) if self.db else None
        if cached is not None:
            if not cached["ats"]:
                return None
            return self._finish(best_match(self._board_jobs(cached["ats"], cached["slug"], title), title, location))

        combos = [(ats, slug) for slug in slug_candidates(company) for ats in DISCOVERABLE]
        with ThreadPoolExecutor(max_workers=8) as pool:
            boards = list(pool.map(lambda c: (c, self._board_jobs(c[0], c[1], title)), combos))
        # Un portal sin esta oferta puede ser de otra empresa con el mismo nombre: solo vale si el título coincide.
        hits = [(c, best_match(jobs, title, location)) for c, jobs in boards]
        hits = [(c, h) for c, h in hits if h]
        if hits:
            (ats, slug), hit = max(hits, key=lambda x: x[1].match)
            if self.db:
                self.db.set_board(key, ats, slug)
            return self._finish(hit)
        if self.db:
            self.db.set_board(key, None, None)
        return None

    def from_url(self, url: str, title: str = "") -> AtsJob | None:
        parsed = parse_ats_url(url)
        if not parsed:
            return AtsJob(ats="manual", slug="", title=title, url=url, apply_url=url)
        ats, slug, job_id = parsed
        if ats == "workday":
            job = AtsJob(ats=ats, slug=slug, job_id=job_id, title=title, url=url, apply_url=url)
            workday_detail(self.http, job)
            return job
        jobs = self._board_jobs(ats, slug, title)
        hit = next((j for j in jobs if job_id and j.job_id == job_id), None) or best_match(jobs, title)
        if not hit:
            return AtsJob(ats=ats, slug=slug, title=title, url=url, apply_url=url)
        hit.match = 1.0
        return self._finish(hit)

    def _finish(self, job: AtsJob | None) -> AtsJob | None:
        if job and job.ats == "workday" and not job.description:
            try:
                workday_detail(self.http, job)
            except httpx.HTTPError:
                pass
        if job and job.ats == "smartrecruiters":
            try:
                smartrecruiters_detail(self.http, job)
            except httpx.HTTPError:
                pass
        if job and job.ats == "greenhouse" and job.job_id:
            try:
                job.questions = greenhouse_questions(self.http, job.slug, job.job_id)
            except httpx.HTTPError:
                pass
        return job

    # ------------------------------------------------------------ ¿sigue abierta?
    def is_live(self, ats: str, slug: str, job_id: str, cache: dict | None = None) -> bool | None:
        """True/False si podemos saberlo; None si el portal no respondió (entonces no se marca nada)."""
        try:
            if ats in FULL_LISTING:
                cache = cache if cache is not None else {}
                if (ats, slug) not in cache:
                    cache[(ats, slug)] = self._board_jobs(ats, slug)
                jobs = cache[(ats, slug)]
                return None if not jobs else any(j.job_id == job_id for j in jobs)
            if ats == "workday":
                return workday_detail(self.http, AtsJob(ats=ats, slug=slug, job_id=job_id, title="", url="",
                                                        apply_url=""))
            if ats == "smartrecruiters":
                r = self.http.get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{job_id}")
                if r.status_code == 404:
                    return False
                return r.json().get("active", True) if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None
        return None
