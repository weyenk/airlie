import { describe, expect, it } from "vitest";
import { loadConfig } from "../src/config.js";

const secret = "x".repeat(32);

describe("loadConfig", () => {
  it("defaults HUB_DATA_DIR to /data/pglite and does not require DATABASE_URL", () => {
    const config = loadConfig({ BRIDGE_WORKER_SECRET: secret });
    expect(config.dataDir).toBe("/data/pglite");
  });

  it("uses HUB_DATA_DIR when set", () => {
    const config = loadConfig({
      BRIDGE_WORKER_SECRET: secret,
      HUB_DATA_DIR: "/tmp/hub-pglite",
    });
    expect(config.dataDir).toBe("/tmp/hub-pglite");
  });
});
