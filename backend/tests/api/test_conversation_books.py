from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.models.knowledge import KnowledgeNode
from app.models.goal import Goal, GoalType


async def send(client, text, **ctx):
    response = await client.post("/api/v1/conversation/messages",
                                 json={"client_message_id": str(uuid4()), "text": text, **ctx})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_author_shelf_real_reading_and_missing_book_confirmation(authenticated_client, db_session):
    c = authenticated_client
    topic = await send(c, "建立主题 心理学")
    saved = await send(c, "在心理学下添加书《孤独》，作者是张三")
    book = saved["reply"]["context_node_id"]
    node = (await c.get("/api/v1/knowledge/nodes/" + book)).json()
    assert node["parent_id"] == topic["reply"]["context_node_id"] and node["author"] == "张三"
    query = await send(c, "《孤独》的作者是谁")
    assert query["reply"]["status"] == "answer" and "张三" in query["reply"]["message"]
    assert (await send(c, "把这本书的作者改为李四", context_node_id=book, reply_to_id=None))["reply"]["status"] == "saved"
    assert (await send(c, "我正在读《孤独》"))["reply"]["status"] == "saved"
    assert (await send(c, "我读了《孤独》"))["reply"]["status"] == "clarify"
    assert (await c.get("/api/v1/knowledge/nodes/" + book)).json()["book_status"] == "reading"
    assert (await send(c, "我读完了《孤独》"))["reply"]["status"] == "saved"
    assert (await c.get("/api/v1/knowledge/nodes/" + book)).json()["book_status"] == "finished"
    assert (await send(c, "把《孤独》加入书架", reply_to_id=None))["reply"]["status"] == "answer"
    add = await send(c, "把《学习之道》加入书架")
    assert add["reply"]["status"] == "saved"
    count = await db_session.scalar(select(func.count()).select_from(KnowledgeNode))
    missing = await send(c, "我正在读《说服》")
    assert missing["reply"]["status"] == "clarify" and "加入" in missing["reply"]["message"]
    assert await db_session.scalar(select(func.count()).select_from(KnowledgeNode)) == count
    new = await send(c, "确认加入书架", reply_to_id=missing["id"])
    new_book = (await c.get("/api/v1/knowledge/nodes/" + new["reply"]["context_node_id"])).json()
    assert new_book["book_status"] == "reading" and new_book["author"] is None
    assert (await send(c, "我还没读完《说服》"))["reply"]["status"] == "clarify"
    assert (await send(c, "把这本书的作者改为不确定", context_node_id=new_book["id"]))["reply"]["status"] == "clarify"


@pytest.mark.asyncio
async def test_same_title_two_authors_never_silently_merge(authenticated_client):
    c = authenticated_client
    one = await send(c, "添加书《同名》，作者是甲")
    separate = await send(c, "添加书《同名》，作者是乙")
    assert separate["reply"]["status"] == "clarify"
    two = await send(c, "另建同名书", reply_to_id=separate["id"])
    assert two["reply"]["status"] == "saved"
    assert [one["reply"]["context_node_id"]] != [two["reply"]["context_node_id"]]
    ambiguity = await send(c, "我读完了《同名》", reply_to_id=None)
    assert ambiguity["reply"]["status"] == "clarify" and "甲" in ambiguity["reply"]["message"] and "乙" in ambiguity["reply"]["message"]
    chosen = await send(c, "作者是乙", reply_to_id=ambiguity["id"])
    assert chosen["reply"]["status"] == "saved" and chosen["reply"]["context_node_id"] == two["reply"]["context_node_id"]
    first = (await c.get("/api/v1/knowledge/nodes/" + one["reply"]["context_node_id"])).json()
    assert first["book_status"] == "to_read" and first["author"] == "甲"


@pytest.mark.asyncio
async def test_reading_history_is_distinct_from_shelf_and_finished_status(authenticated_client, db_session, test_user):
    c = authenticated_client
    assert "还没有" in (await send(c, "我读过哪些书？"))["reply"]["message"]
    for name in ("仅登记", "当前在读", "已经读完", "有阅读时段", "仅有会议来源"):
        await send(c, f"添加书《{name}》", reply_to_id=None)
    await send(c, "我正在读《当前在读》")
    await send(c, "我读完了《已经读完》")
    goals = [Goal(user_id=test_user.id, title=n, goal_type=GoalType.QUARTERLY, year=2025, quarter=1)
             for n in ("Reading", "Technical")]
    db_session.add_all(goals)
    await db_session.commit()
    reading = await send(c, "记录 2025-02-04 08:00–08:45 读《有阅读时段》")
    await send(c, "记一条心得：先复述再验证。", reply_to_id=reading["id"])
    work = await send(c, "记录 2025-02-04 09:00–10:00 项目会议", reply_to_id=None)
    book_node = (await send(c, "查看书《仅有会议来源》"))["reply"]["context_node_id"]
    await send(c, "关联这本书与这条记录", context_node_id=book_node, context_source_type="timelog",
               context_source_id=work["reply"]["context_source_id"], reply_to_id=None)
    for q in ("我看了哪些书", "我读过哪些书"):
        answer = (await send(c, q))["reply"]
        assert answer["status"] == "answer"
        assert "当前在读" in answer["message"] and "已经读完" in answer["message"] and "有阅读时段" in answer["message"]
        assert "仅登记" not in answer["message"] and "仅有会议来源" not in answer["message"]
        assert len(answer["links"]) == 3
        assert all(link["href"].startswith("/knowledge?node=") for link in answer["links"])
    assert [x["label"] for x in (await send(c, "我读完了哪些书？"))["reply"]["links"]] == ["已经读完"]
    assert [x["label"] for x in (await send(c, "我正在读哪些书"))["reply"]["links"]] == ["当前在读"]
    assert "先复述再验证" in (await send(c, "我积累了哪些经验？"))["reply"]["message"]
    assert "先复述再验证" in (await send(c, "《有阅读时段》下面有什么心得？"))["reply"]["message"]
    assert "还没有保存的心得" in (await send(c, "《仅登记》下面有什么心得？"))["reply"]["message"]
