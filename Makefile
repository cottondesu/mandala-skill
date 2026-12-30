.PHONY: build check test release-check eval-live cli-compat cli-compat-051 cli-compat-052

build:
	python3 scripts/build.py

check:
	python3 scripts/validate.py

test:
	python3 -m unittest discover -s tests -p 'test_*.py'

release-check:
	$(MAKE) build
	$(MAKE) check
	$(MAKE) test
	python3 scripts/release_check.py

# Live agents run only when invoked explicitly; never part of check, test, release-check, or CI.
AGENT ?= codex
SUITE ?= release

# Values reach Python through exported environment variables, never through shell parsing.
eval-live: export EVAL_LIVE_AGENT = $(AGENT)
eval-live: export EVAL_LIVE_SUITE = $(SUITE)
eval-live:
	$(MAKE) build
	python3 scripts/eval_live.py --agent "$$EVAL_LIVE_AGENT" --suite "$$EVAL_LIVE_SUITE"

# Real-CLI compatibility runs only when invoked; it uses an installed CLI and never installs one.
MANDALA ?= mandala

cli-compat: export CLI_COMPAT_MANDALA = $(MANDALA)
cli-compat:
	python3 scripts/check_cli_compat.py --mandala "$$CLI_COMPAT_MANDALA"

# Same cases against the current tested Skill baseline; the default target above keeps the prior contract.
cli-compat-051: export CLI_COMPAT_MANDALA = $(MANDALA)
cli-compat-051:
	python3 scripts/check_cli_compat.py --mandala "$$CLI_COMPAT_MANDALA" --expected-version v0.5.1

# v0.5.2 adds C15/C16 (clean keeps the boundary; project trust refusals) on top of C01-C14.
cli-compat-052: export CLI_COMPAT_MANDALA = $(MANDALA)
cli-compat-052:
	python3 scripts/check_cli_compat.py --mandala "$$CLI_COMPAT_MANDALA" --expected-version v0.5.2
