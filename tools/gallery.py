"""Makes the README gallery with the plugin's own code: daily theme prompts for several dates,
the same prompt wrapping and size choice as the plugin, the plugin's ClipCloud client.
Usage: python gallery.py INKYPI_SRC OUT_DIR   (CLIPCLOUD_API_KEY must be set)"""
import json, os, sys, time
from datetime import date

src, out = sys.argv[1], sys.argv[2]
sys.path.insert(0, src)
os.makedirs(out, exist_ok=True)
from plugins.clipcloud_image import clipcloud_image as plugin, clipcloud_api as api, prompts  # noqa: E402

CASES = [  # (name, date, weather code or None, screen colors, subject)
    ("christmas", date(2026, 12, 25), 71, "color", "a cozy cabin with smoke from the chimney"),
    ("halloween", date(2026, 10, 31), 3, "color", "an old town street with small shops"),
    ("summer", date(2026, 7, 14), 0, "color", "a sailboat on the open sea"),
    ("spring_rain", date(2026, 4, 9), 61, "color", "a tram on a hilly street"),
    ("autumn_fog", date(2026, 10, 7), 45, "color", "a deer in a meadow"),
    ("winter_sun", date(2026, 1, 20), 0, "color", "a pair of puffins on a cliff"),
    ("bw_storm", date(2026, 8, 2), 95, "bw", "a lighthouse on a rocky coast"),
    ("bw_snow", date(2026, 2, 3), 73, "bw", "a steam train crossing a stone bridge"),
]
size = (800, 480)
style = plugin._auto_style(size)
client = api.Client("direct", os.environ["CLIPCLOUD_API_KEY"])
jobs = {}
for name, day, code, colors, subject in CASES:
    season = prompts.season_for(day, 52.0)
    parts = [subject, prompts.SEASON_WORDS[season], prompts.weather_words(code)]
    h = prompts.HOLIDAYS.get((day.month, day.day))
    if h:
        parts.append(h)
    prompt = ", ".join(p for p in parts if p)
    lead, tail = plugin.EINK_HINTS[colors]
    full = lead + prompt + tail + ", wide landscape composition"
    jobs[name] = dict(client.start(full, style, plugin.DEFAULT_NEGATIVE), prompt=prompt, colors=colors, t0=time.time())
    print("started", name, "|", prompt, flush=True)
left = set(jobs)
while left:
    time.sleep(30)
    for name in list(left):
        status, data = client.check(jobs[name])
        if status == "done":
            open(os.path.join(out, name + ".webp"), "wb").write(client.download(data[0]))
            jobs[name]["secs"] = round(time.time() - jobs[name]["t0"])
            left.discard(name); print("ready", name, jobs[name]["secs"], "s", flush=True)
        elif status != "running":
            jobs[name]["error"] = data; left.discard(name); print("failed", name, data, flush=True)
json.dump(jobs, open(os.path.join(out, "gallery.json"), "w"), indent=1)
