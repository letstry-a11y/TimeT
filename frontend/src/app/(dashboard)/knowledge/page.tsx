"use client";

import { createContext, FormEvent, ReactNode, Suspense, useContext, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Archive, ArrowLeft, ArrowRight, BookOpen, BookOpenCheck, ChevronDown, ChevronRight, Download, FileText, GitBranch, Inbox, Layers, Link2, MessageCircle, Search, X } from "lucide-react";
import { ReadAloud } from "@/components/journal/ReadAloud";
import { useTranslation } from "@/i18n";
import api from "@/lib/api";
import { useTimeTrackerChanges } from "@/lib/useTimeTrackerChanges";
import { dayLabel, shiftDay, today, useApiRead } from "@/lib/journal";
import { bookLabel, isKnowledgeId, KnowledgeKind, knowledgeLink, KnowledgeNode, KnowledgeSource, KnowledgeSummary, KnowledgeView, kindLabel, nodeApi, nodeListApi, pagePath, readKnowledgePeriod, readView, sourceLink } from "@/lib/knowledge";
import "./knowledge.css";

const BrowserContext = createContext({ zh: true, revision: 0, params: new URLSearchParams(), selected: "" });
const viewIcons = { tree: GitBranch, books: BookOpen, inbox: Inbox, archive: Archive };
const titles = {
  tree: ["主题树", "Topic tree"], books: ["书架", "Bookshelf"], inbox: ["待整理", "Inbox"], archive: ["已归档", "Archive"],
} satisfies Record<KnowledgeView, string[]>;
const kinds = { topic: GitBranch, book: BookOpen, insight: FileText };
const PAGE_SIZE = 20;
const SEARCH_LIMIT = 300;

function IconMark({ kind }: { kind: KnowledgeKind }) {
  const Icon = kinds[kind];
  return <span className={"kn-mark kn-mark-" + kind} aria-hidden="true"><Icon size={18} strokeWidth={1.6} /></span>;
}

function Notice({ children, action, retry }: { children: ReactNode; action?: ReactNode; retry?: () => void }) {
  const { zh } = useContext(BrowserContext);
  return <div className="kn-notice" role="status"><span>{children}</span>{retry && <button type="button" className="kn-inline" onClick={retry}>{zh ? "重试" : "Retry"}</button>}{action}</div>;
}

function Pages<T>({ path, children, empty, label, size = PAGE_SIZE, refresh = 0 }: {
  path: string; children: (items: T[], page: number) => ReactNode; empty: ReactNode; label: string; size?: number; refresh?: number;
}) {
  const { zh, revision } = useContext(BrowserContext);
  const [page, setPage] = useState(0);
  const { data, error, reload } = useApiRead<T[]>(pagePath(path, page, size), revision + ":" + refresh);
  // An agent can move the last item from this page while it is open.
  useEffect(() => { if (page > 0 && data?.length === 0) setPage(n => Math.max(0, n - 1)); }, [page, data]);
  return <>
    {error && <Notice retry={reload}>{zh ? "暂时无法读取列表。" : "Could not load this list."}</Notice>}
    {data ? data.length > 0 ? children(data.slice(0, size), page) : page === 0 ? empty : null
      : !error && <Notice>{zh ? "读取中…" : "Loading…"}</Notice>}
    {(page > 0 || (data?.length ?? 0) > size) && <nav className="kn-pages" aria-label={label}>
      <button type="button" disabled={page === 0 || !data} onClick={() => setPage(n => n - 1)}>{zh ? "上一页" : "Previous"}</button>
      <span aria-live="polite">{zh ? "第 " + (page + 1) + " 页" : "Page " + (page + 1)}</span>
      <button type="button" disabled={!data || data.length <= size} onClick={() => setPage(n => n + 1)}>{zh ? "下一页" : "Next"}</button>
    </nav>}
  </>;
}

function NodeList({ nodes, tree = false, ancestors = [], firstOpen = false }: {
  nodes: KnowledgeSummary[]; tree?: boolean; ancestors?: string[]; firstOpen?: boolean;
}) {
  return <ul className="kn-list">{nodes.filter(node => !ancestors.includes(node.id)).map((node, i) =>
    <NodeRow key={node.id} node={node} tree={tree} ancestors={ancestors} initialOpen={firstOpen && i === 0} />
  )}</ul>;
}

function NodeRow({ node, tree, ancestors, initialOpen }: {
  node: KnowledgeSummary; tree: boolean; ancestors: string[]; initialOpen: boolean;
}) {
  const { zh, params, selected } = useContext(BrowserContext);
  const [open, setOpen] = useState(initialOpen);
  const expandable = tree && node.kind !== "insight";
  const meta = node.kind === "book" ? node.author : tree ? null : kindLabel(node.kind, zh);
  return <li className="kn-entry">
    <div className={"kn-row" + (selected === node.id ? " kn-selected" : "")}>
      {expandable ? <button type="button" className="kn-toggle" aria-expanded={open}
        aria-label={(open ? (zh ? "收起 " : "Collapse ") : (zh ? "展开 " : "Expand ")) + node.title}
        onClick={() => setOpen(!open)}>{open ? <ChevronDown size={17} /> : <ChevronRight size={17} />}</button>
        : tree && <span className="kn-join" aria-hidden="true" />}
      <Link className="kn-entry-link" data-entry-id={node.id} href={knowledgeLink(params, { node: node.id })} scroll={false} aria-current={selected === node.id ? "page" : undefined}>
        <IconMark kind={node.kind} /><span className="kn-entry-main"><strong>{node.title}</strong>{meta && <small>{meta}</small>}</span>
        {node.archived && <span className="kn-archived">{zh ? "已归档" : "Archived"}</span>}
        {node.kind === "book" && <span className={"kn-status kn-status-" + node.book_status}>{bookLabel(node.book_status, zh)}</span>}
        {!tree && <ChevronRight className="kn-more" size={15} aria-hidden="true" />}
      </Link>
    </div>
    {expandable && open && <div className={"kn-branches" + (ancestors.length >= 3 ? " kn-deep" : "")}>
      <Pages<KnowledgeSummary> path={nodeListApi + "&parent_id=" + node.id} label={node.title} empty={<p className="kn-branch-empty">{zh ? "暂无子条目" : "No entries here yet"}</p>}>
        {items => <NodeList nodes={items} tree ancestors={[...ancestors, node.id]} />}
      </Pages>
    </div>}
  </li>;
}

function StatusTag({ node }: { node: KnowledgeNode }) {
  const { zh } = useContext(BrowserContext);
  if (node.kind !== "book") return null;
  return <span className={"kn-status kn-status-" + node.book_status}>{bookLabel(node.book_status, zh)}</span>;
}

function Sources({ items, node }: { items: KnowledgeSource[]; node?: KnowledgeNode }) {
  const { zh } = useContext(BrowserContext);
  return <ul className="kn-sources">{items.map(item => {
    const href = sourceLink(item);
    const label = item.source_type === "timelog" ? (zh ? "时间记录" : "Time entry") : (zh ? "生活记录" : "Life activity");
    const context = new URLSearchParams({ source_type: item.source_type, source_id: item.source_id });
    if (node) context.set("around", node.id);
    else { context.set("intent", "knowledge"); context.set("compose", "extract"); }
    if (item.day) context.set("day", item.day);
    return <li key={item.source_type + item.source_id}>{href && item.day ? <Link href={href} className="kn-source-link">
      <span><small>{dayLabel(item.day, zh, { year: "numeric", month: "short", day: "numeric" })} · {label}</small>
        {item.start_time && <b>{sourceInterval(item.start_time, item.end_time, zh)}</b>}
        {item.note && <span>{item.note}</span>}</span><ArrowRight size={15} aria-hidden="true" />
    </Link> : <span className="kn-source-gone">{label} · {zh ? "原记录已不可用" : "Original entry unavailable"}</span>}
      {item.available && isKnowledgeId(item.goal_id) && item.goal_title && <Link className="kn-source-edit" href={"/knowledge?goal_id=" + item.goal_id}>
        {zh ? "来源目标" : "Source goal"} · {item.goal_title}
      </Link>}
      <Link className="kn-source-edit" href={"/conversation?" + context}><MessageCircle size={13} aria-hidden="true" />
        {node ? (zh ? "在对话中调整关联" : "Edit link in chat") : (zh ? "从这条记录提炼心得" : "Capture an insight from this entry")}
      </Link></li>;
  })}</ul>;
}

function SourceRows({ node }: { node: KnowledgeNode }) {
  const { zh } = useContext(BrowserContext);
  return <section className="kn-section">
    <h3><Link2 size={17} aria-hidden="true" />{zh ? "关联的时间记录" : "Linked time entries"}<span>{node.source_count}</span></h3>
    <Pages<KnowledgeSource> path={nodeApi + "/" + node.id + "/sources"} label={zh ? "来源分页" : "Source pages"} empty={<Notice>{zh ? "暂无关联记录" : "No linked entries"}</Notice>}>
      {items => <Sources items={items} node={node} />}
    </Pages>
  </section>;
}

function RecentSources() {
  const { zh } = useContext(BrowserContext);
  const [revision, setRevision] = useState(0);
  useTimeTrackerChanges(["time"], () => setRevision(v => v + 1));
  const end = today(), start = shiftDay(end, -6);
  const path = "/api/v1/knowledge/sources?unlinked=true&from_day=" + start + "&to_day=" + end;
  return <>
    <p className="kn-candidate-range">{dayLabel(start, zh, { month: "short", day: "numeric" })} – {dayLabel(end, zh, { month: "short", day: "numeric" })}
      {zh ? "（北京时间）· 尚未关联知识的实际时间记录和生活记录" : " (Beijing time) · Actual time entries and life activities without linked knowledge"}</p>
    <Pages<KnowledgeSource> key={path} path={path} label={zh ? "近期记录分页" : "Recent entry pages"} size={4} refresh={revision}
      empty={<Notice>{zh ? "这段时间内没有可展示的记录。" : "No entries to show for this period."}</Notice>}>
      {items => <Sources items={items} />}
    </Pages>
  </>;
}

function SourceCandidates() {
  const { zh } = useContext(BrowserContext);
  const [open, setOpen] = useState(false);
  return <details className="kn-source-candidates" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><ChevronRight size={16} aria-hidden="true" />{zh ? "从近期记录找心得" : "Find insights in recent time entries"}</summary>
    {open && <RecentSources />}
  </details>;
}

// Offset-aware timestamps are shown on the same Beijing day as the time journal.
function sourceClock(value: string) {
  if (/^\d{2}:\d{2}/.test(value)) return value.slice(0, 5);
  const date = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : value + "Z");
  return Number.isNaN(date.valueOf()) ? "" : date.toLocaleTimeString("en-GB", { timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}

function sourceInterval(start: string, end: string | null, zh: boolean) {
  if (!end) return sourceClock(start);
  const beijingDay = (moment: string) => Math.floor((Date.parse(moment) + 8 * 3_600_000) / 86_400_000);
  const days = beijingDay(end) - beijingDay(start);
  const rollover = days > 0 ? zh ? (days === 1 ? "（次日）" : "（" + days + " 天后）") : " (+" + days + (days === 1 ? " day)" : " days)") : "";
  return sourceClock(start) + "–" + sourceClock(end) + rollover;
}

function ParentLink({ id }: { id: string }) {
  const { params, zh, revision } = useContext(BrowserContext);
  const { data } = useApiRead<KnowledgeNode>(nodeApi + "/" + id, revision);
  return <Link className="kn-parent" href={knowledgeLink(params, { node: id })} scroll={false}><Layers size={14} aria-hidden="true" />
    {zh ? "归属 · " : "Filed in · "}{data?.title || (zh ? "上级条目" : "Parent entry")}<ChevronRight size={13} aria-hidden="true" /></Link>;
}

function ExportKnowledge({ node }: { node: KnowledgeNode }) {
  const { zh } = useContext(BrowserContext);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  async function download(scope: "node" | "branch") {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller; setBusy(true); setFailed(false);
    try {
      const { data } = await api.get<Blob>(nodeApi + "/" + node.id + "/export", {
        params: { scope }, responseType: "blob", signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(data);
      const anchor = document.createElement("a");
      anchor.href = url; anchor.download = "knowledge-" + node.id + ".md";
      document.body.appendChild(anchor); anchor.click(); anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      if (!controller.signal.aborted) { request.current = null; setBusy(false); }
    }
  }
  return <details className="kn-export"><summary><Download size={15} />{zh ? "导出 Markdown" : "Export Markdown"}</summary>
    <div><button type="button" disabled={busy} onClick={() => void download("node")}>{zh ? "导出当前条目" : "Download this entry"}</button>
    {node.kind !== "insight" && <button type="button" disabled={busy} onClick={() => void download("branch")}>{zh ? "导出整个分支" : "Download this branch"}</button>}</div>
    <span role="status">{busy ? (zh ? "正在准备文件…" : "Preparing file…") : failed ? (zh ? "导出失败，请再试一次。" : "Export failed. Please retry.") : ""}</span>
  </details>;
}

function Detail({ id, back }: { id: string; back: string }) {
  const { zh, revision } = useContext(BrowserContext);
  const valid = isKnowledgeId(id);
  const { data: node, error, reload } = useApiRead<KnowledgeNode>(valid ? nodeApi + "/" + id : null, revision);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus({ preventScroll: true }); }, [node?.id]);
  const addLabel = node?.archived || node?.kind === "insight" ? (zh ? "在对话中整理" : "Organize in chat") : (zh ? "在对话中记心得" : "Add an insight in chat");
  return <article className="kn-panel kn-detail" aria-label={zh ? "条目详情" : "Entry details"}>
    <Link className="kn-back" href={back} scroll={false}><ArrowLeft size={15} aria-hidden="true" />{zh ? "返回列表" : "Back to list"}</Link>
    {(!valid || error) && <Notice retry={valid ? reload : undefined}>{zh ? "无法打开这个条目，请检查链接或返回列表。" : "Could not open this entry. Check the link or return to the list."}</Notice>}
    {!node && valid && !error && <Notice>{zh ? "正在打开条目…" : "Opening entry…"}</Notice>}
    {node && <>
      <div className="kn-detail-intro"><IconMark kind={node.kind} /><span>{kindLabel(node.kind, zh)}</span><StatusTag node={node} />{node.archived && <span className="kn-archived">{zh ? "已归档" : "Archived"}</span>}</div>
      <h2 ref={heading} tabIndex={-1}>{node.title}</h2>
      {node.kind === "book" && node.author && <p className="kn-author">{node.author}</p>}
      {node.parent_id && <ParentLink id={node.parent_id} />}
      {node.body && <p className="kn-body">{node.body}</p>}
      {node.kind === "insight" && <ReadAloud text={[node.title, node.body].filter(Boolean).join("\n")} kind="insight" zh={zh} />}
      {node.kind !== "insight" && <section className="kn-section"><h3>{node.kind === "book" ? <BookOpenCheck size={17} /> : <GitBranch size={17} />}{node.kind === "book" ? (zh ? "读书心得" : "Reading notes") : (zh ? "主题下的条目" : "Entries in this topic")}</h3>
        <Pages<KnowledgeSummary> key={node.id} path={nodeListApi + "&parent_id=" + node.id + (node.archived ? "&archived=all" : "")} label={node.title}
          empty={<p className="kn-subtle">{node.kind === "book" ? (zh ? "这本书还没有心得。" : "No reading notes yet.") : (zh ? "这个主题下还没有条目。" : "No entries in this topic yet.")}</p>}>
          {items => <NodeList nodes={items} ancestors={[node.id]} />}
        </Pages></section>}
      {node.source_count > 0 && <SourceRows key={node.id} node={node} />}
      <div className="kn-detail-actions"><Link className="kn-chat-secondary" href={"/conversation?around=" + node.id}><MessageCircle size={16} />{addLabel}<ArrowRight size={15} /></Link><ExportKnowledge node={node} /></div>
    </>}
  </article>;
}

function EmptyShelf({ view, search, source, conversation }: { view: KnowledgeView; search: boolean; source: boolean; conversation: string }) {
  const { zh } = useContext(BrowserContext);
  const Icon = search ? Search : source ? Link2 : viewIcons[view];
  const title = search ? (zh ? "没有找到匹配的条目" : "No matching entries") : source ? (zh ? "这条记录还没有关联知识" : "No knowledge linked to this entry")
    : ({ tree: ["还没有主题", "No topics yet"], books: ["书架上还没有书", "Your bookshelf is empty"], inbox: ["暂无待整理条目", "Your inbox is clear"], archive: ["还没有归档条目", "No archived entries"] }[view][zh ? 0 : 1]);
  const hint = search ? (zh ? "换一个书名、作者或正文里的词试试。" : "Try another title, author or word from an entry.")
    : source ? (zh ? "可以从这段经历记下一个发现。" : "Capture an insight from this experience.")
    : ({ tree: ["从一个关心的主题开始，把相关的书和经验放在一起。", "Start with a topic that brings related books and insights together."], books: ["告诉我书名和作者，就能在这里找到它。", "Share a title and author in chat to add a book."], inbox: ["还没归入主题的书和心得会出现在这里。", "Books and insights without a home appear here."], archive: ["归档的知识仍可打开和查阅。", "Archived knowledge stays available to read."] }[view][zh ? 0 : 1]);
  const compose = source ? "extract" : view === "books" ? "book" : "topic";
  const action = source ? (zh ? "从记录提炼心得" : "Capture an insight") : view === "books" ? (zh ? "记下第一本书" : "Add your first book") : (zh ? "创建第一个主题" : "Create your first topic");
  return <div className="kn-empty"><span className="kn-empty-icon"><Icon size={29} strokeWidth={1.3} aria-hidden="true" /></span><h3>{title}</h3><p>{hint}</p>
    {!search && (source || view === "tree" || view === "books") && <Link className="kn-inline" href={conversation + "&compose=" + compose}>{action}<ArrowRight size={15} /></Link>}
  </div>;
}

function TopicTree({ path, conversation }: { path: string; conversation: string }) {
  const { zh, revision, params } = useContext(BrowserContext);
  const inbox = useApiRead<KnowledgeSummary[]>(nodeListApi + "&inbox=true&limit=3", revision);
  const unfiled = inbox.data ?? [];
  const hasUnfiled = unfiled.length > 0;
  return <>
    <Pages<KnowledgeSummary> path={path} label={zh ? "主题分页" : "Topic pages"}
      empty={hasUnfiled ? <div className="kn-tree-start"><p>{zh ? "还没有主题，可以先为这些条目创建一个。" : "Create a topic for the books and insights below."}</p>
        <Link className="kn-inline" href={conversation + "&compose=topic"}>{zh ? "在对话中创建主题" : "Create a topic in chat"}<ArrowRight size={14} /></Link></div>
      : inbox.data || inbox.error ? <EmptyShelf view="tree" search={false} source={false} conversation={conversation} /> : <Notice>{zh ? "读取中…" : "Loading…"}</Notice>}>
      {(items, page) => <NodeList nodes={items} tree firstOpen={page === 0} />}
    </Pages>
    {inbox.error && <Notice retry={inbox.reload}>{zh ? "暂时无法读取待整理条目。" : "Could not load unfiled entries."}</Notice>}
    {hasUnfiled && <section className="kn-section"><div className="kn-inbox-title"><h3><Inbox size={16} />{zh ? "待归入主题" : "Unfiled entries"}</h3>
      <Link className="kn-inline" href={knowledgeLink(params, { view: "inbox", node: null, q: null })} scroll={false}>{zh ? "打开收件箱" : "Open inbox"}<ArrowRight size={13} /></Link></div>
      <NodeList nodes={unfiled} /></section>}
  </>;
}

function KnowledgeBrowser() {
  const { isZh: zh } = useTranslation();
  const router = useRouter();
  const searchParams = useSearchParams();
  const params = new URLSearchParams(searchParams.toString());
  const view = readView(params.get("view"));
  const requestedStatus = params.get("book_status");
  const status = requestedStatus === "to_read" || requestedStatus === "reading" || requestedStatus === "finished" ? requestedStatus : "";
  const q = (params.get("q") || "").trim().slice(0, SEARCH_LIMIT);
  const selected = params.get("node") || "";
  const kind = params.get("kind");
  const kindFilter = kind === "insight" || kind === "book";
  const invalidKind = kind !== null && (!kindFilter || (kind === "insight" && view === "books"));
  const goalId = params.get("goal_id");
  const goalScoped = isKnowledgeId(goalId);
  const sourceType = params.get("source_type");
  const sourceId = params.get("source_id");
  const hasSource = (sourceType === "timelog" || sourceType === "activity") && isKnowledgeId(sourceId);
  const invalidSource = (params.has("source_type") || params.has("source_id")) && !hasSource;
  const period = readKnowledgePeriod(params);
  const invalidGoal = params.has("goal_id") && !goalScoped;
  const invalidScope = invalidSource || invalidGoal || invalidKind || period === null;
  const listRef = useRef<HTMLElement>(null);
  const previous = useRef("");
  useEffect(() => {
    const from = previous.current;
    previous.current = selected;
    if (!window.matchMedia("(max-width: 1080px)").matches) return;
    if (selected) {
      document.querySelector(".kn-detail")?.scrollIntoView({ block: "start" });
    } else if (from) {
      const list = listRef.current;
      const row = isKnowledgeId(from) ? list?.querySelector<HTMLElement>('[data-entry-id="' + from + '"]') : null;
      (row ?? list)?.focus();
    }
  }, [selected]);
  const [input, setInput] = useState(q);
  const [revision, setRevision] = useState(0);
  useEffect(() => { setInput(q); }, [q]);
  useTimeTrackerChanges(goalScoped ? ["knowledge", "time", "goals"] : selected || period?.period_basis === "source" ? ["knowledge", "time"] : ["knowledge"], () => setRevision(v => v + 1));
  const goal = useApiRead<{ title: string; year: number; quarter: number | null; is_archived: boolean }>(goalScoped ? "/api/v1/goals/" + goalId : null, revision);
  const apiParams = new URLSearchParams();
  if (q) apiParams.set("q", q);
  if (kindFilter) apiParams.set("kind", kind);
  if (period) {
    for (const [key, value] of Object.entries(period)) apiParams.set(key, value);
    apiParams.set("archived", "all");
  }
  if (goalScoped) apiParams.set("goal_id", goalId);
  if (hasSource) { apiParams.set("source_type", sourceType); apiParams.set("source_id", sourceId); }
  if (view === "archive") apiParams.set("archived", "archived");
  if (!hasSource) {
    if (view === "books") {
      apiParams.set("kind", "book");
      if (status) apiParams.set("book_status", status);
    }
    if (view === "inbox") apiParams.set("inbox", "true");
    if (view === "tree" && !q && !goalScoped && !period && !kindFilter) { apiParams.set("kind", "topic"); apiParams.set("roots_only", "true"); }
  }
  const filters = apiParams.toString();
  const path = nodeListApi + (filters ? "&" + filters : "");
  const tree = view === "tree" && !q && !hasSource && !goalScoped && !period && !kindFilter;
  const conversation = "/conversation?intent=knowledge" + (hasSource ? "&source_type=" + sourceType + "&source_id=" + sourceId : "");
  const bookshelf = view === "books" && !hasSource && !goalScoped && !period && !invalidScope && !q && !status;
  const chatHref = conversation + (hasSource ? "&compose=extract" : bookshelf ? "&compose=reading-history" : "");
  const chatLabel = bookshelf ? (zh ? "从阅读记录找书" : "Find books in past reading") : (zh ? "对话记知识" : "Capture in chat");
  const back = knowledgeLink(params, { node: null });
  const scopeLabel = invalidScope ? (zh ? "筛选链接无效" : "Invalid filter link")
    : hasSource ? (zh ? "来自这条记录的知识" : "Knowledge from this entry")
    : view === "tree" ? (zh ? "全部知识" : "All knowledge") : titles[view][zh ? 0 : 1];
  const goalEmpty = q ? (zh ? "这个目标下没有匹配的条目。" : "No entries for this goal match your search.")
    : (zh ? "这个目标的已完成记录中，还没有符合筛选条件的书或心得。" : "No matching books or insights are linked to completed entries for this goal.");
  function search(event: FormEvent) {
    event.preventDefault();
    router.push(knowledgeLink(params, { node: null, q: input.trim().slice(0, SEARCH_LIMIT) }), { scroll: false });
  }
  return <BrowserContext.Provider value={{ zh, revision, params, selected }}><div lang={zh ? "zh-CN" : "en"} className={"journal-page kn-page" + (selected ? " kn-has-detail" : "")}>
    <header className="kn-header"><div><h1>{zh ? "知识库" : "Knowledge"}</h1><p>{zh ? "按主题查阅读过的书和积累的经验。" : "Explore books and insights by topic."}</p></div>
      <Link className="kn-chat" href={chatHref}><MessageCircle size={17} />{chatLabel}</Link>
    </header>
    <div className="kn-layout"><section ref={listRef} tabIndex={-1} className="kn-panel kn-browser" aria-label={zh ? "浏览知识" : "Browse knowledge"}>
      <form className="kn-search" role="search" onSubmit={search}><Search size={18} aria-hidden="true" /><input aria-label={zh ? "搜索书名、作者或正文" : "Search titles, authors or contents"} placeholder={zh ? "搜索书名、作者或正文" : "Search titles, authors or contents"} value={input} maxLength={SEARCH_LIMIT} onChange={e => setInput(e.target.value)} />
        {q && <Link className="kn-clear" href={knowledgeLink(params, { q: null, node: null })} aria-label={zh ? "清除搜索" : "Clear search"} scroll={false}><X size={15} /></Link>}
        <button type="submit">{zh ? "搜索" : "Search"}</button>
      </form>
      <nav className="kn-nav" aria-label={zh ? "知识视图" : "Knowledge views"}>{(Object.keys(titles) as KnowledgeView[]).map(v => {
        const Icon = viewIcons[v];
        return <Link key={v} aria-current={!hasSource && !invalidScope && view === v ? "page" : undefined} href={knowledgeLink(params, { view: v === "tree" ? null : v, node: null, q: null, book_status: null, kind: null, source_type: null, source_id: null })} scroll={false}><Icon size={16} aria-hidden="true" /><span>{titles[v][zh ? 0 : 1]}</span></Link>;
      })}</nav>
      {view === "books" && !hasSource && !invalidScope && <label className="kn-book-filter">
        {zh ? "阅读状态" : "Reading status"}<select value={status} onChange={e => router.push(knowledgeLink(params, { book_status: e.target.value || null, node: null }), { scroll: false })}>
          <option value="">{zh ? "全部" : "All"}</option>{(["to_read", "reading", "finished"] as const).map(s => <option key={s} value={s}>{bookLabel(s, zh)}</option>)}
        </select></label>}
      {kindFilter && <div className="kn-scope"><span>{kind === "insight" ? (zh ? "只看心得" : "Insights only") : (zh ? "只看书籍" : "Books only")}</span>
        <Link href={knowledgeLink(params, { kind: null, node: null })} scroll={false}><X size={12}/>{zh ? "显示全部种类" : "Show all kinds"}</Link></div>}
      {period && <div className="kn-scope"><span>{period.period_basis === "added" ? (zh ? "知识登记日期" : "Date added") : (zh ? "来源记录日期" : "Date of original record")} · {period.from_day} – {period.to_day}</span>
        <Link href={knowledgeLink(params, { period_basis: null, from_day: null, to_day: null, node: null })} scroll={false}><X size={12}/>{zh ? "清除日期" : "Clear dates"}</Link></div>}
      {goalScoped && <div className="kn-scope"><span>{zh ? "关联目标" : "Linked goal"} · {goal.data?.title ?? (goal.error ? (zh ? "目标暂不可用" : "Goal unavailable") : (zh ? "读取中…" : "Loading…"))}
        {goal.data && !goal.data.is_archived && <> · <Link href={"/goals?year=" + goal.data.year + (goal.data.quarter ? "&quarter=" + goal.data.quarter : "") + "#goal-" + goalId}>{zh ? "查看目标" : "View goal"}</Link></>}</span>
        <Link href={knowledgeLink(params, { goal_id: null, node: null })} scroll={false}><X size={12}/>{zh ? "清除目标" : "Clear goal"}</Link></div>}
      {(hasSource || invalidScope || q) && <div className="kn-scope"><span>{scopeLabel}{q && " · “" + q + "”"}</span><Link href={knowledgeLink(params, { source_type: null, source_id: null, goal_id: invalidGoal ? null : goalId, kind: invalidKind ? null : kind, ...(period === null ? { period_basis: null, from_day: null, to_day: null } : {}), q: null, node: null })} scroll={false}><X size={12} />{zh ? "清除" : "Clear"}</Link></div>}
      {view === "inbox" && !q && !hasSource && !goalScoped && !period && !kindFilter && !invalidScope && <SourceCandidates />}
      {tree && !invalidScope ? <TopicTree path={path} conversation={conversation} /> : !invalidScope && <Pages<KnowledgeSummary> key={path} path={path} label={zh ? "知识列表分页" : "Knowledge list pages"}
        empty={goalScoped ? <Notice>{goalEmpty}</Notice> : period || kindFilter ? <Notice>{zh ? "没有符合筛选条件的条目。" : "No entries match these filters."}</Notice> : view === "books" && status && !q && !hasSource ? <Notice>{zh ? "此阅读状态下还没有书。" : "No books with this reading status."}</Notice> : <EmptyShelf view={view} search={!!q} source={hasSource} conversation={conversation} />}>
        {items => <NodeList nodes={items} />}
      </Pages>}
    </section>
    {selected && <Detail key={selected} id={selected} back={back} />}
    </div>
  </div></BrowserContext.Provider>;
}

export default function KnowledgePage() {
  return <Suspense><KnowledgeBrowser /></Suspense>;
}
