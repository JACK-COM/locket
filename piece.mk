# GENERATED from panoply-lib/piece.mk (7b39df9) by sync.sh: edit the source and rerun sync.sh, never this copy.
# The targets every Panoply piece's makefile shares. A piece sets PIECE and VERSION_FILE,
# includes this file, then adds its own `test`; sync.sh stamps a copy into each piece, so a
# piece builds without panoply-lib beside it.
.PHONY: help test typecheck lint lint-debt version version-patch version-minor version-major _bump-version
.SILENT:
.DEFAULT_GOAL := help

# Pinned, so a mypy or ruff release never fails a commit the code did not change. Every
# piece requires Python 3.11 or later (pyproject.toml), which ruff reads as the target.
MYPY ?= uvx --quiet --from mypy==2.4.1 mypy
RUFF ?= uvx --quiet --from ruff==0.17.6 ruff
# Pyflakes (unused and undefined names), bugbear (likely bugs), a complexity ceiling, imports
# below code (ruff already allows those after a sys.path change), BLE001 (a blind `except
# Exception`: narrow it to what the code expects, or mark it with the reason nothing narrower
# holds), and RUF100: a `# noqa` that suppresses nothing fails, so a mark left after its
# finding goes never hides the next one.
# A function over the ceiling carries `# noqa: C901` until it is split, so the debt stays
# countable (`make lint-debt`); lower the ceiling as the marks go. No other linter runs, so a
# mark naming a rule not selected here is dead and RUF100 says so.
LINT_RULES ?= F,B,BLE001,C901,E402,RUF100
LINT_COMPLEXITY ?= 20
LINT_PATHS ?= src tests

help: ## | List all available commands
	echo "Available commands in this makefile"
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	| sed -n 's/^\(.*\): \(.*\)##\(.*\)/\1\3/p' \
	| column -t -s '|'

typecheck: ## | Type-check the source as Python 3.11 reads it ([tool.mypy] in pyproject.toml)
	$(MYPY)

lint: ## | Lint src and tests: unused names, likely bugs, functions over the complexity ceiling, dead noqa marks
	$(RUFF) check --quiet --select $(LINT_RULES) --config lint.mccabe.max-complexity=$(LINT_COMPLEXITY) $(LINT_PATHS)

lint-debt: ## | List every function over the complexity ceiling, marked or not
	$(RUFF) check --select C901 --config lint.mccabe.max-complexity=$(LINT_COMPLEXITY) --ignore-noqa --output-format concise $(LINT_PATHS); [ $$? -le 1 ]   # 1 is findings; 2 is ruff failing

version-patch: ## | Release the next PATCH version: stamp, test, tag, push, move the formula
	@$(MAKE) _bump-version BUMP=patch

version-minor: ## | Release the next MINOR version: stamp, test, tag, push, move the formula
	@$(MAKE) _bump-version BUMP=minor

version-major: ## | Release the next MAJOR version: stamp, test, tag, push, move the formula
	@$(MAKE) _bump-version BUMP=major

version: ## | Alias for version-patch (the common release); refuses V=, which no target reads
	@if [ -n "$(V)" ]; then echo "make: V=$(V) is not read; run version-patch, version-minor or version-major" >&2; exit 2; fi
	@$(MAKE) version-patch

# `__version__` in VERSION_FILE is the one home (pyproject.toml reads it at build time), so
# the next version is computed from it and handed to scripts/release.sh, whose
# panoply-lib/release.sh owns every step after that and refuses a dirty tree or an existing tag.
_bump-version:
	@NEXT=$$(python3 -c "import re,sys; \
		v=re.search(r'^__version__ = \"(\d+)\.(\d+)\.(\d+)\"', open('$(VERSION_FILE)').read(), re.M); \
		M,m,p=map(int,v.groups()); \
		print({'major':f'{M+1}.0.0','minor':f'{M}.{m+1}.0','patch':f'{M}.{m}.{p+1}'}['$(BUMP)'])") && \
		echo "--- Releasing $(PIECE) $$NEXT ($(BUMP)) ---" && \
		scripts/release.sh "$$NEXT"
