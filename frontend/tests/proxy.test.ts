// @vitest-environment node
import { describe, expect, it } from "vitest";
import { DEFAULT_API_URL, resolveApiTarget } from "../vite.proxy.ts";

describe("resolveApiTarget", () => {
  it("defaults to the local API", () => {
    expect(resolveApiTarget(undefined)).toBe("http://127.0.0.1:8000");
    expect(resolveApiTarget("   ")).toBe(DEFAULT_API_URL);
  });

  it("accepts loopback origins only", () => {
    expect(resolveApiTarget("http://127.0.0.1:8765")).toBe("http://127.0.0.1:8765");
    expect(resolveApiTarget("http://localhost:9000")).toBe("http://localhost:9000");
    expect(resolveApiTarget("http://[::1]:8000")).toBe("http://[::1]:8000");
  });

  it.each([
    "http://example.com:8000",
    "http://192.168.1.20:8000",
    "http://0.0.0.0:8000",
    "http://10.0.0.5",
    "http://127.0.0.1.evil.example",
    "http://localhost.evil.example",
    "https://127.0.0.1:8000",
    "ftp://127.0.0.1",
    "not a url",
    "//127.0.0.1:8000",
  ])("refuses %s", (value) => {
    expect(() => resolveApiTarget(value)).toThrow(/AGENTTRACE_API_URL/);
  });

  it("refuses credentials, paths, queries and fragments", () => {
    for (const value of [
      "http://user:pw@127.0.0.1:8000",
      "http://127.0.0.1:8000/api",
      "http://127.0.0.1:8000/?x=1",
      "http://127.0.0.1:8000/#frag",
    ]) {
      expect(() => resolveApiTarget(value)).toThrow(/bare origin/);
    }
  });

  it("never echoes the value it refused (it might hold a secret)", () => {
    const secret = "hunter2-super-secret";
    for (const value of [`http://admin:${secret}@example.com`, `http://127.0.0.1:8000/${secret}`, `${secret} not a url`]) {
      try {
        resolveApiTarget(value);
        expect.unreachable();
      } catch (error) {
        expect(String((error as Error).message)).not.toContain(secret);
      }
    }
  });
});
