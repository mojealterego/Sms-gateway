import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
} from "react";
import {
  ApiClient,
  ApiClientError,
  type AIProvider,
  type GGUFModel,
  type NumberCapabilities,
  type PoolNumber,
  type SmsMessageItem,
  type SmsPurpose,
  type ThreadSummary,
  type VoiceCdr,
  type WebRtcClip,
} from "./api";
import type { PhoneState } from "./webrtcPhone";
import { WebRtcPhone } from "./webrtcPhone";
import {
  countSmsSegments,
  createClientIdempotencyKey,
  serializeSmsSubmissionFingerprint,
  normalizeRecipientForThread,
  stripPolishDiacritics,
} from "./appUtils";
import { generateVirtualNumbers, type NumberTier, type VirtualNumber } from "./gowmX";

type Tab = "sms" | "pool" | "voice" | "gowm" | "ai";
type UiState = "Idle" | "Loading" | "Success" | "Empty" | "Error";
type WebSocketState = "OFFLINE" | "CONNECTING" | "CONNECTED" | "RETRYING";

const MAX_SMS_LENGTH = 1530;
const MAX_SMS_PARTS = 10;

interface GatewaySocketEvent {
  type: string;
  [key: string]: unknown;
}

interface SmsSubmissionPayload {
  to: string;
  body: string;
  purpose: SmsPurpose;
  poolStrategy: "sticky" | "pinned_number_id" | "round_robin";
  pinnedNumberId: string | null;
  stripDiacritics: boolean;
}

type SmsSubmissionMetadata = Omit<SmsSubmissionPayload, "body">;

interface PendingSmsSubmission {
  idempotencyKey: string;
  fingerprint: string;
  metadata: SmsSubmissionMetadata;
  payload: SmsSubmissionPayload | null;
}

const PENDING_SMS_STORAGE_KEY = "gateway_pending_sms_submission";

function readPendingSmsSubmission(): PendingSmsSubmission | null {
  try {
    const raw = window.sessionStorage.getItem(PENDING_SMS_STORAGE_KEY);
    if (!raw) {
      return null;
    }
    const value: unknown = JSON.parse(raw);
    if (!isRecord(value) || !isRecord(value.metadata)) {
      window.sessionStorage.removeItem(PENDING_SMS_STORAGE_KEY);
      return null;
    }

    const metadata = value.metadata;
    const validMetadata =
      typeof metadata.to === "string" &&
      (metadata.purpose === "SERVICE" || metadata.purpose === "MARKETING") &&
      (
        metadata.poolStrategy === "sticky" ||
        metadata.poolStrategy === "pinned_number_id" ||
        metadata.poolStrategy === "round_robin"
      ) &&
      (typeof metadata.pinnedNumberId === "string" || metadata.pinnedNumberId === null) &&
      typeof metadata.stripDiacritics === "boolean";

    if (
      !validMetadata ||
      typeof value.idempotencyKey !== "string" ||
      !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value.idempotencyKey) ||
      typeof value.fingerprint !== "string" ||
      !/^[0-9a-f]{64}$/i.test(value.fingerprint)
    ) {
      window.sessionStorage.removeItem(PENDING_SMS_STORAGE_KEY);
      return null;
    }

    const typedMetadata = metadata as SmsSubmissionMetadata;

    return {
      idempotencyKey: value.idempotencyKey,
      fingerprint: value.fingerprint,
      metadata: {
        to: typedMetadata.to,
        purpose: typedMetadata.purpose,
        poolStrategy: typedMetadata.poolStrategy,
        pinnedNumberId: typedMetadata.pinnedNumberId,
        stripDiacritics: typedMetadata.stripDiacritics,
      },
      payload: null,
    };
  } catch {
    return null;
  }
}

function persistPendingSmsSubmission(value: PendingSmsSubmission): void {
  try {
    window.sessionStorage.setItem(
      PENDING_SMS_STORAGE_KEY,
      JSON.stringify({
        idempotencyKey: value.idempotencyKey,
        fingerprint: value.fingerprint,
        metadata: value.metadata,
      }),
    );
  } catch {
    // The in-memory retry still works when browser storage is disabled.
  }
}

function clearPendingSmsSubmission(): void {
  try {
    window.sessionStorage.removeItem(PENDING_SMS_STORAGE_KEY);
  } catch {
    // Ignore storage access failures; the in-memory state is cleared separately.
  }
}

async function fingerprintSmsSubmission(payload: SmsSubmissionPayload): Promise<string> {
  if (!globalThis.crypto?.subtle) {
    throw new Error("Bezpieczne ponawianie SMS wymaga Web Crypto (HTTPS lub localhost).");
  }
  const bytes = new TextEncoder().encode(serializeSmsSubmissionFingerprint(payload));
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function readStoredApiKey(): string {
  try {
    return window.sessionStorage.getItem("gateway_api_key") ?? "";
  } catch {
    return "";
  }
}

function persistApiKey(value: string): void {
  try {
    if (value) {
      window.sessionStorage.setItem("gateway_api_key", value);
    } else {
      window.sessionStorage.removeItem("gateway_api_key");
    }
  } catch {
    // The UI still uses the in-memory key when storage is disabled.
  }
}

function getErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Wystąpił nieznany błąd.";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function formatDate(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("pl-PL");
}

function formatBillsec(value: number | null): string {
  if (value === null || !Number.isFinite(value)) {
    return "—";
  }
  return Math.max(0, Math.trunc(value)).toString();
}

function describeWebSocketState(state: WebSocketState): string {
  switch (state) {
    case "CONNECTED":
      return "WebSocket: połączony";
    case "CONNECTING":
      return "WebSocket: łączenie";
    case "RETRYING":
      return "WebSocket: ponawianie";
    default:
      return "WebSocket: offline";
  }
}

export default function App() {
  const [tab, setTab] = useState<Tab>("sms");
  const [apiKey, setApiKey] = useState<string>(readStoredApiKey);
  const api = useMemo(() => new ApiClient(apiKey), [apiKey]);

  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [selectedRemote, setSelectedRemote] = useState("");
  const [messages, setMessages] = useState<SmsMessageItem[]>([]);
  const [numbers, setNumbers] = useState<PoolNumber[]>([]);
  const [cdrs, setCdrs] = useState<VoiceCdr[]>([]);
  const [notice, setNotice] = useState("");
  const [loadState, setLoadState] = useState<UiState>("Idle");
  const [webSocketState, setWebSocketState] = useState<WebSocketState>("OFFLINE");

  const [toInput, setToInput] = useState("");
  const [smsBody, setSmsBody] = useState("");
  const [smsPurpose, setSmsPurpose] = useState<SmsPurpose>("SERVICE");
  const [stripPolish, setStripPolish] = useState(false);
  const [pendingSmsSubmission, setPendingSmsSubmission] = useState<PendingSmsSubmission | null>(readPendingSmsSubmission);
  const [strategy, setStrategy] = useState<"sticky" | "pinned_number_id" | "round_robin">("sticky");
  const [pinnedNumberId, setPinnedNumberId] = useState("");

  const [newE164, setNewE164] = useState("");
  const [newCarrier, setNewCarrier] = useState("");
  const [newSmppCid, setNewSmppCid] = useState("");
  const [newSipTrunkId, setNewSipTrunkId] = useState("");
  const [newCapabilities, setNewCapabilities] = useState<NumberCapabilities>({
    sms_mt: false,
    sms_mo: false,
    voice_out: false,
    voice_in: false,
  });
  const [newDailyCap, setNewDailyCap] = useState("2000");
  const [poolActionId, setPoolActionId] = useState<string | null>(null);

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const phoneRef = useRef<WebRtcPhone | null>(null);
  const mountedRef = useRef(false);
  const selectedRemoteRef = useRef(selectedRemote);
  const loadAllRequestRef = useRef(0);
  const threadRequestRef = useRef(0);
  const [phoneState, setPhoneState] = useState<PhoneState>("OFFLINE");
  const [voiceMode, setVoiceMode] = useState<"SIMULATOR" | "ESL" | null>(null);
  const [voiceAgentId, setVoiceAgentId] = useState("agent1001");
  const [callTarget, setCallTarget] = useState("");
  const [selectedClipId, setSelectedClipId] = useState("");
  const [allowedClips, setAllowedClips] = useState<WebRtcClip[]>([]);
  const [incomingCaller, setIncomingCaller] = useState("");
  const [isMuted, setIsMuted] = useState(false);
  const [phoneActionState, setPhoneActionState] = useState<UiState>("Idle");
  const [gowmTier, setGowmTier] = useState<NumberTier>("PLATINUM");
  const [gowmPrefix, setGowmPrefix] = useState("+48 500");
  const [gowmNumbers, setGowmNumbers] = useState<VirtualNumber[]>(() => generateVirtualNumbers("+48 500", "PLATINUM", 6));
  const [gowmCli, setGowmCli] = useState("");
  const [aiProviders, setAiProviders] = useState<AIProvider[]>([]);
  const [aiModels, setAiModels] = useState<GGUFModel[]>([]);
  const [aiProviderKey, setAiProviderKey] = useState("");
  const [aiProviderName, setAiProviderName] = useState("");
  const [aiProviderUrl, setAiProviderUrl] = useState("https://api.openai.com/v1");
  const [aiProviderSource, setAiProviderSource] = useState("Knowledge and Graph");
  const [aiProviderSecret, setAiProviderSecret] = useState("");
  const [aiModelId, setAiModelId] = useState("");
  const [aiRepoId, setAiRepoId] = useState("");
  const [aiFilename, setAiFilename] = useState("");
  const [aiRevision, setAiRevision] = useState("main");
  const [aiTask, setAiTask] = useState("general");
  const [aiUploadModelId, setAiUploadModelId] = useState("");
  const [aiPrompt, setAiPrompt] = useState("");
  const [aiAnswer, setAiAnswer] = useState("");
  const [aiActionState, setAiActionState] = useState<UiState>("Idle");

  const displayedSmsPurpose =
    pendingSmsSubmission?.payload?.purpose ??
    pendingSmsSubmission?.metadata.purpose ??
    smsPurpose;
  const displayedPoolStrategy =
    pendingSmsSubmission?.payload?.poolStrategy ??
    pendingSmsSubmission?.metadata.poolStrategy ??
    strategy;
  const displayedPinnedNumberId =
    pendingSmsSubmission?.payload?.pinnedNumberId ??
    pendingSmsSubmission?.metadata.pinnedNumberId ??
    pinnedNumberId;
  const displayedStripPolish =
    pendingSmsSubmission?.payload?.stripDiacritics ??
    pendingSmsSubmission?.metadata.stripDiacritics ??
    stripPolish;
  const segmentInput = displayedStripPolish ? stripPolishDiacritics(smsBody) : smsBody;
  const segmentEstimate = useMemo(() => countSmsSegments(segmentInput), [segmentInput]);
  const activeNumbers = useMemo(
    () => numbers.filter((number) => number.status === "ACTIVE"),
    [numbers],
  );
  const smsMoNumbers = useMemo(
    () => activeNumbers.filter(
      (number) => number.capabilities.sms_mo && number.verified_at !== null,
    ),
    [activeNumbers],
  );
  const selectedClip = useMemo(
    () => allowedClips.find((clip) => clip.id === selectedClipId) ?? null,
    [allowedClips, selectedClipId],
  );

  selectedRemoteRef.current = selectedRemote;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadAll = useCallback(async (silent = false): Promise<void> => {
    if (!apiKey) {
      setLoadState("Idle");
      setThreads([]);
      setMessages([]);
      setNumbers([]);
      setCdrs([]);
      return;
    }

    const requestId = ++loadAllRequestRef.current;
    if (!silent) {
      setLoadState("Loading");
    }

    const results = await Promise.allSettled([
      api.listThreads(),
      api.listNumbers(),
      api.listCdrs(),
    ]);

    if (!mountedRef.current || requestId !== loadAllRequestRef.current) {
      return;
    }

    const errors: string[] = [];

    if (results[0].status === "fulfilled") {
      setThreads(results[0].value);
    } else {
      errors.push("Wątki: " + getErrorMessage(results[0].reason));
    }

    if (results[1].status === "fulfilled") {
      setNumbers(results[1].value);
    } else {
      errors.push("Pula numerów: " + getErrorMessage(results[1].reason));
    }

    if (results[2].status === "fulfilled") {
      setCdrs(results[2].value);
    } else {
      errors.push("CDR: " + getErrorMessage(results[2].reason));
    }

    const noData =
      results[0].status === "fulfilled" && results[0].value.length === 0 &&
      results[1].status === "fulfilled" && results[1].value.length === 0 &&
      results[2].status === "fulfilled" && results[2].value.length === 0;
    setLoadState(
      errors.length === 3 ? "Error" : errors.length > 0 ? "Error" : noData ? "Empty" : "Success",
    );

    if (errors.length > 0) {
      setNotice(errors.join(" | "));
    } else if (!silent) {
      setNotice("");
    }
  }, [api, apiKey]);

  const loadThreadMessages = useCallback(async (
    remote: string,
    silent = false,
  ): Promise<void> => {
    const normalized = normalizeRecipientForThread(remote);
    const changedThread = selectedRemoteRef.current !== normalized;
    const requestId = ++threadRequestRef.current;
    setSelectedRemote(normalized);
    selectedRemoteRef.current = normalized;
    if (changedThread) {
      setMessages([]);
    }

    if (!apiKey || !normalized) {
      setMessages([]);
      return;
    }

    try {
      const result = await api.getMessages(normalized);
      if (
        mountedRef.current &&
        requestId === threadRequestRef.current &&
        selectedRemoteRef.current === normalized
      ) {
        setMessages(result);
      }
    } catch (error) {
      if (
        mountedRef.current &&
        requestId === threadRequestRef.current &&
        selectedRemoteRef.current === normalized &&
        !silent
      ) {
        setNotice("Nie udało się pobrać wątku: " + getErrorMessage(error));
      }
    }
  }, [api, apiKey]);

  const refreshCurrentData = useCallback(async (): Promise<void> => {
    await loadAll(true);
    const currentRemote = selectedRemoteRef.current;
    if (currentRemote) {
      await loadThreadMessages(currentRemote, true);
    }
  }, [loadAll, loadThreadMessages]);

  useEffect(() => {
    loadAllRequestRef.current += 1;
    threadRequestRef.current += 1;
    selectedRemoteRef.current = "";
    setSelectedRemote("");
    setMessages([]);
    setThreads([]);
    setNumbers([]);
    setCdrs([]);
    setAllowedClips([]);
    setSelectedClipId("");
    setVoiceMode(null);
  }, [apiKey]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!apiKey) {
      setWebSocketState("OFFLINE");
      return;
    }

    let disposed = false;
    let socket: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let retryAttempt = 0;

    const scheduleReconnect = () => {
      if (disposed || reconnectTimer !== null) {
        return;
      }

      setWebSocketState("RETRYING");
      const delay = Math.min(30_000, 1_000 * (2 ** Math.min(retryAttempt, 5)));
      retryAttempt += 1;
      reconnectTimer = globalThis.setTimeout(() => {
        reconnectTimer = null;
        connect();
      }, delay);
    };

    const handleMessage = (raw: unknown) => {
      if (typeof raw !== "string") {
        return;
      }

      let parsed: unknown;
      try {
        parsed = JSON.parse(raw) as unknown;
      } catch {
        setNotice("Otrzymano niepoprawne zdarzenie WebSocket.");
        return;
      }

      if (!isRecord(parsed) || typeof parsed.type !== "string") {
        return;
      }

      const event = parsed as GatewaySocketEvent;
      switch (event.type) {
        case "sms.dlr":
        case "sms.status":
        case "sms.received":
        case "sms.mt":
        case "sms.mo":
        case "number.quarantined":
        case "call.started":
        case "call.status":
          void refreshCurrentData();
          if (event.type === "number.quarantined") {
            const number = typeof event.e164 === "string" ? event.e164 : "numer";
            const health = typeof event.dlr_health_pct === "number"
              ? event.dlr_health_pct.toFixed(1) + "%"
              : "—";
            setNotice("ALARM DLR: " + number + " przeniesiony do kwarantanny (" + health + ").");
          }
          break;
        case "call.incoming": {
          const caller = typeof event.caller_e164 === "string"
            ? event.caller_e164
            : "Nieznany numer";
          const did = typeof event.did_e164 === "string" ? event.did_e164 : "—";
          setIncomingCaller(caller);
          setNotice("Połączenie przychodzące z " + caller + " na numer " + did + ".");
          if (caller !== "Nieznany numer") {
            void loadThreadMessages(caller, true);
          }
          void refreshCurrentData();
          break;
        }
        default:
          break;
      }
    };

    const connect = () => {
      if (disposed) {
        return;
      }

      setWebSocketState("CONNECTING");
      try {
        const nextSocket = api.createWebSocket();
        socket = nextSocket;

        nextSocket.onopen = () => {
          if (disposed || socket !== nextSocket) {
            nextSocket.close();
            return;
          }
          retryAttempt = 0;
          setWebSocketState("CONNECTED");
          void refreshCurrentData();
        };

        nextSocket.onmessage = (event) => {
          if (!disposed && socket === nextSocket) {
            handleMessage(event.data);
          }
        };

        nextSocket.onerror = () => {
          if (socket === nextSocket) {
            nextSocket.close();
          }
        };

        nextSocket.onclose = () => {
          if (socket === nextSocket) {
            socket = null;
          }
          scheduleReconnect();
        };
      } catch (error) {
        setNotice("WebSocket: " + getErrorMessage(error));
        scheduleReconnect();
      }
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer !== null) {
        globalThis.clearTimeout(reconnectTimer);
      }
      const currentSocket = socket;
      socket = null;
      if (currentSocket && currentSocket.readyState < WebSocket.CLOSING) {
        currentSocket.close(1000, "API key changed or component unmounted");
      }
    };
  }, [api, apiKey, loadThreadMessages, refreshCurrentData]);

  useEffect(() => {
    return () => {
      const phone = phoneRef.current;
      phoneRef.current = null;
      if (phone) {
        void phone.disconnect().catch(() => undefined);
      }
    };
  }, [api]);

  function handleStoreApiKey(value: string): void {
    setApiKey(value);
    persistApiKey(value);
    setNotice("");
  }

  async function handleSendSms(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (!apiKey) {
      setNotice("Najpierw wprowadź klucz API operatora.");
      return;
    }

    const metadata = pendingSmsSubmission?.metadata ?? {
      to: toInput,
      purpose: smsPurpose,
      poolStrategy: strategy,
      pinnedNumberId: strategy === "pinned_number_id" ? pinnedNumberId : null,
      stripDiacritics: stripPolish,
    };
    // Property order is part of the canonical fingerprint serialization.
    const currentPayload: SmsSubmissionPayload = {
      to: metadata.to,
      body: smsBody,
      purpose: metadata.purpose,
      poolStrategy: metadata.poolStrategy,
      pinnedNumberId: metadata.pinnedNumberId,
      stripDiacritics: metadata.stripDiacritics,
    };
    const payload = pendingSmsSubmission?.payload ?? currentPayload;

    if (payload.body.trim().length === 0) {
      setNotice("Treść SMS nie może być pusta.");
      return;
    }
    if (payload.body.length > MAX_SMS_LENGTH) {
      setNotice("SMS przekracza limit 1530 jednostek UTF-16.");
      return;
    }
    if (payload.poolStrategy === "pinned_number_id" && !payload.pinnedNumberId) {
      setNotice("Wybierz konkretny numer nadawczy.");
      return;
    }

    setLoadState("Loading");
    setNotice("");

    try {
      const fingerprint = await fingerprintSmsSubmission(payload);
      if (pendingSmsSubmission && pendingSmsSubmission.fingerprint !== fingerprint) {
        setLoadState("Error");
        setNotice(
          "Poprzednia wysyłka ma nierozstrzygnięty wynik. Odtwórz dokładnie poprzednie dane SMS; " +
          "dopiero wtedy można bezpiecznie ponowić je z tym samym Idempotency-Key.",
        );
        return;
      }

      const submission: PendingSmsSubmission = pendingSmsSubmission
        ? {
            ...pendingSmsSubmission,
            fingerprint,
            metadata: {
              to: payload.to,
              purpose: payload.purpose,
              poolStrategy: payload.poolStrategy,
              pinnedNumberId: payload.pinnedNumberId,
              stripDiacritics: payload.stripDiacritics,
            },
            payload,
          }
        : {
            idempotencyKey: createClientIdempotencyKey(),
            fingerprint,
            metadata: {
              to: payload.to,
              purpose: payload.purpose,
              poolStrategy: payload.poolStrategy,
              pinnedNumberId: payload.pinnedNumberId,
              stripDiacritics: payload.stripDiacritics,
            },
            payload,
          };

      setPendingSmsSubmission(submission);
      persistPendingSmsSubmission(submission);

      const response = await api.sendSms(
        payload.to,
        payload.body,
        payload.purpose,
        {
          poolStrategy: payload.poolStrategy,
          pinnedNumberId: payload.pinnedNumberId,
          stripDiacritics: payload.stripDiacritics,
          idempotencyKey: submission.idempotencyKey,
        },
      );

      const recipient = normalizeRecipientForThread(payload.to);
      setPendingSmsSubmission(null);
      clearPendingSmsSubmission();
      setSmsBody("");
      setNotice(
        "SMS przyjęty do kolejki: " + response.message_id +
        " · " + response.encoding +
        " · " + response.parts_count + " segment(y). Status: " + response.status,
      );
      setLoadState("Success");
      await loadAll(true);
      await loadThreadMessages(recipient, true);
    } catch (error) {
      const definiteRejection =
        error instanceof ApiClientError &&
        error.status >= 400 &&
        error.status < 500 &&
        error.status !== 408 &&
        !(error.status === 409 && /still in progress/i.test(error.message));

      const retryableOutcome =
        pendingSmsSubmission !== null
          ? !definiteRejection
          : error instanceof ApiClientError &&
            (
              error.status === 0 ||
              error.status === 408 ||
              error.status >= 500 ||
              (error.status === 409 && /still in progress/i.test(error.message))
            );

      if (retryableOutcome) {
        setLoadState("Error");
        setNotice(
          "Nie można potwierdzić wyniku wysyłki. Formularz zachował pierwotny payload i Idempotency-Key; " +
          "treść nie jest zapisywana w sessionStorage. Ponów tę samą wysyłkę, aby uniknąć duplikatu. " +
          getErrorMessage(error),
        );
      } else {
        setPendingSmsSubmission(null);
        clearPendingSmsSubmission();
        setLoadState("Error");
        setNotice("Błąd wysyłki SMS: " + getErrorMessage(error));
      }
    }
  }

  async function handleSimulateMo(): Promise<void> {
    if (!selectedRemote) {
      setNotice("Najpierw wybierz wątek SMS.");
      return;
    }

    const selectedThread = threads.find((thread) => thread.remote_e164 === selectedRemote);
    const sticky = selectedThread?.sticky_number
      ? smsMoNumbers.find((number) => number.e164_number === selectedThread.sticky_number)
      : undefined;
    const poolNumber = sticky ?? smsMoNumbers[0];

    if (!poolNumber) {
      setNotice("Brak aktywnego, zweryfikowanego numeru z capability SMS-MO.");
      return;
    }

    const reply = window.prompt(
      "Symuluj odpowiedź SMS od " + selectedRemote + " na numer " + poolNumber.e164_number + ":",
      "Tak, potwierdzam.",
    );
    if (reply === null || !reply.trim()) {
      return;
    }

    try {
      await api.simulateMo(selectedRemote, poolNumber.e164_number, reply.trim());
      await loadThreadMessages(selectedRemote, true);
      await loadAll(true);
      setNotice("Wiadomość MO została zapisana. Symulacja jest dostępna tylko w trybie Jasmin simulator.");
    } catch (error) {
      setNotice("Nie udało się zasymulować MO: " + getErrorMessage(error));
    }
  }

  async function handleRotateThread(thread: ThreadSummary): Promise<void> {
    if (!thread.sticky_number_id) {
      setNotice("Ten wątek nie ma przypisanego numeru Sticky Sender.");
      return;
    }

    try {
      await api.rotateNumber(thread.sticky_number_id, thread.remote_e164, false);
      await loadAll(true);
      await loadThreadMessages(thread.remote_e164, true);
      setNotice("Zmieniono numer nadawczy dla wątku " + thread.remote_e164 + ".");
    } catch (error) {
      setNotice("Nie udało się wymienić numeru: " + getErrorMessage(error));
    }
  }

  async function handleAddNumber(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    const dailyCap = Number(newDailyCap);
    if (!Number.isSafeInteger(dailyCap) || dailyCap < 10 || dailyCap > 500_000) {
      setNotice("Dzienny limit musi wynosić od 10 do 500 000.");
      return;
    }
    if ((newCapabilities.sms_mt || newCapabilities.sms_mo) && !newSmppCid.trim()) {
      setNotice("Capabilities SMS wymagają identyfikatora konektora SMPP.");
      return;
    }
    if ((newCapabilities.voice_out || newCapabilities.voice_in) && !newSipTrunkId.trim()) {
      setNotice("Capabilities Voice wymagają identyfikatora trunku SIP.");
      return;
    }

    setPoolActionId("add");
    try {
      await api.addNumber({
        e164_number: newE164,
        carrier_id: newCarrier,
        smpp_cid: newSmppCid.trim() || null,
        sip_trunk_id: newSipTrunkId.trim() || null,
        daily_sms_cap: dailyCap,
        capabilities: newCapabilities,
      });
      setNewE164("");
      await loadAll(true);
      setNotice("Numer dodany do puli w statusie QUARANTINE. Własność i możliwości operatora muszą zostać zweryfikowane przed aktywacją.");
    } catch (error) {
      setNotice("Nie udało się dodać numeru: " + getErrorMessage(error));
    } finally {
      setPoolActionId(null);
    }
  }

  async function handleActivateNumber(number: PoolNumber): Promise<void> {
    if (!number.verified_at) {
      setNotice("Nie można aktywować numeru przed potwierdzeniem własności operatora.");
      return;
    }

    setPoolActionId(number.id);
    try {
      await api.setNumberStatus(number.id, "ACTIVE");
      await loadAll(true);
      setNotice("Numer " + number.e164_number + " został aktywowany.");
    } catch (error) {
      setNotice("Nie udało się aktywować numeru: " + getErrorMessage(error));
    } finally {
      setPoolActionId(null);
    }
  }

  async function handleQuarantineNumber(number: PoolNumber): Promise<void> {
    setPoolActionId(number.id);
    try {
      await api.rotateNumber(number.id, undefined, true);
      await loadAll(true);
      setNotice("Zlecono kwarantannę numeru " + number.e164_number + " i rotację jego tras.");
    } catch (error) {
      setNotice("Nie udało się wykonać rotacji numeru: " + getErrorMessage(error));
    } finally {
      setPoolActionId(null);
    }
  }

  async function handleRegisterSoftphone(): Promise<void> {
    if (!apiKey) {
      setNotice("Najpierw wprowadź klucz API operatora.");
      return;
    }
    const audioElement = audioRef.current;
    if (!audioElement) {
      setNotice("Nie znaleziono elementu audio dla WebRTC.");
      return;
    }

    setPhoneActionState("Loading");
    setNotice("Pobieranie krótkotrwałych poświadczeń SIP/TURN…");

    try {
      const token = await api.getWebRtcToken("agent1001");
      if (!mountedRef.current) {
        return;
      }
      setAllowedClips(token.allowed_clips);
      setSelectedClipId((current) =>
        token.allowed_clips.some((clip) => clip.id === current)
          ? current
          : token.allowed_clips[0]?.id ?? "",
      );
      setVoiceAgentId(token.authorization_username);

      const oldPhone = phoneRef.current;
      if (oldPhone) {
        await oldPhone.disconnect().catch(() => undefined);
        phoneRef.current = null;
      }

      if (token.mode === "simulator") {
        setVoiceMode("SIMULATOR");
        setPhoneState("OFFLINE");
        setPhoneActionState("Success");
        setNotice(
          "Tryb symulatora aktywny. Click-to-Call utworzy symulowany CDR; nie jest wykonywane prawdziwe połączenie SIP ani terminacja operatorska.",
        );
        return;
      }

      if (token.mode !== "esl") {
        throw new Error("Backend zwrócił nieobsługiwany tryb Voice: " + token.mode);
      }

      const phone = new WebRtcPhone(
        audioElement,
        {
          onStateChange: (state, info) => {
            if (!mountedRef.current) {
              return;
            }
            setPhoneState(state);
            if (state === "OFFLINE" || state === "REGISTERED") {
              setIsMuted(false);
              setIncomingCaller("");
            }
            if (state === "RINGING" && info) {
              setIncomingCaller(info);
            }
            if (info) {
              setNotice(info);
            }
          },
          onIncomingCall: (caller) => {
            if (!mountedRef.current) {
              return;
            }
            setIncomingCaller(caller);
            setTab("voice");
            setNotice("Połączenie przychodzące od " + caller + ". Odbierz je w panelu Voice.");
          },
        },
        api,
      );

      phoneRef.current = phone;
      await phone.connect(token);
      setVoiceMode("ESL");
      setPhoneActionState("Success");
      setNotice(
        token.allowed_clips.length > 0
          ? "Softphone zarejestrowany. Dostępne zweryfikowane numery CLI: " + token.allowed_clips.length + "."
          : "Softphone zarejestrowany, ale backend nie zwrócił aktywnych i zweryfikowanych numerów Voice.",
      );
    } catch (error) {
      const currentPhone = phoneRef.current;
      phoneRef.current = null;
      if (currentPhone) {
        await currentPhone.disconnect().catch(() => undefined);
      }
      setPhoneState("OFFLINE");
      setVoiceMode(null);
      setAllowedClips([]);
      setSelectedClipId("");
      setPhoneActionState("Error");
      setNotice("Nie udało się zarejestrować softphone: " + getErrorMessage(error));
    }
  }

  async function handleCall(): Promise<void> {
    if (phoneActionState === "Loading") {
      return;
    }
    const phone = phoneRef.current;
    if (!selectedClip) {
      setNotice("Brak aktywnego, zweryfikowanego numeru CLI zwróconego przez backend.");
      return;
    }

    if (voiceMode === "ESL" && (!phone || phoneState !== "REGISTERED")) {
      setNotice("Softphone SIP musi być zarejestrowany przed wykonaniem click-to-call.");
      return;
    }
    if (voiceMode !== "ESL" && voiceMode !== "SIMULATOR") {
      setNotice("Najpierw pobierz token Voice i wybierz tryb symulatora lub ESL.");
      return;
    }

    setPhoneActionState("Loading");
    try {
      const result = voiceMode === "SIMULATOR"
        ? await api.originateCall(
            selectedClip.id,
            callTarget,
            false,
            { agentExt: voiceAgentId },
          )
        : await phone!.call(callTarget, selectedClip.e164_number);

      setNotice(
        (voiceMode === "SIMULATOR" ? "SYMULACJA: " : "FreeSWITCH: ") +
        result.from + " → " + result.to +
        ". UUID: " + result.call_uuid +
        (voiceMode === "SIMULATOR"
          ? ". Nie wykonano rzeczywistego połączenia."
          : ". Oczekiwanie na INVITE agenta."),
      );
      setPhoneActionState("Success");
      await loadAll(true);
    } catch (error) {
      setPhoneActionState("Error");
      setNotice("Błąd inicjacji połączenia: " + getErrorMessage(error));
    }
  }

  async function handleAnswer(): Promise<void> {
    const phone = phoneRef.current;
    if (!phone) {
      setNotice("Softphone nie jest zarejestrowany.");
      return;
    }

    setPhoneActionState("Loading");
    try {
      await phone.answer();
      setPhoneActionState("Success");
      setIncomingCaller("");
    } catch (error) {
      setPhoneActionState("Error");
      setNotice("Nie udało się odebrać połączenia: " + getErrorMessage(error));
    }
  }

  async function handleHangup(): Promise<void> {
    const phone = phoneRef.current;
    if (!phone) {
      return;
    }

    try {
      await phone.hangup();
      setIncomingCaller("");
      setIsMuted(false);
      setNotice("Sesja SIP została zakończona.");
      await loadAll(true);
    } catch (error) {
      setNotice("Nie udało się rozłączyć: " + getErrorMessage(error));
    }
  }

  async function handleUnregister(): Promise<void> {
    const phone = phoneRef.current;
    if (voiceMode === "SIMULATOR" && !phone) {
      setVoiceMode(null);
      setAllowedClips([]);
      setSelectedClipId("");
      setPhoneState("OFFLINE");
      setNotice("Tryb symulatora wyłączony.");
      return;
    }
    if (!phone) {
      setPhoneState("OFFLINE");
      setVoiceMode(null);
      return;
    }

    if (phoneState === "CALLING") {
      const confirmed = window.confirm(
        "Wynik originate może być nierozstrzygnięty. FreeSWITCH mógł już przyjąć połączenie. " +
        "Sprawdź CDR przed kontynuacją. Czy mimo to wyrejestrować lokalny softphone?",
      );
      if (!confirmed) {
        return;
      }
    }

    try {
      await phone.disconnect();
      phoneRef.current = null;
      setPhoneState("OFFLINE");
      setVoiceMode(null);
      setIncomingCaller("");
      setIsMuted(false);
      setAllowedClips([]);
      setSelectedClipId("");
      setNotice("Softphone wyrejestrowany. Po niejednoznacznym originate sprawdź CDR przed kolejnym połączeniem.");
    } catch (error) {
      setNotice("Błąd wyrejestrowania softphone: " + getErrorMessage(error));
    }
  }

  function handleDtmf(key: string): void {
    if (phoneState === "IN_CALL") {
      try {
        const sent = phoneRef.current?.sendDtmf(key) ?? false;
        if (!sent) {
          setNotice("Nie udało się wysłać DTMF przez bieżącą sesję.");
        }
      } catch (error) {
        setNotice(getErrorMessage(error));
      }
      return;
    }

    if (phoneState === "OFFLINE" || phoneState === "REGISTERED") {
      setCallTarget((current) => (current + key).slice(0, 16));
    }
  }

  function handleToggleMute(): void {
    try {
      const muted = phoneRef.current?.toggleMute() ?? false;
      setIsMuted(muted);
    } catch (error) {
      setNotice(getErrorMessage(error));
    }
  }

  const smsExceedsSegmentLimit = segmentEstimate.parts > MAX_SMS_PARTS;
  const smsControlsLocked = pendingSmsSubmission !== null;
  const smsBodyLocked = pendingSmsSubmission !== null && pendingSmsSubmission.payload !== null;
  const smsRetryNeedsRestore = pendingSmsSubmission !== null && pendingSmsSubmission.payload === null;
  const canSendSms = apiKey.length > 0 && loadState !== "Loading" && !smsExceedsSegmentLimit;
  const canCall =
    selectedClip !== null &&
    callTarget.trim().length > 0 &&
    phoneActionState !== "Loading" &&
    (voiceMode === "SIMULATOR" || (voiceMode === "ESL" && phoneState === "REGISTERED"));
  const hasPendingCall = phoneState === "CALLING";
  const isPhoneBusy = phoneState === "CALLING" || phoneState === "RINGING" || phoneState === "IN_CALL";

  async function handleGowmGenerate(): Promise<void> {
    setNotice("");
    try {
      if (apiKey) {
        const remote = await api.generateVirtualNumbers(gowmPrefix, 8);
        setGowmNumbers(remote.numbers.map((item, index) => ({
          id: "api_" + item.e164,
          alias: item.alias,
          countryCode: item.e164.slice(1, 3),
          e164Number: item.e164,
          tier: item.tier === "PLATINUM" ? "PLATINUM" : item.tier === "GOLD" ? "GOLD" : "STANDARD",
          score: item.score,
          isActive: index === 0,
        })));
        setNotice(remote.operator_verified
          ? "Kandydaci pochodzą z backendu; aktywacja nadal wymaga potwierdzenia własności operatora."
          : "Backend zwrócił kandydatów niezweryfikowanych — nie są jeszcze numerami produkcyjnymi.");
        return;
      }
      setGowmNumbers(generateVirtualNumbers(gowmPrefix, gowmTier, 8));
      setNotice("Wygenerowano lokalną pulę symulacyjną. Bez klucza API nie następuje rezerwacja numerów.");
    } catch (error) {
      setGowmNumbers(generateVirtualNumbers(gowmPrefix, gowmTier, 8));
      setNotice("API generatora niedostępne; pokazano deterministyczną pulę lokalną. " + getErrorMessage(error));
    }
  }

  async function refreshAI(): Promise<void> {
    setAiActionState("Loading");
    try {
      const [providers, models] = await Promise.all([api.listAIProviders(), api.listAIModels()]);
      setAiProviders(providers);
      setAiModels(models);
      setAiActionState(providers.length || models.length ? "Success" : "Empty");
    } catch (error) {
      setAiActionState("Error");
      setNotice("Nie udało się pobrać katalogu AI: " + getErrorMessage(error));
    }
  }

  async function handleCreateAIProvider(event: FormEvent): Promise<void> {
    event.preventDefault();
    setAiActionState("Loading");
    try {
      await api.createAIProvider({
        provider_key: aiProviderKey,
        display_name: aiProviderName,
        base_url: aiProviderUrl,
        api_key: aiProviderSecret,
        source_repository: aiProviderSource || undefined,
        capabilities: ["chat", "embeddings"],
      });
      setAiProviderSecret("");
      await refreshAI();
      setNotice("Klucz dostawcy zapisano zaszyfrowany po stronie backendu. Nie jest przechowywany w przeglądarce.");
    } catch (error) {
      setAiActionState("Error");
      setNotice("Nie udało się zapisać dostawcy AI: " + getErrorMessage(error));
    }
  }

  async function handleRegisterGGUF(event: FormEvent): Promise<void> {
    event.preventDefault();
    setAiActionState("Loading");
    try {
      await api.registerGGUFModel({
        provider_id: aiProviders[0]?.id ?? null,
        model_id: aiModelId,
        repo_id: aiRepoId,
        filename: aiFilename,
        revision: aiRevision,
        tasks: [aiTask],
      });
      await refreshAI();
      setNotice("Model GGUF dodano do katalogu. Pobieranie pozostaje jawne i uruchamiane osobnym przyciskiem.");
    } catch (error) {
      setAiActionState("Error");
      setNotice("Nie udało się dodać modelu GGUF: " + getErrorMessage(error));
    }
  }

  async function handleDownloadGGUF(model: GGUFModel): Promise<void> {
    setAiActionState("Loading");
    try {
      await api.downloadGGUFModel(model.id);
      await refreshAI();
      setNotice("Model GGUF pobrany i zweryfikowany przez backend.");
    } catch (error) {
      setAiActionState("Error");
      setNotice("Pobieranie GGUF nie powiodło się: " + getErrorMessage(error));
    }
  }

  async function handleUploadGGUF(event: FormEvent): Promise<void> {
    event.preventDefault();
    const form = event.currentTarget as HTMLFormElement;
    const input = form.elements.namedItem("ggufFile") as HTMLInputElement | null;
    const file = input?.files?.[0];
    if (!file || !aiUploadModelId) {
      setNotice("Wybierz plik GGUF i model docelowy.");
      return;
    }
    setAiActionState("Loading");
    try {
      await api.uploadGGUFModel(aiUploadModelId, file);
      await refreshAI();
      setNotice("Lokalny plik GGUF zapisano atomowo i zweryfikowano SHA-256.");
      form.reset();
    } catch (error) {
      setAiActionState("Error");
      setNotice("Upload GGUF nie powiódł się: " + getErrorMessage(error));
    }
  }

  async function handleAIChat(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!aiPrompt.trim()) return;
    setAiActionState("Loading");
    try {
      const selected = aiModels.find((model) => model.id === aiUploadModelId && model.status === "READY") ?? aiModels.find((model) => model.status === "READY");
      const result = await api.chatWithAIAgent(aiTask || "general", aiPrompt.trim(), selected?.id);
      setAiAnswer(result.content);
      setAiActionState("Success");
    } catch (error) {
      setAiActionState("Error");
      setNotice("Agent AI nie odpowiedział: " + getErrorMessage(error));
    }
  }

  return (
    <main className="layout">
      <audio ref={audioRef} autoPlay aria-label="Dźwięk połączenia" />
      <header className="topbar">
        <div>
          <strong>PL Telco Gateway</strong>{" "}
          <span style={{ color: "var(--muted)", fontSize: 12 }}>
            SMS 2-Way · DLR · Pula +48 · WebRTC/SIP
          </span>
          <div className="meta">{describeWebSocketState(webSocketState)}</div>
        </div>
        <nav className="tabs" aria-label="Sekcje aplikacji">
          <button type="button" className={tab === "sms" ? "primary" : ""} onClick={() => setTab("sms")}>
            Skrzynka SMS 2-Way
          </button>
          <button type="button" className={tab === "pool" ? "primary" : ""} onClick={() => setTab("pool")}>
            Pula numerów ({numbers.length})
          </button>
          <button type="button" className={tab === "voice" ? "primary" : ""} onClick={() => setTab("voice")}>
            Softphone &amp; CDR ({phoneState})
          </button>
          <button type="button" className={tab === "gowm" ? "primary" : ""} onClick={() => setTab("gowm")}>
            GOWM-X / Virtual Phone
          </button>
          <button type="button" className={tab === "ai" ? "primary" : ""} onClick={() => { setTab("ai"); if (apiKey) void refreshAI(); }}>
            AI / GGUF / Routing
          </button>
        </nav>
      </header>

      <section className="panel auth" aria-label="Uwierzytelnianie API">
        <label htmlFor="apiKey">Klucz API operatora</label>
        <div className="row">
          <input
            id="apiKey"
            type="password"
            value={apiKey}
            onChange={(event) => handleStoreApiKey(event.target.value)}
            disabled={voiceMode !== null || phoneState !== "OFFLINE" || phoneActionState === "Loading" || pendingSmsSubmission !== null}
            autoComplete="off"
            spellCheck={false}
            placeholder="Wprowadź klucz API"
          />
          <button
            type="button"
            className="secondary"
            onClick={() => void loadAll()}
            disabled={!apiKey || loadState === "Loading"}
          >
            Odśwież
          </button>
        </div>
        <small>Klucz jest przechowywany wyłącznie w sessionStorage bieżącej karty. Nie umieszczaj go w VITE_* ani w obrazie Docker.</small>
      </section>

      {notice && (
        <div
          className="card"
          role="status"
          aria-live="polite"
          style={{ marginBottom: 14, borderColor: "#93c5fd", background: "#eff6ff", fontSize: 13 }}
        >
          {notice}
          <button type="button" className="secondary" style={{ float: "right", marginTop: 0 }} onClick={() => setNotice("")}>
            Zamknij
          </button>
        </div>
      )}

      {!apiKey && (
        <section className="card notice">
          <h2>Wymagane uwierzytelnienie</h2>
          <p>Wprowadź klucz API operatora, aby pobierać wątki, numery, CDR i używać WebSocket.</p>
        </section>
      )}

      {tab === "gowm" && (
        <section className="gowm-panel" aria-label="GOWM-X Virtual Phone">
          <div className="gowm-heading">
            <div>
              <span className="gowm-eyebrow">GLOBAL OMNI-VIRTUAL VOICE &amp; MESSAGING ENGINE</span>
              <h2>Imperial Obsidian &amp; Gold · Virtual Phone</h2>
              <p>Generator vanity, wybór CLI, routing SIP, SMSC/SMPP i reverse-alias są spięte z istniejącą aplikacją Gateway.</p>
            </div>
            <span className="gowm-status">ROOTLESS / SAFE BOUNDARY</span>
          </div>
          <div className="gowm-controls">
            <label>Prefiks / baza numeru<input value={gowmPrefix} onChange={(event) => setGowmPrefix(event.target.value)} /></label>
            <label>Klasa<select value={gowmTier} onChange={(event) => setGowmTier(event.target.value as NumberTier)}>{["PLATINUM", "GOLD", "SILVER", "STANDARD"].map((tier) => <option key={tier}>{tier}</option>)}</select></label>
            <button type="button" className="gowm-action" onClick={() => void handleGowmGenerate()}>Generuj pulę</button>
          </div>
          <div className="gowm-grid">
            {gowmNumbers.map((number) => (
              <article className={"gowm-number" + (number.e164Number === gowmCli ? " selected" : "")} key={number.id}>
                <div><strong>{number.e164Number}</strong><span>{number.alias}</span></div>
                <div className="gowm-meta"><b>{number.tier}</b> · score {number.score}</div>
                <button type="button" onClick={() => { setGowmCli(number.e164Number); setNotice("CLI ustawiony lokalnie: " + number.e164Number + ". Rzeczywiste użycie wymaga zweryfikowanego numeru operatora."); }}>Ustaw CLI</button>
              </article>
            ))}
          </div>
          <div className="gowm-boundaries">
            <span>✓ SIP routing / proxy policy</span><span>✓ SMPP v3.4 boundary</span><span>✓ RTP/SRTP replay guard</span><span>✓ DTMF masking</span><span>CATALOG-ONLY: PQC, XDP, operator PSTN</span>
          </div>
        </section>
      )}

      {tab === "ai" && (
        <>
          <section className="panel">
            <h2>AI Control Plane</h2>
            <p className="muted">Klucze dostawców są szyfrowane w backendzie. Frontend nie zapisuje ich w sessionStorage ani VITE_*.</p>
            <form onSubmit={(event) => void handleCreateAIProvider(event)}>
              <div className="grid two">
                <label>Provider key<input value={aiProviderKey} onChange={(event) => setAiProviderKey(event.target.value)} placeholder="openai / huggingface / local" required /></label>
                <label>Nazwa<input value={aiProviderName} onChange={(event) => setAiProviderName(event.target.value)} placeholder="Mój provider" required /></label>
                <label>Base URL<input value={aiProviderUrl} onChange={(event) => setAiProviderUrl(event.target.value)} required /></label>
                <label>Źródło Knowledge and Graph<input value={aiProviderSource} onChange={(event) => setAiProviderSource(event.target.value)} /></label>
                <label>Klucz API<input type="password" value={aiProviderSecret} onChange={(event) => setAiProviderSecret(event.target.value)} autoComplete="off" required /></label>
              </div>
              <button type="submit" className="primary" disabled={!apiKey || aiActionState === "Loading"}>Zapisz klucz dostawcy</button>
              <button type="button" className="secondary" onClick={() => void refreshAI()} disabled={!apiKey || aiActionState === "Loading"}>Odśwież katalog</button>
            </form>
          </section>
          <section className="panel">
            <h2>Katalog GGUF / Hugging Face</h2>
            <form onSubmit={(event) => void handleRegisterGGUF(event)}>
              <div className="grid two">
                <label>Model ID<input value={aiModelId} onChange={(event) => setAiModelId(event.target.value)} placeholder="qwen2.5-7b-instruct-q4" required /></label>
                <label>HF repo<input value={aiRepoId} onChange={(event) => setAiRepoId(event.target.value)} placeholder="TheBloke/Model-GGUF" required /></label>
                <label>Plik GGUF<input value={aiFilename} onChange={(event) => setAiFilename(event.target.value)} placeholder="model.Q4_K_M.gguf" required /></label>
                <label>Revision<input value={aiRevision} onChange={(event) => setAiRevision(event.target.value)} required /></label>
                <label>Zadanie<input value={aiTask} onChange={(event) => setAiTask(event.target.value)} required /></label>
              </div>
              <button type="submit" className="primary" disabled={!apiKey || aiActionState === "Loading"}>Dodaj model do katalogu</button>
            </form>
            <div className="table-wrap">
              <table><thead><tr><th>Model</th><th>Repo</th><th>Status</th><th>Akcja</th></tr></thead><tbody>
                {aiModels.map((model) => <tr key={model.id}><td>{model.model_id}</td><td>{model.repo_id}/{model.filename}</td><td>{model.status}</td><td><button type="button" onClick={() => void handleDownloadGGUF(model)} disabled={model.status === "READY" || aiActionState === "Loading"}>Pobierz GGUF</button></td></tr>)}
                {aiModels.length === 0 && <tr><td colSpan={4}>Katalog jest pusty.</td></tr>}
              </tbody></table>
            </div>
            <form onSubmit={(event) => void handleUploadGGUF(event)}>
              <div className="grid">
                <label>Model docelowy<select value={aiUploadModelId} onChange={(event) => setAiUploadModelId(event.target.value)} required><option value="">Wybierz model</option>{aiModels.map((model) => <option key={model.id} value={model.id}>{model.model_id}</option>)}</select></label>
                <label>Plik lokalny GGUF<input name="ggufFile" type="file" accept=".gguf,application/octet-stream" required /></label>
              </div>
              <button type="submit" className="secondary" disabled={!apiKey || aiActionState === "Loading"}>Wgraj lokalny GGUF</button>
            </form>
            <form onSubmit={(event) => void handleAIChat(event)}>
              <label>Agent AI — zadanie<textarea value={aiPrompt} onChange={(event) => setAiPrompt(event.target.value)} placeholder="Napisz polecenie dla agenta..." rows={4} required /></label>
              <button type="submit" className="primary" disabled={!apiKey || aiActionState === "Loading" || !aiModels.some((model) => model.status === "READY")}>Wyślij do agenta</button>
            </form>
            {aiAnswer && <article className="card" aria-live="polite"><strong>Odpowiedź agenta</strong><p style={{ whiteSpace: "pre-wrap" }}>{aiAnswer}</p></article>}
          </section>
        </>
      )}

      {tab === "sms" && (
        <section className="grid-2">
          <aside className="card">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <h3 style={{ marginTop: 0 }}>Konwersacje (Sticky Sender)</h3>
              <span className="badge badge-ENROUTE">{threads.length}</span>
            </div>
            {threads.length === 0 && (
              <p style={{ color: "var(--muted)", fontSize: 13 }}>
                {apiKey ? "Brak wątków. Wyślij pierwszy SMS." : "Po uwierzytelnieniu pojawią się tutaj wątki."}
              </p>
            )}
            {threads.map((thread) => (
              <button
                type="button"
                key={thread.remote_e164}
                className={"thread-item" + (selectedRemote === thread.remote_e164 ? " selected" : "")}
                style={{ width: "100%", textAlign: "left", background: "transparent", border: 0 }}
                onClick={() => void loadThreadMessages(thread.remote_e164)}
              >
                <div className="row" style={{ justifyContent: "space-between" }}>
                  <strong>{thread.remote_e164}</strong>
                  <span className={"badge badge-" + thread.last_status}>{thread.last_status}</span>
                </div>
                <div style={{ fontSize: 11, color: "var(--muted)" }}>
                  Nasz numer: {thread.sticky_number ?? "brak przypisania"}
                </div>
                <div style={{ fontSize: 12, marginTop: 4, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                  {thread.last_direction === "MO" ? "← " : "→ "}
                  {thread.last_body}
                </div>
                <div className="meta">{formatDate(thread.last_at)}</div>
              </button>
            ))}
          </aside>

          <section className="card">
            <div className="row" style={{ justifyContent: "space-between", marginBottom: 10, flexWrap: "wrap" }}>
              <h3 style={{ margin: 0 }}>Wątek: {selectedRemote || "Nowa wiadomość"}</h3>
              {selectedRemote && (
                <div className="row" style={{ flexWrap: "wrap" }}>
                  <button type="button" onClick={() => void handleSimulateMo()} disabled={!apiKey || smsMoNumbers.length === 0}>
                    Symuluj MO
                  </button>
                  <button
                    type="button"
                    disabled={!threads.find((thread) => thread.remote_e164 === selectedRemote)?.sticky_number_id}
                    onClick={() => {
                      const thread = threads.find((item) => item.remote_e164 === selectedRemote);
                      if (thread) {
                        void handleRotateThread(thread);
                      }
                    }}
                  >
                    Wymień numer
                  </button>
                </div>
              )}
            </div>

            <div className="msg-list" aria-live="polite">
              {messages.length === 0 && (
                <p className="muted" style={{ fontSize: 13 }}>
                  {selectedRemote ? "Brak wiadomości w tym wątku." : "Wybierz rozmowę lub rozpocznij nową."}
                </p>
              )}
              {messages.map((message) => (
                <article key={message.id} className={"msg " + message.direction}>
                  <div>{message.body}</div>
                  <div className="msg-meta">
                    <span>{message.direction === "MT" ? "Z: " : "Na: "}{message.pool_number}</span>
                    <span>{message.encoding} ({message.parts_count} seg.)</span>
                    <span className={"badge badge-" + message.agg_status}>{message.agg_status}</span>
                    <span>{formatDate(message.created_at)}</span>
                  </div>
                </article>
              ))}
            </div>

            <form onSubmit={handleSendSms} style={{ marginTop: 12, display: "flex", flexDirection: "column", gap: 8 }}>
              <label htmlFor="smsTo">Odbiorca (+48)</label>
              <div className="row" style={{ alignItems: "stretch", flexWrap: "wrap" }}>
                <input
                  id="smsTo"
                  inputMode="tel"
                  value={pendingSmsSubmission?.payload?.to ?? pendingSmsSubmission?.metadata.to ?? toInput}
                  onChange={(event) => setToInput(event.target.value)}
                  disabled={smsControlsLocked}
                  placeholder="+48500100200 lub 9 cyfr"
                  required
                />
                <select
                  aria-label="Strategia wyboru numeru nadawczego"
                  value={displayedPoolStrategy}
                  onChange={(event) => setStrategy(event.target.value as typeof strategy)}
                  disabled={smsControlsLocked}
                >
                  <option value="sticky">Sticky Sender</option>
                  <option value="round_robin">Round-Robin</option>
                  <option value="pinned_number_id">Konkretny numer</option>
                </select>
                {displayedPoolStrategy === "pinned_number_id" && (
                  <select
                    aria-label="Numer nadawczy"
                    value={displayedPinnedNumberId}
                    onChange={(event) => setPinnedNumberId(event.target.value)}
                    disabled={smsControlsLocked}
                    required
                  >
                    <option value="">Wybierz numer…</option>
                    {pendingSmsSubmission?.metadata.pinnedNumberId &&
                      !activeNumbers.some((number) => number.id === pendingSmsSubmission.metadata.pinnedNumberId) && (
                        <option value={pendingSmsSubmission.metadata.pinnedNumberId}>
                          Pierwotny numer nadawczy ({pendingSmsSubmission.metadata.pinnedNumberId})
                        </option>
                      )}
                    {activeNumbers.filter((number) => number.capabilities.sms_mt && number.verified_at).map((number) => (
                      <option key={number.id} value={number.id}>{number.e164_number}</option>
                    ))}
                  </select>
                )}
              </div>

              <label htmlFor="smsPurpose">Rodzaj wiadomości</label>
              <select
                id="smsPurpose"
                value={displayedSmsPurpose}
                onChange={(event) => setSmsPurpose(event.target.value as SmsPurpose)}
                disabled={smsControlsLocked}
              >
                <option value="SERVICE">Usługowa</option>
                <option value="MARKETING">Marketingowa — wymaga aktywnej zgody</option>
              </select>

              <label htmlFor="smsBody">Treść SMS</label>
              <textarea
                id="smsBody"
                rows={4}
                maxLength={MAX_SMS_LENGTH}
                value={pendingSmsSubmission?.payload?.body ?? smsBody}
                onChange={(event) => setSmsBody(event.target.value)}
                disabled={smsBodyLocked}
                placeholder="Treść wiadomości (maksymalnie 1530 jednostek UTF-16)"
                required
              />

              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", fontSize: 12, color: "var(--muted)" }}>
                <label className="row" style={{ width: "auto" }}>
                  <input
                    type="checkbox"
                    style={{ width: "auto" }}
                    checked={displayedStripPolish}
                    onChange={(event) => setStripPolish(event.target.checked)}
                    disabled={smsControlsLocked}
                  />
                  Usuń polskie znaki
                </label>
                <span>
                  Szacunek: {segmentEstimate.encoding}{displayedStripPolish ? " po transliteracji" : ""} ·
                  {segmentEstimate.units} jednostek · {segmentEstimate.parts} segment(y)
                </span>
                <button type="submit" className="primary" disabled={!canSendSms || !smsBody.trim()}>
                  {loadState === "Loading"
                    ? "Wysyłanie…"
                    : pendingSmsSubmission
                      ? smsRetryNeedsRestore
                        ? "Odtwórz dane i ponów"
                        : "Ponów tę samą wysyłkę"
                      : "Wyślij SMS"}
                </button>
              </div>
              {smsExceedsSegmentLimit && (
                <small role="alert" style={{ color: "var(--danger)" }}>
                  Wiadomość przekracza limit bezpieczeństwa bramki ({MAX_SMS_PARTS} segmentów). Skróć treść lub włącz transliterację.
                </small>
              )}
              {pendingSmsSubmission && (
                <small role="alert" style={{ color: "var(--warn)" }}>
                  Wynik poprzedniej wysyłki jest nierozstrzygnięty. Idempotency-Key jest zachowany w tej karcie; po odświeżeniu odtwórz identyczne dane, aby ponowić to samo żądanie.
                </small>
              )}
            </form>
          </section>
        </section>
      )}

      {tab === "pool" && (
        <section className="card">
          <h3 style={{ marginTop: 0 }}>Pula numerów (+48)</h3>
          <p className="muted" style={{ fontSize: 13 }}>
            Nowe numery są dodawane w QUARANTINE i bez aktywnych capabilities. Aktywacja wymaga niezależnego potwierdzenia własności operatora.
          </p>
          <form onSubmit={handleAddNumber} className="panel" style={{ marginBottom: 14 }}>
            <div className="grid">
              <div>
                <label htmlFor="newE164">Numer E.164</label>
                <input
                  id="newE164"
                  value={newE164}
                  onChange={(event) => setNewE164(event.target.value)}
                  placeholder="+48500100200"
                  required
                />
              </div>
              <div>
                <label htmlFor="newCarrier">Identyfikator operatora</label>
                <input
                  id="newCarrier"
                  value={newCarrier}
                  onChange={(event) => setNewCarrier(event.target.value)}
                  placeholder="carrier_id"
                  required
                />
              </div>
              <div>
                <label htmlFor="newSmppCid">SMPP connector ID</label>
                <input
                  id="newSmppCid"
                  value={newSmppCid}
                  onChange={(event) => setNewSmppCid(event.target.value)}
                  placeholder="Opcjonalny, wymagany dla SMS-MT/MO"
                />
              </div>
              <div>
                <label htmlFor="newSipTrunkId">SIP trunk ID</label>
                <input
                  id="newSipTrunkId"
                  value={newSipTrunkId}
                  onChange={(event) => setNewSipTrunkId(event.target.value)}
                  placeholder="Opcjonalny, wymagany dla Voice"
                />
              </div>
              <div>
                <label htmlFor="newDailyCap">Dzienny limit SMS</label>
                <input
                  id="newDailyCap"
                  type="number"
                  min={10}
                  max={500000}
                  value={newDailyCap}
                  onChange={(event) => setNewDailyCap(event.target.value)}
                  required
                />
              </div>
            </div>
            <div className="row" style={{ flexWrap: "wrap", marginTop: 10 }}>
              {([
                ["sms_mt", "SMS MT"],
                ["sms_mo", "SMS MO"],
                ["voice_out", "Voice-out"],
                ["voice_in", "Voice-in"],
              ] as const).map(([key, label]) => (
                <label key={key} className="row" style={{ width: "auto" }}>
                  <input
                    type="checkbox"
                    style={{ width: "auto" }}
                    checked={newCapabilities[key]}
                    onChange={(event) => setNewCapabilities((current) => ({
                      ...current,
                      [key]: event.target.checked,
                    }))}
                  />
                  {label}
                </label>
              ))}
              <button type="submit" className="primary" disabled={!apiKey || poolActionId === "add"}>
                {poolActionId === "add" ? "Dodawanie…" : "Dodaj numer"}
              </button>
            </div>
            <small>
              Capabilities są jedynie konfiguracją żądaną. Numer pozostaje w QUARANTINE do potwierdzenia własności operatora.
            </small>
          </form>

          <div style={{ overflowX: "auto" }}>
            <table>
              <thead>
                <tr>
                  <th>Numer E.164</th>
                  <th>Operator / konektory</th>
                  <th>Status</th>
                  <th>Własność</th>
                  <th>Capabilities</th>
                  <th>Zdrowie DLR</th>
                  <th>Limit dzienny</th>
                  <th>Akcje</th>
                </tr>
              </thead>
              <tbody>
                {numbers.map((number) => {
                  const verified = number.verified_at !== null;
                  return (
                    <tr key={number.id}>
                      <td><strong>{number.e164_number}</strong></td>
                      <td>
                        {number.carrier_id}
                        <div className="meta">SMPP: {number.smpp_cid ?? "—"} · SIP: {number.sip_trunk_id ?? "—"}</div>
                      </td>
                      <td><span className={"badge badge-" + number.status}>{number.status}</span></td>
                      <td>
                        {verified ? "Zweryfikowany" : "Niezweryfikowany"}
                        <div className="meta">{formatDate(number.verified_at)}</div>
                      </td>
                      <td>
                        SMS-MT: {number.capabilities.sms_mt ? "tak" : "nie"}<br />
                        SMS-MO: {number.capabilities.sms_mo ? "tak" : "nie"}<br />
                        Voice-out: {number.capabilities.voice_out ? "tak" : "nie"}<br />
                        Voice-in: {number.capabilities.voice_in ? "tak" : "nie"}
                      </td>
                      <td>{number.dlr_health_pct.toFixed(1)}%</td>
                      <td>{number.daily_sms_sent} / {number.daily_sms_cap}</td>
                      <td>
                        {number.status === "ACTIVE" ? (
                          <button
                            type="button"
                            className="danger"
                            disabled={poolActionId === number.id}
                            onClick={() => void handleQuarantineNumber(number)}
                          >
                            Kwarantanna + rotacja
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={!verified || poolActionId === number.id}
                            title={!verified ? "Aktywacja wymaga potwierdzenia własności operatora." : "Aktywuj zweryfikowany numer"}
                            onClick={() => void handleActivateNumber(number)}
                          >
                            Aktywuj
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
                {numbers.length === 0 && (
                  <tr><td colSpan={8} className="muted">Brak numerów w puli.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === "voice" && (
        <section className="grid-2">
          <div className="card">
            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
              <h3 style={{ marginTop: 0 }}>WebRTC Softphone (SIP.js)</h3>
              <span className={"badge badge-" + (voiceMode === "SIMULATOR" ? "ENROUTE" : phoneState === "IN_CALL" ? "ACTIVE" : phoneState === "OFFLINE" ? "DISABLED" : "ENROUTE")}>
                {voiceMode === "SIMULATOR" ? "SIMULATOR" : phoneState}
              </span>
            </div>
            <div className="row" style={{ marginBottom: 10, flexWrap: "wrap" }}>
              {voiceMode === "SIMULATOR" ? (
                <button type="button" className="danger" onClick={() => void handleUnregister()}>
                  Wyłącz symulator
                </button>
              ) : voiceMode === "ESL" ? (
                <>
                  {phoneState === "OFFLINE" && (
                    <button
                      type="button"
                      className="primary"
                      onClick={() => void handleRegisterSoftphone()}
                      disabled={!apiKey || phoneActionState === "Loading"}
                    >
                      {phoneActionState === "Loading" ? "Łączenie…" : "Ponów rejestrację SIP"}
                    </button>
                  )}
                  <button type="button" className="danger" onClick={() => void handleUnregister()}>
                    Zamknij tryb ESL
                  </button>
                </>
              ) : (
                <button type="button" className="primary" onClick={() => void handleRegisterSoftphone()} disabled={!apiKey || phoneActionState === "Loading"}>
                  {phoneActionState === "Loading" ? "Łączenie…" : "Pobierz token / zarejestruj Voice"}
                </button>
              )}
              <small>{phoneState === "CALLING" ? "Oczekiwanie na INVITE agenta z FreeSWITCH." : describeWebSocketState(webSocketState)}</small>
            </div>

            <label htmlFor="voiceClip">Zweryfikowany CLI (z tokenu backendu)</label>
            <select
              id="voiceClip"
              value={selectedClipId}
              onChange={(event) => setSelectedClipId(event.target.value)}
              disabled={phoneState !== "REGISTERED"}
            >
              <option value="">Wybierz zweryfikowany numer…</option>
              {allowedClips.map((clip) => (
                <option key={clip.id} value={clip.id}>{clip.e164_number}</option>
              ))}
            </select>
            {allowedClips.length === 0 && (
              <p className="muted" style={{ fontSize: 12 }}>
                Backend nie zwrócił aktywnych, zweryfikowanych numerów z capability Voice-out.
              </p>
            )}

            <label htmlFor="callTarget">Numer docelowy (+48)</label>
            <input
              id="callTarget"
              inputMode="tel"
              value={callTarget}
              onChange={(event) => setCallTarget(event.target.value)}
              placeholder="+48600100200"
              disabled={isPhoneBusy}
            />

            <div className="dialpad">
              {["1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#"].map((key) => (
                <button type="button" key={key} onClick={() => handleDtmf(key)}>
                  {key}
                </button>
              ))}
            </div>

            <div className="row" style={{ marginTop: 10, flexWrap: "wrap" }}>
              <button type="button" className="primary" onClick={() => void handleCall()} disabled={!canCall}>
                {phoneActionState === "Loading"
                  ? "Inicjowanie…"
                  : voiceMode === "SIMULATOR"
                    ? "Symuluj Click-to-Call"
                    : "Zadzwoń przez Click-to-Call"}
              </button>
              {phoneState === "RINGING" && (
                <>
                  <button type="button" className="primary" onClick={() => void handleAnswer()}>
                    Odbierz {incomingCaller ? "(" + incomingCaller + ")" : ""}
                  </button>
                  <button type="button" className="danger" onClick={() => void handleHangup()}>
                    Odrzuć
                  </button>
                </>
              )}
              {phoneState === "IN_CALL" && (
                <>
                  <button type="button" onClick={handleToggleMute}>
                    {isMuted ? "Odcisz mikrofon" : "Wycisz mikrofon"}
                  </button>
                  <button type="button" className="danger" onClick={() => void handleHangup()}>
                    Rozłącz rozmowę
                  </button>
                </>
              )}
            </div>
            {hasPendingCall && (
              <p className="muted" role="status" style={{ fontSize: 12 }}>
                Wynik inicjacji może być niejednoznaczny. Nie ponawiaj połączenia przed sprawdzeniem CDR.
              </p>
            )}
            <p className="meta">
              {voiceMode === "SIMULATOR"
                ? "Symulator tworzy CDR bez rzeczywistego sygnalizowania SIP lub terminacji MNO. "
                : "Tryb ESL wymaga rejestracji agenta SIP przez WSS. "}
              Nagrywanie rozmów jest wyłączone. Połączenia wychodzące są inicjowane przez backend; przeglądarka nie ustawia samodzielnie CLI.
            </p>
          </div>

          <div className="card">
            <h3 style={{ marginTop: 0 }}>Rejestr połączeń (CDR)</h3>
            <div style={{ overflowX: "auto" }}>
              <table>
                <thead>
                  <tr>
                    <th>Kierunek</th>
                    <th>CLIP</th>
                    <th>Odbiorca</th>
                    <th>Stan</th>
                    <th>Czas (s)</th>
                    <th>Podstawa</th>
                    <th>Data</th>
                  </tr>
                </thead>
                <tbody>
                  {cdrs.map((cdr) => (
                    <tr key={cdr.call_uuid}>
                      <td>{cdr.direction}</td>
                      <td><strong>{cdr.caller_e164}</strong></td>
                      <td>{cdr.callee_e164}</td>
                      <td>
                        <span className={"badge badge-" + cdr.origination_status}>{cdr.origination_status}</span>
                        {cdr.sip_hangup_code !== null && <div className="meta">SIP {cdr.sip_hangup_code}</div>}
                      </td>
                      <td>{formatBillsec(cdr.billsec)}</td>
                      <td>{cdr.consent_basis ?? "—"}</td>
                      <td>{formatDate(cdr.started_at)}</td>
                    </tr>
                  ))}
                  {cdrs.length === 0 && (
                    <tr><td colSpan={7} className="muted">Brak wpisów CDR.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
            <button type="button" className="secondary" onClick={() => void loadAll()} disabled={!apiKey || loadState === "Loading"}>
              Odśwież CDR
            </button>
          </div>
        </section>
      )}

      <footer>
        PL Telco Gateway · UI {loadState} · {describeWebSocketState(webSocketState)}
      </footer>
    </main>
  );
}
