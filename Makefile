PYTHON ?= /usr/bin/python3
VERSION := 1.3.0

.PHONY: test check install package homekit homekit-check homekit-off

test:
	$(PYTHON) -B -m unittest discover

check: test
	$(PYTHON) -B install.py --check-build

install:
	$(PYTHON) -B install.py

homekit: install
	$(PYTHON) -B homekit/setup.py

homekit-check:
	$(PYTHON) -B homekit/check.py

homekit-off:
	$(PYTHON) -B homekit/setup.py --disable

package: check
	mkdir -p dist
	git archive --format=zip --prefix=SaunaBar-$(VERSION)/ --output=dist/SaunaBar-$(VERSION).zip HEAD
	shasum -a 256 dist/SaunaBar-$(VERSION).zip
