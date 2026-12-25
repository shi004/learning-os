"""Exercise every learning-core tool over a real MCP stdio connection."""

import asyncio
import base64
import json
import os
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent, TextResourceContents
from pydantic import AnyUrl

TOOLS = {
    "health_check", "upsert_curriculum_dag", "search_knowledge", "plan_diagnostic_probe",
    "upsert_cards", "record_attempt", "get_interleaved_queue", "backtrack_prerequisites",
    "sync_obsidian_vault", "get_mastery_report",
    "get_lecture_note", "save_lecture_note", "rename_lectures", "delete_lectures", "save_learning_artifact",
    "open_learning_studio",
    "save_source_material", "search_sources", "resolve_misconception", "audit_knowledge_base",
}

STUDIO_TOOLS = {
    "studio_get_state", "studio_reveal_card", "studio_submit_drill", "studio_sync_vault", "studio_get_lecture", "studio_ui_session",
}
STUDIO_URI = "ui://learning-core/studio.html"
STUDIO_MIME = "text/html;profile=mcp-app"


def _require(condition, message=""):
    if not condition:
        raise AssertionError(message or "Smoke check failed")


async def exercise(session, paths, *, headless):
    await session.initialize()
    available = await session.list_tools()
    tools = {tool.name: tool for tool in available.tools}
    all_tools = TOOLS - {"open_learning_studio"} if headless else TOOLS | STUDIO_TOOLS
    assert len(TOOLS) == 20 and len(STUDIO_TOOLS) == 6 and len(tools) == (19 if headless else 26)
    assert set(tools) == all_tools, available
    resources = await session.list_resources()
    if headless:
        assert not resources.resources
    else:
        opener = tools["open_learning_studio"].model_dump(by_alias=True)
        assert opener["title"] == "Learning Studio"
        assert not opener["inputSchema"].get("required")
        assert opener["_meta"]["ui"]["resourceUri"] == STUDIO_URI
        assert opener["_meta"]["com.google.antigravity/ui"]["entrypoints"] == [
            {"type": "aux_pane", "title": "Learning Studio"},
            {"type": "global", "title": "Learning Studio"},
        ]
        for name in STUDIO_TOOLS:
            assert tools[name].model_dump(by_alias=True)["_meta"]["ui"]["visibility"] == ["app"]
        for name in TOOLS:
            meta = tools[name].model_dump(by_alias=True, exclude_none=True).get("_meta", {})
            assert meta.get("ui", {}).get("visibility") != ["app"]

        resource = next(item for item in resources.resources if str(item.uri) == STUDIO_URI)
        assert resource.mimeType == STUDIO_MIME
        assert resource.model_dump(by_alias=True)["_meta"]["ui"]["prefersBorder"] is False
        loaded = await session.read_resource(AnyUrl(STUDIO_URI))
        html, = loaded.contents
        assert isinstance(html, TextResourceContents) and html.mimeType == STUDIO_MIME
        assert "<title>Learning Studio</title>" in html.text and len(html.text.encode("utf-8")) < 6_000_000
        assert "data:font/woff2;base64," in html.text and "url(fonts/" not in html.text
        assert "http-equiv=\"Content-Security-Policy\"" not in html.text
        assert not re.search(
            r"<(?:script|link)\b[^>]*\b(?:src|href)\s*=|https?://(?:cdn\.|unpkg\.com\b|fonts\.)",
            html.text, re.I,
        )
        assert html.model_dump(by_alias=True)["_meta"]["ui"]["prefersBorder"] is False
    called = set()

    async def call(name, **arguments):
        result = await session.call_tool(name, arguments)
        _require(not result.isError, (name, result.content))
        called.add(name)
        if result.structuredContent is not None:
            return result.structuredContent
        return json.loads(result.content[0].text)

    health = await call("health_check")
    assert health["status"] == "ok" and health["fts5"] is True
    assert health["vault_writable"] and health["subjects"] == [] and health["concepts"] == health["subject_edges"] == 0
    assert health["db_path"] == paths["LEARNING_DB_PATH"]
    assert health["vault_path"] == paths["LEARNING_VAULT_PATH"]
    curriculum = await call(
        "upsert_curriculum_dag",
        subject={"subject_id": "ds", "title": "数据结构"},
        concepts=[
            {"concept_id": "stack", "title": "顺序栈结构", "difficulty_tier": 1},
            {"concept_id": "heap", "title": "堆", "difficulty_tier": 3},
            {"concept_id": "queue", "title": "队列", "difficulty_tier": 2},
        ],
        edges=[
            {"from_concept_id": "stack", "to_concept_id": "queue"},
            {"from_concept_id": "heap", "to_concept_id": "queue", "relation_type": "confusable"},
        ],
        replace_edges=True,
    )
    assert curriculum["topological_order"].index("stack") < curriculum["topological_order"].index("queue")
    peer = await call(
        "upsert_curriculum_dag", subject={"subject_id": "alg", "title": "算法", "goal": "掌握算法分析"},
        concepts=[{"concept_id": "bfs", "title": "广度优先搜索"}],
        edges=[{"from_concept_id": "queue", "to_concept_id": "bfs"}],
        subject_edges=[{"from_subject_id": "ds", "to_subject_id": "alg", "note": "队列支持 BFS"}],
    )
    assert peer["subject_edges_upserted"] == 1
    health = await call("health_check")
    assert health["subject_edges"] == 1 and health["subjects"][0]["goal"] == "掌握算法分析"
    assert health["subjects"][0]["folder_name"] == "算法"
    card = await call("upsert_cards", cards=[{
        "card_id": "queue-01", "concept_id": "queue", "card_type": "flashcard", "qa_passed": True,
        "prompt": "Describe the retrieval order in a queue.", "answer": "First in, first out",
        "rubric": "Correctly identifies FIFO",
    }])
    assert card["cards"][0]["qa_passed"] == 1
    stack_hits = await call("search_knowledge", query="栈结构")
    _require(stack_hits["results"][0]["concept_id"] == "stack")
    heap_hits = await call("search_knowledge", query="堆")
    _require(heap_hits["match_type"] == "like")
    hidden = (await call("search_knowledge", query="queue-01"))["results"][0]
    _require("answer" not in hidden and "rubric" not in hidden)
    revealed = (await call("search_knowledge", query="queue-01", include_answers=True))["results"][0]
    _require(revealed["answer"] == "First in, first out")
    probe = await call("plan_diagnostic_probe", subject_id="ds")
    assert probe["targets"][0]["concept_id"] == "queue"
    attempt = {
        "concept_id": "queue", "card_id": "queue-01", "session_id": "smoke", "mode": "probe",
        "score": 1, "error_type": "prereq_forgotten", "user_answer_excerpt": "Last in, first out",
    }
    simulated = await call("record_attempt", **attempt, is_simulated=True)
    assert simulated["triage_action"] == "SIMULATION_LOGGED"
    recorded = await call("record_attempt", **attempt)
    assert recorded["triage_action"] == "BACKTRACK_PREREQ" and recorded["reps"] == 1
    queue = await call("get_interleaved_queue", subject_id="ds")
    assert queue["items"]
    backtrack = await call("backtrack_prerequisites", concept_id="queue")
    assert backtrack["path"] == ["stack", "queue"]
    root = Path(paths["LEARNING_VAULT_PATH"])
    project = root / "Projects" / "数据结构"
    legacy = project / "10_资料索引"
    legacy.mkdir(parents=True)
    (legacy / "reference.md").write_bytes(b"Keep this")
    sync = await call("sync_obsidian_vault")
    assert sync["written"] and not sync["warnings"], sync
    assert not legacy.exists() and (project / "01_资料索引/reference.md").read_bytes() == b"Keep this"
    assert (root / "00_Dashboard.md").is_file()
    assert (root / "Projects" / "数据结构" / "00_知识地图 - 数据结构.md").is_file()
    source = await call("save_source_material", subject_id="ds", title="资料摘录", filename="reference.md",
                        content_text="## 栈与队列\n\n队列使用 FIFO。")
    assert not source["deduplicated"] and (root / source["vault_relative_path"]).is_file()
    matches = await call("search_sources", query="栈", subject_id="ds", source_id=source["source_id"])
    assert matches["match_type"] == "like" and matches["results"][0]["citation"] == "《资料摘录》 § 栈与队列"
    report = await call("get_mastery_report", subject_id="ds")
    assert report["subjects"][0]["counts"]["learning"] == 1
    miss = await call("record_attempt", concept_id="heap", session_id="smoke", mode="drill", score=0,
                      error_type="misconception", misconception_id="heap-order")
    assert json.loads(miss["review_log_json"])["rating"] == 1
    audit = await call("audit_knowledge_base", subject_id="ds")
    assert audit["summary"]["orphan_concepts"] == 2
    resolved = await call("resolve_misconception", misconception_id="heap-order", resolution_note="Verified correction")
    assert resolved["status"] == "resolved" and resolved["resolved_at"]
    after_resolve = await call("get_mastery_report", subject_id="ds")
    _require(not after_resolve["top_misconceptions"])
    await call("upsert_cards", cards=[{
        "card_id": "stack-01", "concept_id": "stack", "card_type": "mcq", "qa_passed": True,
        "prompt": "Which item comes off the stack first?", "answer": "The last item added",
        "rubric": "Identify LIFO",
        "options": [{"text": "Last in", "is_correct": True},
                    {"option_id": "first", "text": "First in", "is_correct": False,
                     "misconception_tag": "stack-is-fifo"}],
    }])
    lecture = await call(
        "save_lecture_note", subject_id="ds", lecture_id="first", title="栈与队列", concept_ids=["stack", "queue"],
        sections=[{"heading": "FIFO", "body": "Lecture-only body"}],
        qa_entries=[{"question": "Why?", "answer": "Lecture-only answer"}],
    )
    demo = await call(
        "save_learning_artifact", subject_id="ds", artifact_type="demo_html", filename="fifo.html",
        content_text="<!doctype html><title>FIFO</title>", lecture_id="first",
    )
    assert demo["lecture_updated"] and (root / demo["vault_relative_path"]).is_file()
    png = root.parent / "sample.png"
    png.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jh9sAAAAASUVORK5CYII="
    ))
    image = await call("save_learning_artifact", subject_id="ds", artifact_type="image_copy",
                       filename="sample.png", source_path=str(png), lecture_id="first")
    assert image["lecture_updated"] and image["embed_markdown"].startswith("![[")
    listed = await call("get_lecture_note", subject_id="ds")
    assert len(listed["lectures"]) == 1 and listed["lectures"][0]["lecture_id"] == "first"
    model_view = await call("get_lecture_note", subject_id="ds", lecture_id="first")
    assert model_view["qa_entries"][0]["answer"] == "Lecture-only answer"
    assert "data_url" not in json.dumps(model_view, ensure_ascii=False)
    await call(
        "save_lecture_note", subject_id="ds", lecture_id="first", title="栈与队列", concept_ids=["stack", "queue"],
        qa_entries=[{"question": "Why?", "answer": "Lecture-only answer"}], replace_qa=True,
    )
    if not headless:
        detail = await call("studio_get_lecture", subject_id="ds", lecture_id="first")
        assert detail["vault_relative_path"] == lecture["vault_relative_path"] and detail["file_uri"].startswith("file:")
        assert detail["qa_entries"][0]["answer"] == "Lecture-only answer" and detail["demos"][0]["exists"]
        assert detail["images"][0]["data_url"].startswith("data:image/png;base64,")
    topic = await call(
        "save_lecture_note", subject_id="ds", lecture_id="fifo-topic", title="FIFO 专题", concept_ids=["queue"],
        related_lecture_ids=["first"],
    )
    parent_ref = {"lecture_id": "first", "subject_id": "ds", "title": "栈与队列"}
    topic_ref = {"lecture_id": "fifo-topic", "subject_id": "ds", "title": "FIFO 专题"}
    if not headless:
        parent_detail = await call("studio_get_lecture", subject_id="ds", lecture_id="first")
        _require(parent_detail["related_lectures"] == [topic_ref])
    topic_view = await call("get_lecture_note", subject_id="ds", lecture_id="fifo-topic")
    _require(topic_view["related_lectures"] == [parent_ref])
    _require("|栈与队列]]" in (root / topic["vault_relative_path"]).read_text(encoding="utf-8"))

    lecture_hits = await call("search_knowledge", query="Lecture-only answer")
    _require(lecture_hits["results"][0]["kind"] == "lecture")
    if not headless:
        opened = await session.call_tool("open_learning_studio", {})
        _require(not opened.isError and isinstance(opened.content[0], TextContent))
        _require(opened.content[0].text.startswith("Learning Studio"))
        _require(opened.structuredContent["launch_only"] is True)
        _require(opened.structuredContent["view"] == "today")
        _require(opened.structuredContent["active_subject_id"] is None)
        _require({subject["subject_id"] for subject in opened.structuredContent["subjects"]} == {"ds", "alg"})
        empty_session = await call("studio_ui_session")
        _require(empty_session["state"] == {})
        memory = {"launch_as_of": opened.structuredContent["as_of"], "view": "lectures", "subject_id": "ds",
                  "lecture_id": "first", "scroll_marks": {"first": {"top": 60}}, "quote_draft": {"note": "草稿"}}
        saved_session = await call("studio_ui_session", state=memory)
        _require(saved_session["state"] == memory)
        reloaded_session = await call("studio_ui_session")
        _require(reloaded_session["state"] == memory)
        launch_json = json.dumps(opened.structuredContent, ensure_ascii=False)
        for forbidden in ('"answer"', '"correction"', '"rubric"', '"is_correct"', '"misconception_tag"'):
            _require(forbidden not in launch_json)
        called.add("open_learning_studio")

        state = await call("studio_get_state", subject_id="ds")
        target = next(item for item in state["queue"] if item["concept_id"] == "stack")
        _require(target["card"]["options"] == [
            {"option_id": "opt_0", "text": "Last in"}, {"option_id": "first", "text": "First in"},
        ])
        _require("answer" not in target["card"])
        _require(next(note for note in state["lectures"] if note["lecture_id"] == "first")["demo_count"] == 1)
        _require(next(note for note in state["lectures"] if note["lecture_id"] == "fifo-topic")["related_lecture_ids"] == ["first"])
        _require(state["sources"][0]["file_uri"] == source["file_uri"])
        _require("Lecture-only" not in json.dumps(state))
        _require(next(node for node in state["dag"]["nodes"] if node["concept_id"] == "stack")["lecture_ids"] == ["first"])
        _require(next(node for node in state["dag"]["nodes"] if node["concept_id"] == "bfs")["external_role"] == "dependent")
        relation, = state["subject_graph"]["edges"]
        _require(relation["is_explicit"] and relation["concept_link_count"] == 1)
        revealed_card = await call("studio_reveal_card", card_id="stack-01")
        _require(revealed_card["answer"] == "The last item added")
        drill = await call(
            "studio_submit_drill", concept_id="stack", card_id="stack-01", session_id="studio-smoke",
            selected_option_id="first", jol_confidence=5, subject_id="ds",
        )
        _require(drill["is_correct"] is False and drill["correct_option_id"] == "opt_0")
        _require(drill["studio_state"]["misconceptions"][0]["misconception_id"] == "stack-is-fifo")
    canvas = root / "Projects" / "数据结构" / "00_知识地图.canvas"
    assert canvas.is_file()
    if not headless:
        synced = await call("studio_sync_vault", subject_id="ds", reset_canvas_layout=True)
        assert "Projects/数据结构/00_知识地图.canvas" in synced["written"] and not synced["warnings"]
    else:
        await call("sync_obsidian_vault", subject_id="ds")
    board = json.loads(canvas.read_bytes())
    nodes = {node["id"]: node for node in board["nodes"]}
    assert nodes["lc:concept:stack"]["width"] == 300
    if not headless:
        assert nodes["lc:concept:stack"]["color"] == "5"
    assert nodes["lc:group:lectures"]["type"] == "group"
    assert nodes["lc:lecture:first"]["file"] == lecture["vault_relative_path"]
    assert any(edge["id"] == "lc:edge:lecture:first->fifo-topic" for edge in board["edges"])
    assert "## 关联讲义" in (project / "03_概念卡/顺序栈结构.md").read_text(encoding="utf-8")
    updates = [{"lecture_id": "first", "new_title": "01 栈与队列"}]
    before_preview = canvas.read_bytes()
    preview = await call("rename_lectures", subject_id="ds", updates=updates, dry_run=True)
    planned, = preview["renamed"]
    assert preview["dry_run"] and (root / planned["old_path"]).is_file()
    assert not (root / planned["new_path"]).exists()
    assert canvas.read_bytes() == before_preview
    rename = await call("rename_lectures", subject_id="ds", updates=updates)
    assert rename == {**preview, "dry_run": False}
    renamed, = rename["renamed"]
    assert renamed["lecture_id"] == "first" and not (root / renamed["old_path"]).exists()
    assert (root / renamed["new_path"]).is_file() and not rename["warnings"]
    assert "00_知识地图.canvas" in " ".join(rename["rewritten_files"])
    assert "|01 栈与队列]]" in (root / topic["vault_relative_path"]).read_text(encoding="utf-8")
    del_preview = await call("delete_lectures", subject_id="ds", lecture_ids=["fifo-topic"],
                             redirect_to={"fifo-topic": "first"}, dry_run=True)
    assert del_preview["dry_run"] and (root / topic["vault_relative_path"]).is_file()
    deleted = await call("delete_lectures", subject_id="ds", lecture_ids=["fifo-topic"],
                         redirect_to={"fifo-topic": "first"}, dry_run=False)
    assert not deleted["dry_run"] and not (root / topic["vault_relative_path"]).exists()
    assert (root / deleted["deleted"][0]["trash_path"]).is_file()
    _require(called == all_tools, f"Missing tool calls: {sorted(all_tools - called)}")


async def main():
    if not __debug__:
        raise RuntimeError("smoke_stdio.py checks must run with assertions enabled (do not pass python -O)")
    profile = os.environ.get("LEARNING_HOST_PROFILE", "antigravity")
    headless = profile == "headless"
    executable = Path(sys.executable).with_name("learning-core-mcp.exe" if sys.platform == "win32" else "learning-core-mcp")
    _require(executable.is_file(), f"Install the package with uv sync first: {executable}")
    with TemporaryDirectory(prefix="learning-core-smoke-") as temporary:
        root = Path(temporary)
        paths = {"LEARNING_DB_PATH": str(root / "data" / "state.db"), "LEARNING_VAULT_PATH": str(root / "vault")}
        parameters = StdioServerParameters(
            command=str(executable), env={
                **paths, "LEARNING_HOST_PROFILE": profile, "LEARNING_STUDIO_HTML": "",
                "LEARNING_DISABLED_TOOLS": "", "LEARNING_READ_ONLY": "", "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        async with asyncio.timeout(45):
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await exercise(session, paths, headless=headless)
    if headless:
        print("MCP stdio passed for all 19 headless tools. Studio tools and resource absent.")
    else:
        print("MCP stdio passed for all 26 tools (20 model-visible and 6 app-only).")


if __name__ == "__main__":
    asyncio.run(main())
