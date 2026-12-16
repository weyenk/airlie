# Stories: a Jira issue → stacked draft PRs

`task story` takes a Jira issue (or a written request) through the whole loop on your local models and stops
at a stack of draft pull requests for you to review. **Only a human merges:** airlie has no code that merges;
*What stops a merge*, below, says what else stands in the way.

| stage | who | what you get |
| --- | --- | --- |
| intake | airlie | the issue moves to *In Progress* with a comment |
| refine | product (Qwen3.8) | a story: title, summary, Given/When/Then acceptance criteria |
| layers | architect (Qwen3.8) | at most `story.max_layers` layers, bottom first, every criterion assigned, each aiming at `story.max_layer_criteria` criteria or fewer (a soft cap the reviewer rules on; criteria that existing behaviour stays unchanged ride with the change and are not counted); a layer whose files are all test files is refused |
| meeting | product, the architect and the tester (all on the generalist since 2026-10-26), with airlie's checker | the agreement: the criteria as worded, the layers with their files and interfaces, and the proof plan (*The three amigos*) |
| build, per layer | the architect writes the layer's package (its tests as code, files, interfaces, steps), airlie places the tests in a scratch worktree and checks them (they fail on the base, lint, imports, covers), then the studio: the coder writes the code that makes them pass, Gemma reviews, the whole suite gates | branch `<ISSUE-KEY>-<story>-<NN>-<layer>`, one commit by `airlie` (or by the bot when you publish as one), gated by the repository's test gate (its `AGENTS.md`) |
| publish | `gh stack` | the layers stacked on `story.trunk`, pushed, opened as **draft** PRs with bodies |
| review | airlie | a comment with the PR links, the issue → *In Review* |

Each layer is built from a *package* the architect writes just before the layer runs, on the branch the layers
below it produced (a read-only ask at the layer's real base, `story.package_steps` steps): the layer's tests as code
(whole test files, one or more per acceptance criterion the layer owns, or, for a foundation that makes none true, per
behaviour its brief adds), the files it creates or changes, the interfaces at its boundary (signatures and the exact
messages and values the tests assert), the steps a coder follows, and which test covers which criterion. No tester
agent runs. airlie writes the tests into a scratch worktree at the layer's base and checks them with no model (*The
package check*); a package that fails goes back to the architect with the findings, `story.package_attempts` tries in
all. A package that passes is placed in the layer's worktree, committed, and its tests are read-only to the coder, who
writes the code that makes them pass by the steps; the coder is done when the layer's tests pass. The reviewer's
blocking findings get one fix round; whatever it still finds is listed in the PR for you to check and does not block
the layer. Then the whole suite runs once, as the test gate: if it fails, the coder gets its output once, and the gate
decides. If it is still red, the layer goes back to the architect with
the coder's account and the gate's tail, and is built again from a new package, `story.layer_attempts` builds in all.
Mutation testing is not a stage here: the repository's CI runs it on each PR (airlie's own: the `mutation` jobs of
`.github/workflows/pipeline.yml`).

Every return of a package and every re-plan, and every coder that ran out of steps or context, is recorded as a
*lesson* for the repository (`observability.state_dir/lessons/`, newest first): the architect's next layers brief
and package briefs carry the recent ones, with the sizing rule (one concept per layer, about three source files and
one test file, inside the coder's `max_steps` and `max_context`), so it plans layers small enough to finish.

An issue is built in the repository its `repo:<owner>/<name>` label names (*Which repository*), and every layer
must pass the `## Test gate` of that repository's `AGENTS.md` (*The test gate*).

If a stage cannot finish, the story stops: the issue gets a comment that says why and goes to *Blocked*, and
running the same command again resumes it (see *When a story stops*).

## Setup (once)

Stories come from airlie's own board by default (`story.board: local`, see *Boards*): no Atlassian settings
are needed, and `task board:import-jira` brings a Jira project onto it. The steps below are for keeping Jira
as the board (`story.board: jira` in `airlie.local.yaml`), or for the import, which reads Jira the same way.

1. **An API token.** At id.atlassian.com → Security → API tokens, create one. A scoped token also needs
   `story.jira.api_url` (below).
2. **`~/.config/airlie/.env`**, one file for every checkout (keep it private: `chmod 600`):

   ```bash
   ATLASSIAN_API_KEY=<the token>
   ATLASSIAN_EMAIL=<your Atlassian account email>
   ATLASSIAN_BASE_URL=https://NAME.atlassian.net
   ATLASSIAN_PROJECT_KEY=AIR
   ```

   To move a `.env` you keep beside `airlie.yaml` there:
   `mkdir -p ~/.config/airlie && mv <checkout>/.env ~/.config/airlie/.env && chmod 600 ~/.config/airlie/.env`.
   A `.env` beside `airlie.yaml` still works (git-ignored, and one per checkout: a new clone or git worktree has
   none). Each variable is looked up in the process environment, then in the checkout's `.env`, then in
   `~/.config/airlie/.env`, then in `story.jira` (`site`, `project`, `email`, `token`): the first that has it
   wins. airlie warns when group or others can read `~/.config/airlie/.env`.

   airlie reads these files itself, in memory, when it builds the board: no task loads or exports them, so the
   studio's shell tool, the test gate, `gh`, `git` and the engines never inherit your token, and `ps eww` does not
   show it. **Prefer the file to exporting these variables in your shell:** an exported variable reaches every
   process the shell starts, and a variable that is already set in the shell wins over both files. Lines are
   `KEY=VALUE`, with an optional `export ` prefix, quotes and a trailing ` # comment`; a line that is none of
   those is skipped with a warning that names its number. The token travels only in the `Authorization` header
   (HTTP Basic); `task config` never shows it, and errors name the variables (or a file and line number), never
   their values.
3. **Statuses.** airlie moves the issue between *To Do* (intake), *In Progress*, *In Review* and *Blocked*; *Done*
   is yours, after the merge. Moving an issue takes the workflow transition into the wanted status, so the
   workflow must offer one from where the issue is; a move it does not offer stops the story with the statuses it
   does offer. If your workflow has no *In Review* or *Blocked*, add it, or name a status it has under
   `story.jira.statuses` in `airlie.local.yaml` (`blocked: null` leaves a stopped issue where it is).
   `story.jira.jql` changes which issues the intake picks (default: the project's *To Do* issues, in rank
   order).
4. **Repositories:** clone each repository stories are built in under `~/git` (`story.repos_root`), give each
   issue a `repo:<owner>/<name>` label (*Which repository*), and give each repository an `AGENTS.md` with a
   `## Test gate` section on its trunk (*The test gate*). A written request (`--text`) is built in `--repo`, else
   `story.repo` in `airlie.local.yaml`.
