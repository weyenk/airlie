import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import request from "supertest";
import { afterEach, describe, expect, it } from "vitest";
import { loadConfigForTests } from "../src/config.js";
import { createApp } from "../src/createApp.js";
import { openHubStore } from "../src/store.js";
import { enqueueStudio, tenantAuth } from "./helpers.js";

const dirs: string[] = [];

afterEach(() => {
  for (const dir of dirs.splice(0)) {
    rmSync(dir, { recursive: true, force: true });
  }
});

describe("file-backed PGlite store", () => {
  it("keeps an enqueued job after the store is closed and reopened", async () => {
    const dataDir = mkdtempSync(join(tmpdir(), "hub-pglite-"));
    dirs.push(dataDir);
    const config = loadConfigForTests({ dataDir });

    const first = await openHubStore(dataDir);
    const app = createApp({ config, db: first.db });
    const jobId = await enqueueStudio(app, config.tenantServiceKeys.lhr!, "alice");
    await first.close();

    const second = await openHubStore(dataDir);
    const reopened = createApp({ config, db: second.db });
    const res = await request(reopened)
      .get(`/api/v1/jobs/${jobId}`)
      .set(tenantAuth(config.tenantServiceKeys.lhr!, "alice"));
    await second.close();

    expect(res.status).toBe(200);
    expect(res.body.job.id).toBe(jobId);
    expect(res.body.job.status).toBe("queued");
  });
});
