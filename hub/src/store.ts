import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { PGlite } from "@electric-sql/pglite";
import { PgliteQueryable } from "./db.js";
import type { Queryable } from "./types.js";

const migrationNames = ["001_jobs.sql", "002_job_attempts.sql"];

function migrationsDir(): string {
  const here = dirname(fileURLToPath(import.meta.url));
  const candidates = [join(here, "../migrations"), join(here, "../../migrations")];
  for (const dir of candidates) {
    if (existsSync(join(dir, migrationNames[0]!))) {
      return dir;
    }
  }
  throw new Error("hub migrations directory not found");
}

export async function openHubStore(dataDir: string): Promise<{
  db: Queryable;
  close: () => Promise<void>;
}> {
  mkdirSync(dataDir, { recursive: true });
  const pglite = new PGlite(dataDir);
  const dir = migrationsDir();
  for (const name of migrationNames) {
    await pglite.exec(readFileSync(join(dir, name), "utf8"));
  }
  return {
    db: new PgliteQueryable(pglite),
    close: () => pglite.close(),
  };
}
