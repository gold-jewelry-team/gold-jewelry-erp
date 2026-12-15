from fastapi.testclient import TestClient

from app.main import app


def test_pwa_manifest_is_public_and_installable():
    response = TestClient(app).get("/manifest.webmanifest")
    assert response.status_code == 200
    manifest = response.json()
    assert manifest["name"] == "黃金珠寶 ERP"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["icons"][0]["src"] == "/pwa-icon.svg"


def test_pwa_service_worker_is_public_and_not_cacheable_by_http_cache():
    response = TestClient(app).get("/service-worker.js")
    assert response.status_code == 200
    assert response.headers["service-worker-allowed"] == "/"
    assert "no-cache" in response.headers["cache-control"]
    assert "request.mode === \"navigate\"" in response.text


def test_pwa_only_caches_public_static_assets_and_never_intercepts_business_api():
    response = TestClient(app).get("/service-worker.js")
    source = response.text
    assert '"/manifest.webmanifest"' in source
    assert '"/pwa.js"' in source
    assert '"/theme.css"' in source
    assert 'if (request.method !== "GET") return;' in source
    assert 'if (request.mode === \"navigate\")' in source
    assert "const cacheablePaths = new Set([" in source
    assert '"/companies/"' not in source


def test_pwa_offline_page_is_public_and_does_not_claim_offline_transactions():
    response = TestClient(app).get("/offline")
    assert response.status_code == 200
    assert "目前沒有網路連線" in response.text
    assert "離線時不會建立、修改或暫存庫存及財務交易" in response.text


def test_pwa_assets_are_linked_from_existing_workspaces():
    client = TestClient(app)
    for path in (
        "/login", "/employee", "/employee/catalog", "/employee/sales",
        "/employee/purchases", "/employee/customer-orders", "/app",
        "/banking", "/reports", "/gold-material", "/role-management",
        "/member-management",
    ):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)
        assert 'rel="manifest"' in response.text, path
        assert 'src="/pwa.js"' in response.text, path
