"""Ofertas de LinkedIn vía su vista pública (sin iniciar sesión).

Usa las mismas páginas que ve cualquiera sin cuenta, con pausas entre peticiones.
No usa tu cuenta de LinkedIn: así no arriesgas un bloqueo por automatización.
"""
from __future__ import annotations

import logging
import random
import re
import time
from typing import Any
from urllib.parse import unquote, urlencode

import httpx2 as httpx
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    ),
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}


class LinkedInBlocked(Exception):
    """LinkedIn devolvió el muro de inicio de sesión varias veces seguidas."""


class LinkedInClient:
    def __init__(self, pause_min: float = 2.0, pause_max: float = 4.5, client: httpx.Client | None = None):
        self.pause_min, self.pause_max = pause_min, pause_max
        self.http = client or httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True)
        self._last = 0.0

    def _get(self, url: str, retries: int = 3) -> str:
        for attempt in range(retries + 1):
            wait = random.uniform(self.pause_min, self.pause_max) - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                resp = self.http.get(url)
            except httpx.HTTPError as e:
                log.warning("LinkedIn: error de red (%s), reintento %d", e, attempt + 1)
                time.sleep(5 * (attempt + 1))
                continue
            if resp.status_code == 404:
                return ""
            if resp.status_code == 200 and not _is_authwall(resp.text):
                return resp.text
            if attempt == retries:
                break  # no tiene sentido esperar tras el último intento
            backoff = 10 * (attempt + 1) ** 2
            log.warning("LinkedIn frena las peticiones (HTTP %s); espero %ss", resp.status_code, backoff)
            time.sleep(backoff)
        raise LinkedInBlocked(url)

    def search(
        self, keywords: str, location: str, days: int = 7, remote: bool = False,
        experience: list[int] | None = None, max_results: int = 50,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"keywords": keywords, "location": location, "f_TPR": f"r{days * 86400}"}
        if remote:
            params["f_WT"] = "2"
        if experience:
            params["f_E"] = ",".join(str(e) for e in experience)
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        start = 0
        while len(results) < max_results:
            html = self._get(f"{SEARCH_URL}?{urlencode({**params, 'start': start})}")
            cards = parse_search(html)
            if not cards:
                break
            new = [c for c in cards if c["source_id"] not in seen]
            if not new:
                break
            for c in new:
                seen.add(c["source_id"])
            results.extend(new)
            start += len(cards)
        return results[:max_results]

    def detail(self, job_id: str) -> dict[str, Any]:
        return parse_detail(self._get(DETAIL_URL.format(id=job_id)))


def _is_authwall(html: str) -> bool:
    head = html[:3000]
    return 'http-equiv="refresh"' in head and "linkedin.com" in head and "base-card" not in html


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip() if el else ""


def parse_search(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    jobs = []
    for card in soup.select("div.base-search-card[data-entity-urn]"):
        m = re.search(r"jobPosting:(\d+)", card["data-entity-urn"])
        if not m:
            continue
        link = card.select_one("a.base-card__full-link")
        url = link["href"].split("?")[0] if link and link.has_attr("href") else None
        time_el = card.select_one("time")
        jobs.append({
            "source": "linkedin",
            "source_id": m.group(1),
            "url": url or f"https://www.linkedin.com/jobs/view/{m.group(1)}",
            "title": _text(card.select_one(".base-search-card__title")),
            "company": _text(card.select_one(".base-search-card__subtitle")),
            "location": _text(card.select_one(".job-search-card__location")),
            "posted_at": time_el["datetime"] if time_el and time_el.has_attr("datetime") else None,
        })
    return jobs


def parse_detail(html: str) -> dict[str, Any]:
    if not html:
        return {}
    soup = BeautifulSoup(html, "html.parser")
    desc_el = soup.select_one(".show-more-less-html__markup") or soup.select_one(".description__text")
    criteria = {}
    for item in soup.select(".description__job-criteria-item"):
        k = _text(item.select_one(".description__job-criteria-subheader"))
        v = _text(item.select_one(".description__job-criteria-text"))
        if k:
            criteria[k] = v
    applicants = _text(soup.select_one(".num-applicants__caption"))
    offsite = bool(soup.select_one('[data-svg-class-name="apply-button__offsite-apply-icon-svg"]')) or (
        "apply-link-offsite" in html
    )
    apply_url = None
    code = soup.select_one("code#applyUrl")
    if code:  # a veces LinkedIn deja el enlace externo dentro de un comentario HTML
        m = re.search(r'url=([^"&]+)', str(code)) or re.search(r'"(https?://[^"]+)"', str(code))
        if m:
            apply_url = unquote(m.group(1))
    location = next((e for e in soup.select(".topcard__flavor--bullet")
                     if "applicant" not in _text(e).lower() and "solicitud" not in _text(e).lower()), None)
    return {
        "title": _text(soup.select_one(".top-card-layout__title")),
        "company": _text(soup.select_one(".topcard__org-name-link")),
        "location": _text(location),
        "description": html_to_text(desc_el) if desc_el else "",
        "criteria": criteria,
        "applicants": applicants,
        "offsite": offsite,
        "closed": bool(soup.select_one("[class*=closed-job]")) or bool(re.search(
            r"No longer accepting applications|Ya no se aceptan solicitudes", html, re.I)),
        "apply_url": apply_url,
    }


def html_to_text(el_or_html) -> str:
    """HTML -> texto legible conservando párrafos y viñetas."""
    soup = el_or_html if hasattr(el_or_html, "find_all") else BeautifulSoup(el_or_html or "", "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for li in soup.find_all("li"):
        li.insert_before("\n• ")
    for tag in soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "ul", "ol"]):
        tag.insert_after("\n")
    text = soup.get_text()
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return "\n".join(line.strip() for line in text.splitlines()).strip()



def parse_jobposting(html: str) -> dict[str, Any] | None:
    """Oferta de cualquier web de empleo que publique datos estructurados (schema.org JobPosting)."""
    import json
    soup = BeautifulSoup(html, "html.parser")
    for sc in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(sc.string or "")
        except json.JSONDecodeError:
            continue
        for d in (data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []):
            if not isinstance(d, dict) or d.get("@type") != "JobPosting":
                continue
            locs = d.get("jobLocation") or []
            locs = locs if isinstance(locs, list) else [locs]
            lugares = []
            for l in locs:
                a = (l or {}).get("address") or {}
                if isinstance(a, dict):
                    lugares.append(", ".join(filter(None, [a.get("addressLocality"), a.get("addressRegion") or a.get("addressCountry")])))
            org = d.get("hiringOrganization") or {}
            return {
                "title": (d.get("title") or "").strip(),
                "company": (org.get("name") if isinstance(org, dict) else str(org)) or "",
                "location": "; ".join(filter(None, lugares)) or ("Remote" if d.get("jobLocationType") else ""),
                "posted_at": (d.get("datePosted") or "")[:10] or None,
                "description": html_to_text(d.get("description") or ""),
            }
    return None
