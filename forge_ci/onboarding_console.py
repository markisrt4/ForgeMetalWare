"""Present onboarding readiness without leaking generated files into plain output."""

import argparse
import json
from dataclasses import asdict
from typing import Any

from forge_core.diagnostics import outcome_detail
from forge_core.lifecycle import Outcome, describe_exit
from forge_core.redaction import sanitize


def readiness(plan: dict[str, Any], args: argparse.Namespace) -> Outcome:
    """Separate proposal readiness from prerequisites for local adoption."""
    if args.preflight:
        if not plan["preflight"] or not all(plan["preflight"].values()):
            return Outcome(1, "FAILED", "Credential probe failed", "Review the failed probes")
        return describe_exit(0, [])
    blockers = [plan[key] for key in ("proposal_conflict", "enrollment_blocker") if plan.get(key)]
    adoption = []
    if plan.get("checkout_warning"):
        adoption.append(plan["checkout_warning"])
    elif not plan.get("checkout"):
        adoption.append("Locate a matching checkout with --checkout-root or --checkout")
    if plan.get("pin_required") and plan.get("layout") != "contract":
        adoption.append(plan["pin_required"])
    if args.adopt or args.checkout:
        blockers.extend(adoption)
    plan["registry_blockers"] = [
        plan[key] for key in ("proposal_conflict", "enrollment_blocker") if plan.get(key)
    ]
    plan["adoption_blockers"] = adoption
    plan["blockers"] = blockers
    if blockers:
        return Outcome(2, "BLOCKED", "Onboarding prerequisites missing", "Resolve listed blockers")
    if args.apply:
        return Outcome(0, "COMPLETE", "Local changes prepared", "Review the local changes")
    return Outcome(
        0,
        "ADOPTION BLOCKED" if adoption else "READY",
        "Enrollment preview complete",
        "Review before using --apply",
    )


def display(output: Any, args: argparse.Namespace, status: int) -> int:
    """Retain the single-object and batch-array JSON formats."""
    plans = output if isinstance(output, list) else [output]
    ready = 0
    for plan in plans:
        result = readiness(plan, args)
        plan["outcome"] = asdict(result)
        status = max(status, result.status)
        ready += int(result.status == 0)
        if args.json:
            continue
        lines = [
            f"{plan['repository']}  {plan['language']}  {result.state}",
            f"  Ecosystem     {plan['ecosystem_profile']}",
            f"  Adoption      {plan.get('adoption_branch') or 'unattached'}  "
            f"{plan.get('adoption_revision') or ''}  {plan.get('checkout', '')}",
            f"  Qualification {plan['branch']}  {plan['revision']}",
            f"  Release       {plan.get('release_branch') or 'not proposed'}",
        ]
        for key, label in (("module_roots", "Python"), ("native_roots", "Native")):
            if plan.get(key):
                lines.append(f"  {label} roots  {', '.join(plan[key])}")
        if pin := plan.get("release_pin"):
            lines.append(
                f"  Distribution  {pin['repository']} v{pin['version']} ({plan['pin_source']})"
            )
            lines.append(f"  SHA256SUMS    {pin['manifest']}")
            if installed := plan.get("installed_runtime_version"):
                note = " (differs from target)" if installed != pin["version"] else ""
                lines.append(f"  Runtime channel  v{installed}{note}")
        lines.append("  Workflows     " + (", ".join(plan.get("workflows", [])) or "none"))
        if not args.preflight:
            if plan.get("workflow_action"):
                lines.append("  " + plan["workflow_action"])
            if plan.get("release_review"):
                lines.append("  " + plan["release_review"])
            if plan.get("enrollment"):
                lines.append("  Registry proposal  disabled, agent dispatch off")
        for key in ("preflight", "preflight_diagnostics", "adoption"):
            for name, value in plan.get(key, {}).items():
                lines.append(f"  {name}  {value}")
        if plan.get("proposal"):
            lines.append(f"  Review {plan['proposal']} (disabled)")
        if not args.preflight:
            blocked = plan["adoption_blockers"] or plan["blockers"]
            lines.append("  Checkout adoption  " + ("blocked" if blocked else "ready"))
        for item in dict.fromkeys(plan.get("blockers", []) + plan.get("adoption_blockers", [])):
            lines.append(f"  Action required  {item}")
        print(sanitize("\n".join(lines)))
    if args.json:
        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        mode = "Preflight" if args.preflight else "Apply" if args.apply else "Preview"
        stage = "Registry preview" if mode == "Preview" else mode
        print(f"{stage}  {ready}/{len(plans)} ready  ·  exit {status}")
        if not args.preflight:
            count = sum(not plan["adoption_blockers"] and not plan["blockers"] for plan in plans)
            print(f"Checkout adoption  {count}/{len(plans)} ready")
            certified = sum(bool(plan.get("certified")) for plan in plans)
            print(f"Certification  {certified}/{len(plans)} certified")
        if status:
            print(
                outcome_detail(
                    next(Outcome(**p["outcome"]) for p in plans if p["outcome"]["status"] == status)
                )
            )
        elif mode == "Preview":
            print("No changes made. Review before --apply. Add --adopt to include checkout edits.")
    return status
