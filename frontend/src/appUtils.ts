export interface SmsSegmentEstimate {
  encoding: "GSM7" | "UCS2";
  chars: number;
  units: number;
  parts: number;
  maxPerPart: number;
}

const GSM7_BASIC = new Set(
  Array.from(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà",
  ),
);

const GSM7_EXTENSION = new Set(["\f", "^", "{", "}", "\\", "[", "~", "]", "|", "€"]);

export function stripPolishDiacritics(value: string): string {
  return value
    .replace(/[łŁđĐ]/g, (character) => {
      switch (character) {
        case "ł": return "l";
        case "Ł": return "L";
        case "đ": return "d";
        default: return "D";
      }
    })
    .normalize("NFKD")
    .replace(/\p{M}/gu, "");
}

export function countSmsSegments(text: string): SmsSegmentEstimate {
  if (text.length === 0) {
    return {
      encoding: "GSM7",
      chars: 0,
      units: 0,
      parts: 0,
      maxPerPart: 160,
    };
  }

  let septets = 0;
  let isGsm7 = true;

  for (const character of text) {
    if (GSM7_BASIC.has(character)) {
      septets += 1;
    } else if (GSM7_EXTENSION.has(character)) {
      septets += 2;
    } else {
      isGsm7 = false;
      break;
    }
  }

  if (isGsm7) {
    const parts = septets <= 160 ? 1 : Math.ceil(septets / 153);
    return {
      encoding: "GSM7",
      chars: text.length,
      units: septets,
      parts,
      maxPerPart: septets <= 160 ? 160 : 153,
    };
  }

  const units = text.length;
  const parts = units <= 70 ? 1 : Math.ceil(units / 67);
  return {
    encoding: "UCS2",
    chars: text.length,
    units,
    parts,
    maxPerPart: units <= 70 ? 70 : 67,
  };
}

export function normalizeRecipientForThread(value: string): string {
  const cleaned = value.trim().replace(/[\s()-]/g, "");
  if (/^[0-9]{9}$/.test(cleaned)) {
    return "+48" + cleaned;
  }
  if (/^48[0-9]{9}$/.test(cleaned)) {
    return "+" + cleaned;
  }
  if (/^0048[0-9]{9}$/.test(cleaned)) {
    return "+" + cleaned.slice(2);
  }
  return cleaned;
}


export function createClientIdempotencyKey(): string {
  if (typeof globalThis.crypto?.randomUUID === "function") {
    return globalThis.crypto.randomUUID();
  }

  if (!globalThis.crypto?.getRandomValues) {
    throw new Error("Przeglądarka nie udostępnia bezpiecznego generatora identyfikatorów.");
  }

  const bytes = new Uint8Array(16);
  globalThis.crypto.getRandomValues(bytes);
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


export interface SmsSubmissionFingerprintPayload {
  to: string;
  body: string;
  purpose: "SERVICE" | "MARKETING";
  poolStrategy: "sticky" | "pinned_number_id" | "round_robin";
  pinnedNumberId: string | null;
  stripDiacritics: boolean;
}

export function serializeSmsSubmissionFingerprint(
  payload: SmsSubmissionFingerprintPayload,
): string {
  return JSON.stringify({
    to: payload.to,
    body: payload.body,
    purpose: payload.purpose,
    poolStrategy: payload.poolStrategy,
    pinnedNumberId: payload.pinnedNumberId,
    stripDiacritics: payload.stripDiacritics,
  });
}
