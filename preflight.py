#!/usr/bin/env python3
"""preflight.py — test your LLM providers before the run that depends on them.

Every LLM pipeline silently assumes its providers still work: the gateway
is up, the key is valid, the model still has capacity. When that assumption
is wrong, you find out mid-deploy, mid-batch, mid-commit — at the most
expensive moment. This preflight makes the discovery cost five seconds:
one minimal real call per configured provider, a per-provider verdict with
the failure class, and an exit code a pipeline can gate on.

  exit 0   the gate passed (see modes)
  exit 1   the gate failed — do not proceed
  exit 2   config/usage error

Modes:
  --require   (default) every provider marked required must pass
  --any       at least one configured provider must pass

Config (JSON):

  {
    "providers": [
      {
        "name": "primary",
        "base_url": "https://api.example.com/v1",
        "model": "some-model",
        "api_key_env": "PRIMARY_API_KEY",
        "required": true
      }
    ]
  }

KEYS COME FROM THE ENVIRONMENT ONLY. The config names the environment
variable (api_key_env); the value is read from os.environ at probe time.
This tool never reads a .env file, never reads keys from the config, and
never prints a key. If the named variable is unset, the provider fails
with class "missing_key" before any request is made.

Failure classes: ok, missing_key, auth (401/403), not_found (404),
no_capacity (503 carrying a no_capacity error), upstream (other 502/503/
504), http_<code>, timeout, network, bad_response (200 without choices).

Usage:
  python3 preflight.py --config providers.json [--any] [--json] [--timeout 15]

Wire it into a deploy script, a pre-commit hook, or CI and let the exit
code do the talking — see examples/.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

USER_AGENT = "llm-provider-preflight/1.0"
DEFAULT_TIMEOUT = 15


def http_post(url, headers, payload, timeout):
    """Default transport. Returns (status, body_text); raises on transport
    failure (timeout, DNS, refused) so the caller can classify it."""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT,
                 **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if exc.fp is not None else ""
        return exc.code, body


def classify(status, body):
    """Map an HTTP result to (ok, failure_class, detail)."""
    if status == 200:
        try:
            data = json.loads(body)
        except ValueError:
            return False, "bad_response", "200 but body is not JSON"
        if isinstance(data, dict) and data.get("choices"):
            return True, "ok", "probe call succeeded"
        return False, "bad_response", "200 but no choices in response"
    if status in (401, 403):
        return False, "auth", f"HTTP {status} — key rejected or not permitted"
    if status == 404:
        return False, "not_found", "HTTP 404 — model or endpoint not found"
    if status == 503 and "no_capacity" in body:
        return False, "no_capacity", "HTTP 503 no_capacity — gateway up, model has no provider capacity"
    if status in (502, 503, 504):
        return False, "upstream", f"HTTP {status} — upstream unavailable/error"
    return False, f"http_{status}", f"HTTP {status}"


def probe_provider(provider, post=http_post, timeout=DEFAULT_TIMEOUT,
                   environ=None):
    """Probe one provider. Returns a result dict; never raises."""
    environ = os.environ if environ is None else environ
    name = provider.get("name", "?")
    result = {
        "name": name,
        "model": provider.get("model"),
        "required": bool(provider.get("required", True)),
        "ok": False,
        "class": None,
        "detail": None,
    }

    base_url = str(provider.get("base_url", "")).rstrip("/")
    model = provider.get("model")
    if not base_url or not model:
        result["class"] = "config"
        result["detail"] = "base_url and model are both required"
        return result

    headers = {}
    key_env = provider.get("api_key_env")
    if key_env:
        key = environ.get(key_env)
        if not key:
            result["class"] = "missing_key"
            result["detail"] = f"environment variable {key_env} is not set"
            return result
        headers["Authorization"] = f"Bearer {key}"

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
    }
    try:
        status, body = post(base_url + "/chat/completions", headers, payload,
                            provider.get("timeout_seconds", timeout))
    except Exception as exc:
        text = str(exc).lower()
        result["class"] = "timeout" if "timed out" in text or "timeout" in text else "network"
        result["detail"] = f"transport failure: {exc}"
        return result

    ok, failure_class, detail = classify(status, body)
    result["ok"] = ok
    result["class"] = failure_class
    result["detail"] = detail
    return result


def run_preflight(config, mode="require", post=http_post,
                  timeout=DEFAULT_TIMEOUT, environ=None):
    """Probe all providers. Returns (results, exit_code)."""
    providers = config.get("providers", [])
    results = [probe_provider(p, post=post, timeout=timeout, environ=environ)
               for p in providers]
    if not results:
        return results, 2
    if mode == "any":
        return results, 0 if any(r["ok"] for r in results) else 1
    required = [r for r in results if r["required"]]
    return results, 0 if all(r["ok"] for r in required) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Preflight-probe your configured LLM providers; exit 1 blocks the run."
    )
    parser.add_argument("--config", required=True, help="JSON config with a 'providers' list")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--require", action="store_true",
                      help="every required provider must pass (default)")
    mode.add_argument("--any", action="store_true",
                      help="at least one provider must pass")
    parser.add_argument("--json", action="store_true", help="print the verdict as JSON")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    try:
        with open(args.config, "r", encoding="utf-8") as fh:
            config = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    if not config.get("providers"):
        print("config error: no 'providers' entries", file=sys.stderr)
        return 2

    results, code = run_preflight(
        config, mode="any" if args.any else "require", timeout=args.timeout)

    if args.json:
        print(json.dumps({"exit_code": code, "providers": results}, indent=2))
    else:
        for r in results:
            mark = "PASS" if r["ok"] else "FAIL"
            req = "required" if r["required"] else "optional"
            print(f"[{mark}] {r['name']} ({r['model']}, {req}) — {r['class']}: {r['detail']}")
        print("preflight " + ("passed" if code == 0 else "FAILED — do not proceed"))
    return code


if __name__ == "__main__":
    sys.exit(main())
