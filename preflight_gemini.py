"""Gemini preflight: model list, one short text call, one real image from dataset/media, then a summary.

    python preflight_gemini.py

Prints model names, routes, calls, tokens and any rate-limit information the API returned. Never prints the key
or any other configuration value. Calls bypass the response cache so they are real; they are recorded in
$ORCH_WORK_DIR/runs/preflight-gemini/usage.jsonl and counted in $ORCH_WORK_DIR/runs/provider_day.json like any run.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llm  # noqa: E402
from config import CODE_DIR, RUNS_DIR, DATASET  # noqa: E402
from tools.frames import data_url, frame  # noqa: E402


def fail(msg):
    print(f"FAIL: {msg}")
    sys.exit(1)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    run = RUNS_DIR / "preflight-gemini"
    run.mkdir(parents=True, exist_ok=True)
    ledger = run / "usage.jsonl"
    start = sum(1 for _ in ledger.open(encoding="utf-8")) if ledger.exists() else 0
    llm.set_ledger(ledger)
    try:
        gem = [e for e in llm.config()["text"] if e.provider == "gemini"]
    except llm.LLMError as e:
        fail(str(e))
    if not gem:
        fail("no gemini text endpoint configured (GEMINI_API_KEY not set?)")
    ep = gem[0]
    print(f"1. gemini model: {ep.model} (wire: generateContent over HTTPS, key sent in x-goog-api-key)")
    for w in llm.check_endpoints():
        print(f"   WARNING: {w}")
    info = llm._model_info.get(ep.id)
    if info is None:
        fail(f"{ep.model} is not in the model list returned by the API")
    print(f"   listed by the API: input limit {info.get('inputTokenLimit'):,} tokens, output limit "
          f"{info.get('outputTokenLimit'):,}, thinking {info.get('thinking')}, "
          f"generateContent {'yes' if 'generateContent' in (info.get('supportedGenerationMethods') or []) else 'NO'}")
    print("   routes: " + "; ".join(f"{k} -> {', '.join(v)}" for k, v in llm.settings().items()))

    print("2. short text call (JSON mode)")
    t0 = time.time()
    msg, usage, _ = llm.chat([{"role": "system", "content": "Reply with JSON only."},
                              {"role": "user", "content": 'Return {"ok": true, "word": "<one word for a cat>"}.'}],
                             model=ep.id, purpose="preflight:text", case_id="preflight",
                             response_format={"type": "json_object"}, max_tokens=60, use_cache=False, failover=False)
    try:
        parsed = json.loads(msg["content"])
    except json.JSONDecodeError:
        fail(f"text reply is not JSON: {msg['content'][:120]!r}")
    print(f"   reply parsed as JSON: {parsed}  ({time.time() - t0:.1f}s)")

    img = sorted((DATASET / "media").rglob("*.jpg"))[0]
    rel = img.relative_to(DATASET).as_posix()
    print(f"3. one real image: {rel} (512px JPEG, inline base64; vision prompt as in the run)")
    vision_prompt = (CODE_DIR / "prompts" / "vision.md").read_text(encoding="utf-8")
    t0 = time.time()
    msg, usage, _ = llm.chat([{"role": "system", "content": vision_prompt},
                              {"role": "user", "content": [{"type": "text", "text": "1 image(s) from one ad."},
                                                           {"type": "image_url", "image_url": {"url": data_url(frame(rel, 0))}}]}],
                             model=llm.route("vision")[0], purpose="vision", case_id="preflight",
                             response_format={"type": "json_object"}, max_tokens=900, use_cache=False, failover=False)
    try:
        frames = json.loads(msg["content"])["frames"]
        f = frames[0]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        fail(f"vision reply is not the expected JSON: {msg['content'][:160]!r}")
    print(f"   description: {f.get('description')}")
    print(f"   on-screen text: {f.get('on_screen_text')}  cta: {f.get('cta')}  ({time.time() - t0:.1f}s)")

    print("4. summary (this preflight only)")
    rows = [json.loads(x) for x in ledger.read_text(encoding="utf-8").splitlines()[start:] if x.strip()]
    print("   | provider | model | purpose | input | output (of which thinking) | provider-cached input | latency |")
    for u in rows:
        print(f"   | {u['provider']} | {u['model']} | {u['purpose']} | {u['prompt_tokens']:,} | "
              f"{u['completion_tokens']:,} ({u.get('thoughts_tokens', 0):,}) | {u.get('provider_cached_tokens', 0):,} | "
              f"{u.get('latency_s', '?')}s |")
    tin, tout = sum(u["prompt_tokens"] for u in rows), sum(u["completion_tokens"] for u in rows)
    print(f"   calls {len(rows)}, input {tin:,}, output {tout:,}, total {tin + tout:,} tokens")
    print("   requests per day: " + llm.day_summary())

    print("5. requests-per-day limit reported by the API")
    seen = llm.limits_seen().get(ep.id)
    if seen:
        for k, v in seen.items():
            print(f"   {k}: {v}")
    else:
        print("   unknown: no rate-limit headers in the responses, and no quota value (the API states the per-day quota "
              "only inside a 429 error, which this preflight did not hit)")
    print("PASS")


if __name__ == "__main__":
    main()
