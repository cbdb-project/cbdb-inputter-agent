"""Run planned person merges (person_merge.py) against the live server, in chunks.

For each chunk of groups:

1. **Drift check** - read every person of every group live (`/cbdbapi/person`) and
   compare with the fingerprint the plan was built from. A group whose people have
   changed since the snapshot is not written; it becomes a doubt. This live read is
   what decides that the snapshot's rows are still the rows to copy (AGENTS.md: the
   snapshot never decides what is currently true).
2. **Phase A** - creates/updates onto the keeper (and re-pointed orphan relations).
3. **Phase B** - deletes, only for groups whose phase A fully succeeded, so nothing
   is deleted whose copy did not land.
4. **Phase C** - soft-delete each merged person and write MERGED_PERSON_DATA, only
   for groups whose phase B fully succeeded, so no person is retired with rows left.
5. **Verify** - read the keeper and the merged persons back live.

Each phase is an ordinary staging batch submitted through `cli submit`, so the
whitelist, the gates, the audit log and `data/processed/<batch>/results.json` all
apply as for any other batch. An indeterminate write or an auth failure stops the
whole run (`HaltRun`); the state file then says exactly which group was in flight.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import yaml

from .person_merge import (
    GroupPlan,
    fingerprint_diff,
    fingerprint_from_live,
)


class HaltRun(RuntimeError):
    pass


def _jsonable(v: Any) -> Any:
    if isinstance(v, frozenset):
        return sorted(v)
    return v


def plan_to_json(plan: GroupPlan) -> dict:
    """What a resumed run needs of a plan, so a group that has started is always
    finished with the plan it started with - never re-planned from a newer snapshot."""
    return {
        "keeper": plan.keeper, "merged": plan.merged, "reason": plan.reason,
        "notes": plan.notes, "absent": plan.absent,
        "ops": [{"phase": o.phase, "resource": o.resource, "operation": o.operation,
                 "person_id": o.person_id,
                 "target_pk": ({k: _jsonable(v) for k, v in o.target_pk.items()}
                               if o.target_pk else None),
                 "changes": {k: _jsonable(v) for k, v in o.changes.items()}, "why": o.why,
                 "expect": {k: _jsonable(v) for k, v in o.expect.items()}}
                for o in plan.ops],
        "expected_keeper": {k: [[list(key), n] for key, n in c.items()]
                            for k, c in (plan.expected_keeper or {}).items()},
        "keeper_postings": [[list(key), n] for key, n in
                            plan.fingerprints.get(plan.keeper, {}).get("postings", Counter()).items()],
    }


def plan_from_json(d: dict) -> GroupPlan:
    from .person_merge import Op
    plan = GroupPlan(keeper=d["keeper"], merged=d["merged"], reason=d["reason"])
    plan.notes = d.get("notes", [])
    plan.absent = d.get("absent", [])
    plan.ops = [Op(**o) for o in d["ops"]]
    plan.expected_keeper = {k: Counter({tuple(key): n for key, n in v})
                            for k, v in d.get("expected_keeper", {}).items()}
    plan.fingerprints = {plan.keeper: {"postings": Counter(
        {tuple(key): n for key, n in d.get("keeper_postings", [])})}}
    return plan


def phase_batch(batch_id: str, items: list[tuple[str, GroupPlan, list[int]]], phase: str) -> dict:
    """items: (group id, plan, indexes into plan.ops to send). Proposal ids carry the
    op's index in the plan, so a result maps back to its op across restarts."""
    proposals = []
    for gid, plan, idxs in items:
        for i in idxs:
            op = plan.ops[i]
            proposals.append({
                "id": f"{gid}-{phase}{i:03d}",
                "resource": op.resource,
                "operation": op.operation,
                "person_id": op.person_id,
                "target_pk": ({k: _jsonable(v) for k, v in op.target_pk.items()}
                              if op.target_pk else None),
                "changes": {k: _jsonable(v) for k, v in op.changes.items()},
                "source_quote": f"消歧表合併 {plan.keeper} <- {plan.merged}: {op.why}",
                "confidence": "high",
            })
    return {"batch_id": batch_id, "batch_notes": f"person merge, phase {phase}",
            "proposals": proposals}


def submit_batch(repo: Path, batch: dict, submit: Callable[[str], int]) -> dict[str, dict]:
    """Write the batch to data/staging, submit it, return {proposal_id: result}."""
    d = repo / "data" / "staging" / batch["batch_id"]
    d.mkdir(parents=True, exist_ok=True)
    path = d / "proposal.yaml"
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(batch, f, allow_unicode=True, sort_keys=False)
    started = time.time() - 1
    submit(str(path))
    base = repo / "data" / "processed" / batch["batch_id"]
    candidates = [base] + list(base.parent.glob(base.name + "-attempt*"))
    # only a results.json written by THIS submit: an older attempt's (same batch id
    # after a state reset) would mark groups done whose writes never went out
    fresh = [c / "results.json" for c in candidates
             if (c / "results.json").is_file() and (c / "results.json").stat().st_mtime >= started]
    if not fresh:
        raise HaltRun(f"{batch['batch_id']}: this submit wrote no results.json - it did not run "
                      "(validation or configuration error?); nothing is marked done")
    newest = max(fresh, key=lambda f: f.stat().st_mtime)
    results = json.loads(newest.read_text(encoding="utf-8"))
    return {r["proposal_id"]: r for r in results}


def group_outcome(gid: str, phase: str, results: dict[str, dict], sent: list[int]) -> list[str]:
    prefix = f"{gid}-{phase}"
    bad = [f"{k}: {v['status']} {v.get('error') or ''}".strip() for k, v in results.items()
           if k.startswith(prefix) and k[len(prefix):].isdigit() and v["status"] != "success"]
    # every proposal sent must have its own result, or nothing is known about it
    bad += [f"{prefix}{i:03d}: no result" for i in sent if f"{prefix}{i:03d}" not in results]
    return bad


def live_person(client, pid: int) -> dict | None:
    from .http_client import NotFoundError
    try:
        return client.get("/cbdbapi/person", params={"id": pid, "mode": "json"}, public=True)
    except NotFoundError:
        return None


def drift_check(client, plan: GroupPlan, api=None) -> list[str]:
    problems = []
    if api is not None:
        problems += expectation_check(api, plan)
    # The weekly snapshot leaves out soft-deleted persons AND their rows, so "absent"
    # there means gone (404) or already renamed <待删除>. Only the MERGED_PERSON_DATA
    # row is written for such an id, which is right only if nothing is left on it.
    for pid in plan.absent:
        body = live_person(client, pid)
        if body is None:
            continue
        fp = fingerprint_from_live(body)
        if fp["name"] != "<待删除>":
            problems.append(f"{pid} 快照中不存在，但線上是正常人物（{fp['name']}），需重新規劃")
            continue
        left = {k: sum(v.values()) for k, v in fp.items() if isinstance(v, Counter) and sum(v.values())}
        if left:
            problems.append(f"{pid} 已軟刪除（<待删除>）但線上仍有記錄 {left}，快照無原始資料可搬，需人工處理")
    for pid, expected in plan.fingerprints.items():
        body = live_person(client, pid)
        if body is None:
            problems.append(f"{pid} 線上已不存在")
            continue
        diff = fingerprint_diff(expected, fingerprint_from_live(body))
        if diff:
            problems.append(f"{pid} 與快照不一致：" + "；".join(diff))
    return problems


def expectation_check(api, plan: GroupPlan) -> list[str]:
    """Every update in the plan assumed values for the fields it writes (BIOG_MAIN
    blanks it fills, the keeper's note it appends to). Read them live: a field that
    someone changed since the snapshot must not be overwritten from the snapshot."""
    from .http_client import NotFoundError
    from .models import find_spec_by_alias
    problems = []
    for op in plan.ops:
        if op.operation != "update" or not op.expect:
            continue
        spec = find_spec_by_alias(op.resource)
        pk = dict(op.target_pk or {})
        if "c_personid" in spec.pk_fields:
            pk["c_personid"] = op.person_id
        try:
            body = api.get(spec.key, person_id=op.person_id, target_pk=pk)
        except NotFoundError:
            problems.append(f"{op.resource} {pk} 線上已不存在")
            continue
        row = (body.get("result") or {}).get("row") if isinstance(body, dict) else None
        if not isinstance(row, dict):
            problems.append(f"{op.resource} {pk} 讀不到")
            continue
        for k, v in op.expect.items():
            if _norm(row.get(k)) != _norm(v) and not (_blank(row.get(k)) and _blank(v)):
                problems.append(f"{op.resource} {pk}.{k} 線上值已變（快照 {v!r}，線上 {row.get(k)!r}）")
    return problems


def _blank(v: Any) -> bool:
    from .person_merge import missing
    return missing(v)


def verify_group(client, plan: GroupPlan) -> list[str]:
    """After phase C: each merged person retired, keeper carrying no relation to the
    retired ids, and every non-relation fact the plan expected on the keeper."""
    problems = []
    for pid in plan.merged:
        body = live_person(client, pid)
        if body is None:
            continue
        name = body["Package"]["PersonAuthority"]["PersonInfo"]["Person"]["BasicInfo"].get("ChName")
        if name != "<待删除>":
            problems.append(f"{pid} 未被軟刪除（姓名仍為 {name}）")
    body = live_person(client, plan.keeper)
    if body is None:
        return problems + [f"person1 {plan.keeper} 線上讀不到"]
    live = fingerprint_from_live(body)
    for cat in ("kinship", "associations"):
        bad = [k for k in live[cat] if k[0] in {str(m) for m in plan.merged}]
        if bad:
            problems.append(f"person1 仍有指向已合併 id 的{cat}：{bad}")
    exp = plan.expected_keeper or {}
    from .person_merge import normalize_name

    def norm(c: Counter) -> Counter:
        # the server folds variant characters on write (淸畬 is stored as 清畬)
        return Counter({(k[0], normalize_name(k[1])) + tuple(k[2:]): n for k, n in c.items()})

    for cat, want in exp.items():
        have = live.get(cat, Counter())
        if cat == "aliases":
            want, have = norm(Counter(want)), norm(have)
        missing_here = Counter(want) - have
        if missing_here:
            problems.append(f"person1 缺少預期的 {cat}：{dict(missing_here)}")
    return problems


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------------
# Reconciliation: which of a phase's ops are already on the server. This is what makes
# a run safe to stop at ANY moment - a kill, a crash, a reboot mid-request - and to
# resume: an interrupted phase is never re-sent blindly, only its ops that the live
# server shows as not applied.

def _norm(v: Any) -> str:
    return "" if v is None else str(v).strip()


def op_applied(api, client, plan: GroupPlan, op, posting_budget: dict) -> bool:
    from .http_client import ConflictError, NotFoundError
    from .models import find_spec_by_alias
    spec = find_spec_by_alias(op.resource)
    pk = dict(op.target_pk or {})
    if "c_personid" in spec.pk_fields:
        pk["c_personid"] = op.person_id
    if op.resource == "merged-person" and op.operation == "create":
        # no read surface at all: re-send; an existing row answers 409
        try:
            api.create(spec.key, person_id=op.person_id, target_pk=pk,
                       changes=op.changes, resource_string=op.resource)
        except ConflictError:
            pass
        return True
    if op.resource == "postings" and op.operation == "create":
        office = str(pk["c_office_id"])
        need = 1  # one display row per posting, whatever its addresses (sqlPostings)
        if posting_budget.get(office, 0) >= need:
            posting_budget[office] -= need
            return True
        return False
    try:
        body = api.get(spec.key, person_id=op.person_id, target_pk=pk)
    except NotFoundError:
        return op.operation == "delete"
    row = (body.get("result") or {}).get("row") if isinstance(body, dict) else None
    if op.operation == "delete":
        if spec.key == "basicinformation":
            return isinstance(row, dict) and row.get("c_name_chn") == "<待删除>"
        return False
    if op.operation == "create":
        # a row at that key is only our copy if it carries what we planned to write
        return isinstance(row, dict) and all(
            _norm(row.get(k)) == _norm(v) for k, v in op.changes.items() if not isinstance(v, list))
    # update: every changed field now holds the planned value
    return isinstance(row, dict) and all(_norm(row.get(k)) == _norm(v) for k, v in op.changes.items())


def unapplied_ops(api, client, plan: GroupPlan, phase: str) -> list[int]:
    budget: dict = {}
    if phase == "A" and any(o.resource == "postings" and o.operation == "create" for o in plan.ops):
        body = live_person(client, plan.keeper)
        live = fingerprint_from_live(body)["postings"] if body else Counter()
        base = plan.fingerprints.get(plan.keeper, {}).get("postings", Counter())
        budget = {k[0]: live[k] - base.get(k, 0) for k in live}
    return [i for i, o in enumerate(plan.ops)
            if o.phase == phase and not op_applied(api, client, plan, o, budget)]


PHASES = (("A", "checked"), ("B", "A_done"), ("C", "B_done"))


def _status_phase(status: str) -> tuple[str, str] | None:
    """For an in-flight status: (phase, kind) where kind is submitting/halted/partial."""
    for ph in "ABC":
        for kind in ("submitting", "halted", "partial"):
            if status == f"{ph}_{kind}":
                return ph, kind
    return None


def run(plans: dict[str, GroupPlan], *, client, api, repo: Path, batch_prefix: str,
        state_path: Path, submit: Callable[[str], int], chunk_size: int = 20,
        limit: int | None = None, stop_file: Path | None = None,
        log: Callable[[str], None] = print) -> dict:
    """Merge the clean groups of `plans`, chunk by chunk, resumably.

    Safe to interrupt anywhere. On every start, groups left in flight by an earlier
    run (``*_submitting``, ``*_halted``) are reconciled op by op against the live
    server and only their unapplied ops are sent; ``*_partial`` groups (a definite
    4xx) are reconciled but never re-sent. A group that has started is always
    continued with the plan stored in the state file, not a fresh one. Creating
    `stop_file` stops the run cleanly at the next chunk or phase boundary.
    """
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}

    def stopping() -> bool:
        if stop_file is not None and stop_file.exists():
            log(f"STOP file {stop_file} found: stopping cleanly (state saved). "
                "Delete it and re-run the same command to continue.")
            return True
        return False

    def stored(g: str) -> GroupPlan:
        return plan_from_json(state[g]["plan"])

    chunk_no = 1 + max([int(s.get("chunk", 0)) for s in state.values()] + [0])

    # 1. finish whatever an earlier run left in flight
    inflight = [g for g, st in state.items()
                if st.get("status") in ("checked", "A_done", "B_done", "C_done")
                or _status_phase(st.get("status", ""))]
    if inflight:
        log(f"== resuming {len(inflight)} in-flight group(s)")
        for g in inflight:
            st = state[g]
            hit = _status_phase(st["status"])
            if hit is None:
                continue  # "checked": nothing sent yet, the phase loop below takes it
            ph, kind = hit
            plan = stored(g)
            left = unapplied_ops(api, client, plan, ph)
            prev = {"A": "checked", "B": "A_done", "C": "B_done"}[ph]
            if not left:
                st["status"] = f"{ph}_done"
                st.pop("problems", None)
            elif kind == "partial":
                note = f"對帳後仍有 {len(left)} 項未完成"
                st["problems"] = [p for p in st.get("problems", []) if not p.startswith("對帳後仍有")] + [note]
            else:
                st["status"] = prev
                st["resume_ops"] = {ph: left}
        save_state(state_path, state)
        resume = [g for g in inflight if state[g]["status"] in ("checked", "A_done", "B_done", "C_done")]
        if not _run_phases(resume, {g: stored(g) for g in resume}, state, client=client, repo=repo,
                           tag=f"{batch_prefix}-c{chunk_no:04d}", state_path=state_path,
                           submit=submit, stopping=stopping, log=log):
            return state
        chunk_no += 1

    # 2. new groups
    todo = [g for g, p in plans.items() if not p.doubts and not p.deferred and g not in state]
    if limit is not None:
        todo = todo[:limit]
    for start in range(0, len(todo), chunk_size):
        if stopping():
            return state
        chunk = todo[start:start + chunk_size]
        tag = f"{batch_prefix}-c{chunk_no:04d}"
        log(f"== {tag}: {len(chunk)} group(s)")
        ready = []
        for g in chunk:
            problems = drift_check(client, plans[g], api)
            if problems:
                state[g] = {"status": "doubt", "chunk": chunk_no, "problems": problems}
            else:
                ready.append(g)
                state[g] = {"status": "checked", "chunk": chunk_no, "plan": plan_to_json(plans[g])}
        save_state(state_path, state)
        if not _run_phases(ready, {g: plans[g] for g in ready}, state, client=client, repo=repo,
                           tag=tag, state_path=state_path, submit=submit, stopping=stopping, log=log):
            return state
        log(f"   {Counter(state[g]['status'] for g in chunk)}")
        chunk_no += 1
    return state


def _run_phases(groups, plans, state, *, client, repo, tag, state_path, submit, stopping, log) -> bool:
    """Phases A, B, C and verification for `groups`. False if a STOP was requested."""
    for phase, prev in PHASES:
        if stopping():
            return False
        items = []
        for g in groups:
            st = state[g]
            if st["status"] != prev:
                continue
            idxs = (st.get("resume_ops") or {}).get(phase)
            if idxs is None:
                idxs = [i for i, o in enumerate(plans[g].ops) if o.phase == phase]
            items.append((g, plans[g], idxs))
        sendable = [it for it in items if it[2]]
        for g, _, idxs in items:
            if not idxs:
                state[g]["status"] = f"{phase}_done"
        if not sendable:
            save_state(state_path, state)
            continue
        batch_id = f"{tag}-{phase}" + ("-resume" if any(state[g].get("resume_ops") for g, _, _ in sendable) else "")
        for g, _, _ in sendable:
            state[g]["status"] = f"{phase}_submitting"
            state[g]["batch"] = batch_id
        save_state(state_path, state)
        results = submit_batch(repo, phase_batch(batch_id, sendable, phase), submit)
        halted = any(r["status"] == "skipped_auth_aborted" for r in results.values())
        for g, _, idxs in sendable:
            bad = group_outcome(g, phase, results, idxs)
            state[g].pop("resume_ops", None)
            if not bad:
                state[g]["status"] = f"{phase}_done"
            else:
                state[g]["status"] = f"{phase}_halted" if halted else f"{phase}_partial"
                state[g]["problems"] = bad
        save_state(state_path, state)
        if halted:
            raise HaltRun(f"{batch_id} stopped on an indeterminate write or an auth failure. "
                          "Fix the cause (network/token), then re-run: the halted groups are "
                          "reconciled against the live server before anything is re-sent.")
    for g in groups:
        if state[g]["status"] != "C_done":
            continue
        problems = verify_group(client, plans[g])
        state[g]["status"] = "verified" if not problems else "verify_failed"
        if problems:
            state[g]["problems"] = problems
    save_state(state_path, state)
    return True
