import base64
import json
import os
import subprocess
import time
from pathlib import Path

import requests


def git_manager_auth(host="git-manager.devin.ai"):
    proc = subprocess.run(["git", "credential", "fill"], input=f"protocol=https\nhost={host}\n\n", text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    fields = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
    if not fields.get("username") or not fields.get("password"):
        raise RuntimeError("no git-manager GitHub credential is available")
    return fields["username"], fields["password"]


def api_headers():
    return {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "slipstream-checkpoint-uploader"}


def github_api(method, url, auth, expected=(200, 201), **kwargs):
    response = requests.request(method, url, auth=auth, headers=api_headers(), timeout=(30, 120), **kwargs)
    if response.status_code not in expected:
        raise RuntimeError(f"GitHub API {method} {url} failed: {response.status_code} {response.text[:500]}")
    return response.json() if response.text else {}


def upload_checkpoint_release(repo, archive, tag, name=None, body="", commitish="main", overwrite=False):
    archive = Path(archive)
    if not archive.exists():
        raise FileNotFoundError(archive)
    auth = git_manager_auth()
    base = f"https://api.github.com/repos/{repo}"
    headers = api_headers()
    existing = requests.get(base + f"/releases/tags/{tag}", auth=auth, headers=headers, timeout=(30, 60))
    if existing.status_code == 200:
        release = existing.json()
    elif existing.status_code == 404:
        release = github_api("POST", base + "/releases", auth, json={"tag_name": tag, "target_commitish": commitish, "name": name or tag, "body": body, "draft": False, "prerelease": True})
    else:
        raise RuntimeError(f"release lookup failed: {existing.status_code} {existing.text[:500]}")
    upload_url = release["upload_url"].split("{", 1)[0]
    asset_name = archive.name
    assets = github_api("GET", base + f"/releases/{release['id']}/assets?per_page=100", auth)
    for asset in assets:
        if asset.get("name") == asset_name:
            if not overwrite:
                return {"release": release, "asset": asset, "skipped_existing": True}
            github_api("DELETE", base + f"/assets/{asset['id']}", auth, expected=(204,))
    size = archive.stat().st_size
    started = time.time()
    with archive.open("rb") as fh:
        response = requests.post(upload_url, params={"name": asset_name}, auth=auth, headers={**headers, "Content-Type": "application/octet-stream"}, data=fh, timeout=(30, 900))
    if response.status_code not in (200, 201):
        raise RuntimeError(f"asset upload failed: {response.status_code} {response.text[:500]}")
    asset = response.json()
    sha = None
    sidecar = archive.with_suffix(archive.suffix + ".sha256") if archive.suffix else Path(str(archive) + ".sha256")
    return {
        "release": release,
        "asset": asset,
        "bytes_sent": size,
        "elapsed_seconds": round(time.time() - started, 1),
        "sha256_sidecar_expected": str(sidecar),
    }
