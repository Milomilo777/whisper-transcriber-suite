import os
import pytest

from core import watcher


@pytest.mark.parametrize("size,offset", [(3, 0), (5000000, 8192), (8388609, 8192)])
def test_poll_rewrite(tmp_path, monkeypatch, size, offset):
    path = tmp_path / "می‌روم.wav"
    path.write_bytes(b"a" * size)
    got = []
    watch = watcher.FolderWatcher(str(tmp_path), got.append)

    retired = []
    watch.on_vacant = retired.append

    class Steps:
        step = 0

        def is_set(self):
            return False

        def wait(self, delay):
            self.step += 1
            if self.step == 2:
                os.utime(path, (100, 100))
            if self.step == 3:
                with path.open("r+b") as stream:
                    stream.seek(offset)
                    stream.write(b"x" * max(1, size // 50))
                os.utime(path, (200, 200))
            return self.step > 5

    steps = Steps()
    monkeypatch.setattr(watcher.time, "monotonic", lambda: steps.step * 3)
    watch._follow_folder(lambda: None, got.append, watcher._folder_identity(str(tmp_path)), steps, watcher._Once())
    assert got == retired == [str(path)]
