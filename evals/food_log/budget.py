"""Meter every Chat Completions request, including tool loops and auxiliary calls."""

import json
import math
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass

from aiohttp import ClientError, ClientSession, ClientTimeout, web


@dataclass
class Budget:
    turns: int
    limit: float
    rate: float
    context: int
    spent: float = 0
    reserved: float = 0
    aborted: bool = False

    def __post_init__(self):
        if min(self.turns, self.context) < 1 or any(
            not math.isfinite(x) or x <= 0 for x in (self.rate, self.limit, self.reserve)
        ):
            raise ValueError("Supply positive finite budget bounds")

    @property
    def reserve(self):
        return self.context * self.rate / 1_000_000

    def check(self, turns=0):
        if self.aborted or self.turns < turns or self.spent >= self.limit:
            raise RuntimeError("Run budget exhausted or provider usage unavailable")
        self.turns -= turns

    def hold(self):
        if self.aborted or self.spent + self.reserved + self.reserve > self.limit:
            self.aborted = True
            raise web.HTTPPaymentRequired()
        self.reserved += self.reserve

    def settle(self, tokens):
        if not isinstance(tokens, int) or not 0 < tokens <= self.context:
            self.aborted = True
            raise web.HTTPBadGateway()
        self.reserved -= self.reserve
        self.spent += self.rate * tokens / 1_000_000


def reported_tokens(body, streaming):
    if not streaming:
        return json.loads(body).get("usage", {}).get("total_tokens")
    for line in reversed(body.splitlines()):
        if line.startswith(b"data:") and b'"usage"' in line:
            usage = json.loads(line[5:]).get("usage")
            if usage:
                return usage.get("total_tokens")
    return None


@asynccontextmanager
async def metered(budget, model, endpoint, secret):
    # Custom-provider refs differ in how they replace the bearer header.
    # Scope the local route to this run. Only the parent has the provider credential.
    route = "/" + secrets.token_urlsafe() + "/v1"
    async with ClientSession(timeout=ClientTimeout(total=120)) as client:
        async def forward(request):
            payload = await request.json()
            payload["model"] = model
            payload["n"] = 1
            streaming = payload.get("stream")
            if streaming:
                payload["stream_options"] = {"include_usage": True}
            budget.hold()
            try:
                async with client.post(endpoint + "/chat/completions", json=payload,
                                       headers={"Authorization": "Bearer " + secret},
                                       allow_redirects=False) as response:
                    if response.status != 200:
                        budget.aborted = True
                        raise web.HTTPBadGateway()
                    data = await response.read()
                    budget.settle(reported_tokens(data, streaming))
                    return web.Response(body=data, content_type=response.content_type)
            except (ClientError, TimeoutError, ValueError, AttributeError):
                budget.aborted = True
                raise web.HTTPBadGateway() from None

        app = web.Application(client_max_size=64 * 1024**2)
        app.router.add_post(route + "/chat/completions", forward)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            yield f"http://127.0.0.1:{runner.addresses[0][1]}{route}", "local-only"
        finally:
            await runner.cleanup()
