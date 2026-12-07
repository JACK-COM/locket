PIECE = locket
VERSION_FILE = src/locket/locket.py
include piece.mk

test: ## | Check the panoply-lib copies and the types, then run tests/ and the install smoke check
	../panoply-lib/sync.sh --check locket
	$(MYPY)
	python3 -m unittest discover -s tests -t .
	python3 src/locket/locket.py selftest
