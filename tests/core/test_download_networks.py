import hashlib
import urllib.request

import pytest

from core import verified_download as vd
from tests.core.test_model_download import Server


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
