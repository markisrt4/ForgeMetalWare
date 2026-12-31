"""Trusted reusable workflow entry points. Product code is never imported or run."""

import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import quote

from forge_core.ecosystem import Record
from forge_release.artifact_metadata import MANIFEST, declarations, generate, local_record, positive
from forge_release.contracts import FILENAME, local_file, validate
from forge_release.evidence import fingerprint
from forge_release.materialization import install, staging
from forge_release.provider import GitHub, request
from forge_release.release_assets import anchored, asset_inventory, verify_assets
from forge_release.workflow_identity import require_run


def authorize(provider: GitHub, root: Path, role: str, env: Record) -> Record:
    """Derive the plan from the dispatch checkout and verify the live caller."""
    data = tomllib.loads(local_file(root, FILENAME).read_text(encoding="utf-8"))
    version = validate(root, data, provider.repository)
    revision = env["EXPECTED_SHA"]
    token = env["REQUEST_ID"]
    actor = env["RELEASE_ACTOR"]
    target = data["target"]
    if (
        not actor
        or env["GITHUB_ACTOR"] != actor
        or env["GITHUB_TRIGGERING_ACTOR"] != actor
        or env["GITHUB_EVENT_NAME"] != "workflow_dispatch"
        or env["GITHUB_RUN_ATTEMPT"] != "1"
        or env["GITHUB_REF"] != "refs/heads/" + target
        or not re.fullmatch("[a-f0-9]{40}", revision)
        or env["GITHUB_SHA"] != revision
        or not re.fullmatch("[A-Za-z0-9_-]{1,128}", token)
        or version != env["VERSION"]
        or data.get("downstream")
        or "inputs" not in data["certification"]
        or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
        != revision
        or provider.branch_revision(target) != revision
    ):
        raise ValueError("Unauthorized release dispatch")
    run = positive(int(env["GITHUB_RUN_ID"]))
    require_run(
        provider.run(run),
        run,
        data[role]["workflow"],
        target,
        repository=provider.repository,
        repository_id=positive(int(env["GITHUB_REPOSITORY_ID"])),
        owner_id=positive(int(env["GITHUB_REPOSITORY_OWNER_ID"])),
        revision=revision,
        attempt=1,
        title=f"Forge {role} / {token}",
    )
    plan = dict(
        data, version=version, revision=revision, tag=data["tag"].replace("{version}", version)
    )
    for entry in plan["artifacts"]:
        entry["file"] = entry["file"].replace("{version}", version)
    declarations(plan)
    if role == "publication" and "consumer_qualification" in data:
        candidate = positive(int(env["CANDIDATE_RUN"]))
        spec = data["consumer_qualification"]
        from forge_release.candidate_assets import candidate_archive, materialize
        from forge_release.operations import active_workflow

        row = provider.run(candidate)
        source = row["head_branch"]
        if source not in {b.replace("{version}", version) for b in data["source_branches"]}:
            raise ValueError("Ineligible candidate source")
        workflow = spec["workflow"]
        plan.update(
            source=source,
            repository_id=positive(int(env["GITHUB_REPOSITORY_ID"])),
            owner_id=positive(int(env["GITHUB_REPOSITORY_OWNER_ID"])),
            workflows={workflow: active_workflow(provider.workflows(), workflow)},
        )
        plan["candidate_archive"] = candidate_archive(provider, plan, candidate)
        with tempfile.TemporaryDirectory() as directory:
            verified = materialize(provider, plan, Path(directory) / "verified")
        if verified["digest"] != env["CANDIDATE_DIGEST"]:
            raise ValueError("Candidate run differs from qualification")
        plan["candidate_digest"] = verified["digest"]
    return plan


def require_unpublished(provider: GitHub, plan: Record) -> None:
    """Never repair, overwrite or adopt an existing product release."""
    tag = plan["tag"]
    if request(f"{provider.base}/git/matching-refs/tags/{quote(tag, safe='/')}") or any(
        row["tag_name"] == tag for row in provider.releases()
    ):
        raise ValueError("Existing release or overlapping tag. Inspect the original run")


def check_candidate(plan: Record, metadata: dict[str, bytes]) -> None:
    """Never publish rebuilt or substituted bytes under a qualified candidate identity."""
    if "consumer_qualification" in plan:
        assets = json.loads(metadata[MANIFEST])["artifacts"]
        if fingerprint(assets) != plan["candidate_digest"]:
            raise ValueError("Payload differs from downstream-qualified candidate")


def prepare(provider: GitHub, plan: Record, root: Path, run: int, token: str) -> None:
    """Create both metadata files exclusively before uploading run evidence."""
    require_unpublished(provider, plan)
    metadata = generate(root, plan, run, token)
    check_candidate(plan, metadata)
    for filename, body in metadata.items():
        with (root / filename).open("xb") as output:
            output.write(body)


def publish(provider: GitHub, plan: Record, root: Path, run: int, token: str) -> None:
    """Compare the closed draft and anchored evidence before making it visible."""
    metadata = generate(root, plan, run, token, prepared=True)
    check_candidate(plan, metadata)
    for file, body in metadata.items():
        if local_file(root, file).stat().st_size != len(body) or (root / file).read_bytes() != body:
            raise ValueError("Prepared release metadata changed")
    anchored(provider, run, token, metadata[MANIFEST])
    tag = plan["tag"]
    revision = plan["revision"]
    records = {item["file"]: item for item in json.loads(metadata[MANIFEST])["artifacts"]}
    records.update({file: local_record(root / file, file) for file in metadata})
    require_unpublished(provider, plan)
    subprocess.run(
        [
            "gh",
            "release",
            "create",
            tag,
            "--draft",
            "--repo",
            provider.repository,
            "--target",
            revision,
            "--title",
            tag,
            "--notes",
            f"Verified source {revision}",
            *(str(root / file) for file in records),
        ],
        check=True,
        timeout=1800,
    )
    matches = [r for r in provider.releases() if r["tag_name"] == tag]
    if (
        len(matches) != 1
        or matches[0]["draft"] is not True
        or matches[0]["prerelease"] is not False
        or matches[0]["target_commitish"] != revision
    ):
        raise ValueError("Ambiguous publication draft")
    number = positive(matches[0]["id"])
    assets = asset_inventory(provider, plan, number)
    for file, row in assets.items():
        if (
            row["size"] != records[file]["size"]
            or row["digest"] != "sha256:" + records[file]["sha256"]
        ):
            raise ValueError("Draft differs from prepared inventory")
    if provider.branch_revision(plan["target"]) != revision or request(
        f"{provider.base}/git/matching-refs/tags/{quote(tag, safe='/')}"
    ):
        raise ValueError("Publication target changed")
    request(f"{provider.base}/releases/{number}", {"draft": False}, method="PATCH")
    receipt = verify_assets(provider, plan, run, token)
    if receipt["release_id"] != number:
        raise ValueError("Published release identity changed")


def certify(provider: GitHub, plan: Record, env: Record, target: Path) -> Record:
    """Materialize only bytes verified against the supplied publication binding."""
    number = positive(int(env["PUBLICATION_RUN"]))
    release = positive(int(env["RELEASE_ID"]))
    digest = env["PROVENANCE_SHA256"]
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid publication digest")
    row = provider.run(number)
    token = row["display_title"].removeprefix("Forge publication / ")
    if not re.fullmatch("[A-Za-z0-9_-]{1,128}", token):
        raise ValueError("Invalid publication request")

    def check(run: Record) -> None:
        require_run(
            run,
            number,
            plan["publication"]["workflow"],
            plan["target"],
            repository=provider.repository,
            repository_id=positive(int(env["GITHUB_REPOSITORY_ID"])),
            owner_id=positive(int(env["GITHUB_REPOSITORY_OWNER_ID"])),
            revision=plan["revision"],
            attempt=1,
            title="Forge publication / " + token,
        )
        if (
            run["status"] != "completed"
            or run["conclusion"] != "success"
            or run["actor"]["login"] != env["RELEASE_ACTOR"]
        ):
            raise ValueError("Unverified publication run")

    check(row)
    with staging(target) as stage:
        if stage is None:
            raise ValueError("Missing certification staging directory")
        result = verify_assets(provider, plan, number, token, stage=stage)
        if result["release_id"] != release or result["provenance"]["sha256"] != digest:
            raise ValueError("Publication binding mismatch")
        check(provider.run(number))
        install(stage, target, result)
    return dict(result, repository=provider.repository, publication_run=number, request=token)


def main() -> None:
    """Run one fixed operation inside a reusable workflow."""
    env = dict(os.environ)
    provider = GitHub(env["GITHUB_REPOSITORY"])
    operation = sys.argv[1]
    role = "certification" if operation == "certify" else "publication"
    plan = authorize(provider, Path("product"), role, env)
    if operation == "certify":
        receipt = certify(provider, plan, env, Path("verified"))
        with Path("verification.json").open("x", encoding="utf-8") as output:
            json.dump(receipt, output, sort_keys=True)
    else:
        action = {"prepare": prepare, "publish": publish}[operation]
        action(provider, plan, Path("payload"), int(env["GITHUB_RUN_ID"]), env["REQUEST_ID"])


if __name__ == "__main__":
    main()
