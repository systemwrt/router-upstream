#!/usr/bin/env python3
"""Read-only upstream update detector for systemwrt-bot Phase 1.

Fetches canonical upstream metadata for the components in components.json,
compares it with the locked source-lock records in sources/, and writes a
hash-bound proposal (manifest + candidate pending-verification records) for
the create-PR job. It never executes upstream data and holds no credential.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import urllib.request

MAX_RESPONSE = 5 * 1024 * 1024
TIMEOUT = 30
ALLOWED_PATHS = ["sources/*.json"]
PROTECTED_PATHS = [".github/**", "policies/**", "schemas/**", "sync/**",
                   "cross/**", "targets/**", "bot/**", "Makefile"]


def version_key(version):
    return tuple(int(p) for p in re.findall(r"\d+", version))


def current_record(sources_dir, comp):
    """Return (name, version) of the newest locked record for a component."""
    best = None
    for fn in sorted(os.listdir(sources_dir)):
        if not fn.endswith(".json"):
            continue
        if not fn.startswith(comp["record_prefix"]):
            continue
        suffix = comp.get("record_suffix", ".json")
        if not fn.endswith(suffix if suffix.endswith(".json") else suffix + ".json"):
            continue
        with open(os.path.join(sources_dir, fn)) as f:
            rec = json.load(f)
        if rec.get("status") != "locked":
            continue
        m = re.search(r"(\d+(?:\.\d+)+|\d+)", rec["name"][len(comp["record_prefix"]):])
        if not m:
            continue
        version = m.group(1)
        if best is None or version_key(version) > version_key(best[1]):
            best = (rec["name"], version)
    return best


class _RedirectGuard(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts):
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = urllib.request.urlparse(newurl).hostname
        if urllib.request.urlparse(newurl).scheme != "https" or host not in self.allowed_hosts:
            raise ValueError(f"redirect to disallowed URL: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, allowed_hosts):
    if urllib.request.urlparse(url).scheme != "https":
        raise ValueError(f"non-HTTPS URL: {url}")
    if urllib.request.urlparse(url).hostname not in allowed_hosts:
        raise ValueError(f"host not allowlisted: {url}")
    opener = urllib.request.build_opener(_RedirectGuard(allowed_hosts))
    req = urllib.request.Request(url, headers={"User-Agent": "systemwrt-bot-detector"})
    with opener.open(req, timeout=TIMEOUT) as resp:
        data = resp.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError(f"response too large: {url}")
    return data.decode("utf-8", "replace")


def latest_version(comp, text):
    disc = comp["discovery"]
    if disc["type"] == "github-latest-release":
        tag = json.loads(text).get("tag_name", "")
        m = re.match(disc["pattern"], tag)
        return m.group(1) if m else None
    versions = re.findall(disc["pattern"], text)
    if not versions:
        return None
    return max(versions, key=version_key)


def candidate_record(comp, version, now):
    name = comp["name_template"].format(version=version)
    evidence = [
        comp["discovery"]["url"],
        "Detected by systemwrt-bot from canonical upstream metadata; "
        "archive not yet retrieved, SHA-256 not yet measured, "
        "signature not yet verified.",
    ]
    if comp.get("note"):
        evidence.append(comp["note"])
    return {
        "name": name,
        "status": "pending-verification",
        "upstream": comp["upstream"],
        "source_type": comp["source_type"],
        "revision": "unset" if comp["source_type"] == "git" else version,
        "archive": comp["archive_template"].format(version=version),
        "sha256": "unset",
        "license": comp["license"],
        "retrieved_at": now,
        "provenance": {
            "archive_url": comp["archive_url_template"].format(version=version),
            "retrieved_by": "systemwrt-bot[bot]",
            "retrieval_method": "automation",
            "evidence": evidence,
            "signature": {"status": "not-verified",
                          "type": "not yet verified"},
        },
    }


def build_proposal(root, only, base_commit, fetch_fn=fetch):
    with open(os.path.join(root, "bot", "components.json")) as f:
        components = json.load(f)["components"]
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    proposals = []
    for comp in components:
        if only != "all" and comp["component"] != only:
            continue
        current = current_record(os.path.join(root, "sources"), comp)
        if current is None:
            print(f"{comp['component']}: no locked record, skipping", file=sys.stderr)
            continue
        text = fetch_fn(comp["discovery"]["url"], comp["discovery"]["allowed_hosts"])
        latest = latest_version(comp, text)
        if latest is None:
            print(f"{comp['component']}: no version found", file=sys.stderr)
            continue
        print(f"{comp['component']}: locked={current[1]} latest={latest}")
        if version_key(latest) <= version_key(current[1]):
            continue
        rec = candidate_record(comp, latest, now)
        content = json.dumps(rec, indent=2) + "\n"
        path = f"sources/{rec['name']}.json"
        proposals.append({
            "component": comp["component"],
            "current_name": current[0],
            "current_version": current[1],
            "candidate_version": latest,
            "branch": f"bot/upstream/{comp['component']}/{latest}",
            "title": f"[needs-local-verification] chore(upstream): propose "
                     f"{comp['component']} {latest}",
            "files": [{"path": path, "content": content,
                       "sha256": hashlib.sha256(content.encode()).hexdigest()}],
            "evidence": [comp["discovery"]["url"],
                         comp["archive_url_template"].format(version=latest)],
        })
    return {
        "schema": "systemwrt-bot-proposal/v1",
        "repository": "systemwrt/router-upstream",
        "base_commit": base_commit,
        "allowed_change_paths": ALLOWED_PATHS,
        "protected_paths": PROTECTED_PATHS,
        "created_at": now,
        "proposals": proposals,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--component", default="all")
    ap.add_argument("--base-commit", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--root", default=".")
    args = ap.parse_args()
    manifest = build_proposal(args.root, args.component, args.base_commit)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "proposal.json"), "w") as f:
        json.dump(manifest, f, indent=2)
        f.write("\n")
    print(f"proposals: {len(manifest['proposals'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
