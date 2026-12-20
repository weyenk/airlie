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

  /** Every repository the panel lists: each source's visible repositories, then extras (pin order is extras
   * only). A hidden repository stays on the server but leaves the panel's lists here. */
  const shown = computed<string[]>(() => {
    const value = live.data.value;
    if (!value) return [];
    const fromSources = (value.sources ?? []).flatMap((s) =>
      s.repositories.filter((r) => !r.hidden).map((r) => r.repo),
    );
    return [...fromSources, ...value.extras];
  });

  /** Every listed repository with its source, for the manage dialog's rows. */
  const all = computed<{ repo: string; source: string; private: boolean; hidden: boolean }[]>(() => {
    const value = live.data.value;
    if (!value) return [];
    return (value.sources ?? []).flatMap((s) =>
      s.repositories.map((r) => ({ repo: r.repo, source: s.name, private: r.private, hidden: r.hidden })),
    );
  });

  /** Hide or restore `repo`; the server's answer replaces the listing whole. */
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
    shown,
    all,
    setHidden,
    error: live.error,
    refresh,
    reload,
  };
});
