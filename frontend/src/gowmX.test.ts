import { describe, expect, it } from "vitest";
import { evaluateNumberTier, generateVirtualNumbers, transitionCall, type CallState } from "./gowmX";

describe("GOWM-X application domain", () => {
  it("classifies vanity tiers deterministically", () => {
    expect(evaluateNumberTier("485001111111")).toBe("PLATINUM");
    expect(evaluateNumberTier("485001231231")).toBe("GOLD");
    expect(evaluateNumberTier("111212")).toBe("SILVER");
  });

  it("generates unique, bounded candidates with an active first item", () => {
    const values = generateVirtualNumbers("+48 500", "PLATINUM", 6);
    expect(values).toHaveLength(6);
    expect(new Set(values.map((item) => item.e164Number)).size).toBe(6);
    expect(values.filter((item) => item.isActive)).toHaveLength(1);
    expect(values.every((item) => item.tier === "PLATINUM")).toBe(true);
  });

  it("keeps illegal call transitions unchanged and supports the legal path", () => {
    const idle: CallState = { kind: "IDLE" };
    const dialing = transitionCall(idle, "dial", { targetAlias: "VIP-1234", outboundCli: "+48500123456" });
    expect(dialing.kind).toBe("DIALING");
    expect(transitionCall(idle, "answer")).toEqual(idle);
    const ringing = transitionCall(dialing, "ring");
    expect(ringing.kind).toBe("RINGING");
    expect(transitionCall(ringing, "answer").kind).toBe("ACTIVE");
  });
});
