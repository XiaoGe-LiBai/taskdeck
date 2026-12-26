"""Export FastAPI OpenAPI 3.1 schema to backend/openapi.json for openapi-ts codegen."""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

from app.main import create_app  # noqa: E402


def main() -> None:
    app = create_app()
    schema = app.openapi()
    out_path = BACKEND_DIR / "openapi.json"
    out_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Exported OpenAPI schema ({len(schema.get('paths', {}))} paths) -> {out_path}")


if __name__ == "__main__":
    main()
