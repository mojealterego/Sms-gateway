const API_BASE = normalizeBaseUrl(
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000",
  ["http:", "https:"],
);

const WS_BASE = normalizeBaseUrl(
  import.meta.env.VITE_WS_BASE_URL || httpToWebSocketBase(API_BASE),
  ["ws:", "wss:"],
);

const DEFAULT_TIMEOUT_MS = 15_000;

export type SmsPurpose = "SERVICE" | "MARKETING";
export type PoolStrategy = "sticky" | "pinned_number_id" | "round_robin";
export type NumberStatus = "ACTIVE" | "QUARANTINE" | "DISABLED";
export type SmsEncoding = "GSM7" | "UCS2";

export interface AIProvider {
  id: string;
  provider_key: string;
  display_name: string;
  base_url: string;
  source_repository: string | null;
  capabilities: string[];
  key_fingerprint: string;
  enabled: boolean;
  created_at: string;
}

export interface GGUFModel {
  id: string;
  provider_id: string | null;
  model_id: string;
  repo_id: string;
  filename: string;
  revision: string;
  format: "GGUF";
  tasks: string[];
  priority: number;
  expected_sha256: string | null;
  actual_sha256: string | null;
  size_bytes: number | null;
  status: "CATALOG" | "DOWNLOADING" | "READY" | "FAILED";
  local_path: string | null;
  created_at: string;
}

export interface SendSmsResponse {
  message_id: string;
  thread_id: string;
  from: string;
  encoding: SmsEncoding;
  parts_count: number;
  status: string;
}

export interface ThreadSummary {
  remote_e164: string;
  thread_id: string;
  last_message_id: string;
  last_body: string;
  last_direction: "MT" | "MO";
  last_status: string;
  last_at: string;
  sticky_number: string | null;
  sticky_number_id: string | null;
}

export interface SmsMessageItem {
  id: string;
  thread_id: string;
  direction: "MT" | "MO";
  remote_e164: string;
  pool_number: string;
  body: string;
  encoding: SmsEncoding;
  parts_count: number;
  agg_status: string;
  created_at: string;
  finalized_at: string | null;
}

export interface SmsPartDlr {
  part_seq: number;
  carrier_id: string;
  jasmin_msg_id: string | null;
  smsc_msg_id: string | null;
  dlr_state: string;
  network_err: string | null;
  submitted_at: string;
  done_at: string | null;
}

export interface SmsStatusMessage {
  id: string;
  thread_id: string;
  direction: "MT" | "MO";
  from_number: string;
  remote_e164: string;
  body: string;
  encoding: SmsEncoding;
  parts_count: number;
  agg_status: string;
  created_at: string;
  finalized_at: string | null;
}

export interface SmsStatusResponse {
  message: SmsStatusMessage;
  parts: SmsPartDlr[];
}

export interface NumberCapabilities {
  sms_mt: boolean;
  sms_mo: boolean;
  voice_out: boolean;
  voice_in: boolean;
}

export interface PoolNumber {
  id: string;
  e164_number: string;
  carrier_id: string;
  smpp_cid: string | null;
  sip_trunk_id: string | null;
  capabilities: NumberCapabilities;
  status: NumberStatus;
  dlr_health_pct: number;
  daily_sms_cap: number;
  daily_sms_sent: number;
  verified_at: string | null;
  verification_reference: string | null;
}

export interface AddNumberPayload {
  e164_number: string;
  carrier_id: string;
  daily_sms_cap?: number;
  smpp_cid?: string | null;
  sip_trunk_id?: string | null;
  capabilities?: Partial<NumberCapabilities>;
}

export interface RotateNumberResponse {
  recipient: string | null;
  previous_number_id: string;
  number_id: string;
  from: string;
  routes_moved: number;
  quarantined_previous: boolean;
}

export interface SimulateMoResponse {
  message_id: string;
  thread_id: string;
  remote_e164: string;
  pool_number: string;
  body: string;
  encoding: SmsEncoding;
  parts_count: number;
  direction: "MO";
  agg_status: "RECEIVED";
  opted_out: boolean;
}

export interface WebRtcClip {
  id: string;
  e164_number: string;
}

export interface WebRtcTurn {
  urls: string[];
  username: string;
  credential: string;
}

export interface WebRtcToken {
  wss_url: string;
  sip_uri: string;
  authorization_username: string;
  ephemeral_password: string;
  turn_urls: string[];
  turn_username: string;
  turn_credential: string;
  ttl_seconds: number;
  allowed_clips: WebRtcClip[];
  token: string;
  expires_at: string;
  sip_wss_url: string;
  mode: "simulator" | "esl";
  turn: WebRtcTurn;
}

export interface VoiceCallAccepted {
  call_uuid: string;
  provider_reference: string;
  status: "ACCEPTED";
  direction: "OUTBOUND";
  caller_e164: string;
  callee_e164: string;
  from: string;
  to: string;
}

export interface VoiceCdr {
  call_uuid: string;
  direction: "OUTBOUND" | "INBOUND";
  origination_status: "ORIGINATING" | "ACCEPTED" | "FAILED" | "UNKNOWN";
  caller_e164: string;
  callee_e164: string;
  sip_hangup_code: number | null;
  billsec: number | null;
  recording_uri: string | null;
  consent_basis: string | null;
  started_at: string;
  ended_at: string | null;
}

export interface ConsentCreatePayload {
  recipient_e164: string;
  purpose: "MARKETING" | "SERVICE" | "VOICE_RECORDING";
  legal_basis: string;
  source: string;
  evidence_reference?: string | null;
}

export interface ConsentWithdrawalPayload {
  recipient_e164: string;
  purpose: "MARKETING" | "SERVICE" | "VOICE_RECORDING";
  source: string;
  evidence_reference?: string | null;
}

export interface ConsentHistoryEvent {
  id: string;
  purpose: "MARKETING" | "SERVICE" | "VOICE_RECORDING";
  event_type: "GRANTED" | "WITHDRAWN";
  legal_basis: string | null;
  source: string;
  evidence_reference: string | null;
  occurred_at: string;
}

export type VirtualNumberTier = "FREE" | "GOLD" | "PLATINUM";
export type VirtualCallState = "IDLE" | "DIALING" | "RINGING" | "ACTIVE" | "DISCONNECTED";

export interface VirtualNumberCandidate {
  alias: string;
  tier: VirtualNumberTier;
  score: number;
  e164: string;
  status: "CANDIDATE_UNVERIFIED";
}

export interface VirtualPhoneProxySession {
  session_id: string;
  caller_uri: string;
  callee_e164: string;
  virtual_proxy_did: string;
  owner_id: string;
  expires_at: number;
  status: "ACTIVE" | "EXPIRED" | "DISCONNECTED";
}

export interface CommunicationProfile {
  key: string;
  family: string;
  standards: string[];
  mode: "active" | "simulator" | "catalog-only";
  purpose: string;
  required_components: string[];
  safety_boundary: string;
}

export interface GatewayEvent {
  type: string;
  [key: string]: unknown;
}

export interface ApiClientOptions {
  apiBase?: string;
  wsBase?: string;
  timeoutMs?: number;
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly payload: unknown;

  constructor(message: string, status: number, payload?: unknown) {
    super(message);
    this.name = "ApiClientError";
    this.status = status;
    this.payload = payload;
  }
}

function normalizeBaseUrl(value: string, allowedProtocols: readonly string[]): string {
  const trimmed = value.trim();
  if (!trimmed) {
    throw new Error("Adres API/WebSocket nie może być pusty.");
  }

  const url = new URL(trimmed);
  if (!allowedProtocols.includes(url.protocol)) {
    throw new Error("Nieobsługiwany protokół adresu API/WebSocket.");
  }

  if (url.username || url.password || url.search || url.hash) {
    throw new Error("Adres API/WebSocket nie może zawierać danych logowania, query ani fragmentu.");
  }

  return url.toString().replace(/\/+$/, "");
}

function httpToWebSocketBase(apiBase: string): string {
  const url = new URL(apiBase);
  if (url.protocol === "https:") {
    url.protocol = "wss:";
  } else if (url.protocol === "http:") {
    url.protocol = "ws:";
  } else {
    throw new Error("VITE_API_BASE_URL musi używać HTTP lub HTTPS.");
  }
  return url.toString().replace(/\/+$/, "");
}

function createIdempotencyKey(): string {
  if (typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }

  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;

  const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, "0"));
  return [
    hex.slice(0, 4).join(""),
    hex.slice(4, 6).join(""),
    hex.slice(6, 8).join(""),
    hex.slice(8, 10).join(""),
    hex.slice(10, 16).join(""),
  ].join("-");
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function formatApiError(payload: unknown, fallback: string): string {
  if (!isRecord(payload)) {
    return fallback;
  }

  const detail = payload.detail;
  if (typeof detail === "string" && detail.trim()) {
    return detail;
  }

  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (!isRecord(item) || typeof item.msg !== "string") {
          return null;
        }
        const location = Array.isArray(item.loc)
          ? item.loc.filter((part): part is string | number => typeof part === "string" || typeof part === "number").join(".")
          : "";
        return location ? location + ": " + item.msg : item.msg;
      })
      .filter((item): item is string => item !== null);

    if (messages.length > 0) {
      return messages.join("; ");
    }
  }

  if (typeof payload.message === "string" && payload.message.trim()) {
    return payload.message;
  }

  return fallback;
}

async function parseResponse(response: Response): Promise<unknown> {
  if (response.status === 204) {
    return undefined;
  }

  const text = await response.text();
  if (!text) {
    return undefined;
  }

  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json") || contentType.includes("+json")) {
    try {
      return JSON.parse(text) as unknown;
    } catch {
      throw new ApiClientError("Serwer zwrócił niepoprawny JSON.", response.status);
    }
  }

  return text;
}

export class ApiClient {
  private readonly apiKey: string;
  private readonly apiBase: string;
  private readonly wsBase: string;
  private readonly timeoutMs: number;

  constructor(apiKey: string, options: ApiClientOptions = {}) {
    this.apiKey = apiKey.trim();
    this.apiBase = normalizeBaseUrl(options.apiBase ?? API_BASE, ["http:", "https:"]);
    this.wsBase = normalizeBaseUrl(options.wsBase ?? WS_BASE, ["ws:", "wss:"]);
    this.timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;

    if (!Number.isSafeInteger(this.timeoutMs) || this.timeoutMs < 1_000 || this.timeoutMs > 120_000) {
      throw new RangeError("Timeout API musi mieścić się w zakresie 1000–120000 ms.");
    }
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    if (!this.apiKey) {
      throw new ApiClientError("Wprowadź klucz API operatora.", 401);
    }

    const url = new URL(path.replace(/^\/+/, ""), this.apiBase + "/");
    const headers = new Headers(init.headers);
    headers.set("Authorization", "Bearer " + this.apiKey);
    headers.set("Accept", "application/json");

    if (init.body !== undefined && init.body !== null && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }

    const controller = new AbortController();
    const timeoutHandle = globalThis.setTimeout(
      () => controller.abort(new DOMException("Request timed out", "TimeoutError")),
      this.timeoutMs,
    );

    const externalSignal = init.signal;
    const abortFromCaller = () => controller.abort(externalSignal?.reason);

    if (externalSignal?.aborted) {
      abortFromCaller();
    } else {
      externalSignal?.addEventListener("abort", abortFromCaller, { once: true });
    }

    try {
      const response = await fetch(url, {
        ...init,
        headers,
        signal: controller.signal,
      });
      const payload = await parseResponse(response);

      if (!response.ok) {
        const message = formatApiError(
          payload,
          response.statusText || "Błąd HTTP " + response.status,
        );
        throw new ApiClientError(message, response.status, payload);
      }

      return payload as T;
    } catch (error) {
      if (error instanceof ApiClientError) {
        throw error;
      }

      if (controller.signal.aborted) {
        if (externalSignal?.aborted) {
          throw new ApiClientError("Żądanie zostało przerwane.", 0);
        }
        throw new ApiClientError("Przekroczono limit czasu połączenia z API.", 408);
      }

      if (error instanceof TypeError) {
        throw new ApiClientError("Nie udało się połączyć z API. Sprawdź adres, sieć i konfigurację CORS.", 0);
      }

      throw new ApiClientError(
        error instanceof Error ? error.message : "Nieznany błąd komunikacji z API.",
        0,
      );
    } finally {
      globalThis.clearTimeout(timeoutHandle);
      externalSignal?.removeEventListener("abort", abortFromCaller);
    }
  }

  private jsonBody(value: unknown): string {
    return JSON.stringify(value);
  }

  sendSms(
    to: string,
    body: string,
    purpose: SmsPurpose = "SERVICE",
    options: {
      poolStrategy?: PoolStrategy;
      pinnedNumberId?: string | null;
      stripDiacritics?: boolean;
      idempotencyKey?: string;
    } = {},
  ): Promise<SendSmsResponse> {
    const idempotencyKey = options.idempotencyKey ?? createIdempotencyKey();

    return this.request<SendSmsResponse>("/v1/sms/send", {
      method: "POST",
      headers: {
        "Idempotency-Key": idempotencyKey,
      },
      body: this.jsonBody({
        to,
        body,
        purpose,
        pool_strategy: options.poolStrategy ?? "sticky",
        pinned_number_id: options.pinnedNumberId ?? null,
        strip_diacritics: options.stripDiacritics ?? false,
      }),
    });
  }

  getMessage(messageId: string): Promise<SmsStatusResponse> {
    return this.request<SmsStatusResponse>(
      "/v1/sms/" + encodeURIComponent(messageId),
    );
  }

  listThreads(limit = 100, offset = 0): Promise<ThreadSummary[]> {
    const query = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    return this.request<ThreadSummary[]>("/v1/threads?" + query.toString());
  }

  getMessages(remoteE164: string, limit = 100, offset = 0): Promise<SmsMessageItem[]> {
    const query = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    return this.request<SmsMessageItem[]>(
      "/v1/threads/" + encodeURIComponent(remoteE164) + "/messages?" + query.toString(),
    );
  }

  simulateMo(
    fromE164: string,
    toPoolE164: string,
    content: string,
  ): Promise<SimulateMoResponse> {
    return this.request<SimulateMoResponse>("/v1/dev/simulate-mo", {
      method: "POST",
      body: this.jsonBody({
        from_e164: fromE164,
        to_pool_e164: toPoolE164,
        content,
      }),
    });
  }

  listNumbers(): Promise<PoolNumber[]> {
    return this.request<PoolNumber[]>("/v1/numbers");
  }

  addNumber(payload: AddNumberPayload): Promise<PoolNumber> {
    const capabilities = payload.capabilities ?? {};
    return this.request<PoolNumber>("/v1/numbers", {
      method: "POST",
      body: this.jsonBody({
        e164_number: payload.e164_number,
        carrier_id: payload.carrier_id,
        daily_sms_cap: payload.daily_sms_cap ?? 2_000,
        smpp_cid: payload.smpp_cid ?? null,
        sip_trunk_id: payload.sip_trunk_id ?? null,
        sms_mt: capabilities.sms_mt ?? false,
        sms_mo: capabilities.sms_mo ?? false,
        voice_out: capabilities.voice_out ?? false,
        voice_in: capabilities.voice_in ?? false,
      }),
    });
  }

  setNumberStatus(id: string, status: NumberStatus): Promise<{ id: string; status: NumberStatus }> {
    return this.request<{ id: string; status: NumberStatus }>(
      "/v1/numbers/" + encodeURIComponent(id) + "/status",
      {
        method: "PATCH",
        body: this.jsonBody({ status }),
      },
    );
  }

  rotateNumber(
    id: string,
    recipientE164?: string,
    quarantinePrevious = false,
    newNumberId?: string,
  ): Promise<RotateNumberResponse> {
    return this.request<RotateNumberResponse>(
      "/v1/numbers/" + encodeURIComponent(id) + "/rotate",
      {
        method: "POST",
        body: this.jsonBody({
          new_number_id: newNumberId ?? null,
          quarantine_previous: quarantinePrevious,
          recipient_e164: recipientE164 ?? null,
        }),
      },
    );
  }

  getWebRtcToken(agentId = "agent1001"): Promise<WebRtcToken> {
    return this.request<WebRtcToken>("/v1/voice/webrtc-token", {
      method: "POST",
      body: this.jsonBody({ agent_id: agentId }),
    });
  }

  originateCall(
    fromNumberId: string,
    to: string,
    record = false,
    options: { agentExt?: string; consentBasis?: string | null } = {},
  ): Promise<VoiceCallAccepted> {
    return this.request<VoiceCallAccepted>("/v1/voice/calls", {
      method: "POST",
      body: this.jsonBody({
        from_number_id: fromNumberId,
        to,
        agent_ext: options.agentExt ?? "agent1001",
        consent_basis: options.consentBasis ?? null,
        record,
      }),
    });
  }

  listCdrs(): Promise<VoiceCdr[]> {
    return this.request<VoiceCdr[]>("/v1/voice/cdrs");
  }

  createConsent(payload: ConsentCreatePayload): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>("/v1/consents", {
      method: "POST",
      body: this.jsonBody(payload),
    });
  }

  withdrawConsent(payload: ConsentWithdrawalPayload): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>("/v1/consents/withdraw", {
      method: "POST",
      body: this.jsonBody(payload),
    });
  }

  getConsentHistory(recipientE164: string, limit = 100): Promise<ConsentHistoryEvent[]> {
    const query = new URLSearchParams({ limit: String(limit) });
    return this.request<ConsentHistoryEvent[]>(
      "/v1/consents/" + encodeURIComponent(recipientE164) + "/history?" + query.toString(),
    );
  }

  generateVirtualNumbers(prefix = "+48", count = 8): Promise<{ numbers: VirtualNumberCandidate[]; operator_verified: boolean }> {
    return this.request<{ numbers: VirtualNumberCandidate[]; operator_verified: boolean }>("/v1/virtual-phone/numbers/generate", {
      method: "POST",
      body: this.jsonBody({ prefix, count }),
    });
  }

  generateAdvancedVanityNumbers(prefix = "+48", tier: "PLATINUM" | "GOLD" | "SILVER" | "STANDARD" = "STANDARD", count = 10): Promise<{ numbers: Array<Record<string, unknown>>; ownership_status: string }> {
    return this.request<{ numbers: Array<Record<string, unknown>>; ownership_status: string }>("/v1/virtual-phone/vanity/generate", {
      method: "POST",
      body: this.jsonBody({ prefix, tier, count }),
    });
  }

  resolveEnumRoute(e164: string, domain = "gowm-x.internal"): Promise<{ e164: string; sip_uri: string; public_dns_lookup: boolean }> {
    return this.request<{ e164: string; sip_uri: string; public_dns_lookup: boolean }>("/v1/voice/enum/resolve", {
      method: "POST",
      body: this.jsonBody({ e164, domain }),
    });
  }

  validateVirtualCli(cli: string, attestation = "A"): Promise<Record<string, unknown>> {
    return this.request<Record<string, unknown>>("/v1/virtual-phone/cli/validate", {
      method: "POST",
      body: this.jsonBody({ cli, attestation }),
    });
  }

  createVirtualProxy(payload: {
    caller_uri: string;
    callee_e164: string;
    virtual_proxy_did: string;
    ttl_seconds?: number;
  }): Promise<VirtualPhoneProxySession> {
    return this.request<VirtualPhoneProxySession>("/v1/virtual-phone/proxy-sessions", {
      method: "POST",
      body: this.jsonBody(payload),
    });
  }

  createReverseEmailAlias(contactEmail: string, ownerAlias: string): Promise<{ reverse_alias: string; active: boolean }> {
    return this.request<{ reverse_alias: string; active: boolean }>("/v1/virtual-phone/email/reverse-alias", {
      method: "POST",
      body: this.jsonBody({ contact_email: contactEmail, owner_alias: ownerAlias }),
    });
  }

  resolveReverseEmailAlias(reverseAlias: string): Promise<{ reverse_alias: string; owner_alias: string; contact_email: string; active: boolean }> {
    return this.request<{ reverse_alias: string; owner_alias: string; contact_email: string; active: boolean }>("/v1/virtual-phone/email/resolve-reverse-alias", {
      method: "POST",
      body: this.jsonBody({ reverse_alias: reverseAlias }),
    });
  }

  createVirtualCall(caller: string, calleeAlias: string): Promise<{ call_id: string; state: VirtualCallState }> {
    return this.request<{ call_id: string; state: VirtualCallState }>("/v1/virtual-phone/calls", {
      method: "POST",
      body: this.jsonBody({ caller, callee_alias: calleeAlias }),
    });
  }

  transitionVirtualCall(callId: string, event: "ring" | "answer" | "disconnect"): Promise<{ call_id: string; state: VirtualCallState }> {
    return this.request<{ call_id: string; state: VirtualCallState }>("/v1/virtual-phone/calls/" + encodeURIComponent(callId) + "/transition", {
      method: "POST",
      body: this.jsonBody({ event }),
    });
  }

  listCommunicationProfiles(mode?: CommunicationProfile["mode"]): Promise<{ profiles: CommunicationProfile[] }> {
    const query = mode ? "?mode=" + encodeURIComponent(mode) : "";
    return this.request<{ profiles: CommunicationProfile[] }>("/v1/communication/profiles" + query);
  }

  listAIProviders(): Promise<AIProvider[]> {
    return this.request<AIProvider[]>("/v1/ai/providers");
  }

  createAIProvider(payload: { provider_key: string; display_name: string; base_url: string; api_key: string; source_repository?: string; capabilities?: string[] }): Promise<AIProvider> {
    return this.request<AIProvider>("/v1/ai/providers", { method: "POST", body: this.jsonBody(payload) });
  }

  listAIModels(): Promise<GGUFModel[]> {
    return this.request<GGUFModel[]>("/v1/ai/models");
  }

  registerGGUFModel(payload: { provider_id?: string | null; model_id: string; repo_id: string; filename: string; revision?: string; tasks?: string[]; priority?: number; expected_sha256?: string | null }): Promise<GGUFModel> {
    return this.request<GGUFModel>("/v1/ai/models", { method: "POST", body: this.jsonBody(payload) });
  }

  downloadGGUFModel(modelId: string): Promise<GGUFModel> {
    return this.request<GGUFModel>("/v1/ai/models/" + encodeURIComponent(modelId) + "/download", { method: "POST" });
  }

  uploadGGUFModel(modelId: string, file: File): Promise<GGUFModel> {
    const body = new FormData();
    body.append("file", file, file.name);
    return this.request<GGUFModel>("/v1/ai/models/" + encodeURIComponent(modelId) + "/upload", { method: "POST", body });
  }

  routeAI(task: string): Promise<{ route: GGUFModel; dispatchable: boolean; reason: string }> {
    return this.request<{ route: GGUFModel; dispatchable: boolean; reason: string }>("/v1/ai/route", { method: "POST", body: this.jsonBody({ task, required_format: "GGUF" }) });
  }

  chatWithAIAgent(task: string, content: string, modelId?: string): Promise<{ agent: string; content: string; route: Record<string, string>; execution_enabled: boolean }> {
    return this.request<{ agent: string; content: string; route: Record<string, string>; execution_enabled: boolean }>("/v1/ai/agent/chat", {
      method: "POST",
      body: this.jsonBody({ task, model_id: modelId ?? null, messages: [{ role: "user", content }], temperature: 0.2, max_tokens: 512 }),
    });
  }

  createWebSocket(): WebSocket {
    if (!this.apiKey) {
      throw new ApiClientError("Wprowadź klucz API operatora przed połączeniem WebSocket.", 401);
    }

    const url = new URL("v1/ws", this.wsBase + "/");
    url.searchParams.set("token", this.apiKey);
    return new WebSocket(url.toString());
  }
}
