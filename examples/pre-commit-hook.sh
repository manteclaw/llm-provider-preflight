#!/bin/sh
# .git/hooks/pre-commit — block the commit when a required LLM provider is
# down. Install: cp examples/pre-commit-hook.sh .git/hooks/pre-commit
#              chmod +x .git/hooks/pre-commit
# Keys must already be exported in your shell environment.
exec python3 "$(dirname "$0")/../../preflight.py" --config providers.json --require
