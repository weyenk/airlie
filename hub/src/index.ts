import express from "express";
import { createPool, poolQueryable } from "./db.js";
import { loadConfig } from "./config.js";
import { createApp } from "./createApp.js";

const config = loadConfig();
const pool = createPool(config.databaseUrl);
const app = createApp({ config, db: poolQueryable(pool) });

export default app satisfies express.Express;

if (!process.env.VERCEL) {
  const port = Number(process.env.PORT ?? "8787");
  const host = process.env.HOST ?? "0.0.0.0";
  const server = app.listen(port, host, () => {
    console.log(`airlie-hub listening on ${host}:${port}`);
  });

  // Containers send SIGTERM before SIGKILL. Without a drain the pool is cut
  // mid-query and the lease on any in-flight job is left to expire on its own.
  const shutdown = (signal: NodeJS.Signals) => {
    console.log(`airlie-hub ${signal}, closing`);
    server.close(() => {
      void pool.end().then(
        () => process.exit(0),
        (err: unknown) => {
          console.error("pool.end() failed", err);
          process.exit(1);
        },
      );
    });
  };
  process.on("SIGTERM", shutdown);
  process.on("SIGINT", shutdown);
}
