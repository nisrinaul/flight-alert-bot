"""Price providers. Each returns a list of Offer objects."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import requests

log = logging.getLogger("flightbot")

TIMEOUT = 20  # seconds per request
RETRY_DELAY = 5  # seconds before the single retry


class ProviderError(Exception):
    """Raised when a provider call fails after its one retry."""


@dataclass
class Offer:
    route: str            # "CGK-NRT"
    origin: str
    destination: str
    depart_date: str      # YYYY-MM-DD
    return_date: str      # YYYY-MM-DD or "" for one-way
    price: float
    currency: str
    source: str
    link: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.route}|{self.depart_date}|{self.return_date}"


def get_json(url: str, params: dict, headers: dict | None = None) -> dict:
    """GET with exactly one retry. Never loops. Raises ProviderError on failure."""
    last_err: Exception | None = None
    for attempt in (1, 2):
        try:
            resp = requests.get(url, params=params, headers=headers or {}, timeout=TIMEOUT)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise ProviderError(f"HTTP {resp.status_code}")
            if resp.status_code >= 400:
                # Client errors (bad token, bad params) won't improve on retry.
                raise ProviderError(_redact(f"HTTP {resp.status_code}: {resp.text[:200]}"))
            return resp.json()
        except (requests.RequestException, ValueError, ProviderError) as e:
            last_err = e
            if isinstance(e, ProviderError) and str(e).startswith("HTTP 4") and not str(e).startswith("HTTP 429"):
                break
            if attempt == 1:
                log.warning("request failed (%s); retrying once in %ss", _redact(str(e)), RETRY_DELAY)
                time.sleep(RETRY_DELAY)
    raise ProviderError(_redact(str(last_err)))


def _redact(text: str) -> str:
    """Strip anything that looks like a token from error text before logging."""
    import re

    return re.sub(r"(token|api_key|key)=[^&\s]+", r"\1=***", text, flags=re.I)
