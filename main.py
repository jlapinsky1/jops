"""Run JOPS. The host injects JOPS_BOOTSTRAP_KEY. No .env is written."""

import os
import uvicorn

from fleet.api import build_default_app


def main() -> None:
    if not os.environ.get("JOPS_BOOTSTRAP_KEY"):
        raise SystemExit("JOPS_BOOTSTRAP_KEY is required and is not stored by this process.")
    uvicorn.run(build_default_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8787")))


if __name__ == "__main__":
    main()
