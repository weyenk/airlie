#!/usr/bin/env node
// One-time copy of jobs and job_events from the restored Airlie Postgres into
// the file-backed PGlite volume. Prints row counts only.

import { mkdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { PGlite } from "@electric-sql/pglite";
import pg from "pg";

const dataDir = process.env.HUB_DATA_DIR?.trim() || "/data/pglite";
const databaseUrl = process.env.DATABASE_URL?.trim();
if (!databaseUrl) {
  console.error("DATABASE_URL is required for the copy");
  process.exit(1);
}

const sslmode = new URL(databaseUrl).searchParams.get("sslmode");
if (sslmode !== "require" && sslmode !== "verify-full") {
  console.error("DATABASE_URL must include sslmode=require or sslmode=verify-full");
  process.exit(1);
}

const jobColumns = [
  "id",
  "version",
  "tenant_id",
  "kind",
  "status",
  "payload",
  "result",
  "error_message",
  "created_by",
  "channel",
  "channel_ref",
  "worker_id",
  "claimed_at",
  "heartbeat_at",
  "finished_at",
  "created_at",
  "updated_at",
  "attempts",
];
const eventColumns = ["id", "job_id", "seq", "kind", "payload", "created_at"];

function placeholders(count, offset = 0) {
  return Array.from({ length: count }, (_, i) => `$${i + 1 + offset}`).join(", ");
}

function jsonValue(value) {
  if (value == null) return null;
  return typeof value === "string" ? value : JSON.stringify(value);
}

const source = new pg.Client({
  connectionString: databaseUrl,
  ssl: sslmode === "verify-full" ? { rejectUnauthorized: true } : { rejectUnauthorized: false },
});

await source.connect();
try {
  const jobs = await source.query(`SELECT ${jobColumns.join(", ")} FROM jobs ORDER BY created_at ASC`);
  const events = await source.query(
    `SELECT ${eventColumns.join(", ")} FROM job_events ORDER BY job_id ASC, seq ASC`,
  );

  mkdirSync(dataDir, { recursive: true });
  const dest = new PGlite(dataDir);
  const migrationsDir = join(dirname(fileURLToPath(import.meta.url)), "../migrations");
  await dest.exec(readFileSync(join(migrationsDir, "001_jobs.sql"), "utf8"));
  await dest.exec(readFileSync(join(migrationsDir, "002_job_attempts.sql"), "utf8"));
  await dest.exec("DELETE FROM job_events");
  await dest.exec("DELETE FROM jobs");

  for (const row of jobs.rows) {
    await dest.query(
      `INSERT INTO jobs (${jobColumns.join(", ")})
       VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7::jsonb, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)`,
      jobColumns.map((column) => {
        if (column === "payload" || column === "result") return jsonValue(row[column]);
        return row[column];
      }),
    );
  }
  for (const row of events.rows) {
    await dest.query(
      `INSERT INTO job_events (${eventColumns.join(", ")})
       VALUES ($1, $2, $3, $4, $5::jsonb, $6)`,
      eventColumns.map((column) => (column === "payload" ? jsonValue(row[column]) : row[column])),
    );
  }

  const destJobs = await dest.query("SELECT count(*)::int AS n FROM jobs");
  const destEvents = await dest.query("SELECT count(*)::int AS n FROM job_events");
  const queued = await dest.query("SELECT count(*)::int AS n FROM jobs WHERE status = 'queued'");
  const running = await dest.query("SELECT count(*)::int AS n FROM jobs WHERE status = 'running'");
  await dest.close();

  console.log(
    JSON.stringify({
      source_jobs: jobs.rows.length,
      source_events: events.rows.length,
      dest_jobs: destJobs.rows[0].n,
      dest_events: destEvents.rows[0].n,
      dest_queued: queued.rows[0].n,
      dest_running: running.rows[0].n,
    }),
  );
} finally {
  await source.end();
}
