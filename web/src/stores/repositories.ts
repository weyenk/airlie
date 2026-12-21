import { defineStore } from "pinia";
import { computed } from "vue";
import { hideRepo, personRepositories, unhideRepo, type PersonRepos } from "@/api/sources";
import { liveResource } from "./live";

/** The person's repositories (integrations and extras), current through the live feed on the `chat` topic. */
export const useRepositories = defineStore("repositories", () => {
  let wantRefresh = false;
  const live = liveResource("chat", () => personRepositories(wantRefresh));
  const view = computed<PersonRepos | null>(() => live.data.value ?? null);
  const loaded = computed(() => live.data.value !== undefined);
  const hidden = computed<Set<string>>(
    () => new Set((live.data.value?.hidden_repos ?? []).map((repo) => repo.toLowerCase())),
  );

  /** Every repository the panel lists: each source's visible repositories, then extras (pin order is extras
   * only). A hidden repository stays on the server but leaves the panel's lists here. */
  const shown = computed<string[]>(() => {
    const value = live.data.value;
    if (!value) return [];
    const fromSources = (value.sources ?? []).flatMap((s) =>
      s.repositories
        .filter((r) => !r.hidden && !hidden.value.has(r.repo.toLowerCase()))
        .map((r) => r.repo),
    );
    const extras = value.extras.filter((repo) => !hidden.value.has(repo.toLowerCase()));
    return [...fromSources, ...extras];
  });

  /** Every listed source repository with its source, for the manage dialog's rows. */
  const all = computed<{ repo: string; source: string; private: boolean; hidden: boolean }[]>(() => {
    const value = live.data.value;
    if (!value) return [];
    return (value.sources ?? []).flatMap((s) =>
      s.repositories.map((r) => ({
        repo: r.repo,
        source: s.name,
        private: r.private,
        hidden: r.hidden || hidden.value.has(r.repo.toLowerCase()),
      })),
    );
  });

  /** Hide or restore `repo`, then reload the listing. */
  async function setHidden(source: string, repo: string, hidden: boolean): Promise<void> {
    if (hidden) await hideRepo(source, repo);
    else await unhideRepo(source, repo);
    await live.refresh();
  }

  async function refresh(): Promise<void> {
    wantRefresh = true;
    try {
      await live.refresh();
    } finally {
      wantRefresh = false;
    }
  }

  async function reload(): Promise<void> {
    await live.refresh();
  }

  return {
    view,
    loaded,
    hidden,
    shown,
    all,
    setHidden,
    error: live.error,
    refresh,
    reload,
  };
});
