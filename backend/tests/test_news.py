"""News agent: feed parsing, the conservative keyword reader, and the brake."""

from datetime import UTC, datetime, timedelta

from tradingbot.news.agent import NewsAgent, keyword_verdict, parse_feed

RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>RBI cuts repo rate by 25 bps, Sensex jumps</title><link>https://x/1</link>
<pubDate>Thu, 31 Dec 2026 10:05:00 +0530</pubDate></item>
<item><title>Jeena Sikho shares rally 18% after recent crash</title><link>https://x/2</link>
<pubDate>Thu, 31 Dec 2026 10:06:00 +0530</pubDate></item>
<item><title></title><link>https://x/3</link></item>
</channel></rss>"""


def test_parse_feed_and_ids() -> None:
    now = datetime(2026, 12, 31, 5, 0, tzinfo=UTC)
    items = parse_feed("ET", RSS, now)
    assert len(items) == 2
    assert items[0].published == "2026-12-31T04:35:00+00:00"
    assert items[0].id != items[1].id


def test_keyword_reader_is_conservative() -> None:
    assert keyword_verdict("RBI cuts repo rate by 25 bps, Sensex jumps")["impact"] == "high"
    assert keyword_verdict("RBI cuts repo rate by 25 bps, Sensex jumps")["direction"] == "bullish"
    assert keyword_verdict("Sensex, Nifty crash 3% as global sell-off deepens")["impact"] == "high"
    # Single stock "crash" and routine RBI reports are not market-moving.
    assert keyword_verdict("Jeena Sikho shares rally 18% after recent crash")["impact"] == "low"
    assert keyword_verdict("Over 75% of non-housing retail loans taken for consumption: RBI")["impact"] == "medium"
    assert keyword_verdict("Top FMCG stocks to buy for 2027")["relevant"] is False


def test_brake_only_when_enabled_and_fresh(tmp_path) -> None:
    a = NewsAgent(tmp_path, brake=False, use_claude=False)
    a.brake_until, a.brake_reason = datetime.now(UTC) + timedelta(minutes=10), "RBI hikes"
    assert a.braking() is None          # recorded, but the brake is off
    a.brake = True
    assert a.braking() == "RBI hikes"
    assert a.braking(datetime.now(UTC) + timedelta(minutes=11)) is None
