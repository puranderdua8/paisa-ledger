import psycopg
import pytest

from app import __version__


@pytest.mark.req("G2")
async def test_healthz_reports_ok_and_version(client):
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": __version__}
    assert r.headers["X-Request-Id"]


@pytest.mark.req("A2")
async def test_unknown_route_uses_standard_error_shape(client):
    r = await client.get("/does-not-exist", headers={"X-Request-Id": "req-123"})
    assert r.status_code == 404
    assert r.json() == {"code": "NOT_FOUND", "message": "Not Found", "request_id": "req-123"}


@pytest.mark.req("G1")
def test_postgres_is_15_or_later():
    import os

    with psycopg.connect(os.environ["OWNER_DATABASE_URL"]) as conn:
        version_num = conn.execute("SHOW server_version_num").fetchone()[0]
    assert int(version_num) >= 150000
