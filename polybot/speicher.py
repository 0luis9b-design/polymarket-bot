"""Arbeitsspeicher messen und nach jedem Takt freigeben.

Anlass (08.12.2026): Railway berechnet den Arbeitsspeicher des ganzen Containers – im Schnitt 0,83 GB, das
meiste der monatlichen Kosten. Der Prozess selbst lag laut Bericht bei 430–550 MB, üblich wären 200–300 MB.
Große Abfragen (Datensatz, Lernen, Prüfsummen-Kette) holen zehntausende Zeilen auf einmal; danach bleibt der
frei gewordene Speicher beim Prozess liegen, statt an das System zurückzugehen.

Was hier passiert, ändert nichts an Wetten oder Prognosen:
  * `freigeben()` räumt nach jedem Takt auf (Pythons Müllabfuhr, dann `malloc_trim` der C-Bibliothek, die
    freie Blöcke an das System zurückgibt).
  * `cache_verwerfen(pfad)` sagt dem System, dass eine Datei nicht im Datei-Cache bleiben muss: die tägliche
    Sicherung (wird nur bei einer Wiederherstellung gelesen) und nach jedem Takt die Datenbank selbst (2.11.6).
    Messung nach dem ersten Takt mit 2.11.5: Prozess 164 MB, Container 647 MB, davon 461 MB Datei-Cache – das ist
    fast die ganze Datenbank (456 MB), die zwischen den Takten ungenutzt im Speicher lag und mitberechnet wurde.
    SQLite liest beim nächsten Takt von der Platte; nur ungeänderte Seiten werden verworfen, nichts geht verloren.
  * `messen()` liefert die Zahlen für die Takt-Zeile im Log: Prozess, Container, davon Datei-Cache.
Was das System nicht hergibt (z. B. unter Windows oder ohne cgroup), bleibt None.
"""
import ctypes
import ctypes.util
import gc
import os

_libc = None


def _malloc_trim():
    """`malloc_trim(0)` der glibc; False, wenn es sie nicht gibt (z. B. musl, macOS, Windows)."""
    global _libc
    if _libc is None:
        try:
            name = ctypes.util.find_library("c")
            _libc = ctypes.CDLL(name) if name else False
            if _libc and not hasattr(_libc, "malloc_trim"):
                _libc = False
        except OSError:
            _libc = False
    if not _libc:
        return False
    try:
        _libc.malloc_trim(0)
        return True
    except Exception:  # noqa: BLE001 – Aufräumen darf nie stören
        return False


def _rss_mb():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
    except (OSError, ValueError):
        pass
    return None


def _cgroup():
    """Container-Speicher in MB: gesamt, davon Programmdaten (anon) und Datei-Cache (file). cgroup v2, sonst v1."""
    out = {"container_mb": None, "anon_mb": None, "cache_mb": None}
    for current, stat, anon, cache in (("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.stat", "anon", "file"),
                                       ("/sys/fs/cgroup/memory/memory.usage_in_bytes", "/sys/fs/cgroup/memory/memory.stat", "rss", "cache")):
        try:
            with open(current) as f:
                out["container_mb"] = round(int(f.read().strip()) / 1048576, 1)
        except (OSError, ValueError):
            continue
        try:
            with open(stat) as f:
                for line in f:
                    key, _, val = line.partition(" ")
                    if key == anon:
                        out["anon_mb"] = round(int(val) / 1048576, 1)
                    elif key == cache:
                        out["cache_mb"] = round(int(val) / 1048576, 1)
        except (OSError, ValueError):
            pass
        break
    return out


def messen():
    return {"rss_mb": _rss_mb(), **_cgroup()}


def freigeben():
    """Nach einem Takt: Müllabfuhr und freie Blöcke an das System zurück. Gibt Prozess-Speicher vorher/nachher zurück."""
    vorher = _rss_mb()
    try:
        gc.collect()
    except Exception:  # noqa: BLE001
        pass
    getrimmt = _malloc_trim()
    return {"vorher_mb": vorher, "nachher_mb": _rss_mb(), "malloc_trim": getrimmt}


def cache_verwerfen(pfad, sync=True):
    """Datei aus dem Datei-Cache des Systems nehmen (nur ein Hinweis an das System; Inhalt und Datei bleiben).

    `sync=False` für die laufende Datenbank: SQLite schreibt selbst auf die Platte; verworfen werden dann nur die
    Seiten, die schon dort stehen."""
    if not hasattr(os, "posix_fadvise"):
        return False
    try:
        fd = os.open(pfad, os.O_RDONLY)
    except OSError:
        return False
    try:
        if sync:
            os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def zeile(frei, mess):
    """Kurzer Text für die Takt-Zeile, z. B. „Prozess 512 → 301 MB · Container 640 MB (Datei-Cache 210 MB)“."""
    def mb(v):
        return "?" if v is None else f"{v:.0f}"
    teile = [f"Prozess {mb(frei.get('vorher_mb'))} → {mb(frei.get('nachher_mb'))} MB"]
    if mess.get("container_mb") is not None:
        teile.append(f"Container {mb(mess['container_mb'])} MB (Datei-Cache {mb(mess.get('cache_mb'))} MB)")
    return " · ".join(teile)
