import hashlib
import urllib.request

import pytest

from core import model_manager as mm, verified_download as vd
from tests.core.test_model_download import Server, downloader, entry, REPO


@pytest.mark.parametrize("system", [False, True])
def test_addon_current_proxy(tmp_path, monkeypatch, system):
    data = b"addon"
    with Server(data) as proxy:
        monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)
        if system:
            monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": proxy.url})
        else:
            monkeypatch.setenv("http_proxy", proxy.url)
        url = "http://127.0.0.1:1/test"
        dest = vd.download_verified(url, tmp_path / "addon", size=len(data),
                                    sha256=hashlib.sha256(data).hexdigest(), what="test")
        assert dest.read_bytes() == data and proxy.gets == [(url, None)]


@pytest.mark.parametrize("model", [False, True])
def test_portal_keeps_no_html_prefix(tmp_path, model):
    body = b"<html>login</html>"
    destination = tmp_path / "model.bin"
    with Server(body, actions=[{"type": "Text/HTML; charset=UTF-8"}]) as server:
        if model:
            with pytest.raises(mm.HuggingFaceDownloadError, match="HTML"):
                downloader(server.url).download(REPO, tmp_path, entry(b"x" * 4096))
        else:
            with pytest.raises(vd.DownloadError, match="HTML"):
                vd.download_verified(server.url, destination, size=4096,
                                     sha256="a" * 64, what="test")
    assert not destination.exists() and not vd.part_path(destination).exists()
