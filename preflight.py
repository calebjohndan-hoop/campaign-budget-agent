"""Preflight: prove the configured models accept our inputs before any 500-row run.

Checks, in order, and exits non-zero on the first hard failure:
  1. Required env vars are set (values are never printed).
  2. MODEL_NAME and VISION_MODEL are listed by the provider.
  3. MODEL_NAME answers a tiny strict-JSON prompt.
  4. VISION_MODEL accepts one real image from dataset/media and describes it.
  5. VISION_MODEL image limit: sends 1..PROBE_MAX images and reports the largest count accepted.

Run:  python preflight.py
"""
import base64
import io
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import ROOT  # noqa: E402
MEDIA = ROOT / "dataset" / "media"
PROBE_MAX = 6
REQUIRED = ["MODEL_PROVIDER", "MODEL_NAME", "VISION_MODEL", "GROQ_API_KEY"]


def fail(msg):
    print(f"PREFLIGHT FAIL: {msg}")
    sys.exit(1)


def image_data_url(path, max_side=512):
    # Downscale so the probe is cheap; the real pipeline picks its own size.
    im = Image.open(path).convert("RGB")
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def vision_call(client, model, paths):
    content = [{"type": "text", "text": (
        f"You see {len(paths)} image(s). Return JSON: "
        '{"count": <int>, "descriptions": [<one short sentence per image>]}')}]
    content += [{"type": "image_url", "image_url": {"url": image_data_url(p)}} for p in paths]
    return client.chat.completions.create(
        model=model, temperature=0, max_completion_tokens=400,
        response_format={"type": "json_object"},
        messages=[{"role": "user", "content": content}])


def main():
    load_dotenv(ROOT / ".env")
    missing = [k for k in REQUIRED if not os.getenv(k)]
    if missing:
        fail(f"missing env vars: {', '.join(missing)}")
    provider, text_model, vision_model = (os.getenv(k) for k in REQUIRED[:3])
    if provider != "groq":
        fail(f"MODEL_PROVIDER={provider!r}: preflight only supports 'groq'")
    print(f"provider={provider} text_model={text_model} vision_model={vision_model}")

    from groq import Groq, APIStatusError
    client = Groq()  # reads GROQ_API_KEY from the environment

    try:
        listed = {m.id for m in client.models.list().data}
    except APIStatusError as e:
        fail(f"models.list failed: HTTP {e.status_code} {e.message}")
    for name in (text_model, vision_model):
        print(f"[2] {name}: {'listed' if name in listed else 'NOT LISTED'}")
    if vision_model not in listed:
        vis = sorted(m for m in listed if any(t in m for t in ("vision", "scout", "maverick", "qwen", "llama-4")))
        fail(f"VISION_MODEL {vision_model!r} is not offered by Groq. Candidates listed: {vis}")
    if text_model not in listed:
        fail(f"MODEL_NAME {text_model!r} is not offered by Groq")

    try:
        r = client.chat.completions.create(
            model=text_model, temperature=0, max_completion_tokens=200,
            response_format={"type": "json_object"},
            messages=[{"role": "user", "content": 'Return JSON {"ok": true}.'}])
        json.loads(r.choices[0].message.content)
        print(f"[3] text JSON ok; tokens in/out {r.usage.prompt_tokens}/{r.usage.completion_tokens}")
    except Exception as e:  # report and stop: nothing downstream works without it
        fail(f"text call failed: {type(e).__name__}: {e}")

    images = sorted(MEDIA.rglob("*.jpg"))[:PROBE_MAX]
    if not images:
        fail(f"no .jpg found under {MEDIA}")
    try:
        r = vision_call(client, vision_model, images[:1])
        out = json.loads(r.choices[0].message.content)
        print(f"[4] vision ok on {images[0].relative_to(ROOT)}: {out.get('descriptions')}")
        print(f"    tokens in/out {r.usage.prompt_tokens}/{r.usage.completion_tokens}")
    except Exception as e:
        fail(f"vision call with one image failed: {type(e).__name__}: {e}")

    accepted = 1
    for n in range(2, PROBE_MAX + 1):
        try:
            r = vision_call(client, vision_model, images[:n])
            json.loads(r.choices[0].message.content)
            accepted = n
            print(f"[5] {n} images: accepted")
        except APIStatusError as e:
            print(f"[5] {n} images: rejected HTTP {e.status_code} {e.message[:200]}")
            break
        except Exception as e:
            print(f"[5] {n} images: call ok but output unusable ({type(e).__name__}); counting as rejected")
            break
        time.sleep(1)
    print(f"PREFLIGHT OK: max images per request accepted = {accepted}"
          + (f" (probe ceiling {PROBE_MAX})" if accepted == PROBE_MAX else ""))


if __name__ == "__main__":
    main()
