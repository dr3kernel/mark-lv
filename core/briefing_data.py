"""
core/briefing_data.py — Structured weather and news fetcher for the morning briefing.

Features:
- Weather: Open-Meteo API (free public, no API key).
  Geocodes 'São Luís' (verifying Maranhão, Brasil), fetches current temperature,
  apparent temperature, WMO weather condition (pt-BR), precipitation probability,
  and min/max forecast. Cached in-memory for 10 minutes.
- News: Parallel RSS/Atom fetching from official Brazilian outlets
  (G1 Maranhão, Imirante, Agência Brasil, CNN Brasil).
  Validates title/link/date, discards items older than 48 hours, deduplicates by URL
  and normalized title, and limits to 5 items (prioritizing Maranhão).
- Resilience: Individual ~4s timeout, overall briefing deadline ~8s. Failure of one
  service or feed does not block the briefing. Reports which services failed.
- Prompt Safety: All remote data is sanitized and wrapped using core.prompt_safety.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
import email.utils
import html
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Optional, List, Dict, Any, Tuple
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from core.prompt_safety import sanitize_text, wrap_untrusted

logger = logging.getLogger("jarvis")

def _get_local_time_hm() -> str:
    try:
        from core.time_utils import get_current_time_str
        return get_current_time_str("%H:%M")
    except Exception:
        return datetime.now().strftime("%H:%M")

# ── WMO Weather Code Translation (pt-BR) ────────────────────────────────────

WMO_WEATHER_CODES: Dict[int, str] = {
    0: "céu limpo",
    1: "predominantemente limpo",
    2: "parcialmente nublado",
    3: "encoberto",
    45: "nevoeiro",
    48: "nevoeiro com depósito de geada",
    51: "chuvisco leve",
    53: "chuvisco moderado",
    55: "chuvisco denso",
    56: "chuvisco congelante leve",
    57: "chuvisco congelante denso",
    61: "chuva fraca",
    63: "chuva moderada",
    65: "chuva forte",
    66: "chuva congelante leve",
    67: "chuva congelante forte",
    71: "queda de neve leve",
    73: "queda de neve moderada",
    75: "queda de neve forte",
    77: "grãos de neve",
    80: "pancadas de chuva fracas",
    81: "pancadas de chuva moderadas",
    82: "pancadas de chuva violentas",
    85: "pancadas de neve fracas",
    86: "pancadas de neve fortes",
    95: "tempestade com trovoadas",
    96: "tempestade com granizo leve",
    99: "tempestade com granizo forte",
}

# ── Verified Feed Configurations ─────────────────────────────────────────────

NEWS_FEEDS: List[Tuple[str, str, bool]] = [
    # (Nome da Fonte, URL do Feed, Regional Maranhão)
    ("G1 Maranhão", "https://g1.globo.com/dynamo/ma/maranhao/rss2.xml", True),
    ("Imirante", "https://imirante.com/rss/", True),
    ("Agência Brasil", "https://agenciabrasil.ebc.com.br/rss/ultimasnoticias/feed.xml", False),
    ("CNN Brasil", "https://www.cnnbrasil.com.br/feed/", False),
]

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) JARVIS-Mark-LV/1.0"


# ── Data Models ─────────────────────────────────────────────────────────────

@dataclass
class WeatherInfo:
    city: str = "São Luís"
    state: str = "MA"
    country: str = "Brasil"
    temp_c: float = 0.0
    apparent_temp_c: float = 0.0
    condition: str = "tempo estável"
    precipitation_prob: Optional[int] = None
    temp_min_c: Optional[float] = None
    temp_max_c: Optional[float] = None
    fetched_at: str = ""

    def summary_spoken(self) -> str:
        parts = [f"{self.city}: temperatura de {self.temp_c:.1f}°C com sensação de {self.apparent_temp_c:.1f}°C"]
        if self.condition:
            parts.append(f"condição de {self.condition}")
        if self.temp_min_c is not None and self.temp_max_c is not None:
            parts.append(f"máxima prevista de {self.temp_max_c:.1f}°C e mínima de {self.temp_min_c:.1f}°C")
        if self.precipitation_prob is not None:
            parts.append(f"probabilidade de chuva em {self.precipitation_prob}%")
        return ", ".join(parts) + "."


@dataclass
class NewsItem:
    title: str
    source: str
    link: str
    published_at: str
    age_hours: float
    regional: bool = False

    def normalized_title(self) -> str:
        return re.sub(r"[\W_]+", "", self.title.lower())


@dataclass
class BriefingData:
    weather: Optional[WeatherInfo] = None
    news: List[NewsItem] = field(default_factory=list)
    failed_services: List[str] = field(default_factory=list)
    timings_ms: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "weather": {
                "city": self.weather.city,
                "state": self.weather.state,
                "country": self.weather.country,
                "temp_c": self.weather.temp_c,
                "apparent_temp_c": self.weather.apparent_temp_c,
                "condition": self.weather.condition,
                "precipitation_prob": self.weather.precipitation_prob,
                "temp_min_c": self.weather.temp_min_c,
                "temp_max_c": self.weather.temp_max_c,
                "fetched_at": self.weather.fetched_at,
            } if self.weather else None,
            "news": [
                {
                    "title": n.title,
                    "source": n.source,
                    "link": n.link,
                    "published_at": n.published_at,
                    "age_hours": n.age_hours,
                    "regional": n.regional,
                } for n in self.news
            ],
            "failed_services": list(self.failed_services),
            "timings_ms": dict(self.timings_ms),
            "cached_at": datetime.now().isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> BriefingData:
        w_data = data.get("weather")
        weather = None
        if isinstance(w_data, dict):
            weather = WeatherInfo(
                city=w_data.get("city", "São Luís"),
                state=w_data.get("state", "MA"),
                country=w_data.get("country", "Brasil"),
                temp_c=float(w_data.get("temp_c", 0.0)),
                apparent_temp_c=float(w_data.get("apparent_temp_c", 0.0)),
                condition=w_data.get("condition", "tempo estável"),
                precipitation_prob=w_data.get("precipitation_prob"),
                temp_min_c=w_data.get("temp_min_c"),
                temp_max_c=w_data.get("temp_max_c"),
                fetched_at=w_data.get("fetched_at", ""),
            )
        news = []
        for n_data in data.get("news", []):
            if isinstance(n_data, dict):
                news.append(
                    NewsItem(
                        title=n_data.get("title", ""),
                        source=n_data.get("source", ""),
                        link=n_data.get("link", ""),
                        published_at=n_data.get("published_at", ""),
                        age_hours=float(n_data.get("age_hours", 0.0)),
                        regional=bool(n_data.get("regional", False)),
                    )
                )
        return cls(
            weather=weather,
            news=news,
            failed_services=list(data.get("failed_services", [])),
            timings_ms=dict(data.get("timings_ms", {})),
        )

    def to_ui_display(self) -> str:
        """Structured text for display in the UI content drawer."""
        lines = []
        # Header / Clima
        lines.append("=== CLIMA — SÃO LUÍS, MARANHÃO ===")
        if self.weather:
            w = self.weather
            lines.append(f"Condição:  {w.condition.capitalize()}")
            lines.append(f"Atual:     {w.temp_c:.1f}°C (Sensação térmica: {w.apparent_temp_c:.1f}°C)")
            if w.temp_min_c is not None and w.temp_max_c is not None:
                lines.append(f"Previsão:  Mínima {w.temp_min_c:.1f}°C / Máxima {w.temp_max_c:.1f}°C")
            if w.precipitation_prob is not None:
                lines.append(f"Chuva:     Probabilidade de {w.precipitation_prob}%")
        else:
            lines.append("Dados meteorológicos indisponíveis no momento.")
        lines.append("")

        # Notícias
        lines.append("=== NOTÍCIAS RECENTES ===")
        if self.news:
            for idx, item in enumerate(self.news, 1):
                badge = "[MA]" if item.regional else "[BR]"
                lines.append(f"{idx}. {badge} {item.title}")
                lines.append(f"   Fonte: {item.source} • Publicado: {item.published_at}")
                lines.append(f"   Link:  {item.link}")
                lines.append("")
        else:
            lines.append("Nenhuma notícia recente disponível no momento.")
            lines.append("")

        # Diagnóstico de Serviços
        lines.append("=== STATUS DE SERVIÇOS ===")
        if self.failed_services:
            for svc in self.failed_services:
                lines.append(f"[!] {svc}")
        else:
            lines.append("[OK] Todos os serviços de dados responderam com sucesso.")

        return "\n".join(lines).strip()

    def to_prompt(
        self,
        user_name: str = "",
        lang: str = "pt-BR",
        time_str: str = "",
        session_context: str = "",
    ) -> str:
        """Prompt instructions for Gemini Live direct morning briefing."""
        raw_info = []

        # Weather text
        if self.weather:
            raw_info.append(f"Clima atual em {self.weather.summary_spoken()}")
        else:
            raw_info.append("Serviço de clima: indisponível.")

        # News text (top 3 for spoken summary)
        if self.news:
            raw_info.append("Notícias recentes verificadas:")
            for i, item in enumerate(self.news[:3], 1):
                raw_info.append(f"{i}) ({item.source}) {item.title}")
        else:
            raw_info.append("Notícias: nenhuma notícia pôde ser obtida.")

        if self.failed_services:
            raw_info.append("Serviços com falha: " + "; ".join(self.failed_services))

        # Wrap in untrusted safety container
        content_block = wrap_untrusted("\n".join(raw_info), rotulo="dados_briefing_externos", max_chars=3000)

        # Instructions for spoken synthesis
        prompt_lines = [
            content_block,
            "",
            "Instruções para o briefing matinal falado direto (sem fala de espera):",
            f"1. Fale em português brasileiro ({lang}). Adote o tom de assistente pessoal elegante, calmo, rápido e conciso. "
            "Inicie imediatamente com o briefing, sem dizer frases de espera (como 'aguarde' ou 'estou preparando').",
        ]
        greeting_parts = ["2. Abra com uma saudação curta e contextual ao horário"]
        if time_str:
            greeting_parts.append(f" (agora são {time_str})")
        if user_name:
            greeting_parts.append(f", dirigindo-se a ele como '{sanitize_text(user_name, max_chars=30)}'")
        greeting_parts.append(".")
        prompt_lines.append("".join(greeting_parts))

        if session_context:
            prompt_lines.append(f"3. {session_context.strip()}")

        prompt_lines.extend([
            "4. Apresente o clima atual e a previsão para São Luís, MA em 1 a 2 frases curtas e objetivas.",
            "5. Se houver notícias nos dados acima, cite brevemente 3 manchetes com uma frase curta para cada (indicando a fonte de cada uma). "
            "NÃO leia links nem datas completas em voz alta (informe que os detalhes completos estão no painel na tela). "
            "Se não houver notícias nos dados acima, informe honestamente que as notícias não puderam ser carregadas sem inventar nenhuma notícia.",
            "6. Se houver serviços com falha nos dados acima (incluindo Spotify ou feeds), mencione brevemente quais falharam em 1 frase curta.",
            "7. Finalize com um convite curto para a próxima tarefa.",
            "8. Mantenha a resposta falada em no máximo 4 a 6 frases curtas. Não execute nenhuma ferramenta (tool call).",
        ])
        return "\n".join(prompt_lines)


# ── In-Memory Caches ────────────────────────────────────────────────────────

_weather_cache: Optional[Tuple[float, WeatherInfo]] = None
_geo_cache: Optional[Tuple[float, float, str, str]] = None  # (lat, lon, city, state)


def clear_caches() -> None:
    """Clear in-memory weather and geocoding caches."""
    global _weather_cache, _geo_cache
    _weather_cache = None
    _geo_cache = None


# ── Weather Fetcher (Open-Meteo) ─────────────────────────────────────────────

def _sync_fetch_url(url: str, timeout: float = 4.0) -> bytes:
    """Fetch URL with custom User-Agent and timeout."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _resolve_coordinates(city_query: str = "Sao Luis", timeout: float = 4.0) -> Tuple[float, float, str, str]:
    """Geocode city using Open-Meteo Geocoding API, validating state is Maranhão."""
    global _geo_cache
    if _geo_cache is not None:
        return _geo_cache

    try:
        url = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(city_query)}&count=5&language=pt&format=json"
        data = json.loads(_sync_fetch_url(url, timeout=timeout).decode("utf-8"))

        results = data.get("results", [])
        target = None
        for r in results:
            # Match São Luís in Maranhão, Brazil
            if r.get("country_code") == "BR" and "Maranh" in r.get("admin1", ""):
                target = r
                break

        if not target and results:
            for r in results:
                if r.get("country_code") == "BR":
                    target = r
                    break
            if not target:
                target = results[0]

        if target:
            lat = float(target["latitude"])
            lon = float(target["longitude"])
            name = target.get("name", "São Luís")
            admin1 = target.get("admin1", "Maranhão")
            _geo_cache = (lat, lon, name, admin1)
            return _geo_cache
    except Exception:
        pass

    # Hardcoded official coordinates for São Luís, Maranhão as resilient fallback
    _geo_cache = (-2.52972, -44.30278, "São Luís", "Maranhão")
    return _geo_cache


def fetch_weather_sync(timeout: float = 4.0) -> WeatherInfo:
    """Fetch structured weather from Open-Meteo with caching."""
    global _weather_cache
    now = time.monotonic()
    if _weather_cache is not None:
        cached_time, cached_info = _weather_cache
        if (now - cached_time) < 600.0:  # 10 minutes cache
            return cached_info

    lat, lon, city_name, state_name = _resolve_coordinates("Sao Luis", timeout=timeout)

    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,apparent_temperature,precipitation,weather_code"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
        "&timezone=auto"
    )
    raw = _sync_fetch_url(url, timeout=timeout)
    data = json.loads(raw.decode("utf-8"))

    current = data.get("current", {})
    daily = data.get("daily", {})

    wcode = int(current.get("weather_code", 0))
    cond = WMO_WEATHER_CODES.get(wcode, "tempo estável")

    temp = float(current.get("temperature_2m", 0.0))
    app_temp = float(current.get("apparent_temperature", temp))

    max_t = None
    min_t = None
    precip_prob = None

    if daily.get("temperature_2m_max"):
        try:
            max_t = float(daily["temperature_2m_max"][0])
        except (IndexError, TypeError, ValueError):
            pass

    if daily.get("temperature_2m_min"):
        try:
            min_t = float(daily["temperature_2m_min"][0])
        except (IndexError, TypeError, ValueError):
            pass

    if daily.get("precipitation_probability_max"):
        try:
            precip_prob = int(daily["precipitation_probability_max"][0])
        except (IndexError, TypeError, ValueError):
            pass

    info = WeatherInfo(
        city="São Luís",
        state="MA",
        country="Brasil",
        temp_c=round(temp, 1),
        apparent_temp_c=round(app_temp, 1),
        condition=cond,
        precipitation_prob=precip_prob,
        temp_min_c=round(min_t, 1) if min_t is not None else None,
        temp_max_c=round(max_t, 1) if max_t is not None else None,
        fetched_at=_get_local_time_hm(),
    )

    _weather_cache = (now, info)
    return info


# ── News RSS/Atom Parser ────────────────────────────────────────────────────

def _parse_pubdate(date_str: str) -> Optional[datetime]:
    """Parse RFC 2822 or ISO 8601 date string to UTC datetime."""
    if not date_str:
        return None
    date_str = date_str.strip()
    # Try RFC 2822
    try:
        dt = email.utils.parsedate_to_datetime(date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass

    # Try ISO 8601
    try:
        dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass

    return None


def _parse_rss_items(xml_bytes: bytes, source_name: str, regional: bool) -> List[NewsItem]:
    """Parse XML string and return validated NewsItems."""
    root = ET.fromstring(xml_bytes)
    now_utc = datetime.now(timezone.utc)
    max_age = timedelta(hours=48)
    items: List[NewsItem] = []

    # Check for RSS <item> or Atom <entry>
    xml_items = root.findall(".//item")
    is_atom = False
    if not xml_items:
        xml_items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
        is_atom = True

    for node in xml_items:
        if is_atom:
            raw_title = node.findtext("{http://www.w3.org/2005/Atom}title") or ""
            link_el = node.find("{http://www.w3.org/2005/Atom}link")
            raw_link = link_el.get("href", "") if link_el is not None else ""
            raw_date = (
                node.findtext("{http://www.w3.org/2005/Atom}published")
                or node.findtext("{http://www.w3.org/2005/Atom}updated")
                or ""
            )
        else:
            raw_title = node.findtext("title") or ""
            raw_link = node.findtext("link") or ""
            raw_date = node.findtext("pubDate") or ""

        # Unescape HTML entities, sanitize length and injection markers
        title = sanitize_text(html.unescape(raw_title.strip()), max_chars=180)
        link = raw_link.strip()

        # Basic validations
        if not title or not link or not link.startswith("http"):
            continue

        dt = _parse_pubdate(raw_date)
        if dt is None:
            continue

        # Discard older than 48 hours or published in distant future (with 1h clock skew allowance)
        age = now_utc - dt
        if age < timedelta(minutes=-60) or age > max_age:
            continue

        formatted_date = dt.astimezone(timezone(timedelta(hours=-3))).strftime("%d/%m %H:%M")
        age_hours = max(0.0, round(age.total_seconds() / 3600.0, 1))

        items.append(
            NewsItem(
                title=title,
                source=source_name,
                link=link,
                published_at=formatted_date,
                age_hours=age_hours,
                regional=regional,
            )
        )

    return items


def fetch_single_feed_sync(source_name: str, url: str, regional: bool, timeout: float = 4.0) -> List[NewsItem]:
    """Synchronously fetch and parse a single RSS feed."""
    xml_data = _sync_fetch_url(url, timeout=timeout)
    return _parse_rss_items(xml_data, source_name, regional)


async def fetch_news_parallel(timeout: float = 4.0) -> Tuple[List[NewsItem], List[str]]:
    """Fetch news from all configured feeds in parallel with error isolation."""
    loop = asyncio.get_running_loop()

    async def _fetch_one(name: str, url: str, regional: bool):
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, fetch_single_feed_sync, name, url, regional, timeout),
                timeout=timeout + 0.5,
            )
        except Exception as e:
            err_msg = type(e).__name__
            return (name, err_msg)

    tasks = [_fetch_one(name, url, reg) for name, url, reg in NEWS_FEEDS]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    all_items: List[NewsItem] = []
    failed_feeds: List[str] = []

    for res in results:
        if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], str):
            failed_feeds.append(f"Feed '{res[0]}' indisponível ({res[1]})")
        elif isinstance(res, list):
            all_items.extend(res)
        elif isinstance(res, Exception):
            failed_feeds.append(f"Falha de rede em feed ({type(res).__name__})")

    # Deduplication by link and normalized title
    seen_links = set()
    seen_titles = set()
    deduped: List[NewsItem] = []

    # Sort: Regional items first, then newer items first
    all_items.sort(key=lambda x: (not x.regional, x.age_hours))

    for item in all_items:
        clean_link = item.link.split("?")[0].rstrip("/")
        norm_title = item.normalized_title()
        if clean_link in seen_links or norm_title in seen_titles:
            continue
        seen_links.add(clean_link)
        seen_titles.add(norm_title)
        deduped.append(item)
        if len(deduped) >= 5:
            break

    return deduped, failed_feeds


# ── Full Briefing Orchestrator ──────────────────────────────────────────────

async def fetch_briefing_data(
    weather_timeout: float = 2.0,
    news_timeout: float = 2.0,
    overall_timeout: float = 2.5,
) -> BriefingData:
    """Fetch weather and news in parallel within the overall deadline."""
    t0 = time.monotonic()
    loop = asyncio.get_running_loop()

    # Weather task
    async def _get_weather():
        try:
            w = await asyncio.wait_for(
                loop.run_in_executor(None, fetch_weather_sync, weather_timeout),
                timeout=weather_timeout + 0.5,
            )
            return w, None
        except Exception as e:
            return None, f"Clima Open-Meteo indisponível ({type(e).__name__})"

    # News task
    async def _get_news():
        try:
            return await asyncio.wait_for(
                fetch_news_parallel(timeout=news_timeout),
                timeout=overall_timeout,
            )
        except Exception as e:
            return [], [f"Notícias indisponíveis ({type(e).__name__})"]

    # Run in parallel with overall deadline
    weather_task = asyncio.create_task(_get_weather())
    news_task = asyncio.create_task(_get_news())

    try:
        (weather_info, weather_err), (news_items, news_errs) = await asyncio.wait_for(
            asyncio.gather(weather_task, news_task),
            timeout=overall_timeout,
        )
    except asyncio.TimeoutError:
        weather_info = None
        weather_err = "Tempo limite total do briefing excedido"
        news_items = []
        news_errs = ["Tempo limite total de notícias excedido"]

    elapsed_total = round((time.monotonic() - t0) * 1000, 1)

    failed: List[str] = []
    if weather_err:
        failed.append(weather_err)
    if news_errs:
        failed.extend(news_errs)

    result = BriefingData(
        weather=weather_info,
        news=news_items,
        failed_services=failed,
        timings_ms={"total_ms": elapsed_total},
    )

    if result.weather or result.news:
        save_briefing_cache(result)

    return result


# ── Briefing Cache Persistence ──────────────────────────────────────────────

BRIEFING_CACHE_FILE = Path(__file__).resolve().parent.parent / "memory" / "briefing_cache.json"


def save_briefing_cache(briefing: BriefingData, filepath: Optional[str] = None) -> bool:
    """Save briefing data to persistent disk cache."""
    try:
        path = Path(filepath) if filepath else BRIEFING_CACHE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(briefing.to_dict(), f, indent=2, ensure_ascii=False)
        return True
    except Exception as e:
        logger.warning(f"[Briefing] Cache save failed: {e}")
        return False


def load_briefing_cache(filepath: Optional[str] = None) -> Optional[BriefingData]:
    """Load cached briefing data from disk if available."""
    try:
        path = Path(filepath) if filepath else BRIEFING_CACHE_FILE
        if not path.exists():
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return BriefingData.from_dict(data)
    except Exception as e:
        logger.warning(f"[Briefing] Cache load failed: {e}")
        return None

