from core.server import httpd


def test_complete_boundary_lines(tmp_path, monkeypatch):
    path = tmp_path / "می‌توان.wav"
    header = '--g\r\nContent-Disposition: form-data; name="file"; filename="中文.wav"\r\n\r\n'.encode()
    media = b"x--g\r\nA\n--g\r\nB\r\n--gx\r\nC\r\n--g--oops\r\nD\r\n--g \tx" + b"x" * 80
    end = b'\r\n--g \t\r\nContent-Disposition: form-data; name="language"\r\n\r\nfa\r\n--g--'
    body = header + media + end
    path.write_bytes(body)
    for cut in range(len(header), len(header + media) + 10):
        monkeypatch.setattr(httpd, "_MULTIPART_HEADER_WINDOW", cut)
        for shift in (*range(10), 10 - len(media), -len(media)):
            monkeypatch.setattr(httpd, "_MULTIPART_TAIL_WINDOW", len(end) - shift)
            name, start, stop, fields = httpd.JobRequestHandler._extract_upload_from_file(
                str(path), len(body), "g")
            assert body[start:stop] == media, (cut, shift)
            assert name == "中文.wav" and fields == {"language": "fa"}


def test_false_closing_line():
    header = b'--gX\r\n--g\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'
    media = b"audio\r\n--g--bad\r\n--g\t--\r\nmore"
    for close in (b"--", b"-- \t\r\nextra"):
        data = header + media + b"\r\n--g" + close
        part = httpd.scan_multipart_file(data, "g")
        assert data[part.file_start:part.file_end] == media
