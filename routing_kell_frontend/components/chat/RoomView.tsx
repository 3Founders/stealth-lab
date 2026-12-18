"use client";
import { MessageScroller, useMessageScrollerScrollable } from "@shadcn/react/message-scroller";
import Link from "next/link";
import dynamic from "next/dynamic";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Composer from "@/components/chat/Composer";
import RoomRail from "@/components/chat/RoomRail"
import RunName from "@/components/chat/RunName";
import WayRunPanel, { prefetchWayRoom } from "@/components/chat/WayRunPanel";
import { drain, enqueue, inRoom, removeAt, type Queues } from "@/lib/chat/queue";
import { quoteText, withReplyContext } from "@/lib/chat/reply";
import { tempLabel, toTurns } from "@/lib/chat/temporary";
import { docsApi, type DocInfo } from "@/lib/chat/docs-api";
import ThemeToggle from "@/components/ThemeToggle";
import { CanvasContext } from "@/components/chat/CanvasCard";
import { captureFrom, extractCanvasBlocks, hideCanvasWhileStreaming, newCanvas, type Canvas } from "@/lib/chat/canvas";
import type { ArtifactFile } from "@/lib/chat/run-files";
import { FilesContext } from "@/components/chat/FileCard";
import { FileError, filesApi, fileToken, pictureFile, splitFiles } from "@/lib/chat/files";
import { CONNECTOR_PAGES, connectorInstructions, onboardName, onboardPrompt } from "@/lib/chat/onboard";
import { KellMark } from "@/components/chat/brand";
import type { OnboardResult, OnboardTarget } from "@/components/chat/OnboardButton";
import { cap, nameOf, roomName } from "@/components/chat/bare";
import SmoothText, { Thinking } from "@/components/chat/SmoothText";
import { useSpringScroll } from "@/components/chat/useSpringScroll";
import { useSmoothScroll } from "@/components/chat/useSmoothScroll";
import type { KeyValue } from "@/lib/byok/spend";
import { Vault, idbStore } from "@/lib/byok/vault";
import { HUMAN, MAX_AGENTS, newAgentHandle } from "@/lib/chat/agents";
import { assistantIdentityFor } from "@/lib/chat/adapters/assistant";
import { mentionsIn, parseCommand, recipientsFor, toMcpPayload } from "@/lib/chat/adapters/mcp";
import { describeBacking, type Backing } from "@/lib/chat/adapters/resolve";
import { Broker } from "@/lib/chat/relay/broker";
import { cursorOf, isFinished, mentionedNames, mergeTasks, relay, RelayError, type RelayAgent, type RelayTask, relayKey } from "@/lib/chat/relay-client";
import { DEFAULT_ROOM, freeRoomName, newRoomName, readAgents, readInstructions, readPresets, readRooms, withoutRoom, writeAgents, writeInstructions, writePresets, writeRooms, type RoomList } from "@/lib/chat/rooms";
import { RoomsApiError, roomsApi, type GoalChoice, type RoomMember, type WayChoice } from "@/lib/chat/rooms-api";
import { SyncEngine, type RoomsChange, type SyncState } from "@/lib/chat/sync";
import { HISTORY_DB, HistoryStore } from "@/lib/chat/store";
import { memoryApi } from "@/lib/chat/memory-api";
import { decryptBackup, encryptBackup, MIN_PASSPHRASE } from "@/lib/chat/backup-crypto";
import { chooseFolder, folderBackupSupported, folderName, forgetFolder, readBackup, writeBackup } from "@/lib/chat/folder-backup";
import type { AgentActivity, AgentIdentity, GroupMessage, ImageAttachment } from "@/lib/chat/types";
import { MAX_DEPTH } from "@/lib/chat/types";
import { groupMessages, initials, routeMessage } from "@/lib/chat/ui";
import { getAccessToken, signOut } from "@/lib/session";
import PersonAvatar from "@/components/chat/PersonAvatar";
import ProfileWidget from "@/components/chat/ProfileWidget";
import { PanelCloseIcon, PanelToggleIcon, RemoveIcon, CanvasIcon, DesktopIcon } from "@/components/chat/icons";
import { desktopApi } from "@/lib/chat/desktop-api";
import { looksLikeDesktopCommand } from "@/lib/chat/desktop-intent";
import { submissionsApi } from "@/lib/submissions-api";
import HamburgerMenu from "@/components/chat/HamburgerMenu";
import type { SectionId } from "@/components/chat/SettingsDialog";
import { DEFAULT_CHAT_PREFS, TEXT_PX, loadChatPrefs, saveChatPrefs, type ChatPrefs } from "@/lib/chat/prefs";
import { fallbackName, personHandle } from "@/lib/chat/events";
import MessageText from "@/components/chat/MessageText";
import MessageActions from "@/components/chat/MessageActions";
import Markdown from "@/components/chat/Markdown";
import { withoutDataImages } from "@/lib/chat/images";
import { DEFAULT_PREFS, chime, closeAllOs, closeOs, decide, loadPrefs, previewText, savePrefs, setBadge, showOs, titleWithCount, type Note, type NoteKind, type Prefs, unlockAudio } from "@/lib/chat/notify";

// RAM/JS: the panels below are opened by a click and can be large (the document panel alone is ~36 KB of source).
// Keep them out of the first chat chunk; each loads the first time it is shown.
const SearchPalette = dynamic(() => import("@/components/chat/SearchPalette"), { ssr: false });
const ManageRooms = dynamic(() => import("@/components/chat/ManageRooms"), { ssr: false });
const SettingsDialog = dynamic(() => import("@/components/chat/SettingsDialog"), { ssr: false });
const AddAgentDialog = dynamic(() => import("@/components/chat/AddAgentDialog"), { ssr: false });
const DocPanel = dynamic(() => import("@/components/chat/DocPanel"), { ssr: false });
const DesktopPanel = dynamic(() => import("@/components/chat/DesktopPanel"), { ssr: false });
const SubmitPanel = dynamic(() => import("@/components/chat/SubmitPanel"), { ssr: false });
const CanvasPanel = dynamic(() => import("@/components/chat/CanvasPanel"), { ssr: false });
const RunFilePanel = dynamic(() => import("@/components/chat/RunFilePanel"), { ssr: false });

const LABEL: Record<AgentActivity, string> = { idle: "Idle", processing: "Working", delivering: "Sending" };
const handleOf = (a: { name: string; owner?: string; handle: string }): string => (a.owner ? `@${a.owner}/${a.name}` : a.handle);
const STATUS: Record<RelayTask["status"], string> = {
  needs_approval: "Waiting for your approval", queued: "Waiting for the agent", claimed: "Working", done: "Done", failed: "Failed", cancelled: "Cancelled",
};

// The Ways the router offered for a task, shown in the chat: kell waits until one is picked (or the person runs
// without one). `state` is the live run: which step is going, the run ending, or a failure.
type WayLine = {
  kind: "ways"; id: string; text: string; t: number;
  goal: { id: string; name: string } | null; ways: WayChoice[]; goals?: GoalChoice[];
  state?: { picked?: string; running?: boolean; step?: number; of?: number; title?: string; done?: boolean; waiting?: boolean; error?: string; runId?: string };
};
type Line = { kind: "msg"; m: GroupMessage } | { kind: "notice"; id: string; text: string; t: number } | WayLine;

/** A notice's text with any http(s) link made clickable: the sign-in and consent links are meant to be opened. */
function withLinks(text: string) {
  return text.split(/(https?:\/\/[^\s]+)/g).map((part, i) =>
    /^https?:\/\//.test(part)
      ? <a key={i} href={part} target="_blank" rel="noreferrer noopener" className="dg-link">{part}</a>
      : part);
}

/** A message older than this when it arrives is history, not news: it raises no alert, bell entry or sound. */
const NEW_MESSAGE_MS = 3 * 60 * 1000;

const time = (t: number) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

function Avatar({ who }: { who: AgentIdentity }) {
  // Every agent is kell, so every agent wears kell's mark; a person keeps their initials.
  if (who.type !== "human") return <span className="dg-avatar dg-avatar-kell" data-kind="agent" aria-hidden="true"><KellMark size={26} /></span>;
  return <span className="dg-avatar" data-kind="human" aria-hidden="true">{initials(who.handle)}</span>;
}

function Body({ m }: { m: GroupMessage }) {
  return <div className="dg-body" data-mid={m.id}><MessageText text={m.payload.text} attachments={m.payload.attachments} /></div>;
}

/** Only offered when there is more below the viewport. */
function JumpToLatest({ onJump }: { onJump: () => void }) {
  const { end } = useMessageScrollerScrollable();
  if (!end) return null;
  return <button type="button" className="dg-jump" onClick={onJump}>Jump to latest</button>;
}

const memoryKv = (): KeyValue => { const m = new Map<string, string>(); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v) }; };
function localKv(): KeyValue {
  try { if (typeof window !== "undefined" && window.localStorage) return window.localStorage; } catch { /* blocked */ }
  return memoryKv();
}

type Item = { t: number; key: string; node: React.ReactNode };

const lineTime = (l: Line) => (l.kind === "msg" ? l.m.timestamp : l.t);

/**
 * Your rooms and agents. Two kinds of agent, both real:
 *  - an agent that runs in this tab: a model call with the key or keळ models you chose under Models. It works only while this
 *    page is open;
 *  - your own agent on keळ's relay (docs/delegate_relay_api.md): it lives on the server, tied to your account, and keeps taking
 *    and answering tasks when this page is closed. It reads its inbox with the `delegate_inbox` tool.
 * Rooms are labels you create and remove. There are no pretend people, rooms or agents here. `subject` is the signed-in account.
 */
export default function RoomView({ brand, back, subject }: { brand?: React.ReactNode; back?: React.ReactNode; subject: string }) {
  const broker = useMemo(() => new Broker(), []);
  const vault = useMemo(() => new Vault(idbStore(), subject), [subject]);
  const kv = useMemo(localKv, []);
  const api = useMemo(() => relay({ token: getAccessToken }), []);
  const history = useMemo(() => new HistoryStore(idbStore(HISTORY_DB), subject), [subject]);
  const historyWarned = useRef(false);
  const rapi = useMemo(() => roomsApi({ token: getAccessToken }), []);
  const mapi = useMemo(() => memoryApi({ token: getAccessToken }), []);
  const dapi = useMemo(() => docsApi({ token: getAccessToken }), []);
  const kapi = useMemo(() => desktopApi({ token: getAccessToken }), []);
  const sapi = useMemo(() => submissionsApi({ token: getAccessToken }), []);
  const engineRef = useRef<SyncEngine | null>(null);
  const [sync, setSync] = useState<SyncState>({ status: "idle", pending: 0, lastSyncAt: null, error: null });
  const [info, setInfo] = useState<RoomsChange["info"]>({});
  const infoRef = useRef(info);
  infoRef.current = info;
  const [members, setMembers] = useState<RoomMember[]>([]);
  /** The other people in this room, as the @handles you can mention (their account name, the way the server stores a mention of them). */
  const peopleHandles = members.filter((m) => m.kind === "person" && !m.me).map((m) => personHandle(m.name ?? fallbackName(m.sub)));
  /** Each other person's kell, by their USERNAME (what the server resolves), falling back to the display-name handle: "@anuj/kell". */
  const peerKells = members.filter((m) => m.kind === "person" && !m.me).map((m) => `${m.username ? `@${m.username}` : personHandle(m.name ?? fallbackName(m.sub))}/kell`);
  /** Your own @handle in a shared room: a message that mentions it is a mention of you. */
  const myHandleRef = useRef<string | null>(null);
  const meMember = members.find((m) => m.kind === "person" && m.me);
  myHandleRef.current = meMember ? personHandle(meMember.name ?? fallbackName(meMember.sub)) : null;

  const [roomList, setRoomList] = useState<RoomList>(() => readRooms(kv, subject));
  /** Live activity timestamps so starting/running an older room promotes it to the top immediately (no reload). */
  const [roomBump, setRoomBump] = useState<Record<string, number>>({});
  const [freshRooms, setFreshRooms] = useState<Record<string, number>>({});
  const roomsUlRef = useRef<HTMLUListElement | null>(null);
  const roomTopsRef = useRef<Map<string, number>>(new Map());
  const bumpRoom = useCallback((label: string) => {
    if (!label) return;
    setRoomBump((prev) => ({ ...prev, [label]: Date.now() }));
  }, []);
  const openCreatedWayRoom = useCallback(
    (next: { room_id: string; title?: string; display_name?: string; way_id?: string }) => {
      const label = next.title || `#run-${next.room_id.slice(0, 8)}`;
      const now = Date.now();
      setInfo((p) => ({
        ...p,
        [label]: {
          ...(p[label] || { members: [], unread: 0 }),
          id: next.room_id,
          display_name: next.display_name || p[label]?.display_name || label,
          kind: "execution",
          way_id: next.way_id || p[label]?.way_id || null,
        },
      }));
      setFreshRooms((p) => ({ ...p, [label]: now }));
      setRoomBump((p) => ({ ...p, [label]: now }));
      setRoomList((l) => ({
        rooms: l.rooms.includes(label) ? l.rooms : [label, ...l.rooms],
        current: label,
      }));
      setMenuOpen(false);
      if (typeof window !== "undefined") {
        const q = `/chat?room=${encodeURIComponent(next.room_id)}${next.way_id ? `&way=${encodeURIComponent(next.way_id)}` : ""}`;
        window.history.replaceState(null, "", q);
        setUrlSearch(window.location.search);
      }
      engineRef.current?.watch(label);
    },
    [],
  );
  const room = roomList.current;
  const roomRef = useRef(room);
  roomRef.current = room;
  const roomListRef = useRef(roomList);
  roomListRef.current = roomList;
  /** Labels removed on purpose in this tab: sync may still list them for one pass, and that is not a surprise. */
  const deletedRooms = useRef(new Set<string>());

  const [agents, setAgents] = useState<string[]>([]); // agents that run in this tab
  const agentsRef = useRef<string[]>([]);
  const [, bump] = useState(0);
  const lineStore = useRef<Record<string, Line[]>>({});
  const [activity, setActivity] = useState<Record<string, AgentActivity>>({});
  const [streaming, setStreaming] = useState<Record<string, { room: string; text: string; final?: GroupMessage }>>({});
  const [kellBusy, setKellBusy] = useState<Record<string, boolean>>({});
  const streamingRef = useRef(streaming);
  streamingRef.current = streaming;
  const [paused, setPaused] = useState(false);
  const pausedRef = useRef(false);
  pausedRef.current = paused;
  const [backing, setBacking] = useState<Backing | undefined>(undefined);
  const [menuOpen, setMenuOpen] = useState(false); // phones: the sidebar is a drawer
  /** "+ New room": the name being typed (a free one is filled in, so Enter makes it at once), or null when closed. */
  const [newRoom, setNewRoom] = useState<string | null>(null);
  const [newRoomError, setNewRoomError] = useState("");
  const [manageOpen, setManageOpen] = useState(false);
  const [selectMode, setSelectMode] = useState(false);
  const [selectedRooms, setSelectedRooms] = useState<string[]>([]);
  const [lastSelectedRoom, setLastSelectedRoom] = useState<string | null>(null);
  const [bulkDeleting, setBulkDeleting] = useState(false);
  const [roomFilter, setRoomFilter] = useState<"all" | "runs" | "needs" | "archived">("all");
  const [pinnedRooms, setPinnedRooms] = useState<string[]>([]);
  const [archivedRooms, setArchivedRooms] = useState<string[]>([]);
  const [roomMenu, setRoomMenu] = useState<{ room: string; top: number; left: number } | null>(null);
  const [renamingRoom, setRenamingRoom] = useState<{ room: string; value: string } | null>(null);
  const [copiedRoom, setCopiedRoom] = useState<string | null>(null);
  const roomMenuRef = useRef<HTMLDivElement | null>(null);
  const [panelHidden, setPanelHidden] = useState(false); // wide screens: the room list can be closed to give the chat the whole window
  const controllers = useRef(new Map<string, AbortController>());
  const viewportRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const { scrollToEnd, follow } = useSpringScroll(viewportRef, contentRef, room);
  // The sidebar's list scrolls between the fixed "Back to home" and the fixed profile. Each of those gets a soft shadow while the list
  // has content hidden behind it: data-top once it has scrolled away from the start, data-bottom while more is below. Written straight
  // to the element (not state), so scrolling never re-renders this component.
  const edgeCleanup = useRef<(() => void) | null>(null);
  // The same spring the execution room's rail and page use (docs/ios_animation.md 4.1): the room list glides instead of
  // jumping a few lines per notch. It is composed with the edge-shadow ref below, because a node has one ref.
  const sideScroll = useSmoothScroll();
  const sideScrollRef = useCallback((el: HTMLDivElement | null) => {
    edgeCleanup.current?.(); edgeCleanup.current = null;
    sideScroll.attach(el);
    const side = el?.closest<HTMLElement>(".dg-side");
    if (!el || !side) return;
    const calc = () => {
      side.dataset.top = String(el.scrollTop > 1);
      side.dataset.bottom = String(el.scrollTop + el.clientHeight < el.scrollHeight - 1);
    };
    calc();
    el.addEventListener("scroll", calc, { passive: true });
    const ro = new ResizeObserver(calc); ro.observe(el);
    const mo = new MutationObserver(calc); mo.observe(el, { childList: true, subtree: true });
    edgeCleanup.current = () => { el.removeEventListener("scroll", calc); ro.disconnect(); mo.disconnect(); };
  }, [sideScroll.attach]);

  // relay state
  const [relayAgents, setRelayAgents] = useState<RelayAgent[]>([]);
  const relayAgentsRef = useRef<RelayAgent[]>([]);
  relayAgentsRef.current = relayAgents;
  const [tasksByRoom, setTasksByRoom] = useState<Record<string, RelayTask[]>>({});
  const [relayError, setRelayError] = useState("");
  const tasksRef = useRef(tasksByRoom);
  tasksRef.current = tasksByRoom;

  // Temporary rooms live in memory only: never saved to this device, never synced (lib/chat/temporary.ts).
  const tempRef = useRef<Set<string>>(new Set());
  // An agent's canvas blocks become versions of canvases kept on this device (lib/chat/canvas.ts); set below, called from push().
  const captureRef = useRef<(m: GroupMessage, live?: boolean) => void>(() => {});

  // sidebar forms
  const [adding, setAdding] = useState(false);
  const [addName, setAddName] = useState("");
  const [addAbout, setAddAbout] = useState("");
  const [presets, setPresets] = useState<Record<string, string>>({});
  const presetsRef = useRef(presets);
  presetsRef.current = presets;
  useEffect(() => { setPresets(readPresets(kv, subject)); }, [kv, subject]);
  /** What kell should always know or do, in every room (Settings, Agents and models). Kept on this device with the agents' own instructions. */
  const [everyChat, setEveryChat] = useState("");
  const everyChatRef = useRef(everyChat);
  everyChatRef.current = everyChat;
  useEffect(() => { setEveryChat(readInstructions(kv, subject)); }, [kv, subject]);
  const saveEveryChat = useCallback((v: string) => { setEveryChat(v); writeInstructions(kv, subject, v); }, [kv, subject]);
  const [formError, setFormError] = useState("");

  const warnHistory = () => {
    if (historyWarned.current) return;
    historyWarned.current = true;
    push(roomRef.current, { kind: "notice", id: "history-warn", text: "This browser won't let keळ save your history, so it will be gone when you close the page.", t: Date.now() });
  };

  const push = useCallback((r: string, l: Line, remote = false) => {
    const cur = lineStore.current[r] ?? [];
    if (l.kind === "msg" && cur.some((x) => x.kind === "msg" && x.m.id === l.m.id)) return;
    lineStore.current = { ...lineStore.current, [r]: [...cur, l] }; // read straight away by the agents' history, before any re-render
    bump((n) => n + 1);
    if (l.kind === "msg" && l.m.sender.type !== "human") captureRef.current(l.m);
    if (l.kind === "msg" && !tempRef.current.has(r)) {
      history.appendMessage(l.m).catch(() => warnHistory());
      if (!remote) { // typed or produced on this device: it goes to your account
        engineRef.current?.enqueue(r, l.m).catch(() => {
          push(r, { kind: "notice", id: `queue-${l.m.id}`, text: "That message could not be saved to send to your account, so it is only on this screen. Check that this browser allows site storage, then send it again.", t: Date.now() });
        });
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [history]);
  const firstRooms = useRef(true);
  const note = useCallback((text: string, r: string = roomRef.current) => push(r, { kind: "notice", id: broker.newId(), text, t: Date.now() }), [broker, push]);

  // The built-in room agent (@kell) runs on the server (mcp_server/room_agent_routes.py): a mention asks it, and its
  // answer is posted into the room as an agent message, so it arrives through sync on every device. The API needs the
  // SERVER room id (the label here is the title, e.g. #general), which arrives with the first sync.
  const roomsAgent = useMemo(() => roomsApi({ token: getAccessToken }), []);
  const filesClient = useMemo(() => filesApi({ token: getAccessToken }), []);
  const [sendingFiles, setSendingFiles] = useState("");
  const askingKell = useRef<Set<string>>(new Set());
  const queues = useRef<Queues>({});
  const [queueView, setQueueView] = useState<Queues>({});
  /** The message you are replying to (Reply on a message): shown above the box, sent as the reply's reply_to. */
  const [replyingTo, setReplyingTo] = useState<GroupMessage | null>(null);
  useEffect(() => { setReplyingTo(null); setEditing(null); }, [room]);
  /** Your own message put back in the box to change: sending posts it again as a new message (a room never changes a sent one in place). */
  const [editing, setEditing] = useState<GroupMessage | null>(null);
  const startReply = useCallback((m: GroupMessage) => {
    setReplyingTo(m);
    window.setTimeout(() => document.querySelector<HTMLTextAreaElement>(".dg-composer textarea")?.focus(), 0);
  }, []);
  /** Scrolls to the quoted message and flashes it; says so when it is too far back to be on this device. */
  const jumpTo = useCallback((id: string) => {
    const el = document.querySelector<HTMLElement>(`.dg-msg [data-mid="${CSS.escape(id)}"]`)?.closest<HTMLElement>(".dg-msg");
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    el.classList.remove("dg-flash"); void el.offsetWidth; el.classList.add("dg-flash");
    window.setTimeout(() => el.classList.remove("dg-flash"), 1600);
  }, []);
  const askKellRef = useRef<((r: string, text: string, who?: string, opts?: { skipRoute?: boolean }) => Promise<void>) | null>(null);
  /** Way cards whose run is already starting: a double click must not start two runs. */
  const wayRuns = useRef<Set<string>>(new Set());
  /** Direct / Auto / Ask before the procedure picker: the same switch as the desktop app. Kept per browser, so a
   *  person who chose Auto is not asked again on the next room. The ref lets the callbacks read it without re-wiring. */
  const [procMode, setProcMode] = useState<"direct" | "auto" | "ask">("ask");
  const procModeRef = useRef<"direct" | "auto" | "ask">("ask");
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem("kell:procedure-mode");
      if (saved === "direct" || saved === "auto" || saved === "ask") { setProcMode(saved); procModeRef.current = saved; }
    } catch { /* none kept */ }
  }, []);
  const chooseProcMode = useCallback((mode: "direct" | "auto" | "ask") => {
    setProcMode(mode); procModeRef.current = mode;
    try { window.localStorage.setItem("kell:procedure-mode", mode); } catch { /* the state still changes */ }
  }, []);
  /** pickWay is declared after askKell (it needs the line store); the ref lets Auto call it without a re-wiring loop. */
  const pickWayRef = useRef<((r: string, line: WayLine, way: WayChoice) => Promise<void>) | null>(null);
  /** The Way record open on the right (like the canvas), and the step wording each card has edited (2026-11-17). */
  type WayStepDraft = { order: number; title: string; kind?: string; note?: string };
  const [wayDetail, setWayDetail] = useState<{ line: WayLine; way: WayChoice; key: string } | null>(null);
  const [wayDrafts, setWayDrafts] = useState<Record<string, WayStepDraft[]>>({});
  /** What the person did at a human step, per chat line, while the run waits on them. */
  const [wayNotes, setWayNotes] = useState<Record<string, string>>({});
  const waySteps = useCallback((w: WayChoice, key: string): WayStepDraft[] =>
    wayDrafts[key] ?? w.steps.map((s) => ({ order: s.order, title: s.title, ...(s.kind ? { kind: s.kind } : {}) })), [wayDrafts]);
  const editWayStep = useCallback((w: WayChoice, key: string, i: number, patch: Partial<WayStepDraft>) => {
    setWayDrafts((d) => ({ ...d, [key]: waySteps(w, key).map((s, n) => (n === i ? { ...s, ...patch } : s)) }));
  }, [waySteps]);
  useEffect(() => {
    if (!wayDetail) return;
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setWayDetail(null) };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [wayDetail]);
  /** Your thumbs on the agent's answers, by message id: sent to the server (it moves the tools those answers used) and kept on this
   *  device so the buttons show what you chose. */
  const [votes, setVotes] = useState<Record<string, -1 | 1>>({});
  useEffect(() => {          // read after the first render, so the server's render and the browser's match
    try { setVotes(JSON.parse(window.localStorage.getItem("kell:votes") || "{}") as Record<string, -1 | 1>); } catch { /* none kept */ }
  }, []);
  const voteOn = useCallback(async (r: string, messageId: string, vote: -1 | 0 | 1) => {
    const id = engineRef.current?.roomId(r) ?? infoRef.current[r]?.id;
    if (!id) return;
    setVotes((p) => {
      const n = { ...p };
      if (vote === 0) delete n[messageId]; else n[messageId] = vote;
      try { window.localStorage.setItem("kell:votes", JSON.stringify(n)); } catch { /* the vote still goes to the server */ }
      return n;
    });
    try { await roomsAgent.vote(id, messageId, vote); } catch { note("That vote didn't reach keळ. Try again in a moment.", r); }
  }, [roomsAgent, note]);
  /** Copy a message's text: to the clipboard, with a small notice as feedback. */
  const copyRoomText = useCallback(async (t: string): Promise<boolean> => {
    if (!t) return true;
    try { await navigator.clipboard.writeText(t); return true; }       // success is shown by the button itself (tick); no room notice
    catch { note("Copying was blocked by the browser."); return false; }
  }, [note]);
  /** Ask a relay agent the same task again: a new task, the old one stays as it ended. */
  const resendTask = useCallback(async (t: RelayTask) => {
    const r = roomRef.current;
    try {
      const out = await api.send(t.text, r);
      setTasksByRoom((p) => ({ ...p, [r]: mergeTasks(p[r] ?? [], out.tasks) }));
      note("Asked the agent again.", r);
    } catch (err) { note(err instanceof Error ? err.message : "That didn't send.", r); }
  }, [api, note]);
  /** Asks an agent to answer in this room. Every agent is kell: "@kell" is the default one, any other handle is an instance of it.
   *  A task is routed first: when the Goal catalog offers a Way, the chat shows the cards and nothing runs until one is picked. */
  const askKell = useCallback(async (r: string, text: string, who: string = "@kell", opts?: { skipRoute?: boolean }) => {
    if (pausedRef.current) { note("Agents are paused. Resume them from the menu to get an answer.", r); return; }
    const key = `${r}|${who}`;
    if (askingKell.current.has(key)) {                 // still answering: keep what was sent and ask once it has finished
      queues.current = enqueue(queues.current, key, text);
      setQueueView(queues.current);
      return;
    }
    const temp = tempRef.current.has(r);
    const known = () => engineRef.current?.roomId(r) ?? infoRef.current[r]?.id;
    // The choice, before the agent starts: the same catalog answer the desktop's picker reads. A message with no Goal
    // (small talk, or a canvas edit) goes to the agent as before; when the search itself fails, the person is told and
    // the model does not answer as if it had searched (2026-11-16).
    // A desktop command is never held behind the Way picker in Ask mode: the hand-off to the person's own session
    // lives in the room agent, and a "no stored procedure" card would stop it before it ran (2026-11-17).
    // Auto mode still lets the Goal picker intercept: a fitting Way runs on its own there.
    const desktopBypass = procModeRef.current === "ask" && looksLikeDesktopCommand(text);
    if (!opts?.skipRoute && who === "@kell" && !temp && !canvasOpenRef.current && procModeRef.current !== "direct"
        && !desktopBypass) {
      const rid = known();
      if (rid) {
        try {
          const routed = await roomsAgent.route(rid, text);
          if (routed.desktop) {
            // For a desktop session: @kell hands it over (no Way cards, no "nothing matched" card).
          } else if (routed.ways.length) {
            const line: WayLine = { kind: "ways", id: crypto.randomUUID(), text, t: Date.now(), goal: routed.goal,
              ways: routed.ways, goals: routed.goals ?? [] };
            push(r, line);
            // Auto: the best fit is accepted without a click; the card stays in the chat to show the run's progress.
            if (procModeRef.current === "auto") void pickWayRef.current?.(r, line, routed.ways[0]);
            return;
          } else if (procModeRef.current === "ask") {
            // Ask: the search's result comes first even when nothing matched, so the model is never the one to
            // discover a failed search. The card says so and offers "Let kell work on it".
            push(r, { kind: "ways", id: crypto.randomUUID(), text, t: Date.now(), goal: routed.goal,
              ways: [], goals: routed.goals ?? [] });
            return;
          }
        } catch (err) {
          // The search is the first step: when it cannot run, say so instead of letting the model answer as if it
          // had searched (the model's "tools aren't available" is exactly the confusion this prevents, 2026-11-16).
          note(`Could not search the procedure catalog: ${err instanceof Error ? err.message : "the server did not answer"}. Sign in again if it says the sign-in expired.`, r);
          return;
        }
      }
    }
    askingKell.current.add(key);
    if (who === "@kell") setKellBusy((p) => ({ ...p, [r]: true }));
    const done = () => { askingKell.current.delete(key); if (who === "@kell") setKellBusy((p) => { const n = { ...p }; delete n[r]; return n; }); };
    // A room made a moment ago may not have reached the server yet: wait for it (up to 20 s) instead of dropping the first message, which is the one
    // everybody sends. The sync engine is asked to hurry; the question goes out as soon as the room has its id.
    let id = temp ? "temporary" : known();
    for (let waited = 0; !id && waited < 20000; waited += 400) {
      engineRef.current?.kick();
      await new Promise((resolve) => setTimeout(resolve, 400));
      id = known();
    }
    if (!id) { note("This room could not be set up on the server yet, so the question was not sent. Check your connection and send it again.", r); done(); return; }
    const ctl = new AbortController();
    let held = false;
    controllers.current.set(`${r}|${who}`, ctl);
    if (who !== "@kell") setStreaming((p) => ({ ...p, [who]: { room: r, text: "" } }));
    try {
      const out = await roomsAgent.agentStream(id, text, (delta) => {
        if (who !== "@kell") setStreaming((p) => ({ ...p, [who]: { room: r, text: ((p[who]?.text) ?? "") + delta } }));
        else setStreaming((p) => ({ ...p, "@kell": { room: r, text: ((p["@kell"]?.text) ?? "") + delta } }));
      }, ctl.signal, who, [everyChatRef.current.trim() && `What the person wants in every chat: ${everyChatRef.current.trim()}`, presetsRef.current[who]].filter(Boolean).join(" ") || undefined,
      temp ? { history: toTurns((lineStore.current[r] ?? []).flatMap((l) => (l.kind === "msg" ? [l.m] : [])), who) } : undefined,
      canvasOpenRef.current && r === roomRef.current && canvasContextRef.current ? { ...canvasContextRef.current, ...(selectionRef.current ? { selection: selectionRef.current } : {}) } : null);
      selectionRef.current = "";
      if (out.memory.remembered.length) note(`Remembered: ${out.memory.remembered.map((l) => l.replace(/^- /, "").replace(/ \[source:.*$/, "")).join("; ")}. Settings, Memory and knowledge, to edit or undo.`, r);
      else if (out.memory.used.length) note(`Used your memory: ${out.memory.used.join(", ")}`, r);
      for (const link of out.consent) note(`Allow ${nameOf(who)} to use that tool here (15 minutes): ${link}`, r); // shown to you only, never posted into the room
      if (out.event?.id || temp) {
        // Already on the server: the sync pull will find the same id and not add it twice. The streaming bubble stays until its text
        // has been revealed (so a reply that arrives all at once still animates), then this message takes its place.
        const m: GroupMessage = {
          id: out.event?.id ?? crypto.randomUUID(), roomId: r, sender: assistantIdentityFor(who), recipients: [],
          payload: toMcpPayload(out.text), timestamp: Date.now(), depthCounter: 0,
        };
        held = true;
        setStreaming((p) => ({ ...p, [who]: { room: r, text: out.text, final: m } }));
      // Not posted: an answer meant for you only (a setting it changed, like "tools that need a sign-in are off"), or one the room would
      // not take. Either way you see what it said, instead of losing it behind "could not post".
      } else if (!out.posted) note(out.text.trim() ? out.text.trim() : `${nameOf(who)} answered but could not post it in the room.`, r);
    } catch (err) {
      if ((err as { name?: string })?.name === "AbortError") { queues.current = drain(queues.current, key).rest; setQueueView(queues.current); note("Stopped.", r); }
      else if (err instanceof RoomsApiError && err.status === 401) note(`Sign in to ask ${nameOf(who)}.`, r);
      else if (err instanceof RoomsApiError && err.status === 404) note("This room is still syncing. Try again in a moment.", r);
      else if (err instanceof Error && /prepaid balance|buy credits|no plan|top up/i.test(err.message)) note(`${err.message.replace(/;?\s*buy credits to continue\.?$/i, "")}. Buy credits or pick a plan: https://www.kell.org.in/account/billing`, r);
      else note(err instanceof Error ? err.message : `${nameOf(who)} could not answer just now.`, r);
    } finally {
      controllers.current.delete(`${r}|${who}`);
      if (!held) setStreaming((p) => { const n = { ...p }; delete n[who]; return n; });
      done();
      const next = drain(queues.current, key);
      if (next.text !== null) {                        // everything sent meanwhile goes in one follow-up, oldest first
        const followUp = next.text;
        queues.current = next.rest;
        setQueueView(queues.current);
        window.setTimeout(() => void askKellRef.current?.(r, followUp, who), 0);
      }
    }
  }, [roomsAgent, note, push, broker]);
  askKellRef.current = askKell;

  /** Replace one Way card's live state in place (which step is going, done, failed), without touching the message stream. */
  const setWayState = useCallback((r: string, id: string, patch: Partial<NonNullable<WayLine["state"]>>) => {
    const cur = lineStore.current[r] ?? [];
    lineStore.current = {
      ...lineStore.current,
      [r]: cur.map((l) => (l.kind === "ways" && l.id === id ? { ...l, state: { ...l.state, ...patch } } : l)),
    };
    bump((n) => n + 1);
  }, []);

  /** The person picked a Way: run it headless and post the result into the room. The card becomes the run's progress. */
  const pickWay = useCallback(async (r: string, line: WayLine, way: WayChoice, steps?: WayStepDraft[]) => {
    const id = engineRef.current?.roomId(r) ?? infoRef.current[r]?.id;
    if (!id) { note("This room is still syncing. Pick again in a moment.", r); return; }
    if (wayRuns.current.has(line.id)) return;
    wayRuns.current.add(line.id);
    setWayState(r, line.id, { picked: way.id, running: true, step: 0, of: way.steps.length,
      title: way.steps[0]?.title || "", done: false, waiting: false, error: undefined });
    try {
      const out = await roomsAgent.runWay(id, way.id, line.text, (ev) => {
        if (ev.type === "step") {
          setWayState(r, line.id, { running: ev.status !== "done" && ev.status !== "failed", step: ev.order, of: ev.of,
            title: ev.title, ...(ev.error ? { error: ev.error } : {}) });
        } else if (ev.type === "run") {
          setWayState(r, line.id, { running: false, done: ev.status === "done", waiting: ev.status === "waiting_human",
            ...(ev.status === "failed" ? { error: ev.view?.error || "The run failed." } : {}),
            ...(ev.view?.run_id ? { runId: ev.view.run_id } : {}) });
        }
      }, undefined, steps?.map((s) => ({ order: s.order, ...(s.title ? { title: s.title } : {}), ...(s.note ? { note: s.note } : {}) })));
      setWayState(r, line.id, {
        running: false, done: out.view?.status === "done", waiting: out.view?.status === "waiting_human",
        ...(out.view?.status === "failed" ? { error: out.view.error || "The run failed." } : {}),
        ...(out.view?.run_id ? { runId: out.view.run_id } : {}),
      });
    } catch (err) {
      const why = err instanceof Error ? err.message : "That Way could not run.";
      setWayState(r, line.id, { running: false, error: why });
      note(why, r);
    } finally {
      wayRuns.current.delete(line.id);
    }
  }, [roomsAgent, note, setWayState]);
  useEffect(() => { pickWayRef.current = pickWay; }, [pickWay]);

  /** A human step's "Done": report what the person did and let the run go on (2026-11-17). */
  const reportWay = useCallback(async (r: string, line: WayLine, runId: string, text: string) => {
    const id = engineRef.current?.roomId(r) ?? infoRef.current[r]?.id;
    if (!id) { note("This room is still syncing. Try again in a moment.", r); return; }
    setWayState(r, line.id, { running: true, waiting: false });
    try {
      const out = await roomsAgent.reportWay(id, runId, text);
      const v = out.view;
      setWayState(r, line.id, {
        running: false, done: v?.status === "done", waiting: v?.status === "waiting_human",
        ...(v?.status === "failed" ? { error: v.error || "The run failed." } : {}),
        ...(v?.run_id ? { runId: v.run_id } : {}),
      });
    } catch (err) {
      const why = err instanceof Error ? err.message : "That step could not be reported.";
      setWayState(r, line.id, { running: false, error: why });
      note(why, r);
    }
  }, [roomsAgent, note, setWayState]);

  /** "Run without a Way": the cards go and the agent answers the task as it always did. */
  const skipWay = useCallback((r: string, line: WayLine) => {
    const cur = lineStore.current[r] ?? [];
    if (!cur.some((l) => l.kind === "ways" && l.id === line.id)) return;   // a second click after the card went
    lineStore.current = { ...lineStore.current, [r]: cur.filter((l) => !(l.kind === "ways" && l.id === line.id)) };
    bump((n) => n + 1);
    void askKellRef.current?.(r, line.text, "@kell", { skipRoute: true });
  }, []);
  /** The streamed bubble has been fully revealed: the posted message takes its place. Safe to call twice. */
  const flushFinal = useCallback((who: string) => {
    const e = streamingRef.current[who];
    if (!e?.final) return;
    const m = e.final;
    streamingRef.current = (() => { const n = { ...streamingRef.current }; delete n[who]; return n; })();
    setStreaming((p) => { const n = { ...p }; delete n[who]; return n; });
    push(e.room, { kind: "msg", m }, true);
  }, [push]);
  // A hidden tab pauses the reveal; never keep a posted reply waiting longer than its text could take to read.
  useEffect(() => {
    const timers = Object.entries(streaming).filter(([, v]) => v.final).map(([who, v]) =>
      window.setTimeout(() => flushFinal(who), Math.min(9000, 1200 + v.text.length * 28)));
    return () => timers.forEach((t) => window.clearTimeout(t));
  }, [streaming, flushFinal]);


  // Notifications (lib/chat/notify.ts): what reaches you, in the bell, the tab title, the app badge, a chime and, in the background, an OS alert.
  const [prefs, setPrefsState] = useState<Prefs>(DEFAULT_PREFS);
  const prefsRef = useRef(prefs);
  const [notes, setNotes] = useState<Note[]>([]);
  const [tabVisible, setTabVisible] = useState(true);
  useEffect(() => {
    const sync = () => setTabVisible(document.visibilityState !== "hidden");
    sync();
    document.addEventListener("visibilitychange", sync);
    return () => document.removeEventListener("visibilitychange", sync);
  }, []);
  // Settings window (opened from the menu) and the look-and-feel preferences it holds (lib/chat/prefs.ts).
  const [settings, setSettings] = useState<{ open: boolean; section: SectionId }>({ open: false, section: "preferences" });
  const [chatPrefs, setChatPrefsState] = useState<ChatPrefs>(DEFAULT_CHAT_PREFS);
  useEffect(() => { setChatPrefsState(loadChatPrefs(subject)); }, [subject]);
  const setChatPrefs = useCallback((p: ChatPrefs) => { setChatPrefsState(p); saveChatPrefs(subject, p); }, [subject]);
  const [accountName, setAccountName] = useState("");
  useEffect(() => { void import("@/lib/device-profile").then((m) => m.loadDeviceProfile()).then((p) => { if (p) setAccountName(p.name || (p.email ?? "")); }); }, [subject]);
  const openRoomRef = useRef<(r: string | null) => void>(() => {});
  useEffect(() => { const p = loadPrefs(subject); prefsRef.current = p; setPrefsState(p); }, [subject]);
  const setPrefs = useCallback((p: Prefs) => { prefsRef.current = p; setPrefsState(p); savePrefs(subject, p); }, [subject]);
  useEffect(() => { const off = unlockAudio(); return off; }, []);
  const notify = useCallback((kind: NoteKind, r: string | null, title: string, body: string) => {
    const hidden = typeof document !== "undefined" && document.visibilityState === "hidden";
    const d = decide({ kind, room: r, onScreen: r !== null && r === roomRef.current, hidden }, prefsRef.current);
    // Always record Way run lifecycle alerts (approvals & task completions) in the Alerts panel even while on the room,
    // so the person has a real record of pauses and finishes in Menu -> Alerts.
    const shouldRecord = d.record || kind === "approval" || kind === "task";
    if (!shouldRecord) return;
    const n: Note = { id: crypto.randomUUID(), kind, room: r, title, body: previewText(prefsRef.current, body), at: Date.now(), read: false };
    setNotes((p) => [n, ...p].slice(0, 50));
    if (d.sound) chime();
    if (d.os) showOs(n, (x) => openRoomRef.current(x));
  }, []);

  // Every room you have exists in the in-tab relay with the in-tab agents as members.
  useEffect(() => {
    for (const r of roomList.rooms) if (!broker.room(r)) broker.addRoom({ id: r, title: r, members: [HUMAN.handle, ...agentsRef.current] });
    const keep = roomList.rooms.filter((r) => !tempRef.current.has(r));     // temporary rooms are never written down
    writeRooms(kv, subject, { rooms: keep.length ? keep : [DEFAULT_ROOM], current: keep.includes(roomList.current) ? roomList.current : (keep[0] ?? DEFAULT_ROOM) });
  }, [broker, kv, subject, roomList]);

  // An added agent is another instance of kell: just a name. It answers through the same server agent as @kell.
  const addAgent = (handle: string, about?: string) => {
    if (about?.trim()) { const next = { ...presetsRef.current, [handle]: about.trim().slice(0, 1500) }; presetsRef.current = next; setPresets(next); writePresets(kv, subject, next); }
    if (agentsRef.current.includes(handle)) return;
    agentsRef.current = [...agentsRef.current, handle];
    setAgents(agentsRef.current);
    writeAgents(kv, subject, agentsRef.current);
  };

  const removeAgent = (handle: string) => {
    controllers.current.get(`${roomRef.current}|${handle}`)?.abort();
    { const id = tempRef.current.has(roomRef.current) ? null : engineRef.current?.roomId(roomRef.current) ?? infoRef.current[roomRef.current]?.id; if (id) void roomsAgent.stopAgent(id, handle); }
    agentsRef.current = agentsRef.current.filter((h) => h !== handle);
    { const { [handle]: _gone, ...rest } = presetsRef.current; presetsRef.current = rest; setPresets(rest); writePresets(kv, subject, rest); }
    setAgents(agentsRef.current);
    writeAgents(kv, subject, agentsRef.current);
    setActivity((p) => { const n = { ...p }; delete n[handle]; return n; });
    note(`${nameOf(handle)} left the room.`);
  };

  useEffect(() => {
    const off = broker.on((e) => {
      if (e.kind === "message") push(e.message.roomId, { kind: "msg", m: e.message });
      else if (e.kind === "notice") push(e.roomId, { kind: "notice", id: broker.newId(), text: e.text, t: Date.now() });
      else if (e.kind === "activity") setActivity((p) => ({ ...p, [e.handle]: e.activity }));
      else if (e.kind === "paused") setPaused(e.paused);
    });
    return () => { off(); };
  }, [broker, push]);

  // The room starts with one in-tab agent. (A ref guards the development double-run of effects.)
  const started = useRef(false);
  useEffect(() => {
    if (!started.current) { started.current = true; for (const h of readAgents(kv, subject, MAX_AGENTS)) addAgent(h); }
    return () => { started.current = false; agentsRef.current = []; setAgents([]); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [broker]);

  useEffect(() => {
    let live = true;
    describeBacking({ vault, kv, subject }).then((b) => { if (live) setBacking(b); }).catch(() => { if (live) setBacking({ ready: false, text: "Add a key to chat here" }); });
    return () => { live = false; };
  }, [vault, kv, subject]);

  // Keep your rooms the same on every device: push what was sent here, pull what was sent elsewhere.
  useEffect(() => {
    const engine = new SyncEngine({
      api: rapi, history, labels: () => roomListRef.current.rooms.filter((r) => !tempRef.current.has(r)),
      busy: () => Object.keys(streamingRef.current).length > 0 || (tasksRef.current[roomRef.current] ?? []).some((t) => !isFinished(t)),
      hidden: () => document.visibilityState === "hidden",
      live: (id, after, onSignal, signal, onOpen) => rapi.watch(id, after, onSignal, signal, onOpen),
      hooks: {
        onMessages: (label, ms) => {
          for (const m of ms) {
            push(label, { kind: "msg", m }, true);
            if (m.sender.handle === HUMAN.handle) continue;
            if (Date.now() - m.timestamp > NEW_MESSAGE_MS) continue;     // history coming down (a new device, a restore) is not news
            const mine = myHandleRef.current;
            const mention = m.recipients.includes(HUMAN.handle) || (mine !== null && m.recipients.includes(mine));
            const kind: NoteKind = mention ? "mention" : m.sender.type === "human" ? "message" : "agent";
            notify(kind, label, mention ? `${m.sender.displayName} mentioned you` : m.sender.displayName, m.payload.text);
          }
        },
        onRooms: (c) => {
          if (firstRooms.current) firstRooms.current = false;
          else for (const a of c.added) notify("room", a.label, `Added to ${a.title || a.label}`, "A room was added to your account.");
          if (c.added.length) {
            setRoomList((l) => {
              let rooms = l.rooms;
              const fresh: string[] = [];
              for (const a of c.added) if (!rooms.includes(a.label)) fresh.push(a.label);
              if (fresh.length) rooms = [...fresh, ...rooms];
              return { rooms, current: rooms.includes(l.current) ? l.current : rooms[0] };
            });
          }
          // A room the server no longer lists is NEVER deleted here: an empty or partial answer (a redeploy, a reset, a hiccup) must not
          // erase what is on this device. The room and its history stay, and sync re-links it and uploads it again. Removing a room is
          // only ever something you do yourself (the Remove button).
          for (const r of c.removed) {
            if (deletedRooms.current.delete(r)) continue;   // this tab just deleted it: no "kept a copy" notice
            // Said in words the person can act on: which copy, why, and what to do. The old line ("was not found on
            // your account") read like an error and named the room by its slug, so it was neither true of the Way's
            // own room nor clear about what had happened (owner, 2026-11-26).
            push(roomRef.current, {
              kind: "notice", id: crypto.randomUUID(),
              text: `The server no longer has this room (${infoRef.current[r]?.display_name || roomName(r)}), so this copy stays on this device only. `
                + `Its history is safe. If it is a duplicate of a room you still have, remove this one with Remove.`,
              t: Date.now(),
            });
          }
          setInfo((p) => ({ ...p, ...c.info }));
        },
        onNotice: (label, text) => push(label ?? roomRef.current, { kind: "notice", id: crypto.randomUUID(), text, t: Date.now() }),
        onState: setSync,
      },
    });
    engineRef.current = engine;
    engine.start();
    engine.watch(roomRef.current);
    const wake = () => engine.kick();
    window.addEventListener("online", wake);
    document.addEventListener("visibilitychange", wake);
    return () => { engine.stop(); window.removeEventListener("online", wake); document.removeEventListener("visibilitychange", wake); engineRef.current = null; };
  }, [rapi, history, push, notify]);

  // Ask the browser not to evict this site's storage (your history lives in it), and notice if the browser threw away our encryption key.
  useEffect(() => { try { void navigator.storage?.persist?.(); } catch { /* not supported */ } }, []);
  useEffect(() => {
    let live = true;
    void history.load(room).then(async () => {
      if (!live || !history.keyReplaced) return;
      await history.recoverFromKeyLoss();
      await engineRef.current?.resetLocal();
      push(room, { kind: "notice", id: "key-lost", text: "This browser cleared the key that protects your saved history, so the copy on this device could not be opened. Your rooms are on your account and are downloading again.", t: Date.now() });
    }).catch(() => {});
    return () => { live = false; };
  }, [history, room, push]);

  // Once, a little after the chat opens: ask for a tidy-up of memory. The server only runs it when memory is on, it is due and something new was said.
  useEffect(() => {
    const t = window.setTimeout(() => { void mapi.dream(false).catch(() => {}); }, 20_000);
    return () => window.clearTimeout(t);
  }, [mapi]);

  // The open room is followed live: the server tells us the moment something is written there.
  useEffect(() => { engineRef.current?.watch(room); }, [room]);

  // Bring this room's saved history back from this device (what is already on screen wins on a clash).
  const [hydrated, setHydrated] = useState<Record<string, boolean>>({});
  const hydrate = useCallback(async (r: string) => {
    try {
      const saved = await history.load(r);
      const cur = lineStore.current[r] ?? [];
      const have = new Set(cur.flatMap((l) => (l.kind === "msg" ? [l.m.id] : [])));
      const add: Line[] = saved.messages.filter((m) => !have.has(m.id)).map((m) => ({ kind: "msg", m }));
      if (add.length) { lineStore.current = { ...lineStore.current, [r]: [...add, ...cur].sort((a, b) => lineTime(a) - lineTime(b)) }; bump((n) => n + 1); }
      for (const l of add) if (l.kind === "msg" && l.m.sender.type !== "human") captureRef.current(l.m, false); // rebuild canvases from saved history (a version already made from a message is not added twice)
      if (saved.tasks.length) setTasksByRoom((p) => ({ ...p, [r]: mergeTasks(saved.tasks, p[r] ?? []) }));
    } catch { /* nothing saved, or storage blocked: the room simply starts empty */ }
    setHydrated((p) => (p[r] ? p : { ...p, [r]: true }));
  }, [history]);
  useEffect(() => { void hydrate(room); }, [hydrate, room]);

  // Keep each relay task's latest state on this device, so it outlives the server's 7 days.
  const savedTasks = useRef(new Map<string, string>());
  useEffect(() => {
    for (const list of Object.values(tasksByRoom)) {
      for (const t of list) {
        const sig = `${t.status}|${t.claimed_at}|${t.finished_at}|${t.result?.length ?? 0}`;
        if (savedTasks.current.get(t.id) === sig) continue;
        savedTasks.current.set(t.id, sig);
        history.saveTask(t).catch(() => warnHistory());
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tasksByRoom, history]);

  // The relay: your agents and this room's tasks, fetched now and again every few seconds while the page is visible.
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (!live) return;
      // A temporary room and a Way's room have no relay agents of their own; polling there was pure background
      // load (S09 3A.3). The effect re-runs when the room changes.
      const wayRoom = Boolean(infoRef.current[room]?.way_id)
        || new URLSearchParams(window.location.search).get("way")
      if (tempRef.current.has(room) || wayRoom) return;
      let busy = false;
      if (typeof document === "undefined" || document.visibilityState !== "hidden") {
        try {
          const have = tasksRef.current[room] ?? [];
          const [a, t] = await Promise.all([api.agents(infoRef.current[room]?.id), api.tasks(room, cursorOf(have))]);
          if (!live) return;
          setRelayAgents(a);
          if (t.length) {
            const before = new Map(have.map((x) => [x.id, x.status]));
            for (const x of t) {
              const was = before.get(x.id);
              if (was === x.status) continue;
              const who = nameOf(relayAgentsRef.current.find((a) => a.id === x.agent_id)?.handle ?? "An agent");
              if (x.status === "needs_approval") notify("approval", room, `${who} needs your approval`, x.text);
              else if (x.status === "done") notify("task", room, `${who} finished a task`, x.result ?? x.text);
              else if (x.status === "failed") notify("task", room, `${who} could not finish a task`, x.result ?? x.text);
            }
            setTasksByRoom((p) => ({ ...p, [room]: mergeTasks(p[room] ?? [], t) }));
          }
          setRelayError("");
          busy = [...have, ...t].some((x) => !isFinished(x));
        } catch (err) {
          if (!live) return;
          setRelayError(err instanceof Error ? err.message : "The agent relay is unavailable.");
        }
      }
      if (live) timer = setTimeout(tick, busy ? 2500 : 7000);
    };
    void tick();
    return () => { live = false; if (timer) clearTimeout(timer); };
  }, [api, room, notify]);

  const tasks = tasksByRoom[room] ?? [];
  const lines = lineStore.current[room] ?? [];

  /** Name this run (§3.8 #4): `rooms.display_name` only — the `#slug` title is the owner's separate operation. */
  async function saveRunName(next: string | null) {
    const sid = infoRef.current[room]?.id ?? engineRef.current?.roomId(room);
    if (!sid) return;
    try {
      await rapi.setRoomName(sid, next);
      engineRef.current?.kick();          // the room list carries the new name; the next sync pass shows it
    } catch (err) {
      note(err instanceof Error ? err.message : "Couldn't name this run.");
    }
  }

  async function act(id: string, what: "approve" | "cancel") {
    try {
      const t = await (what === "approve" ? api.approve(id) : api.cancel(id));
      setTasksByRoom((p) => ({ ...p, [t.room]: mergeTasks(p[t.room] ?? [], [t]) }));
    } catch (err) { note(err instanceof Error ? err.message : "That didn't work."); }
  }

  const items: Item[] = (() => {
    const out: Item[] = [];
    type Run = ReturnType<typeof groupMessages>[number];
    const seq: Array<{ kind: "run"; run: Run } | { kind: "line"; l: Exclude<Line, { kind: "msg" }> }> = [];
    let buf: GroupMessage[] = [];
    const flush = () => {
      for (const run of groupMessages(buf)) seq.push({ kind: "run", run });
      buf = [];
    };
    for (const l of lines) {
      if (l.kind === "msg") buf.push(l.m);
      else { flush(); seq.push({ kind: "line", l }); }
    }
    flush();
    // What Retry re-runs, per run: one of your own messages re-sends it; an agent's answer re-runs the latest human
    // message before it (the mention that woke it), and @kell answers again without re-posting that message.
    let lastHuman = "";
    const byId = new Map(lines.flatMap((l) => (l.kind === "msg" ? [[l.m.id, l.m] as const] : [])));
    for (const s of seq) {
      if (s.kind !== "run") {
        const l = s.l;
        if (l.kind === "ways") {
          // The choice, in the chat: kell stops here until one is picked (or "Run without a Way"). Several Ways scroll
          // sideways; the card is the rooms' tool sign-in card with the Way's own tile, name, one line and action.
          const st = l.state || {};
          const running = !!st.running;
          const empty = l.ways.length === 0;
          out.push({ t: l.t, key: l.id, node: (
            <MessageScroller.Item key={l.id} className="dg-way-card" role="group" aria-label={empty ? "Procedure search result" : "Choose a procedure"}>
              <div className="dg-way-head">
                <div className="dg-way-head-row">
                  <b>{empty ? "No stored procedure for this task"
                    : l.ways.length === 1 ? "One procedure fits this task" : `${l.ways.length} procedures fit this task`}</b>
                  {l.goal?.name && <span className="dg-way-goal" title={l.goal.name}>{l.goal.name}</span>}
                </div>
                <span>{empty ? "kell can still work on it: the model runs only after you say so."
                  : st.error ? `That Way stopped: ${st.error}`
                    : st.done ? "Done. The result is in the room."
                      : st.waiting ? "It needs you at one step; the room message says what."
                        : running ? "kell is running it now; the result comes into the room."
                          : "Pick one and kell continues. It waits until you do."}</span>
              </div>
              {empty ? (
                <div className="dg-way-empty">
                  {(l.goals ?? []).length > 0 && (
                    <div className="dg-way-goals" aria-label="Goals the search matched">
                      {(l.goals ?? []).slice(0, 6).map((g) => (
                        <span key={g.id} className="dg-way-goal-chip" data-has-way={g.hasWay || undefined} title={g.name}>
                          {g.name}{g.hasWay ? "" : " · no Way"}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
              <ol className="dg-way-strip">
                {l.ways.map((w, i) => {
                  const picked = st.picked === w.id;
                  const key = `${l.id}-${i}`;
                  const edited = wayDrafts[key];
                  return (
                    <li key={key} className="dg-way-item" data-picked={picked || undefined} data-open={wayDetail?.key === key || undefined}>
                      <div className="dg-way-top">
                        {w.icon && <img className="dg-way-icon" src={w.icon} alt="" loading="lazy" />}
                        {i === 0 && l.ways.length > 1 ? <span className="dg-way-best">Best fit</span> : null}
                        {picked ? (
                          <span className="dg-way-actions">
                            <span className="dg-way-run" role="status" aria-live="polite">
                              {st.error ? "Stopped"
                                : st.done ? "Done"
                                  : st.waiting ? "Waiting for you"
                                    : `Step ${st.step || 0} of ${st.of || w.steps.length}${st.title ? ` · ${st.title}` : ""}`}
                            </span>
                            {st.error && !running ? (
                              <button type="button" className="dg-way-btn" onClick={() => void pickWay(roomRef.current, l, w, edited)}>
                                <span>Try again</span><span className="sq" aria-hidden="true">→</span>
                              </button>
                            ) : null}
                          </span>
                        ) : (
                          <button type="button" className="dg-way-btn" disabled={running || Boolean(st.picked)}
                            onClick={() => void pickWay(roomRef.current, l, w, edited)}>
                            <span>Use</span><span className="sq" aria-hidden="true">→</span>
                          </button>
                        )}
                      </div>
                      <button type="button" className="dg-way-open" onClick={() => setWayDetail({ line: l, way: w, key })}
                        aria-label={`Details for ${w.name}`}>
                        <span className="dg-way-name" title={w.name}>{w.name}</span>
                        {w.why && <span className="dg-way-desc">{w.why}</span>}
                        <span className="dg-way-meta">
                          {w.goal?.name && <i className="dg-way-goal" title={w.goal.name}>{w.goal.name}</i>}
                          <i data-approval={w.approval}>{w.approval.replace(/_/g, " ")}</i>
                          <i>{w.steps.length} {w.steps.length === 1 ? "step" : "steps"}</i>
                          {w.tool && <i className="dg-way-tool" title={w.tool}>{w.tool}</i>}
                        </span>
                      </button>
                      {picked && w.steps.length > 0 ? (
                        <ol className="dg-way-steps" aria-label={`${w.steps.length} steps`}>
                          {w.steps.map((s, n) => (
                            <li key={`${s.order}-${n}`} style={{ ["--i" as any]: n }}
                              data-state={st.done || (st.step || 0) > s.order ? "done"
                                : (st.step || 0) === s.order ? "running" : "todo"}>
                              <span className="dg-way-dot" aria-hidden="true" />
                              <span className="dg-way-step-title">{s.title}</span>
                            </li>
                          ))}
                        </ol>
                      ) : null}
                      {st.waiting && st.runId && (
                        // A human step: the run waits until the person says they did it (and, optionally, what they did).
                        <div className="dg-way-human">
                          <input value={wayNotes[l.id] || ""} aria-label="What you did"
                            placeholder="What you did (optional)"
                            onChange={(e) => setWayNotes((p) => ({ ...p, [l.id]: e.target.value }))} />
                          <button type="button" className="dg-way-btn"
                            onClick={() => void reportWay(roomRef.current, l, st.runId!, wayNotes[l.id] || "")}>
                            <span>Done</span><span className="sq" aria-hidden="true">→</span>
                          </button>
                        </div>
                      )}
                    </li>
                  );
                })}
              </ol>
              )}
              {!st.picked && !st.done && (
                <button type="button" className="dg-way-skip" onClick={() => skipWay(roomRef.current, l)}>
                  {empty ? "Let kell work on it" : "Run without a Way"}
                </button>
              )}
            </MessageScroller.Item>
          ) });
          continue;
        }
        out.push({ t: l.t, key: l.id, node: <MessageScroller.Item key={l.id} className="dg-notice" role="status">{withLinks(l.text)}</MessageScroller.Item> });
        continue;
      }
      const run = s.run;
      const texts = run.messages.map((m) => m.payload.text).filter((t): t is string => Boolean(t));
      const mine = run.sender.type === "human" && run.sender.handle === HUMAN.handle;
      if (run.sender.type === "human") {
        const t = texts[texts.length - 1];
        if (t) lastHuman = t;
      }
      const agentRun = run.sender.type !== "human";
      const isKell = agentRun && nameOf(run.sender.handle) === "kell";
      const prompt = mine ? texts[texts.length - 1] ?? "" : agentRun ? lastHuman : "";
      out.push({
        t: run.messages[0].timestamp, key: run.key,
        node: (
          <MessageScroller.Item key={run.key} messageId={run.key} className="dg-run" data-agent={agentRun}>
            {run.sender.type === "human"
              ? <PersonAvatar sub={run.sender.sub} mine={run.sender.handle === HUMAN.handle} selfSub={subject} initials={initials(run.sender.handle)} />
              : <Avatar who={run.sender} />}
            <div className="dg-col">
              <div className="dg-meta">
                <b>{nameOf(run.sender.handle)}</b>
                {agentRun && <span className="dg-badge">agent</span>}
                <time>{time(run.messages[0].timestamp)}</time>
              </div>
              {run.messages.map((m) => (
                <div key={m.id} className="dg-msg">
                  {m.replyTo && (() => {
                    const q = byId.get(m.replyTo);
                    return q
                      ? <button type="button" className="dg-replyq small" onClick={() => jumpTo(q.id)} title="Show the message this replies to">
                          <b>{q.sender.handle === HUMAN.handle ? "You" : nameOf(q.sender.handle)}</b> <span>{quoteText(q.payload.text)}</span>
                        </button>
                      : <span className="dg-replyq small dim">Reply to an earlier message</span>;
                  })()}
                  <Body m={m} />
                  {m.payload.text ? (
                    <MessageActions
                      copyText={m.payload.text}
                      retryText={(mine ? m.payload.text : agentRun ? lastHuman : "") || undefined}
                      onCopy={(t) => copyRoomText(t)}
                      onRetry={(t) => { if (mine || !isKell) void submit(t); else void askKell(roomRef.current, t); }}
                      onReply={tempRef.current.has(room) ? undefined : () => startReply(m)}
                      onEdit={mine ? () => { setEditing(m); setDraft((d) => ({ text: splitFiles(m.payload.text).text, n: d.n + 1 })); } : undefined}
                      vote={votes[m.id] ?? 0}
                      onVote={agentRun && !tempRef.current.has(room) ? (v) => void voteOn(room, m.id, v) : undefined}
                      retryLabel={mine ? "Send this again" : isKell ? "Ask @kell again" : "Ask again"}
                    />
                  ) : null}
                </div>
              ))}
            </div>
          </MessageScroller.Item>
        ),
      });
    }
    for (const task of tasks) {
      const ag = relayAgents.find((a) => a.id === task.agent_id);
      const handle = ag?.handle ?? "@agent";
      const t = Date.parse(task.created_at);
      out.push({
        t, key: `task-${task.id}`,
        node: (
          <MessageScroller.Item key={`task-${task.id}`} className="dg-task" data-status={task.status}>
            <div className="dg-meta">
              <b>You</b><span aria-hidden="true">→</span><b>{nameOf(ag ? (ag.mine === false && ag.owner ? `@${ag.owner}/${ag.name}` : handleOf(ag)) : handle)}</b>
              <span className="dg-status" data-status={task.status}>{task.status === "needs_approval" && ag?.mine === false && ag.owner ? `Waiting for ${ag.owner} to approve` : STATUS[task.status]}</span>
              <time>{time(t)}</time>
            </div>
            <div className="dg-body"><p>{task.text}</p></div>
            {task.status === "needs_approval" && ag?.mine === false && <p className="dg-hint">{ag.owner} has to approve this before {nameOf(handle)} picks it up: it runs in their agent.</p>}
            {task.status === "queued" && ag && !ag.online && <p className="dg-hint">{nameOf(handle)} is offline. It will pick this up the next time it checks its inbox.</p>}
            {(task.status === "queued" || task.status === "claimed") && (
              <p className="dg-working"><span className="dg-pulse" aria-hidden="true" /> {nameOf(handle)} is working…</p>
            )}
            {task.result && task.posted && <p className="dg-hint">{nameOf(handle)} answered in the room.</p>}
            {task.result && !task.posted && (
              <div className="dg-result">
                <div className="dg-meta">
                  <b>{nameOf(handle)}</b><span className="dg-badge">agent</span>
                  <MessageActions copyText={task.result} onCopy={(t) => copyRoomText(t)} />
                </div>
                <div className="dg-body"><Markdown text={task.result} /></div>
              </div>
            )}
            {!isFinished(task) && (
              <div className="dg-task-actions">
                {task.status === "needs_approval" && ag?.mine !== false && <button type="button" className="dg-mini" onClick={() => void act(task.id, "approve")}>Approve</button>}
                <button type="button" className="dg-mini" onClick={() => void act(task.id, "cancel")}>Cancel</button>
              </div>
            )}
            {isFinished(task) && (
              <div className="dg-task-actions">
                <button type="button" className="dg-mini" onClick={() => void resendTask(task)}>Ask again</button>
              </div>
            )}
          </MessageScroller.Item>
        ),
      });
    }
    return out.sort((a, b) => a.t - b.t);
  })();

  const streamingHere = Object.entries(streaming).filter(([, v]) => v.room === room);
  const kellHere = kellBusy[room] === true && streaming["@kell"] === undefined;
  const liveText = JSON.stringify(streaming);
  useEffect(() => { scrollToEnd({ instant: true }); }, [scrollToEnd, room]);
  const itemKeys = items.map((i) => i.key).join("|");
  useEffect(() => { follow(); }, [itemKeys, tasks, liveText, follow]);

  // Tell your account how far you have read here, so unread counts follow you to your other devices.
  useEffect(() => {
    const t = setTimeout(() => void engineRef.current?.markRead(room), 1200);
    return () => clearTimeout(t);
  }, [room, itemKeys]);

  // Who is in this room (once it exists on your account). Changing them happens in Manage rooms.
  const synced = info[room] !== undefined;

  /**
   * The Way this room is running, when the person arrived from one (`/chat?room=…&way=…`).
   *
   * Read from the URL rather than from room state: the room row knows its `way_submission_id`, but this component
   * receives room *names*, not that projection, and inventing a fetch here would be a second source of truth. Absent
   * is honest — the rail then shows its advertising slot and says there is nothing to relate yet.
   */
  const [urlSearch, setUrlSearch] = useState(() => (typeof window === "undefined" ? "" : window.location.search))
  useEffect(() => {
    const sync = () => setUrlSearch(window.location.search)
    window.addEventListener("popstate", sync)
    return () => window.removeEventListener("popstate", sync)
  }, [])
  const urlParams = useMemo(() => new URLSearchParams(urlSearch), [urlSearch])

  const wayIdFromUrl = urlParams.get("way") || ""
  /**
   * The Way this room runs. The URL is only one of the sources: a room opened from the sidebar carries no `?way=`, and
   * reading the URL alone left the rail showing "Open a Way to see related ones" for a room that plainly is one
   * (owner, 2026-11-30: "there's no way I'm seeing that is related to another"). The room row knows its
   * `way_submission_id` -- the same column its `kind` is derived from -- so that is the first source and the URL is the
   * fallback, for the moment between arriving and the first sync filling `info` in.
   */
  const roomWayId = info[room]?.way_id || wayIdFromUrl;

  /**
   * The room the URL asked for (`/chat?room=<server room id>&way=<submission id>`), or "" for none.
   *
   * This used to be ignored: only `?way=` was read, so every link from the Way page and the paid page landed in
   * whatever room was last open, with a run panel pointed at the wrong room. Rooms are keyed by NAME on this device
   * while the URL carries the server's room id, so the name is found through `info` once sync has filled it in.
   */
  const wantedRoomId = urlParams.get("room") || "";
  /**
   * Arrived from the Way page's "Run it" (`?start=inputs`). The room is reused per (owner, Way), so
   * without this the panel opens on the previous run's files; with it, the inputs are revealed and
   * the person starts a run instead of reading an old one.
   */
  const startOnInputs = urlParams.get("start") === "inputs";
  /**
   * The room the URL asked for, once sync has resolved it to this device's name. `?way=` arriving is a hint that this
   * is a Way's room, never the proof: the room row's own `kind` is.
   */
  const [wayRoomName, setWayRoomName] = useState<string | null>(null);
  useEffect(() => {
    if (!roomWayId) { setWayRoomName(null); return; }
    if (wayRoomName !== null) return;
    const resolved = wantedRoomId ? Object.keys(info).find((n) => info[n]?.id === wantedRoomId) : room;
    if (resolved) setWayRoomName(resolved);
  }, [roomWayId, room, wantedRoomId, wayRoomName, info]);

  /**
   * Arriving from `/chat?room=<id>`: wait to render the chat pane until sync has resolved `wantedRoomId` to its
   * room name, so an execution room never flashes the General chat window while loading.
   */
  const [wantedRoomResolved, setWantedRoomResolved] = useState(!wantedRoomId);
  useEffect(() => { setWantedRoomResolved(!wantedRoomId); }, [wantedRoomId]);

  /** What the SERVER says this room is. Sync fills `info` a few seconds after a cold load. */
  const roomKindIsExecution = info[room]?.kind === "execution"
  /**
   * Nothing has said what this room is yet: `info` has no row for it, OR we arrived with `?room=` / `?way=` and
   * haven't switched into that target room yet. Until then the room must not be drawn as a chat -- that is what put
   * the composer and "No messages yet" in front of an execution room on cold open.
   */
  const awaitingWantedRoom = Boolean(wantedRoomId) && !wantedRoomResolved;
  const roomKindUnknown = (info[room] === undefined && !roomWayId)
    || awaitingWantedRoom
    || (Boolean(roomWayId) && wayRoomName === null);

  /**
   * The server said this room has no Way. Stored per room so a later room is unaffected, and so it can never
   * oscillate with `roomIsWay`: once a room is known not to be a Way, it stays that way for this visit.
   */
  const [waySaysNoWayRooms, setWaySaysNoWayRooms] = useState<Record<string, true>>({});
  const waySaysNoWay = Boolean(waySaysNoWayRooms[room])
  const markNotAWay = useCallback(() => {
    setWaySaysNoWayRooms((p) => (p[room] ? p : { ...p, [room]: true }))
  }, [room])

  /**
   * Whether this room shows the run instead of the conversation.
   *
   * Two independent facts make it true, and either is enough:
   *   * the server says the room runs a Way (`kind`), which is what the sidebar badge also reads, so the badge and the
   *     pane can never disagree; or
   *   * the address arrived from a Way's page with `?way=` and named this room.
   *
   * It used to be the second alone. That drew the chat for every Way room opened from the sidebar -- the room was
   * badged "steps" and then showed a conversation with nothing in it (owner, 2026-11-26). `waySaysNoWay` still wins:
   * if `/run` answers that this room has no Way after all, the pane lets go and the conversation returns.
   */
  const roomIsWay = !waySaysNoWay
    && (roomKindIsExecution || (Boolean(roomWayId) && wayRoomName !== null && room === wayRoomName));

  /** The person asked to chat in a Way's room. Reset when they change rooms, so another room gets its own default. */
  const [wayChatOpen, setWayChatOpen] = useState(false);
  useEffect(() => { setWayChatOpen(false); }, [room]);
  const showWayPanel = roomIsWay && !wayChatOpen;

  /**
   * Arriving from `/chat?room=<id>`: switch to that room once sync has told us its name.
   *
   * Runs until it lands (sync is a few seconds behind a fresh page load) and then stops matching, because `room`
   * now equals the name it wanted. If the id never appears -- a room from another device, or a deleted one -- the
   * person stays where they are rather than being shown a room that does not exist.
   */
  /**
   * Arriving from `/chat?room=<id>`: switch to that room once, and never again.
   *
   * It used to re-run on every `info`/`room` change and dragged the person back to the Way's room the moment they
   * clicked anything else ("I'm not able to switch back to general", twice, 2026-11-23). The deeper mistake was
   * treating the address bar as state: it records how you arrived. So the switch happens ONCE, from the mount
   * effect, and the room the person picks afterwards is the room they get.
   */
  const switchToWantedRoom = useRef(false);
  useEffect(() => {
    if (!wantedRoomId || switchToWantedRoom.current) return;
    const name = Object.keys(info).find((n) => info[n]?.id === wantedRoomId);
    if (!name) return;                       // sync has not listed it yet: try again when info changes
    switchToWantedRoom.current = true;       // locked before the state update, so no second pass can fight a click
    if (name !== roomRef.current) {
      setRoomList((l) => (l.rooms.includes(name) ? { ...l, current: name } : { rooms: [name, ...l.rooms], current: name }));
    }
    setWantedRoomResolved(true);
  }, [wantedRoomId, info]);
  // Safety net: if a stale/deleted `?room=` id never appears after sync finishes, release the placeholder after 4s.
  useEffect(() => {
    if (!wantedRoomId || wantedRoomResolved) return;
    const t = window.setTimeout(() => setWantedRoomResolved(true), 4000);
    return () => window.clearTimeout(t);
  }, [wantedRoomId, wantedRoomResolved]);
  // A room shows "no messages" only once its history could have arrived: saved on this device, or from the account.
  // Before, every room said "No messages in General yet" for about 3 s and then filled in (2026-11-05).
  //
  // This is "can history still arrive", NOT "has it arrived" (owner, 2026-11-29: a room that has loaded sat behind
  // "Loading messages…"). Three things settle it, and any one is enough:
  //   * the room was made in this session: it is empty because it is new, and there is nothing to fetch;
  //   * this device's history has been read for the room (`hydrated`): whatever was on disk is on screen;
  //   * a sync pass has finished for this account (idle, or live on the open room): every room's messages are in, and
  //     nothing is on its way.
  // The old sixth-second timer said "arrived" for a room the account never answered, which is how a room that had
  // already loaded sat behind a loading line. It is kept only as the floor for the case where the very first pass
  // fails, so a room cannot claim "no messages" from a state it never disproved.
  const [waited, setWaited] = useState<Record<string, boolean>>({});
  useEffect(() => {
    if (waited[room]) return;
    const t = window.setTimeout(() => setWaited((p) => ({ ...p, [room]: true })), 6000);
    return () => window.clearTimeout(t);
  }, [room, waited]);
  const syncSettled = sync.status === "idle" || sync.live === true
  const roomReady = tempRef.current.has(room)
    || hydrated[room] === true
    || syncSettled
    || waited[room] === true;
  useEffect(() => {
    const sid = engineRef.current?.roomId(room);
    if (!sid) { setMembers([]); return; }
    let live = true;
    rapi.members(sid).then((m) => { if (live) setMembers(m); }).catch(() => { if (live) setMembers([]); });
    return () => { live = false; };
  }, [room, synced, rapi, manageOpen]); // reloaded when Manage rooms closes, since roles and people may have changed

  // The shell is as tall as what is actually visible (a phone's on-screen keyboard covers part of the layout viewport).
  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return;
    const fit = () => { document.documentElement.style.setProperty("--dg-h", `${Math.round(vv.height)}px`); if (vv.offsetTop) window.scrollTo(0, 0); };
    fit();
    vv.addEventListener("resize", fit);
    vv.addEventListener("scroll", fit);
    return () => { vv.removeEventListener("resize", fit); vv.removeEventListener("scroll", fit); document.documentElement.style.removeProperty("--dg-h"); };
  }, []);
  useEffect(() => {
    if (!menuOpen) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setMenuOpen(false); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [menuOpen]);

  // ---- rooms
  /** Wide screens have a panel that can be closed; phones have a drawer. Closing or opening must touch only the one that is on screen,
   *  or a drawer closed with the x leaves the panel flag set and the next "Open sidebar" tap opens nothing. */
  const isWide = () => typeof window === "undefined" || typeof window.matchMedia !== "function" || window.matchMedia("(min-width: 761px)").matches;
  const closeSidebar = () => { if (isWide()) setPanelHidden(true); else setMenuOpen(false); };
  const openSidebar = () => { if (isWide()) setPanelHidden(false); else setMenuOpen(true); };
  const toggleSidebar = () => { if (isWide()) setPanelHidden((h) => !h); else setMenuOpen((o) => !o); };
  const chooseRoom = (r: string) => { setRoomList((l) => ({ ...l, current: r })); setMenuOpen(false); };
  openRoomRef.current = (r) => { if (r && roomList.rooms.includes(r)) chooseRoom(r); };

  // Search (Cmd+K or Ctrl+K, or the menu): reads the messages saved on this device, and opens a room at the message found.
  const [searchOpen, setSearchOpen] = useState(false);

  // Canvas: documents, code and pages the agents wrote, with their versions, on this device (encrypted).
  const [canvases, setCanvases] = useState<Canvas[]>([]);
  const canvasesRef = useRef<Canvas[]>([]);
  canvasesRef.current = canvases;
  const [canvasOpen, setCanvasOpen] = useState(false);
  // A run's output file in the same right-hand pane: read-only, and not a document (components/chat/RunFilePanel).
  const [runFile, setRunFile] = useState<ArtifactFile | null>(null);
  // Every output of that run, for the Canvas artifact switcher (S11 3.2); published by WayRunPanel.
  const [runFiles, setRunFiles] = useState<ArtifactFile[]>([]);
  const [roomRunState, setRoomRunState] = useState<Record<string, string>>({});
  // "Desktop sessions": the kell desktop app's sessions, driven from here (components/chat/DesktopPanel.tsx). It shares the right-hand
  // panel with the canvas, so opening one closes the other. The dot is what waits on you (approvals, permissions).
  const [desktopOpen, setDesktopOpen] = useState(false);
  const [desktopPending, setDesktopPending] = useState(0);
  // "Submit a Way" shares the same panel. ?panel=desktop or ?panel=submit opens one (the desktop app's Code pane links here that way).
  const [submitOpen, setSubmitOpen] = useState(false);
  useEffect(() => { if (canvasOpen) { setDesktopOpen(false); setSubmitOpen(false); setRunFile(null); } }, [canvasOpen]);
  useEffect(() => { if (desktopOpen) { setCanvasOpen(false); setSubmitOpen(false); setRunFile(null); } }, [desktopOpen]);
  useEffect(() => { if (submitOpen) { setCanvasOpen(false); setDesktopOpen(false); setRunFile(null); } }, [submitOpen]);
  useEffect(() => { if (runFile) { setCanvasOpen(false); setDesktopOpen(false); setSubmitOpen(false); } }, [runFile]);
  // Opening Canvas (or a Way output file in Canvas) collapses the left rooms sidebar by default for maximum focus.
  useEffect(() => {
    if (canvasOpen || runFile) {
      setPanelHidden(true);
      setMenuOpen(false);
    }
  }, [canvasOpen, runFile]);
  // A file belongs to the run it came from; leaving the room closes it rather than showing another room's output.
  useEffect(() => { setRunFile(null); setRunFiles([]); }, [room]);
  useEffect(() => {
    const want = new URLSearchParams(window.location.search).get("panel");
    if (want === "desktop") setDesktopOpen(true);
    if (want === "submit") setSubmitOpen(true);
  }, []);
  useEffect(() => {
    const check = () => void kapi.overview().then((o) => setDesktopPending(o.pending.length)).catch(() => undefined);
    check();
    const t = window.setInterval(check, 60_000);
    return () => window.clearInterval(t);
  }, [kapi]);
  const [canvasId, setCanvasId] = useState<string | null>(null);
  const canvasContextRef = useRef<{ title: string; kind: string; text: string } | null>(null);
  const selectionRef = useRef("");                      // the part of the canvas highlighted when "Ask kell to edit" was pressed, for the next ask only
  const canvasOpenRef = useRef(false);
  canvasOpenRef.current = canvasOpen;
  const [docTitle, setDocTitle] = useState<string | null>(null);   // the document to show first in the shared docs panel
  const [docList, setDocList] = useState<DocInfo[]>([]);
  // What you have already looked at, so the count beside "Docs" is only what is new to you. Kept on this device, per account.
  const seenKey = `kell:docs-seen:${subject}`;
  const [seen, setSeen] = useState<Record<string, number>>({});
  useEffect(() => { try { setSeen(JSON.parse(window.localStorage.getItem(seenKey) ?? "{}") as Record<string, number>); } catch { setSeen({}); } }, [seenKey]);
  const markSeen = useCallback((id: string, version: number) => {
    setSeen((p) => {
      if ((p[id] ?? 0) >= version) return p;
      const n = { ...p, [id]: version };
      try { window.localStorage.setItem(seenKey, JSON.stringify(n)); } catch { /* storage blocked: the count comes back after a reload */ }
      return n;
    });
  }, [seenKey]);
  const [draft, setDraft] = useState<{ text: string; n: number }>({ text: "", n: 0 });
  useEffect(() => { void history.listDocs<Canvas>("canvas").then((l) => setCanvases(l.map((d) => d.value))).catch(() => {}); }, [history]);
  const storeCanvas = (c: Canvas) => {
    const next = canvasesRef.current.some((x) => x.id === c.id) ? canvasesRef.current.map((x) => (x.id === c.id ? c : x)) : [...canvasesRef.current, c];
    canvasesRef.current = next; setCanvases(next);
    if (!tempRef.current.has(c.room)) void history.putDoc("canvas", c.id, c).catch(() => {});
  };
  captureRef.current = (m, live = true) => {
    const changed = captureFrom(canvasesRef.current, { id: m.id, room: m.roomId, by: m.sender.handle, text: m.payload.text, at: m.timestamp }, () => crypto.randomUUID());
    for (const c of changed) storeCanvas(c);
    if (changed.length) { setCanvasId(changed[0].id); setDocTitle(changed[0].title); if (live && m.roomId === roomRef.current) setCanvasOpen(true); } // a canvas an agent just wrote opens beside the chat
    else if (live && m.roomId === roomRef.current && m.sender.type !== "human") {
      // an empty block is a card for a canvas the server already holds (it was too big for one message): open the panel at its title
      const held = extractCanvasBlocks(m.payload.text).find((b) => !b.text.trim());
      if (held) { setDocTitle(held.title); setCanvasOpen(true); }
    }
  };
  // Canvases kept only on this device (made before shared canvas existed) are copied to the room on your account once, so clearing this
  // browser never loses them. A title the room already has is left alone.
  useEffect(() => {
    const sid = info[room]?.id;
    if (!sid || tempRef.current.has(room) || !canvases.length) return;
    const key = `kell:docs-copied:${subject}`;
    let done: string[] = [];
    try { done = JSON.parse(window.localStorage.getItem(key) ?? "[]") as string[]; } catch { done = []; }
    const todo = canvases.filter((c) => c.room === room && !done.includes(c.id));
    if (!todo.length) return;
    let live = true;
    void (async () => {
      // what the room already has, by stored title or by the name shown for it: a canvas stored under an id is the same canvas as the one named by its text
      let have = new Set<string>();
      try { have = new Set((await dapi.list(sid)).flatMap((d) => [d.title, d.label ?? ""]).map((t) => t.toLowerCase()).filter(Boolean)); } catch { /* offline: create() below answers 409 for a title that exists */ }
      for (const c of todo) {
        const last = c.versions[c.versions.length - 1];
        if (have.has(c.title.toLowerCase())) { done = [...done, c.id]; if (live) try { window.localStorage.setItem(key, JSON.stringify(done)); } catch { /* storage blocked */ } continue; }
        try { await dapi.create(sid, c.title, c.kind, last.text); } catch (e) { if (!(e as { status?: number }).status || (e as { status?: number }).status !== 409) continue; }
        done = [...done, c.id];
        if (live) try { window.localStorage.setItem(key, JSON.stringify(done)); } catch { /* storage blocked */ }
      }
    })();
    return () => { live = false; };
  }, [info, room, canvases, dapi, subject]);

  const syncedRoomRef = useRef<string | undefined>(undefined);
  syncedRoomRef.current = info[room]?.id;
  const canvasCtx = useMemo(() => ({
    open: (title: string) => {
      const c = canvasesRef.current.find((x) => x.room === roomRef.current && x.title.toLowerCase() === title.toLowerCase());
      if (c) setCanvasId(c.id);
      setDocTitle(title);
      setCanvasOpen(true);
    },
    /** A page an agent wrote in a message: opens it in the canvas (made a document of the room, or kept on this device in a temporary room). */
    openPage: async (title: string, html: string) => {
      const room = roomRef.current;
      const sid = syncedRoomRef.current;
      if (sid && !tempRef.current.has(room)) {
        try { await dapi.create(sid, title, "html", html); } catch { /* a document with this title is already there: it is opened as it is */ }
        setDocTitle(title); setCanvasOpen(true);
        return;
      }
      const have = canvasesRef.current.find((x) => x.room === room && x.title.toLowerCase() === title.toLowerCase());
      const c = have ?? newCanvas(crypto.randomUUID(), room, title, "html", html, "you");
      if (!have) storeCanvas(c);
      setCanvasId(c.id); setCanvasOpen(true);
    },
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }), [dapi]);
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") { e.preventDefault(); setSearchOpen((o) => !o); } };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, []);
  const loadForSearch = useCallback(async () => {
    const activeRooms = new Set(roomListRef.current.rooms);
    const seen = new Set<string>();
    const out: Array<{ room: string; m: GroupMessage }> = [];
    const add = (room: string, m: GroupMessage) => {
      if (!activeRooms.has(room)) return;
      const key = `${room}:${m.id}`;
      if (!seen.has(key)) { seen.add(key); out.push({ room, m }); }
    };
    for (const [room, lines] of Object.entries(lineStore.current)) for (const l of lines) if (l.kind === "msg") add(room, l.m);
    try {
      for (const room of await history.rooms()) {
        if (!activeRooms.has(room)) continue;
        for (const m of (await history.load(room)).messages) add(room, m);
      }
    } catch { /* storage blocked: search what is on screen */ }
    return out;
  }, [history]);
  const pickSearch = (r: string, id: string | null) => {
    if (r !== roomRef.current) chooseRoom(r);
    if (!id) return;
    const find = (tries: number) => {
      const el = document.querySelector<HTMLElement>(`[data-mid="${CSS.escape(id)}"]`);
      if (el) { el.scrollIntoView({ block: "center", behavior: "smooth" }); el.setAttribute("data-found", ""); window.setTimeout(() => el.removeAttribute("data-found"), 2400); }
      else if (tries > 0) window.setTimeout(() => find(tries - 1), 150);
    };
    window.setTimeout(() => find(10), 120);
  };
  // Seeing the room is seeing its alerts: once the tab is visible and the room is open, its notifications are removed
  // (and the system alert for it is taken back). A note for another room stays until that room is opened or its entry
  // is clicked.
  useEffect(() => {
    if (!tabVisible || !notes.some((n) => n.room === room)) return;
    closeOs(room);
    setNotes((p) => p.filter((n) => n.room !== room));
  }, [room, tabVisible, notes]);
  const unreadTotal = Object.entries(info).reduce((a, [r, v]) => a + (r === room ? 0 : v.unread), 0);
  useEffect(() => {
    const base = document.title.replace(/^\(\d+\+?\) /, "");
    document.title = titleWithCount(base, unreadTotal);
    setBadge(unreadTotal);
    return () => { document.title = base; setBadge(0); };
  }, [unreadTotal]);
  /** Called from Manage rooms: makes the room and switches to it, or returns why it cannot. */
  const createRoomNamed = (raw: string): { id: string } | { error: string } => {
    const r = newRoomName(roomList.rooms, raw);
    if ("error" in r) return r;
    setRoomList({ rooms: [...roomList.rooms, r.name], current: r.name });
    return { id: r.name };
  };
  /**
   * Delete a room (owner) or leave it (member), on the server first, then on this device. A failure comes back to the
   * dialog that asked, and the room stays: removing it here first would let the next sync add it back, which is exactly
   * what made deletions look like they did nothing.
   */
  const deleteRoom = async (r: string, opts?: { skipConfirm?: boolean }): Promise<{ ok: boolean; error?: string }> => {
    if (roomListRef.current.rooms.length <= 1 || !roomListRef.current.rooms.includes(r)) {
      return { ok: false, error: "You need at least one other room before you can remove this one." };
    }
    const has = (lineStore.current[r] ?? []).some((l) => l.kind === "msg") || (tasksRef.current[r] ?? []).length > 0;
    // The sync map and `info` load after the first pass. Ask both, then the account, so a room that exists on the server
    // is deleted there before it is removed here.
    let sid: string | undefined = engineRef.current?.roomId(r) ?? infoRef.current[r]?.id;
    let role: "owner" | "admin" | "member" | undefined = infoRef.current[r]?.role;
    if (!sid) sid = await engineRef.current?.resolveRoomId(r);
    if (sid && !role) {
      try { role = (await rapi.rooms()).find((x) => x.id === sid)?.role; } catch { /* the delete below says why */ }
    }
    if (!sid) {
      try {
        const found = (await rapi.rooms()).find((x) => x.title === r);
        if (found) { sid = found.id; role = found.role; }
      } catch {
        // Offline: a room the account knows about (or one with messages that may be on it) must not be removed here, or
        // it will come back on the next sync.
        if (infoRef.current[r] || has) return { ok: false, error: "Couldn't reach the server, so the room was not deleted. Try again when you're online." };
      }
    }
    const owner = (role ?? "owner") === "owner";
    const ask = sid
      ? owner ? `Delete ${r} for everyone? Its history is removed from your account and from everyone you invited. This can't be undone.` : `Leave ${r}? It is removed from your account.`
      : `Remove ${r}? Its saved history on this device is deleted too.`;
    if (!opts?.skipConfirm && (has || sid) && !window.confirm(ask)) return { ok: false };
    if (sid) {
      try { if (owner) await rapi.deleteRoom(sid); else await rapi.removeMember(sid, subject); }
      catch (err) {
        // Already gone from the account (deleted on another device, or a stale id): remove this copy instead of
        // leaving a room that can never be deleted.
        if (!(err instanceof RoomsApiError && err.status === 404)) {
          const error = err instanceof Error ? err.message : "That didn't work.";
          note(error, r);
          return { ok: false, error };
        }
      }
      await engineRef.current?.forget(r, sid);
    }
    deletedRooms.current.add(r);
    window.setTimeout(() => deletedRooms.current.delete(r), 60_000);
    tempRef.current.delete(r);
    await history.clearRoom(r).catch(() => {});   // awaited: a reload must not bring the messages back
    // Local canvases belong to the room; the server's documents go with the room.
    const gone = canvasesRef.current.filter((c) => c.room === r);
    if (gone.length) {
      for (const c of gone) await history.deleteDoc("canvas", c.id).catch(() => {});
      const keep = canvasesRef.current.filter((c) => c.room !== r);
      canvasesRef.current = keep; setCanvases(keep);
    }
    const { [r]: _l, ...rest } = lineStore.current; // eslint-disable-line @typescript-eslint/no-unused-vars
    lineStore.current = rest;
    setTasksByRoom((p) => { const { [r]: _t, ...others } = p; return others; }); // eslint-disable-line @typescript-eslint/no-unused-vars
    setInfo((p) => { const { [r]: _i, ...others } = p; return others; }); // eslint-disable-line @typescript-eslint/no-unused-vars
    setRoomList((l) => withoutRoom(l, r));       // functional: a room added during the server call is kept
    return { ok: true };
  };

  useEffect(() => {
    if (!selectMode) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setSelectMode(false);
        setSelectedRooms([]);
        setLastSelectedRoom(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectMode]);

  const toggleSelectMode = () => {
    setSelectMode((prev) => {
      if (prev) {
        setSelectedRooms([]);
        setLastSelectedRoom(null);
      }
      return !prev;
    });
  };

  const toggleRoomSelection = (target: string, shiftKey: boolean) => {
    if (shiftKey && lastSelectedRoom && sortedRooms.includes(lastSelectedRoom)) {
      const a = sortedRooms.indexOf(lastSelectedRoom);
      const b = sortedRooms.indexOf(target);
      if (a !== -1 && b !== -1) {
        const [lo, hi] = a <= b ? [a, b] : [b, a];
        const slice = sortedRooms.slice(lo, hi + 1);
        setSelectedRooms((prev) => Array.from(new Set([...prev, ...slice])));
        setLastSelectedRoom(target);
        return;
      }
    }
    setSelectedRooms((prev) =>
      prev.includes(target) ? prev.filter((x) => x !== target) : [...prev, target]
    );
    setLastSelectedRoom(target);
  };

  const deleteSelectedRooms = async () => {
    if (bulkDeleting) return;
    const valid = selectedRooms.filter((r) => roomListRef.current.rooms.includes(r));
    if (valid.length === 0) return;
    const maxRemovable = Math.max(0, roomListRef.current.rooms.length - 1);
    if (maxRemovable === 0) {
      note("You need at least one room in your sidebar.", room);
      return;
    }
    const targets = valid.slice(0, maxRemovable);
    const keptNote = valid.length > targets.length ? " (1 room will be kept so your sidebar is never empty.)" : "";
    const label = targets.length === 1 ? `"${shownName(targets[0])}"` : `${targets.length} rooms`;
    if (!window.confirm(`Delete or leave ${label}? This can't be undone.${keptNote}`)) return;
    setBulkDeleting(true);
    try {
      for (const r of targets) {
        if (roomListRef.current.rooms.length <= 1) break;
        const res = await deleteRoom(r, { skipConfirm: true });
        if (res.ok) {
          roomListRef.current = withoutRoom(roomListRef.current, r);
        }
      }
    } finally {
      setBulkDeleting(false);
      setSelectedRooms([]);
      setLastSelectedRoom(null);
      setSelectMode(false);
    }
  };

  // ---- your data
  const importFile = useRef<HTMLInputElement>(null);
  // A copy in a folder on this computer: chosen once, then kept up to date a little after each change.
  const folderStore = useMemo(() => idbStore("kel-folder"), []);
  const [folder, setFolder] = useState<string | null>(null);
  useEffect(() => { void folderName(folderStore, subject).then(setFolder).catch(() => {}); }, [folderStore, subject]);
  const lastBackup = useRef(0);
  useEffect(() => {
    if (!folder) return;
    const t = window.setInterval(async () => {
      // A full export decrypts and re-encrypts the whole history. Every 30 s was a constant CPU and disk tax
      // (S09 3A.3); five minutes, and never while the tab is hidden, keeps the copy current without the churn.
      if (document.visibilityState === "hidden" || Date.now() - lastBackup.current < 240_000) return;
      lastBackup.current = Date.now();
      try { await writeBackup(folderStore, subject, await history.exportAll()); } catch { /* the next round tries again */ }
    }, 300_000);
    return () => window.clearInterval(t);
  }, [folder, folderStore, subject, history]);
  const chooseBackupFolder = async () => {
    const n = await chooseFolder(folderStore, subject);
    if (!n) return;
    setFolder(n);
    note((await writeBackup(folderStore, subject, await history.exportAll(), true)) ? `Keeping a copy of your chats in "${n}".` : "Couldn't write to that folder.");
  };
  const restoreFromFolder = async () => {
    const b = await readBackup(folderStore, subject);
    if (!b) { note("Couldn't find a backup in that folder."); return; }
    try { const r = await history.importAll(b); await hydrate(room); note(`Restored ${r.messages} message${r.messages === 1 ? "" : "s"} from the folder.`); } catch (err) { note(err instanceof Error ? err.message : "Couldn't restore from that folder."); }
  };
  const download = async () => {
    try {
      const blob = new Blob([JSON.stringify(await history.exportAll(), null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `kel-rooms-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    } catch { note("Couldn't read your saved history."); }
  };
  const encFile = useRef<HTMLInputElement>(null);
  const downloadEncrypted = async () => {
    const pass = window.prompt(`Choose a passphrase for this backup (at least ${MIN_PASSPHRASE} characters). Write it down: nobody, including kell, can recover it.`);
    if (!pass) return;
    if (pass !== window.prompt("Type the passphrase again.")) { note("The passphrases did not match, so no backup was made."); return; }
    try {
      const file = await encryptBackup(await history.exportAll(), pass);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(file)], { type: "application/json" }));
      a.download = `kell-backup-${new Date().toISOString().slice(0, 10)}.kellbackup`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      note("Saved an encrypted backup. Keep the file and the passphrase safe.");
    } catch (err) { note(err instanceof Error ? err.message : "Couldn't make the backup."); }
  };
  const restoreEncrypted = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    if (encFile.current) encFile.current.value = "";
    if (!f) return;
    const pass = window.prompt("The passphrase for this backup:");
    if (!pass) return;
    try {
      const bundle = await decryptBackup(JSON.parse(await f.text()), pass);
      const r = await history.importAll(bundle);
      await hydrate(room);
      note(`Restored ${r.messages} message${r.messages === 1 ? "" : "s"} from the encrypted backup.`);
    } catch (err) { note(err instanceof Error ? err.message : "Couldn't restore that backup."); }
  };
  const importHistory = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    if (importFile.current) importFile.current.value = "";
    if (!f) return;
    try {
      const r = await history.importAll(JSON.parse(await f.text()));
      await hydrate(room);
      note(`Imported ${r.messages} message${r.messages === 1 ? "" : "s"} and ${r.tasks} task${r.tasks === 1 ? "" : "s"}.`);
    } catch (err) { note(err instanceof Error ? err.message : "Couldn't import that file."); }
  };
  const wipe = async () => {
    if (!window.confirm("Clear this browser's copy of the chat history? The messages stay on your account and your other devices, and this browser will not download them again. Rooms stay.")) return;
    // Keep the sync cursors: the point of "Delete history" is that the cleared chats stay cleared here. Clearing them
    // made the next pass download the same history again, so the button looked like it did nothing.
    await history.clearAll({ keepCursors: true }).catch(() => {});
    lineStore.current = {};
    setTasksByRoom({});
    savedTasks.current.clear();
    bump((n) => n + 1);
  };

  // ---- agents
  const submitAgent = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError("");
    if (full) return setFormError(`A room can have ${MAX_AGENTS} added agents. Remove one first.`);
    const r = newAgentHandle(agents, addName.trim() || undefined);
    if ("error" in r) return setFormError(r.error);
    addAgent(r.handle, addAbout);
    note(`${nameOf(r.handle)} joined the room.`);
    setAdding(false); setAddName(""); setAddAbout("");
  };
  /** "Onboard Your Agent": registers a fresh agent name on the account and returns the text the person pastes into their agent. */
  const onboardAgent = async (target: OnboardTarget = "code"): Promise<OnboardResult> => {
    const name = onboardName(target === "code" ? "code" : target);
    const text = (n: string) => target === "code" ? onboardPrompt({ name: n, room, kind: "code" }) : connectorInstructions({ name: n, room, kind: target });
    const done = (n: string) => ({ text: text(n), ...(target === "code" ? {} : { openUrl: CONNECTOR_PAGES[target] }) });
    // The agent is the tool it is: one claude-code, one claude, one chatgpt per account. Already there: reuse it, nothing new to register.
    if (relayAgentsRef.current.some((x) => x.name === name)) return done(name);
    try {
      const a = await api.addAgent(name);
      setRelayAgents((p) => [...p.filter((x) => x.id !== a.id), a]);
      return done(a.name);
    } catch (err) {
      if (err instanceof RelayError && err.status === 409) return done(name);       // registered elsewhere already
      setFormError(""); note(err instanceof Error ? err.message : "That didn't work."); throw err;
    }
  };
  const removeRelayAgent = async (a: RelayAgent) => {
    try {
      const r = await api.removeAgent(a.id);
      setRelayAgents((p) => p.filter((x) => x.id !== a.id));
      note(`${nameOf(a.handle)} was removed${r.cancelled ? ` and ${r.cancelled} unfinished task${r.cancelled === 1 ? "" : "s"} cancelled` : ""}.`);
    } catch (err) { note(err instanceof Error ? err.message : "That didn't work."); }
  };

  /** A room that is not saved or synced: gone when this page closes. */
  const newTemporary = () => {
    const label = tempLabel(roomList.rooms);
    tempRef.current = new Set(tempRef.current).add(label);
    setRoomList((l) => ({ rooms: [...l.rooms, label], current: label }));
    setMenuOpen(false);
  };
  /**
   * How a room is titled on screen.
   *
   * `rooms.title` is a slug by CHECK constraint (`^#[a-z0-9][a-z0-9_.-]{0,78}$` -- no spaces), so a Way's room was
   * shown as `#create-a-research-report-in-neurips-format-2` with dashes standing in for every space. A Way's room
   * carries a human `display_name` from `room_runs.prepare`; that is what a person should read. Rooms without one
   * (an ordinary chat) keep the old behaviour exactly.
   */
  const humanizeSlug = (raw: string): string => {
    const cleaned = (raw || "").replace(/^#/, "").trim();
    // Only de-hyphenate slug-like titles (all lowercase / hyphenated with no spaces, e.g. "brief-a-document-you-attach")
    if (!cleaned || /\s/.test(cleaned) || !cleaned.includes("-")) return cleaned;
    const m = cleaned.match(/^(.*?)-(\d+)$/);
    const words = (m ? m[1] : cleaned).replace(/-+/g, " ").trim();
    if (!words) return cleaned;
    const titled = words[0].toUpperCase() + words.slice(1);
    return m ? `${titled} (${m[2]})` : titled;
  };
  const shownName = (r: string) =>
    tempRef.current.has(r) ? "Temporary chat" : humanizeSlug(info[r]?.display_name || roomName(r));

  /** Saves this room as a Markdown file: who said what and when. It is made on this device from what is already here. */
  const exportRoom = () => {
    const lines = (lineStore.current[room] ?? []).flatMap((l) => (l.kind === "msg" ? [l.m] : []));
    if (!lines.length) return note("There is nothing in this room to export yet.");
    const md = [`# ${shownName(room)}`, "", ...lines.flatMap((m) => [`**${nameOf(m.sender.handle)}** · ${new Date(m.timestamp).toLocaleString()}`, "", m.payload.text, ""])].join("\n");
    const url = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
    const a = document.createElement("a");
    a.href = url; a.download = `${shownName(room).toLowerCase().replace(/[^a-z0-9]+/g, "-")}.md`;
    document.body.appendChild(a); a.click(); a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
    note("Saved this room as a Markdown file.");
  };

  const submit = async (line: string, pictures?: ImageAttachment[], docs?: File[]) => {
    // A picture in a room on your account goes to the room like any other file, so everyone in it and every agent sees it (it used to stay on
    // the sender's device, and the others saw only "a picture attached on the sender's device"). Only a temporary room keeps it here.
    if (pictures?.length && !tempRef.current.has(room)) {
      docs = [...(docs ?? []), ...pictures.map(pictureFile)];
      pictures = undefined;
    }
    // Files go to the server first; the message carries only their names, sizes and ids. If one fails, nothing is sent.
    if (docs?.length && tempRef.current.has(room)) return note("Files can't be sent in a temporary room.");
    if (docs?.length) {
      const rid = engineRef.current?.roomId(room) ?? infoRef.current[room]?.id;
      if (!rid) return note("This room is still syncing. Give it a second, then send again.");
      const tokens: string[] = [];
      try {
        for (const f of docs) {
          setSendingFiles(`Sending ${f.name}`);
          const up = await filesClient.upload(rid, f, (p) => setSendingFiles(`Sending ${f.name} ${Math.round(p * 100)}%`));
          tokens.push(fileToken(up));
        }
      } catch (err) {
        setSendingFiles("");
        return note(`${err instanceof FileError || err instanceof Error ? err.message : "The file didn't send."} Nothing was sent.`);
      }
      setSendingFiles("");
      line = [line, ...tokens].filter(Boolean).join("\n");
    }
    const c = parseCommand(line);
    if (c) {
      if (c.cmd === "error") return note(c.message);
      if (c.cmd === "mode") {
        chooseProcMode(c.mode);
        return note(c.mode === "direct"
          ? "Procedure mode: Direct. Prompts go straight to the model; kell does not search for a procedure."
          : c.mode === "auto"
            ? "Procedure mode: Auto. When a procedure fits, the best one runs on its own."
            : "Procedure mode: Ask. When a procedure fits, the ways appear here and kell waits for your pick.");
      }
      if (c.cmd === "stop") {
        broker.setPaused(true);
        controllers.current.forEach((ctl) => ctl.abort());
        return note("/stop: paused. No agent in this tab will be woken until you resume.");
      }
      if (c.cmd === "export") return exportRoom();
      if (c.cmd === "temporary") return newTemporary();
      const r = newAgentHandle(agents, c.name);
      if ("error" in r) return note(r.error);
      addAgent(r.handle, c.about);
      return note(`${nameOf(r.handle)} joined the room.`);
    }
    // A reply: the message carries reply_to, and the agents asked get the quoted message with it.
    const reply = replyingTo && lines.some((l) => l.kind === "msg" && l.m.id === replyingTo.id) ? replyingTo : null;
    setReplyingTo(null);
    setEditing(null);
    const ask = reply ? withReplyContext(line, reply.sender.handle === HUMAN.handle ? null : nameOf(reply.sender.handle), reply.payload.text) : line;
    // Only kell continues on an untagged line. A tagged connector (username/agentname) or in-tab agent answers that one
    // message; the next untagged line goes back to the room's default assistant (2026-11-14).
    const lastLine = [...lines].reverse().find((l) => l.kind === "msg");
    const lastFrom = lastLine && lastLine.kind === "msg" && lastLine.m.sender.type !== "human" ? lastLine.m.sender.handle : "";
    const follow = lastFrom === "@kell" ? "kell" : null;
    // what can be called: your own agents by name (@claude), everyone's by owner/name (@alice/claude)
    const relayNames = relayAgents.flatMap((a) => (a.owner ? [relayKey(a), `${a.owner}/${a.name}`.toLowerCase()] : [relayKey(a)]));
    const route = routeMessage(line, { local: agents, relay: relayNames, people: peopleHandles, follow, remoteKells: peerKells });
    const toAgent = route.toRelay.length && !/@[a-z0-9]/i.test(line) ? `@${route.toRelay[0]} ${ask}` : ask;
    if (route.toRelay.length) {
      if (pictures?.length) note("Pictures can't go to connector agents yet, so only the text was sent to them.");
      try {
        const r = await api.send(toAgent, room, false, infoRef.current[room]?.id);
        setTasksByRoom((p) => ({ ...p, [room]: mergeTasks(p[room] ?? [], r.tasks) }));
      } catch (err) { note(err instanceof Error ? err.message : "That didn't send."); }
      const offline = route.toRelay.filter((n) => !relayAgents.find((a) => relayKey(a) === n || `${a.owner}/${a.name}`.toLowerCase() === n)?.online);
      if (offline.length) note(`${offline.join(", ")} ${offline.length === 1 ? "is" : "are"} offline; the message waits in the inbox for when it starts.`);
      if (!route.localMentions.length && !route.asksKell) return;
    } else if (route.unknown.length && !route.localMentions.length) {
      note(`No agent named ${route.unknown.join(", ")}. Add one with + Add agent.`);
      return;                                        // an unknown @name is never handed to @kell
    }
    const m: GroupMessage = {
      id: broker.newId(), roomId: room, sender: HUMAN,
      recipients: route.toRelay.length ? route.localMentions : route.defaultToKell ? ["@kell"] : recipientsFor(line),
      payload: { ...toMcpPayload(line), ...(pictures?.length ? { attachments: pictures } : {}) }, timestamp: Date.now(), depthCounter: 0,
      ...(reply ? { replyTo: reply.id } : {}),
    };
    await broker.send(m);
    if (route.asksKell) void askKell(room, ask);
    for (const h of route.localMentions) if (h !== "@kell") void askKell(room, ask, h);
    for (const h of route.remoteKells) void askKell(room, ask, h);      // "@anuj/kell": his kell, answering from his memory
  };

  /** Stops everything running in this room: kell's and the added agents' answers, and any connected agent's task still waiting or being worked. */
  const stopAll = () => {
    controllers.current.forEach((c) => c.abort());
    { const id = tempRef.current.has(roomRef.current) ? null : engineRef.current?.roomId(roomRef.current) ?? infoRef.current[roomRef.current]?.id; if (id) void roomsAgent.stopAgent(id); }   // the server keeps answering after the connection closes, so it is told
    for (const t of tasksRef.current[roomRef.current] ?? []) if (!isFinished(t)) void act(t.id, "cancel");
  };
  const working = agents.filter((h) => (activity[h] ?? "idle") !== "idle" || streaming[h] !== undefined);
  const relayWorkingHandles = tasks
    .filter((t) => t.status === "queued" || t.status === "claimed")
    .map((t) => relayAgents.find((a) => a.id === t.agent_id)?.handle ?? "@agent");
  const mentionable = [...new Set([...agents, "@kell", ...relayAgents.map((a) => a.handle), ...peopleHandles, ...peerKells])];
  const filesCtx = useMemo(() => ({
    fetchBlob: async (fileId: string) => {
      const rid = engineRef.current?.roomId(roomRef.current) ?? infoRef.current[roomRef.current]?.id;
      if (!rid) throw new FileError("This room is still syncing. Try again in a moment.");
      return filesClient.download(rid, fileId);
    },
  }), [filesClient]);
  const full = agents.length >= MAX_AGENTS;
  const count = 1 + agents.length + relayAgents.length;   // kell itself, its instances, and connected agents: all agents

  // Persist per-user pinned and archived rooms in localStorage for instant sidebar organization.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const key = subject || "anon";
    try {
      const p = JSON.parse(window.localStorage.getItem(`kell:pinned-rooms:${key}`) || "[]");
      const a = JSON.parse(window.localStorage.getItem(`kell:archived-rooms:${key}`) || "[]");
      setPinnedRooms(Array.isArray(p) ? p.filter((x): x is string => typeof x === "string") : []);
      setArchivedRooms(Array.isArray(a) ? a.filter((x): x is string => typeof x === "string") : []);
    } catch {
      setPinnedRooms([]);
      setArchivedRooms([]);
    }
  }, [subject]);

  const updatePinnedRooms = useCallback((fn: (prev: string[]) => string[]) => {
    setPinnedRooms((prev) => {
      const next = fn(prev);
      try { window.localStorage.setItem(`kell:pinned-rooms:${subject || "anon"}`, JSON.stringify(next)); } catch { /* ignore */ }
      return next;
    });
  }, [subject]);

  const updateArchivedRooms = useCallback((fn: (prev: string[]) => string[]) => {
    setArchivedRooms((prev) => {
      const next = fn(prev);
      try { window.localStorage.setItem(`kell:archived-rooms:${subject || "anon"}`, JSON.stringify(next)); } catch { /* ignore */ }
      return next;
    });
  }, [subject]);

  // Dismiss room row menu on outside click, scroll, or Escape.
  useEffect(() => {
    if (!roomMenu) return;
    const onDown = (e: MouseEvent) => {
      if (roomMenuRef.current && !roomMenuRef.current.contains(e.target as Node)) setRoomMenu(null);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setRoomMenu(null); };
    const onScroll = () => setRoomMenu(null);
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [roomMenu]);

  const stopRoomRun = useCallback(async (target: string) => {
    const sid = infoRef.current[target]?.id || engineRef.current?.roomId(target);
    if (!sid) return;
    try {
      const tok = await getAccessToken();
      if (!tok) return;
      const origin = (process.env.NEXT_PUBLIC_MCP_ORIGIN || "https://mcp.kell.org.in").replace(/\/+$/, "");
      await fetch(`${origin}/v1/rooms/${encodeURIComponent(sid)}/run/cancel`, {
        method: "POST",
        headers: { authorization: `Bearer ${tok}` },
      });
      setRoomRunState((prev) => {
        if (!(target in prev)) return prev;
        const next = { ...prev };
        delete next[target];
        return next;
      });
    } catch { /* best-effort */ }
  }, []);

  const commitInlineRename = useCallback(async (target: string, raw: string) => {
    const trimmed = raw.trim();
    setRenamingRoom(null);
    if (!trimmed) return;
    const sid = infoRef.current[target]?.id || engineRef.current?.roomId(target);
    setInfo((prev) => (prev[target] ? { ...prev, [target]: { ...prev[target], display_name: trimmed } } : prev));
    if (sid) {
      try { await rapi.setRoomName(sid, trimmed); } catch { /* local display_name already updated */ }
    }
  }, [rapi]);

  const copyRoomLink = useCallback((target: string) => {
    const sid = infoRef.current[target]?.id || engineRef.current?.roomId(target) || target;
    const url = typeof window !== "undefined" ? `${window.location.origin}/chat?room=${encodeURIComponent(sid)}` : "";
    if (url && navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(url);
      setCopiedRoom(target);
      window.setTimeout(() => setCopiedRoom((cur) => (cur === target ? null : cur)), 1800);
    }
  }, []);

  const needsYouCount = useMemo(
    () => roomList.rooms.filter((r) => !archivedRooms.includes(r) && (roomRunState[r] === "running" || roomRunState[r] === "waiting_human")).length,
    [roomList.rooms, archivedRooms, roomRunState],
  );

  const sortedRooms = useMemo(() => {
    const pinnedSet = new Set(pinnedRooms);
    const archivedSet = new Set(archivedRooms);
    const filtered = roomList.rooms.filter((r) => {
      const isArch = archivedSet.has(r);
      if (roomFilter === "archived") return isArch;
      if (isArch) return false;
      if (roomFilter === "runs") return info[r]?.kind === "execution";
      if (roomFilter === "needs") return roomRunState[r] === "running" || roomRunState[r] === "waiting_human";
      return true;
    });
    return filtered.sort((a, b) => {
      const ta = tempRef.current.has(a) ? 1 : 0;
      const tb = tempRef.current.has(b) ? 1 : 0;
      if (ta !== tb) return tb - ta;
      const pa = pinnedSet.has(a) ? 1 : 0;
      const pb = pinnedSet.has(b) ? 1 : 0;
      if (pa !== pb) return pb - pa;
      const ba = roomBump[a] || 0;
      const bb = roomBump[b] || 0;
      if (ba !== bb) return bb - ba;
      // Server room IDs are UUIDv7 (time-ordered), so descending ID puts most recent runs first.
      const ida = info[a]?.id || "";
      const idb = info[b]?.id || "";
      if (ida && idb && ida !== idb) return idb.localeCompare(ida);
      if (idb && !ida) return 1;
      if (ida && !idb) return -1;
      return 0;
    });
  }, [roomList.rooms, pinnedRooms, archivedRooms, roomFilter, roomRunState, roomBump, info]);
  // FLIP animation when rooms reorder (docs/ios_animation.md §6: GPU-only transform on Apple ease).
  useLayoutEffect(() => {
    const ul = roomsUlRef.current;
    if (!ul) return;
    const reduced = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const prevTops = roomTopsRef.current;
    const nextTops = new Map<string, number>();
    const items = Array.from(ul.querySelectorAll<HTMLLIElement>("li[data-room]"));
    for (const li of items) {
      const key = li.dataset.room || "";
      const top = li.getBoundingClientRect().top;
      nextTops.set(key, top);
      if (!reduced && prevTops.has(key)) {
        const dy = prevTops.get(key)! - top;
        if (Math.abs(dy) > 1) {
          li.style.transition = "none";
          li.style.transform = `translateY(${dy}px)`;
          requestAnimationFrame(() => {
            li.style.transition = "transform 380ms var(--dg-apple, cubic-bezier(.32, .72, 0, 1))";
            li.style.transform = "";
          });
        }
      }
    }
    roomTopsRef.current = nextTops;
  }, [sortedRooms]);

  return (
    <FilesContext.Provider value={filesCtx}>
    <CanvasContext.Provider value={canvasCtx}>
    <div className="dg-shell" data-lenis-prevent data-paused={paused} data-panel={panelHidden ? "closed" : "open"} data-menu={menuOpen ? "open" : "closed"} data-compact={chatPrefs.compact} data-times={chatPrefs.showTimes} style={{ fontSize: TEXT_PX[chatPrefs.textSize] }}>
      <div className="dg-scrim" onClick={() => setMenuOpen(false)} aria-hidden="true" />
      <aside id="dg-side" className="dg-side" data-lenis-prevent aria-label="Your rooms and agents">
        <button type="button" className="dg-close" onClick={closeSidebar} aria-label="Close the room list" title="Close the room list"><PanelCloseIcon /></button>
        {brand && <div className="dg-brand">{brand}</div>}
        {back && <div className="dg-backrow">{back}</div>}

        {/* Only this part scrolls: the logo and "Back to home" above it, and your profile below it, stay where they are. */}
        <div className="dg-side-scroll" ref={sideScrollRef}>
        <button type="button" className="dg-side-search" onClick={() => { setSearchOpen(true); setMenuOpen(false); }}>
          <span>Search</span><kbd>Ctrl K</kbd>
        </button>
        <div className="dg-rooms-head">
          <h2>Rooms</h2>
          {sortedRooms.length > 1 && (
            <button
              type="button"
              className="dg-rooms-select-btn"
              onClick={toggleSelectMode}
              aria-pressed={selectMode}
            >
              {selectMode ? "Done" : "Select"}
            </button>
          )}
        </div>
        <div className="dg-rooms-filters" role="tablist" aria-label="Filter rooms">
          {([
            ["all", "All"],
            ["runs", "Runs"],
            ["needs", needsYouCount > 0 ? `Active (${needsYouCount})` : "Active"],
            ...(archivedRooms.length > 0 ? ([["archived", `Archived (${archivedRooms.length})`]] as const) : []),
          ] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={roomFilter === key}
              className="dg-rooms-filter"
              data-on={roomFilter === key ? "on" : undefined}
              onClick={() => {
                setRoomFilter(key);
                setSelectedRooms([]);
                setLastSelectedRoom(null);
              }}
            >
              {label}
            </button>
          ))}
        </div>
        {selectMode && (() => {
          const anyRunningSelected = selectedRooms.some((r) => roomRunState[r] === "running" || roomRunState[r] === "waiting_human");
          const isArchivedView = roomFilter === "archived";
          const allSelectedPinned = selectedRooms.length > 0 && selectedRooms.every((r) => pinnedRooms.includes(r));
          return (
          <div className="dg-bulk-bar" role="region" aria-label="Selected rooms actions">
            <div className="dg-bulk-top">
              <span className="dg-bulk-count">
                {selectedRooms.length === 0 ? "Select rooms" : `${selectedRooms.length} selected`}
              </span>
              <button
                type="button"
                className="dg-bulk-btn"
                disabled={bulkDeleting}
                onClick={() => {
                  const selectable = sortedRooms.slice(0, Math.max(0, sortedRooms.length - (roomFilter === "archived" ? 0 : 1)));
                  if (selectedRooms.length >= selectable.length && selectable.length > 0) {
                    setSelectedRooms([]);
                  } else {
                    setSelectedRooms(selectable);
                  }
                }}
              >
                {selectedRooms.length >= Math.max(1, sortedRooms.length - (roomFilter === "archived" ? 0 : 1)) ? "Clear" : "Select all"}
              </button>
            </div>
            <div className="dg-bulk-acts">
              <button
                type="button"
                className="dg-bulk-btn"
                disabled={selectedRooms.length === 0 || bulkDeleting}
                onClick={() => {
                  updatePinnedRooms((prev) => {
                    const set = new Set(prev);
                    for (const r of selectedRooms) {
                      if (allSelectedPinned) set.delete(r);
                      else set.add(r);
                    }
                    return Array.from(set);
                  });
                  setSelectedRooms([]);
                  setLastSelectedRoom(null);
                  setSelectMode(false);
                }}
              >
                {allSelectedPinned ? "Unpin" : "Pin"}
              </button>
              <button
                type="button"
                className="dg-bulk-btn"
                disabled={selectedRooms.length === 0 || bulkDeleting}
                onClick={() => {
                  updateArchivedRooms((prev) => {
                    const set = new Set(prev);
                    for (const r of selectedRooms) {
                      if (isArchivedView) set.delete(r);
                      else set.add(r);
                    }
                    return Array.from(set);
                  });
                  setSelectedRooms([]);
                  setLastSelectedRoom(null);
                  setSelectMode(false);
                }}
              >
                {isArchivedView ? "Unarchive" : "Archive"}
              </button>
              {anyRunningSelected && (
                <button
                  type="button"
                  className="dg-bulk-btn"
                  disabled={bulkDeleting}
                  onClick={() => {
                    for (const r of selectedRooms) {
                      if (roomRunState[r] === "running" || roomRunState[r] === "waiting_human") {
                        void stopRoomRun(r);
                      }
                    }
                    setSelectedRooms([]);
                    setSelectMode(false);
                  }}
                >
                  Stop
                </button>
              )}
              <button
                type="button"
                className="dg-bulk-btn dg-bulk-danger"
                disabled={selectedRooms.length === 0 || bulkDeleting}
                onClick={() => void deleteSelectedRooms()}
              >
                {bulkDeleting ? "Removing…" : `Delete${selectedRooms.length ? ` (${selectedRooms.length})` : ""}`}
              </button>
            </div>
          </div>
          );
        })()}
        {sortedRooms.length === 0 && (
          <p className="dg-rooms-empty">
            {roomFilter === "archived"
              ? "No archived rooms."
              : roomFilter === "needs"
              ? "No active or waiting runs."
              : roomFilter === "runs"
              ? "No Way runs yet."
              : "No rooms yet."}
          </p>
        )}
        <ul className="dg-rooms" ref={roomsUlRef} data-selecting={selectMode ? "true" : undefined}>
          {sortedRooms.map((r) => {
            const label = tempRef.current.has(r) ? "Temporary" : shownName(r);
            const active = r === room;
            const isSelected = selectMode && selectedRooms.includes(r);
            const isPinned = pinnedRooms.includes(r);
            const isFresh = Boolean(freshRooms[r] && Date.now() - freshRooms[r] < 2000);
            const isRenaming = renamingRoom?.room === r;
            const measureTitle = (btn: HTMLElement | null) => {
              const wrap = btn?.querySelector<HTMLElement>(".dg-room-label");
              const txt = btn?.querySelector<HTMLElement>(".dg-room-text");
              if (!wrap || !txt) return;
              const overflow = Math.ceil(txt.scrollWidth - wrap.clientWidth);
              if (overflow > 2) {
                txt.style.setProperty("--marquee-x", `-${overflow}px`);
                txt.style.setProperty("--marquee-d", `${Math.max(3.2, Math.min(14, overflow / 28)).toFixed(2)}s`);
                txt.dataset.overflow = "on";
              } else {
                txt.style.removeProperty("--marquee-x");
                txt.style.removeProperty("--marquee-d");
                delete txt.dataset.overflow;
              }
            };
            return (
            <li key={r} data-room={r} data-menu-open={roomMenu?.room === r ? "true" : undefined} className={isFresh ? "is-fresh" : undefined}>
              {isRenaming ? (
                <form
                  className="dg-room-rename"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void commitInlineRename(r, renamingRoom.value);
                  }}
                >
                  <input
                    autoFocus
                    aria-label={`Rename ${label}`}
                    maxLength={80}
                    value={renamingRoom.value}
                    onFocus={(e) => e.currentTarget.select()}
                    onChange={(e) => setRenamingRoom({ room: r, value: e.target.value })}
                    onBlur={() => void commitInlineRename(r, renamingRoom.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") { e.preventDefault(); setRenamingRoom(null); }
                    }}
                  />
                </form>
              ) : (
              <div className="dg-room-row">
              <button
                type="button"
                className="dg-room"
                aria-current={!selectMode && active ? "page" : undefined}
                aria-pressed={selectMode ? isSelected : undefined}
                data-selected={isSelected ? "true" : undefined}
                ref={active ? measureTitle : undefined}
                onMouseEnter={(e) => {
                  measureTitle(e.currentTarget);
                  if (!selectMode && !active && info[r]?.kind === "execution") {
                    const rid = info[r]?.id || engineRef.current?.roomId(r);
                    if (rid) prefetchWayRoom(rid, info[r]?.way_id || undefined);
                  }
                }}
                onFocus={() => {
                  if (!selectMode && !active && info[r]?.kind === "execution") {
                    const rid = info[r]?.id || engineRef.current?.roomId(r);
                    if (rid) prefetchWayRoom(rid, info[r]?.way_id || undefined);
                  }
                }}
                onClick={(e) => {
                  if (selectMode) {
                    toggleRoomSelection(r, e.shiftKey);
                  } else {
                    chooseRoom(r);
                  }
                }}
                title={selectMode ? `${isSelected ? "Deselect" : "Select"} ${label} (Shift+click for range)` : label}
              >
                {selectMode && (
                  <span className="dg-room-check" data-checked={isSelected ? "true" : undefined} aria-hidden="true">
                    {isSelected && (
                      <svg width="10" height="10" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                        <path d="M2.2 6.3 4.8 8.9 9.8 3.3" />
                      </svg>
                    )}
                  </span>
                )}
                {isPinned && !selectMode && (
                  <span className="dg-room-pin" title="Pinned" aria-label="Pinned">
                    <svg width="11" height="11" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                      <path d="M9.8 2.2a.75.75 0 0 1 1.06 0l2.94 2.94a.75.75 0 0 1-.27 1.24l-2.36.79-2.2 2.2.35 2.48a.75.75 0 0 1-1.27.64L6.1 10.54 3.28 13.36a.75.75 0 1 1-1.06-1.06l2.82-2.82-1.95-1.95a.75.75 0 0 1 .64-1.27l2.48.35 2.2-2.2.79-2.36a.75.75 0 0 1 .6-.48Z" />
                    </svg>
                  </span>
                )}
                <span className="dg-room-label">
                  <span className="dg-room-text">{label}</span>
                </span>
                {/* A room that runs a Way is an execution room: it opens on the step-by-step page, not the chat. Marked
                    in the list so the two kinds are told apart before opening one (owner, 2026-11-26). */}
                {roomRunState[r] === "running" ? (
                  <span className="dg-room-live" data-state="running" role="status" aria-label="Running" title="Run in progress">
                    <i aria-hidden="true" />
                  </span>
                ) : roomRunState[r] === "waiting_human" ? (
                  <span className="dg-room-live" data-state="waiting" title="Waiting for your input">
                    <i aria-hidden="true" />Needs you
                  </span>
                ) : info[r]?.kind === "execution" ? (
                  <span className="dg-room-kind" title="Runs a Way: steps, not a chat">steps</span>
                ) : null}
                {tempRef.current.has(r) && <span className="dg-badge">not saved</span>}
                {!selectMode && r !== room && (info[r]?.unread ?? 0) > 0 && <span className="dg-unread" aria-label={`${info[r]!.unread} unread`}>{info[r]!.unread > 99 ? "99+" : info[r]!.unread}</span>}
              </button>
              {!selectMode && !tempRef.current.has(r) && (
                <button
                  type="button"
                  className="dg-room-more"
                  aria-label={`More actions for ${label}`}
                  aria-haspopup="menu"
                  aria-expanded={roomMenu?.room === r}
                  onClick={(e) => {
                    e.stopPropagation();
                    if (roomMenu?.room === r) { setRoomMenu(null); return; }
                    const rect = e.currentTarget.getBoundingClientRect();
                    const top = Math.min(window.innerHeight - 280, Math.max(12, rect.bottom + 4));
                    const left = Math.min(window.innerWidth - 216, Math.max(12, rect.right - 196));
                    setRoomMenu({ room: r, top, left });
                  }}
                >
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                    <circle cx="3.2" cy="8" r="1.35" />
                    <circle cx="8" cy="8" r="1.35" />
                    <circle cx="12.8" cy="8" r="1.35" />
                  </svg>
                </button>
              )}
              </div>
              )}
            </li>
            );
          })}
        </ul>
        {roomMenu && typeof document !== "undefined" && createPortal((() => {
          const target = roomMenu.room;
          const meta = info[target];
          const isExec = meta?.kind === "execution";
          const wayId = meta?.way_id || undefined;
          const isPinned = pinnedRooms.includes(target);
          const isArchived = archivedRooms.includes(target);
          const isActiveRun = roomRunState[target] === "running" || roomRunState[target] === "waiting_human";
          const canDelete = roomList.rooms.length > 1;
          return (
            <div
              ref={roomMenuRef}
              className="dg-room-pop"
              role="menu"
              aria-label={`Actions for ${shownName(target)}`}
              style={{ top: roomMenu.top, left: roomMenu.left }}
            >
              <button type="button" role="menuitem" onClick={() => {
                updatePinnedRooms((prev) => prev.includes(target) ? prev.filter((x) => x !== target) : [target, ...prev]);
                setRoomMenu(null);
              }}>
                <span>{isPinned ? "Unpin" : "Pin to top"}</span>
              </button>
              <button type="button" role="menuitem" onClick={() => {
                setRenamingRoom({ room: target, value: shownName(target) });
                setRoomMenu(null);
              }}>
                <span>Rename</span>
              </button>
              {isExec && wayId && (
                <button type="button" role="menuitem" onClick={() => {
                  setRoomMenu(null);
                  window.location.href = `/chat?way=${encodeURIComponent(wayId)}`;
                }}>
                  <span>Run again</span>
                </button>
              )}
              {isActiveRun && (
                <button type="button" role="menuitem" onClick={() => {
                  void stopRoomRun(target);
                  setRoomMenu(null);
                }}>
                  <span>Stop run</span>
                </button>
              )}
              {isExec && wayId && (
                <button type="button" role="menuitem" onClick={() => {
                  setRoomMenu(null);
                  window.open(`/way/${encodeURIComponent(wayId)}`, "_blank", "noopener,noreferrer");
                }}>
                  <span>Open Way page ↗</span>
                </button>
              )}
              <button type="button" role="menuitem" onClick={() => {
                copyRoomLink(target);
                setRoomMenu(null);
              }}>
                <span>{copiedRoom === target ? "Copied link" : "Copy link"}</span>
              </button>
              <button type="button" role="menuitem" onClick={() => {
                updateArchivedRooms((prev) => prev.includes(target) ? prev.filter((x) => x !== target) : [...prev, target]);
                setRoomMenu(null);
              }}>
                <span>{isArchived ? "Unarchive" : "Archive"}</span>
              </button>
              <div className="dg-room-pop-sep" role="separator" />
              <button
                type="button"
                role="menuitem"
                className="is-danger"
                disabled={!canDelete}
                onClick={() => {
                  setRoomMenu(null);
                  void deleteRoom(target);
                }}
              >
                <span>Delete</span>
              </button>
            </div>
          );
        })(), document.body)}
        {newRoom !== null && (
          <form className="dg-newroom-inline" onSubmit={(e) => {
            e.preventDefault();
            const made = createRoomNamed(newRoom);
            if ("error" in made) { setNewRoomError(made.error); return; }
            setNewRoom(null); setNewRoomError(""); setMenuOpen(false);
          }}>
            <input autoFocus aria-label="New room name" maxLength={30} value={newRoom} onFocus={(e) => e.currentTarget.select()}
              onChange={(e) => { setNewRoom(e.target.value); setNewRoomError(""); }}
              onKeyDown={(e) => { if (e.key === "Escape") { e.preventDefault(); setNewRoom(null); setNewRoomError(""); } }} />
            <button type="submit" className="btn-line dg-mini">Create</button>
            {newRoomError && <small role="alert">{newRoomError}</small>}
          </form>
        )}
        <div className="dg-roomacts">
          <button type="button" className="btn-line dg-add" onClick={() => setNewRoom(freeRoomName(roomList.rooms))}>+ New room</button>
          <button type="button" className="btn-line dg-add" onClick={() => setManageOpen(true)}>Manage rooms</button>
        </div>

        <h2>Agents</h2>
        <ul className="dg-members">
          <li className="dg-agentrow">
            <span className="dg-dot" data-a={kellBusy[room] ? "processing" : "online"} aria-hidden="true" />
            <KellMark size={16} /><span className="dg-handle">Kell</span>
            {kellBusy[room] && <span className="dg-state" data-a="processing">working</span>}
          </li>
          {agents.map((h) => {
            const a = streaming[h] !== undefined ? "processing" : "online";
            return (
              <li key={h} className="dg-agentrow">
                <span className="dg-dot" data-a={a} aria-hidden="true" />
                <KellMark size={16} /><span className="dg-handle">{nameOf(h)}</span>
                <button type="button" className="dg-remove" onClick={() => removeAgent(h)} aria-label={`Remove ${nameOf(h)} from the room`} title={`Remove ${nameOf(h)}`}><RemoveIcon /></button>
                {a === "processing" && <span className="dg-state" data-a={a}>working</span>}
              </li>
            );
          })}
          {relayAgents.map((a) => {
            const on = a.connected ?? a.online;
            const full = a.owner ? `${a.owner}/${a.name}` : a.name;
            return (
              <li key={a.id} className="dg-agentrow" data-a={on ? "online" : "idle"}>
                <span className="dg-dot" data-a={on ? "online" : "idle"} aria-hidden="true" />
                <span className="dg-handle" title={`Call it with @${a.mine === false ? full : a.name}`}>{full}</span>
                {a.mine !== false && <button type="button" className="dg-remove" onClick={() => void removeRelayAgent(a)} aria-label={`Remove ${full}`} title={`Remove ${full}`}><RemoveIcon /></button>}
                <span className="dg-state" data-a={on ? "online" : "idle"} title={on ? "It checked in during the last minute." : "Not connected. Ask it to check its kell inbox (delegate_inbox) and keep checking."}>{on ? "connected" : "not connected"}</span>
              </li>
            );
          })}
        </ul>
        {relayError && <p className="dg-err" role="status">{relayError}</p>}

        {synced && (
          <>
            <h2>People in {shownName(room)}</h2>
            <ul className="dg-members">
              {members.filter((m) => m.kind === "person").map((m) => (
                <li key={m.sub ?? m.agent_id}>
                  <PersonAvatar sub={m.sub ?? undefined} mine={m.me} selfSub={subject} initials={initials(`@${m.name ?? "member"}`)} className="dg-avatar dg-avatar-sm" />
                  <span className="dg-handle">{m.me ? "You" : cap(m.name ?? fallbackName(m.sub))}</span>
                  <span className="dg-badge" data-kind="tab">{m.role}</span>
                </li>
              ))}
            </ul>
          </>
        )}

        {/* Manage people and + Add agent: one pair, the same size and placement as New room and Manage rooms (2026-11-18). */}
        <div className="dg-roomacts">
          {synced && <button type="button" className="btn-line dg-add" onClick={() => setManageOpen(true)}>Manage people</button>}
          <button type="button" className="btn-line dg-add" onClick={() => { setAdding(true); setFormError(""); }}>+ Add agent</button>
        </div>
        </div>
        {adding && (
          <AddAgentDialog
            open={adding} onClose={() => { setAdding(false); setFormError(""); }} full={full}
            name={addName} onName={setAddName} about={addAbout} onAbout={setAddAbout} error={formError} onSubmit={(e) => void submitAgent(e)}
            onOnboard={onboardAgent}
          />
        )}
        <ProfileWidget
          subject={subject}
          status={sync.status === "syncing" ? "Syncing" : sync.status === "offline" ? "Offline" : sync.status === "error" ? "Not syncing" : sync.live ? "Live" : "Synced"}
          agents={count}
          onSettings={(section) => setSettings({ open: true, section })}
          onSignOut={() => void signOut().then(() => { window.location.assign("/"); })}
        />
      </aside>

      {runFile && (
        <RunFilePanel
          file={runFile}
          files={runFiles}
          onSelectFile={setRunFile}
          onClose={() => setRunFile(null)}
          onRefineSelection={(quote, name) => {
            // S11 3.5: the quote lands in the composer, addressed to the file it came from, and the Canvas gets out of the way.
            const cited = quote.split("\n").map((l) => `> ${l}`).join("\n");
            setDraft((d) => ({ text: `${cited}\n\nIn ${name}, change: `, n: d.n + 1 }));
            setRunFile(null);
          }}
        />
      )}
      {canvasOpen && (info[room]?.id && !tempRef.current.has(room)
        ? <DocPanel open={canvasOpen} onClose={() => setCanvasOpen(false)} api={dapi} roomId={info[room]!.id} socket={{ token: getAccessToken }} wantedTitle={docTitle} onContext={(c) => { canvasContextRef.current = c; }} onDocs={setDocList} onSeen={markSeen} onAsk={(t, sel) => { selectionRef.current = sel ?? ""; setDraft((d) => ({ text: t, n: d.n + 1 })); }} onQuick={(t) => void submit(t)} />
        : <CanvasPanel open={canvasOpen} onClose={() => setCanvasOpen(false)} canvases={canvases} room={room} selectedId={canvasId} onChange={storeCanvas} onSeen={(id, n) => markSeen(id, n)} />)}
      {submitOpen && <SubmitPanel open={submitOpen} onClose={() => setSubmitOpen(false)} api={sapi} />}
      {desktopOpen && <DesktopPanel open={desktopOpen} onClose={() => setDesktopOpen(false)} api={kapi} onPending={setDesktopPending} />}
      {wayDetail && createPortal(
        // The Way's record on the right, like the canvas: metadata, every step, and the step wording editable before
        // the run. Transform for the sheet, opacity for the scrim (docs/ios_animation.md), reduced motion off.
        <div className="dg-proc-layer">
          <div className="dg-proc-scrim" onClick={() => setWayDetail(null)} aria-hidden="true" />
          <aside className="dg-proc-panel" role="dialog" aria-modal="true" aria-label={`${wayDetail.way.name} details`}>
            <header className="dg-proc-head">
              <div className="dg-proc-heading">
                {wayDetail.way.icon && <img className="dg-proc-icon" src={wayDetail.way.icon} alt="" />}
                <div>
                  <h2>{wayDetail.way.name}</h2>
                  <p>{wayDetail.way.goal?.name || "Procedure"}</p>
                </div>
              </div>
              <button type="button" className="dg-proc-x" aria-label="Close" title="Close" onClick={() => setWayDetail(null)}>×</button>
            </header>
            <div className="dg-proc-body">
              <dl className="dg-proc-dl">
                <dt>Way</dt><dd>{wayDetail.way.id}</dd>
                {wayDetail.way.goal?.name && <><dt>Goal</dt><dd>{wayDetail.way.goal.name}{wayDetail.way.goal.id ? ` · ${wayDetail.way.goal.id}` : ""}</dd></>}
                <dt>Approval</dt><dd>{wayDetail.way.approval.replace(/_/g, " ")}</dd>
                {wayDetail.way.review && <><dt>Review</dt><dd>{wayDetail.way.review.replace(/_/g, " ")}</dd></>}
                {wayDetail.way.tool && <><dt>Tool</dt><dd>{wayDetail.way.tool}</dd></>}
                <dt>Steps</dt><dd>{wayDetail.way.steps.length}</dd>
              </dl>
              {wayDetail.way.why && <p className="dg-proc-why">{wayDetail.way.why}</p>}
              <h3>Steps <span>{waySteps(wayDetail.way, wayDetail.key).length}</span></h3>
              <ol className="dg-proc-steps">
                {waySteps(wayDetail.way, wayDetail.key).map((s, i) => (
                  <li key={`${s.order}-${i}`}>
                    <span className="n">{s.order || i + 1}</span>
                    <span className="fields">
                      <input value={s.title} aria-label={`Step ${i + 1} title`}
                        onChange={(e) => editWayStep(wayDetail.way, wayDetail.key, i, { title: e.target.value })} />
                      <input value={s.note || ""} placeholder="A note for this step" aria-label={`Step ${i + 1} note`}
                        onChange={(e) => editWayStep(wayDetail.way, wayDetail.key, i, { note: e.target.value })} />
                      {s.kind && <span className="k">{s.kind}</span>}
                    </span>
                  </li>
                ))}
              </ol>
              {wayDrafts[wayDetail.key] && (
                <button type="button" className="dg-proc-reset"
                  onClick={() => setWayDrafts((d) => { const n = { ...d }; delete n[wayDetail.key]; return n })}>
                  Reset the steps
                </button>
              )}
            </div>
            <footer className="dg-proc-foot">
              <button type="button" className="dg-proc-use"
                disabled={Boolean(wayDetail.line.state?.picked) || Boolean(wayDetail.line.state?.running)}
                onClick={() => {
                  const d = wayDetail
                  setWayDetail(null)
                  void pickWay(roomRef.current, d.line, d.way, wayDrafts[d.key])
                }}>
                Use this Way<span className="sq" aria-hidden="true">→</span>
              </button>
            </footer>
          </aside>
        </div>,
        document.body,
      )}
      {searchOpen && <SearchPalette open={searchOpen} onClose={() => setSearchOpen(false)} rooms={sortedRooms} currentRoom={room} nameOfRoom={shownName} load={loadForSearch} onPick={pickSearch} />}
      {manageOpen && (
        <ManageRooms
          open={manageOpen} onClose={() => setManageOpen(false)} rooms={roomList.rooms} initial={room}
          roles={Object.fromEntries(Object.entries(info).map(([k, v]) => [k, v.role]))} rapi={rapi}
          roomId={(label) => engineRef.current?.roomId(label) ?? info[label]?.id} onDissolve={(label) => deleteRoom(label)} onCreate={createRoomNamed}
        />
      )}
      <section className="dg-main" aria-label={`Room ${shownName(room)}`}>
        <header className="dg-head">          <HamburgerMenu hideSettings onTemporary={newTemporary} onSubmitWay={() => setSubmitOpen(true)} panelOpen={isWide() ? !panelHidden : menuOpen} onTogglePanel={toggleSidebar} paused={paused} onSettings={(section) => setSettings({ open: true, section })} onPause={() => broker.setPaused(!paused)}
            alerts={{ notes, prefs, room, onPrefs: setPrefs, onOpen: (r) => openRoomRef.current(r),
              onRead: (id) => setNotes((p) => p.filter((n) => n.id !== id)),
              onClear: () => { closeAllOs(); setNotes([]); } }}
            onSignOut={() => void signOut().then(() => { window.location.assign("/"); })} />
          <button type="button" className="dg-menu" onClick={openSidebar} aria-expanded={menuOpen} aria-controls="dg-side" aria-label="Open sidebar" title="Open sidebar">
            <PanelToggleIcon size={18} />
          </button>
          {/* The run's own name, editable in place (§3.8 #4). `rooms.title` (the `#slug`) is untouched; this is
              `rooms.display_name`, and any member may set it. A temporary room has no server row to name, so it
              keeps the plain heading. */}
          {tempRef.current.has(room) ? (
            <h1>{shownName(room)}</h1>
          ) : (
            <RunName
              name={info[room]?.display_name ?? null}
              fallback={roomName(room)}
              onSave={(next) => saveRunName(next)}
            />
          )}
          {roomIsWay && <span className="dg-head-kind" title="This room runs a Way">Steps</span>}
          <button
            type="button"
            className="dg-canvas-btn"
            aria-pressed={roomIsWay && (Boolean(runFile) || runFiles.length > 0) ? Boolean(runFile) : canvasOpen}
            aria-label={(runFile || canvasOpen) ? "Close the canvas" : "Open the canvas"}
            title={roomIsWay && runFiles.length > 0 ? "Open run outputs in Canvas" : "Canvas"}
            onClick={() => {
              if (roomIsWay && (runFile || runFiles.length > 0)) {
                setRunFile((cur) => (cur ? null : runFiles[runFiles.length - 1] ?? null));
                return;
              }
              setCanvasOpen((o) => !o);
            }}
          >
            <CanvasIcon size={18} />
            {(roomIsWay && runFiles.length > 0 && !runFile
              ? true
              : (info[room]?.id && !tempRef.current.has(room) ? docList.filter((d) => (seen[d.id] ?? 0) < d.version).length : canvases.filter((c) => c.room === room && (seen[c.id] ?? 0) < c.versions[c.versions.length - 1].n).length) > 0) && <span className="dg-canvas-dot" aria-hidden="true" />}
          </button>
          <ThemeToggle className="dg-theme" />
        </header>
        {tempRef.current.has(room) && <div className="dg-temp-note" role="status">Temporary chat: not saved, not synced, and gone when you close this page.</div>}
        {paused && <div className="dg-banner" role="status">Paused. Agents in this tab will not be woken until you resume.</div>}
        {/* Why sync stopped, in the engine's own words. "Not syncing" alone left a browser error indistinguishable from
            an outage or a bad token (owner, 2026-11-26: "Failed to fetch (mcp.kell.org.in) this is still coming up").
            The message is the server's sentence when it answered, and the browser's otherwise. */}
        {sync.status === "error" && sync.error && (
          <div className="dg-banner" role="alert" data-tone="error">
            Not syncing: {sync.error}
            {" "}
            <button type="button" className="dg-banner-retry" onClick={() => engineRef.current?.kick()}>Try again</button>
          </div>
        )}

        {/* A room that belongs to a Way is the Way: the middle pane is its steps and its Start button, and the
            conversation (empty, and not what the person came for) is not drawn. Owner, 2026-11-23: "move the start
            and steps button in the central pane, where we would have had a chat, remove that chat entirely if it is
            a task". `roomIsWay` flips back to false when the room turns out not to be a Way, so an ordinary room is
            never left staring at a blank pane. */}
        {showWayPanel && (() => {
          const activeWayRoomId = info[room]?.id || engineRef.current?.roomId(room) || wantedRoomId || undefined;
          return (
          <WayRunPanel
            // Keyed on the room so switching from one execution room to another immediately clears the previous Way's
            // steps instead of leaving them visible while the new room's snapshot fetches.
            key={activeWayRoomId || room}
            roomId={activeWayRoomId}
            wayId={roomWayId || undefined}
            title={shownName(room)}
            onNothing={markNotAWay}
            onShowChat={() => setWayChatOpen(true)}
            onOpenFile={setRunFile}
            onFilesChange={setRunFiles}
            onNotify={(kind, t, b) => notify(kind, room, t, b)}
            onOpenRoom={openCreatedWayRoom}
            onRoomActivity={() => bumpRoom(room)}
            onRunStateChange={(st) => setRoomRunState((prev) => (prev[room] === st ? prev : { ...prev, [room]: st }))}
            startOnInputs={startOnInputs}
          />
          );
        })()}

        {/* An unknown room draws neither pane (see `roomKindUnknown`); this placeholder stands where one of them will. */}
        {roomKindUnknown && (
          <p className="dg-empty dg-loading" role="status">Opening {shownName(room)}…</p>
        )}

        {!showWayPanel && !roomKindUnknown && (<>
        {/* Chatting in a Way's room: one control back to the run, in the same place the run offers the chat. */}
        {roomIsWay && (
          <div className="dg-way-return">
            <button type="button" onClick={() => setWayChatOpen(false)}>Back to the run</button>
          </div>
        )}
        <MessageScroller.Provider autoScroll={false} defaultScrollPosition="end">
          <MessageScroller.Root className="dg-scroll">
            <MessageScroller.Viewport ref={viewportRef} data-lenis-prevent className="dg-viewport" aria-label={`Messages in ${room}`}>
              <MessageScroller.Content ref={contentRef} className="dg-content">
                {items.length === 0 && streamingHere.length === 0 && !kellHere && !roomReady && (
                  <p className="dg-empty dg-loading" role="status">Loading messages…</p>
                )}
                {items.length === 0 && streamingHere.length === 0 && !kellHere && roomReady && (
                  <div className="dg-empty">
                    <p>No messages in {shownName(room)} yet. {agents.length > 0 ? <>Say hello: <code>{agents[0]} hello</code>. </> : <>Invite people with the invite link, or add a model assistant to chat with. </>}In a room with just you, a message with no mention goes to <b>kell</b>; add your own agents with <b>+ Add agent</b>.</p>
                    <div className="dg-empty-prompts">
                      {["Ask kell what it can do here", "Say hello to the room", "Ask kell to start a task"].map((p) => (
                        <button key={p} type="button" className="btn-line dg-mini" onClick={() => setDraft((d) => ({ text: p, n: d.n + 1 }))}>{p}</button>
                      ))}
                    </div>
                  </div>
                )}
                {items.map((i) => i.node)}
                {streamingHere.map(([h, v]) => (
                  <MessageScroller.Item key={`live-${h}`} className="dg-run" data-agent="true">
                    <Avatar who={assistantIdentityFor(h)} />
                    <div className="dg-col">
                      <div className="dg-meta"><b>{nameOf(h)}</b><span className="dg-badge">agent</span></div>
                      <div className="dg-body"><SmoothText markdown text={hideCanvasWhileStreaming(withoutDataImages(v.text))} onRevealed={v.final ? () => flushFinal(h) : undefined} /></div>
                    </div>
                  </MessageScroller.Item>
                ))}
                {kellHere && (
                  <MessageScroller.Item className="dg-run" data-agent="true">
                    <Avatar who={assistantIdentityFor("@kell")} />
                    <div className="dg-col">
                      <div className="dg-meta"><b>Kell</b><span className="dg-badge">agent</span></div>
                      <div className="dg-body" role="status" aria-label="kell is working"><Thinking /></div>
                    </div>
                  </MessageScroller.Item>
                )}
              </MessageScroller.Content>
            </MessageScroller.Viewport>
            <JumpToLatest onJump={() => scrollToEnd()} />
          </MessageScroller.Root>
        </MessageScroller.Provider>

        {sendingFiles && <div className="dg-sending" role="status" aria-live="polite"><span className="dg-pulse" aria-hidden="true" /> {sendingFiles}</div>}
        {inRoom(queueView, room).map((q) => (
          <div key={`${q.key}:${q.index}`} className="dg-queued small" role="status">
            <span className="dim">Waiting for {nameOf(q.who)}:</span> <span className="dg-queued-text">{q.text}</span>
            <button type="button" aria-label="Don't ask for this one" title="Don't ask for this one" onClick={() => { queues.current = removeAt(queues.current, q.key, q.index); setQueueView(queues.current); }}>×</button>
          </div>))}
        <div className="dg-typing" role="status" aria-live="polite">
          {(working.length > 0 || relayWorkingHandles.length > 0 || kellHere || streamingHere.length > 0) && (
            <button type="button" className="dg-stop" onClick={() => stopAll()} title="Stop what the agents are doing">
              <span className="dg-stop-sq" aria-hidden="true" />Stop
            </button>
          )}
          {(working.length > 0 || relayWorkingHandles.length > 0 || kellHere) && <>
            <span className="dg-pulse" aria-hidden="true" />
            {[
              ...working.map((h) => `${nameOf(h)} is working`),
              ...relayWorkingHandles.map((h) => `${nameOf(h)} is working`),
              ...(kellHere ? ["Kell is working"] : []),
            ].join(" · ")}
          </>}
        </div>
        {editing && (
          <div className="dg-queued dg-replying small" role="status">
            <span className="dim">Editing your message. It is sent again as a new message, and the agent answers it again.</span>
            <button type="button" aria-label="Cancel the edit" title="Cancel the edit" onClick={() => { setEditing(null); setDraft((d) => ({ text: "", n: d.n + 1 })); }}>×</button>
          </div>)}
        {replyingTo && (
          <div className="dg-queued dg-replying small" role="status">
            <span className="dim">Replying to {replyingTo.sender.handle === HUMAN.handle ? "yourself" : nameOf(replyingTo.sender.handle)}:</span> <span className="dg-queued-text">{quoteText(replyingTo.payload.text)}</span>
            <button type="button" aria-label="Cancel the reply" title="Cancel the reply" onClick={() => setReplyingTo(null)}>×</button>
          </div>)}
        <Composer onEscape={replyingTo ? () => setReplyingTo(null) : editing ? () => { setEditing(null); setDraft((d) => ({ text: "", n: d.n + 1 })); } : undefined} draft={draft} handles={mentionable} agentHandles={[...agents, "@kell"]} onSend={(t, a, f) => void submit(t, a, f)} enterToSend={chatPrefs.enterToSend} procedureMode={procMode} onProcedureMode={chooseProcMode} onAddAgent={() => { setAdding(true); setFormError(""); }} />
        </>)}
      </section>
      {/* The room's right rail: other Ways for this goal, and a labelled advertising slot (owner, 2026-11-23: the
          right-panel components belong in the room's sidebar, not on a separate page). The canvas takes that side of
          the room, so opening it closes the rail; closing the canvas brings the rail back. */}
      <RoomRail wayId={roomWayId || undefined} roomId={info[room]?.id} creator={info[room]?.creator ?? null} hidden={canvasOpen || Boolean(runFile)} />
      <input ref={importFile} type="file" accept="application/json,.json" className="visually-hidden" aria-label="Choose a history file to import" onChange={(e) => void importHistory(e)} />
      <input ref={encFile} type="file" accept=".kellbackup,application/json" hidden onChange={(e) => void restoreEncrypted(e)} />
      {settings.open && (
        <SettingsDialog
          open={settings.open} section={settings.section} room={room}
          onSection={(section) => setSettings((x) => ({ ...x, section }))} onClose={() => setSettings((x) => ({ ...x, open: false }))}
          chatPrefs={chatPrefs} onChatPrefs={setChatPrefs} notifyPrefs={prefs} onNotifyPrefs={setPrefs}
          memory={{ api: mapi }}
          data={{ encrypted: { onDownload: () => void downloadEncrypted(), onImport: () => encFile.current?.click() }, onDownload: () => void download(), onImport: () => importFile.current?.click(), onDelete: () => void wipe(),
            folder: { supported: folderBackupSupported(), name: folder, onChoose: () => void chooseBackupFolder(), onRestore: () => void restoreFromFolder(), onStop: () => { void forgetFolder(folderStore, subject); setFolder(null); } } }}
          agents={{ modelText: backing?.text ?? "", modelReady: backing?.ready ?? false, count, paused, onPause: (v) => broker.setPaused(v), maxHops: MAX_DEPTH, instructions: everyChat, onInstructions: saveEveryChat }}
          account={{ name: accountName, onSignOut: () => void signOut().then(() => { window.location.assign("/"); }) }}
        />
      )}
    </div>
    </CanvasContext.Provider>
    </FilesContext.Provider>
  );
}
