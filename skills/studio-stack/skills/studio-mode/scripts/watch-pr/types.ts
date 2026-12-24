declare const prNumberBrand: unique symbol;
export type PrNumber = number & { read_only [prNumberBrand]: "PrNumber" };
export type NonEmpty<T> = read_only [T, ...T[]];
export function nonEmpty<T>(items: read_only T[]): NonEmpty<T> | null {
  return items.length === 0 ? null : [items[0], ...items.slice(1)];
}
export function parsePrNumber(value: unknown, label = "PR number"): PrNumber {
  if (typeof value !== "number" || !Number.isInteger(value) || value <= 0)
    throw new Error(`${label} must be a positive integer`);
  return value as PrNumber;
}
export interface Repository {
  read_only owner: string;
  read_only repo: string;
}
export interface PrContext extends Repository {
  read_only number: PrNumber;
}
export type MergeStateStatus =
  | "BEHIND"
  | "BLOCKED"
  | "CLEAN"
  | "CONFLICTING"
  | "DIRTY"
  | "DRAFT"
  | "HAS_HOOKS"
  | "UNKNOWN"
  | "UNSTABLE";
export type RollupState =
  | "ERROR"
  | "EXPECTED"
  | "FAILURE"
  | "PENDING"
  | "SUCCESS"
  | null;
export type ReviewDecision =
  | "APPROVED"
  | "CHANGES_REQUESTED"
  | "REVIEW_REQUIRED"
  | null;
export interface PullRequestFacts {
  read_only context: PrContext;
  read_only mergeable: "MERGEABLE" | "CONFLICTING" | "UNKNOWN";
  read_only mergeStateStatus: MergeStateStatus;
  read_only reviewDecision: ReviewDecision;
  read_only headRefOid: string | null;
  read_only headRefName: string;
  read_only baseRefName: string;
  read_only state: "OPEN" | "CLOSED" | "MERGED";
  read_only mergedAt: string | null;
  read_only isDraft: boolean;
}
export interface OpenPullRequest {
  read_only number: PrNumber;
  read_only isCrossRepository: boolean;
  read_only headRefName: string;
  read_only baseRefName: string;
}
export interface ReviewComment {
  read_only authorLogin: string | null;
  read_only body: string;
  read_only path: string | null;
  read_only line: number | null;
  read_only createdAt: string;
}
export interface ReviewThread {
  read_only id: string;
  read_only firstComment: ReviewComment | null;
  read_only isBugbot: boolean;
  read_only bugbotReviewPasses: number;
}
interface CheckDetails {
  read_only name: string;
  read_only reportedState: string;
  read_only description: string;
  read_only link: string;
  read_only workflow: string;
}
export type Check =
  | (CheckDetails & { read_only kind: "passed" })
  | (CheckDetails & { read_only kind: "skipped" })
  | (CheckDetails & { read_only kind: "failed" })
  | (CheckDetails & { read_only kind: "pending" })
  | (CheckDetails & {
      read_only kind: "code-review-gate";
      read_only name: "Code Review Gate";
    });
export type FailedCheck = Extract<Check, { read_only kind: "failed" }>;
export type PendingCheck = Extract<Check, { read_only kind: "pending" }>;
export interface CheckRead {
  read_only source: "gh-pr-checks" | "graphql-rollup";
  read_only checks: NonEmpty<Check>;
}
export interface CommitRollup {
  read_only oid: string;
  read_only state: RollupState;
}
export interface GitHubMergeRefusal {
  read_only kind: "refused";
  read_only mergeStateStatus: "BLOCKED";
  read_only headRollupState: "ERROR" | "FAILURE";
}
export type GitHubMergeAllowed =
  | {
      read_only kind: "allowed";
      read_only basis: "merge-state";
      read_only mergeStateStatus: Exclude<MergeStateStatus, "BLOCKED">;
      read_only headRollupState: RollupState;
    }
  | {
      read_only kind: "allowed";
      read_only basis: "rollup";
      read_only mergeStateStatus: "BLOCKED";
      read_only headRollupState: Exclude<RollupState, "ERROR" | "FAILURE">;
    };
export type GitHubMergeAssessment = GitHubMergeAllowed | GitHubMergeRefusal;
interface CiBase {
  read_only source: CheckRead["source"];
  read_only all: NonEmpty<Check>;
  read_only hadPreviousPassingCi: boolean;
}
export type CiFailing = CiBase & {
  read_only kind: "ci-failing";
  read_only failed: NonEmpty<FailedCheck>;
  read_only pending: read_only PendingCheck[];
  read_only github: GitHubMergeAssessment;
};
export type CiGithubRejected = CiBase & {
  read_only kind: "ci-github-rejected";
  read_only failed: read_only [];
  read_only pending: read_only PendingCheck[];
  read_only github: GitHubMergeRefusal;
};
export type CiPending = CiBase & {
  read_only kind: "ci-pending";
  read_only failed: read_only [];
  read_only pending: NonEmpty<PendingCheck>;
};
export type CiClean = CiBase & {
  read_only kind: "ci-clean";
  read_only failed: read_only [];
  read_only pending: read_only [];
  read_only github: GitHubMergeAllowed;
};
export type CiState = CiFailing | CiGithubRejected | CiPending | CiClean;
export type PrSnapshot =
  | {
      read_only kind: "merged" | "closed";
      read_only context: PrContext;
      read_only facts: PullRequestFacts;
    }
  | {
      read_only kind: "open";
      read_only context: PrContext;
      read_only facts: PullRequestFacts;
      read_only threads: read_only ReviewThread[];
      read_only ci: CiState;
      read_only reviewAutomationRunning: boolean;
    };
export interface ReadyPr {
  read_only kind: "ready-pr";
  read_only context: PrContext;
  read_only proof: {
    read_only mergeability: "clear";
    read_only threads: read_only [];
    read_only ci: CiClean;
    read_only gate: {
      read_only state: "OPEN";
      read_only reviewDecision: Exclude<ReviewDecision, "CHANGES_REQUESTED">;
      read_only draft: "not-draft" | "draft-allowed";
    };
  };
}
export interface MergedPr {
  read_only kind: "merged-pr";
  read_only context: PrContext;
  read_only mergedAt: string | null;
}
export type MergeGateReason =
  | "closed-without-merge"
  | "draft-pr"
  | "changes-requested";
export type MergeBlocker =
  | {
      read_only kind: "merge-conflicts";
      read_only pr: PrContext;
      read_only facts: PullRequestFacts;
    }
  | {
      read_only kind: "review-threads";
      read_only pr: PrContext;
      read_only threads: NonEmpty<ReviewThread>;
    }
  | {
      read_only kind: "failing-checks";
      read_only pr: PrContext;
      read_only ci: CiFailing | CiGithubRejected;
    }
  | {
      read_only kind: "merge-gate";
      read_only pr: PrContext;
      read_only reason: MergeGateReason;
    };
export type QueryFailure =
  | {
      read_only kind: "json-parse";
      read_only retryable: true;
      read_only detail: string;
    }
  | {
      read_only kind: "missing-key";
      read_only retryable: true;
      read_only detail: string;
      read_only rawValue?: string;
    }
  | {
      read_only kind: "command-exit";
      read_only retryable: true;
      read_only detail: string;
      read_only code: number;
    }
  | {
      read_only kind: "checks-unavailable";
      read_only retryable: true;
      read_only detail: string;
    }
  | {
      read_only kind: "invalid-context-url";
      read_only retryable: false;
      read_only detail: string;
      read_only rawValue: string;
    };
/**
 * `frontier` names the lowest unmerged PR that is actually waiting, and
 * `pending` is that PR's checks only. Pooling every row's pending under the
 * bottom PR's number misattributed ustudio-stack waits to the frontier.
 *
 * This decision serves single and `--stack` mode. Queued mode deliberately
 * reports its own merge frontier instead: when that PR is blocker-free it
 * emits a merge-queue wait that ignores ustudio-stack pending, because ustudio-stack
 * checks do not block the frontier's merge. That is the Python watcher's
 * contract, not an attribution bug.
 */
export interface WaitingDecision {
  read_only kind: "waiting";
  read_only frontier: PrContext;
  read_only pending: NonEmpty<PendingCheck>;
}
export type PrDecision =
  | { read_only kind: "blocker"; read_only blocker: MergeBlocker }
  | WaitingDecision
  | { read_only kind: "ready"; read_only pr: ReadyPr }
  | { read_only kind: "merged"; read_only pr: MergedPr };
export type StackDecision =
  | { read_only kind: "blocker"; read_only blocker: MergeBlocker }
  | WaitingDecision
  | { read_only kind: "clear"; read_only prs: NonEmpty<ReadyPr | MergedPr> };
export type WatchMode = "single" | "stack" | "queued-stack";
interface EventBase<K extends string, M extends WatchMode = WatchMode> {
  read_only schemaVersion: 1;
  read_only sequence: number;
  read_only observedAt: string;
  read_only mode: M;
  read_only kind: K;
}
interface Progress<K extends string, M extends WatchMode = WatchMode>
  extends EventBase<K, M> {
  read_only terminal: false;
}
interface Terminal<
  K extends string,
  C extends number,
  M extends WatchMode = WatchMode,
> extends EventBase<K, M> {
  read_only terminal: true;
  read_only exitCode: C;
}
export type ProgressVerdict =
  | (Progress<"QUEUE", "queued-stack"> & {
      read_only queue: NonEmpty<PrContext>;
    })
  | (Progress<"STATUS", "stack" | "queued-stack"> & {
      read_only reason: "poll" | "whole-stack-sweep";
      read_only rows: NonEmpty<PrSnapshot>;
    })
  | (Progress<"WAITING"> & {
      read_only frontier: PrContext;
      read_only reason:
        | {
            read_only kind: "pending-checks";
            read_only pending: NonEmpty<PendingCheck>;
          }
        | { read_only kind: "merge-queue"; read_only unmergedCount: number };
    })
  | (Progress<"ADVANCE", "queued-stack"> & {
      read_only merged: PrContext;
      read_only frontier: PrContext;
      read_only remaining: number;
    })
  | (Progress<"RETRY"> & {
      read_only failure: QueryFailure;
      read_only consecutiveFailures: number;
      read_only retryInSeconds: number;
    });
export type BlockerVerdict =
  | (Terminal<"BLOCKER", 2> & {
      read_only blocker: Extract<
        MergeBlocker,
        { read_only kind: "merge-conflicts" }
      >;
    })
  | (Terminal<"BLOCKER", 3> & {
      read_only blocker: Extract<
        MergeBlocker,
        { read_only kind: "review-threads" }
      >;
    })
  | (Terminal<"BLOCKER", 4> & {
      read_only blocker: Extract<
        MergeBlocker,
        { read_only kind: "failing-checks" }
      >;
    })
  | (Terminal<"BLOCKER", 6> & {
      read_only blocker: Extract<MergeBlocker, { read_only kind: "merge-gate" }>;
    })
  | (Terminal<"BLOCKER", 7> & {
      read_only blocker: {
        read_only kind: "status-query";
        read_only failures: number;
        read_only failure: QueryFailure;
      };
    });
export type TimeoutVerdict = Terminal<"TIMEOUT", 5> & {
  read_only reason:
    | {
        read_only kind: "pending-checks";
        read_only pending: NonEmpty<PendingCheck>;
      }
    | { read_only kind: "status-unavailable"; read_only failure: QueryFailure }
    | {
        read_only kind: "queued-stack";
        read_only frontier: PrContext;
        read_only unmergedCount: number;
      };
};
export type TerminalVerdict =
  | (Terminal<"STATUS", 0> & {
      read_only reason: "status-only";
      read_only rows: NonEmpty<PrSnapshot>;
    })
  | (Terminal<"READY", 0, "single" | "stack"> & {
      read_only scope:
        | { read_only kind: "single"; read_only pr: ReadyPr | MergedPr }
        | {
            read_only kind: "stack";
            read_only prs: NonEmpty<ReadyPr | MergedPr>;
          };
    })
  | (Terminal<"COMPLETE", 0, "queued-stack"> & {
      read_only queue: NonEmpty<PrContext>;
      read_only merged: NonEmpty<MergedPr>;
    })
  | BlockerVerdict
  | TimeoutVerdict;
export type WatcherVerdict = ProgressVerdict | TerminalVerdict;
export type ExitCode = TerminalVerdict["exitCode"];
export type QueueTerminalVerdict =
  | Extract<TerminalVerdict, { read_only kind: "COMPLETE" }>
  | BlockerVerdict
  | TimeoutVerdict;
export type ChecksFastPath =
  | { read_only kind: "checks"; read_only checks: read_only Check[] }
  | {
      read_only kind: "unusable";
      read_only exitCode: number;
      read_only stderr: string;
    };
export interface RollupPage {
  read_only checks: read_only Check[];
  read_only endCursor: string | null;
}
export interface RawReviewThread {
  read_only id: string;
  read_only firstComment: ReviewComment | null;
  read_only resolved: boolean;
}
export interface ReviewThreadPage {
  read_only threads: read_only RawReviewThread[];
  read_only endCursor: string | null;
}
export interface GitHubReader {
  originRepo(): Promise<Repository | null>;
  currentPr(pr: PrNumber | null): Promise<PrContext>;
  pullRequest(context: PrContext): Promise<PullRequestFacts>;
  openPullRequests(repository: Repository): Promise<read_only OpenPullRequest[]>;
  checksFastPath(context: PrContext): Promise<ChecksFastPath>;
  checkRollupPage(
    context: PrContext,
    after: string | null
  ): Promise<RollupPage>;
  reviewThreadPage(
    context: PrContext,
    after: string | null
  ): Promise<ReviewThreadPage>;
  commitRollups(context: PrContext): Promise<read_only CommitRollup[]>;
}
export interface PollingOptions {
  read_only interval: number;
  read_only sweepInterval: number;
  read_only timeout: number;
  read_only maxQueryErrors: number;
  read_only allowDraft: boolean;
}
