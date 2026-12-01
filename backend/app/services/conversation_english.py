"""English commands exposed by the bilingual conversation and knowledge screens."""
import re

from app.schemas.conversation import MessageLink, MessageReply
from app.schemas.knowledge import KnowledgeWrite
from app.services import knowledge
from app.services.conversation_knowledge import ENGLISH_NOTE, create, exact_nodes, node_link, unlink, unlink_request, visible_title
from app.services.conversation_time import query_day, resolve_day


def is_english(text):
    return bool(re.match(r"[A-Za-z]", text))


def clarification(message, nodes=()):
    return MessageReply(status="clarify", message=message, links=[node_link(n) for n in nodes])


async def list_items(db, uid, kind, search=None):
    nodes = await knowledge.list_nodes(db, uid, kind=kind, q=search, limit=13)
    if not nodes:
        return MessageReply(status="answer", message="No matching items yet.")
    statuses = {"reading": "Reading", "to_read": "To read", "finished": "Finished"}
    lines = [f"{n.title} · {statuses[n.book_status]}" if n.kind == "book" else n.title for n in nodes[:12]]
    links = [node_link(n) for n in nodes[:12]]
    if len(nodes) > 12:
        lines.append("Open the knowledge tree for more items.")
        links.append(MessageLink(label="Open knowledge tree", href="/knowledge"))
    return MessageReply(status="answer", message="\n".join(lines), links=links)


async def respond(db, uid, text, command, context):
    if not is_english(text):
        return None
    key = text.replace("’", "'").casefold().strip().rstrip(".?!")
    if unlink_request(text):
        return await unlink(db, uid, context, command, en=True)
    if key in {"show today's records", "show my records today", "show today's time records", "today's records"}:
        return await query_day(db, uid, resolve_day("今天"), en=True)
    kinds = {"show my bookshelf": "book", "show my books": "book", "list books": "book",
             "show my topics": "topic", "list topics": "topic", "show my lessons": "insight", "list insights": "insight"}
    if key in kinds:
        return await list_items(db, uid, kinds[key])
    search = re.fullmatch(r"(?:search|find)\s+(knowledge|books|topics|insights|lessons)\s*[:：]\s*(.+)", text, re.I)
    if search:
        kind = {"books": "book", "topics": "topic", "insights": "insight", "lessons": "insight"}.get(search[1].lower())
        return await list_items(db, uid, kind, search[2].strip())

    note = ENGLISH_NOTE.fullmatch(text)
    new = re.fullmatch(r"(?:create|add)\s+(?:(?:a|the) )?(topic|book)\s*[:：]?\s+(.+?)[.]?", text, re.I)
    if note or new:
        kind = "insight" if note else new[1].lower()
        body = note[1].strip() if note else None
        title = body.splitlines()[0][:80] if body else visible_title(new[2])
        if not title or len(title) > 300:
            return clarification("Provide a title between 1 and 300 characters.")
        if not note and text.endswith(("?", "？")):
            return clarification("To save an item, send a command such as “Create a topic: System design”.")
        result = await create(db, uid, kind, title, body, context, command)
        if result.status == "clarify":
            result.message = "Choose a unique topic or book that can contain this item."
        elif result.status == "answer":
            result.message = f"“{title}” already exists in this branch."
        else:
            where = f" under “{context.title}”" if context else ""
            origin = " Linked to the original time record." if command.context_source_id else ""
            result.message = f"Saved the {kind} “{title}”{where}.{origin}"
        return result
    marked = re.fullmatch(r'mark\s+(?:"([^"]+)"|“([^”]+)”|《([^》]+)》|(this book))\s+as\s+(to read|reading|finished)[.]?', text, re.I)
    if marked:
        title = next((s for s in marked.groups()[:3] if s), None)
        if context and context.kind == "book" and (not title or title == context.title):
            book = context
        elif title:
            found = await exact_nodes(db, uid, title, "book")
            if len(found) != 1:
                return clarification("Select the matching book first.", found)
            book = found[0]
        else:
            return clarification("Select a book first or supply its full title in quotation marks.")
        desired = marked[5].lower().replace(" ", "_")
        unchanged = book.book_status == desired
        if not unchanged:
            book = await knowledge.put_node(db, uid, book.id, KnowledgeWrite(book_status=desired, expected_version=book.version))
        return MessageReply(status="answer" if unchanged else "saved", message=f"“{book.title}” is marked {marked[5].lower()}.",
                            links=[node_link(book)], context_node_id=book.id)
    return None
