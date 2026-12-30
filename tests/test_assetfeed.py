"""Tests for the AssetFeed crowd sentiment provider and panel. No network."""

from __future__ import annotations

import io
import os
from datetime import date, timedelta
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import httpx
from rich.console import Console

from cryptoscope.data.assetfeed import AssetFeedProvider
from cryptoscope.models.sentiment import CrowdSentiment
from cryptoscope.ui.sentiment_view import SentimentView

LAST_DAY = date.today() - timedelta(days=2)


def payload(**changes) -> dict:
    data = {
        "as_of": LAST_DAY.isoformat(),
        "current": {"value": 62, "label": "Bullish"},
        "insufficient_data": False,
        "series": [
            {"day": (LAST_DAY - timedelta(days=n)).isoformat(), "value": 60 - n}
            for n in range(7)
        ],
    }
    data.update(changes)
    return {"data": data}


def provider(handler, key: str = "test-key") -> tuple[AssetFeedProvider, list]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    p = AssetFeedProvider(api_key=key)
    p._client = httpx.AsyncClient(
        base_url=p.base_url,
        headers=p._default_headers(),
        transport=httpx.MockTransport(record),
    )
    return p, seen


class TestProvider(IsolatedAsyncioTestCase):
    async def test_seven_days_per_coin_and_cached(self) -> None:
        p, seen = provider(lambda r: httpx.Response(200, json=payload()))

        rows = await p.fetch_crowd(["btc"])
        await p.fetch_crowd(["btc"])

        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].url.path, "/api/v2/get_market_index")
        self.assertEqual(
            dict(seen[0].url.params), {"class": "crypto", "identifier": "BTC", "days": "7"}
        )
        self.assertEqual(seen[0].headers["Authorization"], "Bearer test-key")
        self.assertEqual((rows[0].value, rows[0].label, rows[0].as_of), (62.0, "Bullish", LAST_DAY))
        self.assertEqual(rows[0].series, [54.0, 55.0, 56.0, 57.0, 58.0, 59.0, 60.0])

    async def test_at_most_five_coins(self) -> None:
        p, seen = provider(lambda r: httpx.Response(200, json=payload()))

        rows = await p.fetch_crowd(["a", "b", "c", "d", "e", "f"])

        self.assertEqual(len(rows), 5)
        self.assertEqual(len(seen), 5)

    async def test_without_key_nothing_is_requested(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            p, seen = provider(lambda r: httpx.Response(500), key="")
        self.assertEqual(await p.fetch_crowd(["btc"]), [])
        self.assertEqual(seen, [])

    async def test_key_from_environment(self) -> None:
        with patch.dict(os.environ, {"ASSETFEED_API_KEY": "from-env"}):
            self.assertTrue(AssetFeedProvider().available)
            self.assertEqual(AssetFeedProvider().api_key, "from-env")

    async def test_account_errors_stop_after_one_request(self) -> None:
        for code in (401, 402, 403, 429):
            p, seen = provider(lambda r, code=code: httpx.Response(code))

            first = await p.fetch_crowd(["btc", "eth"])
            again = await p.fetch_crowd(["btc", "eth"])

            self.assertEqual(len(seen), 1, code)
            self.assertIsNone(first[0].value)
            self.assertEqual(first[0].note, again[0].note)

    async def test_coin_not_covered_does_not_stop_the_others(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.params["identifier"] == "XYZ":
                return httpx.Response(422)
            return httpx.Response(200, json=payload())

        p, _ = provider(handler)
        rows = await p.fetch_crowd(["xyz", "btc"])

        self.assertEqual(rows[0].note, "not covered")
        self.assertEqual(rows[1].value, 62.0)

    async def test_missing_data_and_bad_answers(self) -> None:
        p, _ = provider(lambda r: httpx.Response(200, json=payload(insufficient_data=True)))
        self.assertEqual((await p.fetch_crowd(["btc"]))[0].note, "not enough data")

        for response in (httpx.Response(200, text="<html>"), httpx.Response(200, json={})):
            p, _ = provider(lambda r, response=response: response)
            self.assertEqual((await p.fetch_crowd(["btc"]))[0].note, "unavailable")


class TestPanel(TestCase):
    def render(self, view: SentimentView) -> str:
        console = Console(width=140, height=40, record=True, file=io.StringIO())
        console.print(view.build())
        return console.export_text()

    def test_panel_shows_readings(self) -> None:
        view = SentimentView()
        view.crowd = [
            CrowdSentiment("BTC", 62.0, "Bullish", LAST_DAY, [50.0, 55.0, 62.0]),
            CrowdSentiment("XYZ", note="not covered"),
        ]

        text = self.render(view)

        for expected in ("Crowd Sentiment", "Bullish", "not covered", "not a signal", "AssetFeed"):
            self.assertIn(expected, text)

    def test_no_panel_without_data(self) -> None:
        self.assertNotIn("Crowd Sentiment", self.render(SentimentView()))
