import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE);
const baseUrl = process.env.D2D_HOST_BASE_URL || "http://127.0.0.1:18766";
const adminPassword = process.env.D2D_E2E_PASSWORD;
const tenantBPassword = process.env.D2D_TENANT_B_PASSWORD;
const viewerPassword = process.env.D2D_VIEWER_PASSWORD;
const containerName = process.env.D2D_E2E_CONTAINER || "d2d-secure-host";
assert.ok(adminPassword && adminPassword.length >= 16, "D2D_E2E_PASSWORD must be supplied");
assert.ok(tenantBPassword && tenantBPassword.length >= 16, "D2D_TENANT_B_PASSWORD must be supplied");
assert.ok(viewerPassword && viewerPassword.length >= 16, "D2D_VIEWER_PASSWORD must be supplied");

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext();
const page = await context.newPage();

async function signIn(username, password) {
  await page.locator("#username").fill(username);
  await page.locator("#password").fill(password);
  const responsePromise = page.waitForResponse(
    (response) => response.url().endsWith("/api/login") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Sign in" }).click();
  const response = await responsePromise;
  return { status: response.status(), body: await response.json() };
}

try {
  const unauthenticated = await page.request.get(`${baseUrl}/api/schema`);
  assert.equal(unauthenticated.status(), 401, "Engine routes must reject unauthenticated requests");

  const badHost = await page.request.get(baseUrl, {
    headers: { Host: "attacker.example" },
  });
  assert.equal(badHost.status(), 400, "unexpected Host must be rejected");

  const badOrigin = await page.request.post(`${baseUrl}/api/login-nonce`, {
    headers: { Origin: "https://attacker.example", "Content-Type": "application/json" },
    data: {},
  });
  assert.equal(badOrigin.status(), 403, "unexpected Origin must be rejected");

  await page.goto(baseUrl);
  await page.locator("#login-panel").waitFor({ state: "visible" });
  assert.equal(await page.locator("#app-panel").isVisible(), false);

  const adminLogin = await signIn("admin", adminPassword);
  assert.equal(adminLogin.status, 200);
  assert.equal(adminLogin.body.user.roles.includes("admin"), true);
  await page.locator("#app-panel").waitFor({ state: "visible" });

  execFileSync("docker", [
    "exec", "-i", containerName, "sh", "-c",
    "mkdir -p /tmp/d2d-tenant-b && chmod 700 /tmp/d2d-tenant-b && d2d host bootstrap --tenant-root /tmp/d2d-tenant-b --auth-db /tmp/d2d-tenant-b/auth.sqlite --tenant-id tenant-b --username tenant-b-admin --password-stdin",
  ], { input: `${tenantBPassword}\n${tenantBPassword}\n`, encoding: "utf8" });
  const tenantBNonceResponse = await page.request.post(`${baseUrl}/api/login-nonce`, {
    headers: { Origin: baseUrl, "Content-Type": "application/json" },
    data: {},
  });
  assert.equal(tenantBNonceResponse.status(), 200);
  const tenantBNonce = (await tenantBNonceResponse.json()).nonce;
  const crossTenantLogin = await page.request.post(`${baseUrl}/api/login`, {
    headers: {
      Origin: baseUrl,
      "Content-Type": "application/json",
      "X-Login-CSRF": tenantBNonce,
    },
    data: { username: "tenant-b-admin", password: tenantBPassword },
  });
  assert.equal(crossTenantLogin.status(), 401, "a principal from another tenant must not authenticate here");

  const cookies = await context.cookies(baseUrl);
  const sessionCookie = cookies.find((cookie) => cookie.name === "d2d_session");
  assert.ok(sessionCookie, "login must issue a session cookie");
  assert.equal(sessionCookie.httpOnly, true);
  assert.equal(sessionCookie.sameSite, "Lax");
  assert.equal(sessionCookie.path, "/");
  assert.equal(sessionCookie.secure, false, "loopback HTTP must not claim the Secure attribute");

  const csrfRejected = await page.evaluate(async () => {
    const response = await fetch("/api/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    return response.status;
  });
  assert.equal(csrfRejected, 403, "state-changing routes must require CSRF tokens");

  await page.locator("#question").fill("count rows in sales");
  await page.locator("#query-form button[type=submit]").click();
  await page.waitForFunction(() => document.querySelector("#query-result")?.textContent?.includes('"rows"'));
  assert.match(await page.locator("#query-result").innerText(), /4/);

  const viewerUsername = `e2e-viewer-${Date.now()}`;
  const createViewer = await page.evaluate(async ({ csrf, username, password }) => {
    const response = await fetch("/api/admin/users", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({
        username,
        password,
        roles: ["viewer"],
      }),
    });
    return { status: response.status, body: await response.json() };
  }, { csrf: adminLogin.body.csrf_token, username: viewerUsername, password: viewerPassword });
  assert.equal(createViewer.status, 201);
  assert.deepEqual(createViewer.body.roles, ["viewer"]);

  await page.locator("#logout-button").click();
  await page.locator("#login-panel").waitFor({ state: "visible" });
  const revokedAfterLogout = await page.request.get(`${baseUrl}/api/schema`);
  assert.equal(revokedAfterLogout.status(), 401, "logout must revoke the server-side session");

  const viewerLogin = await signIn(viewerUsername, viewerPassword);
  assert.equal(viewerLogin.status, 200);
  assert.equal(viewerLogin.body.user.roles.includes("viewer"), true);
  assert.equal(await page.locator("#query-section").isVisible(), false);

  const viewerSchema = await page.request.get(`${baseUrl}/api/schema`);
  assert.equal(viewerSchema.status(), 200);
  const viewerQuery = await page.evaluate(async (csrf) => {
    const response = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ question: "count rows in sales" }),
    });
    return response.status;
  }, viewerLogin.body.csrf_token);
  assert.equal(viewerQuery, 403, "viewer role must not execute queries");

  const callerTenantOverride = await page.evaluate(async (csrf) => {
    const response = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ question: "count rows in sales", tenant_id: "another-tenant" }),
    });
    return response.status;
  }, viewerLogin.body.csrf_token);
  assert.equal(callerTenantOverride, 400, "callers must not supply tenant identity");

  const missingUser = `e2e-missing-${Date.now()}`;
  let lastLoginStatus = 0;
  for (let attempt = 0; attempt < 6; attempt += 1) {
    const nonceResponse = await page.request.post(`${baseUrl}/api/login-nonce`, {
      headers: { Origin: baseUrl, "Content-Type": "application/json" },
      data: {},
    });
    assert.equal(nonceResponse.status(), 200);
    const nonce = (await nonceResponse.json()).nonce;
    const rejected = await page.request.post(`${baseUrl}/api/login`, {
      headers: {
        Origin: baseUrl,
        "Content-Type": "application/json",
        "X-Login-CSRF": nonce,
      },
      data: { username: missingUser, password: "incorrect-password-value" },
    });
    lastLoginStatus = rejected.status();
    if (attempt < 5) assert.equal(lastLoginStatus, 401);
  }
  assert.equal(lastLoginStatus, 429, "repeated failed logins must be throttled");

  execFileSync("docker", [
    "exec", containerName, "python", "-c",
    "import sqlite3; c=sqlite3.connect('/data/auth/auth.sqlite'); c.execute('UPDATE sessions SET expires_at=0'); c.commit(); c.close()",
  ]);
  const expiredSession = await page.request.get(`${baseUrl}/api/schema`);
  assert.equal(expiredSession.status(), 401, "expired sessions must no longer authorize Engine access");

  console.log("PASS: browser setup/login, cookie flags, Host/Origin, CSRF, query, role authorization, cross-tenant login denial, tenant override rejection, throttling, logout revocation, and session expiry.");
} finally {
  await browser.close();
}
