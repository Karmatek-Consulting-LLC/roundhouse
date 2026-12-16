"""Server-wide call budget: one rate limit / concurrency cap shared by every
primitive and caller of a server (on top of any per-primitive limits)."""
import asyncio

import pytest

from app.services import codegen
from app.services.spec import ServerSpec

TOOLS = [
    {"kind": "tool", "name": "a", "code": "return 1"},
    {"kind": "tool", "name": "b", "code": "return 2"},
]


def test_spec_roundtrip_and_unlimited_normalisation():
    out = ServerSpec.from_dict(ServerSpec(name="s", rate_limit_rpm=120, max_concurrent=4).to_dict())
    assert (out.rate_limit_rpm, out.max_concurrent) == (120, 4)
    # Missing, zero, negative or junk all mean unlimited.
    for raw in (None, 0, -5, "nope"):
        out = ServerSpec.from_dict({"name": "s", "rate_limit_rpm": raw, "max_concurrent": raw})
        assert (out.rate_limit_rpm, out.max_concurrent) == (None, None)


def test_server_limits_emitted_for_structured_and_proxy():
    structured = codegen.generate_server_py(
        ServerSpec(name="s", primitives=TOOLS, rate_limit_rpm=120), format_output=False
    )
    compile(structured, "<gen>", "exec")
    assert "_SERVER_LIMITS = {'rate_limit_rpm': 120, 'max_concurrent': None}" in structured

    proxy = codegen.generate_proxy_py(
        ServerSpec(name="r", mode="remote", remote_url="https://x/mcp", max_concurrent=3),
        format_output=False,
    )
    compile(proxy, "<gen>", "exec")
    assert "_SERVER_LIMITS = {'rate_limit_rpm': None, 'max_concurrent': 3}" in proxy


# ---- Runtime: drive the generated middleware (needs fastmcp) ----

def _middleware(**limits):
    pytest.importorskip("fastmcp")
    ns: dict = {"__name__": "rh_limits_test"}
    exec(compile(codegen.generate_server_py(ServerSpec(name="s", primitives=TOOLS, **limits),
                                            format_output=False), "<gen>", "exec"), ns)
    ns["_INGEST_ENABLED"] = False
    return ns["_PlatformMiddleware"]()


async def _call(mw, name, call_next=None):
    async def ok(_ctx):
        return "ok"
    try:
        return await mw._invoke("tool", name, {}, None, call_next or ok)
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"


def test_rate_limit_is_shared_across_tools():
    mw = _middleware(rate_limit_rpm=2)

    async def run():
        return [await _call(mw, n) for n in ("a", "b", "a", "b")]

    out = asyncio.run(run())
    assert out[:2] == ["ok", "ok"]
    assert all("Server rate limit exceeded (2 calls/min)" in r for r in out[2:])


def test_unlimited_by_default():
    mw = _middleware()

    async def run():
        return [await _call(mw, n) for n in ("a", "b") * 50]

    assert set(asyncio.run(run())) == {"ok"}


def test_concurrency_cap_is_shared_and_released():
    mw = _middleware(max_concurrent=1)

    async def run():
        gate = asyncio.Event()

        async def slow(_ctx):
            await gate.wait()
            return "slow-ok"

        first = asyncio.create_task(_call(mw, "a", slow))
        await asyncio.sleep(0)  # let the first call take the slot
        blocked = await _call(mw, "b")
        gate.set()
        return await first, blocked, await _call(mw, "b")

    first, blocked, after = asyncio.run(run())
    assert first == "slow-ok"
    assert "Server concurrency cap reached" in blocked
    assert after == "ok"  # slot released once the first call finished
