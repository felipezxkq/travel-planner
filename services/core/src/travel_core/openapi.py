"""Print this service's OpenAPI document: `python -m travel_core.openapi > openapi.json`.

The frontend generates its TypeScript types from the committed file; a test fails if the file is
out of date, so the frontend/backend contract cannot drift unnoticed.
"""

import json
import sys

from travel_core.api import create_app
from travel_core.config import Settings


def build_openapi() -> dict[str, object]:
    return create_app(settings=Settings()).openapi()


def render() -> str:
    return json.dumps(build_openapi(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    sys.stdout.write(render())
