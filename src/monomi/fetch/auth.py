from __future__ import annotations

import asyncio
import subprocess


async def read_cli_token(command: list[str], *, env: dict[str, str], timeout: float) -> str | None:
    def run() -> str:
        result = subprocess.run(
            command,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
            encoding="ascii",
        )
        return result.stdout.strip()

    try:
        token = await asyncio.to_thread(run)
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None
    return token if token and token.isprintable() else None
