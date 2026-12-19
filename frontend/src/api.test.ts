import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiClient,
  AuthenticationRequiredError,
  LocalAuthenticationRequiredError,
} from "./api";

describe("Telegram API authentication", () => {
  beforeEach(() => {
    sessionStorage.clear();
    window.Telegram = {
      WebApp: {
        initData: "signed-auth-data",
        ready: vi.fn(),
        expand: vi.fn(),
      },
    };
  });

  it("exchanges only signed initData and keeps the bearer token in session storage", async () => {
      const fetchMock = vi.fn(async (url: string) => {
        if (url === "/v1/me") {
        return new Response("Unauthorized", { status: 401 });
      }
        if (url === "/v1/auth/session") {
          return new Response(
            JSON.stringify({
              access_token: "opaque-session-token",
              expires_at: new Date(Date.now() + 60_000).toISOString(),
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        throw new Error(`Unexpected fetch call to ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const client = new ApiClient();

    await client.initialize();

    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/auth/session",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ init_data: "signed-auth-data" }),
      }),
    );
    expect(sessionStorage.getItem("deutsch-lehrer-mini-session")).toContain("opaque-session-token");
  });

  it("requires a fresh Mini App launch when authentication data was replayed", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "replayed" }), { status: 409 })),
    );
    const client = new ApiClient();

    await expect(client.initialize()).rejects.toBeInstanceOf(AuthenticationRequiredError);
  });

  it("offers local first-run setup when no Telegram initData is present", async () => {
    window.Telegram = {
      WebApp: { initData: "", ready: vi.fn(), expand: vi.fn() },
    };
      const fetchMock = vi.fn(async (url: string) => {
        if (url === "/v1/auth/local/status") {
          return new Response(JSON.stringify({ setup_required: true }), { status: 200 });
        }
        if (url === "/v1/me") {
          return new Response(JSON.stringify({ detail: "Unauthorized" }), { status: 401 });
        }
        return new Response("OK", { status: 200 });
      });
    vi.stubGlobal("fetch", fetchMock);

    const client = new ApiClient();

    await expect(client.initialize()).rejects.toMatchObject({
      setupRequired: true,
    } satisfies Partial<LocalAuthenticationRequiredError>);
  });

  it("uses bypass mode when LOCAL_AUTH_BYPASS is enabled", async () => {
    window.Telegram = {
      WebApp: { initData: "", ready: vi.fn(), expand: vi.fn() },
    };
    const fetchMock = vi.fn(async () => new Response("OK", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const client = new ApiClient();

    await client.initialize();

    expect(fetchMock).toHaveBeenCalledWith("/v1/me", expect.any(Object));
    expect(client.isLocalSession()).toBe(false);
  });

  it("stores local sessions and posts the password only to the local auth endpoint", async () => {
    window.Telegram = {
      WebApp: { initData: "", ready: vi.fn(), expand: vi.fn() },
    };
    const token = "local-opaque-session-token";
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          access_token: token,
          expires_at: new Date(Date.now() + 60_000).toISOString(),
        }),
        { status: 201, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const client = new ApiClient();

    await client.setupLocalPassword("correct horse battery staple");

    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/auth/local/setup",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ password: "correct horse battery staple" }),
      }),
    );
    expect(client.isLocalSession()).toBe(true);
    expect(sessionStorage.getItem("deutsch-lehrer-mini-session")).toContain(token);
    await client.initialize();
    expect(fetchMock).toHaveBeenCalledOnce();
  });
});