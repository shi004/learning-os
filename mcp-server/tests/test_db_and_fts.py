import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from learning_core import db, server


@pytest.fixture(autouse=True)
def isolated_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "vault"))


def seed():
    return server.upsert_curriculum_dag(
        {"subject_id": "ds", "title": "数据结构"},
        [
            {"concept_id": "stack", "title": "顺序栈结构", "summary": 'A "good" quote (stack)',
             "tags": ["后进先出", "100%"]},
            {"concept_id": "heap", "title": "堆", "summary": "堆排序"},
        ],
    )


def test_schema_is_idempotent_and_enforces_foreign_keys():
    assert server.health_check()["status"] == "ok"
    assert server.health_check() == server.health_check()
    with db.connection() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"subjects", "concepts", "concept_edges", "cards", "misconceptions", "attempts",
                "sync_state", "concepts_fts", "cards_fts"} <= names
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            conn.execute("INSERT INTO concept_edges VALUES ('missing', 'also_missing', 'prerequisite')")


def test_concurrent_first_use_initializes_one_database():
    workers = 8
    barrier = Barrier(workers, timeout=10)

    def check(_):
        barrier.wait()
        return server.health_check()["journal_mode"]

    with ThreadPoolExecutor(max_workers=workers) as executor:
        assert list(executor.map(check, range(workers))) == ["wal"] * workers


def test_search_exact_trigram_and_short_chinese_literal():
    seed()
    assert server.search_knowledge("stack")["match_type"] == "exact"
    for query, key, match_type in [
        ("栈结构", "stack", "fts"), ("后进先出", "stack", "fts"), ('"good"', "stack", "fts"),
        ("栈", "stack", "like"), ("顺序", "stack", "like"), ("堆", "heap", "like"), ("%", "stack", "like"),
    ]:
        result = server.search_knowledge(query, "ds")
        assert result["match_type"] == match_type
        assert [hit["id"] for hit in result["results"]] == [key]
    assert server.search_knowledge("堆", "other")["results"] == []
    assert server.search_knowledge("NEAR() OR *")["results"] == []
    assert server.search_knowledge("_")["results"] == []


def test_fts_updates_roll_back_and_delete_with_source_rows():
    seed()
    card = {"card_id": "heap-1", "concept_id": "heap", "card_type": "flashcard",
            "prompt": "Explain heapsort", "answer": "Heap then extract", "rubric": "Mentions a binary heap",
            "qa_passed": True}
    server.upsert_cards([card])
    assert server.search_knowledge("binary")["results"][0]["id"] == "heap-1"
    server.upsert_curriculum_dag({"subject_id": "ds", "title": "数据结构"},
                                 [{"concept_id": "stack", "title": "栈更新版", "tags": []}])
    assert server.search_knowledge("栈结构")["results"] == []
    assert server.search_knowledge("后进先出")["results"] == []
    assert server.search_knowledge("更新版")["results"][0]["id"] == "stack"
    server.upsert_cards([{**card, "prompt": "Describe heapify", "rubric": "Describes sift-down"}])
    assert server.search_knowledge("binary")["results"] == []
    assert server.search_knowledge("sift-down")["results"][0]["id"] == "heap-1"

    with pytest.raises(RuntimeError):
        with db.connection(write=True) as conn:
            conn.execute("DELETE FROM concepts WHERE concept_id = 'heap'")
            assert db.search_knowledge(conn, "sift-down")["results"] == []
            raise RuntimeError("rollback")
    assert server.search_knowledge("sift-down")["results"]
    with db.connection(write=True) as conn:
        conn.execute("DELETE FROM subjects WHERE subject_id = 'ds'")
    assert server.search_knowledge("sift-down")["results"] == []
    assert server.search_knowledge("更新版")["results"] == []


@pytest.mark.parametrize("prompt", ["如图选择", "见图", "本页 PPT 的内容", "如上表", "上述 PPT",
                                    "AS SHOWN IN THE FIGURE", "See slide 1"])
def test_external_context_flags_card(prompt):
    seed()
    result = server.upsert_cards([{"card_id": "bad", "concept_id": "stack", "card_type": "flashcard",
                                  "prompt": prompt, "answer": "A", "rubric": "Grade", "qa_passed": True}])
    assert result["cards"] == [{"card_id": "bad", "qa_passed": 0}]
    assert "external context" in result["warnings"][0]["message"]


def test_mcq_requires_structured_options_and_wrong_option_tags():
    seed()
    card = {"card_id": "mcq", "concept_id": "stack", "card_type": "mcq", "prompt": "Which is LIFO?",
            "answer": "Stack", "rubric": "Recognizes LIFO", "qa_passed": True}
    assert server.upsert_cards([card])["cards"][0]["qa_passed"] == 0
    options = [{"text": "Stack", "is_correct": True}, {"text": "Queue", "is_correct": False}]
    assert server.upsert_cards([{**card, "options": options}])["cards"][0]["qa_passed"] == 0
    options[1]["misconception_tag"] = "confuses_fifo"
    assert server.upsert_cards([{**card, "options": options}])["cards"][0]["qa_passed"] == 1
    assert server.upsert_cards([{**card, "options": options, "qa_passed": False}])["cards"][0]["qa_passed"] == 0


def test_mcq_strict_correctness_and_all_distractors_tagged():
    seed()
    card = {"card_id": "q", "concept_id": "stack", "card_type": "mcq",
            "prompt": "Which is LIFO?", "answer": "Stack", "rubric": "Grade", "qa_passed": True}
    right = {"text": "Stack", "is_correct": True}
    wrong = {"text": "Queue", "is_correct": False, "misconception_tag": "FIFO"}
    for options, message in [
        ([{"text": "Stack"}, wrong], "explicit boolean"),
        ([{**right, "is_correct": 1}, wrong], "explicit boolean"),
        ([wrong, wrong], "exactly one"),
        ([right, right], "exactly one"),
        *[([right, wrong, {**wrong, "misconception_tag": tag}], "Every MCQ distractor")
          for tag in (None, 123, " ")],
    ]:
        assert message in server.upsert_cards([{**card, "options": options}])["warnings"][0]["message"]


def test_review_status_is_preserved_only_when_unchanged_and_clean():
    seed()
    card = {"card_id": "q", "concept_id": "stack", "card_type": "mcq",
            "prompt": "Which is LIFO?", "answer": "Stack", "rubric": "Grade",
            "options": [{"text": "Stack", "is_correct": True},
                        {"text": "Queue", "is_correct": False, "misconception_tag": "FIFO"}]}
    assert server.upsert_cards([{**card, "qa_passed": True}])["cards"][0]["qa_passed"] == 1
    assert server.upsert_cards([card])["cards"][0]["qa_passed"] == 1
    changed = {**card, "options": [card["options"][0], {**card["options"][1], "text": "Ring buffer"}]}
    assert server.upsert_cards([changed])["cards"][0]["qa_passed"] == 0
    for field, value in [
        ("prompt", "结合刚才的例子"), ("rubric", "Use the figure above"),
        ("options", [card["options"][0], {**card["options"][1], "text": "下图与上表"}]),
    ]:
        flagged = server.upsert_cards([{**card, field: value, "qa_passed": True}])
        assert flagged["cards"][0]["qa_passed"] == 0
        assert field in flagged["warnings"][0]["message"]


def test_search_answers_opt_in_and_health_counts(tmp_path, monkeypatch):
    seed()
    card = {"card_id": "q", "concept_id": "stack", "card_type": "flashcard",
            "prompt": "What is LIFO?", "answer": "Stack", "rubric": "Mentions last-in-first-out"}
    server.upsert_cards([card])
    for query in ("q", "last-in-first-out", "LI"):
        hit = next(hit for hit in server.search_knowledge(query)["results"] if hit["id"] == "q")
        assert "answer" not in hit and "rubric" not in hit
        disclosed = next(hit for hit in server.search_knowledge(query, include_answers=True)["results"]
                         if hit["id"] == "q")
        assert disclosed["answer"] == card["answer"] and disclosed["rubric"] == card["rubric"]
    concept = server.search_knowledge("stack")["results"][0]
    assert concept["mastery_state"] == "new" and concept["fsrs_due"]

    server.record_attempt("stack", "s", "drill", 0, error_type="misconception")
    health = server.health_check()
    assert health["vault_writable"] and list((tmp_path / "vault").iterdir()) == []
    assert health["subjects"] == [{
        "subject_id": "ds", "title": "数据结构", "goal": "", "folder_name": "数据结构", "concept_count": 2,
    }]
    assert health["subject_edges"] == 0
    assert [health[key] for key in ("concepts", "cards", "attempts", "misconceptions")] == [2, 1, 1, 1]
    (tmp_path / "file").write_bytes(b"x")
    monkeypatch.setenv("LEARNING_VAULT_PATH", str(tmp_path / "file" / "vault"))
    assert server.health_check()["vault_writable"] is False
