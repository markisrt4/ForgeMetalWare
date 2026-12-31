"""Check declared workflow interfaces at the exact candidate commit."""

import re

from forge_core.ecosystem import Record
from forge_release.discovery import BUILTIN, ReleaseContext
from forge_release.hosted_readiness import PrerequisiteError, inspecting
from forge_release.operations import active_workflow
from forge_release.provider import GitHub, dispatch_inputs


def mapped_inputs(spec: Record, schema: Record) -> None:
    """Check compatibility without constructing a privileged dispatch request."""
    mapping = spec["inputs"]
    for role, key in mapping.items():
        kinds = {"string"}
        if role in {"publish", "hosted_candidate", "certification_only"}:
            kinds = {"boolean"}
        elif role in {"original_run", "retry_run", "publication_run", "release_id"}:
            kinds.add("number")
        if key not in schema or schema[key].get("type", "string") not in kinds:
            raise ValueError(f"{spec['workflow']} requires compatible input {key} for {role}")
    remaining = {k: v for k, v in schema.items() if k not in mapping.values()}
    dispatch_inputs(remaining, {})


def workflow_plan(
    provider: GitHub, context: ReleaseContext, default_branch: str, default_revision: str
) -> Record:
    """Pin active workflow IDs and definition blobs for every release role."""
    contract = context.contract
    publication, certification, recovery = (
        contract[k] for k in ("publication", "certification", "recovery")
    )
    names = dict.fromkeys(
        [
            *contract["qualification"],
            publication["workflow"],
            certification["workflow"],
            recovery["workflow"],
        ]
    )
    with inspecting("Workflow registration"):
        inventory = provider.workflows()
        if not isinstance(inventory, list) or any(
            not isinstance(row.get("path"), str) or not isinstance(row.get("state"), str)
            for row in inventory
        ):
            raise ValueError("Invalid workflow inventory")
    if not re.fullmatch("[a-f0-9]{40}", default_revision):
        raise ValueError("Cannot verify default branch workflow registration")
    receipts: Record = {}
    publication_title = ""
    certification_title = ""
    independent_certification = context.contract_source != BUILTIN and "inputs" in certification
    dispatched = [publication, recovery]
    if independent_certification:
        dispatched.append(certification)
    for name in names:
        path = ".github/workflows/" + name
        matching = [row for row in inventory if row["path"] == path]
        if len(matching) != 1 or matching[0]["state"] != "active":
            state = "missing" if not matching else "inactive" if len(matching) == 1 else "ambiguous"
            raise PrerequisiteError(
                name, state, f"Review workflow registration on {default_branch}"
            )
        entry = active_workflow(inventory, name)
        if type(entry.get("id")) is not int or entry["id"] <= 0:
            raise ValueError(f"Expected one active workflow for {name}")
        with inspecting(f"Candidate workflow {name}"):
            definition = provider.definition(path, context.revision)
        if not re.fullmatch("[a-f0-9]{40}", definition["definition_sha"]) or not definition["jobs"]:
            raise ValueError(f"Missing workflow definition or jobs for {name}")
        if not definition["triggers"]:
            raise ValueError(f"No workflow triggers for {name}")
        if (
            context.contract_source == BUILTIN
            and name == recovery["workflow"]
            and "rollout" not in definition["jobs"]
        ):
            raise ValueError("Missing DevCore rollout job")
        for spec in dispatched:
            if name == spec["workflow"]:
                if not definition["dispatchable"]:
                    raise ValueError(f"{name} does not accept dispatch")
                mapped_inputs(spec, definition["inputs"])
        if definition["dispatchable"] and (
            name in contract["qualification"]
            or any(name == spec["workflow"] for spec in dispatched)
        ):
            with inspecting(f"Register {name} on {default_branch} before integration"):
                registered = provider.definition(path, default_revision)
                if registered["dispatchable"] is not True:
                    raise PrerequisiteError(
                        name, "inactive", f"Review workflow_dispatch on {default_branch}"
                    )
        if name == certification["workflow"]:
            if certification["job"] not in definition["jobs"]:
                raise ValueError(f"Missing certification job in {name}")
            certification_title = definition.get("run_name", "")
        if name == publication["workflow"]:
            publication_title = definition.get("run_name", "")
            if "downstream" in contract and contract["downstream"]["job"] not in definition["jobs"]:
                raise ValueError(f"Missing synchronization job in {name}")
            if context.contract_source == BUILTIN and "package" not in definition["jobs"]:
                raise ValueError("Missing DevCore packaging job")
        receipts[name] = {
            "id": entry["id"],
            "definition_sha": definition["definition_sha"],
            "dispatchable": definition["dispatchable"],
            "requirements": definition.get("requirements", {}),
            "jobs": definition["jobs"],
        }
    if context.contract_source != BUILTIN:
        workflow = publication["workflow"]
        key = publication["inputs"]["request_id"]
        receipts[workflow]["correlated"] = (
            publication_title == "Forge publication / $" + "{{ inputs." + key + " }}"
        )
    if independent_certification:
        workflow = certification["workflow"]
        key = certification["inputs"]["request_id"]
        receipts[workflow]["correlated"] = (
            certification_title == "Forge certification / $" + "{{ inputs." + key + " }}"
        )
        if not receipts[workflow]["correlated"]:
            raise ValueError(f"{workflow} requires a correlated certification run name")
    if context.contract_source == BUILTIN:
        # Reusable-only workflows may lack a standalone Actions inventory entry.
        package = provider.definition(".github/workflows/platform-package.yml", context.revision)
        if (
            "workflow_call" not in package["triggers"]
            or "candidate" not in package["jobs"]
            or not re.fullmatch("[a-f0-9]{40}", package["definition_sha"])
        ):
            raise ValueError("Missing reusable packaging capability")
        receipts["package-release.yml"]["reusable_definition_sha"] = package["definition_sha"]
        receipts["platform-package.yml"] = {
            "definition_sha": package["definition_sha"],
            "requirements": package.get("requirements", {}),
        }
    return receipts


def release_steps(
    context: ReleaseContext, publication_available: bool, certification_ready: bool
) -> list[Record]:
    """Describe capabilities independently of qualification progress or approval."""
    builtin = context.contract_source == BUILTIN
    steps = {
        name: True
        for name in (
            "candidate",
            "contract",
            "readiness",
            "approval",
            "local qualification",
            "hosted qualification",
        )
    }
    if "consumer_qualification" in context.contract:
        steps["downstream qualification"] = True
    steps.update(
        {
            name: builtin
            for name in (
                "integration",
                "publication",
                "artifact verification",
                "independent certification",
            )
        }
    )
    steps["integration"] = steps["independent certification"] = (
        publication_available and certification_ready
    )
    steps["publication"] = publication_available
    steps["artifact verification"] = publication_available
    if "downstream" in context.contract:
        steps["downstream synchronization"] = builtin
    if context.contract["retirement"] == "after-certification":
        steps["branch retirement"] = publication_available and certification_ready
    return [{"step": name, "supported": supported} for name, supported in steps.items()]
