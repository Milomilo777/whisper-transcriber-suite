"""Server startup must leave a user's named log copy alone."""
from core import local_llm_server as server


def test_open_log_preserves_a_named_copy_beside_the_main_log(tmp_path):
    main = tmp_path / "llama-server.log"
    main.write_bytes(b"recent")
    comparison = tmp_path / "llama-server-before-update.log"
    comparison.write_bytes(b"prior baseline")
    backups = [tmp_path / f"llama-server-{tag}.log" for tag in (
        "123", "123-456-notes", "0-456", "01-456", "01-02-2026",
    )]
    for backup in backups:
        backup.write_bytes(b"kept")
    generated = tmp_path / "llama-server-123-456.log"
    generated.touch()

    stream, _ = server._open_log(main)
    stream.close()

    assert comparison.is_file()
    assert comparison.read_bytes() == b"prior baseline"
    assert all(backup.read_bytes() == b"kept" for backup in backups)
    assert not generated.exists()
