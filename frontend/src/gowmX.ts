export type NumberTier = "PLATINUM" | "GOLD" | "SILVER" | "STANDARD";
export type CallState =
  | { kind: "IDLE" }
  | { kind: "DIALING"; targetAlias: string; outboundCli: string }
  | { kind: "RINGING"; callerAlias: string; targetVirtualNumber: string }
  | { kind: "ACTIVE"; callId: string; durationSeconds: number; activeCli: string }
  | { kind: "DISCONNECTED"; cause: string };

export interface VirtualNumber {
  id: string;
  alias: string;
  countryCode: string;
  e164Number: string;
  tier: NumberTier;
  score: number;
  isActive: boolean;
}

const PLATINUM = /(\d)\1{5,}$/;
const SEQUENCE = /(012345|123456|234567|345678|456789|987654|876543|765432|654321)$/;
const GOLD_BLOCK = /(\d{3})\1$/;
const GOLD_QUAD = /(\d)\1{3}/;

export function evaluateNumberTier(digits: string): NumberTier {
  if (PLATINUM.test(digits) || SEQUENCE.test(digits)) return "PLATINUM";
  if (GOLD_BLOCK.test(digits) || GOLD_QUAD.test(digits)) return "GOLD";
  if (new Set(digits).size <= 3) return "SILVER";
  return "STANDARD";
}

export function generateVirtualNumbers(prefix: string, requestedTier: NumberTier, count = 8): VirtualNumber[] {
  const cleanPrefix = prefix.replace(/\D/g, "").padStart(5, "0").slice(0, 5);
  const safeCount = Math.max(0, Math.min(Math.trunc(count), 50));
  const sequence = ["123456", "234567", "345678", "456789", "987654", "876543"];
  const result: VirtualNumber[] = [];

  for (let index = 0; result.length < safeCount && index < 15_000; index += 1) {
    let suffix: string;
    if (requestedTier === "PLATINUM") {
      suffix = index % 2 === 0 ? String(index % 10).repeat(6) : sequence[index % sequence.length];
    } else if (requestedTier === "GOLD") {
      const block = String(100 + (index % 900)).padStart(3, "0");
      suffix = index % 2 === 0 ? block + block : String(index % 10).repeat(4) + String(index % 10).repeat(2);
    } else {
      suffix = String((index * 7919 + 104729) % 1_000_000).padStart(6, "0");
    }
    const digits = cleanPrefix + suffix;
    const tier = evaluateNumberTier(digits);
    if (requestedTier !== "STANDARD" && tier !== requestedTier) continue;
    const e164Number = "+" + digits;
    if (result.some((item) => item.e164Number === e164Number)) continue;
    result.push({
      id: "num_" + digits,
      alias: "VIP-" + digits.slice(-4),
      countryCode: digits.slice(0, 2),
      e164Number,
      tier,
      score: tier === "PLATINUM" ? 100 : tier === "GOLD" ? 80 : tier === "SILVER" ? 50 : 10,
      isActive: result.length === 0,
    });
  }
  return result;
}

export function transitionCall(state: CallState, event: "dial" | "ring" | "answer" | "disconnect", data: { targetAlias?: string; outboundCli?: string } = {}): CallState {
  if (event === "disconnect") return { kind: "DISCONNECTED", cause: "user_or_remote" };
  if (event === "dial" && state.kind === "IDLE") {
    return { kind: "DIALING", targetAlias: data.targetAlias ?? "unknown", outboundCli: data.outboundCli ?? "" };
  }
  if (event === "ring" && state.kind === "DIALING") {
    return { kind: "RINGING", callerAlias: state.targetAlias, targetVirtualNumber: state.outboundCli };
  }
  if (event === "answer" && state.kind === "RINGING") {
    return { kind: "ACTIVE", callId: "local-call", durationSeconds: 0, activeCli: state.targetVirtualNumber };
  }
  return state;
}
