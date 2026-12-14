"""Provider-layer self-check with mocked HTTP (no network, no keys): env parsing, round-robin, 429 failover,
model-rejection failover, vision flag, image format.   python tests/check_providers.py"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx  # noqa: E402

import llm  # noqa: E402

ENV = {"PROVIDERS": "alpha,beta", "ALPHA_API_KEY": "x", "ALPHA_BASE_URL": "https://alpha.test/v1",
       "ALPHA_MODEL": "a-text", "BETA_API_KEY": "y", "BETA_BASE_URL": "https://beta.test/v1",
       "BETA_MODELS": "b-text", "BETA_VISION": "true", "BETA_VISION_MODEL": "b-vision", "BETA_IMAGE_FORMAT": "string",
       "MODEL_PROVIDER": "", "TEXT_MODELS": "", "VISION_MODEL": "", "MODEL_NAME": "", "GEMINI_API_KEY": "",
       "ROUTE_INVESTIGATE": "", "ROUTE_RATIONALE": "", "ROUTE_VISION": ""}
GEM = {"PROVIDERS": "", "MODEL_PROVIDER": "groq", "MODEL_NAME": "g-text", "TEXT_MODELS": "g-text",
       "VISION_MODEL": "g-vision", "GROQ_API_KEY": "z", "GEMINI_API_KEY": "k", "GEMINI_MODEL": "gm",
       "GEMINI_BASE_URL": "https://gem.test/v1beta"}
gem_calls, gem_mode = [], {"n": 0}


def gem_handler(request):
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"models": [{"name": "models/gm"}]})
    body = json.loads(request.content)
    gem_calls.append((request.url.path, dict(request.headers), body))
    mode = gem_mode.get("mode")
    if mode == "minute" and gem_mode["n"] == 0:
        gem_mode["n"] += 1
        return httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
                {"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "quotaValue": "10"}]},
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "1s"}]}})
    if mode == "daily":
        return httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
                {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "250"}]},
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "30s"}]}})
    fr = "MAX_TOKENS" if mode == "cut" else "STOP"
    return httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": "thinking", "thought": True}, {"text": "{\"ok\": 1}"}]},
                        "finishReason": fr}],
        "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 7, "thoughtsTokenCount": 20,
                          "cachedContentTokenCount": 40}})


def gemini_checks():
    saved = {k: os.environ.get(k) for k in list(ENV) + list(GEM)}
    os.environ.update({k: "" for k in ENV})
    os.environ.update(GEM)
    tmp = Path(tempfile.mkdtemp())
    llm.CACHE_DIR, llm.DAY_FILE = tmp, tmp / "provider_day.json"
    llm._config, llm._clients, llm._cool, llm._state = None, {}, {}, None
    llm.set_ledger(tmp / "usage.jsonl")
    for ep in llm.config()["text"] + llm.config()["vision"]:
        c = llm._client(ep)  # the real client, so the auth headers are the ones the layer builds
        c._transport = httpx.MockTransport(gem_handler if ep.provider == "gemini" else handler)
    try:
        r = llm.settings()
        assert r == {"investigate": ["gemini:gm"], "rationale": ["groq:g-text", "gemini:gm"],
                     "vision": ["groq:g-vision", "gemini:gm"]}, r  # preference order; vision tries Groq first
        img = [{"type": "text", "text": "2 image(s)"},
               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]
        msg, usage, cached = llm.chat([{"role": "system", "content": "SYS"}, {"role": "user", "content": img}],
                                      model="gemini:gm", purpose="vision", case_id="v1",
                                      response_format={"type": "json_object"}, max_tokens=100)
        path, headers, body = gem_calls[-1]
        assert path.endswith("/models/gm:generateContent")
        assert "x-goog-api-key" in headers and "authorization" not in headers, "key goes in x-goog-api-key only"
        assert body["systemInstruction"]["parts"][0]["text"] == "SYS"
        assert body["contents"][0]["parts"][1] == {"inlineData": {"mimeType": "image/jpeg", "data": "QUJD"}}
        assert body["generationConfig"]["responseMimeType"] == "application/json"
        assert body["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}, "vision runs without thinking"
        assert msg["content"] == "{\"ok\": 1}", "thought parts are not returned as the answer"
        assert usage == {"prompt_tokens": 100, "completion_tokens": 27, "provider_cached_tokens": 40,
                         "thoughts_tokens": 20}, usage
        led = [json.loads(x) for x in (tmp / "usage.jsonl").read_text().splitlines()]
        assert led[-1]["provider"] == "gemini" and led[-1]["model"] == "gm" and led[-1]["cached"] is False

        gem_mode.update(mode="minute", n=0)
        t0 = time.time()
        llm.chat([{"role": "user", "content": "minute"}], model="gemini:gm", purpose="investigate:select",
                 case_id="m1", max_tokens=50)
        assert time.time() - t0 >= 1.0, "the RetryInfo delay is honoured"
        assert gem_calls[-1][2]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 1024}

        gem_mode.update(mode="cut")
        try:
            llm.chat([{"role": "user", "content": "cut"}], model="gemini:gm", purpose="investigate:submit",
                     case_id="c1", max_tokens=50)
            raise AssertionError("a cut-off generation must raise ToolUseFailed")
        except llm.ToolUseFailed:
            pass
        led = [json.loads(x) for x in (tmp / "usage.jsonl").read_text().splitlines()]
        assert led[-1].get("rejected"), "tokens of an unusable generation are still recorded"

        gem_mode.update(mode="daily")
        try:
            llm.chat([{"role": "user", "content": "daily"}], model="gemini:gm", purpose="investigate:select",
                     case_id="d1", max_tokens=50)
            raise AssertionError("a per-day 429 on the only endpoint must stop the run")
        except llm.DailyCapReached as e:
            assert "Rerun the same command" in str(e)
        st = json.loads(llm.DAY_FILE.read_text())
        assert st["gemini:gm"]["cap_hit"] and st["gemini:gm"]["limit_reported"] == 250
        assert st["gemini:gm"]["requests"] == 3, st  # vision, minute retry, cut-off; the two 429s are not counted
        try:
            llm.pick("investigate")
            raise AssertionError("a capped route must refuse new cases")
        except llm.LLMFatal:
            pass
        assert llm.pick("rationale") == "groq:g-text", "the rationale route is unaffected"
        print("gemini adapter self-check: PASS")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
calls = []


def handler(request):
    host = request.url.host
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "a-text"}, {"id": "b-text"}, {"id": "b-vision"}]})
    body = json.loads(request.content)
    calls.append((host, body["model"], body))
    if host == "alpha.test" and body["messages"][-1]["content"] == "rate":
        return httpx.Response(429, headers={"retry-after": "1"}, json={"error": {"message": "per minute"}})
    if host == "alpha.test" and body["messages"][-1]["content"] == "badmodel":
        return httpx.Response(400, json={"object": "error", "message": "Invalid model", "type": "invalid_model"})
    return httpx.Response(200, json={"choices": [{"message": {"content": "{\"ok\": true}"}}],
                                     "usage": {"prompt_tokens": 5, "completion_tokens": 2}})


def main():
    saved = {k: os.environ.get(k) for k in ENV}
    os.environ.update(ENV)
    tmp = tempfile.mkdtemp()
    llm.CACHE_DIR, llm.DAY_FILE = Path(tmp), Path(tmp) / "provider_day.json"
    llm._config, llm._clients, llm._cool, llm._state = None, {}, {}, None
    llm.set_ledger(Path(tmp) / "usage.jsonl")
    for ep in llm.config()["text"] + llm.config()["vision"]:
        llm._clients[ep.base_url + ep.key_var] = httpx.Client(base_url=ep.base_url, transport=httpx.MockTransport(handler))
    try:
        c = llm.config()
        assert [e.id for e in c["text"]] == ["alpha:a-text", "beta:b-text"], c
        assert [e.id for e in c["vision"]] == ["beta:b-vision"], "vision only where NAME_VISION=true"
        assert llm.check_endpoints() == []
        assert [llm.pick("investigate") for _ in range(3)] == ["alpha:a-text"] * 3, "preference order: first model with quota"

        msg, usage, cached = llm.chat([{"role": "user", "content": "rate"}], model="alpha:a-text", purpose="t",
                                      case_id="c1", max_tokens=10)
        assert calls[-1][0] == "beta.test" and not cached, "429 on alpha fails over to beta"
        led = [json.loads(x) for x in (Path(tmp) / "usage.jsonl").read_text().splitlines()]
        assert led[-1]["provider"] == "beta" and led[-1]["model"] == "b-text"

        _, _, cached = llm.chat([{"role": "user", "content": "rate"}], model="alpha:a-text", purpose="t",
                                case_id="c1", max_tokens=10)
        assert cached, "the answer is cached and reused whichever endpoint produced it"

        llm._cool = {}
        llm.chat([{"role": "user", "content": "badmodel"}], model="alpha:a-text", purpose="t", case_id="c2",
                 max_tokens=10)
        assert calls[-1][0] == "beta.test", "a rejected model disables the endpoint and fails over"

        llm.chat([{"role": "user", "content": [{"type": "text", "text": "img"},
                                               {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA"}}]}],
                 model=llm.vision_endpoint(), purpose="vision", case_id="c3", max_tokens=10)
        sent = calls[-1][2]["messages"][0]["content"][1]["image_url"]
        assert sent == "data:image/jpeg;base64,AA", "string image format for providers that want it"
        assert "reasoning_effort" not in calls[-1][2], "reasoning_effort only where NAME_REASONING=true"
        print("provider layer self-check: PASS")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


if __name__ == "__main__":
    main()
    gemini_checks()
