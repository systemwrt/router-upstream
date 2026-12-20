#!/usr/bin/env python3
"""Create draft PRs from a verified systemwrt-bot proposal manifest.

Runs only in the create-PR job with a short-lived GitHub App installation
token (GH_TOKEN). The manifest and candidate records are treated as data:
hashes, base commit, and allowed/protected paths are verified before any
API write. Commits use GraphQL createCommitOnBranch with expectedHeadOid.
"""
import base64
import fnmatch
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"


def api(method, path, token, payload=None):
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "User-Agent": "systemwrt-bot"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def verify_manifest(manifest):
    if manifest.get("schema") != "systemwrt-bot-proposal/v1":
        raise ValueError("unknown proposal schema")
    for prop in manifest["proposals"]:
        for entry in prop["files"]:
            path = entry["path"]
            if not any(fnmatch.fnmatch(path, p) for p in manifest["allowed_change_paths"]):
                raise ValueError(f"path outside allowed set: {path}")
            if any(fnmatch.fnmatch(path, p) for p in manifest["protected_paths"]):
                raise ValueError(f"protected path: {path}")
            digest = hashlib.sha256(entry["content"].encode()).hexdigest()
            if digest != entry["sha256"]:
                raise ValueError(f"hash mismatch: {path}")
            rec = json.loads(entry["content"])
            if rec.get("status") != "pending-verification":
                raise ValueError(f"candidate must be pending-verification: {path}")


def pr_body(prop):
    evidence = "\n".join(f"- {u}" for u in prop["evidence"])
    return f"""Automated proposal by systemwrt-bot. This is not an adoption decision.

- Component: {prop['component']}
- Current locked record: {prop['current_name']} ({prop['current_version']})
- Candidate version: {prop['candidate_version']}

Evidence:
{evidence}

## Verification still required

- [ ] Acquire the exact archive from the canonical URL
- [ ] Verify SHA-256 against the archive and record it
- [ ] Verify the upstream signature and record the signer
- [ ] Run `sync/upstream-sync` with the local archive
- [ ] Promote the record to `locked` in a separate human-reviewed change
"""


def create_proposal_pr(repo, token, manifest, prop):
    branch = prop["branch"]
    status, _ = api("GET", f"/repos/{repo}/git/ref/heads/{branch}", token)
    if status == 200:
        print(f"{branch}: already exists, no-op")
        return None
    status, ref = api("POST", f"/repos/{repo}/git/refs", token,
                      {"ref": f"refs/heads/{branch}",
                       "sha": manifest["base_commit"]})
    if status not in (200, 201):
        raise RuntimeError(f"create ref failed: {status} {ref}")
    additions = [{"path": e["path"],
                  "contents": base64.b64encode(e["content"].encode()).decode()}
                 for e in prop["files"]]
    mutation = """
    mutation($input: CreateCommitOnBranchInput!) {
      createCommitOnBranch(input: $input) { commit { oid } }
    }"""
    variables = {"input": {
        "branch": {"repositoryNameWithOwner": repo, "branchName": branch},
        "message": {
            "headline": f"chore(upstream): propose {prop['component']} "
                        f"{prop['candidate_version']}",
            "body": "Candidate detected by systemwrt-bot. Local archive "
                    "verification is still required before merge.\n\n"
                    "Automation-Actor: systemwrt-bot[bot]"},
        "fileChanges": {"additions": additions},
        "expectedHeadOid": manifest["base_commit"],
    }}
    status, result = api("POST", "/graphql", token,
                         {"query": mutation, "variables": variables})
    if status != 200 or result.get("errors"):
        raise RuntimeError(f"createCommitOnBranch failed: {status} {result}")
    status, pr = api("POST", f"/repos/{repo}/pulls", token, {
        "title": prop["title"], "head": branch, "base": "main",
        "body": pr_body(prop), "draft": True})
    if status not in (200, 201):
        raise RuntimeError(f"create PR failed: {status} {pr}")
    print(f"{branch}: draft PR {pr['html_url']}")
    return pr["html_url"]


def main():
    token = os.environ["GH_TOKEN"]
    repo = os.environ.get("GITHUB_REPOSITORY", "systemwrt/router-upstream")
    with open(sys.argv[1]) as f:
        manifest = json.load(f)
    verify_manifest(manifest)
    if manifest["repository"] != repo:
        raise ValueError("manifest repository mismatch")
    status, ref = api("GET", f"/repos/{repo}/git/ref/heads/main", token)
    if status != 200 or ref["object"]["sha"] != manifest["base_commit"]:
        raise ValueError("base commit no longer matches main; re-run detection")
    if not manifest["proposals"]:
        print("no proposals")
        return 0
    for prop in manifest["proposals"]:
        create_proposal_pr(repo, token, manifest, prop)
    return 0


if __name__ == "__main__":
    sys.exit(main())
