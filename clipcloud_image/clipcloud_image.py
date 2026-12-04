"""ClipCloud AI Picture: a new AI picture on the e-ink screen, made ahead of time.

How the waiting is hidden:
- every refresh shows a picture that is already on the Pi and starts the next one in the background;
- a background thread checks running jobs every 30 seconds and downloads finished pictures;
- the very first picture shows a short "painting" screen, which is replaced on its own.

Network calls never run while a frame's lock is held. generate_image only talks to the network
when the Pi has no picture for the frame at all (the first picture, or after an error screen),
because InkyPi refreshes the screen and serves its web UI from single threads.

Each playlist instance has its own queue. "Update Now" on the plugin page without a playlist
instance uses one shared queue per set of settings, so reloading the page keeps the prepared picture.
"""
import hashlib
import io
import json
import logging
import os
import shutil
import threading
import time
from datetime import datetime, timedelta

import pytz
from flask import jsonify, request, send_file
from PIL import Image, ImageDraw, ImageOps, features

from blueprints.plugin import plugin_bp
from config import Config
from plugins.base_plugin.base_plugin import BasePlugin
from utils.app_utils import get_font, parse_form
from utils.image_utils import compute_image_hash, pad_image_blur

from . import clipcloud_api as api
from . import prompts

logger = logging.getLogger(__name__)

PLUGIN_ID = "clipcloud_image"
# Queue state lives next to InkyPi's device.json (not served over the network);
# only the pictures live in the static folder. Both survive a plugin update.
DATA_ROOT = os.path.join(Config.BASE_DIR, "config", PLUGIN_ID)
PIC_ROOT = os.path.join(Config.plugin_image_dir, PLUGIN_ID)

POLL_SECONDS = 30
FIRST_WAIT_SECONDS = int(os.getenv("CLIPCLOUD_FIRST_WAIT", "45"))  # first "Update Now" waits this long, then shows the painting screen
GIVE_UP_MINUTES = 30          # a job that is not done by then is dropped (never sent again)
GONE_AFTER = 3                # drop a job after this many "unknown job" answers in a row
DOWNLOAD_TRIES = 3
RETRY_MINUTES = 10            # a start that surely did not reach the server is tried again after this
UNCERTAIN_BLOCK_MINUTES = 60  # after a start that may have reached the server, no new start for this long
STARTING_STALE_SECONDS = 300
BALANCE_TIMEOUT = 15
FIRST_WAIT_DOWNLOAD_TIMEOUT = 20
MANUAL_KEEP_DAYS = 7          # queues of "Update Now" without a playlist instance are removed when unused this long
CHECK_TIMEOUT = 15            # seconds for one status check
DEFAULT_DAILY_LIMIT = 20      # ClipCloud gives 25 free images a day per key
DEFAULT_NEGATIVE = "text, letters, words, watermark, signature, frame, border"
STATUS_CACHE_SECONDS = 300
# Tested with InkyPi's dithering: flat colors and clear outlines stay clean on 6 and 7 color panels,
# photo-like pictures turn into noise. Black and white panels look best with ink drawings.
# Naming the medium first works far more often than adding style words at the end.
EINK_HINTS = {
    "color": ("Flat color illustration: ", ". Bold shapes, clean outlines, strong contrast, flat vivid colors, simple composition"),
    "bw": ("Black and white ink drawing: ", ". Bold black lines, high contrast, white background, no gray shading"),
}
KEEP_FILES = 6

# Sizes made for wide, square and tall screens. "auto" picks the closest shape;
# large panels get a large size of the same shape.
AUTO_SIZES = [
    ("HQ-1200-640-h", 1216, 640),
    ("HQ-1024-640-h", 1024, 640),
    ("HQ-768-512-h", 768, 512),
    ("HQ-832-640-h", 832, 640),
    ("HD-HQ", 1024, 1024),
    ("HQ-512-768-v", 512, 768),
    ("HQ-640-1024-v", 640, 1024),
]
AUTO_SIZES_LARGE = [  # 1.8 to 3.6 credits; the 4K-like sizes cost far more and are not needed on e-ink
    ("HQ-1280-720-h", 1280, 768),
    ("FullHD-HQ-h", 1536, 1024),
    ("HD-HQ", 1024, 1024),
    ("FullHD-HQ-v", 1024, 1536),
]

STYLES = [
    ("auto", "Best for e-ink (size fits the screen)"),
    ("illustration", "Illustration"),
    ("aquarelle", "Watercolor"),
    ("pop-art", "Pop art"),
    ("anime", "Anime"),
    ("pixel-art", "Pixel art"),
    ("oldphoto", "Old photo (good for black and white)"),
    ("photorealistic-1", "Photo"),
    ("baroque", "Baroque painting"),
    ("standard-2", "Standard"),
    ("HD-HQ", "High quality, square"),
    ("FullHD-HQ-h", "Full HD, wide"),
    ("FullHD-HQ-v", "Full HD, tall"),
    ("graffiti", "Graffiti"),
    ("neon-noir", "Neon noir"),
    ("tilt-shift", "Tilt-shift"),
]

_locks = {}
_locks_guard = threading.Lock()
_usage_lock = threading.Lock()
_poller = None
_status_cache = {}


# ------------------------------------------------------------------ small helpers
def _frame_lock(key):
    with _locks_guard:
        return _locks.setdefault(key, threading.RLock())


def _now(device_config):
    tz = (device_config.get_config("timezone", default="UTC") if device_config else None) or "UTC"
    try:
        return datetime.now(pytz.timezone(tz))
    except Exception:
        return datetime.now(pytz.utc)


def _valid_key(key):
    return bool(key) and len(key) <= 40 and all(c.isalnum() or c in "-_" for c in key)


def _frame_key(settings):
    """Each instance gets a random frame key from the settings page. Old or hand-made settings
    without one get a key from the settings themselves."""
    key = (settings.get("frameKey") or "").strip()
    if _valid_key(key):
        return key
    parts = [settings.get(k, "") for k in ("promptSource", "prompt", "promptList", "themeSubjects", "style")]
    return "f" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


def _manual_key(settings):
    parts = [settings.get(k, "") for k in ("promptSource", "prompt", "promptList", "themeSubjects", "style",
                                            "screenColors", "route")]
    return "m" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]


def _queue_key(settings, device_config):
    """A playlist instance keeps its own key; anything else (Update Now on the plugin page) shares
    one key per set of settings."""
    key = _frame_key(settings)
    _, inst = _find_instance(device_config, key)
    return key if inst is not None else _manual_key(settings)


def _signature(settings):
    """What makes a picture belong to the current settings."""
    parts = [settings.get(k, "") for k in ("promptSource", "prompt", "promptList", "listOrder", "themeSubjects",
                                            "useWeather", "useHolidays", "latitude", "longitude", "style",
                                            "einkHint", "screenColors", "negativePrompt", "route")]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _pic_dir(key):
    path = os.path.join(PIC_ROOT, key)
    os.makedirs(path, exist_ok=True)
    return path


def _state_path(key):
    return os.path.join(DATA_ROOT, key + ".json")


def _empty_state():
    return {"pending": [], "ready": [], "current": None}


def _load(key):
    try:
        with open(_state_path(key)) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return _empty_state()
    for k, v in _empty_state().items():
        state.setdefault(k, v)
    return state


def _save(key, state):
    os.makedirs(DATA_ROOT, exist_ok=True)
    path = _state_path(key)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, path)


def _all_frames():
    if not os.path.isdir(DATA_ROOT):
        return []
    return [f[:-5] for f in os.listdir(DATA_ROOT) if f.endswith(".json") and f != "usage.json"]


def _env_key(device_config, name):
    if device_config is not None:
        return device_config.load_env_key(name)
    return os.getenv(name)


def _key_id(route, key):
    return route + ":" + hashlib.sha256((key or "").encode()).hexdigest()[:10]


def _usage(day):
    try:
        with open(os.path.join(DATA_ROOT, "usage.json")) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if data.get("date") != day:
        data = {"date": day, "counts": {}}
    return data


def _add_usage(day, key_id):
    with _usage_lock:
        os.makedirs(DATA_ROOT, exist_ok=True)
        data = _usage(day)
        data["counts"][key_id] = data["counts"].get(key_id, 0) + 1
        with open(os.path.join(DATA_ROOT, "usage.json"), "w") as f:
            json.dump(data, f)


def _daily_limit(settings):
    try:
        return max(0, int(settings.get("dailyLimit") or DEFAULT_DAILY_LIMIT))
    except ValueError:
        return DEFAULT_DAILY_LIMIT


def _screen_size(device_config):
    w, h = device_config.get_resolution()
    if device_config.get_config("orientation") == "vertical":
        w, h = h, w
    return w, h


def _auto_style(size):
    ratio = size[0] / size[1]
    name, w, h = min(AUTO_SIZES, key=lambda s: abs(s[1] / s[2] - ratio))
    if max(size) > 1.5 * max(w, h):
        name = min(AUTO_SIZES_LARGE, key=lambda s: abs(s[1] / s[2] - ratio))[0]
    return name


def _find_instance(device_config, key):
    """The playlist instance whose settings carry this frame key, if any."""
    try:
        for playlist in device_config.get_playlist_manager().playlists:
            for inst in playlist.plugins:
                if inst.plugin_id == PLUGIN_ID and inst.settings.get("frameKey") == key:
                    return playlist, inst
    except Exception:
        pass
    return None, None


def _next_show_time(device_config, key, now):
    """When the picture started now will most likely be shown: at the next refresh of this instance."""
    _, inst = _find_instance(device_config, key)
    refresh = getattr(inst, "refresh", None) or {}
    try:
        if refresh.get("interval"):
            return now + timedelta(seconds=int(refresh["interval"]))
        if refresh.get("scheduled"):
            hh, mm = [int(x) for x in refresh["scheduled"].split(":")]
            nxt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if nxt <= now:
                nxt += timedelta(days=1)
            return nxt
    except (ValueError, TypeError):
        pass
    return now


def _fit(img, size, mode):
    img = img.convert("RGB")
    if mode == "blur":
        return pad_image_blur(img, size)
    if mode == "white":
        inner = ImageOps.contain(img, size)
        bg = Image.new("RGB", size, "white")
        bg.paste(inner, ((size[0] - inner.size[0]) // 2, (size[1] - inner.size[1]) // 2))
        return bg
    return ImageOps.fit(img, size, Image.LANCZOS)


def _text_screen(size, title, lines):
    w, h = size
    img = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(img)
    big = get_font("Jost", int(min(w, h) * 0.085), "bold")
    small = get_font("Jost", int(min(w, h) * 0.045))
    rows = [(title, big)] + [(t, small) for t in lines]
    y = h * 0.3
    for text, font in rows:
        # wrap long lines
        words, line, out = text.split(), "", []
        for word in words:
            test = (line + " " + word).strip()
            if d.textlength(test, font=font) > w * 0.88 and line:
                out.append(line)
                line = word
            else:
                line = test
        out.append(line)
        for part in out:
            box = d.textbbox((0, 0), part, font=font)
            d.text(((w - (box[2] - box[0])) / 2, y), part, fill="black", font=font)
            y += (box[3] - box[1]) * 1.8
    return img


def _trim_files(key, state):
    folder = _pic_dir(key)
    keep = {p.get("file") for p in state.get("ready", [])}
    if state.get("current"):
        keep.add(state["current"].get("file"))
    files = sorted((f for f in os.listdir(folder) if f.startswith("pic_")), reverse=True)
    for f in files[KEEP_FILES:]:
        if f not in keep:
            try:
                os.remove(os.path.join(folder, f))
            except OSError:
                pass


def _job_id(job):
    return job.get("creation_id") or job.get("run_id")


def _source(state):
    return (state.get("settings") or {}).get("promptSource", "daily")


def _is_blocked(state):
    """A fixed prompt the content filter blocked is not sent again until the settings change."""
    return _source(state) == "fixed" and state.get("blocked_sig") == state.get("sig")


def _has_next(state):
    sig = state.get("sig")
    return any(j.get("sig") == sig for j in state["pending"]) or any(p.get("sig") == sig for p in state["ready"])


def _wants_start(state):
    return bool(state.get("settings")) and not _has_next(state) and not _is_blocked(state)


# --------------------------------------------------------------- starting a job
def _try_start(key, device_config, from_poller=False):
    """Starts the next picture of a frame if it needs one. Network calls run without the frame lock.
    Returns True if a job was started."""
    now = _now(device_config)
    with _frame_lock(key):
        state = _load(key)
        if not _wants_start(state):
            return False
        if from_poller and (not state.get("auto_ok", True) or state.get("retry_at", 0) > now.timestamp()):
            return False
        if now.timestamp() - state.get("starting", 0) < STARTING_STALE_SECONDS:
            return False  # another thread is starting this frame's picture
        if state.get("start_blocked_until", 0) > now.timestamp():
            return False
        settings = dict(state["settings"])
        route = settings.get("route", "direct")
        if route not in api.ROUTES:
            state["last_error"] = f"Unknown payment route: {route}"
            _save(key, state)
            return False
        env_name = api.ROUTES[route]["env"]
        api_key = _env_key(device_config, env_name)
        if not api_key:
            state["last_error"] = f"Add {env_name} on the API Keys page."
            state["retry_at"] = now.timestamp() + RETRY_MINUTES * 60
            _save(key, state)
            return False
        used = _usage(now.date().isoformat())["counts"].get(_key_id(route, api_key), 0)
        if used >= _daily_limit(settings):
            state["last_error"] = "Daily limit reached (%d new pictures). Next one tomorrow." % _daily_limit(settings)
            state["retry_at"] = now.timestamp() + 60 * 60
            _save(key, state)
            return False
        state["starting"] = now.timestamp()
        show_at = _next_show_time(device_config, key, now) if state.get("current") else now
        snapshot = {k: state.get(k) for k in ("list_index", "last_list_item", "blocked_items", "theme_days")}
        _save(key, state)

    # --- no lock from here: balance, weather and the POST can be slow
    result, error, uncertain, changes, job = None, None, False, {}, None
    try:
        client = api.Client(route, api_key)
        if route == "direct":
            bal = api.Client(route, api_key, timeout=BALANCE_TIMEOUT).balance()
            if bal and (bal.get("balance") or 0) <= 0 and (bal.get("free_balance") or 0) <= 0:
                raise api.ClipCloudError("No free ClipCloud images left today and no paid balance. Next one tomorrow.")
        prompt, note, changes = prompts.build_prompt(settings, device_config, snapshot, show_at.date(), key)
        size = _screen_size(device_config)
        style = settings.get("style") or "auto"
        if style == "auto":
            style = _auto_style(size)
        full = prompt
        # named art styles (pop art, anime, photo...) bring their own look; the hint is for size-only styles
        plain_style = style.startswith(("HQ-", "HD-HQ", "FullHD", "standard", "smallHQ"))
        if plain_style and settings.get("einkHint", "true") == "true":
            lead, tail = EINK_HINTS.get(settings.get("screenColors"), EINK_HINTS["color"])
            full = lead + prompt.rstrip(". ") + tail
        if size[0] > size[1] * 1.15:
            full += ", wide landscape composition"
        elif size[1] > size[0] * 1.15:
            full += ", tall portrait composition"
        negative = settings.get("negativePrompt")
        negative = DEFAULT_NEGATIVE if negative is None else negative.strip()
        job = client.start(full, style, negative)
        job.update({"prompt": prompt, "style": style, "sig": _signature(settings), "note": note,
                    "started": time.time(), "for_day": show_at.date().isoformat()})
        result = "started"
        logger.info("ClipCloud job started (%s, %s) for %s: %s", route, style, show_at.date(), prompt)
    except api.StartUncertain as e:
        error, uncertain = str(e), True
    except (api.ClipCloudError, ValueError) as e:
        error = str(e)
    except Exception as e:  # never let a start kill the poller or the refresh
        logger.exception("ClipCloud start failed")
        error = f"Could not start a picture ({type(e).__name__})."

    # --- back under the lock: save the creation_id at once, before anything else
    with _frame_lock(key):
        state = _load(key)
        state.pop("starting", None)
        if result == "started":
            state["pending"].append(job)
            state.update(changes)
            state.pop("last_error", None)
            state.pop("retry_at", None)
            _add_usage(now.date().isoformat(), _key_id(route, api_key))
        elif uncertain:
            state["last_error"] = error
            state["start_blocked_until"] = now.timestamp() + UNCERTAIN_BLOCK_MINUTES * 60
            state["auto_ok"] = False  # only the next refresh may start again
            _add_usage(now.date().isoformat(), _key_id(route, api_key))
        else:
            state["last_error"] = error
            long_wait = "tomorrow" in (error or "")
            state["retry_at"] = now.timestamp() + (60 if long_wait else RETRY_MINUTES) * 60
        _save(key, state)
    return result == "started"


def _start_in_background(key, device_config):
    threading.Thread(target=_try_start, args=(key, device_config), name="clipcloud-start", daemon=True).start()


# ------------------------------------------------------------- checking jobs
def _fail_wait(state):
    """Pause before a replacement after a failed job: 10, 20, 40, then 60 minutes."""
    streak = state.get("fail_streak", 0) + 1
    state["fail_streak"] = streak
    return min(RETRY_MINUTES * 2 ** (streak - 1), 60) * 60


def _check_jobs(key, device_config, quick=False):
    """One check of every running job of a frame. Network runs without the lock.
    quick: one short download try (used on InkyPi's own threads); the poller does the retries.
    Returns (got_picture, ended_without_picture)."""
    with _frame_lock(key):
        jobs = [dict(j) for j in _load(key)["pending"]]
    if not jobs:
        return False, False

    outcomes = {}
    for job in jobs:
        jid = _job_id(job)
        if time.time() - job["started"] > GIVE_UP_MINUTES * 60:
            outcomes[jid] = ("drop", "A picture took longer than %d minutes and was dropped." % GIVE_UP_MINUTES)
            continue
        try:
            client = api.Client(job["route"], _env_key(device_config, api.ROUTES[job["route"]]["env"]),
                                timeout=CHECK_TIMEOUT)
            status, data = client.check(job)
            if status == "done":
                content = (client.download(data[0], tries=1, timeout=FIRST_WAIT_DOWNLOAD_TIMEOUT) if quick
                           else client.download(data[0]))
                with Image.open(io.BytesIO(content)) as probe:
                    probe.verify()  # a truncated or HTML answer fails here, and the same job is tried again
                outcomes[jid] = ("done", content)
            else:
                outcomes[jid] = (status, data)
        except api.ClipCloudError as e:
            outcomes[jid] = ("download_failed", str(e))
        except Exception as e:  # a picture Pillow cannot read
            outcomes[jid] = ("download_failed", f"The downloaded picture could not be read ({type(e).__name__}).")

    got = ended = False
    retry_now = False
    with _frame_lock(key):
        state = _load(key)
        still = []
        for job in state["pending"]:
            status, data = outcomes.get(_job_id(job), ("running", None))
            if status == "done":
                name = "pic_%d.webp" % int(time.time() * 1000)
                with open(os.path.join(_pic_dir(key), name), "wb") as f:
                    f.write(data)
                state["ready"].append({k: job.get(k) for k in ("prompt", "style", "sig", "note", "for_day")}
                                      | {"file": name, "made": time.time(), "seconds": int(time.time() - job["started"])})
                state.pop("last_error", None)
                state.pop("fail_streak", None)
                got = True
                logger.info("ClipCloud picture ready after %ds: %s", time.time() - job["started"], job["prompt"])
                continue
            if status == "blocked":
                state["last_error"] = "The content filter blocked a picture: " + job["prompt"]
                if _source(state) == "fixed":
                    state["blocked_sig"] = job["sig"]
                elif _source(state) == "list":
                    state["blocked_items"] = (state.get("blocked_items") or [])[-49:] + [job["prompt"]]
                retry_now = _source(state) in ("daily", "list")  # the next prompt is a different one
                ended = True
                continue
            if status in ("error", "drop"):
                state["last_error"] = data
                ended = True
                continue
            if status == "gone":
                job["gone"] = job.get("gone", 0) + 1
                if job["gone"] >= GONE_AFTER:
                    state["last_error"] = data
                    ended = True
                    continue
            elif status == "download_failed":
                job["download_failures"] = job.get("download_failures", 0) + 1
                state["last_error"] = data
                if job["download_failures"] >= DOWNLOAD_TRIES:
                    ended = True
                    continue
            elif status == "running":
                job["gone"] = 0
            still.append(job)
        state["pending"] = still
        if ended and not still:
            # after a block with a new prompt a replacement may start at once; after other failures
            # (service problems, timeouts) wait, so an outage does not use up the daily limit
            if retry_now:
                state["retry_at"] = 0
            else:
                state["retry_at"] = time.time() + _fail_wait(state)
        _save(key, state)
        if got:
            _trim_files(key, state)
    return got, ended


# ------------------------------------------------------------- background poller
def _refresh_task_and_config():
    import __main__
    return getattr(__main__, "refresh_task", None), getattr(__main__, "device_config", None)


def _show_now(key, device_config):
    """Replace our own "painting" or error screen right away. Never replaces another plugin's picture."""
    refresh_task, main_config = _refresh_task_and_config()
    device_config = device_config or main_config
    if refresh_task is None or device_config is None:
        return
    state = _load(key)
    temp = state.get("temp_hash")
    if not temp or device_config.get_refresh_info().image_hash != temp:
        return
    from refresh_task import ManualRefresh, PlaylistRefresh
    playlist, inst = _find_instance(device_config, key)
    if inst is not None:
        action = PlaylistRefresh(playlist, inst, force=True)
    elif state.get("settings"):
        action = ManualRefresh(PLUGIN_ID, dict(state["settings"]))
    else:
        return
    try:
        refresh_task.manual_update(action)
    except Exception as e:
        logger.warning("ClipCloud: could not update the screen right away: %s", e)


def _poll_frame(key, device_config):
    got, ended = _check_jobs(key, device_config)
    started = _try_start(key, device_config, from_poller=True)
    state = _load(key)
    if state.get("temp_hash") and not state.get("current"):
        # our painting or error screen is up: show the picture, or say why there is none
        if got or (ended and not started and not state["pending"]):
            _show_now(key, device_config)


def _prune_manual(key):
    """Removes an "Update Now" queue nobody used for a week. Returns True if it was removed."""
    try:
        idle = time.time() - os.path.getmtime(_state_path(key))
    except OSError:
        return False
    if idle < MANUAL_KEEP_DAYS * 86400:
        return False
    with _frame_lock(key):
        if _load(key)["pending"]:
            return False
        shutil.rmtree(os.path.join(PIC_ROOT, key), ignore_errors=True)
        try:
            os.remove(_state_path(key))
        except OSError:
            pass
    return True


def _poll_loop():
    while True:
        time.sleep(POLL_SECONDS)
        try:
            _, device_config = _refresh_task_and_config()
            for key in _all_frames():
                try:
                    if key.startswith("m") and _prune_manual(key):
                        continue
                    _poll_frame(key, device_config)
                except Exception:
                    logger.exception("ClipCloud poller error for frame %s", key)
        except Exception:
            logger.exception("ClipCloud poller error")


def _ensure_poller():
    global _poller
    if _poller is None or not _poller.is_alive():
        _poller = threading.Thread(target=_poll_loop, name="clipcloud-poller", daemon=True)
        _poller.start()


# ------------------------------------------------------------------- the plugin
def _pick_picture(key, state, size, fit, today):
    """Moves to the next ready picture (same settings first; for the daily theme, today's or later
    first) and opens it. A picture that cannot be opened is dropped. Returns an image or None."""
    sig = state.get("sig")
    daily = _source(state) == "daily"

    def rank(p):
        late = daily and (p.get("for_day") or "9999") < today
        return (p.get("sig") != sig, late, p.get("made", 0))

    while True:
        candidates = sorted(state["ready"], key=rank)
        fresh = [p for p in candidates if p.get("sig") == sig]
        pick = fresh[0] if fresh else (candidates[0] if candidates and not state.get("current") else None)
        if pick:
            state["ready"].remove(pick)
            pick["shown"] = time.time()
            state["current"] = pick
        if fresh == [] and state["ready"] and state.get("current"):
            state["ready"] = []  # pictures made for old settings
        current = state.get("current")
        if not current:
            return None
        path = os.path.join(_pic_dir(key), current["file"])
        try:
            with Image.open(path) as img:
                return _fit(img, size, fit)
        except Exception as e:
            logger.warning("ClipCloud: picture %s cannot be opened (%s), skipping it", current.get("file"), e)
            state["current"] = None
            try:
                os.remove(path)
            except OSError:
                pass
            if not state["ready"]:
                return None


class ClipCloudImage(BasePlugin):
    def __init__(self, config, **dependencies):
        super().__init__(config, **dependencies)
        _ensure_poller()  # picks up jobs that were running before a restart

    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["api_key"] = {"required": True, "service": "ClipCloud", "expected_key": "CLIPCLOUD_API_KEY"}
        params["clipcloud_styles"] = STYLES
        params["clipcloud_routes"] = [(k, v["label"], v["env"], v.get("soon", False)) for k, v in api.ROUTES.items()]
        params["clipcloud_default_limit"] = DEFAULT_DAILY_LIMIT
        params["clipcloud_default_negative"] = DEFAULT_NEGATIVE
        return params

    def generate_image(self, settings, device_config):
        if not features.check("webp"):
            raise RuntimeError("Pillow on this Pi has no WebP support, so ClipCloud pictures cannot be opened. "
                               "Install libwebp and reinstall Pillow.")
        route = settings.get("route", "direct")
        if route not in api.ROUTES:
            raise RuntimeError(f"Unknown payment route: {route}")
        _ensure_poller()
        key = _queue_key(settings, device_config)
        settings["frameKey"] = key  # kept in the playlist instance, so edits keep the same picture queue
        size = _screen_size(device_config)
        now = _now(device_config)
        fit = settings.get("fit", "fill")

        with _frame_lock(key):
            state = _load(key)
            state["settings"] = dict(settings)
            state["sig"] = _signature(settings)
            state["auto_ok"] = True
            picture = _pick_picture(key, state, size, fit, now.date().isoformat())
            first_time = picture is None and not state.get("temp_hash")
            if picture is not None:
                state.pop("temp_hash", None)
            _save(key, state)

        if picture is not None:
            _start_in_background(key, device_config)  # the next picture, after this one is on screen
            return picture

        # No picture yet. Start one now (this is the only time generate_image uses the network).
        _try_start(key, device_config)
        if first_time:
            give_up = time.monotonic() + FIRST_WAIT_SECONDS
            while time.monotonic() < give_up and _load(key)["pending"]:
                time.sleep(min(10, max(0.0, give_up - time.monotonic())))
                got, _ = _check_jobs(key, device_config, quick=True)
                if got:
                    break

        with _frame_lock(key):
            state = _load(key)
            picture = _pick_picture(key, state, size, fit, now.date().isoformat())
            if picture is not None:
                state.pop("temp_hash", None)
                _save(key, state)
                _start_in_background(key, device_config)
                return picture
            if state["pending"]:
                screen = _text_screen(size, "Painting a new picture",
                                      ["Ready in 1 to 15 minutes.", "The screen updates on its own."])
            elif state.get("temp_hash") or _is_blocked(state):
                reason = state.get("last_error") or "ClipCloud could not make a picture."
                if _is_blocked(state):
                    reason = "The content filter blocked this prompt. Change it in the plugin settings."
                screen = _text_screen(size, "No picture yet", [reason, "The plugin tries again on its own."])
            else:
                _save(key, state)
                raise RuntimeError(state.get("last_error") or "ClipCloud could not start a picture.")
            state["temp_hash"] = compute_image_hash(screen)
            _save(key, state)
            return screen

    def cleanup(self, settings):
        key = _frame_key(settings)
        with _frame_lock(key):
            shutil.rmtree(os.path.join(PIC_ROOT, key), ignore_errors=True)
            try:
                os.remove(_state_path(key))
            except OSError:
                pass


# ------------------------------------------------------- status for the settings page
def _cached(cache_key, compute):
    hit = _status_cache.get(cache_key)
    if hit and time.time() - hit[0] < STATUS_CACHE_SECONDS:
        return hit[1]
    try:
        value = compute()
    except Exception as e:
        value = {"error": str(e)}
    _status_cache[cache_key] = (time.time(), value)
    return value


def clipcloud_status():
    from flask import current_app
    device_config = current_app.config["DEVICE_CONFIG"]
    settings = parse_form(request.form)
    key = _queue_key(settings, device_config)
    route = settings.get("route", "direct")
    if route not in api.ROUTES:
        route = "direct"
    now = _now(device_config)
    state = _load(key)  # read only, no lock: the file is replaced atomically
    env = api.ROUTES[route]["env"]
    api_key = _env_key(device_config, env)
    sig = _signature(settings)
    out = {
        "frame": key,
        "key_set": bool(api_key),
        "key_name": env,
        "used_today": _usage(now.date().isoformat())["counts"].get(_key_id(route, api_key), 0) if api_key else 0,
        "daily_limit": _daily_limit(settings),
        "pending": [{"minutes": int((time.time() - j["started"]) // 60), "prompt": j["prompt"]}
                    for j in state["pending"]],
        "ready": len(state["ready"]),
        "current": None,
        "last_error": state.get("last_error"),
        "blocked": settings.get("promptSource") == "fixed" and state.get("blocked_sig") == sig,
        "auto_style": _auto_style(_screen_size(device_config)),
    }
    cur = state.get("current")
    if cur:
        out["current"] = {"prompt": cur.get("prompt"), "url": f"/plugin/clipcloud_image/picture/{key}/{cur['file']}"}
    if settings.get("promptSource", "daily") == "daily":
        day = (_next_show_time(device_config, key, now) if cur else now).date()
        nth = prompts.theme_count(state, day)
        theme = _cached(("theme", key, sig, day.isoformat(), nth),
                        lambda: {"text": prompts.daily_theme(settings, device_config, day, key, nth)[0]})
        out["next_theme"] = theme.get("text")
    if route == "direct" and api_key:
        bal = _cached(("balance", _key_id(route, api_key)),
                      lambda: api.Client("direct", api_key, timeout=8).balance() or {})
        if bal.get("error"):
            out["key_error"] = bal["error"]
        elif bal:
            out["balance"] = bal
    return jsonify(out)


def clipcloud_picture(key, name):
    if not _valid_key(key) or not name.startswith("pic_") or "/" in name or ".." in name:
        return "Not found", 404
    path = os.path.join(PIC_ROOT, key, name)
    if not os.path.isfile(path):
        return "Not found", 404
    return send_file(path, mimetype="image/webp")


# InkyPi loads plugins before it registers its blueprints, so plugins can add routes.
# If that order ever changes, the plugin still works, only the status box does not.
try:
    plugin_bp.add_url_rule("/plugin/clipcloud_image/status", "clipcloud_status", clipcloud_status, methods=["POST"])
    plugin_bp.add_url_rule("/plugin/clipcloud_image/picture/<key>/<name>", "clipcloud_picture", clipcloud_picture)
except AssertionError as e:
    logger.warning("ClipCloud: status routes not added (%s)", e)
