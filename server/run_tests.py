#!/usr/bin/env python3
"""
Cross-platform test runner for the Prisma crew backend.

Usage (from repo root or server/):
    python server/run_tests.py
    python run_tests.py

No Postgres, Redis, or GCS required — uses SQLite in-memory and mocked Redis GEO.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> int:
    server_dir = Path(__file__).resolve().parent
    prisma_dir = server_dir / "prisma"
    os.chdir(prisma_dir)
    if str(prisma_dir) not in sys.path:
        sys.path.insert(0, str(prisma_dir))

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "prisma.settings_test")
    os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key-not-for-production")

    import django
    from django.core.management import execute_from_command_line

    django.setup()
    args = ["manage.py", "test", "main.tests", "--verbosity=1"]
    if len(sys.argv) > 1:
        # Allow: python run_tests.py main.tests.test_redis_geo
        args = ["manage.py", "test", *sys.argv[1:], "--verbosity=1"]
    execute_from_command_line(args)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # pragma: no cover - runner safety net
        print(f"Test runner failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
