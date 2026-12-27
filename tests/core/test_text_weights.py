import pytest

from core.model_download import weights_match


@pytest.mark.parametrize("body", [b"<html>Service Unavailable</html>", b"error",
                                  "خطای دانلود".encode(), "模型不可用".encode()])
def test_text_weights(tmp_path, body):
    path = tmp_path / "model.bin"
    path.write_bytes(body)
    assert not weights_match(tmp_path)
    path.write_bytes((7).to_bytes(4, "little") + body)
    assert weights_match(tmp_path)


def test_text_is_preserved_on_replacement(tmp_path):
    from tests.core.test_model_download import PAYLOAD, REPO, Server, downloader, entry

    path = tmp_path / "model.bin"
    text = ("می‌روم " * 120).encode()
    path.write_bytes(text)
    with Server(PAYLOAD) as server:
        assert downloader(server.url).download(REPO, tmp_path, entry())
    assert path.read_bytes() == PAYLOAD
    assert [p.read_bytes() for p in tmp_path.glob("*.bak")] == [text]
