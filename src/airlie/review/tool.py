"""Chat `review` tool: deterministic helpers for the `/review` skill."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import shlex
import tarfile
from pathlib import Path
from typing import Any, cast

from airlie.review.args import parse_args
from airlie.review.capture import (
    UNTRACKED_MAX_BYTES,
    CaptureError,
    capture_file,
    capture_local,
    capture_worktree_range,
)
from airlie.review.chunking import chunk_diff, needs_chunking
from airlie.review.findings import VERDICTS, Finding, ReviewReport, Verdict
from airlie.review.live import (
    LiveTool,
    browser_session_hint,
    check_live_tools,
    device_session_hint,
    run_live_evidence,
    should_run_live,
    skip_record,
    studio_url,
    tui_session_hint,
)
from airlie.review.pipeline import assemble_report, plan_pipeline
from airlie.review.prepare import prepare_pr_worktree
from airlie.review.report import save_report
from airlie.review.rules import load_rules, load_rules_async
from airlie.subproc import NO_HOOKS_ARGS
from airlie.tools.boxed import inside
from airlie.tools.protocol import ToolContext, ToolResult
from airlie.tools.sandbox import secret_like

log = logging.getLogger(__name__)

REVIEW_DIR = ".airlie-review"
DIFF_NAME = "diff.patch"
TREE_NAME = "tree"

OPS = (
    "parse_args",
    "prepare_pr",
    "capture",
    "load_rules",
    "plan",
    "assemble",
    "save_report",
    "live_check",
    "live_hint",
    "live_run",
)


class ReviewTool:
    """Deterministic `/review` helpers. The Chat skill orchestrates; this tool does not invent findings."""

    name = "review"
    description = (
        "Code-review helpers for the /review slash command: parse arguments, capture a local or file diff "
        "from this session tree, load project rules, plan the effort roster, assemble a report, save it, "
        "and check live-evidence CLIs (agent-browser, agent-device, agent-tui). "
        "Findings still come from specialist task agents — this tool does not invent them."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "op": {
                "type": "string",
                "enum": list(OPS),
                "description": "which helper to run",
            },
            "args": {
                "type": "string",
                "description": "for parse_args: the text after /review",
            },
            "path": {
                "type": "string",
                "description": "for capture of a file, a prepared PR worktree, or live_hint app/command",
            },
            "number": {"type": "integer", "description": "prepare_pr: pull-request number"},
            "owner": {"type": "string", "description": "prepare_pr: GitHub owner"},
            "repo": {"type": "string", "description": "prepare_pr: GitHub repository name"},
            "kind": {
                "type": "string",
                "description": "capture kind: local | file | pr (pr needs base)",
            },
            "base": {"type": "string", "description": "git base ref for PR capture or rules"},
            "head": {"type": "string", "description": "git head ref for PR capture (default HEAD)"},
            "label": {"type": "string", "description": "label for a PR capture"},
            "effort": {"type": "string", "description": "low|medium|high"},
            "diff": {"type": "string", "description": "diff text for plan/assemble"},
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "changed paths for plan",
            },
            "rules": {"type": "string", "description": "project rules text for plan"},
            "is_pr": {"type": "boolean"},
            "target": {"type": "string", "description": "report target label"},
            "specialists": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "text": {"type": "string"},
                    },
                    "required": ["id", "text"],
                },
                "description": "assemble: specialist reply texts",
            },
            "findings": {
                "type": "array",
                "items": {"type": "object"},
                "description": "save_report: findings objects",
            },
            "verdict": {"type": "string"},
            "notes": {"type": "string"},
            "live_evidence": {"type": "array", "items": {"type": "object"}},
            "state_dir": {
                "type": "string",
                "description": "ignored: reports always save under the server state directory",
            },
            "repo_slug": {"type": "string"},
            "tool": {
                "type": "string",
                "description": "live_hint: agent-browser | agent-device | agent-tui",
            },
            "url": {"type": "string"},
            "session": {"type": "string"},
            "surface_in_scope": {"type": "boolean"},
            "finding_needs_ui": {"type": "boolean"},
        },
        "required": ["op"],
    }

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        repo_slug: str | None = None,
        session_tree: bool = False,
        host_git: Path | None = None,
        serve_url: str | None = None,
    ) -> None:
        self._state_dir = state_dir
        self._repo_slug = repo_slug
        self._session_tree = session_tree
        self._host_git = host_git
        self._serve_url = (serve_url or "http://127.0.0.1:8090").rstrip("/")
        self._last_capture: dict[str, Any] | None = None
        self._last_pr: dict[str, Any] | None = None
        self._last_effort: str = ""
        self._last_is_pr: bool = False
        self._live: list[dict[str, Any]] = []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        op = str(args.get("op") or "") or _infer_op(args)
        try:
            if op == "parse_args":
                return self._parse(args)
            if op == "prepare_pr":
                return await self._prepare_pr(args, ctx)
            if op == "capture":
                return await self._capture(args, ctx)
            if op == "load_rules":
                return await self._load_rules(args, ctx)
            if op == "plan":
                return self._plan(args)
            if op == "assemble":
                return self._assemble(args)
            if op == "save_report":
                return self._save(args)
            if op == "live_check":
                return self._ok({"tools": [t.to_dict() for t in check_live_tools()]})
            if op == "live_hint":
                return self._live_hint(args)
            if op == "live_run":
                return await self._live_run(args)
            return ToolResult(False, f"error: unknown op {op!r}; use one of {', '.join(OPS)}")
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, CaptureError) as e:
            log.warning("review %s failed: %s", op, e)
            return ToolResult(False, f"error: {e}")

    def _parse(self, args: dict[str, Any]) -> ToolResult:
        parsed = parse_args(str(args.get("args") or "")).to_dict()
        target = parsed.get("target") or {}
        if target.get("type") == "pr-number" and self._repo_slug and "/" in self._repo_slug:
            owner, _, repo = self._repo_slug.partition("/")
            target["owner"] = owner
            target["repo"] = repo
            target["url"] = f"https://github.com/{owner}/{repo}/pull/{target.get('number')}"
            parsed["target"] = target
        self._last_effort = str(parsed.get("effort") or "")
        self._last_is_pr = target.get("type") in ("pr-number", "pr-url")
        if not self._session_tree and target.get("type") in ("local", "file"):
            return ToolResult(
                False,
                "error: a plain chat cannot review local changes or a file; open a repository chat",
            )
        return self._ok(parsed)

    async def _prepare_pr(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        number_raw = args.get("number")
        owner = str(args.get("owner") or "")
        repo = str(args.get("repo") or "")
        if self._repo_slug and "/" in self._repo_slug:
            slug_owner, _, slug_repo = self._repo_slug.partition("/")
            owner = owner or slug_owner
            repo = repo or slug_repo
        try:
            number = int(number_raw) if number_raw is not None else 0
        except (TypeError, ValueError):
            number = 0
        if not owner or not repo or number < 1:
            return ToolResult(False, "error: prepare_pr needs owner, repo, and number")
        state = Path(self._state_dir or Path.home() / ".local/state/airlie")
        prepared = prepare_pr_worktree(
            owner=owner,
            repo=repo,
            number=number,
            dest_root=state / "reviews",
            host_git=self._host_git,
        )
        host_path = Path(str(prepared["path"]))
        box_path = str(host_path)
        if ctx.box is not None:
            # Session file tools cannot leave the checkout. Put the PR tree inside it so
            # read_file / grep / specialists can verify quoted lines.
            box_path = f"{ctx.worktree}/{REVIEW_DIR}/{TREE_NAME}"
            await self._copy_worktree_into_box(host_path, box_path, ctx)
            await self._exclude_review_dir(ctx)
        prepared["path"] = box_path
        prepared["host_path"] = str(host_path)
        prepared["tree"] = f"{REVIEW_DIR}/{TREE_NAME}" if ctx.box is not None else str(host_path)
        self._last_pr = prepared
        return self._ok(prepared)

    async def _copy_worktree_into_box(self, host_path: Path, box_path: str, ctx: ToolContext) -> None:
        assert ctx.box is not None
        packed = _tar_bytes(host_path)
        quoted = shlex.quote(box_path)
        await ctx.box.exec(["rm", "-rf", box_path], timeout_s=ctx.shell_timeout_s)
        written = await ctx.box.exec(
            ["sh", "-c", f"mkdir -p {quoted} && tar -xf - -C {quoted}"],
            stdin=packed,
            timeout_s=max(ctx.shell_timeout_s, 180.0),
        )
        if written.rc != 0:
            raise CaptureError(written.output.strip() or "could not copy the PR worktree into the box")

    async def _capture(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        kind = str(args.get("kind") or "local")
        if kind in ("local", "file") and not self._session_tree:
            return ToolResult(
                False,
                "error: a plain chat cannot review local changes or a file; open a repository chat",
            )
        # Prefer the host worktree: prepare_pr's `path` is the session copy, which has no git dir.
        pr_path = (
            (self._last_pr or {}).get("host_path") or args.get("path") or (self._last_pr or {}).get("path")
        )
        worktree = Path(str(pr_path)) if kind == "pr" and pr_path else ctx.worktree
        if kind == "file":
            worktree = ctx.worktree
        try:
            # PR capture runs on the host worktree: a copied tree has no usable git dir in the box.
            if kind == "pr":
                base = str(args.get("base") or (self._last_pr or {}).get("base") or "")
                if not base:
                    return ToolResult(False, "error: capture kind=pr needs base")
                head = str(args.get("head") or (self._last_pr or {}).get("head") or "HEAD")
                label = str(args.get("label") or f"pr:{base}...{head}")
                scope = capture_worktree_range(worktree, base, head, label=label)
            elif ctx.box is not None:
                scope = await self._capture_boxed(kind, args, ctx, ctx.worktree if kind != "pr" else worktree)
            elif kind == "local":
                scope = capture_local(worktree)
            elif kind == "file":
                path = str(args.get("path") or "")
                if not path:
                    return ToolResult(False, "error: capture kind=file needs path")
                scope = capture_file(worktree, path)
            elif kind == "pr":
                base = str(args.get("base") or (self._last_pr or {}).get("base") or "")
                if not base:
                    return ToolResult(False, "error: capture kind=pr needs base")
                head = str(args.get("head") or (self._last_pr or {}).get("head") or "HEAD")
                label = str(args.get("label") or f"pr:{base}...{head}")
                scope = capture_worktree_range(worktree, base, head, label=label)
            else:
                return ToolResult(False, f"error: unknown capture kind {kind!r}")
        except CaptureError as e:
            log.warning("review capture failed: %s", e)
            return ToolResult(False, f"error: capture failed: {e}")
        payload = scope.to_dict()
        if scope.empty:
            payload["stop"] = "nothing to review: empty diff"
        if needs_chunking(scope.diff):
            chunks = chunk_diff(scope.diff)
            payload["chunks"] = [
                {
                    "index": c.index,
                    "start_line": c.start_line,
                    "end_line": c.end_line,
                    "chars": len(c.text),
                    "path": f"{REVIEW_DIR}/chunk-{c.index}.patch",
                }
                for c in chunks
            ]
            await self._publish_chunks(chunks, ctx)
        tree = "."
        if kind == "pr":
            tree = str((self._last_pr or {}).get("tree") or payload.get("worktree") or ".")
        payload["tree"] = tree
        payload["diff_path"] = f"{REVIEW_DIR}/{DIFF_NAME}"
        payload["diff_chars"] = len(scope.diff)
        await self._publish_diff(scope.diff, ctx)
        self._last_capture = payload
        if not self._last_effort:
            self._last_effort = "high" if kind == "pr" else "medium"
        # Chat only needs the paths and where to read the diff. The full text stays on the tool.
        shown = {k: v for k, v in payload.items() if k != "diff"}
        return self._ok(shown)

    async def _capture_boxed(self, kind: str, args: dict[str, Any], ctx: ToolContext, worktree: Path) -> Any:
        from airlie.review.capture import CapturedScope, _file_as_added_diff

        async def git(*git_args: str, cwd: Path = worktree) -> str:
            assert ctx.box is not None
            result = await ctx.box.exec(
                ["git", *NO_HOOKS_ARGS, *git_args],
                cwd=str(cwd),
                timeout_s=ctx.shell_timeout_s,
            )
            if result.rc != 0:
                raise CaptureError(result.output.strip() or f"git {' '.join(git_args)} failed")
            return result.output

        if kind == "local":
            staged = await git("diff", "--cached")
            unstaged = await git("diff")
            untracked_names = [
                line.strip()
                for line in (await git("ls-files", "--others", "--exclude-standard")).splitlines()
                if line.strip()
            ]
            parts = [p for p in (staged, unstaged) if p.strip()]
            for rel in untracked_names:
                if secret_like(Path(rel).name):
                    continue
                try:
                    inside(ctx, rel)
                except PermissionError:
                    continue
                sized = await ctx.box.exec(  # type: ignore[union-attr]
                    ["wc", "-c", rel], cwd=str(worktree), timeout_s=ctx.shell_timeout_s
                )
                if sized.rc == 0:
                    try:
                        nbytes = int(sized.output.split()[0])
                    except (IndexError, ValueError):
                        nbytes = 0
                    if nbytes > UNTRACKED_MAX_BYTES:
                        continue
                shown = await ctx.box.exec(  # type: ignore[union-attr]
                    ["cat", "--", rel], cwd=str(worktree), timeout_s=ctx.shell_timeout_s
                )
                if shown.rc == 0:
                    parts.append(_file_as_added_diff(rel, shown.output))
            diff = "\n".join(parts).strip()
            paths = await self._boxed_changed_paths(git, include_untracked=True)
            return CapturedScope(
                kind="local",
                label="local",
                diff=diff,
                paths=paths,
                empty=not diff.strip(),
                worktree=str(worktree),
                notes="session tree (chat box working copy)",
            )
        if kind == "file":
            path = str(args.get("path") or "")
            if not path:
                raise CaptureError("capture kind=file needs path")
            try:
                boxed = inside(ctx, path)
            except PermissionError as e:
                raise CaptureError(str(e)) from e
            rel = boxed[len(str(ctx.worktree).rstrip("/")) :].lstrip("/") or path
            tracked = (await git("ls-files", "--", rel)).strip()
            if tracked:
                diff = (await git("diff", "HEAD", "--", rel)).strip()
                return CapturedScope(
                    kind="file",
                    label=f"file:{rel}",
                    diff=diff,
                    paths=(rel,),
                    empty=not diff,
                    worktree=str(worktree),
                    notes="" if diff else "no uncommitted changes in this file",
                )
            shown = await ctx.box.exec(  # type: ignore[union-attr]
                ["cat", "--", rel], cwd=str(worktree), timeout_s=ctx.shell_timeout_s
            )
            if shown.rc != 0:
                return CapturedScope(
                    kind="file",
                    label=f"file:{rel}",
                    diff="",
                    paths=(),
                    empty=True,
                    worktree=str(worktree),
                    notes=f"file not found: {rel}",
                )
            diff = _file_as_added_diff(rel, shown.output)
            return CapturedScope(
                kind="file",
                label=f"file:{rel}",
                diff=diff,
                paths=(rel,),
                empty=not diff.strip(),
                worktree=str(worktree),
            )
        if kind == "pr":
            base = str(args.get("base") or (self._last_pr or {}).get("base") or "")
            if not base:
                raise CaptureError("capture kind=pr needs base")
            head = str(args.get("head") or (self._last_pr or {}).get("head") or "HEAD")
            label = str(args.get("label") or f"pr:{base}...{head}")
            diff = (await git("diff", f"{base}...{head}")).strip()
            paths = tuple(
                p for p in (await git("diff", "--name-only", f"{base}...{head}")).splitlines() if p.strip()
            )
            return CapturedScope(
                kind="pr",
                label=label,
                diff=diff,
                paths=paths,
                empty=not diff.strip(),
                worktree=str(worktree),
                base_ref=base,
            )
        raise CaptureError(f"unknown capture kind {kind!r}")

    async def _boxed_changed_paths(self, git: Any, *, include_untracked: bool) -> tuple[str, ...]:
        names: set[str] = set()
        for line in (await git("diff", "--name-only", "HEAD")).splitlines():
            if line.strip():
                names.add(line.strip())
        for line in (await git("diff", "--cached", "--name-only")).splitlines():
            if line.strip():
                names.add(line.strip())
        if include_untracked:
            for line in (await git("ls-files", "--others", "--exclude-standard")).splitlines():
                if line.strip():
                    names.add(line.strip())
        return tuple(sorted(names))

    async def _load_rules(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        base = str(args.get("base") or "") or None
        host_raw = str((self._last_pr or {}).get("host_path") or "")
        if host_raw:
            host_pr = Path(host_raw)
            if host_pr.is_dir():
                rules = load_rules(host_pr, base_ref=base)
                return self._ok(rules.to_dict())
        if ctx.box is None:
            rules = load_rules(ctx.worktree, base_ref=base)
            return self._ok(rules.to_dict())

        async def read(rel: str) -> str | None:
            assert ctx.box is not None
            if base:
                result = await ctx.box.exec(
                    ["git", *NO_HOOKS_ARGS, "show", f"{base}:{rel}"],
                    cwd=str(ctx.worktree),
                    timeout_s=ctx.shell_timeout_s,
                )
                return result.output if result.rc == 0 else None
            result = await ctx.box.exec(
                ["cat", "--", rel], cwd=str(ctx.worktree), timeout_s=ctx.shell_timeout_s
            )
            return result.output if result.rc == 0 else None

        rules = await load_rules_async(read, base_ref=base)
        return self._ok(rules.to_dict())

    def _plan(self, args: dict[str, Any]) -> ToolResult:
        effort = str(args.get("effort") or self._last_effort or "")
        diff = str(args.get("diff") or "")
        paths = [str(p) for p in (args.get("paths") or [])]
        rules = str(args.get("rules") or "")
        is_pr = bool(args.get("is_pr", self._last_is_pr))
        if not effort:
            kind = str((self._last_capture or {}).get("kind") or "")
            effort = "high" if is_pr or kind == "pr" else "medium"
        self._last_effort = effort
        self._last_is_pr = is_pr
        tree = "."
        diff_path = f"{REVIEW_DIR}/{DIFF_NAME}"
        if self._last_capture:
            if not diff:
                diff = str(self._last_capture.get("diff") or "")
            if not paths:
                paths = [str(p) for p in (self._last_capture.get("paths") or [])]
            tree = str(self._last_capture.get("tree") or tree)
            diff_path = str(self._last_capture.get("diff_path") or diff_path)
        if not diff.strip():
            return ToolResult(False, "error: plan needs the captured diff; call capture first")
        plan = plan_pipeline(
            effort=effort,
            diff=diff,
            paths=paths,
            rules=rules,
            is_pr=is_pr,
            tree=tree,
            diff_path=diff_path,
        )
        plan["tree"] = tree
        plan["diff_path"] = diff_path
        return self._ok(plan)

    def _assemble(self, args: dict[str, Any]) -> ToolResult:
        specialists = args.get("specialists") or []
        pairs: list[tuple[str, str]] = []
        for row in specialists:
            if isinstance(row, dict):
                pairs.append((str(row.get("id") or "F"), str(row.get("text") or "")))
        report = assemble_report(
            target=str(args.get("target") or "review"),
            effort=str(args.get("effort") or self._last_effort or "medium"),
            specialist_texts=pairs,
            notes=str(args.get("notes") or ""),
            live_evidence=self._live_records(args),
        )
        return self._ok(report.to_dict())

    def _save(self, args: dict[str, Any]) -> ToolResult:
        findings_raw = args.get("findings")
        if findings_raw is None and args.get("specialists"):
            report = assemble_report(
                target=str(args.get("target") or "review"),
                effort=str(args.get("effort") or self._last_effort or "medium"),
                specialist_texts=[
                    (str(r.get("id") or "F"), str(r.get("text") or ""))
                    for r in args["specialists"]
                    if isinstance(r, dict)
                ],
                notes=str(args.get("notes") or ""),
                live_evidence=self._live_records(args),
            )
        else:
            findings = [Finding.from_dict(f) for f in (findings_raw or [])]
            effort = str(args.get("effort") or self._last_effort or "medium")
            if effort == "low":
                findings = findings[:10]
            verdict_raw = str(args.get("verdict") or "none").lower()
            if verdict_raw not in VERDICTS:
                return ToolResult(False, f"error: verdict must be one of {', '.join(VERDICTS)}")
            verdict: Verdict = verdict_raw
            if effort == "low":
                verdict = "none"
            elif effort == "medium" and verdict == "approve":
                verdict = "comment"
            report = ReviewReport(
                target=str(args.get("target") or "review"),
                effort=effort,
                verdict=verdict,
                findings=findings,
                notes=str(args.get("notes") or ""),
                live_evidence=self._live_records(args),
            )
        state = Path(self._state_dir or Path.home() / ".local/state/airlie")
        slug = self._repo_slug
        md, js = save_report(report, state, repo_slug=slug)
        return self._ok({"markdown": str(md), "json": str(js), "report": report.to_dict()})

    def _live_hint(self, args: dict[str, Any]) -> ToolResult:
        tool_raw = str(args.get("tool") or "agent-browser")
        effort = str(args.get("effort") or self._last_effort or "high")
        surface = bool(args.get("surface_in_scope", False))
        needs = bool(args.get("finding_needs_ui", False))
        if tool_raw not in ("agent-browser", "agent-device", "agent-tui"):
            return ToolResult(False, f"error: unknown live tool {tool_raw!r}")
        tool = cast(LiveTool, tool_raw)
        if not should_run_live(effort=effort, tool=tool, surface_in_scope=surface, finding_needs_ui=needs):
            return self._ok(skip_record(tool, "not in scope for this effort/surface"))
        statuses = {t.tool: t for t in check_live_tools()}
        st = statuses.get(tool)
        if st is not None and not st.installed:
            return self._ok(skip_record(tool, st.detail))
        if tool == "agent-browser":
            hint = browser_session_hint(
                session=str(args.get("session") or "r"),
                url=studio_url(str(args.get("url") or ""), self._serve_url),
            )
        elif tool == "agent-device":
            hint = device_session_hint(
                app=str(args.get("path") or args.get("url") or "Safari"),
                session=str(args.get("session") or "r"),
            )
        else:
            hint = tui_session_hint(
                command=str(args.get("path") or "/bin/echo airlie-review-tui"),
                session=str(args.get("session") or "r"),
            )
        return self._ok({"tool": tool, "status": "ready", "hint": hint})

    async def _live_run(self, args: dict[str, Any]) -> ToolResult:
        effort = str(args.get("effort") or self._last_effort or "high")
        records = await asyncio.to_thread(run_live_evidence, serve_url=self._serve_url, effort=effort)
        self._live = records
        return self._ok({"live_evidence": records})

    def _live_records(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        given = [dict(x) for x in (args.get("live_evidence") or []) if isinstance(x, dict)]
        if not self._live:
            return given
        by_tool = {str(item.get("tool") or ""): item for item in given}
        merged: list[dict[str, Any]] = []
        for captured in self._live:
            tool = str(captured.get("tool") or "")
            supplied = by_tool.pop(tool, None)
            if supplied is None or captured.get("status") == "captured":
                merged.append(dict(captured))
            else:
                merged.append(supplied)
        merged.extend(by_tool.values())
        return merged

    async def _publish_diff(self, diff: str, ctx: ToolContext) -> None:
        rel = f"{REVIEW_DIR}/{DIFF_NAME}"
        if ctx.box is None:
            dest = ctx.worktree / REVIEW_DIR
            dest.mkdir(parents=True, exist_ok=True)
            (dest / DIFF_NAME).write_text(diff, encoding="utf-8")
            self._exclude_review_dir_host(ctx.worktree)
            return
        path = f"{ctx.worktree}/{rel}"
        written = await ctx.box.exec(
            ["sh", "-c", 'mkdir -p "$(dirname "$1")" && cat > "$1"', "sh", path],
            stdin=diff.encode(),
            timeout_s=ctx.shell_timeout_s,
        )
        if written.rc != 0:
            raise CaptureError(written.output.strip() or "could not write the review diff into the session")
        await self._exclude_review_dir(ctx)

    async def _publish_chunks(self, chunks: list[Any], ctx: ToolContext) -> None:
        for chunk in chunks:
            rel = f"{REVIEW_DIR}/chunk-{chunk.index}.patch"
            if ctx.box is None:
                dest = ctx.worktree / REVIEW_DIR
                dest.mkdir(parents=True, exist_ok=True)
                (dest / f"chunk-{chunk.index}.patch").write_text(chunk.text, encoding="utf-8")
                continue
            path = f"{ctx.worktree}/{rel}"
            written = await ctx.box.exec(
                ["sh", "-c", 'mkdir -p "$(dirname "$1")" && cat > "$1"', "sh", path],
                stdin=chunk.text.encode(),
                timeout_s=ctx.shell_timeout_s,
            )
            if written.rc != 0:
                raise CaptureError(
                    written.output.strip() or "could not write a review chunk into the session"
                )

    async def _exclude_review_dir(self, ctx: ToolContext) -> None:
        if ctx.box is None:
            self._exclude_review_dir_host(ctx.worktree)
            return
        exclude = f"{ctx.worktree}/.git/info/exclude"
        script = (
            'mkdir -p "$(dirname "$1")" && grep -qxF "$2" "$1" 2>/dev/null || printf "%s\\n" "$2" >> "$1"'
        )
        await ctx.box.exec(
            ["sh", "-c", script, "sh", exclude, f"{REVIEW_DIR}/"],
            timeout_s=ctx.shell_timeout_s,
        )

    @staticmethod
    def _exclude_review_dir_host(worktree: Path) -> None:
        exclude = worktree / ".git" / "info" / "exclude"
        if not exclude.parent.is_dir():
            return
        existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        line = f"{REVIEW_DIR}/"
        if line not in existing.splitlines():
            prefix = existing if existing.endswith("\n") or not existing else existing + "\n"
            exclude.write_text(prefix + line + "\n")

    @staticmethod
    def _ok(payload: dict[str, Any]) -> ToolResult:
        return ToolResult(True, json.dumps(payload, indent=2))


def _infer_op(args: dict[str, Any]) -> str:
    """Recover a forgotten `op` from the fields the assemble and save_report calls carry."""
    if args.get("findings") is not None or args.get("verdict"):
        return "save_report"
    if args.get("specialists"):
        return "assemble"
    if "paths" in args or "is_pr" in args or "rules" in args or "diff" in args:
        return "plan"
    return ""


def _tar_bytes(root: Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(root, arcname=".", filter=_skip_git)
    return buf.getvalue()


def _skip_git(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    parts = Path(info.name).parts
    if ".git" in parts:
        return None
    return info
