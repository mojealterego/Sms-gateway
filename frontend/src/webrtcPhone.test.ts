import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SessionState, type Invitation } from "sip.js";
import { ApiClientError } from "./api";
import type { VoiceCallAccepted, WebRtcToken } from "./api";
import { WebRtcPhone, type PhoneCallbacks } from "./webrtcPhone";

const sipState = vi.hoisted(() => ({
  userAgent: undefined as unknown,
  registerer: undefined as unknown,
  registrationFails: false,
}));

vi.mock("sip.js", () => {
  const mockRegistererState = {
    Initial: "Initial",
    Registered: "Registered",
    Unregistered: "Unregistered",
    Terminated: "Terminated",
  };
  const mockSessionState = {
    Initial: "Initial",
    Establishing: "Establishing",
    Established: "Established",
    Terminating: "Terminating",
    Terminated: "Terminated",
  };

  class MockUserAgent {
    static makeURI(value: string) {
      const match = /^sip:([^@]+)@([^;?]+)$/i.exec(value);
      if (!match) {
        return undefined;
      }
      return { user: match[1], host: match[2] };
    }

    readonly options: {
      delegate?: {
        onInvite?: (invitation: unknown) => void;
      };
    };

    start = vi.fn(async () => undefined);
    stop = vi.fn(async () => undefined);

    constructor(options: { delegate?: { onInvite?: (invitation: unknown) => void } }) {
      this.options = options;
      sipState.userAgent = this;
    }
  }

  class MockRegisterer {
    state = mockRegistererState.Initial;
    stateChange = {
      listeners: [] as Array<(state: string) => void>,
      addListener(listener: (state: string) => void) {
        this.listeners.push(listener);
      },
      emit(state: string) {
        for (const listener of this.listeners) {
          listener(state);
        }
      },
    };

    register = vi.fn(async () => {
      if (sipState.registrationFails) {
        throw new Error("SIP registration rejected");
      }
      this.state = mockRegistererState.Registered;
      this.stateChange.emit(mockRegistererState.Registered);
    });

    unregister = vi.fn(async () => {
      this.state = mockRegistererState.Unregistered;
      this.stateChange.emit(mockRegistererState.Unregistered);
    });

    constructor(_userAgent: unknown) {
      sipState.registerer = this;
    }
  }

  return {
    UserAgent: MockUserAgent,
    Registerer: MockRegisterer,
    RegistererState: mockRegistererState,
    SessionState: mockSessionState,
  };
});

interface FakeUserAgent {
  options: {
    delegate?: {
      onInvite?: (invitation: Invitation) => void;
    };
    sessionDescriptionHandlerFactoryOptions?: {
      peerConnectionConfiguration?: {
        iceServers?: RTCIceServer[];
      };
    };
  };
  start: ReturnType<typeof vi.fn>;
  stop: ReturnType<typeof vi.fn>;
}

interface FakeAudioTrack {
  kind: "audio";
  enabled: boolean;
}

interface FakeInvitation {
  invitation: Invitation;
  track: FakeAudioTrack;
  remoteStream: MediaStream;
  accept: ReturnType<typeof vi.fn>;
  reject: ReturnType<typeof vi.fn>;
  bye: ReturnType<typeof vi.fn>;
  sendDtmf: ReturnType<typeof vi.fn>;
}

function createInvitation(): FakeInvitation {
  type TestSessionState = Invitation["state"];
  let state: TestSessionState = SessionState.Initial;
  const listeners: Array<(nextState: TestSessionState) => void> = [];
  const track: FakeAudioTrack = { kind: "audio", enabled: true };
  const remoteStream = { id: "remote-stream" } as unknown as MediaStream;
  const sendDtmf = vi.fn(() => true);

  const invitation = {
    get state() {
      return state;
    },
    stateChange: {
      addListener(listener: (nextState: TestSessionState) => void) {
        listeners.push(listener);
      },
    },
    remoteIdentity: {
      uri: {
        user: "freeswitch-agent",
      },
    },
    sessionDescriptionHandler: {
      remoteMediaStream: remoteStream,
      peerConnection: {
        getSenders: () => [{ track }],
      },
      sendDtmf,
    },
    accept: vi.fn(async () => {
      state = SessionState.Established;
      listeners.forEach((listener) => listener(state));
    }),
    reject: vi.fn(async () => {
      state = SessionState.Terminated;
      listeners.forEach((listener) => listener(state));
    }),
    bye: vi.fn(async () => {
      state = SessionState.Terminated;
      listeners.forEach((listener) => listener(state));
    }),
  } as unknown as Invitation;

  return {
    invitation,
    track,
    remoteStream,
    accept: invitation.accept as unknown as ReturnType<typeof vi.fn>,
    reject: invitation.reject as unknown as ReturnType<typeof vi.fn>,
    bye: invitation.bye as unknown as ReturnType<typeof vi.fn>,
    sendDtmf,
  };
}

function createToken(overrides: Partial<WebRtcToken> = {}): WebRtcToken {
  return {
    wss_url: "wss://sip.example.test:7443",
    sip_uri: "sip:agent1001@example.test",
    authorization_username: "agent1001",
    ephemeral_password: "ephemeral-sip-password",
    turn_urls: [
      "turn:turn.example.test:3478?transport=udp",
      "turns:turn.example.test:5349?transport=tcp",
    ],
    turn_username: String(Math.floor(Date.now() / 1000) + 3600) + ":agent1001",
    turn_credential: "turn-password",
    ttl_seconds: 3600,
    allowed_clips: [
      { id: "22222222-2222-4222-8222-222222222222", e164_number: "+48500100200" },
    ],
    token: "session-jwt",
    expires_at: new Date(Date.now() + 3_600_000).toISOString(),
    sip_wss_url: "wss://sip.example.test:7443",
    mode: "esl",
    turn: {
      urls: [
        "turn:turn.example.test:3478?transport=udp",
        "turns:turn.example.test:5349?transport=tcp",
      ],
      username: String(Math.floor(Date.now() / 1000) + 3600) + ":agent1001",
      credential: "turn-password",
    },
    ...overrides,
  };
}

function createGateway() {
  const accepted: VoiceCallAccepted = {
    call_uuid: "33333333-3333-4333-8333-333333333333",
    provider_reference: "FS-CALL-33333333-3333-4333-8333-333333333333",
    status: "ACCEPTED",
    direction: "OUTBOUND",
    caller_e164: "+48500100200",
    callee_e164: "+48600100200",
    from: "+48500100200",
    to: "+48600100200",
  };

  return {
    originateCall: vi.fn(async () => accepted),
  };
}

function createAudioElement() {
  return {
    autoplay: false,
    playsInline: false,
    srcObject: null,
    play: vi.fn(async () => undefined),
    pause: vi.fn(),
  } as unknown as HTMLAudioElement & {
    play: ReturnType<typeof vi.fn>;
    pause: ReturnType<typeof vi.fn>;
  };
}

function createCallbacks(): PhoneCallbacks & {
  onStateChange: ReturnType<typeof vi.fn>;
  onIncomingCall: ReturnType<typeof vi.fn>;
} {
  return {
    onStateChange: vi.fn<PhoneCallbacks["onStateChange"]>(),
    onIncomingCall: vi.fn<PhoneCallbacks["onIncomingCall"]>(),
  };
}

async function registerPhone(
  token = createToken(),
  gateway = createGateway(),
) {
  const audio = createAudioElement();
  const callbacks = createCallbacks();
  const phone = new WebRtcPhone(audio, callbacks, gateway);
  await phone.connect(token);

  return {
    phone,
    audio,
    callbacks,
    gateway,
    userAgent: sipState.userAgent as FakeUserAgent,
  };
}

async function deliverInvite(userAgent: FakeUserAgent, invitation: Invitation): Promise<void> {
  const onInvite = userAgent.options.delegate?.onInvite;
  if (!onInvite) {
    throw new Error("SIP delegate is not configured");
  }
  onInvite(invitation);
  await Promise.resolve();
}

describe("WebRtcPhone", () => {
  beforeEach(() => {
    sipState.userAgent = undefined;
    sipState.registerer = undefined;
    sipState.registrationFails = false;
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it("rejects simulator tokens because no real SIP registration is available", async () => {
    const audio = createAudioElement();
    const callbacks = createCallbacks();
    const phone = new WebRtcPhone(audio, callbacks, createGateway());

    await expect(
      phone.connect(createToken({ mode: "simulator" })),
    ).rejects.toThrow("Tryb symulatora nie rejestruje SIP");

    expect(sipState.userAgent).toBeUndefined();
  });

  it("connects with WSS, authenticated SIP and TURN credentials", async () => {
    const { phone, callbacks, userAgent } = await registerPhone();

    expect(userAgent.start).toHaveBeenCalledOnce();
    expect((sipState.registerer as { register: ReturnType<typeof vi.fn> }).register).toHaveBeenCalledOnce();
    expect(callbacks.onStateChange).toHaveBeenCalledWith("REGISTERED");
    expect(userAgent.options.delegate?.onInvite).toBeTypeOf("function");

    const iceServers = userAgent.options.sessionDescriptionHandlerFactoryOptions
      ?.peerConnectionConfiguration?.iceServers;
    expect(iceServers).toHaveLength(2);
    expect(iceServers?.[0]).toMatchObject({
      credential: "turn-password",
      credentialType: "password",
    });
    expect(iceServers?.[0].username).toMatch(/^\d+:agent1001$/);
    expect(iceServers?.[1]).toMatchObject({
      credential: "turn-password",
      credentialType: "password",
    });
    expect(iceServers?.[1].username).toMatch(/^\d+:agent1001$/);

    await phone.disconnect();
  });

  it("starts click-to-call through the backend using an allowed verified CLI", async () => {
    const { phone, gateway, callbacks } = await registerPhone();

    const result = await phone.call("+48600100200", "+48500100200");

    expect(result.status).toBe("ACCEPTED");
    expect(gateway.originateCall).toHaveBeenCalledWith(
      "22222222-2222-4222-8222-222222222222",
      "+48600100200",
      false,
      { agentExt: "agent1001" },
    );
    expect(callbacks.onStateChange).toHaveBeenCalledWith("CALLING", "+48600100200");

    await phone.disconnect();
  });

  it("does not allow a browser to invent or spoof a verified CLI", async () => {
    const { phone, gateway } = await registerPhone();

    await expect(
      phone.call("+48600100200", "+48500900900"),
    ).rejects.toThrow("nie znajduje się na liście zweryfikowanych");

    expect(gateway.originateCall).not.toHaveBeenCalled();

    await phone.disconnect();
  });

  it("rejects premium and invalid destination numbers before contacting the backend", async () => {
    const { phone, gateway } = await registerPhone();

    await expect(phone.call("+48701234567", "+48500100200")).rejects.toThrow("zablokowanego zakresu");
    await expect(phone.call("600100200", "+48500100200")).rejects.toThrow("E.164");
    expect(gateway.originateCall).not.toHaveBeenCalled();

    await phone.disconnect();
  });

  it("treats a FreeSWITCH agent INVITE as the ringing leg of the outgoing call", async () => {
    const { phone, userAgent, callbacks, audio } = await registerPhone();
    await phone.call("+48600100200", "+48500100200");

    const incoming = createInvitation();
    await deliverInvite(userAgent, incoming.invitation);

    expect(callbacks.onStateChange).toHaveBeenCalledWith("RINGING", "+48600100200");
    expect(callbacks.onIncomingCall).not.toHaveBeenCalled();

    await phone.answer();
    expect(incoming.accept).toHaveBeenCalledOnce();
    expect(incoming.accept).toHaveBeenCalledWith({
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
    expect(callbacks.onStateChange).toHaveBeenCalledWith("IN_CALL");
    expect(audio.srcObject).toBe(incoming.remoteStream);
    expect(audio.play).toHaveBeenCalledOnce();

    await phone.hangup();
    expect(incoming.bye).toHaveBeenCalledOnce();
    expect(audio.srcObject).toBeNull();

    await phone.disconnect();
  });

  it("notifies the UI about a genuine incoming SIP call", async () => {
    const { phone, userAgent, callbacks } = await registerPhone();
    const incoming = createInvitation();

    await deliverInvite(userAgent, incoming.invitation);

    expect(callbacks.onIncomingCall).toHaveBeenCalledWith("freeswitch-agent");
    expect(callbacks.onStateChange).toHaveBeenCalledWith("RINGING", "freeswitch-agent");

    await phone.disconnect();
    expect(incoming.reject).toHaveBeenCalledOnce();
  });

  it("rejects a second concurrent invitation while a session is active", async () => {
    const { phone, userAgent } = await registerPhone();
    const first = createInvitation();
    const second = createInvitation();

    await deliverInvite(userAgent, first.invitation);
    await deliverInvite(userAgent, second.invitation);

    expect(second.reject).toHaveBeenCalledWith({
      statusCode: 486,
      reasonPhrase: "Busy Here",
    });

    await phone.disconnect();
  });

  it("validates and sends DTMF only during an established call", async () => {
    const { phone, userAgent } = await registerPhone();
    const incoming = createInvitation();
    await deliverInvite(userAgent, incoming.invitation);
    await phone.answer();

    expect(phone.sendDtmf("12#A")).toBe(true);
    expect(incoming.sendDtmf).toHaveBeenCalledWith("12#A", {
      duration: 150,
      interToneGap: 70,
    });
    expect(() => phone.sendDtmf("12X")).toThrow("DTMF może zawierać");

    await phone.disconnect();
  });

  it("mutes and unmutes the local audio sender", async () => {
    const { phone, userAgent } = await registerPhone();
    const incoming = createInvitation();
    await deliverInvite(userAgent, incoming.invitation);
    await phone.answer();

    expect(phone.toggleMute()).toBe(true);
    expect(incoming.track.enabled).toBe(false);
    expect(phone.toggleMute()).toBe(false);
    expect(incoming.track.enabled).toBe(true);

    await phone.disconnect();
  });

  it("does not claim to cancel an originate before the SIP dialog exists", async () => {
    const { phone } = await registerPhone();
    await phone.call("+48600100200", "+48500100200");

    await expect(phone.hangup()).rejects.toThrow("Wynik originate jest nierozstrzygnięty");

    await phone.disconnect();
  });

  it("keeps an ambiguous originate locked when FreeSWITCH does not create an agent INVITE before timeout", async () => {
    vi.useFakeTimers();
    const { phone, callbacks, gateway } = await registerPhone();

    await phone.call("+48600100200", "+48500100200");
    await vi.advanceTimersByTimeAsync(45_000);

    expect(callbacks.onStateChange).toHaveBeenCalledWith(
      "CALLING",
      expect.stringContaining("Wynik pozostaje niejednoznaczny"),
    );
    await expect(
      phone.call("+48600100300", "+48500100200"),
    ).rejects.toThrow("Softphone prowadzi już rozmowę");
    expect(gateway.originateCall).toHaveBeenCalledOnce();
    await expect(phone.hangup()).rejects.toThrow("Wynik originate jest nierozstrzygnięty");

    await phone.disconnect();
  });

  it("keeps an ambiguous HTTP timeout pending instead of allowing an immediate retry", async () => {
    const gateway = {
      originateCall: vi.fn(async () => {
        throw new ApiClientError("Przekroczono limit czasu połączenia z API.", 408);
      }),
    };
    const { phone, callbacks } = await registerPhone(createToken(), gateway);

    await expect(
      phone.call("+48600100200", "+48500100200"),
    ).rejects.toThrow("Przekroczono limit czasu");

    expect(callbacks.onStateChange).toHaveBeenCalledWith(
      "CALLING",
      expect.stringContaining("niejednoznaczny"),
    );
    await expect(phone.hangup()).rejects.toThrow("Wynik originate jest nierozstrzygnięty");

    await phone.disconnect();
  });

  it("clears pending state after a definitive API authorization rejection", async () => {
    const gateway = {
      originateCall: vi.fn(async () => {
        throw new ApiClientError("Brak uprawnień do numeru CLI.", 403);
      }),
    };
    const { phone, callbacks } = await registerPhone(createToken(), gateway);

    await expect(
      phone.call("+48600100200", "+48500100200"),
    ).rejects.toThrow("Brak uprawnień do numeru CLI.");

    await expect(phone.hangup()).resolves.toBeUndefined();
    expect(callbacks.onStateChange).toHaveBeenCalledWith(
      "REGISTERED",
      "Brak uprawnień do numeru CLI.",
    );

    await phone.disconnect();
  });

  it("rejects expired WebRTC credentials before opening a SIP transport", async () => {
    const audio = createAudioElement();
    const callbacks = createCallbacks();
    const phone = new WebRtcPhone(audio, callbacks, createGateway());

    await expect(
      phone.connect(createToken({ expires_at: new Date(Date.now() - 10_000).toISOString() })),
    ).rejects.toThrow("Token SIP/TURN wygasł");

    expect(sipState.userAgent).toBeUndefined();
  });

  it("recognizes a late FreeSWITCH agent INVITE as the pending outbound call", async () => {
    vi.useFakeTimers();
    const { phone, userAgent, callbacks } = await registerPhone();

    await phone.call("+48600100200", "+48500100200");
    await vi.advanceTimersByTimeAsync(45_000);

    const lateAgentLeg = createInvitation();
    await deliverInvite(userAgent, lateAgentLeg.invitation);

    expect(callbacks.onStateChange).toHaveBeenLastCalledWith("RINGING", "+48600100200");
    expect(callbacks.onIncomingCall).not.toHaveBeenCalled();

    await phone.answer();
    expect(callbacks.onStateChange).toHaveBeenLastCalledWith("IN_CALL");

    await phone.hangup();
    expect(callbacks.onStateChange).toHaveBeenLastCalledWith("REGISTERED");

    await phone.disconnect();
  });

  it("does not reconnect and silently clear an unresolved outbound originate", async () => {
    vi.useFakeTimers();
    const { phone } = await registerPhone();
    await phone.call("+48600100200", "+48500100200");
    await vi.advanceTimersByTimeAsync(45_000);

    await expect(phone.connect(createToken())).rejects.toThrow("nierozstrzygnięte połączenie");
    await expect(phone.call("+48600100300", "+48500100200")).rejects.toThrow("prowadzi już rozmowę");

    await phone.disconnect();
  });

  it("does not reconnect over an active SIP session", async () => {
    const { phone, userAgent } = await registerPhone();
    const incoming = createInvitation();
    await deliverInvite(userAgent, incoming.invitation);
    await phone.answer();

    await expect(phone.connect(createToken())).rejects.toThrow("aktywnej sesji SIP");

    await phone.disconnect();
  });

  it("cleans up the user agent when registration fails", async () => {
    sipState.registrationFails = true;
    const audio = createAudioElement();
    const callbacks = createCallbacks();
    const phone = new WebRtcPhone(audio, callbacks, createGateway());

    await expect(phone.connect(createToken())).rejects.toThrow("SIP registration rejected");

    const userAgent = sipState.userAgent as FakeUserAgent;
    expect(userAgent.stop).toHaveBeenCalledOnce();
    expect(callbacks.onStateChange).toHaveBeenCalledWith(
      "OFFLINE",
      "SIP registration rejected",
    );
  });
});
