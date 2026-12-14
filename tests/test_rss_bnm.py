"""Tests for USCG Broadcast Notice to Mariners GovDelivery RSS ingestion."""

from datetime import datetime, timezone
import xml.etree.ElementTree as ET

import pytest
import requests

from bnm.config import Config
from bnm.http import CachedFetcher
from bnm.sources.rss_bnm import (
    BNM_INDEX_URL,
    FALLBACK_FEEDS,
    build_features,
    discover_feeds,
    fetch,
    parse_feed_index,
    parse_rss_item,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

SAMPLE_INDEX_HTML = """
<table>
  <tr><th>Subscribe to Northeast Coast Guard District Broadcast Notice to Mariners</th><th>RSS</th></tr>
  <tr>
    <td><a href="https://public.govdelivery.com/accounts/USDHSCG/subscriber/new?topic_id=USDHSCG_377">Sector Boston</a></td>
    <td><a href="https://public.govdelivery.com/topics/USDHSCG_377/feed.rss">RSS</a></td>
  </tr>
  <tr>
    <td><a href="https://public.govdelivery.com/accounts/USDHSCG/subscriber/new?topic_id=USDHSCG_378">Sector Long Island Sound</a></td>
    <td></td>
  </tr>
  <tr><th>Subscribe to East Coast Guard District Broadcast Notice to Mariners</th><th>RSS</th></tr>
  <tr>
    <td><a href="https://public.govdelivery.com/accounts/USDHSCG/subscriber/new?topic_id=USDHSCG_250">East Coast Guard District (dpw)</a></td>
    <td><a href="\thttps://public.govdelivery.com/topics/USDHSCG_250/feed.rss">RSS</a></td>
  </tr>
  <tr><th>Subscribe to GPS-related Information (CGSIC)</th><th>RSS</th></tr>
  <tr>
    <td><a href="https://public.govdelivery.com/accounts/USDHSCG/subscriber/new?topic_id=USDHSCG_68">GPS Operational Advisories</a></td>
    <td><a href="https://public.govdelivery.com/topics/USDHSCG_68/feed.rss">RSS</a></td>
  </tr>
  <tr>
    <td><a href="https://public.govdelivery.com/accounts/USDHSCG/subscriber/new?topic_id=USDHSCG_93">GPS Notice Advisories to Navstar Users (NANUs)</a></td>
    <td><a href="https://public.govdelivery.com/topics/USDHSCG_93/feed.rss">RSS</a></td>
  </tr>
  <tr>
    <td><a href="https://public.govdelivery.com/accounts/USDHSCG/subscriber/new?topic_id=USDHSCG_279">Atlantic Hazardous Weather Outlook</a></td>
    <td><a href="https://public.govdelivery.com/topics/USDHSCG_279/feed.rss">RSS</a></td>
  </tr>
</table>
"""

SAMPLE_RSS_BOS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Sector Boston</title>
  <item>
    <title>SAFETY/MA BAY - CAPE COD BAY/RIGHT WHALE SLOW ZONE/SEC BOS BNM 0136-26</title>
    <link>https://content.govdelivery.com/accounts/USDHSCG/bulletins/4342ed8</link>
    <pubDate>Wed, 25 Nov 2026 20:16:34 -0600</pubDate>
    <description>BNM SEC BOS 136-26. THE CAPE COD BAY SLOW ZONE AREA IS BOUNDED BY: 42 DEGREES 10 MINUTES NORTH, 41 DEGREES 40 MINUTES NORTH, 069 DEGREES 59 MINUTES WEST, 070 DEGREES 30 MINUTES WEST.</description>
  </item>
  <item>
    <title>CANCELLATION/SEC BOS BNM 0136-26</title>
    <link>https://content.govdelivery.com/accounts/USDHSCG/bulletins/4347694</link>
    <pubDate>Sun, 29 Nov 2026 19:31:15 -0600</pubDate>
    <description>1. CANCEL SEC BOS BNM 0136-26 DTG 252154Z NOV 26 BT</description>
  </item>
  <item>
    <title>SAFETY/BOSTON HARBOR/FIREWORKS/SEC BOS BNM 0140-26</title>
    <link>https://content.govdelivery.com/accounts/USDHSCG/bulletins/4349999</link>
    <pubDate>Tue, 01 Dec 2026 12:00:00 +0000</pubDate>
    <description>BNM SEC BOS 0140-26. 500-yard radius safety zone around 42-21.30N 071-03.00W. CANCEL AT//150400Z DEC 26//</description>
  </item>
  <item>
    <title>SAFETY/IPSWICH BAY/ATON/SEC BOS BNM 0137-26</title>
    <link>https://content.govdelivery.com/accounts/USDHSCG/bulletins/434e82d</link>
    <pubDate>Wed, 02 Dec 2026 16:15:45 -0600</pubDate>
    <description>BNM SEC BOS 0137-26 BOWDITCH LEDGE SOUTH DANGER BUOY (LLNR 110027) REPORTED DISESTABLISHED.</description>
  </item>
  <item>
    <title>SUMMARY/SEC BOS</title>
    <link>https://content.govdelivery.com/accounts/USDHSCG/bulletins/4345cd9</link>
    <pubDate>Wed, 02 Dec 2026 18:00:00 +0000</pubDate>
    <description>1. STILL IN EFFECT: A. SEC BOS BNM 0140-26. CANCEL MESSAGES: {SEC BOS BNM 0134-26 DTG 201746Z NOV 26}</description>
  </item>
</channel></rss>
"""

SAMPLE_RSS_EAST = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>East Coast Guard District</title>
  <item>
    <title>SAFETY/VA-NC-VCOA/HAZ OPS/CGD-E BNM 0542-26</title>
    <link>https://content.govdelivery.com/accounts/USDHSCG/bulletins/5000001</link>
    <pubDate>Tue, 01 Dec 2026 10:00:00 +0000</pubDate>
    <description>Hazard in position 37-43-08N, 073-55-33W.</description>
  </item>
  <item>
    <title>SAFETY/VA-NC-VCOA CHANGE ONE/HAZ OPS/CGD-E BNM 0549-26</title>
    <link>https://content.govdelivery.com/accounts/USDHSCG/bulletins/5000002</link>
    <pubDate>Wed, 02 Dec 2026 10:00:00 +0000</pubDate>
    <description>Updated hazard in position 37-44-00N, 073-56-00W. CANCEL AT//201200Z DEC 26//</description>
  </item>
  <item>
    <title>CANCELLATION/CGD-E BNM 0542-26</title>
    <link>https://content.govdelivery.com/accounts/USDHSCG/bulletins/5000003</link>
    <pubDate>Wed, 02 Dec 2026 11:00:00 +0000</pubDate>
    <description>1. CANCEL CGD-E BNM 0542-26 DTG 021551Z DEC 26, SUPERCEDED BY CGD-E BNM 0549-26, CHANGE ONE. BT</description>
  </item>
</channel></rss>
"""


class FakeResp:
    def __init__(self, status, content=b"", headers=None):
        self.status_code, self.content, self.headers = status, content, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class RouteSession:
    def __init__(self, routes):
        self.routes = routes
        self.headers = {}

    def get(self, url, headers=None, timeout=None):
        resp = self.routes.get(url)
        if resp is None:
            return FakeResp(404)
        if isinstance(resp, Exception):
            raise resp
        return resp


def test_parse_feed_index_handles_rss_and_topic_ids_and_skips_non_bnm():
    feeds = parse_feed_index(SAMPLE_INDEX_HTML)
    by_name = {f.name: f for f in feeds}
    assert set(by_name) == {
        "Sector Boston",
        "Sector Long Island Sound",
        "East Coast Guard District (dpw)",
    }
    assert by_name["Sector Boston"].district == 1
    assert by_name["Sector Boston"].url == "https://public.govdelivery.com/topics/USDHSCG_377/feed.rss"
    assert by_name["Sector Long Island Sound"].district == 1
    assert by_name["Sector Long Island Sound"].url == "https://public.govdelivery.com/topics/USDHSCG_378/feed.rss"
    assert by_name["East Coast Guard District (dpw)"].district == 5
    assert by_name["East Coast Guard District (dpw)"].url == "https://public.govdelivery.com/topics/USDHSCG_250/feed.rss"


def test_discover_feeds_falls_back_on_403(tmp_path):
    fetcher = CachedFetcher(tmp_path, "test", delay=0)
    fetcher.session = RouteSession({BNM_INDEX_URL: FakeResp(403)})
    feeds, errors = discover_feeds(fetcher)
    assert len(feeds) == len(FALLBACK_FEEDS) == 43
    assert errors


def test_parse_rss_items_cancels_summary_and_superseded():
    bos_items = ET.fromstring(SAMPLE_RSS_BOS).findall(".//item")
    east_items = ET.fromstring(SAMPLE_RSS_EAST).findall(".//item")
    parsed = [parse_rss_item(it, "Sector Boston", 1, 30) for it in bos_items]
    parsed += [parse_rss_item(it, "East Coast Guard District (dpw)", 5, 30) for it in east_items]

    feats, stats = build_features(parsed, 30, NOW)
    by_bnm = {f["properties"]["bnm"]: f for f in feats}

    # 0136-26 cancelled by CANCELLATION/SEC BOS BNM 0136-26
    assert "0136-26" not in by_bnm
    # 0140-26 kept despite appearing in SUMMARY's "STILL IN EFFECT" line
    assert "0140-26" in by_bnm
    assert by_bnm["0140-26"]["geometry"]["type"] == "Polygon"
    assert by_bnm["0140-26"]["properties"]["district"] == 1
    assert by_bnm["0140-26"]["properties"]["end"] == "2026-12-15T04:00:00Z"
    assert by_bnm["0140-26"]["properties"]["waterway"] == "Sector Boston"
    assert by_bnm["0140-26"]["properties"]["url"] == "https://content.govdelivery.com/accounts/USDHSCG/bulletins/4349999"

    # 0542-26 cancelled, while superseding 0549-26 MUST remain active!
    assert "0542-26" not in by_bnm
    assert "0549-26" in by_bnm
    assert by_bnm["0549-26"]["geometry"]["type"] == "Point"
    assert by_bnm["0549-26"]["properties"]["district"] == 5

    # Unlocated 0137-26 listed in stats["unlocated"], SUMMARY not listed
    assert any("0137-26" in u for u in stats["unlocated"])
    assert not any("SUMMARY" in u for u in stats["unlocated"])


def test_fetch_filters_by_district_and_uses_rss(tmp_path):
    fetcher = CachedFetcher(tmp_path, "test", delay=0)
    fetcher.session = RouteSession({
        BNM_INDEX_URL: FakeResp(200, SAMPLE_INDEX_HTML.encode("utf-8")),
        "https://public.govdelivery.com/topics/USDHSCG_377/feed.rss": FakeResp(200, SAMPLE_RSS_BOS),
        "https://public.govdelivery.com/topics/USDHSCG_250/feed.rss": FakeResp(200, SAMPLE_RSS_EAST),
    })
    cfg = Config(districts=[5], bnm_max_age_days=30)
    res = fetch(fetcher, cfg)
    assert res.ok
    assert res.stats["feeds"] == 1
    assert len(res.features) == 1
    assert res.features[0]["properties"]["district"] == 5
    assert res.features[0]["properties"]["bnm"] == "0549-26"
