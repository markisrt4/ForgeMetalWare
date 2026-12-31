"""Hosted repository capabilities backed by bounded GitHub CLI requests."""

import base64
import hashlib
import importlib
import json
import re
import subprocess
import time
from typing import Any, Protocol
from urllib.parse import quote, urlencode

from forge_core.diagnostics import failed_diagnostics
from forge_core.ecosystem import Record
from forge_core.redaction import sanitize
from forge_release.registry import valid_repository


def failure_excerpt(logs: str) -> list[str]:
    """Extract bounded error lines before verbose build output can displace them."""

    raw = "\n".join(line.split("\t", 2)[-1] for line in logs.splitlines())
    messages = failed_diagnostics(raw)
    messages.extend(
        line.strip()
        for line in sanitize(raw).splitlines()
        if re.search(r"validation outcome failure|blocked by", line)
    )

    def priority(line: str) -> int:
        line = line.strip()
        if re.search(
            r"^(?:\w*(?:Error|Exception):|.*?:\d+(?::\d+)?:\s+(?:fatal )?error:)",
            line,
        ):
            return 0
        if re.search(r"validation outcome failure|blocked by|No such file or directory", line):
            return 1
        if re.search(r"(?i)warning:|\b\w*Warning\b|^sha256:", line):
            return 4
        if "Process completed with exit code" in line:
            return 3
        return 2

    ranked = sorted(dict.fromkeys(messages), key=priority)
    return [" ".join(line.split())[:240] for line in ranked[:3]]


class Provider(Protocol):
    """Hosted reads and explicit mutations used by the release console."""

    def repositories(self, owner: str) -> list[Record]: ...
    def identity(self) -> Record: ...
    def revision(self, branch: str) -> str: ...
    def workflows(self) -> list[Record]: ...
    def definition(self, path: str, revision: str) -> Record: ...
    def runs(self, branch: str, revision: str, workflow: str) -> list[Record]: ...
    def history(self, workflow: str, created: str) -> list[Record]: ...
    def run(self, number: int) -> Record: ...
    def jobs(self, number: int) -> list[Record]: ...
    def logs(self, number: int, *, diagnostic: bool = False) -> str: ...
    def artifacts(self, number: int) -> list[Record]: ...
    def download(self, artifact: Record) -> bytes: ...
    def releases(self) -> list[Record]: ...
    def dispatch(self, workflow: str, branch: str, inputs: Record) -> int: ...
    def control(self, number: int, action: str) -> None: ...
    def integrate(self, branch: str, revision: str) -> None: ...
    def publish(self, workflow: str, payload: Record) -> Record: ...


class AccessDenied(OSError):
    """Authentication or authorization failed, distinct from an absent resource."""


def request(endpoint: str, data: Record | None = None, *, method: str = "POST") -> Any:
    """Retry transient reads only. Never print raw response bodies."""
    command = ["gh", "api", "--hostname", "github.com", endpoint]
    if data is not None:
        command.extend(["--method", method, "--input", "-"])
    for attempt in range(3):
        try:
            result = subprocess.run(
                command,
                input=json.dumps(data).encode() if data is not None else None,
                capture_output=True,
                timeout=30,
                check=False,
            )
        except FileNotFoundError as exc:
            raise OSError("Install GitHub CLI and authenticate for hosted operations") from exc
        except subprocess.TimeoutExpired:
            message = "GitHub request timed out"
        else:
            if result.returncode == 0:
                return json.loads(result.stdout or b"{}")
            detail = result.stderr.decode(errors="replace").lower()
            if "rate limit" in detail or "429" in detail:
                raise OSError("GitHub rate limit reached. Resume after reset")
            if any(s in detail for s in ("401", "403", "auth login", "bad credentials")):
                raise AccessDenied("GitHub authentication or token permissions required")
            if "404" in detail:
                raise OSError("GitHub resource missing or inaccessible")
            message = "GitHub connectivity or API failure"
        if data is not None or attempt == 2:
            raise OSError(message)
        time.sleep(2**attempt)
    raise OSError("GitHub request exhausted")


def pages(endpoint: str, key: str = "") -> list[Record]:
    """Bound traversal and fail explicitly on truncated inventories."""
    result = []
    separator = "&" if "?" in endpoint else "?"
    for index in range(1, 101):
        response = request(f"{endpoint}{separator}per_page=100&page={index}")
        batch = response[key] if key else response
        if not isinstance(batch, list):
            raise TypeError("Invalid provider response")
        result.extend(batch)
        if len(batch) < 100:
            return result
    raise ValueError("Partial inventory. Narrow the hosted query")


def dispatch_inputs(schema: Record, supplied: Record) -> Record:
    """Reject unknown fields, unchecked booleans and invalid choices."""
    if supplied.keys() - schema.keys():
        raise ValueError("Unknown workflow input")
    values = {}
    for key, rule in schema.items():
        value = supplied.get(key, rule.get("default"))
        if value is None:
            if str(rule.get("required")).lower() == "true":
                raise ValueError(f"Missing input {key}")
            continue
        kind = rule.get("type", "string")
        if kind == "boolean":
            if str(value).lower() not in {"true", "false"}:
                raise ValueError(f"Invalid boolean {key}")
            value = str(value).lower() == "true"
        elif kind == "number":
            value = json.loads(str(value))
            if type(value) not in (int, float):
                raise ValueError(f"Invalid numeric input {key}")
        elif not isinstance(value, str) or (kind == "choice" and value not in rule["options"]):
            raise ValueError(f"Invalid input {key}")
        if key in {"publish", "promote", "release", "push"} and value not in (False, "false", ""):
            raise ValueError("Use the gated release operation")
        values[key] = value
    return values


def _validate_push_destination(command: list[str], url: str) -> None:
    """Resolve the literal push argument locally, without creating a named remote."""
    # Some Git versions require a repository-local remote for remote get-url.
    # ls-remote --get-url expands insteadOf without connecting to the server.
    destination = url.encode("ascii")
    resolved = subprocess.run(
        [*command, "ls-remote", "--get-url", "--", url],
        capture_output=True,
        timeout=10,
        check=True,
    )
    if resolved.stdout != destination + b"\n":
        raise ValueError("Refusing rewritten push destination")

    # Fetch resolution ignores pushInsteadOf. Reject every matching prefix,
    # and any named remote shadowing the literal URL (including pushurl lists).
    rules = subprocess.run(
        [
            *command,
            "config",
            "--null",
            "--get-regexp",
            r"^(url\..*\.pushinsteadof|remote\.https://github\.com/.*\..*)$",
        ],
        capture_output=True,
        timeout=10,
        check=False,
    )
    if rules.returncode == 1 and not rules.stdout and not rules.stderr:
        return  # No matching configuration.
    if rules.returncode or not rules.stdout.endswith(b"\0"):
        raise ValueError("Cannot verify Git push destination")
    for entry in rules.stdout[:-1].split(b"\0"):
        key, _, value = entry.partition(b"\n")
        if key.startswith(b"remote." + destination + b".") or (
            key.startswith(b"url.") and destination.startswith(value)
        ):
            raise ValueError("Refusing rewritten push destination")


def workflow_requirements(document: Record) -> Record:
    """Discover static Actions dependencies without returning workflow text or values."""
    variables: set[str] = set()
    secrets: set[str] = set()
    external = set()
    writers = []
    opaque = False
    jobs = document.get("jobs", {})
    for job_name, job in jobs.items():
        permissions = job.get("permissions", document.get("permissions"))
        if permissions == "write-all" or (
            isinstance(permissions, dict) and permissions.get("contents") == "write"
        ):
            writers.append(job_name)
        if "environment" in job:
            opaque = True
    pending = [document]
    seen = set()
    while pending:
        value = pending.pop()
        if isinstance(value, (dict, list)):
            if id(value) in seen:
                continue
            seen.add(id(value))
            if isinstance(value, dict):
                if isinstance(value.get("if"), str):
                    pending.append("${{ " + value["if"] + " }}")
                uses = value.get("uses", "")
                if isinstance(uses, str) and uses and not uses.startswith("./"):
                    external.add(
                        uses.split("/")[0] if uses.startswith(("actions/", "github/")) else "other"
                    )
                    if "/.github/workflows/" in uses and uses.split("@")[0].endswith(
                        ("/publish-artifacts.yml", "/certify-artifacts.yml")
                    ):
                        variables.add("FORGE_CI_ACTOR")
                pending.extend(value.values())
            else:
                pending.extend(value)
        elif isinstance(value, str) and "${{" in value:
            for match in re.finditer(r"(?i)\b(vars|secrets)\s*(?:\.\s*|\[\s*)", value):
                tail = value[match.end() :]
                pattern = (
                    r"['\"]([a-zA-Z_][a-zA-Z_0-9]*)['\"]\s*\]"
                    if "[" in match[0]
                    else r"([a-zA-Z_][a-zA-Z_0-9]*)"
                )
                key = re.match(pattern, tail)
                if not key:
                    opaque = True
                    continue
                target = variables if match[1].lower() == "vars" else secrets
                target.add(key[1].upper())
    secrets.discard("GITHUB_TOKEN")
    return {
        "variables": sorted(variables),
        "secrets": sorted(secrets),
        "external": sorted(external),
        "writers": sorted(writers),
        "opaque": opaque,
    }


class GitHub:
    """Bind all operations to a validated repository."""

    def __init__(self, repository: str) -> None:
        if not valid_repository(repository) or repository.split("/")[1] in {".", ".."}:
            raise ValueError("Expected owner/repository")
        self.repository = repository
        self.base = f"repos/{repository}"

    def repositories(self, owner: str) -> list[Record]:
        return pages(f"orgs/{quote(owner, safe='')}/repos")

    def registry_content(self, revision: str, *, audit: bool = False) -> bytes:
        """Read only the two inventory files at the monitored workflow revision."""
        name = "audit-repositories.toml" if audit else "repositories.toml"
        data = request(f"{self.base}/contents/{name}?{urlencode({'ref': revision})}")
        return base64.b64decode(data["content"])

    def branches(self) -> list[Record]:
        """List remote heads without touching the checkout."""
        return pages(self.base + "/branches")

    def identity(self) -> Record:
        record = dict(request(self.base))
        if record["full_name"] != self.repository:
            raise ValueError("Hosted repository identity changed")
        return record

    def revision(self, branch: str) -> str:
        return str(request(f"{self.base}/commits/{quote(branch, safe='')}")["sha"])

    def branch_revision(self, branch: str) -> str:
        """Resolve only a branch head, even when an identically named tag exists."""
        ref = request(f"{self.base}/git/ref/heads/{quote(branch, safe='/')}")
        if ref["ref"] != "refs/heads/" + branch or ref["object"]["type"] != "commit":
            raise ValueError("Unexpected branch reference")
        return str(ref["object"]["sha"])

    def action_settings(self, kind: str, owner_type: str) -> dict[str, str]:
        """Reject partial listings. Read secret names only and prefer repository variables."""
        if kind not in {"variables", "secrets"} or owner_type not in {"User", "Organization"}:
            raise ValueError("Unknown Actions settings scope")
        settings: dict[str, str] = {}
        scopes = ["organization-", ""] if owner_type == "Organization" else [""]
        for prefix in scopes:
            names: set[str] = set()
            total = None
            for page in range(1, 101):
                query = f"{self.base}/actions/{prefix}{kind}?per_page=100&page={page}"
                data = request(query)
                count = data["total_count"]
                if type(count) is not int or count < 0 or total not in (None, count):
                    raise ValueError("Inconsistent Actions inventory")
                total = count
                if not isinstance(data[kind], list):
                    raise ValueError("Invalid Actions inventory")
                for entry in data[kind]:
                    key = entry["name"].upper()
                    if key in names or not re.fullmatch("[A-Z_][A-Z_0-9]*", key):
                        raise ValueError("Ambiguous Actions settings")
                    names.add(key)
                    settings[key] = entry["value"] if kind == "variables" else ""
                if len(names) == count:
                    break
                if len(data[kind]) < 100:
                    raise ValueError("Partial Actions inventory")
            else:
                raise ValueError("Excessive Actions inventory")
        return settings

    def workflows(self) -> list[Record]:
        return pages(self.base + "/actions/workflows", "workflows")

    def definition(self, path: str, revision: str) -> Record:
        if not re.fullmatch(r"\.github/workflows/[\w.-]+\.ya?ml", path):
            raise ValueError("Invalid workflow path")
        data = request(f"{self.base}/contents/{path}?{urlencode({'ref': revision})}")
        yaml = importlib.import_module("yaml")
        try:
            document = yaml.load(base64.b64decode(data["content"]), Loader=yaml.BaseLoader)
        except yaml.YAMLError as exc:
            raise ValueError("Cannot parse workflow definition") from exc
        if not isinstance(document, dict):
            raise TypeError("Expected a workflow definition")
        triggers = document.get("on", {})
        if isinstance(triggers, str):
            triggers = [triggers]
        jobs = document.get("jobs", {})
        if not isinstance(jobs, dict) or not isinstance(triggers, (dict, list)):
            raise ValueError("Invalid workflow jobs or triggers")  # noqa: TRY004 - invalid workflow
        trigger = triggers.get("workflow_dispatch") if isinstance(triggers, dict) else {}
        if trigger and not isinstance(trigger, dict):
            raise ValueError("Invalid workflow_dispatch declaration")
        inputs = (trigger or {}).get("inputs") or {}
        if not isinstance(inputs, dict) or not all(
            isinstance(rule, dict) for rule in inputs.values()
        ):
            raise ValueError("Invalid workflow_dispatch inputs")
        return {
            "jobs": list(jobs),
            "requirements": workflow_requirements(document),
            "run_name": document.get("run-name", ""),
            "dispatchable": "workflow_dispatch" in triggers,
            "inputs": inputs,
            "triggers": list(triggers),
            "definition_sha": data["sha"],
        }

    def runs(self, branch: str, revision: str, workflow: str) -> list[Record]:
        scope = f"/workflows/{quote(workflow, safe='')}" if workflow else ""
        query = urlencode({k: v for k, v in {"branch": branch, "head_sha": revision}.items() if v})
        url = f"{self.base}/actions{scope}/runs"
        separator = "&" if query else "?"
        endpoint = url + ("?" + query if query else "")
        response = request(f"{endpoint}{separator}per_page=20&page=1")
        rows = response["workflow_runs"]
        if not isinstance(rows, list):
            raise TypeError("Invalid workflow run response")
        return [row for row in rows if not revision or row["head_sha"] == revision][:20]

    def history(self, workflow: str, created: str) -> list[Record]:
        """Read bounded workflow history since the original release."""
        query = urlencode(
            {"branch": "main", "event": "workflow_dispatch", "created": ">=" + created}
        )
        endpoint = f"{self.base}/actions/workflows/{quote(workflow, safe='')}/runs?{query}"
        rows = pages(endpoint, "workflow_runs")
        if len(rows) >= 1000:
            raise ValueError("Workflow history may be truncated; reconcile manually")
        return rows

    def run(self, number: int) -> Record:
        return dict(request(f"{self.base}/actions/runs/{number}"))

    def jobs(self, number: int) -> list[Record]:
        return pages(f"{self.base}/actions/runs/{number}/jobs", "jobs")

    def logs(self, number: int, *, diagnostic: bool = False) -> str:
        result = subprocess.run(
            ["gh", "run", "view", str(number), "-R", self.repository, "--log"],
            capture_output=True,
            timeout=90,
            check=False,
        )
        if result.returncode:
            raise OSError("Logs unavailable. Check run completion and actions read permission")
        if diagnostic:
            # Select error context from the complete output rather than the last build lines.
            excerpts = failure_excerpt(result.stdout.decode(errors="replace"))
            return "\n".join(excerpts)
        return sanitize(result.stdout[-100000:].decode(errors="replace"))

    def artifacts(self, number: int) -> list[Record]:
        return pages(f"{self.base}/actions/runs/{number}/artifacts", "artifacts")

    def download(self, artifact: Record) -> bytes:
        """Accept only a nonexpired artifact with a matching provider digest."""
        if (
            artifact["expired"]
            or not artifact.get("digest")
            or artifact["size_in_bytes"] > 100_000_000
        ):
            raise ValueError("Missing, expired or oversized evidence")
        endpoint = f"{self.base}/actions/artifacts/{int(artifact['id'])}/zip"
        result = subprocess.run(
            ["gh", "api", "--hostname", "github.com", endpoint],
            capture_output=True,
            timeout=90,
            check=False,
        )
        if result.returncode:
            raise OSError("Artifact download failed")
        if "sha256:" + hashlib.sha256(result.stdout).hexdigest() != artifact["digest"]:
            raise ValueError("Artifact integrity mismatch")
        return result.stdout

    def releases(self) -> list[Record]:
        return pages(self.base + "/releases")

    def dispatch(self, workflow: str, branch: str, inputs: Record) -> int:
        response = request(
            f"{self.base}/actions/workflows/{quote(workflow, safe='')}/dispatches",
            {"ref": branch, "inputs": inputs, "return_run_details": True},
        )
        return int(response["workflow_run_id"])

    def control(self, number: int, action: str) -> None:
        suffix = {"cancel": "cancel", "rerun": "rerun-failed-jobs"}[action]
        request(f"{self.base}/actions/runs/{number}/{suffix}", {})

    def guarded_ref(self, branch: str, before: str, revision: str | None) -> None:
        """Compare and swap one exact ref. Updates must additionally prove ancestry."""
        from forge_release.contracts import branch as validate_branch

        validate_branch(branch)
        if not re.fullmatch("[a-f0-9]{40}", before) or self.branch_revision(branch) != before:
            raise ValueError("Remote branch moved")
        if revision is not None:
            if not re.fullmatch("[a-f0-9]{40}", revision):
                raise ValueError("Expected a full candidate revision")
            subprocess.run(
                ["git", "--no-replace-objects", "merge-base", "--is-ancestor", before, revision],
                check=True,
                timeout=30,
                capture_output=True,
            )
        ref = "refs/heads/" + branch
        url = f"https://github.com/{self.repository}.git"
        command = [
            "git",
            "-c",
            "credential.helper=",
            "-c",
            "credential.helper=!gh auth git-credential",
        ]
        _validate_push_destination(command, url)
        subprocess.run(
            [
                *command,
                "push",
                "--porcelain",
                "--no-follow-tags",
                "--recurse-submodules=no",
                f"--force-with-lease={ref}:{before}",
                url,
                f"{revision or ''}:{ref}",
            ],
            capture_output=True,
            check=True,
            timeout=120,
        )

    def integrate(self, branch: str, revision: str) -> None:
        result = request(
            f"{self.base}/git/refs/heads/{quote(branch, safe='')}",
            {"sha": revision, "force": False},
            method="PATCH",
        )
        if result["object"]["sha"] != revision:
            raise ValueError("Branch update not confirmed")

    def publish(self, workflow: str, payload: Record) -> Record:
        """Submit only the protected workflow payload produced by the release engine."""
        if workflow != "package-release.yml" or payload["ref"] != "main":
            raise ValueError("Unexpected publication workflow")
        return dict(request(f"{self.base}/actions/workflows/{workflow}/dispatches", payload))
