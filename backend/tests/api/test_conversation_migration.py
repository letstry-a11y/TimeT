import asyncio
from pathlib import Path
from uuid import uuid4

from alembic import command as migrations
from alembic.config import Config
import pytest
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from app.db.base import Base
from app.db.session import make_database_engine
from app.models.conversation import ConversationMessage
from app.models.user import User
from app.schemas.conversation import MessageIn
from app.services import conversation


@pytest.mark.asyncio
@pytest.mark.parametrize("startup_created_tables", [False, True])
async def test_version_007_preserves_accounts_and_preexisting_receipts(tmp_path, monkeypatch, startup_created_tables):
    backend = Path(__file__).resolve().parents[2]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    url = f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}"
    monkeypatch.setattr(settings, "DATABASE_URL", url)
    await asyncio.to_thread(migrations.upgrade, config, "005_deliverables")
    engine = make_database_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    message = MessageIn(client_message_id=uuid4(), text="Create a topic: Design")
    earlier = None
    try:
        async with factory.begin() as db:
            user = User(username="existing", email="existing@example.test", hashed_password="test")
            db.add(user)
        if startup_created_tables:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with factory() as db:
                earlier = await conversation.send(db, user, message)
        await asyncio.to_thread(migrations.upgrade, config, "007_conversation")
        # Exercise the current application only after applying its additional tables.
        await asyncio.to_thread(migrations.upgrade, config, "head")
        async with factory() as db:
            preserved = await db.get(User, user.id)
            assert preserved.email == "existing@example.test"
            written = await conversation.send(db, preserved, message)
            if earlier:
                assert written == earlier
            assert (await conversation.history(db, user.id, 10, None)).items == [written]
        async with engine.connect() as conn:
            def verify(sync):
                inspector = inspect(sync)
                table = ConversationMessage.__table__
                assert {column["name"] for column in inspector.get_columns(table.name)} == set(table.columns.keys())
                assert {i["name"] for i in inspector.get_indexes(table.name)} == {i.name for i in table.indexes}
                assert any(u["column_names"] == ["user_id", "client_message_id"] for u in inspector.get_unique_constraints(table.name))
            await conn.run_sync(verify)
        await asyncio.to_thread(migrations.downgrade, config, "005_deliverables")
        async with factory() as db:
            assert await db.scalar(select(User.email).where(User.id == user.id)) == "existing@example.test"
    finally:
        await engine.dispose()
