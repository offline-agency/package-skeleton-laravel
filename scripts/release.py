"""Publish a stable GitHub release for the caller's tested default-branch commit."""

import json
import os
import re
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


STABLE_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
HEADER = re.compile(r"^([a-z]+)(?:\([^)]+\))?(!)?:")
BREAKING = re.compile(r"^BREAKING[ -]CHANGE:[ \t]*\S", re.MULTILINE)
MARKER = "Release-Workflow: Offline Agency Conventional Commits"


def git(*args):
    return subprocess.check_output(["git", *args]).decode("utf-8", errors="replace")


def ancestor(commit, descendant):
    command = ["git", "merge-base", "--is-ancestor", commit, descendant]
    status = subprocess.run(command).returncode
    if status not in (0, 1):
        raise subprocess.CalledProcessError(status, command)
    return status == 0


def stable_tags(*filters):
    tags = git("tag", *filters).splitlines()
    versions = (t for t in tags if STABLE_TAG.fullmatch(t))
    return sorted(versions, key=version, reverse=True)


def version(tag):
    return tuple(map(int, tag[1:].split(".")))


def next_tag(previous, sha):
    revisions = f"{previous}..{sha}" if previous else sha
    # NUL-delimited subject/body pairs also handle multiline and merged commits.
    parts = git("log", "-z", "--format=%s%x00%b", revisions).split("\0")
    bump = 0
    for subject, body in zip(parts[::2], parts[1::2]):
        header = HEADER.match(subject)
        if BREAKING.search(body) or (header and header[2]):
            bump = 3
            break
        if header and header[1] == "feat":
            bump = 2
        elif header and header[1] in {"fix", "perf", "refactor", "revert"}:
            bump = max(bump, 1)

    major, minor, patch = version(previous) if previous else (0, 0, 0)
    if bump == 3 and major:
        return f"v{major + 1}.0.0"
    if bump >= 2:
        return f"v{major}.{minor + 1}.0"
    if bump == 1:
        return f"v{major}.{minor}.{patch + 1}"
    return None


class Releases:
    def __init__(self, base_url, token):
        self.base_url = base_url
        self.token = token

    def request(self, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(self.base_url + path, data=data, headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "offline-agency-release-workflow",
        })
        with urlopen(request, timeout=30) as response:
            return json.load(response)

    def published(self, tag):
        try:
            release = self.request(f"/releases/tags/{tag}")
        except HTTPError as error:
            if error.code == 404:
                return False
            raise
        if release.get("draft") or release.get("prerelease"):
            raise ValueError(f"{tag} has a draft or prerelease. Check it in GitHub Releases.")
        return True

    def ensure(self, tag, sha, latest):
        if self.published(tag):
            return f"{tag} is already published."
        try:
            self.request("/releases", {
                "tag_name": tag,
                "name": tag,
                "target_commitish": sha,
                "generate_release_notes": True,
                "make_latest": "true" if latest else "false",
            })
        except HTTPError as error:
            if error.code != 422 or not self.published(tag):
                raise
        return f"Published {tag}."


def run(sha, branch, releases):
    if git("rev-parse", "HEAD").strip() != sha:
        raise ValueError("The checkout does not match the tested commit.")
    branch_ref = f"refs/remotes/origin/{branch}"
    if not ancestor(sha, branch_ref):
        return "Skipped a commit that is no longer on the default branch."

    history = stable_tags("--merged", branch_ref)
    latest = history[0] if history else None
    existing = stable_tags("--points-at", sha)
    if existing:
        for tag in existing:
            annotation = git(
                "for-each-ref", "--format=%(objecttype)%0a%(contents)", f"refs/tags/{tag}"
            ).splitlines()
            if annotation[0] == "tag" and MARKER in annotation[1:]:
                return releases.ensure(tag, sha, latest=(tag == latest))
        return "The commit already has a manually managed version tag."

    if latest and not ancestor(f"refs/tags/{latest}", sha):
        return f"Skipped a run superseded by {latest}."
    tag = next_tag(latest, sha)
    if not tag:
        return "No releasable commits."
    if git("tag", "--list", tag).strip():
        raise ValueError(f"{tag} already exists outside this release history.")

    # Creating the ref without force reserves the version. A retry can recognize
    # our annotation and finish the release even if the API call was interrupted.
    git("-c", "user.name=github-actions[bot]", "-c",
        "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "tag", "-a", tag, sha, "-m", f"Release {tag}", "-m", MARKER)
    git("push", "origin", f"refs/tags/{tag}")
    return releases.ensure(tag, sha, latest=True)


if __name__ == "__main__":
    api = f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}"
    try:
        print(run(os.environ["GITHUB_SHA"], os.environ["RELEASE_BRANCH"],
                  Releases(api, os.environ["GH_TOKEN"])))
    except (ValueError, subprocess.CalledProcessError, URLError) as error:
        sys.exit(f"Release failed: {error}")
