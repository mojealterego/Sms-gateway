import { describe, expect, it } from "vitest";
import {
  countSmsSegments,
  createClientIdempotencyKey,
  normalizeRecipientForThread,
  stripPolishDiacritics,
} from "./appUtils";

describe("SMS UI utilities", () => {
  it("counts a single GSM-7 segment at the 160-septet boundary", () => {
    const result = countSmsSegments("A".repeat(160));
    expect(result.encoding).toBe("GSM7");
    expect(result.units).toBe(160);
    expect(result.parts).toBe(1);
    expect(result.maxPerPart).toBe(160);
  });

  it("uses concatenated GSM-7 capacity after 160 septets", () => {
    const result = countSmsSegments("A".repeat(161));
    expect(result.encoding).toBe("GSM7");
    expect(result.units).toBe(161);
    expect(result.parts).toBe(2);
    expect(result.maxPerPart).toBe(153);
  });

  it("counts GSM-7 extension characters as two septets", () => {
    const result = countSmsSegments("^".repeat(81));
    expect(result.encoding).toBe("GSM7");
    expect(result.chars).toBe(81);
    expect(result.units).toBe(162);
    expect(result.parts).toBe(2);
  });

  it("counts UCS-2 code units and multipart boundary correctly", () => {
    const one = countSmsSegments("ą".repeat(70));
    const two = countSmsSegments("ą".repeat(71));
    expect(one.encoding).toBe("UCS2");
    expect(one.parts).toBe(1);
    expect(two.encoding).toBe("UCS2");
    expect(two.parts).toBe(2);
    expect(two.maxPerPart).toBe(67);
  });

  it("counts surrogate pairs as two UTF-16 code units", () => {
    const result = countSmsSegments("😀");
    expect(result.encoding).toBe("UCS2");
    expect(result.chars).toBe(2);
    expect(result.units).toBe(2);
  });

  it("returns zero segments for an empty draft", () => {
    const result = countSmsSegments("");
    expect(result.parts).toBe(0);
    expect(result.units).toBe(0);
  });

  it("transliterates Polish diacritics before the GSM-7 estimate", () => {
    const normalized = stripPolishDiacritics("Zażółć gęślą jaźń Łódź đ Đ");
    expect(normalized).toBe("Zazolc gesla jazn Lodz d D");
    expect(countSmsSegments(normalized).encoding).toBe("GSM7");
  });

  it("normalizes nine-digit national recipient numbers", () => {
    expect(normalizeRecipientForThread("600 111 222")).toBe("+48600111222");
    expect(normalizeRecipientForThread("600-111-222")).toBe("+48600111222");
  });

  it("normalizes 48 and 0048 international prefixes", () => {
    expect(normalizeRecipientForThread("48600111222")).toBe("+48600111222");
    expect(normalizeRecipientForThread("0048600111222")).toBe("+48600111222");
  });

  it("does not rewrite unrelated or invalid input", () => {
    expect(normalizeRecipientForThread("+48600111222")).toBe("+48600111222");
    expect(normalizeRecipientForThread("abc")).toBe("abc");
  });
});


describe("client idempotency keys", () => {
  it("generates RFC 4122 version-4 UUID values", () => {
    expect(createClientIdempotencyKey()).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i,
    );
  });
});
