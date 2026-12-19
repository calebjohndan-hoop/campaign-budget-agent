"""Probe free models: one tiny text call and one small image call each, through the same endpoints the run uses.

    python tests/probe_models.py [model ...]

Gemini-API models go through generateContent (key in x-goog-api-key), Groq models through chat/completions.
For each model it records whether text and image calls work, whether JSON output mode, a system instruction and a
thinking setting are accepted, latency, and any quota figure (Groq headers, or a Gemini 429). It stops probing a
model at its first daily-cap error. Results are merged into model_pool.json, which llm.py reads to build the
pool. No key or configuration value is printed. Each probe call counts in $ORCH_WORK_DIR/runs/provider_day.json.
"""
import dataclasses
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import llm  # noqa: E402
from config import CODE_DIR, RUNS_DIR  # noqa: E402
from tools.frames import data_url, frame  # noqa: E402

POOL_FILE = CODE_DIR / "model_pool.json"
GEMINI = ["gemma-4-31b-it", "gemma-4-26b-a4b-it", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
GROQ = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b", "allam-2-7b"]
SYSTEM = "Reply with JSON only."
TEXT = 'Return {"ok": true, "word": "<one word for a cat>"}.'
IMG_TEXT = 'Describe the image. Return {"ok": true, "subject": "<at most 6 words>"}.'


def _err(r):
    try:
        e = r.json().get("error", {})
        return f"{e.get('status') or e.get('type') or e.get('code')}: {str(e.get('message', ''))[:200]}"
    except (json.JSONDecodeError, AttributeError):
        return r.text[:200]


def gemini_body(feat, user_parts):
    parts = list(user_parts)
    body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"temperature": 0, "maxOutputTokens": 1500}}
    if feat["system"]:
        body["systemInstruction"] = {"parts": [{"text": SYSTEM}]}
    else:
        parts.insert(0, {"text": SYSTEM})
    if feat["json_mode"]:
        body["generationConfig"]["responseMimeType"] = "application/json"
    if feat["thinking"]:
        body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
    return body


def openai_body(ep, feat, content):
    body = {"model": ep.model, "temperature": 0, ep.max_tokens_param: 1500,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}]}
    if feat["json_mode"]:
        body["response_format"] = {"type": "json_object"}
    return body


def call(ep, feat, kind, img):
    """One request; on a 400, drop the unsupported (or, if unnamed, the next optional) feature and retry; on a 503
    (overloaded) wait and retry twice."""
    tries_503 = 0
    for _ in range(6):
        if ep.api == "gemini":
            parts = [{"text": IMG_TEXT}, {"inlineData": {"mimeType": "image/jpeg", "data": img.split(",", 1)[1]}}] \
                if kind == "image" else [{"text": TEXT}]
            t0 = time.time()
            r = llm._client(ep).post(f"/models/{ep.model}:generateContent", json=gemini_body(feat, parts))
        else:
            content = [{"type": "text", "text": IMG_TEXT}, {"type": "image_url", "image_url": {"url": img}}] \
                if kind == "image" else TEXT
            t0 = time.time()
            r = llm._client(ep).post("/chat/completions", json=openai_body(ep, feat, content))
        dt = round(time.time() - t0, 1)
        llm._capture_limits(ep, r.headers)
        if r.status_code != 429:
            llm._count_request(ep)
        if r.status_code == 400:
            m = _err(r).lower()
            drop = ("system" if re.search(r"developer instruction|system instruction|system_instruction|system role", m)
                    else "json_mode" if re.search(r"json mode|response_mime_type|responsemimetype|response_format|json_object", m)
                    else "thinking" if re.search(r"thinking", m)
                    # a generic "invalid argument": drop optional features one at a time, thinking first
                    else next((k for k in ("thinking", "json_mode", "system") if feat[k]), None))
            if drop and feat[drop]:
                feat[drop] = False
                continue
        if r.status_code == 503 and tries_503 < 2:  # "high demand" is transient
            tries_503 += 1
            time.sleep(15)
            continue
        return r, dt
    return r, dt


def text_of(ep, r):
    d = r.json()
    if ep.api == "gemini":
        c = (d.get("candidates") or [{}])[0]
        return "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts", []) if not p.get("thought"))
    return d["choices"][0]["message"].get("content") or ""


def probe(ep, img):
    res = {"provider": ep.provider, "model": ep.model, "text": None, "image": None, "quota": {}, "notes": []}
    feat = {"system": True, "json_mode": True, "thinking": ep.api == "gemini"}
    for kind in ("text", "image"):
        r, dt = call(ep, feat, kind, img)
        if r.status_code == 429:
            after, daily, value, qid = llm._rate_info(ep, r)
            res["quota"]["429"] = {"quota_id": qid, "value": value, "daily": daily}
            if daily:
                llm._mark_cap(ep, qid or "per-day 429", value)
                res["notes"].append(f"daily cap hit during {kind} call; probing stopped")
                break
            res["notes"].append(f"{kind}: rate limited ({qid}), retry later")
            continue
        if r.status_code != 200:
            res[kind] = False
            res["notes"].append(f"{kind}: HTTP {r.status_code} {llm._SECRETS.sub('[redacted]', _err(r))}")
            continue
        out = text_of(ep, r)
        try:
            json.loads(re.search(r"\{.*\}", out, re.S).group(0))
            parsed = True
        except (AttributeError, json.JSONDecodeError):
            parsed = False
        res[kind] = True
        res[f"{kind}_latency_s"] = dt
        res[f"{kind}_reply"] = out.strip()[:80]
        res[f"{kind}_json_parsed"] = parsed
    res.update({k: feat[k] for k in feat})
    seen = llm.limits_seen().get(ep.id, {})
    res["quota"].update({k: v for k, v in seen.items() if k.startswith("x-ratelimit-limit")})
    return res


def main(only):
    sys.stdout.reconfigure(encoding="utf-8")
    llm.set_ledger(RUNS_DIR / "probe" / "usage.jsonl")
    (RUNS_DIR / "probe").mkdir(parents=True, exist_ok=True)
    gbase = next(e for e in llm.config()["text"] if e.provider == "gemini")
    qbase = next(e for e in llm.config()["text"] if e.provider == "groq")
    img = data_url(frame("media/sample_media_01.png", 0, max_side=256))
    pool = json.loads(POOL_FILE.read_text(encoding="utf-8")) if POOL_FILE.exists() else {"models": {}}
    for _prov, base, names in (("gemini", gbase, GEMINI), ("groq", qbase, GROQ)):
        for name in names:
            if only and name not in only:
                continue
            ep = dataclasses.replace(base, model=name, tpm=None, tpd=None, rpd=None)
            if llm._day_blocked(ep):
                print(f"{ep.id}: daily cap already hit today; not probed")
                continue
            res = probe(ep, img)
            res["probed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            pool["models"][ep.id] = res
            print(json.dumps(res, ensure_ascii=False), flush=True)
            POOL_FILE.write_text(json.dumps(pool, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(set(sys.argv[1:]))
