import time

import pytest

from gatey.errors import ProviderError
from gatey.providers.fake import FakeProvider
from tests.helpers import req

pytestmark = pytest.mark.anyio


async def test_echo_replies_and_counts_words():
    resp = await FakeProvider().complete(req("hi there"), "echo")
    assert resp.content == "fake reply to: hi there"
    assert resp.usage.prompt_tokens == 2
    assert resp.usage.completion_tokens == 5
    assert resp.finish_reason == "stop"


async def test_error500_is_retryable():
    with pytest.raises(ProviderError) as e:
        await FakeProvider().complete(req("x"), "error500")
    assert e.value.status == 500
    assert e.value.retryable is True


async def test_rate429_has_retry_after():
    with pytest.raises(ProviderError) as e:
        await FakeProvider().complete(req("x"), "rate429")
    assert e.value.status == 429
    assert e.value.retry_after == 1.0


async def test_garbage_returns_replacement_chars():
    resp = await FakeProvider().complete(req("x"), "garbage")
    assert resp.content == "�" * 20


async def test_stream_echo_ends_with_stop_and_usage():
    chunks = [c async for c in FakeProvider().stream(req("hi there"), "echo")]
    assert "".join(c.delta for c in chunks) == "fake reply to: hi there"
    assert chunks[-1].finish_reason == "stop"
    assert chunks[-1].usage is not None
    assert chunks[-1].usage.completion_tokens == 5


async def test_stream_cut_raises_after_two_chunks():
    got = []
    with pytest.raises(ProviderError) as e:
        async for c in FakeProvider().stream(req("hi there"), "stream_cut"):
            got.append(c)
    assert len(got) == 2
    assert e.value.status == 502


async def test_slow_waits():
    t = time.monotonic()
    await FakeProvider(slow_s=0.05).complete(req("x"), "slow")
    assert time.monotonic() - t >= 0.05
