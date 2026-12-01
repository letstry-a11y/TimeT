"""Stable recall pages in a live personal library, including same-day ties and old receipts."""
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import update

from app.core.security import create_access_token
from app.models.conversation import ConversationMessage
from app.models.knowledge import KnowledgeNode
from app.models.user import User
from app.schemas.knowledge import KnowledgeWrite
from app.services import conversation_recall as recall, knowledge
from .test_conversation_recall import ask, nodes, save


async def dated(db, uid, key, when, **fields):
    node = await knowledge.put_node(db, uid, UUID(int=key), KnowledgeWrite(**fields))
    await db.execute(update(KnowledgeNode).where(KnowledgeNode.id == node.id).values(created_at=when))
    return node.id


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["insert", "delete"])
async def test_keyset_retains_the_initial_suffix_when_an_earlier_result_changes(authenticated_client, db_session, test_user, change):
    client, db, uid = authenticated_client, db_session, test_user.id
    root = await save(db, uid, "topic", "项目评审")
    day = datetime(2025, 5, 1)
    rows = []
    for i in range(16):
        rank = 0 if i < 3 else 1 if i < 12 else 2
        title = f"项目评审 {i}" if rank == 0 else f"Lesson {i}"
        when = day + timedelta(minutes=i % 2)
        node_id = await dated(db, uid, 1000 + i, when, kind="insight", title=title,
                              body="项目评审" if rank == 1 else "", parent_id=root.id if rank == 2 else None)
        rows.append((rank, -(i % 2), node_id))
    await db.commit()
    expected = [str(row[2]) for row in sorted(rows)]
    first = await ask(client, "之前关于项目评审有哪些心得？")
    assert nodes(first) == expected[:recall.PAGE]
    if change == "insert":
        await dated(db, uid, 1199, day + timedelta(days=1), kind="insight", title="新写的项目评审心得")
    else:
        # Delete the cursor row itself, not just the first visible item.
        await db.delete(await db.get(KnowledgeNode, UUID(expected[recall.PAGE - 1])))
    await db.commit()
    observed = nodes(first)
    prior = first
    while len(observed) < len(expected):
        prior = await ask(client, "下一页", prior["id"])
        assert prior["reply"]["status"] == "answer" and nodes(prior)
        observed += nodes(prior)
    assert observed == expected


@pytest.mark.asyncio
async def test_all_namesakes_reachable_and_selectable_across_live_changes(authenticated_client, db_session, test_user):
    client, db, uid = authenticated_client, db_session, test_user.id
    other = User(username="other-reader", email="other-reader@example.com", hashed_password="unused")
    db.add(other)
    await db.flush()
    day = datetime(2024, 1, 1)
    count = recall.CHOICE_SIZE * 2 + 1
    books = [await dated(db, uid, 2100 + i, day, kind="book", title="会议", author=f"作者 {i + 1}") for i in range(count)]
    wanted = await save(db, uid, "insight", "最后分支的原文", parent_id=books[-1])
    await save(db, other.id, "book", "会议", author="Foreign author")
    await db.commit()
    first = await ask(client, "之前关于《会议》有哪些心得？")
    assert nodes(first) == list(map(str, books[:6]))
    assert "下一页" in first["reply"]["message"]
    await db.delete(await db.get(KnowledgeNode, books[5]))
    await db.delete(await db.get(KnowledgeNode, books[1]))
    await dated(db, uid, 1900, day, kind="book", title="会议", author="Inserted on the first page")
    await db.commit()
    second = await ask(client, "下一页", first["id"])
    assert nodes(second) == list(map(str, books[6:12]))
    third = await ask(client, "next page", second["id"])
    assert third["reply"]["status"] == "clarify" and nodes(third) == [str(books[-1])]
    assert "1." in third["reply"]["links"][0]["label"] and "作者 13" in third["reply"]["links"][0]["label"]
    last = await ask(client, "下一页", third["id"])
    assert "最后一页" in last["reply"]["message"]
    selected = await ask(client, "第一本", last["id"])
    assert nodes(selected) == [str(wanted.id)]
    # A previously offered UUID is checked against the current title and owner.
    await knowledge.put_node(db, uid, books[-1], KnowledgeWrite(expected_version=1, title="新书名"))
    await db.commit()
    assert "没有找到" in (await ask(client, "第一本", third["id"]))["reply"]["message"]
    client.headers["Authorization"] = f"Bearer {create_access_token({'sub':str(other.id)})}"
    stolen = await ask(client, "第一本", third["id"])
    assert stolen["reply"]["status"] == "clarify" and not nodes(stolen)


@pytest.mark.asyncio
async def test_stale_offset_receipt_asks_for_a_fresh_query(authenticated_client, db_session, test_user):
    turn = await ask(authenticated_client, "之前关于项目评审有哪些心得？")
    row = await db_session.get(ConversationMessage, turn["id"])
    row.pending = {"flow": "recall_page", "query": recall.parse(turn["text"]), "offset": 5, "selected": None}
    await db_session.commit()
    reply = await ask(authenticated_client, "下一页", turn["id"])
    assert reply["reply"]["status"] == "clarify" and "重新发送" in reply["reply"]["message"]


@pytest.mark.asyncio
async def test_empty_verified_scope_retains_a_working_followup_target(authenticated_client, db_session, test_user):
    book = await save(db_session, test_user.id, "book", "评审手册")
    await db_session.commit()
    turn = await ask(authenticated_client, "之前关于《评审手册》有哪些心得？")
    assert turn["reply"]["status"] == "answer" and turn["reply"]["context_node_id"] == str(book.id)
    assert nodes(turn) == [str(book.id)] and "当前范围" in turn["reply"]["message"]
    followup = await ask(authenticated_client, "记一条心得：先写下评审目的。", turn["id"])
    saved = await db_session.get(KnowledgeNode, UUID(followup["reply"]["context_node_id"]))
    assert saved.parent_id == book.id and saved.body == "先写下评审目的。"
