"""Provider layer: env-configured providers, per-purpose routing, disk cache, rate limits, failover, usage ledger.

No model name, URL or key lives in code paths that send requests; keys are read from the environment into the
request header only and are never stored, printed or logged.

Providers
  PROVIDERS=groq,mistral,...      ordered provider names (optional). Each NAME reads NAME_* variables:
    NAME_API_KEY                  required
    NAME_API=openai|gemini        wire format (default: gemini for gemini, openai otherwise)
    NAME_BASE_URL                 defaults exist for groq, mistral, openai, gemini
    NAME_MODEL or NAME_MODELS     text model(s); gemini defaults to GEMINI_MODEL or gemini-2.5-flash
    NAME_VISION=true|false        true only for a vision-capable provider (gemini: true by default)
    NAME_VISION_MODEL             vision model (gemini: defaults to its text model)
    NAME_TPM / NAME_TPD           tokens per minute / day for the proactive limiter (unset = none)
    NAME_RPD                      requests per day cap counted in $ORCH_WORK_DIR/runs/provider_day.json (unset = none;
                                  a provider's own per-day 429 also stops the run)
    NAME_DAY_TZ                   timezone of the provider's daily reset (gemini: America/Los_Angeles; else UTC)
    NAME_REASONING, NAME_MAX_TOKENS_PARAM, NAME_IMAGE_FORMAT=object|string, NAME_MAX_IMAGES   (openai wire)
    NAME_THINKING_BUDGET, NAME_VISION_THINKING_BUDGET   (gemini wire; default 1024 and 0; "none" omits it)
  Without PROVIDERS the legacy Groq settings are used (MODEL_PROVIDER=groq, TEXT_MODELS or MODEL_NAME,
  VISION_MODEL, GROQ_API_KEY, MODEL_TPM/MODEL_TPD/MODEL_RPD). GEMINI_API_KEY alone adds the gemini provider.

Routing (per call purpose)
  ROUTE_INVESTIGATE, ROUTE_RATIONALE, ROUTE_VISION: comma-separated provider names or provider:model ids.
  Defaults: investigate and vision -> gemini, rationale -> groq, when those providers are configured;
  otherwise every endpoint of the right kind. Cases go round-robin over their route's endpoints; a call fails
  over to the next endpoint of the same route on 429 or when that endpoint's daily cap is spent. When every
  endpoint of a route is at its daily cap the call raises LLMFatal: the run stops and a rerun resumes.
"""
import datetime as dt
import hashlib
import json
import os
import random
import re
import threading
import time
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv

from config import CACHE_DIR, CODE_DIR, RUNS_DIR, ROOT

load_dotenv(ROOT / ".env")

def _prompt_version():
    """Version of every prompt file, by content: any prompt edit changes every cache key, so a cached answer is
    never reused for a different prompt. Finished cases are kept by the run checkpoint, not by this cache."""
    h = hashlib.sha256()
    for f in sorted((CODE_DIR / "prompts").glob("*.md")):
        h.update(f.name.encode() + b"\0" + f.read_bytes())
    return "v2-" + h.hexdigest()[:12]


PROMPT_VERSION = _prompt_version()
_lock = threading.Lock()
_ledger_path = None
DEFAULT_URLS = {"groq": "https://api.groq.com/openai/v1", "mistral": "https://api.mistral.ai/v1",
                "openai": "https://api.openai.com/v1", "gemini": "https://generativelanguage.googleapis.com/v1beta"}
# Defaults for providers we have measured; every one can be overridden with NAME_* variables.
KNOWN = {"groq": {"tpm": 8000, "tpd": 200000, "rpd": 1000, "reasoning": True, "max_tokens_param": "max_completion_tokens"},
         "mistral": {"image_format": "string"},
         "gemini": {"api": "gemini", "vision": True, "default_model": "gemini-2.5-flash",
                    "day_tz": "America/Los_Angeles"}}
# Preference order per job; tokens are provider names or provider:model ids. Override with ROUTE_<KIND>.
DEFAULT_ROUTES = {"investigate": "gemini,groq:openai/gpt-oss-120b",
                  "vision": "groq,gemini",  # Groq qwen first: Gemini daily requests are the scarcest
                  "rationale": "groq,gemini"}
POOL_FILE = CODE_DIR / "model_pool.json"  # written by tests/probe_models.py: which models work, in preference order
CACHE_ONLY = os.getenv("LLM_CACHE_ONLY", "").strip().lower() in ("1", "true", "yes")  # serve from cache, never call
PREFER_WAIT_S = float(os.getenv("PREFER_WAIT_S", "30"))  # wait this long for a preferred model's minute window
DAY_FILE = RUNS_DIR / "provider_day.json"
_SECRETS = re.compile(r"AIza[0-9A-Za-z_\-]{20,}|gsk_[0-9A-Za-z]{20,}|sk-[0-9A-Za-z\-_]{20,}|org_[A-Za-z0-9]+")


class LLMError(RuntimeError):
    """A failed call for one case: the case falls back, the run continues."""


class LLMFatal(LLMError):
    """The run cannot continue (daily cap on every endpoint of a route, auth): stop and resume later."""


class DailyCapReached(LLMFatal):
    """Every pool model that fits this job is capped for today: the case keeps its no-model plan, the run goes on."""


class CacheMiss(LLMError):
    """LLM_CACHE_ONLY=1 and no cached answer: no network call is made (reproduction from the shipped cache)."""


class ToolUseFailed(LLMError):
    """The provider rejected or cut off the model's generation; the caller recovers (retry or fallback)."""


@dataclass(frozen=True)
class Endpoint:
    provider: str
    model: str
    api: str
    base_url: str
    key_var: str          # name of the env var holding the key (the key itself is never stored or logged)
    tpm: int | None
    tpd: int | None
    rpd: int | None
    day_tz: str
    reasoning: bool
    max_tokens_param: str
    image_format: str
    max_images: int
    thinking: str | None
    vision_thinking: str | None
    legacy: bool = False
    json_mode: bool = True      # accepts JSON output mode (responseMimeType / response_format)
    system_ok: bool = True      # accepts a system instruction
    thinking_ok: bool = True    # accepts a thinking budget (models that cannot set it think by default)

    @property
    def id(self):
        return f"{self.provider}:{self.model}"


def _env(name, default=None):
    v = os.getenv(name)
    return default if v is None or v.strip() == "" else v.strip()


def _int(name, default=None):
    v = _env(name)
    return int(v) if v else default


def _split(v):
    return [x.strip() for x in (v or "").split(",") if x.strip()]


_config = None


def config():
    """{'text': [Endpoint], 'vision': [Endpoint]} from PROVIDERS and/or the legacy Groq settings."""
    global _config
    if _config is not None:
        return _config
    text, vision = [], []
    pool = _pool()
    names = [n.lower() for n in _split(_env("PROVIDERS"))]
    if not names:  # legacy settings, unchanged behaviour (and unchanged cache keys)
        missing = [k for k in ("MODEL_PROVIDER", "MODEL_NAME", "VISION_MODEL") if not _env(k)]
        if missing:
            raise LLMError(f"missing env vars: {', '.join(missing)} (or set PROVIDERS; see .env.example)")
        if _env("MODEL_PROVIDER") != "groq":
            raise LLMError(f"MODEL_PROVIDER={_env('MODEL_PROVIDER')!r}: without PROVIDERS only groq is configured")
        common = dict(api="openai", base_url=DEFAULT_URLS["groq"], key_var="GROQ_API_KEY",
                      tpm=_int("MODEL_TPM", 8000), tpd=_int("MODEL_TPD", 200000), rpd=_int("MODEL_RPD", 1000),
                      day_tz="UTC", reasoning=True, max_tokens_param="max_completion_tokens", image_format="object",
                      max_images=_int("VISION_MAX_IMAGES", 3), thinking=None, vision_thinking=None, legacy=True)
        for m in _split(_env("TEXT_MODELS")) or [_env("MODEL_NAME")]:
            text.append(Endpoint("groq", m, **common))
        vision.append(Endpoint("groq", _env("VISION_MODEL"), **common))
    if (_env("GEMINI_API_KEY") or CACHE_ONLY) and "gemini" not in names:  # the shipped cache holds Gemini answers
        names.append("gemini")
    primary = (_env("MODEL_PROVIDER") or "").lower()
    for n in names:
        P, known = n.upper().replace("-", "_"), KNOWN.get(n, {})
        url = _env(f"{P}_BASE_URL", DEFAULT_URLS.get(n))
        if not url:
            raise LLMError(f"{P}_BASE_URL is not set for provider {n}")
        prim = n == primary
        common = dict(api=_env(f"{P}_API", known.get("api", "openai")), base_url=url.rstrip("/"), key_var=f"{P}_API_KEY",
                      tpm=_int(f"{P}_TPM", _int("MODEL_TPM", known.get("tpm")) if prim else known.get("tpm")),
                      tpd=_int(f"{P}_TPD", _int("MODEL_TPD", known.get("tpd")) if prim else known.get("tpd")),
                      rpd=_int(f"{P}_RPD", _int("MODEL_RPD", known.get("rpd")) if prim else known.get("rpd")),
                      day_tz=_env(f"{P}_DAY_TZ", known.get("day_tz", "UTC")),
                      reasoning=_env(f"{P}_REASONING", str(known.get("reasoning", False))).lower() == "true",
                      max_tokens_param=_env(f"{P}_MAX_TOKENS_PARAM", known.get("max_tokens_param", "max_tokens")),
                      image_format=_env(f"{P}_IMAGE_FORMAT", known.get("image_format", "object")),
                      max_images=_int(f"{P}_MAX_IMAGES", _int("VISION_MAX_IMAGES", 3) if prim else 3),
                      thinking=_env(f"{P}_THINKING_BUDGET", "1024"), vision_thinking=_env(f"{P}_VISION_THINKING_BUDGET", "0"))
        models = _split(_env(f"{P}_MODELS")) or _split(_env(f"{P}_MODEL"))
        vms = _split(_env(f"{P}_VISION_MODELS")) or _split(_env(f"{P}_VISION_MODEL"))
        if not models and prim:  # the legacy text settings belong to MODEL_PROVIDER
            models = _split(_env("TEXT_MODELS")) or _split(_env("MODEL_NAME"))
        if not models and pool:  # the probed pool, in preference order
            models = [m for m, r in pool.items() if r["provider"] == n and r.get("text")]
            vms = vms or [m for m, r in pool.items() if r["provider"] == n and r.get("image")]
        if not models and known.get("default_model"):
            models = [known["default_model"]]
        for m in models:
            text.append(_with_caps(Endpoint(n, m, **common), pool))
        vflag = (_env(f"{P}_VISION") or ("true" if known.get("vision") else "")).lower()
        vms = vms or ([_env("VISION_MODEL")] if prim and _env("VISION_MODEL") else []) or \
            (models[:1] if known.get("vision") else [])
        if vflag == "true" or (vflag == "" and prim and vms):
            if not vms:
                raise LLMError(f"{P}_VISION=true but {P}_VISION_MODEL is not set")
            vision += [_with_caps(Endpoint(n, vm, **common), pool) for vm in vms]
    text = [_with_caps(e, pool) for e in text]
    vision = [_with_caps(e, pool) for e in vision if (pool.get(e.model) or {}).get("image", True) is not False]
    for ep in text + vision:
        if not os.getenv(ep.key_var) and not CACHE_ONLY:  # a cache-only replay needs no keys
            raise LLMError(f"{ep.key_var} is not set (provider {ep.provider})")
    if not text:
        raise LLMError("no text model configured")
    _config = {"text": text, "vision": vision}
    return _config


def _pool():
    """{model: probe result} in preference order (the file's "order" list first), or {} without a probe file."""
    try:
        data = json.loads(POOL_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    models = {r["model"]: r for r in data.get("models", {}).values()}
    order = [m for m in data.get("order", []) if m in models] + [m for m in models if m not in data.get("order", [])]
    return {m: models[m] for m in order if m not in data.get("exclude", [])}


def _with_caps(ep, pool):
    import dataclasses
    r = pool.get(ep.model)
    if not r:
        return ep
    return dataclasses.replace(ep, json_mode=r.get("json_mode", True), system_ok=r.get("system", True),
                               thinking_ok=r.get("thinking", ep.api == "gemini"))


def touched(case_id):
    """Endpoint ids that answered any call for this case in this process (fresh or from the response cache)."""
    with _lock:
        return sorted(_touched.get(case_id, ()))


def route(kind):
    """Endpoint ids for a purpose kind: investigate | rationale | vision (ROUTE_<KIND>, else DEFAULT_ROUTES)."""
    c = config()
    pool = c["vision"] if kind == "vision" else c["text"]
    spec = _env(f"ROUTE_{kind.upper()}")
    if spec is None:
        spec = DEFAULT_ROUTES.get(kind)
        if not any(e.id == t or e.provider == t for t in _split(spec) for e in pool):
            spec = None
    if not spec:
        return [e.id for e in pool]
    out = [e.id for tok in _split(spec) for e in pool if e.id == tok or e.provider == tok.lower()]
    if not out:
        raise LLMError(f"ROUTE_{kind.upper()} names no configured {'vision' if kind == 'vision' else 'text'} endpoint")
    return list(dict.fromkeys(out))


def _kind(purpose):
    return "vision" if purpose == "vision" else "rationale" if purpose == "rationale" else "investigate"


def endpoint(ep_id):
    for ep in config()["text"] + config()["vision"]:
        if ep.id == ep_id:
            return ep
    raise LLMError(f"unknown endpoint {ep_id}")


def text_endpoints():
    return [ep.id for ep in config()["text"]]


def max_images(ep_id):
    return endpoint(ep_id).max_images


def settings():
    """Kept for callers that only check the configuration is complete."""
    return {k: route(k) for k in ("investigate", "rationale", "vision")}


# ----------------------------------------------------------------------------- HTTP clients and model lists
_clients, _model_info, _limits_seen = {}, {}, {}


def _client(ep):
    with _lock:
        k = ep.base_url + ep.key_var
        if k not in _clients:
            auth = {"x-goog-api-key": os.environ[ep.key_var]} if ep.api == "gemini" else \
                {"Authorization": f"Bearer {os.environ[ep.key_var]}"}
            _clients[k] = httpx.Client(base_url=ep.base_url, headers=auth, timeout=httpx.Timeout(180.0, connect=20.0))
        return _clients[k]


def _offered(ep):
    """Model ids the provider lists (None if the list cannot be read)."""
    r = _client(ep).get("/models", params={"pageSize": 1000} if ep.api == "gemini" else None)
    if r.status_code in (401, 403) or (r.status_code == 400 and "API_KEY" in r.text):
        raise LLMFatal(f"{ep.provider} refused the credentials in {ep.key_var} ({r.status_code})")
    if r.status_code != 200:
        return None
    if ep.api == "gemini":
        ids = set()
        for m in r.json().get("models", []):
            mid = m.get("name", "").split("/", 1)[-1]
            ids.add(mid)
            _model_info[f"{ep.provider}:{mid}"] = {k: m.get(k) for k in ("inputTokenLimit", "outputTokenLimit",
                                                                       "supportedGenerationMethods", "thinking")}
        return ids
    data = r.json().get("data", [])
    return {m.get("id") for m in data} | {a for m in data for a in (m.get("aliases") or [])}


def check_endpoints():
    """Ask each provider for its model list once and drop endpoints whose model it does not offer.
    Returns warnings (no key or configured value is printed). Raises LLMFatal if a route is left empty."""
    c, warnings, offered = config(), [], {}
    if CACHE_ONLY:  # no network in a cache-only replay: keep every configured endpoint
        return warnings
    for ep in c["text"] + c["vision"]:
        if ep.base_url not in offered:
            try:
                offered[ep.base_url] = _offered(ep)
            except httpx.HTTPError:
                offered[ep.base_url] = None
    for kind in ("text", "vision"):
        keep = []
        for ep in c[kind]:
            ids = offered.get(ep.base_url)
            if ids is not None and ep.model not in ids:
                warnings.append(f"{ep.provider} does not offer the configured {kind} model; endpoint disabled "
                                f"(check {ep.provider.upper()}_{'MODEL or _MODELS' if kind == 'text' else 'VISION_MODEL'})")
            else:
                keep.append(ep)
        c[kind] = keep
    for k in ("investigate", "rationale"):
        try:
            route(k)
        except LLMError as e:
            raise LLMFatal(f"no usable endpoint for {k} calls: {e}") from e
    blocked = [ep.id for ep in c["text"] + c["vision"] if _day_blocked(ep)]
    if blocked:
        warnings.append("daily cap already reached today for: " + ", ".join(blocked) + " (" + day_summary() + ")")
    return warnings


# ----------------------------------------------------------------------------- daily request state
_state = None  # endpoint id -> {"day", "tz", "requests", "cap_hit", "cap_reason", "limit_reported"}


def _today(ep):
    return dt.datetime.now(ZoneInfo(ep.day_tz)).date().isoformat()


def _load_state():
    global _state
    try:
        _state = json.loads(DAY_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        _state = {}


def _save_state():
    DAY_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DAY_FILE.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(_state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, DAY_FILE)


def _slot(ep):
    """Today's counter for the endpoint (caller holds _lock)."""
    if _state is None:
        _load_state()
    s = _state.get(ep.id)
    if not s or s.get("day") != _today(ep):
        s = _state[ep.id] = {"day": _today(ep), "tz": ep.day_tz, "requests": 0, "cap_hit": False,
                             "limit_reported": (s or {}).get("limit_reported")}
    return s


def _count_request(ep):
    with _lock:
        _slot(ep)["requests"] += 1
        _save_state()


def _mark_cap(ep, reason, limit=None):
    with _lock:
        s = _slot(ep)
        s["cap_hit"], s["cap_reason"] = True, reason
        if limit:
            s["limit_reported"] = int(limit)
        _save_state()


def _day_blocked(ep):
    with _lock:
        s = _slot(ep)
        return s["cap_hit"] or (ep.rpd is not None and s["requests"] >= ep.rpd)


def _reset_in(ep):
    now = dt.datetime.now(ZoneInfo(ep.day_tz))
    nxt = (now + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    h, m = divmod(int((nxt - now).total_seconds()) // 60, 60)
    return f"midnight {ep.day_tz} (in {h}h{m:02d}m)"


def day_summary():
    """One line per endpoint: requests today, cap and reset. No configuration values beyond model names."""
    with _lock:
        if _state is None:
            _load_state()
        parts = []
        for ep in config()["text"] + config()["vision"]:
            if ep.id in [p[0] for p in parts]:
                continue
            s = _slot(ep)
            cap = ep.rpd or s.get("limit_reported")
            parts.append((ep.id, f"{ep.id} {s['requests']} requests today"
                                 f"{f' of {cap}' if cap else ' (cap unknown)'}{' - CAP HIT' if s['cap_hit'] else ''}"))
        return "; ".join(p for _, p in parts)


def limits_seen():
    """Rate-limit headers and quota values observed so far, per endpoint (for preflight reporting)."""
    with _lock:
        out = {k: dict(v) for k, v in _limits_seen.items()}
        for k, s in (_state or {}).items():
            if s.get("limit_reported"):
                out.setdefault(k, {})["quota reported in 429"] = s["limit_reported"]
        return out


# ----------------------------------------------------------------------------- token limiter
def set_ledger(path):
    global _ledger_path
    _ledger_path = path
    _load_day()
    with _lock:
        _load_state()


_window, _day, _cool = {}, {}, {}   # endpoint id -> [(ts, tokens)] 60 s / 24 h; endpoint id -> cooling-until ts


def _load_day():
    now = time.time()
    with _lock:
        _day.clear()
        for f in (RUNS_DIR).glob("*/usage.jsonl"):
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    u = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not u.get("cached") and now - u["ts"] < 86400:
                    _day.setdefault(f"{u.get('provider', 'groq')}:{u['model']}", []).append(
                        (u["ts"], u["prompt_tokens"] + u["completion_tokens"] - u.get("provider_cached_tokens", 0)))


def _used(ep_id, span):
    now = time.time()
    book = _window if span == 60 else _day
    book[ep_id] = [(t, n) for t, n in book.get(ep_id, []) if now - t < span]
    return sum(n for _, n in book[ep_id])


def _exhausted(ep):
    return (ep.tpd is not None and _used(ep.id, 86400) >= ep.tpd) or _day_blocked(ep)


def pick(kind="investigate"):
    """The first endpoint of the route (preference order) that still has today's quota. A capped model is never
    picked again today; chat() moves on to the next one when a model caps mid-case."""
    ids = route(kind) if isinstance(kind, str) and kind in DEFAULT_ROUTES else list(kind)
    live = [i for i in ids if not _exhausted(endpoint(i))]
    if not live:
        raise DailyCapReached(_cap_message([endpoint(i) for i in ids]))
    return live[0]


def release(ep_id):
    """Kept for callers; routing is round-robin, so nothing is held per case."""


def vision_endpoint():
    return pick("vision")


def _cap_message(eps):
    return ("daily request cap reached for " + ", ".join(e.id for e in eps) + "; finished cases are saved. "
            "Rerun the same command after " + _reset_in(eps[0]) + " to resume. Today: " + day_summary())


def _reserve(ep, est):
    """Reserve room in the endpoint's minute window. Returns seconds to wait (0 = reserved, None = spent today)."""
    if _exhausted(ep):
        return None
    with _lock:
        if time.time() < _cool.get(ep.id, 0):
            return _cool[ep.id] - time.time()
        if ep.tpm is None:
            return 0
        used = _used(ep.id, 60)
        if used + est <= ep.tpm * 0.95 or used == 0:
            _window.setdefault(ep.id, []).append((time.time(), est))
            return 0
        return 60 - (time.time() - _window[ep.id][0][0]) + 0.5


def _settle(ep, est, actual):
    with _lock:
        book = _window.setdefault(ep.id, [])
        for i, (t, n) in enumerate(book):
            if n == est:
                book[i] = (t, actual)
                break
        if actual:
            _day.setdefault(ep.id, []).append((time.time(), actual))


_touched = {}


def _record(entry):
    with _lock:
        _touched.setdefault(entry["case_id"], set()).add(f"{entry['provider']}:{entry['model']}")
    if _ledger_path is None:
        return
    with _lock, open(_ledger_path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(entry) + "\n")


# ----------------------------------------------------------------------------- cache
def _budget(ep, purpose):
    if ep.api != "gemini" or not ep.thinking_ok:
        return None
    v = ep.vision_thinking if purpose == "vision" else ep.thinking
    return None if v is None or v.lower() == "none" else int(v)


def _payload(ep, messages, kw, purpose):
    p = {"model": ep.model, "messages": messages, "tools": kw.get("tools"), "tool_choice": kw.get("tool_choice"),
         "response_format": kw.get("response_format"), "max_tokens": kw.get("max_tokens", 4096),
         "reasoning_effort": kw.get("reasoning_effort"), "temperature": 0}
    if not ep.legacy and ep.provider != "groq":
        p["provider"] = ep.provider  # groq keys stay as before, so earlier cached answers remain valid
    if ep.api == "gemini":
        p["thinking_budget"] = _budget(ep, purpose)
    return p


def _key(payload):
    blob = json.dumps({"v": PROMPT_VERSION, **payload}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _cache_path(key):
    return CACHE_DIR / "llm" / key[:2] / f"{key}.json"


def is_cached(messages, *, model, purpose="investigate:select", **kw):
    return _cache_path(_key(_payload(endpoint(model), messages, kw, purpose))).exists()


# ----------------------------------------------------------------------------- wire formats
def _openai_body(ep, messages, kw):
    msgs = messages
    if ep.image_format == "string":
        msgs = [dict(m, content=[dict(c, image_url=c["image_url"]["url"]) if c.get("type") == "image_url"
                                 and isinstance(c.get("image_url"), dict) else c for c in m["content"]])
                if isinstance(m.get("content"), list) else m for m in messages]
    body = {"model": ep.model, "messages": msgs, "temperature": 0, ep.max_tokens_param: kw.get("max_tokens", 4096)}
    for k in ("tools", "tool_choice", "response_format"):
        if kw.get(k) is not None and (k != "response_format" or ep.json_mode):
            body[k] = kw[k]
    if ep.reasoning and kw.get("reasoning_effort"):
        body["reasoning_effort"] = kw["reasoning_effort"]
    return body


def _gemini_body(ep, messages, kw, purpose):
    """OpenAI-style messages -> generateContent body. Images must be inline base64 data URLs."""
    if kw.get("tools"):
        raise LLMError("the gemini adapter sends no tools; the agent uses the JSON protocol")
    system, contents = [], []
    for m in messages:
        c = m.get("content")
        if m["role"] == "system":
            system.append(c if isinstance(c, str) else " ".join(p.get("text", "") for p in c))
            continue
        parts = []
        for p in ([{"type": "text", "text": c}] if isinstance(c, str) else c or []):
            if p.get("type") == "image_url":
                url = p["image_url"]["url"] if isinstance(p["image_url"], dict) else p["image_url"]
                mm = re.match(r"data:([\w/+.\-]+);base64,(.*)$", url, re.S)
                if not mm:
                    raise LLMError("the gemini adapter sends images inline only (base64 data URLs)")
                parts.append({"inlineData": {"mimeType": mm.group(1), "data": mm.group(2)}})
            elif p.get("text"):
                parts.append({"text": p["text"]})
        contents.append({"role": "model" if m["role"] == "assistant" else "user", "parts": parts})
    budget = _budget(ep, purpose)
    # thoughts are billed as output: add the budget, or room for default thinking where it cannot be set (Gemma)
    slack = max(0, budget or 0) if ep.thinking_ok else int(_env("THINKING_SLACK_TOKENS", "3000"))
    gc = {"temperature": 0, "maxOutputTokens": kw.get("max_tokens", 4096) + slack}
    if (kw.get("response_format") or {}).get("type") == "json_object" and ep.json_mode:
        gc["responseMimeType"] = "application/json"
    if system and not ep.system_ok:  # fold the instruction into the first user turn
        first = next((c for c in contents if c["role"] == "user"), None)
        if first is not None:
            first["parts"].insert(0, {"text": "\n\n".join(system)})
            system = []
    if budget is not None:
        gc["thinkingConfig"] = {"thinkingBudget": budget}
    body = {"contents": contents, "generationConfig": gc}
    if system:
        body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}
    return body


def _send(ep, messages, kw, purpose):
    if ep.api == "gemini":
        return _client(ep).post(f"/models/{ep.model}:generateContent", json=_gemini_body(ep, messages, kw, purpose))
    return _client(ep).post("/chat/completions", json=_openai_body(ep, messages, kw))


def _parse(ep, data):
    """-> (message, usage, problem). problem is a reason string when the generation is unusable."""
    if ep.api == "gemini":
        um = data.get("usageMetadata") or {}
        thoughts = int(um.get("thoughtsTokenCount") or 0)
        usage = {"prompt_tokens": int(um.get("promptTokenCount") or 0),
                 "completion_tokens": int(um.get("candidatesTokenCount") or 0) + thoughts,
                 "provider_cached_tokens": int(um.get("cachedContentTokenCount") or 0), "thoughts_tokens": thoughts}
        cands = data.get("candidates") or []
        if not cands:
            return None, usage, f"no candidate ({(data.get('promptFeedback') or {}).get('blockReason', 'no reason')})"
        c = cands[0]
        text = "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts", []) if not p.get("thought"))
        fr = c.get("finishReason")
        if not text.strip() or fr not in (None, "STOP"):
            return None, usage, f"finishReason {fr}{' with empty text' if not text.strip() else ''}"
        return {"role": "assistant", "content": text}, usage, None
    u = data.get("usage") or {}
    usage = {"prompt_tokens": int(u.get("prompt_tokens") or 0), "completion_tokens": int(u.get("completion_tokens") or 0),
             "provider_cached_tokens": int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)}
    msg = data["choices"][0]["message"]
    message = {"role": "assistant", "content": msg.get("content") or ""}
    if msg.get("tool_calls"):
        message["tool_calls"] = [{"id": tc["id"], "type": "function", "function": tc["function"]}
                                 for tc in msg["tool_calls"]]
    return message, usage, None


def _rate_info(ep, r):
    """-> (retry_after_s | None, daily: bool, quota_value | None, quota_id | None) for a 429."""
    after = None
    try:
        after = float(r.headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    daily, value, qid = False, None, None
    try:
        err = r.json().get("error", {})
    except (json.JSONDecodeError, AttributeError):
        err = {}
    for d in err.get("details", []) if isinstance(err, dict) else []:
        t = d.get("@type", "")
        if t.endswith("RetryInfo"):
            m = re.match(r"([\d.]+)s", str(d.get("retryDelay", "")))
            after = float(m.group(1)) if m else after
        if t.endswith("QuotaFailure"):
            for v in d.get("violations", []):
                q = v.get("quotaId", "") or ""
                if "PerDay" in q:
                    daily, value, qid = True, v.get("quotaValue"), q
                elif qid is None:
                    value, qid = v.get("quotaValue"), q
    if not daily and re.search(r"per day|\(TPD\)|\(RPD\)", r.text[:800]):
        daily = True
    return after, daily, value, qid


def _capture_limits(ep, headers):
    seen = {k: v for k, v in headers.items() if "ratelimit" in k.lower() or "quota" in k.lower()}
    if seen:
        with _lock:
            _limits_seen.setdefault(ep.id, {}).update(seen)


def _estimate(messages, max_tokens):
    n_img = sum(1 for m in messages if isinstance(m.get("content"), list)
                for c in m["content"] if c.get("type") == "image_url")
    if n_img:  # base64 length says nothing about image tokens; ~1.8k per 512px image measured in preflight
        return 2000 * n_img + 400 + max_tokens // 3
    return len(json.dumps(messages, ensure_ascii=False)) // 4 + max_tokens // 3


def _err_text(r):
    try:
        e = r.json().get("error", {})
        if isinstance(e, dict):
            return f"{e.get('status') or e.get('type') or e.get('code') or 'error'}: {str(e.get('message', ''))[:160]}"
    except (json.JSONDecodeError, AttributeError):
        pass
    return "error"


# ----------------------------------------------------------------------------- the call
def chat(messages, *, model, purpose, case_id, tools=None, tool_choice=None, response_format=None,
         max_tokens=4096, reasoning_effort=None, max_attempts=7, use_cache=True, failover=True):
    """One completion on endpoint `model` ("provider:model"); fails over within the purpose's route on 429 or a
    spent daily cap. Returns (assistant_message_dict, usage_dict, cached: bool)."""
    kw = {"tools": tools, "tool_choice": tool_choice, "response_format": response_format, "max_tokens": max_tokens,
          "reasoning_effort": reasoning_effort}
    first = endpoint(model)
    order = [first] + ([endpoint(i) for i in route(_kind(purpose)) if i != first.id] if failover else [])
    if use_cache:
        for ep in order:  # a cached answer from any endpoint of the route is reused (resume after a failover)
            path = _cache_path(_key(_payload(ep, messages, kw, purpose)))
            if path.exists():
                hit = json.loads(path.read_text(encoding="utf-8"))
                _record({"ts": time.time(), "case_id": case_id, "purpose": purpose, "stage": purpose,
                         "provider": ep.provider, "model": ep.model, "prompt_tokens": hit["usage"]["prompt_tokens"],
                         "completion_tokens": hit["usage"]["completion_tokens"],
                         "provider_cached_tokens": hit["usage"].get("provider_cached_tokens", 0),
                         "thoughts_tokens": hit["usage"].get("thoughts_tokens", 0), "cached": True})
                return hit["message"], hit["usage"], True

    if CACHE_ONLY:
        raise CacheMiss(f"{purpose} {case_id}: no cached answer for {first.id} or its route (LLM_CACHE_ONLY=1)")
    est = _estimate(messages, max_tokens)
    delay, attempts, rate_waits = 2.0, 0, 0
    while True:
        ep, waits, short = None, [], None
        for e in order:  # the first endpoint that can take the call now; otherwise wait for the soonest one
            if time.time() < _cool.get(e.id, 0):  # cooling after a 429: fail over rather than wait for it
                if not _exhausted(e):
                    waits.append(_cool[e.id] - time.time())
                continue
            w = _reserve(e, est)
            if w == 0:
                ep = e
                break
            if w is not None:
                if w <= PREFER_WAIT_S:  # a short minute-window wait beats spending a scarcer model's daily quota
                    short = w
                    break
                waits.append(w)
        if ep is None and short is not None:
            time.sleep(max(0.5, short))
            continue
        if ep is None:
            if not waits:
                raise DailyCapReached(f"{purpose} {case_id}: " + _cap_message(order))
            time.sleep(max(0.5, min(waits)))
            continue
        attempts += 1
        t0 = time.time()
        try:
            r = _send(ep, messages, kw, purpose)
        except httpx.HTTPError as e:
            _settle(ep, est, 0)
            if attempts >= max_attempts:
                raise LLMError(f"{purpose} {case_id}: {ep.id} connection error: {type(e).__name__}") from e
            time.sleep(delay + random.uniform(0, 1))
            delay *= 2
            continue
        _capture_limits(ep, r.headers)
        if r.status_code != 429:
            _count_request(ep)
        if r.status_code == 200:
            message, usage, problem = _parse(ep, r.json())
            _settle(ep, est, usage["prompt_tokens"] + usage["completion_tokens"] - usage["provider_cached_tokens"])
            entry = {"ts": time.time(), "case_id": case_id, "purpose": purpose, "stage": purpose,
                     "provider": ep.provider, "model": ep.model, **usage, "cached": False}
            if problem:  # tokens were spent: record them, then let the caller recover
                _record({**entry, "rejected": problem})
                raise ToolUseFailed(f"{ep.provider} generation unusable: {problem}")
            break
        _settle(ep, est, 0)
        text = r.text[:1500]
        if r.status_code == 400 and ("tool_use_failed" in text or "json_validate_failed" in text):
            m = re.search(r'"message"\s*:\s*"([^"]*)"', text)
            raise ToolUseFailed(m.group(1) if m else "generation rejected by the provider")
        if r.status_code in (401, 403) or (r.status_code == 400 and "API_KEY_INVALID" in text):
            raise LLMFatal(f"{purpose} {case_id}: {ep.provider} refused the credentials in {ep.key_var} ({r.status_code})")
        if r.status_code in (400, 404) and re.search(r"invalid_model|model_not_found|does not exist|Invalid model|"
                                                     r"is not found for API version|NOT_FOUND", text):
            with _lock:
                _cool[ep.id] = time.time() + 10 * 86400  # disabled for this process
            others = [e for e in order if time.time() >= _cool.get(e.id, 0)]
            print(f"    {ep.provider} rejected its configured model; endpoint disabled"
                  f"{', failing over to ' + others[0].id if others else ''}", flush=True)
            if not others:
                raise LLMError(f"{purpose} {case_id}: no endpoint left after {ep.provider} rejected its model")
            continue
        if r.status_code == 429:
            after, daily, value, qid = _rate_info(ep, r)
            if daily:
                _mark_cap(ep, qid or "per-day 429", value)
                others = [e for e in order if e.id != ep.id and not _exhausted(e)]
                print(f"    429 daily cap on {ep.id}{f' (quota {value}/day)' if value else ''}"
                      f"{'; failing over to ' + others[0].id if others else ''}", flush=True)
                if not others:
                    raise DailyCapReached(f"{purpose} {case_id}: " + _cap_message(order))
                continue
            wait = min(120.0, after if after is not None else delay) + random.uniform(0.2, 1.0)
            with _lock:
                _cool[ep.id] = time.time() + wait
            rate_waits += 1
            others = [e for e in order if e.id != ep.id and not _exhausted(e) and time.time() >= _cool.get(e.id, 0)]
            print(f"    429 on {ep.id}{f' ({qid})' if qid else ''}; "
                  f"{'failing over to ' + others[0].id if others else f'retry in {wait:.0f}s as the provider asks'}",
                  flush=True)
            delay = min(delay * 2, 60)
            if rate_waits > 40:
                raise LLMError(f"{purpose} {case_id}: rate limited 40 times in a row")
            continue
        if r.status_code >= 500 and attempts < max_attempts:
            time.sleep(delay + random.uniform(0, 1))
            delay *= 2
            continue
        raise LLMError(f"{purpose} {case_id}: {ep.provider} HTTP {r.status_code} ({_SECRETS.sub('[redacted]', _err_text(r))})")

    if use_cache:
        path = _cache_path(_key(_payload(ep, messages, kw, purpose)))
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps({"message": message, "usage": usage, "provider": ep.provider, "model": ep.model,
                                   "purpose": purpose, "latency_s": round(time.time() - t0, 2)}, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)  # atomic: a crash never leaves a half-written cache entry
    _record({**entry, "latency_s": round(time.time() - t0, 2)})
    return message, usage, False
