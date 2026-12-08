"""Arbeitsspeicher freigeben und messen (2.11.5) – darf nie stören und ändert keine Daten."""
import sys

import pytest

from polybot import speicher


def test_messen_liefert_alle_felder():
    m = speicher.messen()
    assert set(m) == {"rss_mb", "container_mb", "anon_mb", "cache_mb"}
    if sys.platform.startswith("linux"):
        assert m["rss_mb"] and m["rss_mb"] > 0


def test_freigeben_wirft_nie_und_meldet_vorher_nachher():
    müll = [{"i": i, "t": "x" * 50} for i in range(200_000)]
    del müll
    r = speicher.freigeben()
    assert set(r) == {"vorher_mb", "nachher_mb", "malloc_trim"}
    if sys.platform.startswith("linux"):
        assert r["nachher_mb"] <= r["vorher_mb"] + 5


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="posix_fadvise nur unter Linux geprüft")
def test_cache_verwerfen_laesst_die_datei_unveraendert(tmp_path):
    f = tmp_path / "sicherung.sqlite"
    f.write_bytes(b"abc" * 1000)
    assert speicher.cache_verwerfen(str(f)) is True
    assert f.read_bytes() == b"abc" * 1000
    assert speicher.cache_verwerfen(str(tmp_path / "fehlt.sqlite")) is False



@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="posix_fadvise nur unter Linux geprüft")
def test_cache_verwerfen_bei_laufender_datenbank_ohne_sync(tmp_path):
    import sqlite3
    db = sqlite3.connect(str(tmp_path / "bot.sqlite"))
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE t (x)")
    db.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(1000)])
    db.commit()
    for ext in ("", "-wal"):
        speicher.cache_verwerfen(str(tmp_path / "bot.sqlite") + ext, sync=False)
    assert db.execute("SELECT COUNT(*), SUM(x) FROM t").fetchone() == (1000, 499500)   # Daten unverändert lesbar


def test_zeile():
    text = speicher.zeile({"vorher_mb": 512.4, "nachher_mb": 301.0},
                          {"container_mb": 640.2, "cache_mb": 210.0})
    assert text == "Prozess 512 → 301 MB · Container 640 MB (Datei-Cache 210 MB)"
    assert speicher.zeile({"vorher_mb": None, "nachher_mb": None}, {"container_mb": None}) == "Prozess ? → ? MB"
