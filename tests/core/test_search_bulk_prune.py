from core import search


def test_prune_releases_writer_between_pages(tmp_path):
    conn = search._open_db(tmp_path / "search.db")
    try:
        local = tmp_path / "中文.json"
        local.touch()
        with conn:
            conn.executemany("INSERT INTO segments_fts(json_path,norm) VALUES (?, 'needle')",
                             ((str(local) if i == 700 else str(tmp_path / f"{i % 17}.json"),)
                              for i in range(2100)))
        statements = []
        conn.set_trace_callback(statements.append)
        assert search.prune_missing_files(conn) == 17
        assert statements.count("COMMIT") >= 3
        assert [r[0] for r in conn.execute("SELECT json_path FROM segments_fts")] == [str(local)]
    finally:
        conn.close()

def test_embedding_runs_outside_writer(tmp_path):
    conn = search._open_db(tmp_path / "search.db")
    path = tmp_path / "lecture.json"
    path.write_text('[{"text":"lecture"}]')

    class Model:
        def embed(self, text):
            assert not conn.in_transaction
            return [1.0]

    try:
        assert search.index_file(str(path), conn=conn, embedder=Model()) == 1
    finally:
        conn.close()


def test_other_writer_during_cleanup(tmp_path):
    path = tmp_path / "search.db"
    conn = search._open_db(path)
    other = search._open_db(path)
    try:
        with conn:
            conn.execute("INSERT INTO segments_fts(json_path,norm) VALUES (?, 'gone')",
                         (str(tmp_path / "missing.json"),))

        def trace(sql):
            if sql.startswith("SELECT rowid, json_path FROM segments_fts"):
                conn.set_trace_callback(None)
                with other:
                    other.execute("INSERT INTO indexed_files VALUES ('other', 0, 1)")

        conn.set_trace_callback(trace)
        assert search.prune_missing_files(conn) == 1
        assert not conn.execute("SELECT * FROM segments_fts").fetchall()
    finally:
        other.close()
        conn.close()


def test_restore_during_stat_rechecks_without_lock(tmp_path, monkeypatch):
    path = tmp_path / "search.db"
    conn = search._open_db(path)
    other = search._open_db(path)
    target = str(tmp_path / "ไทย.json")
    calls = []

    def exists(p):
        calls.append(conn.in_transaction)
        if len(calls) == 1:
            with other:
                other.execute("INSERT INTO indexed_files VALUES (?, 0, 1)", (target,))
            return False
        return True

    try:
        with conn:
            conn.execute("INSERT INTO segments_fts(json_path,norm) VALUES (?, 'stay')", (target,))
        monkeypatch.setattr(search.os.path, "exists", exists)
        assert search.prune_missing_files(conn) == 0
        assert calls == [False, False]
        assert conn.execute("SELECT norm FROM segments_fts").fetchone()[0] == "stay"
    finally:
        other.close()
        conn.close()
