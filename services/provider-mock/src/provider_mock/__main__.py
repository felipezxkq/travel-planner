"""Entry point: ``python -m provider_mock`` serves the contract and the control API."""

from __future__ import annotations

import asyncio
import logging

from provider_mock.config import Settings
from provider_mock.server import MockRunner


def main() -> None:
    settings = Settings()
    logging.basicConfig(
        level=settings.mock_log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("provider_mock").info(
        "provider mock starting host=%s public_port=%d control_port=%d db=%s callers=%d",
        settings.mock_host,
        settings.mock_public_port,
        settings.mock_control_port,
        settings.mock_db_path,
        len(settings.tokens()),
    )
    runner = MockRunner(settings)
    asyncio.run(runner.serve())


if __name__ == "__main__":
    main()
