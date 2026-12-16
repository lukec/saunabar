PYTHON ?= /usr/bin/python3
VERSION := 1.1.0

.PHONY: test check install package

test:
	$(PYTHON) -B -m unittest discover

check: test
	$(PYTHON) -B install.py --check-build

install:
	$(PYTHON) -B install.py

package: check
	mkdir -p dist
	git archive --format=zip --prefix=SaunaBar-$(VERSION)/ --output=dist/SaunaBar-$(VERSION).zip HEAD
	shasum -a 256 dist/SaunaBar-$(VERSION).zip
