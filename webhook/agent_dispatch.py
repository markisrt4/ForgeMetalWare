"""Serve authenticated, read-only central validation requests."""

import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from forge_ci.registry import permits, valid_repository
from forge_core.legacy_ci_store import LegacyCIStore

TARGET = os.environ.get("FORGE_CI_TARGET_REPOSITORY", "")
API = "https://api.github.com"
WORKFLOW = f"/repos/{TARGET}/actions/workflows/ruff-quality.yml"
DISPATCH = f"{WORKFLOW}/dispatches"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep credentials on GitHub's API origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def github(path, token, payload=None):
    """Send a bounded request to GitHub."""
    request = urllib.request.Request(
        API + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "forge-ci-agent-dispatch",
        },
    )
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=10) as reply:
        return json.load(reply)


def b64(data):
    """Encode a JWT segment."""
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def installation_token(credentials, app):
    """Mint a token scoped to the central repository and Actions."""
    now = int(time.time())
    claims = {"iat": now - 30, "exp": now + 300, "iss": app["client_id"]}
    message = (
        b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(json.dumps(claims).encode())
    )
    signature = subprocess.check_output(
        ["openssl", "dgst", "-sha256", "-sign", credentials / "agent-app-key"],
        input=message,
        timeout=5,
    )
    installation = int(app["installation_id"])
    return github(
        f"/app/installations/{installation}/access_tokens",
        (message + b"." + b64(signature)).decode(),
        {"repositories": [TARGET.split("/")[1]], "permissions": {"actions": "write"}},
    )["token"]


def dispatch(db, mint_token, repository, branch, sha):
    """Reserve a revision before submission and persist its exact receipt."""
    request_id = str(uuid.uuid4())
    store = LegacyCIStore(db)

    # Fast path for receipts also avoids minting another installation token.
    def existing(*, recover=False):
        row = store.lookup(repository, sha)
        if row is None:
            return None
        original_branch, correlation, run_id = row.branch, row.correlation, row.run_id
        if run_id is None and recover:
            run_id = recover_run(
                db, mint_token, repository, original_branch, sha, correlation
            )
        if run_id is None:
            return 503, {
                "error": "Dispatch outcome pending or unknown",
                "request_id": correlation,
            }
        return 200, receipt(repository, original_branch, sha, run_id, True)

    previous = existing(recover=True)
    if previous is not None:
        return previous
    token = mint_token()
    if not store.reserve(repository, sha, branch, request_id):
        return existing()
    try:
        details = github(
            DISPATCH,
            token,
            {
                "ref": "main",
                "return_run_details": True,
                "inputs": {
                    "repository": repository.split("/")[1],
                    "branch": branch,
                    "expected_sha": sha,
                    "request_id": request_id,
                    "agent_dispatch": "true",
                    "apply": "false",
                    "full_gate": "true",
                    "report_status": "false",
                },
            },
        )
        run_id = details["workflow_run_id"]
        if type(run_id) is not int or run_id < 1:
            raise ValueError("Invalid run ID")
    except urllib.error.HTTPError as exc:
        if exc.code in {400, 401, 403, 404, 422, 429}:
            store.reject(request_id)
            return 502, {"error": "GitHub rejected the dispatch"}
        return existing()
    except (OSError, ValueError, KeyError, TypeError):
        return existing()
    try:
        store.record_run(request_id, run_id)
    except sqlite3.Error:
        return 503, {
            "error": "Dispatch receipt could not be saved",
            "request_id": request_id,
        }
    return 202, receipt(repository, branch, sha, run_id, False)


def recover_run(db, mint_token, repository, branch, sha, request_id):
    """Reconcile an ambiguous reservation using only its exact correlation title."""
    title = f"Forge CI / {repository.split('/')[1]} / {branch} / {sha} / {request_id}"
    try:
        result = github(
            f"{WORKFLOW}/runs?event=workflow_dispatch&branch=main&per_page=100",
            mint_token(),
        )
        matches = [
            run["id"]
            for run in result["workflow_runs"]
            if run["display_title"] == title
        ]
    except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
        return None
    if len(matches) != 1 or type(matches[0]) is not int or matches[0] < 1:
        return None
    LegacyCIStore(db).record_run(request_id, matches[0])
    return matches[0]


def receipt(repository, branch, sha, run_id, duplicate):
    """Describe the accepted workflow without waiting for validation."""
    return {
        "run_id": run_id,
        "url": f"https://github.com/{TARGET}/actions/runs/{run_id}",
        "repository": repository,
        "branch": branch,
        "sha": sha,
        "duplicate": duplicate,
    }


class Handler(BaseHTTPRequestHandler):
    """Expose the agent route on a dedicated loopback listener."""

    def setup(self):
        """Bound socket reads."""
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, payload):
        """Send a JSON response."""
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        """Authenticate, validate and submit one request."""
        if self.path != "/v1/validation-runs":
            return self.reply(404, {"error": "Unknown route"})
        match = re.fullmatch(
            r"Bearer ([A-Za-z0-9_-]{43,128})", self.headers.get("Authorization", "")
        )
        if not match:
            return self.reply(401, {"error": "Invalid agent credential"})
        digest = hashlib.sha256(match[1].encode()).hexdigest()
        grants = self.server.grants.get(digest)
        if grants is None:
            return self.reply(401, {"error": "Invalid agent credential"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                return self.reply(413, {"error": "Invalid request size"})
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict) or set(data) != {
                "repository",
                "branch",
                "sha",
            }:
                raise ValueError
            repository, branch, sha = (
                data[key] for key in ("repository", "branch", "sha")
            )
            if not all(isinstance(value, str) for value in (repository, branch, sha)):
                raise ValueError
            if not valid_repository(repository) or (
                repository.split("/")[0].lower() != TARGET.split("/")[0].lower()
            ):
                raise ValueError
            if not re.fullmatch(r"[0-9a-f]{40}", sha) or sha == "0" * 40:
                raise ValueError
            if not re.fullmatch(r"[A-Za-z0-9._/-]{1,255}", branch):
                raise ValueError
            if subprocess.run(
                ["git", "check-ref-format", f"refs/heads/{branch}"],
                check=False,
                timeout=5,
            ).returncode:
                raise ValueError
        except (OSError, subprocess.SubprocessError):
            return self.reply(502, {"error": "Dispatch service unavailable"})
        except ValueError:
            return self.reply(
                400, {"error": "Expected repository, branch and full commit SHA"}
            )
        try:
            if repository not in grants or not permits(
                self.server.registry, repository.split("/")[1], branch, agent=True
            ):
                return self.reply(
                    403, {"error": "Repository or branch is not authorized"}
                )
            status, payload = dispatch(
                self.server.db, self.server.mint_token, repository, branch, sha
            )
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            TypeError,
            KeyError,
            subprocess.SubprocessError,
        ):
            return self.reply(502, {"error": "Dispatch service unavailable"})
        return self.reply(status, payload)


def main():
    """Load systemd credentials and local dispatch state."""
    if not valid_repository(TARGET):
        raise ValueError(
            "FORGE_CI_TARGET_REPOSITORY must identify the central repository"
        )
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    app = json.loads((credentials / "agent-app").read_text())
    grants = json.loads((credentials / "agent-grants").read_text())
    if not isinstance(grants, dict) or any(
        not re.fullmatch(r"[0-9a-f]{64}", key)
        or not isinstance(repos, list)
        or not all(isinstance(repo, str) for repo in repos)
        for key, repos in grants.items()
    ):
        raise ValueError("Invalid agent grants")
    state = Path(os.environ["STATE_DIRECTORY"])
    with sqlite3.connect(state / "runs.sqlite3") as db:
        LegacyCIStore(db)
        with HTTPServer(("127.0.0.1", 8786), Handler) as server:
            server.db = db
            server.registry = Path(os.environ["FORGE_AGENT_REGISTRY"])
            server.grants = grants
            server.mint_token = lambda: installation_token(credentials, app)
            server.serve_forever()


if __name__ == "__main__":
    main()
