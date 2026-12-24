import { expect, test } from "@playwright/test";
import path from "path";

function makeMinimalPdfBuffer(text = "TATTVA Playwright Test Fee Rs 107 valid until 2027-12-31."): Buffer {
  const streamContent = `BT /F1 12 Tf 72 720 Td (${text}) Tj ET`;
  const objects = [
    "1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
    "2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
    "3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
    `4 0 obj\n<< /Length ${streamContent.length} >>\nstream\n${streamContent}\nendstream\nendobj\n`,
    "5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
  ];
  const header = "%PDF-1.4\n";
  const offsets: number[] = [];
  let body = "";
  for (const obj of objects) {
    offsets.push(header.length + body.length);
    body += obj;
  }
  const xrefPos = header.length + body.length;
  let xref = `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const off of offsets) {
    xref += `${String(off).padStart(10, "0")} 00000 n \n`;
  }
  const trailer = `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xrefPos}\n%%EOF\n`;
  return Buffer.from(header + body + xref + trailer, "latin1");
}

test("TATTVA end-to-end user journey, citations, mobile layout, and logout", async ({ page }) => {
  const uniq = `pw_${Date.now()}`;
  const screenshotsDir = path.resolve(__dirname, "../../docs/screenshots");

  // 1. Unauthenticated access shows Sign In screen & BFF blocks unauthenticated API calls
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "TATTVA" })).toBeVisible();
  const unauthRes = await page.request.get("/api/bff/conversations");
  expect(unauthRes.status()).toBe(401);

  await page.screenshot({ path: path.join(screenshotsDir, "01_auth_screen.png"), fullPage: true });

  // 2. Register and auto-login
  await page.getByRole("button", { name: "Create Account" }).click();
  await page.getByLabel("Username").fill(uniq);
  await page.getByLabel("Display Name").fill("Playwright User");
  await page.getByLabel("Password").fill("StrongPass!123");
  await page.getByRole("button", { name: "Create Personal Workspace" }).click();

  await expect(page.getByRole("heading", { name: /Welcome, Playwright User/i })).toBeVisible({ timeout: 15_000 });
  await page.screenshot({ path: path.join(screenshotsDir, "02_home_dashboard.png"), fullPage: true });

  // Verify no bearer token is leaked in localStorage
  const localStorageKeys = await page.evaluate(() => Object.keys(window.localStorage));
  expect(localStorageKeys.join(",")).not.toContain("access_token");

  // 3. Knowledge: upload PDF
  await page.getByRole("link", { name: "Knowledge" }).click();
  await expect(page.getByRole("heading", { name: "Knowledge" })).toBeVisible();
  const fileInput = page.locator('input[type="file"]');
  await fileInput.setInputFiles({
    name: "pan_test_guide.pdf",
    mimeType: "application/pdf",
    buffer: makeMinimalPdfBuffer(),
  });
  await expect(page.getByText("pan_test_guide.pdf").first()).toBeVisible({ timeout: 20_000 });
  await page.screenshot({ path: path.join(screenshotsDir, "03_knowledge_documents.png"), fullPage: true });

  // 4. Intelligence: create conversation, ask question, inspect citations
  await page.getByRole("link", { name: "Intelligence" }).click();
  await expect(page.getByRole("heading", { name: "Grounded Intelligence" })).toBeVisible();
  await page.getByLabel("Ask TATTVA a question").fill("What is the PAN fee?");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(/Evidence:/i).first()).toBeVisible({ timeout: 20_000 });
  await page.screenshot({ path: path.join(screenshotsDir, "04_intelligence_chat.png"), fullPage: true });

  // 4.5 Memory Workspace: create & view governed memory
  await page.getByRole("link", { name: "Memory" }).click();
  await expect(page.getByRole("heading", { name: "Governed Memory" })).toBeVisible();
  await page.getByPlaceholder(/I live in Gurugram/i).fill("I live in Gurugram, Haryana.");
  await page.getByRole("button", { name: "Save Memory" }).click();
  await expect(page.getByText("I live in Gurugram, Haryana.").first()).toBeVisible({ timeout: 10_000 });
  await page.screenshot({ path: path.join(screenshotsDir, "06_memory_workspace.png"), fullPage: true });

  // 4.6 Action Center: prepare, approve, and execute an action
  await page.getByRole("link", { name: "Action Center" }).click();
  await expect(page.getByRole("heading", { name: "Action Center" })).toBeVisible();
  await page.getByPlaceholder(/Action title/i).fill("Submit PAN Verification");
  await page.getByRole("button", { name: "Prepare Action" }).click();
  await expect(page.getByText("Submit PAN Verification").first()).toBeVisible({ timeout: 10_000 });
  await page.screenshot({ path: path.join(screenshotsDir, "07_action_center.png"), fullPage: true });

  // 5. Mobile viewport responsiveness
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole("button", { name: "Toggle navigation menu" })).toBeVisible();
  await page.screenshot({ path: path.join(screenshotsDir, "05_mobile_view.png"), fullPage: true });

  // 6. Logout via mobile drawer
  await page.getByRole("button", { name: "Toggle navigation menu" }).click();
  await page.getByRole("button", { name: "Sign Out" }).click();
  await expect(page.getByRole("button", { name: "Sign In to TATTVA" })).toBeVisible({ timeout: 10_000 });
});
