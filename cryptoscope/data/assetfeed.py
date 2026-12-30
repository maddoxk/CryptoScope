"""AssetFeed crowd sentiment provider (optional, needs ``ASSETFEED_API_KEY``).

The index describes how public posts about a coin read. It is shown in its own
panel of the sentiment view and feeds no indicator or signal.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import date

import httpx

from cryptoscope.data.base import DataProvider
from cryptoscope.models.sentiment import CrowdSentiment

logger = logging.getLogger(__name__)

ASSETFEED_API = "https://api.assetfeed.com"
HISTORY_DAYS = 7
MAX_COINS = 5
CACHE_SECONDS = 30 * 60

# Problems with the key or the request rate: asking for the next coin would not help.
_ACCOUNT_ERRORS = {
    401: "API key not accepted",
    402: "request not available for this key",
    403: "key has no access",
    429: "rate limited, try later",
}


class AssetFeedProvider(DataProvider):
    """Daily crowd sentiment index from AssetFeed."""

    def __init__(self, api_key: str | None = None) -> None:
        if api_key is None:
            api_key = os.environ.get("ASSETFEED_API_KEY", "")
        super().__init__(base_url=ASSETFEED_API, api_key=api_key.strip(), calls_per_minute=600)
        self._cache: dict[str, tuple[float, CrowdSentiment]] = {}
        self._blocked: tuple[float, str] | None = None

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def _default_headers(self) -> dict[str, str]:
        return {"Accept": "application/json", "Authorization": f"Bearer {self.api_key}"}

    async def fetch_tickers(self, coin_ids: list[str]) -> list:
        """Not applicable for this provider."""
        return []

    async def fetch_crowd(self, symbols: list[str]) -> list[CrowdSentiment]:
        """One row per symbol, at most ``MAX_COINS``; answers are kept for 30 minutes."""
        if not self.available:
            return []
        rows: list[CrowdSentiment] = []
        for symbol in [s.upper() for s in symbols[:MAX_COINS]]:
            now = time.monotonic()
            cached = self._cache.get(symbol)
            if cached and now - cached[0] < CACHE_SECONDS:
                rows.append(cached[1])
                continue
            if self._blocked and now - self._blocked[0] < CACHE_SECONDS:
                rows.append(CrowdSentiment(symbol=symbol, note=self._blocked[1]))
                break
            try:
                row = await self._fetch_one(symbol)
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                if code in _ACCOUNT_ERRORS:
                    self._blocked = (now, _ACCOUNT_ERRORS[code])
                    rows.append(CrowdSentiment(symbol=symbol, note=_ACCOUNT_ERRORS[code]))
                    break
                note = "not covered" if code == 422 else f"HTTP {code}"
                row = CrowdSentiment(symbol=symbol, note=note)
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
                logger.warning("AssetFeed request for %s failed: %s", symbol, type(exc).__name__)
                rows.append(CrowdSentiment(symbol=symbol, note="unavailable"))
                continue
            self._cache[symbol] = (now, row)
            rows.append(row)
        return rows

    async def _fetch_one(self, symbol: str) -> CrowdSentiment:
        payload = await self._get(
            "/api/v2/get_market_index",
            params={"class": "crypto", "identifier": symbol, "days": HISTORY_DAYS},
        )
        data = payload["data"]
        if data.get("insufficient_data") or not data.get("current"):
            return CrowdSentiment(symbol=symbol, note="not enough data")
        series = sorted(
            (date.fromisoformat(point["day"]), float(point["value"]))
            for point in data.get("series") or []
            if point.get("value") is not None
        )
        return CrowdSentiment(
            symbol=symbol,
            value=float(data["current"]["value"]),
            label=str(data["current"]["label"]),
            as_of=date.fromisoformat(data["as_of"]),
            series=[value for _, value in series],
        )
