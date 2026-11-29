"""Tests für 2.11.3: Befunde aus dem Claude-Review vom 29.11.2026 (Bericht #6, Freigabe Luis: „Alles nacheinander“).

1. Form-Modell sammelt mit Zeiger (/markets/keyset) statt Seitenzahl – Polymarket lehnte ab 23.11. „offset too large“ ab.
2. Eine abgelehnte Anfrage (400/404/422) pausiert die Quelle nicht mehr (sie bremste den Strategie-Agenten aus).
3. Wetten des Form-Modells einmalig ausgeschaltet; gemessen wird weiter.
"""
import json
import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("AUTOSTART", "0")

from polybot import config, form_model, polymarket, sources  # noqa: E402
from polybot.http import HttpError  # noqa: E402
from polybot.store import Store  # noqa: E402
from tests.test_all_tips import _eng  # noqa: E402
from tests.test_form_model import NOW, _closed  # noqa: E402


def _keyset(raws_by_day=None, endless_day=None, asked=None):
    """Falscher /markets/keyset: je Tag die passenden Ergebnisse; ein „endloser“ Tag liefert immer volle Seiten."""
    def fetch(params, cursor=None):
        assert "offset" not in params
        if asked is not None:
            asked.append((dict(params), cursor))
        lo = datetime.strptime(params["end_date_min"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if params["tag_id"] != "sports":
            return [], None
        if endless_day is not None and lo.date() == endless_day:
            n = int(cursor or 0)
            page = [_closed(f"e{n + i}", f"Spieler {n + i}", f"Gegner {n + i}", 0, "tennis", (NOW - lo).days) for i in range(100)]
            return page, str(n + 100)
        hi = datetime.strptime(params["end_date_max"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        got = [r for r in (raws_by_day or []) if lo <= datetime.strptime(r["endDate"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) <= hi]
        return got, None
    return fetch


def test_keyset_fetch_drops_offset_and_reads_cursor(monkeypatch):
    seen = []

    def fake(url, params=None, retries=2, **kw):
        seen.append((url, params))
        return {"markets": [{"id": "1"}], "next_cursor": "abc"} if "after_cursor" not in params else {"markets": [{"id": "2"}]}
    monkeypatch.setattr(polymarket, "get_json", fake)
    assert polymarket.fetch_markets_keyset({"tag_id": "1", "offset": 500, "limit": 100}) == ([{"id": "1"}], "abc")
    assert polymarket.fetch_markets_keyset({"tag_id": "1"}, "abc") == ([{"id": "2"}], None)       # letzte Seite: kein Zeiger
    assert seen[0][0].endswith("/markets/keyset") and "offset" not in seen[0][1] and seen[1][1]["after_cursor"] == "abc"


def test_form_collects_with_cursor_and_moves_on_after_page_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FORM_DAYS", 5)
    monkeypatch.setattr(config, "FORM_PAGES", 40)
    monkeypatch.setattr(config, "FORM_DAY_PAGES", 3)
    st = Store(str(tmp_path / "k.sqlite"))
    asked = []
    endless = (NOW - timedelta(hours=36) - timedelta(days=1)).date()        # erster Tag rückwärts kommt nie zu Ende
    old = _closed("alt", "Alpha One", "Beta Two", 0, "tennis", 4)
    f = form_model.Form(st, fetch_markets=lambda p: [], fetch_keyset=_keyset([old], endless, asked))
    f.collect(NOW)
    ids = {r["market_id"] for r in st.q("SELECT market_id FROM match_results")}
    assert "alt" in ids                                       # nach der Obergrenze ging es zum nächsten Tag weiter
    assert len([i for i in ids if i.startswith("e")]) == 300  # vom endlosen Tag genau 3 Seiten
    on_endless = [c for p, c in asked if p["tag_id"] == "sports" and p["end_date_min"].startswith(endless.isoformat())]
    assert on_endless == [None, "100", "200"]                 # Zeiger aus der vorigen Antwort
    back = datetime.fromisoformat(st.kv_json("form:back")["back"])
    assert back <= NOW - timedelta(days=5) + timedelta(hours=12)


def test_form_resumes_cursor_next_hour_and_skips_day_if_cursor_expired(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FORM_DAYS", 5)
    monkeypatch.setattr(config, "FORM_PAGES", 4)              # 2 für die letzten 36 h, 2 rückwärts
    monkeypatch.setattr(config, "FORM_DAY_PAGES", 50)
    st = Store(str(tmp_path / "r.sqlite"))
    endless = (NOW - timedelta(hours=36) - timedelta(days=1)).date()
    f = form_model.Form(st, fetch_markets=lambda p: [], fetch_keyset=_keyset([], endless))
    f.collect(NOW)
    saved = st.kv_json("form:back")
    assert saved["cur"]["sports"] == "100" and saved["seiten"] == 1          # mitten im Tag: Zeiger gemerkt

    def expired(params, cursor=None):
        if cursor:
            raise HttpError("HTTP 422 bei …/markets/keyset: invalid cursor", 422)
        return [], None
    f2 = form_model.Form(st, fetch_markets=lambda p: [], fetch_keyset=expired)
    f2.collect(NOW)
    back = datetime.fromisoformat(st.kv_json("form:back")["back"]).date()
    assert back < endless                                     # abgelaufener Zeiger: Tag übersprungen, nicht hängen geblieben


def test_old_offset_pointer_is_replaced(tmp_path, monkeypatch):
    """Der gespeicherte Stand aus 2.11.2 ({"back": …, "off": 3000}) darf nicht als Zeiger weiterverwendet werden."""
    monkeypatch.setattr(config, "FORM_DAYS", 3)
    st = Store(str(tmp_path / "o.sqlite"))
    st.kv_set("form:back", json.dumps({"back": (NOW - timedelta(days=1)).isoformat(timespec="seconds"), "off": 3000}))
    asked = []
    f = form_model.Form(st, fetch_markets=lambda p: [], fetch_keyset=_keyset([], None, asked))
    f.collect(NOW)
    assert all(c is None for _, c in asked)


def test_rejected_request_does_not_pause_source():
    sources.reset()
    for _ in range(6):
        sources.after("polymarket_gamma", False, 422, 10, "HTTP 422")
    assert sources.paused("polymarket_gamma") == 0 and sources.streak("polymarket_gamma") == 0
    for _ in range(5):
        sources.after("polymarket_gamma", False, 500, 10, "HTTP 500")
    assert sources.paused("polymarket_gamma") > 0          # echte Störung pausiert weiter
    sources.reset()


def test_form_bets_switched_off_once_but_forecasts_still_logged(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FORM_TIPS", True)
    st, eng, _ = _eng(tmp_path, {})
    eng.migrate_form_pause()
    assert config.FORM_TIPS is False and st.kv_get("set:FORM_TIPS") in (False, 0, "0", "False", "false")
    assert st.kv_get("form_pause_v1")
    monkeypatch.setattr(config, "FORM_TIPS", True)          # Luis schaltet sie später wieder ein -> bleibt an
    eng.migrate_form_pause()
    assert config.FORM_TIPS is True


def test_splitting_a_broken_page_does_not_pause_polymarket(tmp_path, monkeypatch):
    """2.11.4 – live 29.11. nach 2.11.3: Seite (2 Versuche) + 25er-Stück (2 Versuche) + 5er-Stück = 5 Fehler 500 in Folge,
    Polymarket 5 min pausiert, Strategie-Agent gescheitert. Teilstücke sind jetzt Proben ohne Wiederholung und zählen
    nicht zur Fehlerserie – über den echten Weg polymarket.fetch_markets -> http -> sources geprüft."""
    import time as _t

    from polybot import http
    from polybot.agents import strategy as S
    items = [{"id": str(i)} for i in range(250)]

    class R:
        def __init__(self, code, data):
            self.status_code, self._d, self.headers, self.text = code, data, {}, "internal server error"

        def json(self):
            return self._d

    def get(url, params=None, timeout=None, headers=None):
        lo, n = params["offset"], params["limit"]
        return R(500, None) if lo <= 101 < lo + n else R(200, items[lo:lo + n])   # defekt gleich vorn
    monkeypatch.setattr(http.SESSION, "get", get)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    sources.reset()
    sa = S.StrategyAgent(Store(str(tmp_path / "s.sqlite")), fetch_history=lambda *a: [])
    got, bad = sa.fetch_page({"tag_id": 1}, 100, 100, _t.time() + 60)
    assert (len(got), bad) == (99, 1)
    assert sources.paused("polymarket_gamma") == 0 and sources.streak("polymarket_gamma") == 0
    sources.reset()
