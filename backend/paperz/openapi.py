"""Dump the OpenAPI schema: ``python -m paperz.openapi [output.json]``.

The committed ``backend/openapi.json`` is the API contract; CI fails if it drifts from the code.
"""

import json
import sys
from pathlib import Path

from paperz.main import create_app


def main() -> None:
    schema = create_app().openapi()
    text = json.dumps(schema, indent=2, sort_keys=True) + "\n"
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
