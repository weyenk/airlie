import type { Queryable } from "./types.js";

/** PGlite adapter for contract tests (implements Queryable + transaction helpers). */
export class PgliteQueryable implements Queryable {
  constructor(private readonly pglite: { query: (sql: string, params?: unknown[]) => Promise<{ rows: unknown[] }> }) {}

  async query<T = unknown>(text: string, params?: unknown[]): Promise<{ rows: T[]; rowCount: number | null }> {
    const result = await this.pglite.query(text, params);
    return { rows: result.rows as T[], rowCount: result.rows.length };
  }
}
