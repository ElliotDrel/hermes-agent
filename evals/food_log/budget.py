"""Meter every Chat Completions request, including tool loops and auxiliary calls."""

import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from aiohttp import ClientError, ClientSession, ClientTimeout, web


@dataclass
class Budget:
    turns: int
    limit: Decimal
    rate: Decimal
    context: int
    spent: Decimal = field(default=Decimal(0), init=False)
    reserved: Decimal = field(default=Decimal(0), init=False)
    aborted: bool = field(default=False, init=False)

    def __post_init__(self):
        try:
            self.limit = Decimal(str(self.limit))
            self.rate = Decimal(str(self.rate))
        except InvalidOperation:
            raise ValueError("Supply numeric budget bounds") from None
        if min(self.turns, self.context) < 1 or any(
            not x.is_finite() or x <= 0 for x in (self.rate, self.limit)
        ):
            raise ValueError("Supply positive finite budget bounds")

    @property
    def reserve(self):
        return self.context * self.rate / 1_000_000

    def check(self, turns=0):
        if self.aborted or self.turns < turns:
            raise RuntimeError("Run budget exhausted or provider usage unavailable")
        self.turns -= turns

    def hold(self):
        if self.aborted or self.spent + self.reserved + self.reserve > self.limit:
            self.aborted = True
            raise web.HTTPPaymentRequired()
        self.reserved += self.reserve

    def settle(self, tokens):
        if type(tokens) is not int or not 0 < tokens <= self.context or self.reserved < self.reserve:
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
            payload.pop("best_of", None)
            streaming = payload.get("stream")
            if streaming:
                payload["stream_options"] = {"include_usage": True}
            budget.hold()
            try:
                async with client.post(endpoint + "/chat/completions", json=payload,
                                       headers={"Authorization": "Bearer " + secret},
                                       allow_redirects=False) as response:
                    if streaming and response.status in (400, 422):
                        budget.aborted = True
                        raise web.HTTPBadGateway(reason="Streaming provider must accept include_usage")
                    if response.status != 200:
                        budget.aborted = True
                        raise web.HTTPBadGateway()
                    data = await response.read()
                    budget.settle(reported_tokens(data, streaming))
                    return web.Response(body=data, content_type=response.content_type)
            except asyncio.CancelledError:
                budget.aborted = True
                raise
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
