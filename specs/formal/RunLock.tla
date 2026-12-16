------------------------------ MODULE RunLock ------------------------------
(*** ****************************************************************************)
(*** A model of airlie  per-workdir run lock                             ***)
(*** src/airlie/workflow/worktree.py and its use in start_workflow       ***)
(*** src/airlie/workflow/trigger.py.                                     ***)
(*** ****************************************************************************)
(*** ****************************************************************************)
(*** The promise checked. On any one workdir, at most one workflow run is***)
(*** in flight at a time, however workers interleave their acquire and   ***)
(*** release attempts.                                                   ***)
(*** ****************************************************************************)
(*** ****************************************************************************)
(*** Code correspondence                                                 ***)
(*** acquire_lock(workdir) is Acquire(w, d). O_EXCL create. Only the     ***)
(*** first creator wins, FileExistsError returns FALSE and the run does  ***)
(*** not start the run does not start.                                   ***)
(*** release_lock(workdir) is Release(w, d). Unlink, idempotent.         ***)
(*** start_workflow  try/finally means a run holds the lock from         ***)
(*** Acquire until Release, the finally always releases.                 ***)
(*** *************************************************************************)
(*** ****************************************************************************)
(*** The lock is per dir, not per worker: held[d] says the dir  lock file***)
(*** exists, running[d] names the worker whose run holds it (NoRun when  ***)
(*** none). Two workers racing on one dir is the case O_EXCL exists for. ***)
(*** *************************************************************************)
EXTENDS Integers, FiniteSets

CONSTANTS Workers, Dirs, NoRun

ASSUME Workers /= {}
ASSUME Dirs    /= {}
ASSUME NoRun \in Workers

VARIABLES held, running

TypeOK ==
  /\ held    \in [Dirs -> BOOLEAN]
  /\ running \in [Dirs -> Workers \cup {NoRun}]

(*** ****************************************************************************)
(*** THE PROPERTY. At most one run in flight per dir, across all workers:***)
(*** the dir  runner is one worker or nobody.                            ***)
(*** *************************************************************************)
OneRunPerDir ==
  \A d \in Dirs : running[d] \in Workers

(*** ****************************************************************************)
(*** A dir with a runner has its lock held, the finally keeps these two  ***)
(*** together.                                                           ***)
(*** *************************************************************************)
RunnerHolds ==
  \A d \in Dirs : running[d] /= NoRun => held[d]

(*** ****************************************************************************)
(*** Acquire(w, d). Worker w tries dir d. O_EXCL: only the first creator ***)
(*** of the lock file wins, a loser changes nothing.                     ***)
(*** *************************************************************************)
Acquire(w, d) ==
  IF held[d]
  THEN UNCHANGED <<held, running>>
  ELSE /\ held'    = [held    EXCEPT ![d] = TRUE]
       /\ running' = [running EXCEPT ![d] = w]

(*** ****************************************************************************)
(*** RunStep(w, d). The workflow runs, nothing else to model here.       ***)
(*** *************************************************************************)
RunStep(w, d) ==
  /\ running[d] = w
  /\ UNCHANGED <<held, running>>

(*** ****************************************************************************)
(*** Release(w, d). The finally of start_workflow. Idempotent: releasing ***)
(*** an unheld lock  changes nothing, a worker that does not             ***)
(*** hold the dir cannot release it.                                     ***)
(*** *************************************************************************)
Release(w, d) ==
  IF running[d] /= w
  THEN UNCHANGED <<held, running>>
  ELSE /\ held'    = [held    EXCEPT ![d] = FALSE]
       /\ running' = [running EXCEPT ![d] = NoRun]

Next == \E w \in Workers, d \in Dirs : Acquire(w, d) \/ RunStep(w, d) \/ Release(w, d)

Spec ==
  /\ held    = [d \in Dirs |-> FALSE]
  /\ running = [d \in Dirs |-> NoRun]
  /\ [][Next]_<<held, running>>

THEOREM Spec => []OneRunPerDir
THEOREM Spec => []RunnerHolds

=============================================================================
