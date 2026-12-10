"""(agentic-devops Phase 1) server_logs 헬퍼 — DB·서버·브라우저 없이 임시 파일로만 확인한다."""
from pathlib import Path

import server_logs


def make_source(tmp_path: Path, text: bytes = b"") -> tuple[Path, dict[Path, str]]:
    path = (tmp_path / "src" / "stdout.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text)
    return path.resolve(), {path.resolve(): "srv-stdout"}


def test_saves_only_lines_written_during_test(tmp_path):
    path, sources = make_source(tmp_path, b"startup line\n")
    before = server_logs.snapshot(sources)
    with open(path, "ab") as f:
        f.write(b'127.0.0.1 - "GET /todos HTTP/1.1" 401 0.001s\n')
    dest = tmp_path / "logs"
    written = server_logs.save_segments(dest, "tests/test_x.py::test_a[p-1]", ["call"], before, sources)
    assert written == [dest / "tests-test_x.py-test_a-p-1" / "srv-stdout.log"]
    body = written[0].read_text(encoding="utf-8")
    assert "# test: tests/test_x.py::test_a[p-1]" in body and "# failed phase: call" in body
    assert '"GET /todos HTTP/1.1" 401' in body and "startup line" not in body
    assert (dest / server_logs.MARKER).is_file()


def test_unchanged_source_writes_nothing(tmp_path):
    _, sources = make_source(tmp_path, b"same\n")
    dest = tmp_path / "logs"
    assert server_logs.save_segments(dest, "t::a", ["call"], server_logs.snapshot(sources), sources) == []
    assert not dest.exists()


def test_new_or_recreated_file_is_read_from_start(tmp_path):
    path, sources = make_source(tmp_path, b"new file\n")
    written = server_logs.save_segments(tmp_path / "logs", "t::a", ["setup"], {path: 10_000}, sources)
    assert "new file" in written[0].read_text(encoding="utf-8")
    written = server_logs.save_segments(tmp_path / "logs2", "t::b", ["setup"], {}, sources)
    assert "new file" in written[0].read_text(encoding="utf-8")


def test_large_segment_keeps_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(server_logs, "MAX_BYTES", 8)
    path, sources = make_source(tmp_path, b"")
    path.write_bytes(b"AAAAAAAAAAtail1234")
    written = server_logs.save_segments(tmp_path / "logs", "t::a", ["call"], {path: 0}, sources)
    body = written[0].read_text(encoding="utf-8")
    assert body.endswith("tail1234") and "AAAA" not in body.split("\n", 3)[3] and "앞부분 생략" in body


def test_output_dir_env(tmp_path, monkeypatch):
    monkeypatch.delenv(server_logs.ENV_DIR, raising=False)
    assert server_logs.output_dir(tmp_path) == tmp_path / "test-results" / "logs"
    monkeypatch.setenv(server_logs.ENV_DIR, "custom/logs")
    assert server_logs.output_dir(tmp_path) == tmp_path / "custom" / "logs"
    monkeypatch.setenv(server_logs.ENV_DIR, "OFF")
    assert server_logs.output_dir(tmp_path) is None


def test_reset_dir_only_removes_marked_folder(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("x")
    server_logs.reset_dir(other)
    assert (other / "keep.txt").exists()
    marked = tmp_path / "logs"
    marked.mkdir()
    (marked / server_logs.MARKER).touch()
    server_logs.reset_dir(marked)
    assert not marked.exists()
