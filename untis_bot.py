"""Untis-Bot: meldet Ausfälle und Änderungen im Stundenplan per ntfy aufs Handy.

Liest den öffentlichen Klassen-Stundenplan (ohne Login), vergleicht ihn mit dem
letzten Stand (state.json) und schickt bei Änderungen eine Push-Nachricht.
"""
import datetime as dt
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo"""Untis-Bot: meldet Ausfälle und Änderungen im Stundenplan per ntfy aufs Handy.

Liest den öffentlichen Klassen-Stundenplan (ohne Login), vergleicht ihn mit dem
letzten Stand (state.json) und schickt bei Änderungen eine Push-Nachricht.
"""
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

# ---- Einstellungen -------------------------------------------------------
SERVER = "https://bsh.webuntis.com"
SCHULE = "bsh"
KLASSE = "GYTE9"
KLASSE_ID = 11284
# Kursgruppen: Von allen Gruppen mit diesem Anfang nur die eigene beachten.
KURSE = {"29SPN": "29SPNe", "29DÄN": "29DÄNf"}
# Fächer, die ich nicht habe (z. B. Philosophie statt Religion)
NICHT_MEINE_FAECHER = {"PHI"}
TAGE = 14  # so viele Tage im Voraus prüfen
STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
# --------------------------------------------------------------------------

TZ = ZoneInfo("Europe/Berlin")
WOCHENTAG = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def _get_json(url, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def hole_stundenplan(start, ende):
    """Holt den öffentlichen Stundenplan genau wie die öffentliche Webseite (ohne Login)."""
    h = {
        "anonymous-school": SCHULE,
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Stundenplan-Benachrichtigung)",
    }
    app = _get_json(f"{SERVER}/WebUntis/api/rest/view/v1/app/data", h)
    h["X-Webuntis-Api-School-Year-Id"] = str(app["currentSchoolYear"]["id"])
    url = (
        f"{SERVER}/WebUntis/api/rest/view/v1/timetable/entries"
        f"?start={start}&end={ende}&format=4&resourceType=CLASS"
        f"&resources={KLASSE_ID}&periodTypes=&timetableType=STANDARD&layout=START_TIME"
    )
    return _get_json(url, h)


def _namen(pos):
    """(aktuell, vorher) Kurzname aus einem position-Feld."""
    if not pos:
        return None, None
    cur = pos[0].get("current") or {}
    rem = pos[0].get("removed") or {}
    return cur.get("shortName"), rem.get("shortName")


def _fremder_kurs(info):
    for anfang, meiner in KURSE.items():
        if info.startswith(anfang) and info != meiner:
            return True
    return False


def stunden(data):
    """Macht aus der Untis-Antwort ein Dict {Schlüssel: Stunde}."""
    out = {}
    for tag in data.get("days", []):
        for e in tag.get("gridEntries", []):
            info = e.get("lessonInfo") or ""
            if _fremder_kurs(info):
                continue
            fach, fach_alt = _namen(e.get("position2"))
            raum, raum_alt = _namen(e.get("position1"))
            start = e["duration"]["start"]
            name = fach or fach_alt or e.get("name") or "?"
            if name in NICHT_MEINE_FAECHER:
                continue
            key = f"{start}|{info or name}"
            out[key] = {
                "start": start,
                "ende": e["duration"]["end"],
                "fach": name,
                "fach_alt": fach_alt,
                "raum": raum,
                "raum_alt": raum_alt,
                "status": e.get("status") or "REGULAR",
                "text": (e.get("substitutionText") or "").strip(),
            }
    return out


def _wann(s):
    d = dt.datetime.fromisoformat(s["start"])
    return f"{WOCHENTAG[d.weekday()]} {d:%d.%m.} {d:%H:%M}–{s['ende'][11:16]} {s['fach']}"


def _zeile(n):
    if n["status"] == "CANCELLED":
        z = f"❌ {_wann(n)} fällt aus"
    elif n["status"] == "ADDED":
        z = f"➕ {_wann(n)} zusätzlich" + (f", Raum {n['raum']}" if n["raum"] else "")
    elif n["status"] == "REGULAR":
        z = f"✅ {_wann(n)} findet wieder normal statt"
    else:
        teile = []
        if n["fach_alt"] and n["fach_alt"] != n["fach"]:
            teile.append(f"statt {n['fach_alt']}")
        if n["raum_alt"] and n["raum_alt"] != n["raum"]:
            teile.append(f"Raum {n['raum_alt']} → {n['raum']}")
        z = f"🔄 {_wann(n)} geändert" + (": " + ", ".join(teile) if teile else "")
    if n["text"] and n["status"] != "REGULAR":
        z += f" ({n['text']})"
    return z


def meldungen(alt, neu, heute):
    msgs = []
    for k in sorted(neu):
        n, a = neu[k], alt.get(k)
        if n["start"][:10] < heute or a == n:
            continue
        if a is None:
            if n["status"] != "REGULAR":  # neue Tage im Fenster: nur Abweichungen melden
                msgs.append(_zeile(n))
        elif n["status"] == "REGULAR" and a["status"] == "REGULAR":
            if n["raum"] != a["raum"]:
                msgs.append(f"🔄 {_wann(n)}: Raum {a['raum']} → {n['raum']}")
        else:
            msgs.append(_zeile(n))
    letzter_tag = max((n["start"][:10] for n in neu.values()), default=heute)
    for k in sorted(alt):
        a = alt[k]
        if k not in neu and heute <= a["start"][:10] <= letzter_tag:
            msgs.append(f"⚠️ {_wann(a)} steht nicht mehr im Plan")
    return msgs


def sende(text, titel=f"Stundenplan {KLASSE}"):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print("NTFY_TOPIC fehlt – Nachricht nur hier:\n" + text)
        return
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}",
        data=text.encode("utf-8"),
        headers={"Title": titel, "Tags": "school"},
    )
    urllib.request.urlopen(req, timeout=30).read()


def main():
    jetzt = dt.datetime.now(TZ)
    heute = jetzt.date().isoformat()
    ende = (jetzt.date() + dt.timedelta(days=TAGE)).isoformat()

    neu = stunden(hole_stundenplan(heute, ende))
    print(f"{len(neu)} Stunden von {heute} bis {ende} gelesen.")

    if not os.path.exists(STATE):
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(neu, f, ensure_ascii=False, indent=1, sort_keys=True)
        sende(f"Bot läuft ✅ – {len(neu)} Stunden der nächsten {TAGE} Tage werden überwacht.")
        return

    with open(STATE, encoding="utf-8") as f:
        alt = json.load(f)

    if not neu and len([s for s in alt.values() if s["start"][:10] >= heute]) > 5:
        print("Leere Antwort trotz bekanntem Plan – wird ignoriert.")
        return

    msgs = meldungen(alt, neu, heute)
    if msgs:
        print("\n".join(msgs))
        sende("\n".join(msgs[:30]))

    neu_ohne_alt = {k: v for k, v in neu.items() if v["start"][:10] >= heute}
    if neu_ohne_alt != alt:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(neu_ohne_alt, f, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        print(f"Fehler von Untis: HTTP {e.code} bei {e.url}")
        sys.exit(1)


# ---- Einstellungen -------------------------------------------------------
SERVER = "https://bsh.webuntis.com"
SCHULE = "bsh"
KLASSE = "GYTE9"
KLASSE_ID = 11284
# Kursgruppen: Von allen Gruppen mit diesem Anfang nur die eigene beachten.
KURSE = {"29SPN": "29SPNe", "29DÄN": "29DÄNf"}
# Fächer, die ich nicht habe (z. B. Philosophie statt Religion)
NICHT_MEINE_FAECHER = {"PHI"}
TAGE = 14  # so viele Tage im Voraus prüfen
STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
# --------------------------------------------------------------------------

TZ = ZoneInfo("Europe/Berlin")
WOCHENTAG = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def _opener():
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [
        ("User-Agent", "Mozilla/5.0 (Stundenplan-Benachrichtigung)"),
        ("Accept", "application/json, text/plain, */*"),
    ]
    return op


def _get(op, url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with op.open(req, timeout=30) as r:
        return r.read().decode("utf-8")


def hole_stundenplan(start, ende):
    """Holt den öffentlichen Stundenplan wie die Webseite (Cookie, dann ggf. Token)."""
    op = _opener()
    _get(op, f"{SERVER}/WebUntis/?school={SCHULE}")  # setzt Schul-Cookie
    url = (
        f"{SERVER}/WebUntis/api/rest/view/v1/timetable/entries"
        f"?start={start}&end={ende}&format=4&resourceType=CLASS"
        f"&resources={KLASSE_ID}&periodTypes=&timetableType=STANDARD&layout=START_TIME"
    )
    try:
        return json.loads(_get(op, url))
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403, 404):
            raise
    token = _get(op, f"{SERVER}/WebUntis/api/token/new").strip().strip('"')
    return json.loads(_get(op, url, {"Authorization": "Bearer " + token}))


def _namen(pos):
    """(aktuell, vorher) Kurzname aus einem position-Feld."""
    if not pos:
        return None, None
    cur = pos[0].get("current") or {}
    rem = pos[0].get("removed") or {}
    return cur.get("shortName"), rem.get("shortName")


def _fremder_kurs(info):
    for anfang, meiner in KURSE.items():
        if info.startswith(anfang) and info != meiner:
            return True
    return False


def stunden(data):
    """Macht aus der Untis-Antwort ein Dict {Schlüssel: Stunde}."""
    out = {}
    for tag in data.get("days", []):
        for e in tag.get("gridEntries", []):
            info = e.get("lessonInfo") or ""
            if _fremder_kurs(info):
                continue
            fach, fach_alt = _namen(e.get("position2"))
            raum, raum_alt = _namen(e.get("position1"))
            start = e["duration"]["start"]
            name = fach or fach_alt or e.get("name") or "?"
            if name in NICHT_MEINE_FAECHER:
                continue
            key = f"{start}|{info or name}"
            out[key] = {
                "start": start,
                "ende": e["duration"]["end"],
                "fach": name,
                "fach_alt": fach_alt,
                "raum": raum,
                "raum_alt": raum_alt,
                "status": e.get("status") or "REGULAR",
                "text": (e.get("substitutionText") or "").strip(),
            }
    return out


def _wann(s):
    d = dt.datetime.fromisoformat(s["start"])
    return f"{WOCHENTAG[d.weekday()]} {d:%d.%m.} {d:%H:%M}–{s['ende'][11:16]} {s['fach']}"


def _zeile(n):
    if n["status"] == "CANCELLED":
        z = f"❌ {_wann(n)} fällt aus"
    elif n["status"] == "ADDED":
        z = f"➕ {_wann(n)} zusätzlich" + (f", Raum {n['raum']}" if n["raum"] else "")
    elif n["status"] == "REGULAR":
        z = f"✅ {_wann(n)} findet wieder normal statt"
    else:
        teile = []
        if n["fach_alt"] and n["fach_alt"] != n["fach"]:
            teile.append(f"statt {n['fach_alt']}")
        if n["raum_alt"] and n["raum_alt"] != n["raum"]:
            teile.append(f"Raum {n['raum_alt']} → {n['raum']}")
        z = f"🔄 {_wann(n)} geändert" + (": " + ", ".join(teile) if teile else "")
    if n["text"] and n["status"] != "REGULAR":
        z += f" ({n['text']})"
    return z


def meldungen(alt, neu, heute):
    msgs = []
    for k in sorted(neu):
        n, a = neu[k], alt.get(k)
        if n["start"][:10] < heute or a == n:
            continue
        if a is None:
            if n["status"] != "REGULAR":  # neue Tage im Fenster: nur Abweichungen melden
                msgs.append(_zeile(n))
        elif n["status"] == "REGULAR" and a["status"] == "REGULAR":
            if n["raum"] != a["raum"]:
                msgs.append(f"🔄 {_wann(n)}: Raum {a['raum']} → {n['raum']}")
        else:
            msgs.append(_zeile(n))
    letzter_tag = max((n["start"][:10] for n in neu.values()), default=heute)
    for k in sorted(alt):
        a = alt[k]
        if k not in neu and heute <= a["start"][:10] <= letzter_tag:
            msgs.append(f"⚠️ {_wann(a)} steht nicht mehr im Plan")
    return msgs


def sende(text, titel=f"Stundenplan {KLASSE}"):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print("NTFY_TOPIC fehlt – Nachricht nur hier:\n" + text)
        return
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}",
        data=text.encode("utf-8"),
        headers={"Title": titel, "Tags": "school"},
    )
    urllib.request.urlopen(req, timeout=30).read()


def main():
    jetzt = dt.datetime.now(TZ)
    heute = jetzt.date().isoformat()
    ende = (jetzt.date() + dt.timedelta(days=TAGE)).isoformat()

    neu = stunden(hole_stundenplan(heute, ende))
    print(f"{len(neu)} Stunden von {heute} bis {ende} gelesen.")

    if not os.path.exists(STATE):
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(neu, f, ensure_ascii=False, indent=1, sort_keys=True)
        sende(f"Bot läuft ✅ – {len(neu)} Stunden der nächsten {TAGE} Tage werden überwacht.")
        return

    with open(STATE, encoding="utf-8") as f:
        alt = json.load(f)

    if not neu and len([s for s in alt.values() if s["start"][:10] >= heute]) > 5:
        print("Leere Antwort trotz bekanntem Plan – wird ignoriert.")
        return

    msgs = meldungen(alt, neu, heute)
    if msgs:
        print("\n".join(msgs))
        sende("\n".join(msgs[:30]))

    neu_ohne_alt = {k: v for k, v in neu.items() if v["start"][:10] >= heute}
    if neu_ohne_alt != alt:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(neu_ohne_alt, f, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as e:
        print(f"Fehler von Untis: HTTP {e.code} bei {e.url}")
        sys.exit(1)
