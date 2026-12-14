from fastapi.testclient import TestClient
import pytest

from services.web_api import app as web_api


@pytest.mark.parametrize("path", ["/", "/?v=0.3.2", "/calibration", "/capture/scan"])
def test_frontend_html_is_delivered_without_caching(tmp_path, monkeypatch, path):
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    html = '<!doctype html><div id="root"></div><script src="/assets/new.js"></script>'
    (frontend / "index.html").write_text(html, encoding="utf-8")
    monkeypatch.setattr(web_api, "FRONTEND_DIST", frontend)
    # No lifespan context: HTML delivery does not require starting capture.
    response = TestClient(web_api.create_app()).get(path)
    assert response.status_code == 200
    assert response.text == html
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
