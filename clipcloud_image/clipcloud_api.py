"""ClipCloud client with three payment routes: direct key, api.market and Apify.

Rules from the ClipCloud guide that this file follows:
- one POST starts a job; a failed or unclear POST is never sent again automatically;
- the job is checked with GET until it has results or is blocked by the content filter;
- image links are temporary, so the image is downloaded as soon as the job is done.
"""
import logging
import os
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

# Optional ClipCloud soft_id (developer program). Empty: nothing is sent.
SOFT_ID = None

DIRECT_BASE = os.getenv("CLIPCLOUD_BASE_URL") or "https://clipcloud.clipai.pro"
APIMARKET_BASE = "https://prod.api.market/api/v1/cliplabs/clipcloud"
APIFY_BASE = "https://api.apify.com/v2"
APIFY_ACTOR = "cliplabs~clipcloud-image-generator"

ROUTES = {
    "direct": {"label": "ClipCloud key", "env": "CLIPCLOUD_API_KEY"},
    "apimarket": {"label": "api.market", "env": "API_MARKET_KEY"},
    "apify": {"label": "Apify", "env": "APIFY_TOKEN"},
}

TEMPORARY = (429, 502, 503, 504)


class ClipCloudError(Exception):
    """A clear message for the user."""


class StartUncertain(ClipCloudError):
    """The POST failed in a way where the job may still have started."""


def _never_sent(exc):
    """True when the request surely did not reach the server: DNS failure, refused or timed out connection."""
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if isinstance(exc, requests.exceptions.ConnectionError):
        reason = getattr(exc.args[0], "reason", None) if exc.args else None
        try:
            from urllib3.exceptions import NameResolutionError, NewConnectionError
        except ImportError:  # older urllib3
            from urllib3.exceptions import NewConnectionError
            NameResolutionError = NewConnectionError
        return isinstance(reason, (NewConnectionError, NameResolutionError))
    return False


def _json(res):
    try:
        return res.json()
    except ValueError:
        return {}


def _message(data, fallback):
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return err.get("message") or fallback
        return data.get("message") or err or fallback
    return fallback


class Client:
    def __init__(self, route, key, timeout=60):
        if route not in ROUTES:
            raise ClipCloudError(f"Unknown payment route: {route}")
        if not key:
            raise ClipCloudError(f"Set {ROUTES[route]['env']} on the API Keys page of InkyPi.")
        self.route = route
        self.key = key.strip()
        self.timeout = timeout

    # ------------------------------------------------------------------ helpers
    def _headers(self):
        if self.route == "direct":
            return {"Authorization": "Bearer " + self.key}
        if self.route == "apimarket":
            return {"x-api-market-key": self.key}
        return {"Authorization": "Bearer " + self.key}

    def _base(self):
        return DIRECT_BASE if self.route == "direct" else APIMARKET_BASE

    def route_host(self):
        return {"direct": "ClipCloud", "apimarket": "api.market", "apify": "Apify"}[self.route]

    # -------------------------------------------------------------------- start
    def start(self, prompt, style, negative_prompt=""):
        """Starts one image. Returns a job dict to store before waiting."""
        try:
            if self.route == "apify":
                body = {"prompt": prompt, "styleName": style, "count": 1}
                if negative_prompt:
                    body["negativePrompt"] = negative_prompt
                res = requests.post(f"{APIFY_BASE}/acts/{APIFY_ACTOR}/runs", json=body,
                                    headers=self._headers(), timeout=self.timeout)
            else:
                body = {"prompt": prompt, "styleName": style, "count": 1}
                if negative_prompt:
                    body["negative_prompt"] = negative_prompt
                if self.route == "direct" and SOFT_ID:
                    body["soft_id"] = SOFT_ID
                res = requests.post(self._base() + "/api/creation", json=body,
                                    headers=self._headers(), timeout=self.timeout)
        except requests.RequestException as e:
            if _never_sent(e):
                raise ClipCloudError(f"No connection to {self.route_host()} ({type(e).__name__}). Will try again.")
            raise StartUncertain(f"Network error while starting the image ({type(e).__name__}). "
                                 "It may still have started, so it is not sent again.")
        data = _json(res)
        if res.status_code >= 500:
            raise StartUncertain(f"ClipCloud answered {res.status_code} while starting the image. "
                                 "It may still have started, so it is not sent again.")
        if self.route == "apify":
            run = data.get("data") or {}
            if not res.ok or not run.get("id"):
                raise ClipCloudError(f"Apify {res.status_code}: {_message(data, 'no run id in the answer')}")
            return {"route": "apify", "run_id": run["id"], "dataset_id": run.get("defaultDatasetId")}
        if not res.ok or not data.get("success") or not data.get("creation_id"):
            raise ClipCloudError(f"ClipCloud {res.status_code}: {_message(data, 'no creation_id in the answer')}")
        return {"route": self.route, "creation_id": data["creation_id"]}

    # -------------------------------------------------------------------- check
    def check(self, job):
        """One status check, no long waits.
        Returns ("running", None), ("done", [urls]), ("blocked", message), ("gone", message) or ("error", message).
        A temporary problem is reported as running, so the same job is checked again later.
        "gone" (404 or 500 for the job) can be a passing server problem: the caller drops the job
        only after a few of them in a row."""
        try:
            if job.get("route") == "apify":
                return self._check_apify(job)
            url = self._base() + "/api/creation/" + quote(job["creation_id"], safe="")
            res = requests.get(url, headers=self._headers(), timeout=self.timeout)
        except requests.RequestException as e:
            logger.info("ClipCloud check: network error %s, will check again", type(e).__name__)
            return "running", None
        if res.status_code in TEMPORARY:
            return "running", None
        data = _json(res)
        if res.ok and data.get("success") is False and (data.get("censored") or 0) > 0:
            return "blocked", data.get("message") or "The content filter blocked this picture."
        if res.status_code in (404, 500):
            return "gone", f"{self.route_host()} {res.status_code}: {_message(data, 'unknown job')}"
        if not res.ok or not data.get("success"):
            return "error", f"{self.route_host()} {res.status_code}: {_message(data, 'unexpected answer')}"
        results = data.get("results")
        if isinstance(results, list):
            if results:
                return "done", results
            return "blocked", "The content filter blocked this picture."
        return "running", None

    def _check_apify(self, job):
        res = requests.get(f"{APIFY_BASE}/actor-runs/{quote(job['run_id'], safe='')}",
                           headers=self._headers(), timeout=self.timeout)
        if res.status_code in TEMPORARY:
            return "running", None
        data = _json(res)
        run = data.get("data") or {}
        if res.status_code in (404, 500):
            return "gone", f"Apify {res.status_code}: {_message(data, 'unknown run')}"
        if not res.ok:
            return "error", f"Apify {res.status_code}: {_message(data, 'unexpected answer')}"
        status = run.get("status")
        if status in ("READY", "RUNNING", "TIMING-OUT", "ABORTING"):
            return "running", None
        dataset_id = job.get("dataset_id") or run.get("defaultDatasetId")
        if status != "SUCCEEDED":
            # the actor writes the reason into the dataset ("The image service is busy...")
            reason = None
            try:
                items = _json(requests.get(f"{APIFY_BASE}/datasets/{dataset_id}/items", params={"clean": "true"},
                                           headers=self._headers(), timeout=self.timeout))
                reason = next(((i.get("error") or {}).get("message") for i in items
                               if isinstance(i, dict) and (i.get("error") or {}).get("message")), None)
            except (requests.RequestException, TypeError):
                pass
            return "error", reason or f"The Apify run ended with status {status}."
        res = requests.get(f"{APIFY_BASE}/datasets/{dataset_id}/items", params={"clean": "true"},
                           headers=self._headers(), timeout=self.timeout)
        if res.status_code in TEMPORARY:
            return "running", None
        items = _json(res)
        if not res.ok or not isinstance(items, list):
            return "error", f"Apify {res.status_code}: could not read the results."
        urls = []
        problem = None
        for item in items:
            if item.get("status") == "succeeded" and (item.get("image") or {}).get("url"):
                urls.append(item["image"]["url"])
            elif item.get("status") == "failed":
                err = item.get("error") or {}
                problem = err.get("message") or err.get("code") or err.get("type") or "The picture failed."
                if err.get("code") == "censored" or "censor" in str(err).lower():
                    return "blocked", "The content filter blocked this picture."
        if urls:
            return "done", urls
        return "error", problem or "The Apify run returned no picture."

    # ----------------------------------------------------------------- download
    def download(self, url, tries=3, timeout=120):
        headers = {}
        if self.route == "apify" and url.startswith("https://api.apify.com/"):
            headers = self._headers()
        last = None
        for _ in range(tries):  # GET is safe to repeat
            try:
                res = requests.get(url, headers=headers, timeout=timeout)
            except requests.RequestException as e:
                last = type(e).__name__
                continue
            if res.ok:
                return res.content
            last = res.status_code
            if res.status_code == 404:
                break
        raise ClipCloudError(f"Could not download the picture ({last}).")

    # ------------------------------------------------------------------ balance
    def balance(self):
        """Direct key only: {"balance": credits, "free_balance": free images left today}."""
        if self.route != "direct":
            return None
        try:
            res = requests.get(DIRECT_BASE + "/api/users/mybalance", headers=self._headers(), timeout=self.timeout)
        except requests.RequestException:
            return None
        data = _json(res)
        if res.ok and data.get("success"):
            return {"balance": data.get("balance"), "free_balance": data.get("free_balance")}
        if res.status_code == 401:
            raise ClipCloudError("ClipCloud does not accept this key (401). Check CLIPCLOUD_API_KEY.")
        return None
