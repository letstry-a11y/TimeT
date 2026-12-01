export type KnowledgeKind = 'topic' | 'book' | 'insight';
export type BookStatus = 'to_read' | 'reading' | 'finished';
export type SourceType = 'timelog' | 'activity';
export type KnowledgeView = 'tree' | 'books' | 'inbox' | 'archive';

export interface KnowledgeNode {
  id: string;
  kind: KnowledgeKind;
  title: string;
  body: string | null;
  parent_id: string | null;
  author: string | null;
  book_status: BookStatus | null;
  source_type: SourceType | null;
  source_id: string | null;
  source_count: number;
  archived: boolean;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeSource {
  source_type: SourceType;
  source_id: string;
  day: string | null;
  start_time: string | null;
  end_time: string | null;
  note: string | null;
  available: boolean;
  goal_id: string | null;
  goal_title: string | null;
  year: number | null;
  quarter: number | null;
}

export const nodeApi = '/api/v1/knowledge/nodes';
// Lists never render the full body, which may contain long notes.
export const nodeListApi = nodeApi + '?view=summary';
export type KnowledgeSummary = Omit<KnowledgeNode, 'body'>;
export const isKnowledgeId = (value: string | null): value is string => !!value && /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(value);

export function readView(value: string | null): KnowledgeView {
  return value === 'books' || value === 'inbox' || value === 'archive' ? value : 'tree';
}

export function bookLabel(status: BookStatus | null, zh: boolean) {
  if (status === 'finished') return zh ? '已读' : 'Finished';
  if (status === 'reading') return zh ? '在读' : 'Reading';
  return zh ? '想读' : 'To read';
}

export function kindLabel(kind: KnowledgeKind, zh: boolean) {
  if (kind === 'topic') return zh ? '主题' : 'Topic';
  if (kind === 'book') return zh ? '书籍' : 'Book';
  return zh ? '心得' : 'Insight';
}

export function knowledgeLink(params: URLSearchParams, changes: Record<string, string | null>) {
  const next = new URLSearchParams(params);
  for (const [key, value] of Object.entries(changes)) {
    if (value) next.set(key, value);
    else next.delete(key);
  }
  const query = next.toString();
  return '/knowledge' + (query ? '?' + query : '');
}

export type KnowledgePeriod = { period_basis: "added" | "source"; from_day: string; to_day: string };

function calendarDay(value: string | null): value is string {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value < "1900-01-01" || value > "2200-12-31") return false;
  const day = new Date(value + "T00:00:00Z");
  return Number.isFinite(day.getTime()) && day.toISOString().slice(0, 10) === value;
}

export function readKnowledgePeriod(params: URLSearchParams): KnowledgePeriod | undefined | null {
  const basis = params.get("period_basis"), start = params.get("from_day"), end = params.get("to_day");
  if ([basis, start, end].every(v => v === null)) return undefined;
  if (!(basis === "added" || basis === "source") || !calendarDay(start) || !calendarDay(end) || start > end) return null;
  return { period_basis: basis, from_day: start, to_day: end };
}

export function periodKnowledgeLink(basis: KnowledgePeriod["period_basis"], start: string, end: string) {
  return "/knowledge?" + new URLSearchParams({ period_basis: basis, from_day: start, to_day: end });
}

export function pagePath(path: string, page: number, pageSize: number) {
  return path + (path.includes('?') ? '&' : '?') + new URLSearchParams({
    skip: String(page * pageSize), limit: String(pageSize + 1),
  });
}

export function sourceLink(source: KnowledgeSource) {
  if (!source.available || !source.day || !/^\d{4}-\d{2}-\d{2}$/.test(source.day) || !isKnowledgeId(source.source_id)) return null;
  return source.source_type === 'timelog'
    ? '/tracker?day=' + source.day + '#log-' + source.source_id
    : '/dashboard?day=' + source.day + '#entry-' + source.source_id;
}
