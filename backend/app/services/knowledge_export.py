"""Portable, authenticated Markdown export of a single node or its descendants."""
import html
import re
from dataclasses import dataclass
from datetime import datetime
from tempfile import SpooledTemporaryFile
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import literal, select, union_all

from app.models.journal import DailyActivity
from app.models.knowledge import KnowledgeNode, KnowledgeSource
from app.models.time_log import TimeLog
from app.services.journal import BEIJING, local_day
from app.services.knowledge import confirmed_source_conditions


PUBLIC_SITE = "https://time.trackinbal.win"
KINDS = {"topic": "主题", "book": "书籍", "insight": "心得"}
BOOK_STATUS = {"to_read": "想读", "reading": "在读", "finished": "已读完"}


def inline_text(value):
    # Metadata stays on one line and never becomes Markdown syntax or active HTML.
    clean = html.escape(" ".join(value.split()), quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|~\-])", r"\\\1", clean)


def literal_block(value):
    # Preserve multiline original text, even when it contains code-fence delimiters.
    fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", value)), default=0))
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return f"{fence}text\n{value}\n{fence}\n\n"


def _query(owner, root, branch, now):
    nodes = select(KnowledgeNode.id, KnowledgeNode.user_id).where(KnowledgeNode.user_id == owner, KnowledgeNode.id == root)
    selected = nodes.cte("selected", recursive=branch)
    if branch:
        # Both equality keys come from the previous step, allowing the owner /
        # parent index to find just the children at each depth.
        selected = selected.union(select(KnowledgeNode.id, KnowledgeNode.user_id).where(
            KnowledgeNode.user_id == selected.c.user_id, KnowledgeNode.parent_id == selected.c.id,
        ))
    confirmed = []
    for source_type, model in (("timelog", TimeLog), ("activity", DailyActivity)):
        stmt = select(KnowledgeSource.node_id, literal(source_type).label("source_type"),
                      model.id.label("source_id"), model.start_time, model.end_time, model.note
                      ).join(selected, selected.c.id == KnowledgeSource.node_id
                      ).join(model, model.id == KnowledgeSource.source_id).where(
            KnowledgeSource.source_type == source_type, *confirmed_source_conditions(model, owner, now),
        )
        confirmed.append(stmt)
    sources = union_all(*confirmed).cte("confirmed")
    return select(
        KnowledgeNode.id, KnowledgeNode.parent_id, KnowledgeNode.title, KnowledgeNode.kind, KnowledgeNode.body,
        KnowledgeNode.book_status, KnowledgeNode.author, KnowledgeNode.archived, KnowledgeNode.source_count,
        sources.c.source_type, sources.c.source_id, sources.c.start_time, sources.c.end_time, sources.c.note,
    ).join(selected, selected.c.id == KnowledgeNode.id).outerjoin(sources, sources.c.node_id == KnowledgeNode.id
    ).where(KnowledgeNode.user_id == owner).order_by(KnowledgeNode.id, sources.c.start_time, sources.c.source_type, sources.c.source_id)


@dataclass
class Section:
    title: str
    parent: UUID | None
    start: int
    end: int = 0


class MarkdownExport:
    def __init__(self):
        self.content = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
        self.sections = {}
        self.children = {}

    def write(self, value):
        self.content.write(value.encode("utf-8"))

    def chunks(self, root):
        # Iteration handles trees deeper than Python's recursion limit. Sibling
        # insertion order follows the stable UUID sort in the snapshot query.
        stack = [(root, 0)]
        visited = set()
        # Sending each heading separately would schedule two thread-pool/ASGI
        # writes per short item on large branch downloads.
        pending = bytearray()
        chunk_size = 65536
        try:
            while stack:
                node_id, depth = stack.pop()
                if node_id in visited:
                    continue
                visited.add(node_id)
                section = self.sections[node_id]
                heading = f"{'#' * min(6, depth + 1)} {inline_text(section.title)}\n\n"
                if depth:
                    heading += f"第 {depth + 1} 层 · [上级条目]({PUBLIC_SITE}/knowledge?node={section.parent})\n\n"
                pending.extend(heading.encode("utf-8"))
                if len(pending) >= chunk_size:
                    yield bytes(pending)
                    pending.clear()
                self.content.seek(section.start)
                remaining = section.end - section.start
                while remaining:
                    chunk = self.content.read(min(remaining, chunk_size - len(pending)))
                    if not chunk:
                        raise OSError("The export file ended before the current section")
                    remaining -= len(chunk)
                    pending.extend(chunk)
                    if len(pending) >= chunk_size:
                        yield bytes(pending)
                        pending.clear()
                stack.extend((child, depth + 1) for child in reversed(self.children.get(node_id, ())))
            if pending:
                yield bytes(pending)
        finally:
            self.content.close()


async def export_markdown(db, owner, root, *, branch=False):
    # All reads share one SQL statement, so titles, hierarchy and source notes
    # belong to the same snapshot even if an edit arrives during this export.
    result = await db.stream(_query(owner, root, branch, datetime.utcnow()).execution_options(yield_per=32))
    export = MarkdownExport()
    last_id = None
    remaining = 0

    def finish_section():
        if last_id is not None:
            if remaining:
                export.write(f"\n{remaining} 条原始记录已不可用。\n")
            export.write("\n")
            export.sections[last_id].end = export.content.tell()

    try:
        async for row in result:
            if row.id != last_id:
                finish_section()
                last_id, remaining = row.id, row.source_count
                export.sections[row.id] = Section(row.title, row.parent_id, export.content.tell())
                export.children.setdefault(row.parent_id, []).append(row.id)
                metadata = [KINDS[row.kind]]
                if row.book_status:
                    metadata.append(BOOK_STATUS[row.book_status])
                if row.archived:
                    metadata.append("已归档")
                export.write(" · ".join(metadata) + f" · [在知识树中查看]({PUBLIC_SITE}/knowledge?node={row.id})\n\n")
                if row.author:
                    export.write(f"作者　{inline_text(row.author)}\n\n")
                if row.body:
                    export.write(literal_block(row.body))
                if row.source_count:
                    export.write("**关联记录（北京时间）**\n\n")
            if row.source_id is not None:
                remaining -= 1
                start = (row.start_time + BEIJING).strftime("%Y-%m-%d %H:%M")
                end = (row.end_time + BEIJING).strftime("%Y-%m-%d %H:%M")
                page, anchor = ("tracker", "log") if row.source_type == "timelog" else ("dashboard", "entry")
                url = f"{PUBLIC_SITE}/{page}?day={local_day(row.start_time)}#{anchor}-{row.source_id}"
                note = " · " + inline_text(row.note) if row.note else ""
                export.write(f"- [{start} – {end}]({url}){note}\n")
        finish_section()
        if root not in export.sections:
            raise HTTPException(404, "Knowledge node not found")
        return export
    except BaseException:
        export.content.close()
        raise
    finally:
        await result.close()
