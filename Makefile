# Prisma crew — common developer commands
.PHONY: test install-test

install-test:
	pip install -r server/requirements-dev.txt

test:
	python3 server/run_tests.py || python server/run_tests.py
