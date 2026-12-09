# A FastMCP munkamenet-kezelője folyamatonként egyszer indítható: egy közös tesztkliens az egész futásra
# (tests/test_webui.py, tests/test_rendbetetel.py).
import pytest as _pytest


@_pytest.fixture(scope="session")
def app_kliens():
    from starlette.testclient import TestClient
    import server
    with TestClient(server.mcp.streamable_http_app(), base_url="https://biomed.example") as c:
        yield c
