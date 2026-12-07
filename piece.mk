# GENERATED from panoply-lib/piece.mk (e7aae81) by sync.sh: edit the source and rerun sync.sh, never this copy.
# The targets every Panoply piece's makefile shares. A piece sets PIECE and VERSION_FILE,
# includes this file, then adds its own `test`; sync.sh stamps a copy into each piece, so a
# piece builds without panoply-lib beside it.
.PHONY: help test typecheck version version-patch version-minor version-major _bump-version
.SILENT:
.DEFAULT_GOAL := help

# Pinned, so a mypy release never fails a commit the code did not change.
MYPY ?= uvx --quiet --from mypy==2.4.1 mypy

help: ## | List all available commands
	echo "Available commands in this makefile"
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	| sed -n 's/^\(.*\): \(.*\)##\(.*\)/\1\3/p' \
	| column -t -s '|'

typecheck: ## | Type-check the source as Python 3.11 reads it ([tool.mypy] in pyproject.toml)
	$(MYPY)

version-patch: ## | Release the next PATCH version: stamp, test, tag, push, move the formula
	@$(MAKE) _bump-version BUMP=patch

version-minor: ## | Release the next MINOR version: stamp, test, tag, push, move the formula
	@$(MAKE) _bump-version BUMP=minor

version-major: ## | Release the next MAJOR version: stamp, test, tag, push, move the formula
	@$(MAKE) _bump-version BUMP=major

version: version-patch ## | Alias for version-patch (the common release)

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
