"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, Orbit, X } from "lucide-react";
import api from "@/lib/api";

export const codexPath = "/api/v1/conversation/codex";
export type ChatBinding = {
  id: string; project_id: string; project_name: string; thread_id: string; thread_name: string;
};
export type BindingState = { enabled: boolean; online: boolean; host_online: boolean; binding: ChatBinding | null; unavailable_reason?: "inbox_unavailable" | null };
type Choice = { id: string; name: string };

export function useChatBinding() {
  const [state, setState] = useState<BindingState | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const latest = useRef(0);
  const [temporary, setTemporary] = useState<ChatBinding | null>(null);
  const selected = useRef<ChatBinding | null>(null);
  const switchTo = useCallback((next: ChatBinding | null) => {
    latest.current++;
    selected.current = next;
    setTemporary(next);
  }, []);
  const accept = useCallback((next: BindingState) => {
    latest.current++;
    switchTo(null);
    setState(next);
    setUnavailable(false);
  }, [switchTo]);
  const refresh = useCallback(async () => {
    const version = ++latest.current;
    try {
      const { data } = await api.get<BindingState>(codexPath + "/binding", { timeout: 9000 });
      if (version !== latest.current) return;
      const target = selected.current;
      if (target && data.binding?.id === target.id) {
        let online = false;
        if (data.host_online && !data.unavailable_reason) {
          try {
            await api.post(codexPath + "/preview", {
              project_id: target.project_id, thread_id: target.thread_id, expected_binding_id: target.id,
            }, { timeout: 9000 });
            online = true;
          } catch { /* Keep the selected title and draft until the target is available. */ }
        }
        if (version === latest.current) { setState({ ...data, online }); setUnavailable(false); }
      } else accept(data);
    } catch {
      if (version === latest.current) setUnavailable(true);
    }
  }, [accept]);
  useEffect(() => {
    const visible = () => { if (!document.hidden) void refresh(); };
    const offline = () => { latest.current++; setUnavailable(true); };
    // A tab can be hidden when another tab signs in. Resolve the new account once
    // even in the background; only periodic probes wait for visibility.
    let live = true;
    queueMicrotask(() => { if (live) void refresh(); });
    const interval = window.setInterval(visible, 25000);
    document.addEventListener("visibilitychange", visible);
    window.addEventListener("focus", visible);
    window.addEventListener("online", visible);
    window.addEventListener("offline", offline);
    const cancelReads = () => { latest.current++; };
    return () => {
      live = false; cancelReads();
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", visible);
      window.removeEventListener("focus", visible);
      window.removeEventListener("online", visible);
      window.removeEventListener("offline", offline);
    };
  }, [refresh]);
  return { state, unavailable, accept, refresh, temporary, switchTo };
}

type Props = {
  state: BindingState; unavailable: boolean; zh: boolean;
  temporary: ChatBinding | null; switchTo: (next: ChatBinding | null) => void;
  accept: (next: BindingState) => void; refresh: () => Promise<void>;
};

export function BindingPicker({ state, unavailable, zh, accept, refresh, temporary, switchTo }: Props) {
  const { binding } = state;
  const current = temporary ?? binding;
  const expected = useRef<string | null>(null);
  const [open, setOpen] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const [projects, setProjects] = useState<Choice[]>([]);
  const [threads, setThreads] = useState<Choice[]>([]);
  const [project, setProject] = useState("");
  const [thread, setThread] = useState("");
  const [loadedRoute, setLoadedRoute] = useState<string | null>(null);
  const fetching = loadedRoute !== project;
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [saveError, setSaveError] = useState(false);
  const inboxUnavailable = state.unavailable_reason === "inbox_unavailable" && !unavailable;
  const online = state.host_online && !unavailable && !inboxUnavailable;
  const connected = state.online && !unavailable;
  const words = (cn: string, en: string) => zh ? cn : en;
  const status = connected ? words("已连接", "Connected") : inboxUnavailable ? words("暂时无法发送", "Sending unavailable")
    : online ? words("聊天不可用", "Chat unavailable") : words("等待本机连接", "Mac offline");

  useEffect(() => {
    if (open && !dialog.current?.open) dialog.current?.showModal();
  }, [open]);

  useEffect(() => {
    if (!open || !online) return;
    const controller = new AbortController();
    const route = project ? "/projects/" + encodeURIComponent(project) + "/threads" : "/projects";
    api.get<{ items: Choice[] }>(codexPath + route, { signal: controller.signal, timeout: 10000 })
      .then(({ data }) => { if (!controller.signal.aborted) { (project ? setThreads : setProjects)(data.items); setError(false); } })
      .catch(() => { if (!controller.signal.aborted) setError(true); })
      .finally(() => { if (!controller.signal.aborted) setLoadedRoute(project); });
    return () => controller.abort();
  }, [open, project, online, revision]);

  function start() {
    setLoadedRoute(null); setProjects([]); setThreads([]); setProject(""); setThread(""); setError(false); setSaveError(false);
    expected.current = binding?.id ?? null;
    setOpen(true);
    void refresh();
  }

  async function save(clear: boolean, preview = false) {
    if (busy || (!clear && (!project || !thread))) return;
    setBusy(true); setSaveError(false);
    try {
      if (preview) {
        const { data } = await api.post<ChatBinding>(codexPath + "/preview", {
          project_id: project, thread_id: thread, expected_binding_id: expected.current,
        }, { timeout: 10000 });
        switchTo(data.thread_id === binding?.thread_id && data.project_id === binding.project_id ? null : data);
        void refresh();
        dialog.current?.close();
        return;
      }
      const { data } = clear
        ? await api.delete<BindingState>(codexPath + "/binding", { params: { expected_binding_id: expected.current }, timeout: 10000 })
        : await api.put<BindingState>(codexPath + "/binding", {
          project_id: project, thread_id: thread, expected_binding_id: expected.current,
        }, { timeout: 10000 });
      dialog.current?.close();
      accept(data);
    } catch { setSaveError(true); void refresh(); }
    finally { setBusy(false); }
  }

  if (!state.enabled && !binding) return null;
  return <div className="chat-binding">
    <button className="chat-binding-trigger" type="button" onClick={start} aria-haspopup="dialog">
      <Orbit aria-hidden="true" size={17}/>
      <span className="chat-binding-name">{current ? (temporary ? words("临时 · ", "Temporary · ") : "") + current.project_name + " › " + current.thread_name : words("绑定 Codex 聊天", "Link a Codex chat")}</span>
      {binding && <span className="chat-binding-status" data-online={connected}>{status}</span>}
      <ChevronDown aria-hidden="true" size={15}/>
    </button>
    {open && <dialog ref={dialog} className="chat-binding-dialog" aria-labelledby="binding-title"
      onClose={() => setOpen(false)} onCancel={(event) => { if (busy) event.preventDefault(); }}>
      <div className="chat-binding-heading"><h2 id="binding-title">{words("绑定 Codex 聊天", "Link a Codex chat")}</h2>
        <button type="button" disabled={busy} aria-label={words("关闭", "Close")} onClick={() => dialog.current?.close()}><X size={20}/></button>
      </div>
      {online ? <>
        <label>{words("项目", "Project")}<select value={project} disabled={busy || !projects.length} onChange={(e) => {
          setLoadedRoute(null); setProject(e.target.value); setThread(""); setThreads([]); setError(false); setSaveError(false);
        }}><option value="">{words("选择项目", "Select a project")}</option>{projects.map((p) => <option value={p.id} key={p.id}>{p.name}{projects.some(other => other.id !== p.id && other.name === p.name) ? " · " + p.id.slice(-8) : ""}</option>)}</select></label>
        {project && <label>{words("聊天", "Chat")}<select value={thread} disabled={busy || !threads.length} onChange={(e) => setThread(e.target.value)}>
          <option value="">{words("选择聊天", "Select a chat")}</option>{threads.map((t) => <option value={t.id} key={t.id}>
            {t.name}{threads.some(other => other.id !== t.id && other.name === t.name) ? " · " + t.id.slice(-8) : ""}
          </option>)}
        </select></label>}
        {fetching && <p role="status">{words("正在读取…", "Loading…")}</p>}
        {!fetching && !error && !(project ? threads : projects).length && <p>{project ? words("这个项目没有可绑定的聊天。", "This project has no available chats.") : words("没有可绑定的项目。", "No projects are available.")}</p>}
        {error && <p role="alert">{words("读取失败。", "Could not load choices.")} <button type="button" onClick={() => { setLoadedRoute(null); setError(false); setRevision(v => v + 1); }}>{words("重试", "Retry")}</button></p>}
      </> : <p role="status">{inboxUnavailable ? words("Mac 在线，聊天发件目录暂时不可写。", "The Mac is online, but its chat inbox is not writable.") : words("等待本机连接。", "Waiting for the Mac to connect.")} <button type="button" onClick={refresh}>{words("检查连接", "Check connection")}</button></p>}
      {saveError && <p role="alert">{words("绑定未确认，请核对当前聊天后再试。", "Could not confirm the change. Check the current chat and try again.")}</p>}
      <div className="chat-binding-actions">
        {temporary && <button type="button" disabled={busy} onClick={() => { switchTo(null); void refresh(); dialog.current?.close(); }}>{words("回主聊天", "Back to main chat")}</button>}
        {binding && <button type="button" className="chat-open-temporary" disabled={busy || !online || !thread} onClick={() => void save(false, true)}>{words("临时打开", "Open temporarily")}</button>}
        {binding && <button type="button" disabled={busy} onClick={() => { if (window.confirm(words("解除主聊天绑定？原聊天和草稿会保留。", "Unlink the main chat? Your conversation and draft will be kept."))) void save(true); }}>{words("解除绑定", "Unlink")}</button>}
        <button type="button" className="chat-bind-save" disabled={busy || !online || !thread} onClick={() => void save(false)}>{words("设为主聊天", "Set as main chat")}</button>
      </div>
    </dialog>}
  </div>;
}
