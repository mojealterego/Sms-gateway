import {
  Registerer,
  RegistererState,
  SessionState,
  UserAgent,
  Web,
} from "sip.js";
import type { Invitation, UserAgentOptions } from "sip.js";
import { ApiClientError } from "./api";
import type { ApiClient, VoiceCallAccepted, WebRtcToken } from "./api";

export type PhoneState = "OFFLINE" | "REGISTERED" | "CALLING" | "RINGING" | "IN_CALL";

export interface PhoneCallbacks {
  onStateChange: (state: PhoneState, info?: string) => void;
  onIncomingCall: (caller: string) => void;
}

export type VoiceCallGateway = Pick<ApiClient, "originateCall">;

const AGENT_INVITE_TIMEOUT_MS = 45_000;
const MIN_TOKEN_VALIDITY_MS = 5_000;
const DTMF_INTER_TONE_GAP_MS = 70;
const ALLOWED_DTMF = /^[0-9A-D*#]+$/i;
const POLISH_E164 = /^\+48[1-9][0-9]{8}$/;
const BLOCKED_PREFIXES = ["+4870", "+4880"] as const;

type BrowserSessionDescriptionHandler = Web.SessionDescriptionHandler;

function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message.trim()) {
    return error.message;
  }
  return "Wystąpił nieznany błąd softphone.";
}

function validatePolishNumber(value: string, label: string): string {
  const normalized = value.trim();
  if (!POLISH_E164.test(normalized)) {
    throw new Error(label + " musi być numerem w formacie polskim E.164 (+48XXXXXXXXX).");
  }
  if (BLOCKED_PREFIXES.some((prefix) => normalized.startsWith(prefix))) {
    throw new Error(label + " należy do zablokowanego zakresu numeracyjnego.");
  }
  return normalized;
}

function validateToken(token: WebRtcToken): void {
  if (token.mode !== "esl") {
    throw new Error(
      "Softphone wymaga aktywnego trybu FreeSWITCH ESL. Tryb symulatora nie rejestruje SIP.",
    );
  }

  if (!token.sip_uri || !token.authorization_username || !token.ephemeral_password) {
    throw new Error("Backend zwrócił niekompletne dane uwierzytelniające SIP.");
  }

  if (!token.wss_url) {
    throw new Error("Backend nie zwrócił adresu SIP WebSocket.");
  }

  let socketUrl: URL;
  try {
    socketUrl = new URL(token.wss_url);
  } catch {
    throw new Error("Niepoprawny adres SIP WebSocket.");
  }

  const isLocalHost = ["localhost", "127.0.0.1", "[::1]"].includes(socketUrl.hostname);
  if (socketUrl.protocol !== "wss:" && !(socketUrl.protocol === "ws:" && isLocalHost)) {
    throw new Error("SIP WebSocket musi używać WSS; WS jest dozwolony wyłącznie lokalnie.");
  }
  if (socketUrl.username || socketUrl.password || socketUrl.hash) {
    throw new Error("Adres SIP WebSocket nie może zawierać danych logowania ani fragmentu.");
  }

  const expiry = Date.parse(token.expires_at);
  if (!Number.isFinite(expiry) || expiry <= Date.now() + MIN_TOKEN_VALIDITY_MS) {
    throw new Error("Token SIP/TURN wygasł lub ma nieprawidłowy termin ważności. Pobierz nowy token.");
  }

  if (!Number.isInteger(token.ttl_seconds) || token.ttl_seconds < 300 || token.ttl_seconds > 86_400) {
    throw new Error("Backend zwrócił nieprawidłowy czas ważności tokenu SIP/TURN.");
  }

  if (!Array.isArray(token.turn_urls) || token.turn_urls.length === 0) {
    throw new Error("Backend nie zwrócił żadnych serwerów STUN/TURN.");
  }

  if (!token.turn_username || !token.turn_credential) {
    throw new Error("Backend zwrócił niekompletne poświadczenia TURN.");
  }

  if (!Array.isArray(token.allowed_clips)) {
    throw new Error("Backend zwrócił nieprawidłową listę zweryfikowanych numerów Voice.");
  }
}

function buildIceServers(token: WebRtcToken): RTCIceServer[] {
  return token.turn_urls.map((rawUrl) => {
    const url = rawUrl.trim();
    const separator = url.indexOf(":");
    const protocol = separator > 0 ? url.slice(0, separator).toLowerCase() : "";

    if (protocol === "stun" || protocol === "stuns") {
      return { urls: url };
    }

    if (protocol === "turn" || protocol === "turns") {
      return {
        urls: url,
        username: token.turn_username,
        credential: token.turn_credential,
        credentialType: "password",
      };
    }

    throw new Error("Nieobsługiwany protokół ICE: " + (protocol || "brak") + ".");
  });
}

export class WebRtcPhone {
  private ua: UserAgent | null = null;
  private registerer: Registerer | null = null;
  private session: Invitation | null = null;
  private token: WebRtcToken | null = null;
  private pendingOutboundTarget: string | null = null;
  private pendingInviteTimeout: ReturnType<typeof setTimeout> | null = null;
  private lifecycleGeneration = 0;
  private connecting = false;
  private muted = false;

  private readonly remoteAudio: HTMLAudioElement;
  private readonly callbacks: PhoneCallbacks;
  private readonly gateway: VoiceCallGateway;

  constructor(
    audioElement: HTMLAudioElement,
    callbacks: PhoneCallbacks,
    gateway: VoiceCallGateway,
  ) {
    this.remoteAudio = audioElement;
    this.callbacks = callbacks;
    this.gateway = gateway;

    this.remoteAudio.autoplay = true;
  }

  async connect(token: WebRtcToken): Promise<void> {
    if (this.connecting) {
      throw new Error("Rejestracja SIP jest już w toku.");
    }
    if (this.pendingOutboundTarget) {
      throw new Error(
        "Softphone ma nierozstrzygnięte połączenie wychodzące. Sprawdź CDR i jawnie rozłącz softphone przed ponowną rejestracją.",
      );
    }
    if (this.session && this.session.state !== SessionState.Terminated) {
      throw new Error("Nie można ponownie rejestrować softphone podczas aktywnej sesji SIP.");
    }

    validateToken(token);
    const uri = UserAgent.makeURI(token.sip_uri);
    if (!uri) {
      throw new Error("Backend zwrócił niepoprawny SIP URI.");
    }

    if (uri.user !== token.authorization_username) {
      throw new Error("Nazwa użytkownika SIP nie odpowiada identyfikatorowi w SIP URI.");
    }

    const iceServers = buildIceServers(token);

    await this.disconnect();
    const generation = ++this.lifecycleGeneration;
    this.connecting = true;
    this.token = token;
    this.emitState("OFFLINE", "Łączenie z serwerem SIP…");

    const options: UserAgentOptions = {
      uri,
      authorizationUsername: token.authorization_username,
      authorizationPassword: token.ephemeral_password,
      transportOptions: { server: token.wss_url },
      gracefulShutdown: true,
      noAnswerTimeout: 60,
      logBuiltinEnabled: false,
      logConfiguration: false,
      sessionDescriptionHandlerFactoryOptions: {
        peerConnectionConfiguration: {
          iceServers,
        },
      },
      delegate: {
        onInvite: (invitation: Invitation) => {
          void this.handleInvitation(invitation, generation).catch((error: unknown) => {
            this.emitState(this.currentPhoneState(), errorMessage(error));
          });
        },
      },
    };

    let userAgent: UserAgent | undefined;
    let registerer: Registerer | undefined;

    try {
      userAgent = new UserAgent(options);
      registerer = new Registerer(userAgent);
      this.ua = userAgent;
      this.registerer = registerer;

      registerer.stateChange.addListener((state) => {
        if (
          generation !== this.lifecycleGeneration ||
          this.registerer !== registerer
        ) {
          return;
        }

        if (state === RegistererState.Registered && !this.session && !this.connecting) {
          this.emitState("REGISTERED");
        } else if (state === RegistererState.Unregistered && !this.session && !this.connecting) {
          this.emitState("OFFLINE", "Rejestracja SIP została utracona.");
        }
      });

      await userAgent.start();
      if (generation !== this.lifecycleGeneration) {
        return;
      }

      await registerer.register();
      if (generation !== this.lifecycleGeneration) {
        return;
      }

      this.connecting = false;
      this.emitState("REGISTERED");
    } catch (error) {
      if (generation === this.lifecycleGeneration) {
        this.connecting = false;
        this.token = null;
        this.ua = null;
        this.registerer = null;
      }

      await registerer?.unregister().catch(() => undefined);
      await userAgent?.stop().catch(() => undefined);

      if (generation === this.lifecycleGeneration) {
        this.emitState("OFFLINE", errorMessage(error));
      }
      throw new Error("Nie udało się zarejestrować softphone: " + errorMessage(error));
    } finally {
      if (generation === this.lifecycleGeneration) {
        this.connecting = false;
      }
    }
  }

  /**
   * Starts a server-authorized click-to-call.
   * The selected CLI must come from the backend-issued allowed_clips list.
   * No browser-supplied SIP header is trusted as proof of CLI ownership.
   */
  async call(destinationE164: string, verifiedClipE164: string): Promise<VoiceCallAccepted> {
    if (!this.ua || !this.registerer || this.registerer.state !== RegistererState.Registered) {
      throw new Error("Softphone nie jest zarejestrowany w SIP.");
    }
    if (this.session || this.pendingOutboundTarget) {
      throw new Error("Softphone prowadzi już rozmowę lub zestawia połączenie.");
    }
    const token = this.token;
    if (!token) {
      throw new Error("Brak aktywnego tokenu WebRTC. Zarejestruj softphone ponownie.");
    }

    const destination = validatePolishNumber(destinationE164, "Numer docelowy");
    const clip = validatePolishNumber(verifiedClipE164, "Numer prezentowany");
    const allowedClip = token.allowed_clips.find((candidate) => candidate.e164_number === clip);

    if (!allowedClip) {
      throw new Error("Wybrany numer CLI nie znajduje się na liście zweryfikowanych numerów Voice.");
    }

    const tokenExpiry = Date.parse(token.expires_at);
    if (!Number.isFinite(tokenExpiry) || tokenExpiry <= Date.now() + MIN_TOKEN_VALIDITY_MS) {
      throw new Error("Token SIP/TURN wygasł. Pobierz nowy token przed wykonaniem połączenia.");
    }

    this.pendingOutboundTarget = destination;
    this.startPendingInviteTimeout(destination);
    this.emitState("CALLING", destination);

    try {
      const result = await this.gateway.originateCall(
        allowedClip.id,
        destination,
        false,
        { agentExt: token.authorization_username },
      );

      if (
        result.status !== "ACCEPTED" ||
        !result.call_uuid ||
        result.callee_e164 !== destination ||
        result.caller_e164 !== clip ||
        result.to !== destination ||
        result.from !== clip
      ) {
        throw new Error("Odpowiedź backendu nie odpowiada żądanemu numerowi docelowemu lub CLI.");
      }

      return result;
    } catch (error) {
      // Only a definitive 4xx rejection guarantees that no originate was accepted.
      // A timeout, network failure or 5xx may happen after the PBX accepted it.
      const definitiveRejection =
        error instanceof ApiClientError &&
        error.status >= 400 &&
        error.status < 500 &&
        error.status !== 408;

      if (definitiveRejection && !this.session && this.pendingOutboundTarget === destination) {
        this.clearPendingOutbound();
        this.emitState("REGISTERED", errorMessage(error));
      } else if (this.session) {
        this.emitState("RINGING", "Wynik żądania API jest niejednoznaczny; odebrano już INVITE z FreeSWITCH.");
      } else if (this.pendingOutboundTarget === destination) {
        this.emitState(
          "CALLING",
          "Wynik inicjacji jest niejednoznaczny. Oczekiwanie na INVITE; nie ponawiaj połączenia przed sprawdzeniem CDR.",
        );
      }

      throw error;
    }
  }

  async answer(): Promise<void> {
    const invitation = this.session;
    if (!invitation || invitation.state !== SessionState.Initial) {
      throw new Error("Nie ma oczekującego połączenia do odebrania.");
    }

    try {
      await invitation.accept({
        sessionDescriptionHandlerOptions: {
          constraints: {
            audio: {
              echoCancellation: true,
              noiseSuppression: true,
              autoGainControl: true,
            },
            video: false,
          },
        },
      });
    } catch (error) {
      this.emitState("RINGING", errorMessage(error));
      throw new Error("Nie udało się odebrać połączenia: " + errorMessage(error));
    }
  }

  async hangup(): Promise<void> {
    const invitation = this.session;
    if (!invitation) {
      if (this.pendingOutboundTarget) {
        throw new Error(
          "Wynik originate jest nierozstrzygnięty; FreeSWITCH mógł już przyjąć żądanie, ale sesja SIP nie dotarła. " +
          "Backend nie udostępnia anulowania oczekującego originate; nie można bezpiecznie potwierdzić rozłączenia.",
        );
      }
      return;
    }

    try {
      if (
        invitation.state === SessionState.Initial ||
        invitation.state === SessionState.Establishing
      ) {
        await invitation.reject({
          statusCode: 603,
          reasonPhrase: "Decline",
        });
      } else if (invitation.state === SessionState.Established) {
        await invitation.bye();
      }
    } finally {
      if (this.session === invitation && invitation.state === SessionState.Terminated) {
        this.finishSession(invitation);
      }
    }
  }

  sendDtmf(tones: string): boolean {
    const session = this.session;
    if (!session || session.state !== SessionState.Established) {
      throw new Error("DTMF jest dostępny wyłącznie podczas aktywnego połączenia.");
    }

    if (typeof tones !== "string" || tones.length < 1 || tones.length > 32 || !ALLOWED_DTMF.test(tones)) {
      throw new Error("DTMF może zawierać od 1 do 32 znaków: 0–9, A–D, * lub #.");
    }

    const handler = session.sessionDescriptionHandler as BrowserSessionDescriptionHandler | undefined;
    if (!handler) {
      return false;
    }

    return handler.sendDtmf(tones.toUpperCase(), {
      duration: 150,
      interToneGap: DTMF_INTER_TONE_GAP_MS,
    });
  }

  toggleMute(): boolean {
    const session = this.session;
    if (!session || session.state !== SessionState.Established) {
      return false;
    }

    const handler = session.sessionDescriptionHandler as BrowserSessionDescriptionHandler | undefined;
    const peerConnection = handler?.peerConnection;
    if (!peerConnection) {
      return false;
    }

    const audioSenders = peerConnection.getSenders().filter(
      (sender) => sender.track?.kind === "audio",
    );

    if (audioSenders.length === 0) {
      return false;
    }

    const nextMuted = !this.muted;
    for (const sender of audioSenders) {
      if (sender.track) {
        sender.track.enabled = !nextMuted;
      }
    }

    this.muted = nextMuted;
    return this.muted;
  }

  async disconnect(): Promise<void> {
    ++this.lifecycleGeneration;
    this.connecting = false;
    this.clearPendingOutbound();

    const invitation = this.session;
    const registerer = this.registerer;
    const userAgent = this.ua;

    this.session = null;
    this.registerer = null;
    this.ua = null;
    this.token = null;
    this.muted = false;

    const cleanupErrors: string[] = [];

    if (invitation) {
      try {
        if (
          invitation.state === SessionState.Initial ||
          invitation.state === SessionState.Establishing
        ) {
          await invitation.reject({
            statusCode: 603,
            reasonPhrase: "Decline",
          });
        } else if (invitation.state === SessionState.Established) {
          await invitation.bye();
        }
      } catch (error) {
        cleanupErrors.push("SIP session: " + errorMessage(error));
      }
    }

    if (registerer) {
      try {
        await registerer.unregister();
      } catch (error) {
        cleanupErrors.push("SIP unregister: " + errorMessage(error));
      }
    }

    if (userAgent) {
      try {
        await userAgent.stop();
      } catch (error) {
        cleanupErrors.push("SIP transport: " + errorMessage(error));
      }
    }

    this.clearRemoteAudio();
    this.emitState(
      "OFFLINE",
      cleanupErrors.length > 0 ? cleanupErrors.join("; ") : undefined,
    );

    if (cleanupErrors.length > 0) {
      throw new Error("Softphone został rozłączony z błędami sprzątania: " + cleanupErrors.join("; "));
    }
  }

  private async handleInvitation(invitation: Invitation, generation: number): Promise<void> {
    if (generation !== this.lifecycleGeneration || !this.ua) {
      await invitation.reject({ statusCode: 480, reasonPhrase: "Temporarily Unavailable" }).catch(() => undefined);
      return;
    }

    if (this.session && this.session.state !== SessionState.Terminated) {
      await invitation.reject({ statusCode: 486, reasonPhrase: "Busy Here" }).catch(() => undefined);
      return;
    }

    this.session = invitation;
    this.bindSession(invitation);
    const remoteUser = invitation.remoteIdentity.uri.user || "Nieznany";
    const outboundTarget = this.pendingOutboundTarget;

    if (outboundTarget) {
      this.clearPendingOutbound();
      this.emitState("RINGING", outboundTarget);
      return;
    }

    this.emitState("RINGING", remoteUser);
    this.callbacks.onIncomingCall(remoteUser);
  }

  private bindSession(session: Invitation): void {
    session.stateChange.addListener((state: SessionState) => {
      if (this.session !== session) {
        return;
      }

      if (state === SessionState.Established) {
        this.attachRemoteAudio(session);
        this.emitState("IN_CALL");
      } else if (state === SessionState.Terminated) {
        this.finishSession(session);
      }
    });
  }

  private attachRemoteAudio(session: Invitation): void {
    const handler = session.sessionDescriptionHandler as BrowserSessionDescriptionHandler | undefined;
    if (!handler) {
      this.emitState("IN_CALL", "Brak handlera WebRTC; sprawdź konfigurację mediów SIP.");
      return;
    }

    this.remoteAudio.srcObject = handler.remoteMediaStream;
    void this.remoteAudio.play().catch(() => {
      this.emitState("IN_CALL", "Przeglądarka zablokowała audio. Włącz odtwarzanie w przeglądarce.");
    });
  }

  private finishSession(session: Invitation): void {
    if (this.session !== session) {
      return;
    }

    this.session = null;
    this.muted = false;
    this.clearRemoteAudio();
    this.clearPendingOutbound();

    if (this.ua && this.registerer?.state === RegistererState.Registered) {
      this.emitState("REGISTERED");
    } else {
      this.emitState("OFFLINE");
    }
  }

  private clearRemoteAudio(): void {
    this.remoteAudio.pause();
    this.remoteAudio.srcObject = null;
  }

  private startPendingInviteTimeout(destination: string): void {
    this.clearPendingOutboundTimeout();
    this.pendingInviteTimeout = globalThis.setTimeout(() => {
      if (this.pendingOutboundTarget !== destination || this.session) {
        return;
      }

      // Keep the destination locked: FreeSWITCH may have accepted the originate
      // even though the SIP agent leg did not arrive before the local timeout.
      // A new call is unsafe until the operator explicitly disconnects/reconciles.
      this.pendingInviteTimeout = null;
      this.emitState(
        "CALLING",
        "Nie otrzymano INVITE z FreeSWITCH w ciągu 45 sekund. Wynik pozostaje niejednoznaczny; sprawdź CDR przed ponowieniem. Softphone blokuje kolejne połączenia.",
      );
    }, AGENT_INVITE_TIMEOUT_MS);
  }

  private clearPendingOutbound(): void {
    this.pendingOutboundTarget = null;
    this.clearPendingOutboundTimeout();
  }

  private clearPendingOutboundTimeout(): void {
    if (this.pendingInviteTimeout !== null) {
      globalThis.clearTimeout(this.pendingInviteTimeout);
      this.pendingInviteTimeout = null;
    }
  }

  private currentPhoneState(): PhoneState {
    if (
      this.session?.state === SessionState.Established ||
      this.session?.state === SessionState.Terminating
    ) {
      return "IN_CALL";
    }
    if (this.session) {
      return "RINGING";
    }
    if (this.pendingOutboundTarget) {
      return "CALLING";
    }
    if (this.registerer?.state === RegistererState.Registered) {
      return "REGISTERED";
    }
    return "OFFLINE";
  }

  private emitState(state: PhoneState, info?: string): void {
    if (info === undefined) {
      this.callbacks.onStateChange(state);
    } else {
      this.callbacks.onStateChange(state, info);
    }
  }
}
