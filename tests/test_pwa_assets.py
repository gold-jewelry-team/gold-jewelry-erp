from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


STATIC_DIR = Path(__file__).parents[1] / "app" / "static"


def test_pwa_manifest_is_public_and_installable():
    response = TestClient(app).get("/manifest.webmanifest")
    assert response.status_code == 200
    manifest = response.json()
    assert manifest["name"] == "黃金珠寶 ERP"
    assert manifest["start_url"] == "/app"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert {icon["sizes"] for icon in manifest["icons"]} >= {"192x192", "512x512", "any"}
    assert all(icon["src"].startswith("/pwa-icon") for icon in manifest["icons"])


def test_quote_only_pwa_manifest_starts_directly_at_quote_workspace():
    response = TestClient(app).get("/employee/quote/manifest.webmanifest")
    assert response.status_code == 200
    manifest = response.json()
    assert manifest["name"] == "銀樓快速報價"
    assert manifest["short_name"] == "快速報價"
    assert manifest["id"] == "/employee/quote"
    assert manifest["start_url"] == "/employee/quote"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert {icon["sizes"] for icon in manifest["icons"]} >= {"192x192", "512x512"}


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
    assert '"/pwa-icon-192.png"' in source
    assert '"/pwa-icon-512.png"' in source
    assert 'if (request.method !== "GET") return;' in source
    assert 'if (request.mode === \"navigate\")' in source
    assert "const cacheablePaths = new Set([" in source
    assert '"/companies/"' not in source


def test_pwa_raster_icons_are_public_and_have_required_dimensions():
    client = TestClient(app)
    for path, expected_size in (("/pwa-icon-192.png", 192), ("/pwa-icon-512.png", 512)):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/png")
        assert response.content[:8] == b"\x89PNG\r\n\x1a\n"
        width, height = int.from_bytes(response.content[16:20], "big"), int.from_bytes(response.content[20:24], "big")
        assert (width, height) == (expected_size, expected_size)


def test_pwa_offline_page_is_public_and_does_not_claim_offline_transactions():
    response = TestClient(app).get("/offline")
    assert response.status_code == 200
    assert "目前沒有網路連線" in response.text
    assert "離線時不會建立、修改或暫存庫存及財務交易" in response.text


def test_pwa_assets_are_linked_from_existing_workspaces():
    pages = sorted(STATIC_DIR.glob("*.html"))
    assert pages
    for page in pages:
        if page.name == "offline.html":
            continue
        html = page.read_text(encoding="utf-8")
        assert 'rel="manifest"' in html, page.name
        assert 'src="/pwa.js"' in html, page.name
        assert 'rel="apple-touch-icon"' in html, page.name

def test_pwa_public_routes_are_registered_exactly_once():
    # Newer FastAPI versions may expose _IncludedRouter wrappers alongside
    # concrete routes; only concrete route objects carry a path attribute.
    route_paths = [
        route_path
        for route in app.routes
        if (route_path := getattr(route, "path", None)) is not None
    ]
    for path in (
        "/manifest.webmanifest",
        "/employee/quote/manifest.webmanifest",
        "/service-worker.js",
        "/pwa.js",
        "/pwa-icon.svg",
        "/pwa-icon-192.png",
        "/pwa-icon-512.png",
        "/offline",
    ):
        assert route_paths.count(path) == 1, path


def test_pwa_install_prompt_is_in_page_flow_and_does_not_overlap_floating_controls():
    source = (STATIC_DIR / "pwa.js").read_text(encoding="utf-8")
    assert 'banner.className = "pwa-install-banner"' in source
    assert 'document.body.prepend(banner)' in source
    assert 'banner.setAttribute("role", "region")' in source
    assert ".pwa-install-banner{" in source
    assert "@media(max-width:420px)" in source
    assert ".pwa-install-button{width:100%}" in source
    # The install CTA must not become another fixed corner control.
    assert "position:fixed" not in source
    assert "right:14px" not in source
    assert "bottom:calc(" not in source
    assert "z-index:9998" not in source
