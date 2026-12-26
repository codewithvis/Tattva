import { defineConfig, devices } from "@playwright/test";
import os from "os";
import path from "path";

const testDataDir = path.join(os.tmpdir(), "tattva-playwright", String(process.pid));

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  retries: 0,
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL || "http://127.0.0.1:3001",
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: `"${process.env.TATTVA_PYTHON || "python"}" -m uvicorn src.api.main:app --host 127.0.0.1 --port 8001`,
      cwd: "..",
      url: "http://127.0.0.1:8001/api/v1/health",
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        TATTVA_ENV: "test",
        TATTVA_ENABLE_BACKGROUND_WORKER: "false",
        EMBEDDING_BACKEND: "hashing",
        EMBEDDING_MODEL: "hashing-384",
        VECTOR_BACKEND: "numpy",
        GEMINI_API_KEY: "",
        SQLITE_DB_PATH: path.join(testDataDir, "tattva.db"),
        VECTORSTORE_DIR: path.join(testDataDir, "vectorstore"),
        UPLOADED_DOCS_DIR: path.join(testDataDir, "uploads"),
      },
    },
    {
      command: "npm run start:e2e",
      url: "http://127.0.0.1:3001",
      reuseExistingServer: false,
      timeout: 120_000,
      env: { TATTVA_API_URL: "http://127.0.0.1:8001" },
    },
  ],
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
