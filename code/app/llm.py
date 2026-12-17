"""One OpenAI-compatible client for Groq and Gemini (stdlib only). Every attempt is logged."""
import json, os, re, threading, time, urllib.error, urllib.request
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
_lock = threading.Lock()


class LLMError(Exception):
    pass


def model_for(role):
    """role is 'orchestrator' or 'specialist'. Value format: provider:model."""
    default = {"orchestrator": "groq:openai/gpt-oss-120b",
               "specialist": "gemini:gemini-3.5-flash-lite"}[role]
    return os.environ.get(role.upper() + "_MODEL") or default


def _endpoint(provider):
    if provider == "groq":
        base = os.environ.get("GROQ_BASE_URL") or "https://api.groq.com"
        return base.rstrip("/") + "/openai/v1/chat/completions", os.environ.get("GROQ_API_KEY")
    base = os.environ.get("GEMINI_BASE_URL") or "https://generativelanguage.googleapis.com"
    return base.rstrip("/") + "/v1beta/openai/chat/completions", os.environ.get("GEMINI_API_KEY")


def log(trace_id, record):
    path = CODE_DIR / "out" / "traces" / f"{trace_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}, ensure_ascii=False) + "\n")


def chat(role, messages, trace_id, agent, tools=None):
    """Return the assistant message. Retries 429/5xx, then falls back to the other role's model."""
    primary = model_for(role)
    backup = model_for("specialist" if role == "orchestrator" else "orchestrator")
    last = "no API key configured"
    for spec in dict.fromkeys([primary, backup]):
        provider, model = spec.split(":", 1)
        url, key = _endpoint(provider)
        if not key:
            log(trace_id, {"agent": agent, "model": spec, "error": "API key missing"})
            continue
        body = {"model": model, "messages": messages, "temperature": 0}
        if tools:
            body["tools"] = tools
        for attempt in range(4):
            started = time.time()
            req = urllib.request.Request(url, json.dumps(body).encode(), {
                "Authorization": f"Bearer {key}", "Content-Type": "application/json",
                "User-Agent": "kestrel-ap-desk/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = json.load(r)
                msg = data["choices"][0]["message"]
                log(trace_id, {"agent": agent, "model": spec, "seconds": round(time.time() - started, 2),
                               "usage": data.get("usage"), "messages": messages, "response": msg})
                # Keep tool_calls (and Gemini's thought signature); drop fields Groq rejects on resend.
                return {k: v for k, v in msg.items() if k in ("role", "content", "tool_calls", "extra_content")}
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")[:500]
                last = f"HTTP {e.code}: {detail}"
                log(trace_id, {"agent": agent, "model": spec, "attempt": attempt + 1, "error": last})
                if e.code != 429 and e.code < 500:
                    break
                wait = e.headers.get("retry-after") or 2 ** attempt * 3
                if float(wait) > 60:      # daily quota gone: go to the backup model
                    break
                time.sleep(float(wait))
            except Exception as e:        # timeout, DNS, malformed body
                last = f"{type(e).__name__}: {e}"
                log(trace_id, {"agent": agent, "model": spec, "attempt": attempt + 1, "error": last})
                time.sleep(2 ** attempt)
    raise LLMError(last)


def parse_json(text):
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError("no JSON object in the answer")
    return json.loads(match.group(0))
