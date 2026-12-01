import assert from "node:assert/strict";
import { chromium } from "playwright";

const baseUrl = process.env.D2D_BASE_URL || "https://127.0.0.1:8765";
const token = process.env.D2D_TOKEN;
const verifyRestore = process.env.D2D_VERIFY_RESTORE === "1";
const expectedError = process.env.D2D_EXPECT_ERROR_CODE;
assert.ok(token && token.length >= 32, "D2D_TOKEN must be supplied by the workflow environment");

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ ignoreHTTPSErrors: true });
if (process.env.D2D_TEST_STALE_TOKEN_RACE === "1") {
  let releaseStaleUnauthorized;
  let markInitialRequestStarted;
  const staleUnauthorized = new Promise((resolve) => {
    releaseStaleUnauthorized = resolve;
  });
  const initialRequestStarted = new Promise((resolve) => {
    markInitialRequestStarted = resolve;
  });
  await page.route("**/health", async (route) => {
    if (!route.request().headers().authorization) {
      markInitialRequestStarted();
      await staleUnauthorized;
      await route.fulfill({
        status: 401,
        contentType: "application/json",
        body: JSON.stringify({ error: "unauthorized" }),
      });
      return;
    }
    await route.continue();
  });
  await page.goto(baseUrl);
  await initialRequestStarted;
  await page.locator("#api-token").fill(token);
  await page.evaluate(() => refresh());
  releaseStaleUnauthorized();
  await page.waitForTimeout(100);
  await page.evaluate(() => refresh());
  assert.equal(
    await page.locator("#api-token").inputValue(),
    token,
    "a stale unauthenticated refresh response cleared the newly entered API token",
  );
} else {
  await page.goto(baseUrl);
}
page.on("requestfailed", (request) => {
  console.error("Browser request failed:", request.url(), request.failure()?.errorText);
});
page.on("console", (message) => {
  if (message.type() === "error") console.error("Browser console error:", message.text());
});
try {
  await page.goto(baseUrl);
  await page.locator("#api-token").fill(token);
  const refreshType = await page.evaluate(() => typeof window.refresh);
  console.log("Browser refresh hook:", refreshType);
  await page.evaluate(() => refresh());
  await page.waitForTimeout(500);
  const statusText = await page.locator("#status").innerText();
  if (statusText !== "API ready" && !expectedError) {
    const health = await page.evaluate(async () => {
      const response = await fetch("/health", {
        headers: { Authorization: "Bearer " + document.querySelector("#api-token").value },
      });
      return { status: response.status, body: await response.text() };
    });
    const ready = await page.evaluate(async () => {
      const response = await fetch("/ready", {
        headers: { Authorization: "Bearer " + document.querySelector("#api-token").value },
      });
      return { status: response.status, body: await response.text() };
    });
    throw new Error(`API status was ${statusText}; refresh=${refreshType}; health=${JSON.stringify(health)}; ready=${JSON.stringify(ready)}`);
  }

  if (expectedError) {
    const question = expectedError === "invalid_input" ? "   " : "count rows in sales";
    await page.locator("#question").fill(question);
    await page.getByRole("button", { name: "Run query" }).click();
    const expectedMessages = {
      invalid_input: "Enter a non-empty question and check the request format and size.",
      query_abstained: "The model abstained because the request is unsupported or ambiguous. Refine the question and try again.",
      query_timeout: "Query timed out. Reduce the query scope or retry later.",
      model_unavailable: "The configured model is unavailable. Check Ollama and the exact configured model tag.",
    };
    const expectedMessage = expectedMessages[expectedError];
    assert.ok(expectedMessage, `Unsupported deployed error state: ${expectedError}`);
    await page.getByText(expectedMessage).waitFor({ timeout: 10000 });
    console.log(`PASS: installed browser surfaced ${expectedError} from the deployed REST endpoint`);
  } else if (verifyRestore) {
    await page.locator("#history li button").first().waitFor({ timeout: 10000 });
    await page.locator("#decision-traces li button").first().waitFor({ timeout: 10000 });
    await page.locator("#decision-traces li button").first().click();
    await page.waitForFunction(() => document.querySelector("#decision-trace-detail")?.textContent?.includes("trace_id"));
    assert.match(await page.locator("#history").innerText(), /count rows in sales/i);
    assert.match(await page.locator("#decision-traces").innerText(), /Review sales/);
    console.log("PASS: restored browser session can read persisted query history and DecisionTrace");
  } else {
    await page.locator("#question").fill("count rows in sales");
    await page.getByRole("button", { name: "Run query" }).click();
    await page.getByText("Query completed with persisted evidence.").waitFor({ timeout: 30000 });
    assert.equal(await page.locator("#result tbody td").first().innerText(), "4");

    await page.locator("#decision-action").fill("Review sales");
    await page.locator("#decision-rationale").fill("The synthetic sales table contains four rows.");
    await page.locator("#decision-claim").fill("The sales table contains 4 rows.");
    await page.locator("#decision-alternative").fill("Keep the current process");
    await page.locator("#decision-tradeoff").fill("May delay a process change.");
    await page.locator("#decision-reversal").fill("Reassess after the next weekly sales review.");
    await page.getByRole("button", { name: "Verify and save decision" }).click();
    await page.getByText(/Decision verified and saved/).waitFor({ timeout: 15000 });
    await page.locator("#decision-traces li button").filter({ hasText: "Review sales" }).waitFor();
    assert.match(await page.locator("#history").innerText(), /count rows in sales/i);
    console.log("PASS: TLS browser golden path completed query, evidence persistence, human decision, and trace listing");
  }
} finally {
  await browser.close();
}
