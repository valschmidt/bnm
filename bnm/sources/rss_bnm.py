"""Broadcast Notices to Mariners from NAVCEN's official GovDelivery RSS feeds.

NAVCEN lists a GovDelivery RSS feed (``https://public.govdelivery.com/topics/USDHSCG_<id>/feed.rss``)
for every USCG District and Sector at https://navcen.uscg.gov/subscribe-email-rss-feeds.
Unlike NAVCEN's interactive search page, the GovDelivery RSS feeds are directly
readable with conditional GET and need no email account or manual subscriptions.

Each run discovers the current district/sector feeds from NAVCEN's RSS index
page (falling back to a built-in catalog if the index page can't be reached),
fetches the feeds for the configured districts through ``CachedFetcher``, and
normalizes each RSS item into the common notice schema:

  - positions, bounding boxes, and radii are parsed from the text (``bnm.parse``);
  - ``CANCEL AT//DDHHMMZ MON YY`` lines set the expiry time; otherwise notices
    expire ``bnm_max_age_days`` after publication;
  - ``CANCELLATION/...`` notices, ``CANCEL BNM nnnn-yy`` lines, and ``SUMMARY``
    ``CANCEL MESSAGES: {...}`` blocks remove the BNMs they cancel (without
    cancelling a superseding notice named after ``SUPERSEDED BY`` / ``SUPERCEDED BY``);
  - a later item with the same sector + BNM number replaces an earlier one.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Iterable, List, Optional, Tuple
from urllib.parse import urljoin

from ..http import CachedFetcher
from ..normalize import make_feature
from ..parse import geometry_from_text
from . import SourceResult
from .email_bnm import (
    CANCEL_AT_RE,
    DISTRICT_NAMES,
    DISTRICT_NAME_RE,
    DISTRICT_RE,
    NAVCEN_BNM_URL,
    _html_to_text,
    _iso,
    bnm_numbers,
    parse_dtg,
)

log = logging.getLogger(__name__)

BNM_INDEX_URL = "https://navcen.uscg.gov/subscribe-email-rss-feeds"
GOVDELIVERY_RSS = "https://public.govdelivery.com/topics/{}/feed.rss"
TOPIC_ID_RE = re.compile(r"(USDHSCG_\d+)", re.I)

# Non-BNM feeds listed on NAVCEN's RSS subscription page.
SKIP_WORDS = ("gps", "nanu", "weather outlook", "cgsic", "subscribe to")

# Matches real GovDelivery BNM numbering styles including "CGD-E BNM 0542-26",
# "SEC BOS BNM 0136-26", "BNM SEC BOS 136-26", "BNM BOS 135-26".
RSS_BNM_RE = re.compile(
    r"\bBNM\s*(?:(?:SEC(?:TOR)?\s+)?(?:[A-Z0-9-]{2,6}\s+){0,2})?(?:NO\.?\s*|#\s*|NR\.?\s*)?(\d{1,4}-\d{2,4})\b",
    re.I,
)
SUPERSEDED_RE = re.compile(r"\bSUPER[CS]EDED\s+BY\b.*$", re.I)
CANCEL_BLOCK_RE = re.compile(r"CANCEL\s+MESSAGES\s*:\s*\{([^}]*)\}", re.I)
SECTION_DISTRICT_RE = re.compile(
    r"\b(" + "|".join(sorted(DISTRICT_NAMES, key=len, reverse=True)) + r")\s+(?:coast\s+guard\s+)?district\b",
    re.I,
)


@dataclass(frozen=True)
class BnmFeed:
    name: str
    district: Optional[int]
    url: str


# Official USCG District and Sector BNM GovDelivery feeds (43 total);
# used if NAVCEN's index page is unreachable or returns HTTP 403.
FALLBACK_FEEDS: Tuple[BnmFeed, ...] = (
    # District 1 — Northeast
    BnmFeed("Northeast Coast Guard District (dpw)", 1, "https://public.govdelivery.com/topics/USDHSCG_376/feed.rss"),
    BnmFeed("Sector Boston", 1, "https://public.govdelivery.com/topics/USDHSCG_377/feed.rss"),
    BnmFeed("Sector Long Island Sound", 1, "https://public.govdelivery.com/topics/USDHSCG_378/feed.rss"),
    BnmFeed("Sector New York", 1, "https://public.govdelivery.com/topics/USDHSCG_379/feed.rss"),
    BnmFeed("Sector Northern New England", 1, "https://public.govdelivery.com/topics/USDHSCG_380/feed.rss"),
    BnmFeed("Sector Southeastern New England", 1, "https://public.govdelivery.com/topics/USDHSCG_381/feed.rss"),
    # District 5 — East
    BnmFeed("East Coast Guard District (dpw)", 5, "https://public.govdelivery.com/topics/USDHSCG_250/feed.rss"),
    BnmFeed("Sector Maryland-National Capital Region", 5, "https://public.govdelivery.com/topics/USDHSCG_246/feed.rss"),
    BnmFeed("Sector North Carolina", 5, "https://public.govdelivery.com/topics/USDHSCG_249/feed.rss"),
    BnmFeed("Sector Virginia", 5, "https://public.govdelivery.com/topics/USDHSCG_247/feed.rss"),
    BnmFeed("Sector Delaware Bay", 5, "https://public.govdelivery.com/topics/USDHSCG_248/feed.rss"),
    # District 7 — Southeast
    BnmFeed("Southeast Coast Guard District (dpw)", 7, "https://public.govdelivery.com/topics/USDHSCG_422/feed.rss"),
    BnmFeed("Sector Charleston", 7, "https://public.govdelivery.com/topics/USDHSCG_423/feed.rss"),
    BnmFeed("Sector Jacksonville", 7, "https://public.govdelivery.com/topics/USDHSCG_424/feed.rss"),
    BnmFeed("Sector Miami", 7, "https://public.govdelivery.com/topics/USDHSCG_425/feed.rss"),
    BnmFeed("Sector San Juan", 7, "https://public.govdelivery.com/topics/USDHSCG_426/feed.rss"),
    BnmFeed("Sector Key West", 7, "https://public.govdelivery.com/topics/USDHSCG_427/feed.rss"),
    BnmFeed("Sector St. Petersburg", 7, "https://public.govdelivery.com/topics/USDHSCG_428/feed.rss"),
    # District 8 — Heartland
    BnmFeed("Heartland Coast Guard District (dpw)", 8, "https://public.govdelivery.com/topics/USDHSCG_414/feed.rss"),
    BnmFeed("Sector Upper Mississippi River", 8, "https://public.govdelivery.com/topics/USDHSCG_415/feed.rss"),
    BnmFeed("Sector Lower Mississippi", 8, "https://public.govdelivery.com/topics/USDHSCG_416/feed.rss"),
    BnmFeed("Sector Ohio Valley", 8, "https://public.govdelivery.com/topics/USDHSCG_417/feed.rss"),
    BnmFeed("Sector Mobile", 8, "https://public.govdelivery.com/topics/USDHSCG_418/feed.rss"),
    BnmFeed("Sector New Orleans", 8, "https://public.govdelivery.com/topics/USDHSCG_419/feed.rss"),
    BnmFeed("Sector Houston/Galveston", 8, "https://public.govdelivery.com/topics/USDHSCG_420/feed.rss"),
    BnmFeed("Sector Corpus Christi", 8, "https://public.govdelivery.com/topics/USDHSCG_421/feed.rss"),
    # District 9 — Great Lakes
    BnmFeed("Great Lakes Coast Guard District (dpw)", 9, "https://public.govdelivery.com/topics/USDHSCG_430/feed.rss"),
    BnmFeed("Sector Eastern Great Lakes", 9, "https://public.govdelivery.com/topics/USDHSCG_431/feed.rss"),
    BnmFeed("Sector Detroit", 9, "https://public.govdelivery.com/topics/USDHSCG_432/feed.rss"),
    BnmFeed("Sector Northern Great Lakes", 9, "https://public.govdelivery.com/topics/USDHSCG_433/feed.rss"),
    BnmFeed("Sector Lake Michigan", 9, "https://public.govdelivery.com/topics/USDHSCG_523/feed.rss"),
    # District 11 — Southwest
    BnmFeed("Southwest Coast Guard District (dpw)", 11, "https://public.govdelivery.com/topics/USDHSCG_435/feed.rss"),
    BnmFeed("Sector San Diego", 11, "https://public.govdelivery.com/topics/USDHSCG_436/feed.rss"),
    BnmFeed("Sector LA/LB", 11, "https://public.govdelivery.com/topics/USDHSCG_437/feed.rss"),
    BnmFeed("Sector San Francisco", 11, "https://public.govdelivery.com/topics/USDHSCG_438/feed.rss"),
    BnmFeed("Sector Humboldt Bay", 11, "https://public.govdelivery.com/topics/USDHSCG_439/feed.rss"),
    # District 13 — Northwest
    BnmFeed("Northwest Coast Guard District (dpw)", 13, "https://public.govdelivery.com/topics/USDHSCG_393/feed.rss"),
    BnmFeed("Sector Columbia River", 13, "https://public.govdelivery.com/topics/USDHSCG_394/feed.rss"),
    BnmFeed("Sector Puget Sound", 13, "https://public.govdelivery.com/topics/USDHSCG_396/feed.rss"),
    # District 14 — Oceania
    BnmFeed("Sector Honolulu", 14, "https://public.govdelivery.com/topics/USDHSCG_441/feed.rss"),
    BnmFeed("Forces Micronesia/Sector Guam", 14, "https://public.govdelivery.com/topics/USDHSCG_442/feed.rss"),
    # District 17 — Arctic
    BnmFeed("Sector Southeast Alaska", 17, "https://public.govdelivery.com/topics/USDHSCG_444/feed.rss"),
    BnmFeed("Sector Western Alaska and U.S. Arctic", 17, "https://public.govdelivery.com/topics/USDHSCG_445/feed.rss"),
)

_FALLBACK_DISTRICT_BY_NAME = {f.name.lower(): f.district for f in FALLBACK_FEEDS}


# ---------------------------------------------------------------- feed discovery

class _TableRowParser(HTMLParser):
    """Minimal stdlib parser extracting table rows as (cells_text, hrefs)."""

    def __init__(self):
        super().__init__()
        self.rows: List[Tuple[List[str], List[str]]] = []
        self._in_tr = False
        self._in_cell = False
        self._cells: List[str] = []
        self._cell_parts: List[str] = []
        self._hrefs: List[str] = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "tr":
            self._in_tr = True
            self._cells = []
            self._hrefs = []
        elif self._in_tr and tag in ("td", "th"):
            self._in_cell = True
            self._cell_parts = []
        elif self._in_tr and tag == "a":
            for k, v in attrs:
                if k.lower() == "href" and v:
                    self._hrefs.append(v.strip())

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("td", "th") and self._in_cell:
            self._cells.append(" ".join("".join(self._cell_parts).split()))
            self._in_cell = False
        elif tag == "tr" and self._in_tr:
            self.rows.append((self._cells, self._hrefs))
            self._in_tr = False

    def handle_data(self, data):
        if self._in_cell:
            self._cell_parts.append(data)


def parse_feed_index(html_text: str, base_url: str = BNM_INDEX_URL) -> List[BnmFeed]:
    """Extract USCG District and Sector BNM RSS feeds from NAVCEN's RSS page HTML."""
    parser = _TableRowParser()
    parser.feed(html_text)

    feeds: List[BnmFeed] = []
    seen_names = set()
    current_district: Optional[int] = None

    for cells, hrefs in parser.rows:
        if not cells:
            continue
        name = cells[0].strip()
        if not name:
            continue
        low = name.lower()

        # Track section headers like "Subscribe to Northeast Coast Guard District ..."
        m_sec = SECTION_DISTRICT_RE.search(name)
        if m_sec:
            current_district = DISTRICT_NAMES[m_sec.group(1).lower()]
        elif "subscribe to" in low:
            current_district = None

        if any(s in low for s in SKIP_WORDS):
            continue

        rss_url = None
        for href in hrefs:
            if "feed.rss" in href.lower():
                rss_url = urljoin(base_url, href)
                break
            m = TOPIC_ID_RE.search(href)
            if m:
                rss_url = GOVDELIVERY_RSS.format(m.group(1).upper())

        if rss_url and name not in seen_names:
            seen_names.add(name)
            district = current_district or _FALLBACK_DISTRICT_BY_NAME.get(low)
            feeds.append(BnmFeed(name=name, district=district, url=rss_url))

    return feeds


def discover_feeds(fetcher: CachedFetcher) -> Tuple[List[BnmFeed], List[str]]:
    """Return (feeds, errors). Falls back to the built-in catalog if NAVCEN can't be read."""
    try:
        res = fetcher.get(BNM_INDEX_URL)
        feeds = parse_feed_index(res.content.decode("utf-8", "replace"))
        if feeds:
            log.info("Discovered %d USCG BNM RSS feeds from %s", len(feeds), BNM_INDEX_URL)
            return feeds, []
        err = f"no BNM RSS feeds found on {BNM_INDEX_URL}"
    except Exception as exc:
        err = f"could not read {BNM_INDEX_URL}: {exc}"
    log.warning("%s; using built-in BNM feed catalog (%d feeds)", err, len(FALLBACK_FEEDS))
    return list(FALLBACK_FEEDS), [err]


# ---------------------------------------------------------------- item parsing

def _normalize_bnm_num(num: str) -> str:
    """Normalize '0136-26' -> '136-26' so title and body references match."""
    parts = num.split("-", 1)
    if len(parts) == 2 and parts[0].isdigit():
        return f"{int(parts[0])}-{parts[1]}"
    return num


def _extract_bnm_numbers(text: str) -> List[str]:
    """Return BNM numbers in order of appearance, supporting GovDelivery formats."""
    found: List[str] = []
    for _, num in bnm_numbers(text):
        if num not in found:
            found.append(num)
    for m in RSS_BNM_RE.finditer(text):
        num = m.group(1)
        if num not in found:
            found.append(num)
    return found


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _validate_rss(content: bytes):
    root = ET.fromstring(content.lstrip(b"\xef\xbb\xbf"))
    if root.tag.lower() not in ("rss", "feed") and root.find(".//channel") is None:
        raise ValueError("not an RSS feed")


def parse_rss_item(
    item: ET.Element,
    sector: str,
    feed_district: Optional[int],
    max_age_days: int = 30,
) -> dict:
    """Parse one GovDelivery RSS ``<item>`` into a BNM record."""
    title = (item.findtext("title") or "").strip()
    link = (item.findtext("link") or "").strip() or NAVCEN_BNM_URL
    guid = (item.findtext("guid") or "").strip()
    pub_raw = (item.findtext("pubDate") or "").strip()
    raw_desc = item.findtext("description") or ""
    body = _html_to_text(raw_desc).replace("\r\n", "\n").replace("\xa0", " ")
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()

    try:
        sent = parsedate_to_datetime(pub_raw)
        if sent.tzinfo is None:
            sent = sent.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        sent = datetime.now(timezone.utc)

    full = f"{title}\n{body}"
    title_upper = title.upper()
    is_cancel_notice = title_upper.startswith("CANCELLATION/") or title_upper.startswith("CANCEL ")
    is_summary = title_upper.startswith("SUMMARY/") or title_upper.startswith("SUMMARY ")

    title_nums = _extract_bnm_numbers(title)
    body_nums = _extract_bnm_numbers(body)
    all_nums = title_nums + [n for n in body_nums if n not in title_nums]
    own_raw = None if (is_cancel_notice or is_summary) else (all_nums[0] if all_nums else None)
    own_norm = _normalize_bnm_num(own_raw) if own_raw else None

    end = None
    cancels = []
    if is_cancel_notice:
        for n in title_nums:
            cancels.append(_normalize_bnm_num(n))

    for m_blk in CANCEL_BLOCK_RE.finditer(full):
        for n in _extract_bnm_numbers(m_blk.group(1)):
            cancels.append(_normalize_bnm_num(n))

    if not is_summary:
        for line in full.splitlines():
            m_cancel = re.search(r"\bCANCEL(?:LED)?\b", line, re.I)
            if not m_cancel:
                continue
            m_dtg = CANCEL_AT_RE.search(line)
            if m_dtg:
                end = parse_dtg(*m_dtg.groups()[-5:]) or end
                continue
            # Only inspect text after CANCEL and before SUPERSEDED BY / SUPERCEDED BY
            after_cancel = SUPERSEDED_RE.sub("", line[m_cancel.start():])
            for n in _extract_bnm_numbers(after_cancel):
                norm = _normalize_bnm_num(n)
                if own_norm is None or norm != own_norm:
                    cancels.append(norm)

    if end is None:
        end = sent + timedelta(days=max_age_days)

    district = feed_district
    if district is None:
        m_dist = DISTRICT_RE.search(full[:400]) or DISTRICT_NAME_RE.search(full[:400])
        if m_dist:
            g = m_dist.group(1)
            district = int(g) if g.isdigit() else DISTRICT_NAMES[g.lower()]

    feature = None
    if not is_cancel_notice and not is_summary:
        geom = geometry_from_text(body) or geometry_from_text(title)
        if geom:
            id_tail = own_norm or guid or title
            feature = make_feature(
                geom,
                id=f"bnm:{_slug(sector)}:{id_tail}",
                source="BNM",
                category="bnm",
                label="Broadcast Notices to Mariners",
                district=district,
                title=title or (f"BNM {own_raw}" if own_raw else "Broadcast Notice to Mariners"),
                text=body,
                begin=_iso(sent),
                end=_iso(end),
                updated=_iso(sent),
                waterway=sector,
                bnm=own_raw,
                url=link,
            )

    return {
        "sector": sector,
        "number": own_norm,
        "cancels": sorted(set(cancels)),
        "sent": sent,
        "feature": feature,
        "subject": title,
        "is_meta": is_cancel_notice or is_summary,
    }


def build_features(
    parsed_items: Iterable[dict],
    max_age_days: int,
    now: datetime,
) -> Tuple[List[dict], dict]:
    """Deduplicate, apply sector-scoped cancellations, and collect unlocated notices."""
    parsed = sorted(parsed_items, key=lambda p: p["sent"])
    cutoff = now - timedelta(days=max_age_days * 3)

    latest = {}
    cancelled = set()
    unlocated = []

    for p in parsed:
        sec_key = p["sector"].lower()
        for cnum in p["cancels"]:
            cancelled.add((sec_key, cnum))
        if p["sent"] < cutoff or p["is_meta"]:
            continue
        key = (sec_key, p["number"]) if p["number"] else (
            sec_key,
            (p["feature"] and p["feature"]["properties"]["id"]) or p["subject"],
        )
        if p["feature"] is None:
            unlocated.append(f"{p['sector']}: {p['subject']}" if p["subject"] else p["sector"])
            latest.pop(key, None)
            continue
        latest[key] = p

    feats = [
        p["feature"]
        for p in latest.values()
        if not (p["number"] and (p["sector"].lower(), p["number"]) in cancelled)
    ]
    stats = {
        "messages": len(parsed),
        "cancelled": len(cancelled),
        "unlocated": unlocated[-50:],
    }
    return feats, stats


# ---------------------------------------------------------------- source

def fetch(fetcher: CachedFetcher, cfg) -> SourceResult:
    """Fetch Broadcast Notices to Mariners from USCG GovDelivery RSS feeds."""
    result = SourceResult("bnm")
    feeds, errors = discover_feeds(fetcher)
    result.errors.extend(errors)

    wanted = set(cfg.districts) if cfg.districts else None
    if wanted:
        feeds = [f for f in feeds if f.district is None or f.district in wanted]

    max_items = getattr(cfg, "bnm_max_items_per_feed", 25)
    parsed_all: List[dict] = []
    attempted = 0
    succeeded = 0

    for feed in feeds:
        attempted += 1
        try:
            res = fetcher.get(feed.url, validate=_validate_rss)
        except Exception as exc:
            result.errors.append(f"{feed.name}: {exc}")
            continue
        if res.missing:
            continue
        if res.stale:
            result.stale.append(feed.name)
            result.errors.append(f"{feed.name}: {res.error} (using cached copy)")
        succeeded += 1

        root = ET.fromstring(res.content.lstrip(b"\xef\xbb\xbf"))
        items = root.findall(".//item")
        for item in items[:max_items]:
            try:
                parsed_all.append(parse_rss_item(item, feed.name, feed.district, cfg.bnm_max_age_days))
            except Exception as exc:
                log.warning("could not parse BNM item in %s: %s", feed.name, exc)

    now = datetime.now(timezone.utc)
    feats, stats = build_features(parsed_all, cfg.bnm_max_age_days, now)
    if wanted:
        feats = [
            f for f in feats
            if f["properties"]["district"] is None or f["properties"]["district"] in wanted
        ]

    stats["feeds"] = succeeded
    result.features = feats
    result.stats = stats
    if attempted > 0 and succeeded == 0:
        result.ok = False

    log.info(
        "BNM RSS: %d/%d feeds, %d items, %d mapped, %d cancelled, %d without position",
        succeeded, attempted, stats["messages"], len(result.features),
        stats["cancelled"], len(stats["unlocated"]),
    )
    return result
