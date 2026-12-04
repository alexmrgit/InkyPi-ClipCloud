"""Style test for e-ink: start jobs, poll, download. Needs CLIPCLOUD_API_KEY.
Usage: python style_test.py OUT_DIR start|poll"""
import json, os, sys, time
import requests

BASE = "https://clipcloud.clipai.pro"
KEY = os.environ["CLIPCLOUD_API_KEY"]
H = {"Authorization": "Bearer " + KEY}
BWHINT = ", black and white ink illustration, bold black lines, high contrast, white background, no gray shading"
HINT = ", bold shapes, strong contrast, clean outlines, flat vivid colors, simple composition"
PROMPTS = {
    "garden": "a japanese garden with a red bridge, in winter, overcast sky",
    "village": "a mountain village, in autumn with golden leaves, rain and wet reflections",
    "lighthouse": "A lighthouse on a rocky coast at sunset, waves and seagulls",
    "fox": "A red fox sitting in a snowy birch forest",
    "cafe": "A cozy cafe street in Paris in autumn with fallen leaves",
}
STYLES = [s for s in (os.getenv("TEST_STYLES") or "HQ-1024-640-h,HQ-1024-640-h+hint,illustration,pop-art,aquarelle,anime,pixel-art,oldphoto,photorealistic-1,standard-2,baroque").split(",")]
  
out = sys.argv[1]; os.makedirs(out, exist_ok=True)
state_path = os.path.join(out, "jobs.json")
jobs = json.load(open(state_path)) if os.path.exists(state_path) else {}

if sys.argv[2] == "start":
    for pk, p in PROMPTS.items():
        for st in STYLES:
            name = f"{pk}__{st}"
            if name in jobs:
                continue
            style, prompt = st, p
            if st.endswith("+hint"):
                style, prompt = st[:-5], p + HINT
            if st.endswith("+lead"):
                style, prompt = st[:-5], "Flat color illustration: " + p + ". Bold shapes, clean outlines, strong contrast, flat vivid colors, simple composition"
            if st.endswith("+leadbw"):
                style, prompt = st[:-7], "Black and white ink drawing: " + p + ". Bold black lines, high contrast, white background, no gray shading"
            if st.endswith("+bw"):
                style, prompt = st[:-3], p + BWHINT
            r = requests.post(BASE + "/api/creation", json={"prompt": prompt, "styleName": style,
                              "negative_prompt": "text, letters, watermark, frame, border"}, headers=H, timeout=60)
            d = r.json()
            jobs[name] = {"id": d.get("creation_id"), "style": style, "prompt": prompt, "t0": time.time(), "err": None if d.get("success") else d}
            json.dump(jobs, open(state_path, "w"), indent=1)
            print(name, "started" if d.get("success") else d)
else:
    while True:
        left = 0
        for name, j in jobs.items():
            if j.get("file") or not j.get("id") or j.get("done"):
                continue
            r = requests.get(BASE + "/api/creation/" + j["id"], headers=H, timeout=60)
            if r.status_code != 200:
                left += 1; continue
            d = r.json()
            if d.get("results"):
                img = requests.get(d["results"][0], timeout=120).content
                f = os.path.join(out, name + ".webp"); open(f, "wb").write(img)
                j.update(file=f, secs=round(time.time() - j["t0"]), cost=d.get("cost"))
                print(name, "ready", j["secs"], "s cost", d.get("cost"))
            elif d.get("success") is False:
                j.update(done=True, censored=d.get("censored"), msg=d.get("message")); print(name, "failed", d)
            else:
                left += 1
        json.dump(jobs, open(state_path, "w"), indent=1)
        if not left:
            break
        time.sleep(30)
