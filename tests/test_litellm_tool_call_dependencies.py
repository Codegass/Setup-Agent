"""A tool-using model call works in an environment built from SAG's own lock.

litellm 1.106.2's ``completion()`` imports its MCP handler whenever ``tools``
is passed (``litellm/main.py``, ``skip_mcp_handler``), and that handler imports
the ``mcp`` package, which litellm declares only under its ``mcp`` and
``proxy`` extras. With plain ``litellm`` in the dependencies every native
executor turn aborted with ``No module named 'mcp'`` before any request left
the process (2026-11-10 benchmark regression). The other litellm tests replace
``litellm.completion`` with a fake, so none of them reaches that import.

This test makes the real call against a port nothing listens on: it needs no
network and no API key, and it must fail at the transport, not at an import.
"""

import socket

import litellm
import pytest

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "noop",
            "description": "A tool the model never gets to call.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]


@pytest.fixture
def refused_api_base():
    # A port the OS just handed out and took back: a connect is refused at once.
    # (Holding it bound without listening does not work: macOS drops the SYN and
    # the connect only times out.)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"


def _exception_chain(exc):
    seen = []
    while exc is not None and exc not in seen:
        seen.append(exc)
        exc = exc.__cause__ or exc.__context__
    return seen


def test_completion_with_tools_fails_at_the_transport_not_at_an_import(
    refused_api_base, monkeypatch
):
    # A proxy would turn the refused connect into a proxy response.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)

    with pytest.raises(Exception) as raised:
        litellm.completion(
            model="openai/sag-dependency-probe",
            messages=[{"role": "user", "content": "hello"}],
            tools=TOOLS,
            api_base=refused_api_base,
            api_key="not-a-real-key",
            timeout=10,
            num_retries=0,
            max_retries=0,
        )

    chain = _exception_chain(raised.value)
    assert not any(isinstance(exc, ImportError) for exc in chain), (
        "litellm.completion(tools=...) failed on an import before reaching the transport: "
        f"{type(raised.value).__name__}: {raised.value}"
    )
    assert any(isinstance(exc, ConnectionError) for exc in chain), (
        "expected the refused connection in the exception chain, got "
        + " <- ".join(f"{type(exc).__name__}: {exc}" for exc in chain)
    )
