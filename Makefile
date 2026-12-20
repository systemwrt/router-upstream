.PHONY: test check

test:
	python3 -m unittest discover -s tests -v

check: test
	python3 sync/upstream-sync --help >/dev/null
	python3 cross/verify-toolchain --help >/dev/null
	bash cross/verify-ax23v-build --help >/dev/null
	python3 -m py_compile bot/detect.py bot/create_pr.py
	python3 -c "import json; json.load(open('bot/components.json'))"
