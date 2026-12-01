import pytest

from app.services.conversation_recall import parse

from .test_conversation_recall import ask, nodes, save


@pytest.mark.parametrize("label,scope", [("书", "book"), ("书籍", "book"), ("主题", "topic")])
@pytest.mark.parametrize("opening,closing", [
    ("《", "》"), ("「", "」"), ("“", "”"), ('"', '"'), ("『", "』"), ("‘", "’"), ("'", "'"),
])
def test_explicit_chinese_branch_names(label, scope, opening, closing):
    branch = f"{label}{opening}已归档心得，第二辑{closing}"
    for phrase in (f"{branch}下面有哪些心得？", f"关于{branch}我过去有哪些经验"):
        assert parse(phrase) == dict(term="已归档心得，第二辑", scope=scope, archive="active", en=False)


@pytest.mark.parametrize("phrase,term,scope,archive,en", [
    ("关于《已归档心得》有哪些心得？", "已归档心得", "book", "active", False),
    ("关于书《高效会议》有哪些心得？", "高效会议", "book", "active", False),
    ("主题“项目评审”下有哪些已归档的心得", "项目评审", "topic", "archived", False),
    ("查看我过去关于《已归档心得》的已归档笔记", "已归档心得", "book", "archived", False),
    ("书籍《已归档心得》里有哪些心得（含归档）？", "已归档心得", "book", "all", False),
    ("我要做项目评审以前有哪些经验可以参考", "项目评审", None, "active", False),
    ("我要做项目评审以前都有哪些经验可以参考", "项目评审", None, "active", False),
    ("关于书法有哪些心得", "书法", None, "active", False),
    ("我准备做项目评审，过去有哪些已归档的心得？", "项目评审", None, "archived", False),
    ("关于已归档心得有哪些笔记", "已归档心得", None, "active", False),
    ('What have I learned from the book "Archived Lessons"?', "Archived Lessons", "book", "active", True),
    ('What archived notes do I have about the topic "Archived Notes"?', "Archived Notes", "topic", "archived", True),
    ("What lessons do I have about archived lessons?", "archived lessons", None, "active", True),
    ("Show me my notes about project reviews, including archived", "project reviews", None, "all", True),
    ("I'm preparing for a project review what past lessons can I use", "project review", None, "active", True),
])
def test_archive_applies_to_requested_lessons(phrase, term, scope, archive, en):
    assert parse(phrase) == dict(term=term, scope=scope, archive=archive, en=en)


@pytest.mark.asyncio
async def test_book_named_archived_lessons_uses_its_own_contents(authenticated_client, db_session, test_user):
    db, uid = db_session, test_user.id
    book = await save(db, uid, "book", "已归档心得")
    other = await save(db, uid, "book", "心得")
    active = await save(db, uid, "insight", "仍在使用", parent_id=book.id)
    archived = await save(db, uid, "insight", "往年方法", parent_id=book.id, archived=True)
    await save(db, uid, "insight", "其他书的心得", parent_id=other.id, archived=True)
    await db.commit()

    assert nodes(await ask(authenticated_client, "书《已归档心得》有哪些心得？")) == [str(active.id)]
    assert nodes(await ask(authenticated_client, "《已归档心得》有哪些已归档的心得")) == [str(archived.id)]
    assert set(nodes(await ask(authenticated_client, "关于书籍《已归档心得》有哪些心得（含归档）？"))) == {
        str(active.id), str(archived.id),
    }
    for phrase in ("《已归档心得》下面有什么心得？", "《已归档心得》有哪些心得？"):
        history = await ask(authenticated_client, phrase)
        assert history["reply"]["context_node_id"] == str(book.id)
        assert set(nodes(history)) == {str(active.id), str(archived.id)}
