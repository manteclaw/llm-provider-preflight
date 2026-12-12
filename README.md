# llm-provider-preflight

**Your pipeline assumes the LLM provider still works. Spend five seconds checking before the run, not fifty minutes debugging after it.**

Deploys, batch jobs, mining runs, content pipelines — all of them discover
a dead provider the same way: mid-run, after the expensive part has
started. The gateway went down, the key was rotated, the model quietly lost
all its provider capacity. Every one of those failures was knowable
*before* the run, with one tiny real call.

`preflight.py` is that call, as a gate:

- Probes **only your configured chain** — the providers and models your
  pipeline actually uses, from a small JSON config.
- One minimal chat completion per provider (`max_tokens: 1`).
- Reports per-provider pass/fail **with the failure class**, so "down"
  arrives pre-diagnosed:

| class | meaning |
|---|---|
| `ok` | probe call succeeded |
| `missing_key` | the named environment variable is not set — no request was made |
| `auth` | 401/403 — key rejected or not permitted for that model |
| `not_found` | 404 — model or endpoint gone |
| `no_capacity` | 503 with a `no_capacity` error — gateway up, model has zero provider capacity right now |
| `upstream` | other 502/503/504 |
| `timeout` / `network` | never got an HTTP answer |
| `bad_response` | 200 without `choices` — not a working chat endpoint |

- **The exit code is the deliverable.** `0` = proceed, `1` = do not
  proceed, `2` = config error. Wire it into a deploy script, a pre-commit
  hook, or CI and the gate enforces itself.

## Modes

```bash
python3 preflight.py --config providers.json            # --require (default):
                                                         # every required provider must pass
python3 preflight.py --config providers.json --any       # at least one provider must pass
python3 preflight.py --config providers.json --json      # machine-readable verdict
```

Providers default to `required: true`; mark fallbacks `"required": false`
so a dead fallback warns in the report without blocking the run.

## Keys: environment only, full stop

The config names the environment variable (`api_key_env`); the value is
read from the process environment at probe time. This tool **never reads a
.env file**, never accepts a key in the config, and never prints one. That
is a deliberate design rule, not an oversight: a preflight tool that parses
credential files teaches exactly the habit that gets keys leaked. Export
the keys in your shell or CI secret store (see `examples/github-actions.yml`)
and the tool finds them there.

## Config

```json
{
  "providers": [
    {"name": "primary",  "base_url": "https://api.example.com/v1",
     "model": "example-model-large", "api_key_env": "PRIMARY_LLM_API_KEY", "required": true},
    {"name": "fallback", "base_url": "https://gateway.example.com/v1",
     "model": "example-model-small", "api_key_env": "FALLBACK_LLM_API_KEY", "required": false}
  ]
}
```

Any OpenAI-compatible `/chat/completions` endpoint works. Stdlib only,
Python 3.9+.

## Wiring it in

- **Pre-commit:** `examples/pre-commit-hook.sh` — copy into `.git/hooks/`,
  and a commit made while a required provider is down simply doesn't land.
- **CI:** `examples/github-actions.yml` — the deploy job's first step is
  the preflight; a failure stops the workflow before anything ships.
- **Shell pipelines:** `python3 preflight.py --config providers.json && ./run-the-expensive-thing.sh`

## Tests

```bash
python3 -m unittest discover -s tests
```

The suite stands up a real local mock provider (an HTTP server on an
ephemeral port) that answers by model name — working, `no_capacity`,
auth-gated, unknown — and drives the probe through its actual transport,
including the environment-only key contract: missing key fails as
`missing_key` before any request; the right key passes; the wrong key
classifies as `auth`.

## How this differs from its neighbours

`provider-capacity-probe` (same author) sweeps a gateway's *entire catalog*
to classify per-model capacity — a diagnostic you run when something
already smells wrong. This preflight is the opposite shape: only *your*
providers, run *before* the work, with an exit code as the product.
`api-key-liveness-checker` is about key rotation hygiene. Different layer,
different moment.

## License

MIT — see `LICENSE`.
