import { loadConfig } from "./config.js";
import { createApp } from "./createApp.js";
import { openHubStore } from "./store.js";

const config = loadConfig();
const store = await openHubStore(config.dataDir);
const app = createApp({ config, db: store.db });

export default app;

if (!process.env.VERCEL) {
  const port = Number(process.env.PORT ?? "8787");
  const host = process.env.HOST ?? "0.0.0.0";
  const server = app.listen(port, host, () => {
    console.log(`airlie-hub listening on ${host}:${port}`);
  });

  // Containers send SIGTERM before SIGKILL. Close PGlite so the volume is
  // consistent if a lease is still held; the next boot requeues lapsed jobs.
  const shutdown = (signal: NodeJS.Signals) => {
    console.log(`airlie-hub ${signal}, closing`);
    server.close(() => {
      void store.close().then(
        () => process.exit(0),
        (err: unknown) => {
          console.error("pglite close failed", err);
          process.exit(1);
        },
      );
    });
  };
  process.on("SIGTERM", shutdown);
  process.on("SIGINT", shutdown);
}
