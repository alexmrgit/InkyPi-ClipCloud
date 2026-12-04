"""Offline tests for the picture queue. Run from this repo with an InkyPi checkout:
    INKYPI_SRC=/path/to/InkyPi/src python -m pytest tests
The plugin is imported from this repo, not from a copy installed in the checkout."""
import io
import json
import os
import sys
import tempfile
import types
from datetime import date

import pytest
from PIL import Image

SRC = os.environ.get("INKYPI_SRC", os.path.join(os.path.dirname(__file__), "..", "_work", "InkyPi", "src"))
sys.path.insert(0, os.path.abspath(SRC))
os.environ.setdefault("CLIPCLOUD_FIRST_WAIT", "0")

import plugins  # noqa: E402

_overlay = tempfile.mkdtemp()
os.symlink(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "clipcloud_image")),
           os.path.join(_overlay, "clipcloud_image"))
plugins.__path__.insert(0, _overlay)

from plugins.clipcloud_image import clipcloud_api as api  # noqa: E402
from plugins.clipcloud_image import clipcloud_image as plugin  # noqa: E402
from plugins.clipcloud_image import prompts  # noqa: E402

RealClient = api.Client


def webp_bytes(color=(40, 120, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (1024, 640), color).save(buf, "WEBP")
    return buf.getvalue()


class FakeClient:
    """Stands in for api.Client. Jobs finish when the test says so."""
    started = []
    status = {}          # job id -> (status, data)
    start_error = None
    content = None

    def __init__(self, route, key, timeout=60):
        if not key:
            raise api.ClipCloudError("no key")
        self.route, self.key = route, key

    def start(self, prompt, style, negative_prompt=""):
        if FakeClient.start_error:
            raise FakeClient.start_error
        cid = "job%d" % len(FakeClient.started)
        FakeClient.started.append({"id": cid, "prompt": prompt, "style": style})
        return {"route": self.route, "creation_id": cid}

    def check(self, job):
        return FakeClient.status.get(job["creation_id"], ("running", None))

    def download(self, url, tries=3, timeout=120):
        return FakeClient.content if FakeClient.content is not None else webp_bytes()

    def balance(self):
        return {"balance": 0, "free_balance": 25}


class FakeConfig:
    def __init__(self, env=None, resolution=(800, 480), orientation="horizontal"):
        self.env = {"CLIPCLOUD_API_KEY": "clip-test"} if env is None else env
        self.cfg = {"resolution": resolution, "orientation": orientation, "timezone": "UTC"}

    def load_env_key(self, k):
        return self.env.get(k)

    def get_config(self, k=None, default=None):
        return self.cfg.get(k, default)

    def get_resolution(self):
        return tuple(self.cfg["resolution"])

    def get_playlist_manager(self):
        return types.SimpleNamespace(playlists=[])


INSTANCES = set()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setattr(plugin, "PIC_ROOT", str(tmp_path / "pics"))
    monkeypatch.setattr(api, "Client", FakeClient)
    monkeypatch.setattr(plugin, "_ensure_poller", lambda: None)
    background = []
    monkeypatch.setattr(plugin, "_start_in_background", lambda key, cfg: background.append(key))
    monkeypatch.setattr(prompts, "get_forecast", lambda *a: {"code": 61, "tmax": 9})
    # frames used by the tests are playlist instances unless a test says otherwise
    INSTANCES.clear()
    INSTANCES.update({"frame1", "a1", "b2", "k0", "k1", "k2", "k9"})
    monkeypatch.setattr(plugin, "_find_instance", lambda cfg, key: (
        (types.SimpleNamespace(name="Default"), types.SimpleNamespace(refresh={})) if key in INSTANCES else (None, None)))
    FakeClient.started, FakeClient.status, FakeClient.start_error, FakeClient.content = [], {}, None, None
    yield background


def make():
    return plugin.ClipCloudImage({"id": "clipcloud_image"})


def settings(**kw):
    s = {"promptSource": "fixed", "prompt": "A fox in a forest", "style": "auto", "route": "direct",
         "einkHint": "true", "screenColors": "color", "fit": "fill", "frameKey": "frame1"}
    s.update(kw)
    return s


def finish(job_id, status="done", data=None):
    FakeClient.status[job_id] = (status, data if data is not None else ["https://example/" + job_id])


def state(key="frame1"):
    return plugin._load(key)


# ---------------------------------------------------------------- first picture
def test_first_run_shows_painting_screen_and_starts_one_job():
    img = make().generate_image(settings(), FakeConfig())
    assert img.size == (800, 480)
    assert len(FakeClient.started) == 1
    job = FakeClient.started[0]
    assert job["style"] == "HQ-1024-640-h"
    assert job["prompt"].startswith("Flat color illustration: A fox in a forest. Bold shapes")
    assert job["prompt"].endswith("wide landscape composition")
    assert state()["temp_hash"]


def test_creation_id_is_on_disk_during_the_first_wait(monkeypatch):
    seen, clock = [], [0.0]

    def fake_sleep(sec):
        clock[0] += sec
        seen.append(json.load(open(plugin._state_path("frame1")))["pending"][0]["creation_id"])
    monkeypatch.setattr(plugin, "FIRST_WAIT_SECONDS", 20)
    monkeypatch.setattr(plugin.time, "sleep", fake_sleep)
    monkeypatch.setattr(plugin.time, "monotonic", lambda: clock[0])
    make().generate_image(settings(), FakeConfig())
    assert seen and seen[0] == "job0"


def test_first_picture_ready_within_the_wait_is_shown(monkeypatch, isolated):
    monkeypatch.setattr(plugin, "FIRST_WAIT_SECONDS", 20)
    monkeypatch.setattr(plugin.time, "sleep", lambda s: finish("job0"))
    img = make().generate_image(settings(), FakeConfig())
    assert img.getpixel((10, 10)) != (255, 255, 255)
    assert isolated == ["frame1"]  # the next picture starts after this one is on screen


# ---------------------------------------------------------------- the queue
def test_ready_picture_is_shown_and_the_next_one_started(isolated):
    p, s, cfg = make(), settings(), FakeConfig()
    p.generate_image(s, cfg)                       # painting screen, job0 running
    finish("job0")
    assert plugin._check_jobs("frame1", cfg) == (True, False)
    img = p.generate_image(s, cfg)                 # job0 is shown at once
    assert img.getpixel((10, 10)) != (255, 255, 255)
    assert isolated == ["frame1"]
    assert plugin._try_start("frame1", cfg) is True
    assert len(FakeClient.started) == 2
    p.generate_image(s, cfg)                       # job1 still running: same picture, no new job
    assert plugin._try_start("frame1", cfg) is False
    assert len(FakeClient.started) == 2


def test_never_more_than_one_job_in_the_making_per_frame():
    p, s, cfg = make(), settings(), FakeConfig()
    for _ in range(5):
        p.generate_image(s, cfg)
        plugin._try_start("frame1", cfg, from_poller=True)
    assert len(FakeClient.started) == 1


def test_instances_have_their_own_queues():
    cfg = FakeConfig()
    make().generate_image(settings(frameKey="a1"), cfg)
    make().generate_image(settings(frameKey="b2"), cfg)
    assert len(FakeClient.started) == 2
    make().cleanup(settings(frameKey="a1"))
    assert not os.path.exists(plugin._state_path("a1")) and os.path.exists(plugin._state_path("b2"))


def test_daily_limit_stops_new_jobs():
    cfg = FakeConfig()
    for i in range(3):
        make().generate_image(settings(frameKey=f"k{i}", dailyLimit="3"), cfg)
    with pytest.raises(RuntimeError, match="Daily limit"):
        make().generate_image(settings(frameKey="k9", dailyLimit="3"), cfg)
    assert len(FakeClient.started) == 3


def test_missing_key_and_unknown_route_are_clear_errors():
    with pytest.raises(RuntimeError, match="API_MARKET_KEY"):
        make().generate_image(settings(route="apimarket"), FakeConfig())
    with pytest.raises(RuntimeError, match="Unknown payment route"):
        make().generate_image(settings(route="rapidapi"), FakeConfig())


# ---------------------------------------------------------------- failures
def test_unclear_start_is_not_sent_again_by_the_poller():
    p, s, cfg = make(), settings(), FakeConfig()
    FakeClient.start_error = api.StartUncertain("read timeout")
    with pytest.raises(RuntimeError):
        p.generate_image(s, cfg)
    FakeClient.start_error = None
    assert plugin._try_start("frame1", cfg, from_poller=True) is False
    with pytest.raises(RuntimeError):
        p.generate_image(s, cfg)                   # still blocked for an hour
    assert FakeClient.started == []


def test_start_that_never_left_is_retried_by_the_poller(monkeypatch):
    p, s, cfg = make(), settings(), FakeConfig()
    FakeClient.start_error = api.ClipCloudError("No connection")
    with pytest.raises(RuntimeError, match="No connection"):
        p.generate_image(s, cfg)
    FakeClient.start_error = None
    assert plugin._try_start("frame1", cfg, from_poller=True) is False   # waits 10 minutes
    st = state()
    st["retry_at"] = 0
    plugin._save("frame1", st)
    assert plugin._try_start("frame1", cfg, from_poller=True) is True


def test_never_sent_errors_are_not_uncertain(monkeypatch):
    import requests
    from urllib3.exceptions import NewConnectionError

    def refused(*a, **kw):
        raise requests.ConnectionError(types.SimpleNamespace(reason=NewConnectionError(None, "refused")))
    monkeypatch.setattr(requests, "post", refused)
    with pytest.raises(api.ClipCloudError) as e:
        RealClient("direct", "clip-x").start("a fox", "HD-HQ")
    assert not isinstance(e.value, api.StartUncertain)

    def read_timeout(*a, **kw):
        raise requests.ReadTimeout("slow")
    monkeypatch.setattr(requests, "post", read_timeout)
    with pytest.raises(api.StartUncertain):
        RealClient("direct", "clip-x").start("a fox", "HD-HQ")


def test_blocked_fixed_prompt_is_not_sent_again_until_it_changes():
    p, cfg = make(), FakeConfig()
    p.generate_image(settings(), cfg)
    finish("job0", "blocked", "blocked by the filter")
    plugin._check_jobs("frame1", cfg)
    assert plugin._try_start("frame1", cfg, from_poller=True) is False
    screen = p.generate_image(settings(), cfg)
    assert screen.size == (800, 480) and len(FakeClient.started) == 1
    p.generate_image(settings(prompt="A fox in a meadow"), cfg)   # a new prompt starts again
    assert len(FakeClient.started) == 2


def test_blocked_list_item_is_skipped():
    st = {"blocked_items": ["B"]}
    for _ in range(20):
        item, _ = prompts.pick_from_list(["A", "B", "C"], "random", st, set(st["blocked_items"]))
        assert item != "B"
    item, changes = prompts.pick_from_list(["A", "B", "C"], "order", {"list_index": 1}, {"B"})
    assert item == "C" and changes == {"list_index": 3}


def test_first_job_failing_starts_a_replacement_for_the_daily_theme():
    p, cfg = make(), FakeConfig()
    s = settings(promptSource="daily", latitude="52", longitude="4")
    p.generate_image(s, cfg)
    finish("job0", "blocked", "blocked")
    plugin._poll_frame("frame1", cfg)
    assert len(FakeClient.started) == 2
    assert FakeClient.started[0]["prompt"] != FakeClient.started[1]["prompt"]


def test_unknown_job_is_dropped_only_after_three_answers():
    p, cfg = make(), FakeConfig()
    p.generate_image(settings(), cfg)
    finish("job0", "gone", "ClipCloud 500")
    plugin._check_jobs("frame1", cfg)
    plugin._check_jobs("frame1", cfg)
    assert state()["pending"]
    plugin._check_jobs("frame1", cfg)
    assert not state()["pending"]


def test_bad_download_is_tried_again_and_not_shown():
    p, cfg = make(), FakeConfig()
    p.generate_image(settings(), cfg)
    finish("job0")
    FakeClient.content = b"<html>oops</html>"
    plugin._check_jobs("frame1", cfg)
    assert state()["pending"] and not state()["ready"]
    FakeClient.content = None
    plugin._check_jobs("frame1", cfg)
    assert state()["ready"]


def test_unreadable_current_picture_is_skipped():
    p, s, cfg = make(), settings(), FakeConfig()
    p.generate_image(s, cfg)
    finish("job0")
    plugin._check_jobs("frame1", cfg)
    p.generate_image(s, cfg)
    cur = state()["current"]["file"]
    open(os.path.join(plugin.PIC_ROOT, "frame1", cur), "wb").write(b"broken")
    plugin._try_start("frame1", cfg)
    finish("job1")
    plugin._check_jobs("frame1", cfg)
    img = p.generate_image(s, cfg)                # moves on to job1, no crash
    assert img.getpixel((10, 10)) != (255, 255, 255)
    open(os.path.join(plugin.PIC_ROOT, "frame1", state()["current"]["file"]), "wb").write(b"broken")
    img = p.generate_image(s, cfg)                # nothing else ready: a new picture starts, no crash
    assert img.size == (800, 480)


# ---------------------------------------------------------------- prompts and sizes
def test_black_and_white_and_tall_screens():
    make().generate_image(settings(screenColors="bw"), FakeConfig(orientation="vertical"))
    job = FakeClient.started[0]
    assert job["style"] == "HQ-640-1024-v"
    assert job["prompt"].startswith("Black and white ink drawing:")
    assert job["prompt"].endswith("tall portrait composition")


def test_large_panels_get_a_large_size():
    assert plugin._auto_style((800, 480)) == "HQ-1024-640-h"
    assert plugin._auto_style((1600, 1200)) == "FullHD-HQ-h"


def test_art_styles_keep_their_own_look():
    make().generate_image(settings(style="pop-art"), FakeConfig())
    assert FakeClient.started[0]["prompt"].startswith("A fox in a forest")


def test_daily_theme_uses_season_weather_and_rotates_after_a_start():
    cfg = FakeConfig()
    s = {"promptSource": "daily", "latitude": "52.3", "longitude": "4.9"}
    st = {}
    p1, _, changes = prompts.build_prompt(s, cfg, st, date(2026, 12, 25), "k")
    p_same, _, _ = prompts.build_prompt(s, cfg, st, date(2026, 12, 25), "k")
    assert p1 == p_same                            # nothing moves until the start succeeded
    st.update(changes)
    p2, _, _ = prompts.build_prompt(s, cfg, st, date(2026, 12, 25), "k")
    assert "in winter" in p1 and "rain" in p1 and "Christmas" in p1 and p1[0].isupper()
    assert p1.split(",")[0] != p2.split(",")[0]
    south, _ = prompts.daily_theme(dict(s, latitude="-33.9", longitude="151.2"), cfg, date(2026, 12, 25), "k")
    assert "summer" in south


# ---------------------------------------------------------------- API client
def test_apify_results_are_read_from_the_dataset(monkeypatch):
    import requests

    def fake_get(url, **kw):
        if "/actor-runs/" in url:
            return types.SimpleNamespace(status_code=200, ok=True, json=lambda: {"data": {"status": "SUCCEEDED"}})
        return types.SimpleNamespace(status_code=200, ok=True, json=lambda: [
            {"status": "succeeded", "image": {"url": "https://api.apify.com/v2/key-value-stores/x/records/img"}}])
    monkeypatch.setattr(requests, "get", fake_get)
    status, urls = RealClient("apify", "token").check({"route": "apify", "run_id": "r1", "dataset_id": "d1"})
    assert status == "done" and urls[0].startswith("https://api.apify.com/")


def test_apify_censored_item_is_blocked(monkeypatch):
    import requests

    def fake_get(url, **kw):
        if "/actor-runs/" in url:
            return types.SimpleNamespace(status_code=200, ok=True, json=lambda: {"data": {"status": "SUCCEEDED"}})
        return types.SimpleNamespace(status_code=200, ok=True, json=lambda: [
            {"status": "failed", "error": {"code": "censored", "message": "All images were censored"}}])
    monkeypatch.setattr(requests, "get", fake_get)
    status, _ = RealClient("apify", "token").check({"route": "apify", "run_id": "r1", "dataset_id": "d1"})
    assert status == "blocked"


def test_apimarket_and_direct_answers(monkeypatch):
    import requests
    answers = {
        "a": (200, {"success": True, "status": "in_progress"}),
        "b": (200, {"success": True, "results": ["https://x/1.webp"]}),
        "c": (200, {"success": False, "censored": 1, "message": "censored"}),
        "d": (500, {"message": "unknown"}),
        "e": (503, {}),
    }

    def fake_get(url, **kw):
        code, body = answers[url.rsplit("/", 1)[1]]
        return types.SimpleNamespace(status_code=code, ok=code < 400, json=lambda: body)
    monkeypatch.setattr(requests, "get", fake_get)
    for route in ("direct", "apimarket"):
        c = RealClient(route, "k")
        assert c.check({"creation_id": "a"})[0] == "running"
        assert c.check({"creation_id": "b"}) == ("done", ["https://x/1.webp"])
        assert c.check({"creation_id": "c"})[0] == "blocked"
        assert c.check({"creation_id": "d"})[0] == "gone"
        assert c.check({"creation_id": "e"})[0] == "running"


# ---------------------------------------------------------------- review round 2
def test_update_now_without_a_playlist_keeps_one_queue_across_page_loads():
    p, cfg = make(), FakeConfig()
    p.generate_image(settings(frameKey="fPageLoad1"), cfg)      # not a playlist instance
    p.generate_image(settings(frameKey="fPageLoad2"), cfg)      # the page was reloaded
    assert len(FakeClient.started) == 1                          # same queue, no second picture
    manual = plugin._manual_key(settings())
    assert plugin._load(manual)["pending"]
    finish("job0")
    plugin._check_jobs(manual, cfg)
    img = p.generate_image(settings(frameKey="fPageLoad3"), cfg)
    assert img.getpixel((10, 10)) != (255, 255, 255)           # the prepared picture is used


def test_failed_jobs_are_replaced_with_a_growing_pause():
    p, cfg = make(), FakeConfig()
    p.generate_image(settings(promptSource="daily", latitude="52", longitude="4"), cfg)
    for i in range(6):                                           # six polls, every job fails
        for job in FakeClient.started:
            finish(job["id"], "error", "The generation failed")
        plugin._poll_frame("frame1", cfg)
    assert len(FakeClient.started) <= 2
    assert state()["fail_streak"] >= 1 and state()["retry_at"] > 0


def test_old_manual_queues_are_removed():
    p, cfg = make(), FakeConfig()
    p.generate_image(settings(frameKey="fx"), cfg)
    manual = plugin._manual_key(settings())
    st = plugin._load(manual)
    st["pending"] = []
    plugin._save(manual, st)
    old = __import__("time").time() - 8 * 86400
    os.utime(plugin._state_path(manual), (old, old))
    assert plugin._prune_manual(manual) is True
    assert not os.path.exists(plugin._state_path(manual))
