"""Dispatch quality checks for signed pushes to authorized repository branches."""

import hashlib
import hmac
import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from forge_audit.app_credentials import AppCredentials, api
from forge_audit.authorization import AuditGrant
from forge_audit.github_transport import GitHubAuditTransport
from forge_audit.service import submit_audit
from forge_audit.webhook import pull_request
from forge_ci.push_reservations import matching_run, release_rejected, reserve
from forge_ci.registry import valid_repository
from forge_ci.trigger_policy import permits_push
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState

central_repository = os.environ["FORGE_CI_TARGET_REPOSITORY"]
sender = os.environ["FORGE_CI_ACTOR"]
registry = Path(os.environ["FORGE_CI_REGISTRY"])
if not valid_repository(central_repository) or not re.fullmatch(
    r"[A-Za-z0-9-]+(?:\[bot\])?", sender
):
    raise RuntimeError("Invalid dispatch configuration")
owner = central_repository.split("/", 1)[0]

credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
secret = (credentials / "webhook-secret").read_bytes().strip()
token = (credentials / "dispatch-token").read_text().strip()
db = sqlite3.connect("/var/lib/forge-ci-webhook/deliveries.sqlite3")
db.execute("CREATE TABLE IF NOT EXISTS deliveries (id TEXT PRIMARY KEY, stamp INTEGER)")
db.execute(
    "CREATE TABLE IF NOT EXISTS push_revisions ("
    "repository TEXT, branch TEXT, sha TEXT, stamp INTEGER, "
    "PRIMARY KEY (repository, branch, sha))"
)
db.commit()


def dispatch_audit(body, signature):
    """Dispatch opt-in audits without altering existing push validation."""
    if os.environ.get("FORGE_AUDIT_ENABLED") != "1":
        return 204
    config = json.loads((credentials / "audit-dispatch").read_text())
    request = pull_request(
        body,
        signature,
        secret,
        "pull_request",
        human_sender_ids=frozenset(config["human_sender_ids"]),
    )
    if request is None:
        return 204
    scopes = (
        config["grants"]
        .get(str(request.installation_id), {})
        .get(str(request.repository_id))
    )
    if scopes is None:
        return 204
    grant = AuditGrant(
        request.installation_id, request.repository_id, frozenset(scopes)
    )
    app = AppCredentials(config["client_id"], credentials / "audit-app-key")

    def call_api(path, unused_token, payload):
        """Mint and revoke a central credential for each API operation."""
        credential = app.mint_dispatch(
            config["central_installation_id"], config["central_repository_id"]
        )
        try:
            repository = api(
                f"/repositories/{config['central_repository_id']}", credential, "GET"
            )
            if repository["full_name"].casefold() != central_repository.casefold():
                raise ValueError("Central repository identity mismatch")
            return api(
                path, credential, "POST" if payload is not None else "GET", payload
            )
        finally:
            app.revoke(credential)

    transport = GitHubAuditTransport(central_repository, "main", lambda: "", call_api)
    result = submit_audit(
        SQLiteExecutionStore(db),
        request,
        grant,
        Path(os.environ["FORGE_AUDIT_PROFILES"]),
        transport.dispatch,
        transport.find_runs,
    )
    return 204 if result.state == SubmissionState.CONFIRMED else 503


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.path != "/webhook":
            return self.reply(404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2_000_000:
                return self.reply(413)
            body = self.rfile.read(size)
            expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(
                expected, self.headers.get("X-Hub-Signature-256", "")
            ):
                return self.reply(401)
            event = self.headers.get("X-GitHub-Event")
            if event == "ping":
                return self.reply(204)
            if event == "pull_request":
                return self.reply(dispatch_audit(body, expected))
            if event != "push":
                return self.reply(204)
            data = json.loads(body)
            repository = data["repository"]["full_name"]
            ref = data["ref"]
            if (
                not isinstance(repository, str)
                or not valid_repository(repository)
                or repository.split("/", 1)[0].lower() != owner.lower()
                or not ref.startswith("refs/heads/")
                or data.get("deleted")
                or data.get("sender", {}).get("login") != sender
            ):
                return self.reply(204)
            repository_name = repository.split("/", 1)[1]
            branch = ref.removeprefix("refs/heads/")

            if not permits_push(
                registry, repository_name, branch, data["repository"]["default_branch"]
            ):
                return self.reply(204)
            sha = data["after"]
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                return self.reply(400)
            head = data.get("head_commit") or {}
            if (
                head.get("message") == "style: apply safe Ruff corrections"
                and head.get("author", {}).get("email")
                == "forge-ci@users.noreply.github.com"
            ):
                return self.reply(204)
            delivery = self.headers.get("X-GitHub-Delivery", "")
            if not re.fullmatch(r"[0-9a-fA-F-]{36}", delivery):
                return self.reply(400)
            if db.execute(
                "SELECT 1 FROM deliveries WHERE id=?", (delivery,)
            ).fetchone():
                return self.reply(204)
            correlation = hashlib.sha256(
                f"{repository}/{branch}/{sha}".encode()
            ).hexdigest()
            if not reserve(db, repository, branch, sha):
                title = (
                    f"Forge CI / {repository_name} / {branch} / {sha} / {correlation}"
                )
                lookup = urllib.request.Request(
                    f"https://api.github.com/repos/{central_repository}/actions/workflows/ruff-quality.yml/runs?event=workflow_dispatch&branch=main&per_page=100",
                    headers={
                        "Authorization": "Bearer " + token,
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "forge-ci-webhook",
                    },
                )
                with urllib.request.urlopen(lookup, timeout=5) as response:
                    runs = json.load(response)["workflow_runs"]
                return self.reply(204 if matching_run(runs, title) else 503)
            request = urllib.request.Request(
                f"https://api.github.com/repos/{central_repository}/actions/workflows/ruff-quality.yml/dispatches",
                data=json.dumps(
                    {
                        "ref": "main",
                        "inputs": {
                            "repository": repository_name,
                            "branch": branch,
                            "apply": "false",
                            "full_gate": "true",
                            "report_status": "true",
                            "expected_sha": sha,
                            "request_id": correlation,
                        },
                    }
                ).encode(),
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/vnd.github+json",
                    "Content-Type": "application/json",
                    "User-Agent": "forge-ci-webhook",
                },
                method="POST",
            )
            # Preserve reservations on ambiguous transport failures to avoid duplicates.
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    if response.status not in (200, 204):
                        return self.reply(502)
            except urllib.error.HTTPError as exc:
                release_rejected(db, repository, branch, sha, exc.code)
                return self.reply(502)
            with db:
                db.execute("DELETE FROM deliveries WHERE stamp < unixepoch()-604800")
                db.execute(
                    "INSERT INTO deliveries VALUES (?, unixepoch())", (delivery,)
                )
            return self.reply(204)
        except (ValueError, KeyError, TypeError):
            return self.reply(400)
        except (OSError, sqlite3.Error):
            return self.reply(502)


if __name__ == "__main__":
    if not secret or not token:
        raise RuntimeError("Missing credentials")
    HTTPServer(("127.0.0.1", 8785), Handler).serve_forever()
