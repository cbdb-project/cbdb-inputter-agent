"""`python -m cbdb_agent` entry point.

Subcommands:
  validate     --staging <path> | --input <path>  [--env <path>]
  submit       --staging <path> | --input <path>  [--dry-run] [--env <path>]
  apply-review --staging <path> --decisions <path>
  resume       --processed <dir> --batch-id <id>
  from-workbook --xlsx <workbook> --case cases/<id>/workbook.yaml
  check-mirrors --staging <path> [--env <path>]

See docs/01-implementation-plan.md section 7 and docs/03-extraction-review-
workflow.md section 2.3 for the intended interaction flow. Both --staging and
--input converge on the same StagingBatch representation (staging.py) and the
same submission engine (batch_runner.py) - see load_input_batch()'s docstring for
why.

`validate --staging` additionally refreshes a `preview.md` file next to the
staging YAML on every run (docs/06-staging-preview-design.md section 3), plus a
`review.json` for the offline review page in `src/cbdb_agent/`
(docs/08-review-interface-design.md). `apply-review` is the return leg of that
round trip: it reads the page's exported `decisions.json` and writes the choices
back into the staging YAML - the YAML remains the only source of truth and the
only thing `submit` ever reads. `--env` there is unused;
`--env` there is only used for that preview's best-effort Tier 2 live diff, not
for validation itself, which never touches the network. `validate --input` has
no persistent file location to write a preview next to, so it skips this.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys
from pathlib import Path

from .audit_log import AuditLog
from . import resume as resume_mod
from .batch_runner import ProposalResult, fetch_current_values, run_batch
from .code_lookup import CodeResolver, collect_code_values
from .snapshot import (
    autodownload_from_env,
    ensure_snapshot,
    open_snapshot,
    snapshot_age_days,
    snapshot_dir_from_env,
    snapshot_is_stale,
)
from .config import ConfigError, load_config
from .http_client import (
    AuthenticationError,
    AuthorizationError,
    CbdbApiError,
    HttpClient,
    RateLimitedError,
)
from .mutation_api import MutationApi
from .review import apply_decisions, export_review_json
from .staging import (
    Issue,
    StagingBatch,
    StagingError,
    find_issues,
    load_input_batch,
    load_staging_file,
    render_preview_markdown,
    save_staging_file,
    submittable_proposals,
    validate_for_submit,
)

# Distinct exit codes so a caller/CI script can tell "nothing was attempted" apart
# from "some records failed at the server" (docs/01-implementation-plan.md section 7).
# Doubts about whether the records are one person, which a user's
# --confirm-same-person answers; every other doubt is about how to merge them.
IDENTITY_DOUBTS = ("姓名不同", "朝代相距過遠", "指數年相差")

EXIT_OK = 0
EXIT_LOAD_ERROR = 2          # couldn't read/parse the input/staging file
EXIT_VALIDATION_ERROR = 3    # structural error - nothing was submitted
EXIT_CONFIG_ERROR = 4        # bad .env - nothing was submitted
EXIT_SUBMISSION_FAILURES = 1  # batch ran; at least one proposal failed/was skipped


def _load_batch(args: argparse.Namespace) -> StagingBatch:
    if args.staging:
        return load_staging_file(args.staging)
    return load_input_batch(args.input)


def _source_path(args: argparse.Namespace) -> str:
    return args.staging or args.input


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        batch = _load_batch(args)
    except (StagingError, OSError, ValueError) as exc:
        print(f"Could not load {_source_path(args)}: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR

    issues = find_issues(batch)
    if not issues:
        print(f"Batch {batch.batch_id!r}: no issues found ({len(batch.proposals)} proposals).")
        exit_code = EXIT_OK
    else:
        errors = [i for i in issues if i.severity == "error"]
        conflicts = [i for i in issues if i.severity == "unresolved_conflict"]
        print(f"Batch {batch.batch_id!r}: {len(errors)} error(s), {len(conflicts)} unresolved conflict(s).")
        for issue in issues:
            print(f"  - [{issue.proposal_id}] {issue.severity}: {issue.message}")
        # Per docs/03 section 2.5: validate reports and exits cleanly even with
        # unresolved conflicts (those are expected mid-review) - only structural
        # errors are a hard failure at this stage.
        exit_code = EXIT_VALIDATION_ERROR if errors else EXIT_OK

    if args.staging:
        _write_preview(args, batch, issues)

    return exit_code


def _write_preview(args: argparse.Namespace, batch: StagingBatch, issues: list[Issue]) -> None:
    """Refresh preview.md next to the staging YAML on every `validate --staging`
    run (docs/06-staging-preview-design.md section 3). Tier 2's live diff is
    attempted only if a working .env config happens to be available here; per
    that design, ANY failure to load config or reach the target system just
    means the preview falls back to Tier 1 (offline) - it must never affect
    validate's own exit code or structural report.
    """
    current_values = None
    config = None
    client = None
    try:
        config = load_config(args.env)
        client = HttpClient(config, AuditLog(config.local_audit_log_dir))
        # fetch_current_values() never raises (its own docstring/tests guarantee
        # this - every per-proposal failure already becomes a ProposalCurrentState
        # error), so the only thing this except needs to catch is a genuinely
        # unavailable/broken .env.
        current_values = fetch_current_values(batch, MutationApi(client))
    except ConfigError:
        current_values = None

    code_labels = _resolve_code_labels(batch, config, client)

    try:
        markdown = render_preview_markdown(batch, issues, current_values=current_values)
        preview_path = Path(args.staging).parent / "preview.md"
        preview_path.write_text(markdown, encoding="utf-8")
        print(f"Preview written to {preview_path}")
    except OSError as exc:
        print(f"Warning: could not write preview.md: {exc}", file=sys.stderr)

    # review.json rides along with preview.md for the same reason preview.md is tied
    # to validate: a review surface that can go stale relative to the file it claims
    # to describe is worse than no review surface. Both are generated and disposable.
    try:
        review_path = Path(args.staging).parent / "review.json"
        review_path.write_text(
            export_review_json(
                batch,
                issues,
                current_values=current_values,
                code_labels=code_labels,
            ),
            encoding="utf-8",
        )
        print(f"Review data written to {review_path}  (open review/batch.html)")
    except OSError as exc:
        print(f"Warning: could not write review.json: {exc}", file=sys.stderr)


def _resolve_code_labels(
    batch: StagingBatch, config: object | None, client: HttpClient | None
) -> dict:
    """Human-readable names for every code in the batch (docs/08 section 3).

    Prefers the weekly SQLite snapshot, which answers the hierarchy joins - an
    address's full parent chain, an office's type-tree ancestry - in one local query
    instead of one HTTP request per level. Falls back to the public lookup endpoints,
    and to nothing at all when neither is available.

    Best-effort by contract, exactly like the Tier-2 live diff: `validate` must keep
    working with no network, no .env and no snapshot, so nothing here may raise or
    affect the exit code.
    """
    # Fall back to the environment when there is no Config: `validate --staging` is
    # required to work with no .env, and that is exactly when a user who does not want
    # a 132 MB download most needs to be able to say so. Reading only Config here
    # meant CBDB_SQLITE_AUTODOWNLOAD was silently ignored in that case.
    snapshot_dir = getattr(config, "sqlite_dir", None) or snapshot_dir_from_env()
    allow_download = getattr(config, "sqlite_autodownload", None)
    if allow_download is None:
        allow_download = autodownload_from_env()
    try:
        snapshot_path = ensure_snapshot(
            snapshot_dir, allow_download=allow_download, progress=print
        )
    except Exception as exc:  # noqa: BLE001 - never fail validate over a cache
        print(f"Warning: snapshot unavailable ({exc})", file=sys.stderr)
        snapshot_path = None

    resolver = None
    connection = None
    try:
        if snapshot_path is not None:
            connection = open_snapshot(snapshot_path)
            resolver = CodeResolver(snapshot=connection)
            age = snapshot_age_days(snapshot_path)
            age_text = f", built {age:.0f} day(s) ago" if age is not None else ""
            print(f"Code labels from the SQLite snapshot ({snapshot_path.name}{age_text})")
            if snapshot_is_stale(snapshot_path):
                # Reference tables drift slowly, but the reviewer should know the
                # names they are reading come from a build this old.
                print(
                    "  note: that snapshot is over two weeks old - delete it to "
                    "re-download, or ignore if the code tables haven't moved.",
                    file=sys.stderr,
                )
        elif client is not None:
            resolver = CodeResolver(client=client)
            print("Code labels from the public lookup API (no local snapshot)")

        if resolver is None:
            return {}
        return resolver.resolve_values(collect_code_values(batch))
    except Exception as exc:  # noqa: BLE001 - see docstring
        print(f"Warning: could not resolve code labels ({exc})", file=sys.stderr)
        return {}
    finally:
        if connection is not None:
            connection.close()


def cmd_submit(args: argparse.Namespace) -> int:
    try:
        batch = _load_batch(args)
    except (StagingError, OSError, ValueError) as exc:
        print(f"Could not load {_source_path(args)}: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR

    try:
        validate_for_submit(batch)
    except StagingError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_VALIDATION_ERROR

    try:
        config = load_config(args.env)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    if args.dry_run:
        # --dry-run can only force dry-run ON, never off (docs/01 section 7) -
        # safety only goes one direction from the CLI.
        config = dataclasses.replace(config, dry_run=True)

    client = HttpClient(config, AuditLog(config.local_audit_log_dir))
    api = MutationApi(client)

    print(
        f"Submitting batch {batch.batch_id!r} ({len(batch.proposals)} proposal(s)) "
        f"to {config.api_base_url} (dry_run={config.dry_run})..."
    )
    results = run_batch(batch, api)
    _print_summary(results)
    _archive_batch(_source_path(args), batch, results, dry_run=config.dry_run)

    failed = [r for r in results if r.status != "success"]
    return EXIT_SUBMISSION_FAILURES if failed else EXIT_OK


def _print_summary(results: list[ProposalResult]) -> None:
    for r in results:
        line = f"  [{r.proposal_id}] {r.status}"
        if r.error:
            line += f" - {r.error}"
        print(line)
    succeeded = sum(1 for r in results if r.status == "success")
    print(f"{succeeded}/{len(results)} proposal(s) succeeded.")


def _archive_batch(
    source_path: str, batch: StagingBatch, results: list[ProposalResult], *, dry_run: bool
) -> None:
    """Move the source file to data/processed/<batch_id>/ with results attached.

    Only archives on a real (non-dry-run) submission attempt - a dry run hasn't
    actually done anything to the target system yet, so the source file stays put
    for further iteration (docs/01-implementation-plan.md section 7).
    """
    if dry_run:
        return
    src = Path(source_path)
    if not src.exists():
        return  # already moved by an earlier run, or path was synthetic (tests)

    safe_batch_id = "".join(c if c.isalnum() or c in "-_." else "_" for c in batch.batch_id)
    # A batch_id of "." or ".." (or any run of only dots) would otherwise survive
    # the character-level sanitization above unchanged and let the archive escape
    # data/processed/ via normal filesystem dot-segment resolution.
    if not safe_batch_id or set(safe_batch_id) == {"."}:
        safe_batch_id = "_batch"
    base_dir = Path("data/processed") / safe_batch_id
    dest_dir = base_dir
    # Never silently overwrite a previous attempt's archive (e.g. re-submitting
    # the same batch_id after fixing a failure) - each attempt gets its own
    # numbered directory instead of clobbering the last one's results.json/source.
    suffix = 2
    while dest_dir.exists():
        dest_dir = Path(f"{base_dir}-attempt{suffix}")
        suffix += 1
    dest_dir.mkdir(parents=True)

    shutil.move(str(src), str(dest_dir / src.name))
    results_path = dest_dir / "results.json"
    with results_path.open("w", encoding="utf-8") as f:
        json.dump([dataclasses.asdict(r) for r in results], f, ensure_ascii=False, indent=2)
    print(f"Archived to {dest_dir}/")


def cmd_apply_review(args: argparse.Namespace) -> int:
    """Apply the review page's decisions.json back into the staging YAML.

    Prints every change it made. Does NOT validate afterwards - run
    `validate --staging` next, which is also what regenerates preview.md/review.json
    from the newly-written file.
    """
    try:
        batch = load_staging_file(args.staging)
    except (StagingError, OSError, ValueError) as exc:
        print(f"Could not load {args.staging}: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR

    try:
        decisions = json.loads(Path(args.decisions).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"Could not load {args.decisions}: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR

    try:
        applied = apply_decisions(batch, decisions)
    except StagingError as exc:
        # Deliberately a hard failure, not a partial apply: a decisions file that
        # doesn't match the batch means one of the two has moved on, and applying
        # only the half that still matches would leave the reviewer believing they
        # settled something they didn't.
        print(f"Refusing to apply: {exc}", file=sys.stderr)
        return EXIT_VALIDATION_ERROR

    for change in applied:
        print(f"  [{change.proposal_id}] {change.kind}: {change.detail}")
    _print_held_out(batch)

    changes = [c for c in applied if c.kind != "note"]
    if not changes:
        print("No changes - every decision already matched the staging file.")
        return EXIT_OK
    try:
        save_staging_file(batch, args.staging)
    except OSError as exc:
        print(f"Applied nothing - could not write {args.staging}: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR
    print(f"{len(changes)} change(s) written to {args.staging}")
    print("Next: python -m cbdb_agent validate --staging " + args.staging)
    return EXIT_OK


def _print_held_out(batch) -> None:
    """Say what "defer" will keep out, because it is a whole proposal - and every
    proposal depending on it - not a field. On 2026-09-30 five index-year
    conflicts resolved "defer" (meaning "leave the year empty") would have held
    five people and all their rows out of the batch without a word."""
    submittable = {p.id for p in submittable_proposals(batch)}
    held = [p.id for p in batch.proposals if p.id not in submittable]
    if not held:
        return
    print(f"\n  {len(held)} proposal(s) will NOT be submitted, because a conflict on "
          f"them or on something they depend on is resolved \"defer\":")
    print("    " + ", ".join(held))
    print("  If a \"defer\" meant \"leave this field empty\", resolve that conflict "
          "with an explicit option instead.\n")


def cmd_resume(args: argparse.Namespace) -> int:
    """Write the part of an interrupted batch that has not been sent yet.

    Generates rather than edits: the output is an ordinary staging file that goes
    through `validate --staging`, the review page and `submit --staging` like any
    other. See `resume.py` for why, and for the three things it has to get right.
    """
    processed = Path(args.processed)
    try:
        batch, results = resume_mod.load_processed(processed)
    except (resume_mod.ResumeError, StagingError, OSError, ValueError) as exc:
        # ValueError covers both a malformed results.json (JSONDecodeError) and a
        # proposal.yaml that does not fit the schema (pydantic ValidationError).
        # Without it the command died with a traceback and exit 1, which means
        # "the batch ran and something failed" everywhere else in this CLI.
        print(f"error: could not read {processed}: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR

    reconciliation = (Path(args.reconciliation) if args.reconciliation
                      else processed / "reconciliation.json")
    if args.reconciliation and not reconciliation.exists():
        # Naming a path that is not there is a typo, not "there is no
        # reconciliation" - and the difference decides whether an indeterminate
        # row gets re-sent.
        print(f"error: {reconciliation} not found.", file=sys.stderr)
        return EXIT_LOAD_ERROR
    reconciled = {}
    if reconciliation.exists():
        try:
            reconciled = resume_mod.load_reconciliation(reconciliation)
        except (resume_mod.ResumeError, OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_LOAD_ERROR

    staging_root = Path(args.staging_root)
    out_dir = staging_root / args.batch_id
    # Same refusal as the generators: a proposal.yaml that already exists may
    # carry a reviewer's decisions, and a batch id already under data/processed/
    # has already been submitted.
    for existing, why in ((out_dir / "proposal.yaml", "already exists and may "
                           "carry a reviewer's decisions"),
                          (Path(args.processed_root) / args.batch_id,
                           "has already been submitted")):
        if existing.exists():
            print(f"error: {existing} {why}; move it aside or pass a different "
                  f"--batch-id.", file=sys.stderr)
            return EXIT_VALIDATION_ERROR

    try:
        resumed, plan = resume_mod.resume_batch(
            batch, results, args.batch_id, reconciled=reconciled)
    except resume_mod.ResumeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_VALIDATION_ERROR

    issues = find_issues(resumed)
    errors = [i for i in issues if i.severity == "error"]
    if errors:
        print("error: the resumed batch does not validate - nothing written:",
              file=sys.stderr)
        for issue in errors:
            print(f"  {issue.proposal_id or '<batch>'}: {issue.message}",
                  file=sys.stderr)
        return EXIT_VALIDATION_ERROR

    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "proposal.yaml"
    try:
        save_staging_file(resumed, str(path))
    except OSError as exc:
        print(f"error: could not write {path}: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR

    print(f"{len(plan.landed)} already landed, {len(plan.outstanding)} to go")
    for line in plan.notes:
        print(line)
    print()
    print(f"wrote {path}")
    print(f"next: python -m cbdb_agent validate --staging {path.as_posix()}")
    return EXIT_OK


def cmd_from_workbook(args: argparse.Namespace) -> int:
    from .person_workbook import CaseConfig, WorkbookError, build_batch, read_workbook

    try:
        case = CaseConfig.load(args.case)
        result = build_batch(read_workbook(args.xlsx), case)
    except (WorkbookError, OSError, KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR
    out_dir = Path(args.staging_root) / case.batch_id
    path = out_dir / "proposal.yaml"
    if path.exists():
        # The file is where the review's decisions are written back to; regenerating
        # over it would silently discard them.
        print(f"error: {path} already exists - move it aside to regenerate",
              file=sys.stderr)
        return EXIT_LOAD_ERROR
    out_dir.mkdir(parents=True, exist_ok=True)
    save_staging_file(result.batch, str(path))
    print(f"{len(result.batch.proposals)} proposals, {len(result.findings)} findings")
    for finding in result.findings:
        print(f"  - {finding}")
    print(f"wrote {path}")
    print(f"next: python -m cbdb_agent validate --staging {path.as_posix()}")
    return EXIT_OK


def cmd_check_mirrors(args: argparse.Namespace) -> int:
    from .mirror_check import PairCodes, apply_reports, check_batch

    try:
        batch = load_staging_file(args.staging)
        config = load_config(args.env)
    except (StagingError, OSError, ValueError, ConfigError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_LOAD_ERROR
    client = HttpClient(config, AuditLog(config.local_audit_log_dir))
    pairs = None
    connection = None
    try:
        path = ensure_snapshot(config.sqlite_dir or snapshot_dir_from_env(),
                               allow_download=config.sqlite_autodownload, progress=print)
        if path is not None:
            connection = open_snapshot(path)
            pairs = PairCodes(connection)
    except Exception as exc:  # noqa: BLE001 - without codes every check says "unknown"
        print(f"Warning: snapshot unavailable ({exc})", file=sys.stderr)
    try:
        reports = check_batch(batch, MutationApi(client), pairs)
    except (AuthenticationError, AuthorizationError, RateLimitedError) as exc:
        # Batch-wide (AGENTS.md rule 10): stop, write nothing, say why.
        print(f"error: {exc} - stopped; nothing was written to {args.staging}",
              file=sys.stderr)
        return EXIT_SUBMISSION_FAILURES
    finally:
        if connection is not None:
            connection.close()
    for line in apply_reports(batch, reports):
        print(f"  {line}")
    save_staging_file(batch, args.staging)
    safe = sum(r.status == "safe" for r in reports)
    print(f"{len(reports)} pair update(s) checked, {safe} safe; wrote {args.staging}")
    return EXIT_OK


def _load_duplicates_sheet(path: str, sheet: str):
    """The 消歧表 layout: RA, date, reason, notes, person1 (kept), person2, ...
    Returns (header, [(group_id, row_values, person_ids)])."""
    import openpyxl  # requirements-dev: only this command reads a workbook
    ws = openpyxl.load_workbook(path, read_only=True)[sheet]
    rows = list(ws.iter_rows(values_only=True))
    out = []
    for i, r in enumerate(rows[1:], start=2):
        ids = [x for x in r[4:] if isinstance(x, int) and not isinstance(x, bool)]
        out.append((f"r{i}", list(r), ids))
    return list(rows[0]), out


def _overlap_clusters(groups):
    """Rows that share a person id are one person: they become one group, kept
    under the smallest id of all of them (the user's rule for ids on several rows),
    led by the first of those rows. Returns {lead: (keeper, merged, reason, members)}."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first_row = {}
    for gid, _, ids in groups:
        for pid in ids:
            if pid in first_row:
                parent[find(gid)] = find(first_row[pid])
            else:
                first_row[pid] = gid
    order = {gid: i for i, (gid, _, _) in enumerate(groups)}
    members = {}
    for gid, _, ids in groups:
        if ids:
            members.setdefault(find(gid), []).append(gid)
    rows = {gid: (row, ids) for gid, row, ids in groups}
    out = {}
    for gids in members.values():
        if len(gids) < 2:
            continue
        gids.sort(key=order.get)
        allids = sorted({pid for g in gids for pid in rows[g][1]})
        reasons = []
        for g in gids:
            r = str(rows[g][0][2] or "").strip()
            if r and r not in reasons:
                reasons.append(r)
        out[gids[0]] = (allids[0], allids[1:], "；".join(reasons), gids)
    return out


def _join_overlapping_rows(groups):
    """{gid: lead} for every row folded into a multi-row group (the lead included)."""
    return {g: lead for lead, (_, _, _, gids) in _overlap_clusters(groups).items() for g in gids}


def _indexed_snapshot(db_path):
    """The snapshot copied into memory with the person-column indexes it lacks
    (without them one group's plan is a dozen full scans). The file stays read-only."""
    import sqlite3
    from .person_merge import Snapshot
    src = open_snapshot(db_path)
    mem = sqlite3.connect(":memory:")
    src.backup(mem)
    src.close()
    for table, col in (
        ("ALTNAME_DATA", "c_personid"), ("BIOG_ADDR_DATA", "c_personid"),
        ("ENTRY_DATA", "c_personid"), ("ENTRY_DATA", "c_kin_id"), ("ENTRY_DATA", "c_assoc_id"),
        ("STATUS_DATA", "c_personid"), ("BIOG_TEXT_DATA", "c_personid"),
        ("BIOG_SOURCE_DATA", "c_personid"), ("KIN_DATA", "c_personid"), ("KIN_DATA", "c_kin_id"),
        ("ASSOC_DATA", "c_personid"), ("ASSOC_DATA", "c_assoc_id"), ("ASSOC_DATA", "c_kin_id"),
        ("ASSOC_DATA", "c_assoc_kin_id"), ("ASSOC_DATA", "c_tertiary_personid"),
        ("ASSOC_DATA", "c_assoc_claimer_id"), ("POSTED_TO_OFFICE_DATA", "c_personid"),
        ("POSTED_TO_ADDR_DATA", "c_personid"), ("EVENTS_DATA", "c_personid"),
        ("BIOG_INST_DATA", "c_personid"), ("MERGED_PERSON_DATA", "c_merged_from_personid"),
    ):
        mem.execute(f"create index ix_{table}_{col} on {table}({col})")
    return Snapshot(mem)


def cmd_merge_duplicates(args: argparse.Namespace) -> int:
    from .person_merge import link_groups, plan_group
    from . import person_merge_run as runner
    from .mcp_read import McpError, McpReader, overlay_live_rows

    header, groups = _load_duplicates_sheet(args.sheet, args.sheet_name)
    db_path = ensure_snapshot(allow_download=False, progress=print)
    if db_path is None:
        print("No CBDB snapshot available; the merge planner needs one for the code "
              "tables.", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    snap = _indexed_snapshot(db_path)
    live = not args.snapshot_only
    build = Path("data/build") / args.case
    build.mkdir(parents=True, exist_ok=True)
    state_path = build / "state.json"
    # groups the user has ruled are one person despite different names; kept in the
    # build directory so a resumed run after a reboot still knows
    confirmed_path = build / "confirmed-same-person.json"
    confirmed = json.loads(confirmed_path.read_text(encoding="utf-8")) if confirmed_path.is_file() else []
    for gid in (args.confirm_same_person or "").split(","):
        if gid.strip() and gid.strip() not in confirmed:
            confirmed.append(gid.strip())
    confirmed_path.write_text(json.dumps(confirmed, ensure_ascii=False), encoding="utf-8")

    client = api = None
    if live or not args.plan_only:
        try:
            config = load_config(args.env)
        except ConfigError as exc:
            print(f"Configuration error: {exc}", file=sys.stderr)
            return EXIT_CONFIG_ERROR
        if not args.plan_only and config.dry_run:
            # a dry run answers "success" to every write, which would walk the state
            # file through all phases without anything having happened
            print("merge-duplicates writes for real or not at all: .env has CBDB_DRY_RUN=true. "
                  "Use --plan-only to look, or unlock the production gate in .env.", file=sys.stderr)
            return EXIT_CONFIG_ERROR
        client = HttpClient(config, AuditLog(config.local_audit_log_dir))
        api = MutationApi(client)
    all_ids = sorted({pid for _gid, _row, ids in groups for pid in ids})

    def plan_all() -> dict:
        joined = _join_overlapping_rows(groups)
        plans = {}
        for gid, row, ids in groups:
            if len(ids) < 2 or gid in joined:
                continue
            plans[gid] = plan_group(snap, ids[0], ids[1:], str(row[2] or "").strip())
        for lead, (keeper, merged, reason, members) in _overlap_clusters(groups).items():
            plan = plan_group(snap, keeper, merged, reason)
            plan.notes.insert(0, f"id 出現在消歧表的多行中（{', '.join(members)}）：併為一組，合併到最小 id {keeper}")
            plans[lead] = plan
        for gid in confirmed:
            plan = plans.get(gid)
            if plan is None:
                continue
            # whether these are one man is exactly what the user has confirmed
            names = [d for d in plan.doubts if d.startswith(IDENTITY_DOUBTS)]
            if names:
                plan.doubts = [d for d in plan.doubts if d not in names]
                plan.notes.append("用戶確認為同一人：" + "；".join(names))
        # A group already merged and verified is history, not a neighbour to wait
        # for: with live rows, what it changed is already in what the others see.
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        done = {g for g, st in state.items() if st.get("status") == "verified"} if live else set()
        link_groups(snap, {g: p for g, p in plans.items() if g not in done})
        return plans

    plans: dict = {}
    for pass_no in range(1, args.max_passes + 1):
        if live:
            # Person rows come from production now; the snapshot keeps only the code
            # tables. Re-read on every pass, so a group deferred behind another one
            # is planned from the rows that group's merge left behind.
            print(f"Pass {pass_no}: reading {len(all_ids)} person(s) live through MCP "
                  f"(code tables from {db_path.name})…")
            try:
                overlay_live_rows(snap.db, McpReader(client), all_ids)
            except (McpError, CbdbApiError) as exc:
                print(f"Live read failed, nothing planned: {exc}", file=sys.stderr)
                _write_merge_report(args, header, groups, plans, state_path)
                return EXIT_SUBMISSION_FAILURES
            if state_path.is_file() and not args.plan_only:
                # A group stopped at the pre-write drift check was never written to;
                # with live rows it is simply planned again.
                state = json.loads(state_path.read_text(encoding="utf-8"))
                # Every such reason is about data that moved since the plan; a re-plan
                # that still fails the check records it again. Only groups this run
                # will go on to run are reset, so --only leaves the rest's reasons alone.
                wanted = set(args.only.split(",")) if args.only else None
                drifted = [g for g, st in state.items() if st.get("status") == "doubt" and "plan" not in st
                           and (wanted is None or g in wanted)]
                if drifted:
                    for g in drifted:
                        del state[g]
                    runner.save_state(state_path, state)
                    print(f"  re-planning {len(drifted)} group(s) the drift check had stopped")
        else:
            print(f"Planning from {db_path} (age {snapshot_age_days(db_path):.1f} days)…")
        plans = plan_all()
        print(f"{len(plans)} group(s); {sum(1 for p in plans.values() if p.doubts)} with doubts; "
              f"{sum(1 for p in plans.values() if p.deferred)} deferred (linked to another group); "
              f"{sum(len(p.ops) for p in plans.values() if not p.doubts and not p.deferred)} write(s) planned.")
        if args.plan_only:
            break
        before = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        submit_args = ["submit"] + (["--env", args.env] if args.env else [])
        try:
            run_plans = plans
            if args.only:
                wanted = set(args.only.split(","))
                run_plans = {g: p for g, p in plans.items() if g in wanted}
            state = runner.run(run_plans, client=client, api=api, repo=Path("."), state_path=state_path,
                               stop_file=build / "STOP",
                               batch_prefix=f"{args.batch_date}-{args.case}",
                               submit=lambda path: main(submit_args + ["--staging", path]),
                               chunk_size=args.chunk, limit=args.limit)
        except runner.HaltRun as exc:
            print(f"HALTED: {exc}", file=sys.stderr)
            _write_merge_report(args, header, groups, plans, state_path)
            return EXIT_SUBMISSION_FAILURES
        if (build / "STOP").exists() or not live or args.limit is not None:
            break
        landed = {g for g, st in state.items() if st.get("status") == "verified"} - \
                 {g for g, st in before.items() if st.get("status") == "verified"}
        if not landed or not any(p.deferred for p in plans.values()):
            break  # nothing new to plan around
    _write_merge_report(args, header, groups, plans, state_path)
    return EXIT_OK


def _write_merge_report(args, header, groups, plans, state_path: Path) -> None:
    if not args.report:
        return
    import openpyxl
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    wb = openpyxl.Workbook()
    done = wb.active
    done.title = "已處理"
    doubt = wb.create_sheet("有疑問")
    pending = doubt  # the user asked for two sheets: anything not done is a question
    for ws in (done, doubt):
        ws.append(header)
    joined = _join_overlapping_rows(groups)
    for gid, row, ids in groups:
        lead = joined.get(gid, gid)
        st = state.get(lead, {})
        plan = plans.get(lead)
        if st.get("plan"):
            from .person_merge_run import plan_from_json
            plan = plan_from_json(st["plan"])
        status = st.get("status")
        out = list(row)
        while len(out) < 4:
            out.append(None)
        lines = []
        if plan is None:
            lines.append("此行人物 id 少於兩個，無法合併")
            target = doubt
        elif plan.doubts:
            lines += plan.doubts
            target = doubt
        elif plan.deferred and status in (None, "planned"):
            lines.append(plan.deferred)
            target = pending
        elif status == "verified":
            target = done
            lines += plan.notes
            gone = [m for m in plan.merged if m not in plan.absent]
            lines.append(f"已合併入 {plan.keeper}（MERGED_PERSON_DATA 已建"
                         + (f"，{', '.join(map(str, gone))} 已軟刪除" if gone else "") + "）")
        elif status in (None, "planned"):
            target = pending
            lines.append("尚未執行（本輪未跑到）")
            lines += plan.notes
        else:
            target = doubt
            lines.append(f"狀態 {status}")
            lines += st.get("problems", [])
        note = "\n".join(lines)
        out[3] = (str(out[3]) + "\n" + note) if out[3] else note
        target.append(out)
    wb.save(args.report)
    print(f"Report written to {args.report}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m cbdb_agent")
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name, handler in (("validate", cmd_validate), ("submit", cmd_submit)):
        sub = subparsers.add_parser(name)
        group = sub.add_mutually_exclusive_group(required=True)
        group.add_argument("--staging", help="Path to a YAML staging file")
        group.add_argument("--input", help="Path to a structured JSON input batch")
        sub.add_argument(
            "--env",
            default=None,
            help="Path to a .env file (default: standard python-dotenv lookup)",
        )
        if name == "submit":
            sub.add_argument(
                "--dry-run",
                action="store_true",
                help="Force dry-run even if .env disables it (cannot force it off)",
            )
        sub.set_defaults(func=handler)

    apply_review = subparsers.add_parser(
        "apply-review",
        help="Write the review page's decisions.json back into a staging YAML",
    )
    apply_review.add_argument("--staging", required=True, help="Path to the YAML staging file")
    apply_review.add_argument(
        "--decisions", required=True, help="decisions.json exported by review/batch.html"
    )
    apply_review.set_defaults(func=cmd_apply_review)

    resume = subparsers.add_parser(
        "resume",
        help="Generate the unsent remainder of a batch that stopped part-way",
    )
    resume.add_argument(
        "--processed", required=True,
        help="data/processed/<batch-id>/ - the submitted proposal.yaml and its "
             "results.json",
    )
    resume.add_argument("--batch-id", required=True,
                        help="the NEW batch id to write under data/staging/")
    resume.add_argument(
        "--reconciliation", default=None,
        help="JSON saying what became of each indeterminate proposal (default: "
             "<processed>/reconciliation.json). Required if any proposal's "
             "outcome is unknown - see resume.py",
    )
    resume.add_argument("--staging-root", default="data/staging")
    resume.add_argument("--processed-root", default="data/processed")
    resume.set_defaults(func=cmd_resume)

    from_workbook = subparsers.add_parser(
        "from-workbook",
        help="Generate a staging batch from a 人物資料標準化 template workbook",
    )
    from_workbook.add_argument("--xlsx", required=True, help="the workbook")
    from_workbook.add_argument(
        "--case", required=True,
        help="cases/<case-id>/workbook.yaml: batch id, source text, update targets")
    from_workbook.add_argument("--staging-root", default="data/staging")
    from_workbook.set_defaults(func=cmd_from_workbook)

    check_mirrors = subparsers.add_parser(
        "check-mirrors",
        help="Read the reverse row of every kinship/association update live and "
             "record whether writing it is safe",
    )
    check_mirrors.add_argument("--staging", required=True)
    check_mirrors.add_argument("--env", default=None)
    check_mirrors.set_defaults(func=cmd_check_mirrors)

    merge = subparsers.add_parser(
        "merge-duplicates",
        help="Merge the duplicate persons listed in a 消歧表 (duplicates sheet)",
    )
    merge.add_argument("--sheet", required=True, help="The workbook holding the 消歧表")
    merge.add_argument("--sheet-name", default="duplicates")
    merge.add_argument("--case", required=True, help="Case id: names data/build/<case>/ and the batches")
    merge.add_argument("--batch-date", required=True, help="YYYY-MM-DD prefix for the batch ids")
    merge.add_argument("--confirm-same-person", default=None,
                       help="Comma-separated group ids the user ruled are one person despite different names, "
                            "dynasties or index years "
                            "(remembered in data/build/<case>/confirmed-same-person.json)")
    merge.add_argument("--plan-only", action="store_true", help="Plan and report, write nothing")
    merge.add_argument("--limit", type=int, default=None, help="Run at most this many groups")
    merge.add_argument("--only", default=None, help="Comma-separated group ids (r<row>) to run")
    merge.add_argument("--chunk", type=int, default=20, help="Groups per phase batch")
    merge.add_argument("--report", default=None, help="Write the 已處理/有疑問 workbook here")
    merge.add_argument("--env", default=None)
    merge.add_argument("--snapshot-only", action="store_true",
                       help="Plan person rows from the snapshot instead of reading them live "
                            "through MCP (the old behaviour; groups linked to another group "
                            "then wait for a newer snapshot)")
    merge.add_argument("--max-passes", type=int, default=5,
                       help="Live mode: plan-and-run passes, each one re-reading production, "
                            "so groups deferred behind another group's merge run in the next. "
                            "Each pass re-reads every sheet person (about 15 tables x "
                            "ids/200 MCP queries plus paging, at 1 req/s), so a pass on "
                            "a 1000-group sheet costs minutes before it writes anything")
    merge.set_defaults(func=cmd_merge_duplicates)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
