import os

import pytest
import asyncio

# Tests assert the JARVIS palette; never let this machine's settings.theme (or a stray env var) change it. Skin tests start their own interpreter with JARVIS_THEME set.
os.environ["JARVIS_THEME"] = "jarvis"


@pytest.fixture(scope="session", autouse=True)
def _local_core_json():
    """config/core.json is per-machine and gitignored; a fresh clone has only core.default.json."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "utils"))
    from clLocalConfig import ensure_core
    ensure_core()


from unittest.mock import AsyncMock, MagicMock

@pytest.fixture
def mock_mqtt(mocker):
    """
    Globally mocks aiomqtt.Client to prevent real network calls.
    Returns the AsyncMock instance representing the client context.
    """
    mock_client_class = mocker.patch("aiomqtt.Client")
    mock_client_instance = AsyncMock()
    
    mock_client_class.return_value.__aenter__.return_value = mock_client_instance
    return mock_client_instance

@pytest.fixture
def message_stream():
    """Helper to simulate an incoming stream of MQTT messages, then cleanly exit."""
    def _create_stream(messages: list):
        async def async_generator():
            for topic, payload in messages:
                msg = MagicMock()
                msg.topic.value = topic
                msg.payload.decode.return_value = payload
                yield msg
            
            raise asyncio.CancelledError()
            
        return async_generator()
    return _create_stream