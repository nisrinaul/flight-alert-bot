"""Telegram sending and alert message formatting."""
from __future__ import annotations

import html
import logging
from urllib.parse import quote

import requests

from baggage import BAG, GROUP_TITLES, NOBAG, bag_note
from providers.reference import airline_label, place_label

log = logging.getLogger("flightbot")


class Telegram:
    def __init__(self, token: str | None, chat_id: str | None, dry_run: bool = False):
        self.token, self.chat_id, self.dry_run = token, chat_id, dry_run

    def send(self, text: str) -> bool:
        if self.dry_run:
            print("---- [dry-run] Telegram message ----\n" + text + "\n------------------------------------")
            return True
        if not self.token or not self.chat_id:
            log.error("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set; message not sent")
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        for attempt in (1, 2):  # one retry, never loop
            try:
                r = requests.post(url, json=payload, timeout=20)
                if r.ok:
                    return True
                log.warning("Telegram HTTP %s: %s", r.status_code, r.text[:200])
            except requests.RequestException as e:
                log.warning("Telegram send failed: %s", type(e).__name__)
        return False

    def send_photo(self, png: bytes, caption: str = "") -> bool:
        if self.dry_run:
            print(f"---- [dry-run] Telegram photo ({len(png)} bytes): {caption} ----")
            return True
        if not self.token or not self.chat_id:
            log.error("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set; photo not sent")
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendPhoto"
        for attempt in (1, 2):  # one retry, never loop
            try:
                r = requests.post(url, data={"chat_id": self.chat_id, "caption": caption[:1000]},
                                  files={"photo": ("chart.png", png, "image/png")}, timeout=30)
                if r.ok:
                    return True
                log.warning("Telegram photo HTTP %s: %s", r.status_code, r.text[:200])
            except requests.RequestException as e:
                log.warning("Telegram photo failed: %s", type(e).__name__)
        return False


def google_flights_link(o, cities: dict | None = None) -> str:
    def name(code):
        return ((cities or {}).get(code) or {}).get("name") or code

    q = f"Flights from {name(o.origin)} to {name(o.destination)} on {o.depart_date}"
    if o.return_date:
        q += f" through {o.return_date}"
    else:
        q += " one way"
    return "https://www.google.com/travel/flights?q=" + quote(q)


def aviasales_link(o) -> str:
    if o.link:
        return o.link
    d = o.depart_date[8:10] + o.depart_date[5:7]
    r = (o.return_date[8:10] + o.return_date[5:7]) if o.return_date else ""
    return f"https://www.aviasales.com/search/{o.origin}{d}{o.destination}{r}1"


def stops_label(n) -> str:
    if n is None:
        return ""
    return "direct" if n == 0 else f"{n} stop" + ("s" if n > 1 else "")


def format_alert(alerts: list[dict], airline_names: dict | None = None, cities: dict | None = None) -> str:
    """One message, alerts grouped by baggage group (bag included first, then LCC no-bag)."""
    names, cities = airline_names or {}, cities or {}
    lines = ["✈️ <b>Low fare alert</b>"]
    for group in (BAG, NOBAG, None):
        items = [a for a in alerts if a["offer"].extra.get("group") == group]
        if not items:
            continue
        if group:
            lines += ["", f"<b>{GROUP_TITLES[group]}</b>"]
        for a in items:
            lines += _alert_lines(a, names, cities, bag_note if group else None)
    lines += ["", "<i>Baggage is a rule of thumb by airline. Confirm when booking.</i>"]
    return "\n".join(lines)


def _short(d: str) -> str:
    return d[8:10] + "/" + d[5:7] if d else ""


def _alert_lines(a: dict, names: dict, cities: dict, note_fn) -> list[str]:
    o = a["offer"]
    dates = o.depart_date + (f" → {o.return_date}" if o.return_date else " (one-way)")
    vs = a.get("vs_usual_pct")
    vs_txt = f"{vs:+.0f}% vs usual {a['usual']:,.0f}" if vs is not None else "no usual price yet"
    airline = airline_label(o.extra.get("airline", ""), names, o.extra.get("airline_name", ""))
    stops = stops_label(o.extra.get("transfers"))
    route = f"{place_label(o.origin, cities)} → {place_label(o.destination, cities)}"
    lines = [
        "",
        f"<b>{html.escape(route)}</b>",
        f"📅 {html.escape(dates)}",
        f"💰 <b>{o.price:,.0f} {html.escape(o.currency)}</b> ({vs_txt})",
        f"🛫 {html.escape(airline)}" + (f" · {stops}" if stops else ""),
    ]
    if note_fn:
        lines.append(f"🧳 {html.escape(note_fn(o))}")
    typical = o.extra.get("google_typical")
    if typical:
        level = o.extra.get("google_price_level") or ""
        lines.append(f"📊 Google: typical {typical[0]:,.0f}–{typical[1]:,.0f}" + (f" (now: {html.escape(level)})" if level else ""))
    if a.get("alternatives"):
        alts = " · ".join(f"{_short(x.depart_date)}–{_short(x.return_date)} {x.price:,.0f}" for x in a["alternatives"])
        lines.append(f"📆 Also cheap: {html.escape(alts)}")
    lines.append(f"Why: {html.escape(', '.join(a['reasons']))}")
    if a.get("live_price") is not None:
        lines.append(f"Live check (Google Flights): {a['live_price']:,.0f} {html.escape(o.currency)}")
    source = ("Google (live when checked, via SerpApi)" if o.source.startswith("google")
              else f"{o.source} (cached, verify before booking)")
    lines.append(f"Source: {html.escape(source)}")
    lines.append(
        f'🔗 <a href="{html.escape(google_flights_link(o, cities))}">Google Flights</a> · '
        f'<a href="{html.escape(aviasales_link(o))}">Aviasales</a>'
    )
    return lines
