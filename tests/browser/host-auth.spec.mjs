import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE);
const baseUrl = process.env.D2D_HOST_BASE_URL || "http://127.0.0.1:18766";
const adminPassword = process.env.D2D_E2E_PASSWORD;
const tenantBPassword = process.env.D2D_TENANT_B_PASSWORD;
const viewerPassword = process.env.D2D_VIEWER_PASSWORD;
const containerName = process.env.D2D_E2E_CONTAINER || "d2d-secure-host";
const expectedEvidenceId = process.env.D2D_E2E_EXPECT_EVIDENCE_ID || "";
const expectedTraceId = process.env.D2D_E2E_EXPECT_TRACE_ID || "";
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
  const uiQueryResponsePromise = page.waitForResponse(
    (response) => response.url().endsWith("/api/query") && response.request().method() === "POST",
  );
  await page.locator("#query-form button[type=submit]").click();
  const uiQueryResponse = await uiQueryResponsePromise;
  const uiQueryBody = await uiQueryResponse.text();
  assert.equal(uiQueryResponse.status(), 200, `query UI request failed: ${uiQueryBody}`);
  await page.waitForFunction(() => document.querySelector("#query-result")?.textContent?.includes('"rows"'));
  assert.match(await page.locator("#query-result").innerText(), /4/);

  const queryResult = await page.evaluate(async (csrf) => {
    const response = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ question: "count rows in sales" }),
    });
    return { status: response.status, body: await response.json() };
  }, adminLogin.body.csrf_token);
  assert.equal(queryResult.status, 200);
  assert.deepEqual(queryResult.body.rows, [[4]]);
  const evidenceId = queryResult.body.evidence_id;
  assert.ok(evidenceId, "query must persist evidence");

  const evidenceResponse = await page.request.get(
    `${baseUrl}/api/evidence/${encodeURIComponent(evidenceId)}`,
  );
  assert.equal(evidenceResponse.status(), 200);
  assert.equal((await evidenceResponse.json()).evidence_id, evidenceId);

  if (expectedEvidenceId) {
    const persistedEvidence = await page.request.get(
      `${baseUrl}/api/evidence/${encodeURIComponent(expectedEvidenceId)}`,
    );
    assert.equal(persistedEvidence.status(), 200, "evidence must survive restore and image changes");
  }

  const decisionPayload = {
    question: "count rows in sales",
    evidence_id: evidenceId,
    decision: {
      action: "Review current sales",
      rationale: "Use the verified sales count as a baseline for manual review.",
      evidence_ids: [evidenceId],
      confidence: "medium",
      alternatives: [{
        action: "Keep the current approach",
        trade_off: "Could miss a material change in sales.",
      }],
      reversal_conditions: ["Reconsider when the next verified sales count changes."],
      caveats: [],
    },
    claims: [{
      claim_id: "sales-count",
      statement: "The sales count is 4.",
      evidence_ids: [evidenceId],
      kind: "fact",
    }],
  };
  const decisionResult = await page.evaluate(async ({ csrf, payload }) => {
    const response = await fetch("/api/decisions", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(payload),
    });
    return { status: response.status, body: await response.json() };
  }, { csrf: adminLogin.body.csrf_token, payload: decisionPayload });
  assert.equal(decisionResult.status, 200, JSON.stringify(decisionResult.body));
  const traceId = decisionResult.body.trace?.trace_id;
  assert.ok(traceId, "decision submission must persist a trace");

  const traceResponse = await page.request.get(
    `${baseUrl}/api/traces/${encodeURIComponent(traceId)}`,
  );
  assert.equal(traceResponse.status(), 200);
  assert.equal((await traceResponse.json()).trace_id, traceId);

  if (expectedTraceId) {
    const persistedTrace = await page.request.get(
      `${baseUrl}/api/traces/${encodeURIComponent(expectedTraceId)}`,
    );
    assert.equal(persistedTrace.status(), 200, "decision trace must survive restore and image changes");
  }

  console.log(`COMPOSE_EVIDENCE_ID=${evidenceId}`);
  console.log(`COMPOSE_DECISION_TRACE_ID=${traceId}`);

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
  await page.locator("#app-panel").waitFor({ state: "visible" });
  await page.locator("#login-panel").waitFor({ state: "hidden" });
  assert.equal(await page.locator("#query-section").isVisible(), false);

  const viewerSchema = await page.evaluate(async () => {
    const response = await fetch("/api/schema", { credentials: "same-origin" });
    return { status: response.status, body: await response.json() };
  });
  assert.equal(
    viewerSchema.status,
    200,
    `viewer schema request failed: ${JSON.stringify(viewerSchema.body)}`,
  );
  const viewerQuery = await page.evaluate(async (csrf) => {
    const response = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ question: "count rows in sales" }),
    });
    return response.status;
  }, viewerLogin.body.csrf_token);
  assert.equal(viewerQuery, 403, `viewer role must not execute queries; received ${viewerQuery}`);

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

  const authDbPath = process.env.D2D_E2E_AUTH_DB ?? "";
  assert.ok(
    ["", "/data/auth/auth.sqlite", "/data/auth.sqlite"].includes(authDbPath),
    "D2D_E2E_AUTH_DB must identify a supported browser-host auth database path",
  );
  execFileSync("docker", [
    "exec", "-e", `D2D_E2E_AUTH_DB=${authDbPath}`, containerName, "python", "-c",
    "import os,sqlite3; p=os.environ.get('D2D_E2E_AUTH_DB'); candidates=[x for x in ('/data/auth/auth.sqlite','/data/auth.sqlite') if os.path.isfile(x)]; assert p or len(candidates)==1, candidates; p=p or candidates[0]; assert p in candidates, (p,candidates); c=sqlite3.connect(p); c.execute('UPDATE sessions SET expires_at=0'); c.commit(); c.close()",
  ]);
  const expiredSession = await page.request.get(`${baseUrl}/api/schema`);
  assert.equal(expiredSession.status(), 401, "expired sessions must no longer authorize Engine access");

  console.log("PASS: browser setup/login, cookie flags, Host/Origin, CSRF, query/evidence/decision/trace, role authorization, cross-tenant login denial, tenant override rejection, throttling, logout revocation, and session expiry.");
} finally {
  await browser.close();
}
