"""Prompt sources: a fixed prompt, a list, or a daily theme (date, season, weather)."""
import hashlib
import logging
import random
from datetime import date

import requests

logger = logging.getLogger(__name__)

# Subjects that read well on a small color or black and white e-ink screen.
DEFAULT_SUBJECTS = [
    "a lighthouse on a rocky coast",
    "a mountain lake with a small wooden boat",
    "a fox resting in a quiet forest",
    "a cozy cabin with smoke from the chimney",
    "an old town street with small shops",
    "a sailboat on the open sea",
    "a hot air balloon over rolling hills",
    "a steam train crossing a stone bridge",
    "a cat sleeping on a sunny windowsill",
    "an owl on a branch",
    "a windmill in a field",
    "a japanese garden with a red bridge",
    "a desert road with cacti",
    "a harbor with fishing boats",
    "a tree house in a big oak tree",
    "a vintage bicycle leaning on a wall with flowers",
    "a mountain village",
    "a deer in a meadow",
    "a bookshop corner with a reading chair",
    "a koi pond with lily pads",
    "a castle on a hill",
    "a pair of puffins on a cliff",
    "a farmhouse with a red barn",
    "a city skyline by the river",
    "a whale tail rising from the ocean",
    "a greenhouse full of plants",
    "a camping tent under tall pines",
    "a bear catching fish in a river",
    "a tram on a hilly street",
    "a beach hut with a striped umbrella",
]

SEASONS_NORTH = {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
                 6: "summer", 7: "summer", 8: "summer", 9: "autumn", 10: "autumn", 11: "autumn"}
FLIP = {"winter": "summer", "summer": "winter", "spring": "autumn", "autumn": "spring"}

SEASON_WORDS = {
    "winter": "in winter",
    "spring": "in spring with fresh blossoms",
    "summer": "on a bright summer day",
    "autumn": "in autumn with golden leaves",
}

HOLIDAYS = {
    (1, 1): "New Year's Day, festive mood",
    (2, 14): "Valentine's Day, small red hearts",
    (10, 31): "Halloween, carved pumpkins",
    (12, 24): "Christmas Eve, festive lights",
    (12, 25): "Christmas, festive lights",
    (12, 31): "New Year's Eve, fireworks in the sky",
}

# WMO weather codes used by Open-Meteo
def weather_words(code):
    if code is None:
        return None
    code = int(code)
    if code == 0:
        return "clear sunny sky"
    if code in (1, 2):
        return "a few soft clouds"
    if code == 3:
        return "overcast sky"
    if code in (45, 48):
        return "misty fog"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain and wet reflections"
    if 71 <= code <= 77 or code in (85, 86):
        return "falling snow"
    if code >= 95:
        return "a dramatic thunderstorm"
    return None


def season_for(day, latitude=None):
    s = SEASONS_NORTH[day.month]
    if latitude is not None and latitude < 0:
        s = FLIP[s]
    return s


def get_forecast(lat, lon, day):
    """Weather code and temperatures for one day from Open-Meteo (free, no key). None on failure."""
    try:
        res = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={"latitude": lat, "longitude": lon, "daily": "weather_code,temperature_2m_max",
                    "timezone": "auto", "forecast_days": 4},
            timeout=10,
        )
        data = res.json().get("daily") or {}
        days = data.get("time") or []
        key = day.isoformat()
        if key in days:
            i = days.index(key)
            return {"code": data["weather_code"][i], "tmax": data["temperature_2m_max"][i]}
    except Exception as e:  # weather is optional
        logger.info("Open-Meteo forecast failed: %s", e)
    return None


def find_weather_location(device_config):
    """Latitude and longitude from a Weather plugin instance, if the user has one."""
    try:
        pm = device_config.get_playlist_manager()
        for playlist in pm.playlists:
            for inst in playlist.plugins:
                if inst.plugin_id == "weather":
                    lat = float(str(inst.settings.get("latitude", "")).strip())
                    lon = float(str(inst.settings.get("longitude", "")).strip())
                    return lat, lon
    except Exception:
        pass
    return None


def parse_lines(text):
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def pick_from_list(items, order, state, blocked=()):
    """Next prompt from the user's list: random (no repeat of the last one) or in order.
    Prompts the content filter blocked are skipped. Returns (prompt, changes): the changes
    are saved only after the picture really started."""
    usable = [p for p in items if p not in blocked]
    if not usable:
        return None, {}
    if order == "order":
        start = int(state.get("list_index", 0))
        for step in range(len(items)):
            i = (start + step) % len(items)
            if items[i] not in blocked:
                return items[i], {"list_index": i + 1}
    last = state.get("last_list_item")
    choices = [p for p in usable if p != last] or usable
    item = random.choice(choices)
    return item, {"last_list_item": item}


def daily_theme(settings, device_config, day, frame_key, nth=0):
    """Builds a prompt for one day. Returns (prompt, note) where note explains the theme.
    nth is the number of pictures already made for that day: the first one of the day
    always gets the same subject, later ones (frequent refreshes) get other subjects."""
    subjects = parse_lines(settings.get("themeSubjects")) or DEFAULT_SUBJECTS
    seed = int(hashlib.sha256(f"{frame_key}:{day.isoformat()}".encode()).hexdigest(), 16)
    subject = subjects[(seed + nth) % len(subjects)]

    lat = lon = None
    try:
        lat = float(str(settings.get("latitude", "")).strip())
        lon = float(str(settings.get("longitude", "")).strip())
    except ValueError:
        found = find_weather_location(device_config)
        if found:
            lat, lon = found

    season = season_for(day, lat)
    parts = [subject, SEASON_WORDS[season]]
    note = [season]

    if settings.get("useWeather", "true") == "true" and lat is not None:
        fc = get_forecast(lat, lon, day)
        words = weather_words(fc["code"]) if fc else None
        if words:
            # weather wins over the season words: no "bright summer day" in a storm, no snow in summer
            if words != "clear sunny sky":
                parts[1] = "" if ("snow" in words and season == "summer") else "in " + season
            parts.append(words)
            note.append(words)

    if settings.get("useHolidays", "true") == "true":
        h = HOLIDAYS.get((day.month, day.day))
        if h:
            parts.append(h)
            note.append(h.split(",")[0])

    prompt = ", ".join(p for p in parts if p)
    return prompt[:1].upper() + prompt[1:], ", ".join(note)


def theme_count(state, day):
    return (state.get("theme_days") or {}).get(day.isoformat(), 0)


def build_prompt(settings, device_config, state, day, frame_key):
    """Returns (prompt, note, changes). note is a short text for the status box;
    changes go into the state only after the picture really started."""
    source = settings.get("promptSource", "daily")
    if source == "fixed":
        p = (settings.get("prompt") or "").strip()
        if not p:
            raise ValueError("Enter a prompt, or pick another prompt source.")
        return p, "fixed prompt", {}
    if source == "list":
        items = parse_lines(settings.get("promptList"))
        if not items:
            raise ValueError("Add at least one prompt to the list (one per line).")
        p, changes = pick_from_list(items, settings.get("listOrder", "random"), state,
                                    set(state.get("blocked_items") or []))
        if not p:
            raise ValueError("The content filter blocked every prompt in the list. Change the list to continue.")
        return p, "from your list", changes
    nth = theme_count(state, day)
    days = dict(state.get("theme_days") or {})
    days[day.isoformat()] = nth + 1
    for old in sorted(days)[:-7]:
        del days[old]
    prompt, note = daily_theme(settings, device_config, day, frame_key, nth)
    return prompt, note, {"theme_days": days}
