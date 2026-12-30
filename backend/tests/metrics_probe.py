import asyncio
import socket

import httpx
from prometheus_client import REGISTRY


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


async def scrape(port: int, seconds: float = 15) -> str:
    async with asyncio.timeout(seconds), httpx.AsyncClient() as client:
        while True:
            try:
                response = await client.get(f"http://127.0.0.1:{port}/metrics")
            except httpx.ConnectError:
                await asyncio.sleep(0.1)
                continue
            response.raise_for_status()
            return response.text


async def scrape_until(port: int, expected: str, seconds: float = 15) -> str:
    async with asyncio.timeout(seconds):
        while True:
            body = await scrape(port)
            if expected in body:
                return body
            await asyncio.sleep(0.1)
