#!/usr/bin/env python3
"""The release desk: make, try and publish the devices' updates from a page in your browser.

    python3 device/release-desk/desk.py        (or double-click start-mac.command, start.bat or start.sh here)

docs/32-updates.md, "The release desk". It runs on your own computer, where your signing key is, and does from
buttons what release.py and GitHub's command-line tool (gh) do in Terminal (which stays the way to do it by hand):

- what each kind of device is offered now, and drafts waiting (publish one to the devices, or delete it);
- make an update: start GitHub's build for the Raspberry Pi devices, the TV boxes, or both;
- follow the builds, then publish what one made: to the devices, or as a draft to try on your own device first;
- whole-system updates: start a card-image build that also makes one, then publish it the same way;
- by hand: check, sign and publish an update file you already have.

It answers your own browser only: it listens on 127.0.0.1, takes only requests addressed to that address (not to
a name a web page could point at it), and every request must carry the key in the address it opened. Python's own
library only, so nothing needs installing beyond Python 3 and gh.
"""
import argparse
import concurrent.futures
import datetime
import hmac
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
DEVICE = os.path.dirname(HERE)
if DEVICE not in sys.path:
    sys.path.insert(0, DEVICE)
import ed25519  # noqa: E402
import release  # noqa: E402

REPO = release.REPO
STATIC = os.path.join(HERE, "static")
PAGES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/style.css": ("style.css", "text/css")}
LABELS = {"pi": "Raspberry Pi devices", "tvbox": "TV boxes"}
# The GitHub workflows the desk starts: ordinary updates, and card images that also make a whole-system update.
WORKFLOWS = {("update", "pi"): "make-update.yml", ("update", "tvbox"): "make-tvbox-update.yml",
             ("system", "pi"): "make-image.yml", ("system", "tvbox"): "make-tvbox-image.yml"}
IMAGE_TAGS = {"pi": "device-image-", "tvbox": "tvbox-image-"}
UNSIGNED = re.compile(r"^companion(-tvbox)?-(\d+(?:\.\d+)*)(-system)?-unsigned$")
VERSION = re.compile(r"^\d+(\.\d+){0,5}$")
PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]{0,99}$")
UPLOAD_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}\.update$")
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")         # a git branch's name, as GitHub allows it
MAIN = "main"                           # the branch updates for the devices are built from
MAX_UPLOAD = release.MAX_SYSTEM_UPDATE + 64 * 1024 * 1024
MAX_BODY = 64 * 1024
CACHE_SECONDS = 20
WHEN_BUILT = ("draft", "release")       # what the desk does by itself once a build is done
PLAN_DAYS = 2                           # a plan whose build never shows up is forgotten after this
COPY_SECONDS = 300
# What a copy of the project needs to run the desk itself; pulling changes to these means starting it again.
DESK_FILES = ("device/release-desk/", "device/release.py", "device/ed25519.py")


class DeskError(Exception):
    """Something the page shows as it is, with the HTTP status to answer with."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def version_key(version):
    try:
        return tuple(int(part) for part in str(version).split("."))
    except ValueError:
        return ()


def newer(version, than):
    return version_key(version) > version_key(than)


def suggest_version(taken, today=None):
    """Today's date as a version (2026.12.5), or the next one after the highest taken that day (2026.12.5.2)."""
    today = today or datetime.date.today()
    base = "%d.%d.%d" % (today.year, today.month, today.day)
    highest = max((v for v in taken if version_key(v)), key=version_key, default=None)
    if not highest or newer(base, highest):
        return base
    parts = highest.split(".")
    if len(parts) >= 4:
        return ".".join(parts[:3] + [str(int(parts[3]) + 1)])
    return highest + ".2"


def run(args, timeout=60):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(args, 1, "", str(error))


def _not_found(error):
    text = str(error)
    return "404" in text or "Not Found" in text


class Job:
    """One publishing, followed by the page: its steps, what the release tool said, and how it ended."""

    def __init__(self, title, steps, auto=False):
        self.id = secrets.token_hex(6)
        self.title = title
        self.auto = auto                # started by the desk itself, once a planned build was done
        self.ended = None
        self.steps = [{"name": name, "state": "waiting"} for name in steps]
        self.lines = []
        self.state = "running"
        self.error = None
        self.result = None
        self.started = time.time()
        self.lock = threading.Lock()

    def begin(self, index):
        with self.lock:
            for i, step in enumerate(self.steps):
                if i < index:
                    step["state"] = "done"
            self.steps[index]["state"] = "running"

    def say(self, line):
        with self.lock:
            self.lines.extend(str(line).splitlines() or [""])

    def finish(self, result=None, error=None):
        with self.lock:
            for step in self.steps:
                if step["state"] == "running":
                    step["state"] = "failed" if error else "done"
            if not error:
                for step in self.steps:
                    step["state"] = "done"
            self.state = "failed" if error else "done"
            self.error, self.result = error, result
            self.ended = time.time()

    def view(self):
        with self.lock:
            return {"id": self.id, "title": self.title, "state": self.state, "steps": [dict(s) for s in self.steps],
                    "lines": self.lines[-300:], "error": self.error, "result": self.result, "auto": self.auto,
                    "seconds": int((self.ended or time.time()) - self.started),
                    "ago": int(time.time() - self.ended) if self.ended else None}


class Desk:
    """What the page asks for, done with release.py and gh."""

    def __init__(self, key=release.DEFAULT_KEY, out=None, project=None, public_key=None):
        self.key = key
        self.public_key = public_key or release.PUBLIC_KEY
        self.out = os.path.abspath(out or os.path.join(REPO, "dist", "published"))
        self.project = project if project is not None else release._project_repository()
        self.uploads = tempfile.mkdtemp(prefix="companion-desk-")
        self.job = None
        self.jobs = {}
        self.lock = threading.Lock()
        self.cache = {}
        self.copy = None
        self.plans_path = os.path.join(self.out, "desk-plans.json")
        self.plans_lock = threading.RLock()
        self.stop = threading.Event()

    def close(self):
        shutil.rmtree(self.uploads, ignore_errors=True)

    # ----- GitHub, through gh
    def gh(self, *args):
        return release._gh_run([str(a) for a in args])

    def api(self, path, fresh=False):
        """A GitHub API answer (JSON), kept CACHE_SECONDS unless `fresh`."""
        now = time.time()
        with self.lock:
            hit = self.cache.get(path)
        if hit and not fresh and now - hit[0] < CACHE_SECONDS:
            return hit[1]
        text = self.gh("api", path)
        try:
            value = json.loads(text) if text.strip() else None
        except ValueError:
            raise DeskError("GitHub's answer to %s could not be read" % path, 502)
        with self.lock:
            self.cache[path] = (now, value)
        return value

    def forget(self):
        with self.lock:
            self.cache.clear()

    def repositories(self):
        """The update repository each kind of device looks in ({"pi": "owner/update-repo", ...}), from the
        addresses the project gives its devices."""
        out = {}
        for kind, info in release.KINDS.items():
            url = release.update_address(info["address"])
            out[kind] = release._repository(url) if release._is_github(url) else ""
        return out

    # ----- what is there
    def checks(self):
        out = {"gh": "", "login": "", "project": self.project, "key": self.key_check()}
        try:
            out["gh"] = (self.gh("--version").splitlines() or ["gh"])[0]
        except release.ReleaseError as error:
            out["gh_problem"] = str(error)
            return out
        try:
            out["login"] = (self.api("user") or {}).get("login", "")
        except release.ReleaseError:
            out["login"] = ""
        return out

    def key_check(self):
        path = os.path.expanduser(self.key)
        found = {"path": path, "default": self.key == release.DEFAULT_KEY}
        try:
            mine = ed25519.public_key(release.read_key(path))
            project = release.read_public(self.public_key)
        except release.ReleaseError as error:
            found["problem"] = str(error)
            return found
        found.update(fingerprint=ed25519.fingerprint(mine), matches=mine == project,
                     project_fingerprint=ed25519.fingerprint(project))
        return found

    def project_copy(self, fresh=False):
        """This copy of the project against GitHub's main: how far behind, and whether it has changes of its own."""
        with self.lock:
            copy = self.copy
        if copy and not fresh and time.time() - copy[0] < COPY_SECONDS:
            return copy[1]
        git = ["git", "-C", REPO]
        if run(git + ["rev-parse", "--is-inside-work-tree"]).returncode != 0:
            found = {"git": False}
        else:
            fetched = run(git + ["fetch", "--quiet", "origin", "main"], timeout=60).returncode == 0
            count = lambda spec: int((run(git + ["rev-list", "--count", spec]).stdout.strip() or "0"))  # noqa: E731
            found = {"git": True, "fetched": fetched,
                     "branch": run(git + ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip(),
                     "behind": count("HEAD..origin/main"), "ahead": count("origin/main..HEAD"),
                     "changed": [line[3:] for line in run(git + ["status", "--porcelain", "--untracked-files=no"])
                                 .stdout.splitlines() if line.strip()][:10],
                     "commit": run(git + ["log", "-1", "--format=%h, %cd", "--date=short"]).stdout.strip()}
        with self.lock:
            self.copy = (time.time(), found)
        return found

    def releases(self, repository, fresh=False):
        """An update repository's releases, newest first, drafts among them."""
        if not repository:
            return []
        try:
            items = self.api("repos/%s/releases?per_page=30" % repository, fresh) or []
        except release.ReleaseError as error:
            if _not_found(error):
                raise DeskError("%s cannot be found: is gh signed in to an account that owns it?" % repository, 502)
            raise
        out = []
        for item in items:
            tag = item.get("tag_name") or ""
            files = [a.get("name", "") for a in item.get("assets") or []]
            test = release.TEST_BUILD.search(item.get("name") or "")
            body = item.get("body") or ""
            if test and "\n\n" in body:
                body = body.split("\n\n", 1)[1]      # past the line saying it is a test build
            out.append({"id": item.get("id"), "tag": tag, "version": tag[1:] if tag[:1] == "v" else tag,
                        "title": item.get("name") or "", "test_from": test.group(1) if test else "",
                        "draft": bool(item.get("draft")), "system": any(f.endswith("-system.update") for f in files),
                        "date": item.get("published_at") or item.get("created_at"),
                        "notes": body.split("\n\nFor ")[0].strip()[:1500],
                        "url": item.get("html_url"), "files": files})
        return out

    def offered(self, repository, fresh=False):
        """The tag of the release devices find (GitHub's latest), or None before the first."""
        if not repository:
            return None
        try:
            return (self.api("repos/%s/releases/latest" % repository, fresh) or {}).get("tag_name")
        except release.ReleaseError as error:
            if _not_found(error):
                return None
            raise

    def branches(self, fresh=False):
        """The project's branches on GitHub, main first."""
        if not self.project:
            return [MAIN]
        names = [b.get("name") for b in self.api("repos/%s/branches?per_page=100" % self.project, fresh) or []
                 if BRANCH.match(str(b.get("name") or ""))]
        return [MAIN] + sorted(n for n in names if n != MAIN)

    def run_branch(self, run_id):
        """The branch a workflow run built."""
        item = self.api("repos/%s/actions/runs/%s" % (self.project, run_id)) or {}
        return item.get("head_branch") or MAIN

    def offered_version(self, kind, fresh=False):
        """The version a kind of device is offered now (None before the first release)."""
        repository = self.repositories().get(kind)
        tag = self.offered(repository, fresh)
        return next((r["version"] for r in self.releases(repository, fresh) if r["tag"] == tag), None) if tag else None

    def images(self, fresh=False):
        """The card images the project has released, per kind of device (newest first)."""
        out = {kind: [] for kind in IMAGE_TAGS}
        if not self.project:
            return out
        for item in self.api("repos/%s/releases?per_page=60" % self.project, fresh) or []:
            tag = item.get("tag_name") or ""
            for kind, prefix in IMAGE_TAGS.items():
                if tag.startswith(prefix):
                    out[kind].append({"tag": tag, "version": tag[len(prefix):], "draft": bool(item.get("draft")),
                                      "date": item.get("published_at") or item.get("created_at"),
                                      "url": item.get("html_url")})
        return out

    def builds(self, fresh=False):
        """The latest runs of the four workflows, with the updates each finished one made and the step each
        running one is on."""
        if not self.project:
            return []
        runs = (self.api("repos/%s/actions/runs?per_page=40" % self.project, fresh) or {}).get("workflow_runs") or []
        wanted = {name: key for key, name in WORKFLOWS.items()}
        out = []
        for item in runs:
            name = os.path.basename((item.get("path") or "").split("@")[0])
            if name not in wanted:
                continue
            what, kind = wanted[name]
            title = item.get("display_title") or item.get("name") or name
            found = re.search(r"\b(\d{4}(?:\.\d+)+)\b", title)
            out.append({"id": item.get("id"), "what": what, "kind": kind, "workflow": item.get("name") or name,
                        "title": title, "version": found.group(1) if found else "",
                        "branch": item.get("head_branch") or MAIN,
                        "status": item.get("status"), "conclusion": item.get("conclusion"),
                        "created": item.get("run_started_at") or item.get("created_at"),
                        "updated": item.get("updated_at"), "url": item.get("html_url"), "updates": [], "step": None})
            if len(out) >= 12:
                break

        def details(build):
            try:
                if build["status"] == "completed" and build["conclusion"] == "success":
                    artifacts = self.api("repos/%s/actions/runs/%s/artifacts" % (self.project, build["id"])) or {}
                    for artifact in artifacts.get("artifacts") or []:
                        found = UNSIGNED.match(artifact.get("name") or "")
                        if found and not artifact.get("expired"):
                            build["updates"].append({
                                "artifact": artifact["name"], "kind": "tvbox" if found.group(1) else "pi",
                                "version": found.group(2), "system": bool(found.group(3)),
                                "size": artifact.get("size_in_bytes"), "expires": artifact.get("expires_at")})
                            build["version"] = build["version"] or found.group(2)
                elif build["status"] != "completed":
                    jobs = self.api("repos/%s/actions/runs/%s/jobs" % (self.project, build["id"]), True) or {}
                    steps = [s for job in jobs.get("jobs") or [] for s in job.get("steps") or []]
                    now = next((s for s in steps if s.get("status") == "in_progress"), None)
                    if steps:
                        build["step"] = {"name": (now or {}).get("name") or "", "of": len(steps),
                                         "done": sum(1 for s in steps if s.get("status") == "completed")}
            except (release.ReleaseError, DeskError):
                pass

        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            list(pool.map(details, out))
        return out

    def state(self, fresh=False):
        """Everything the page shows, in one answer."""
        if fresh:
            self.forget()
        checks = self.checks()
        repositories = self.repositories()
        answer = {"checks": checks, "labels": LABELS, "kinds": {}, "images": {k: [] for k in IMAGE_TAGS},
                  "builds": [], "problems": [], "suggested": "", "copy": None,
                  "job": self.job.view() if self.job else None, "out": self.out, "plans": self.load_plans(),
                  "branches": [MAIN]}
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            copy = pool.submit(self.project_copy, fresh)
            if checks.get("gh") and checks.get("login"):
                lists = {k: pool.submit(self.releases, r, fresh) for k, r in repositories.items()}
                tags = {k: pool.submit(self.offered, r, fresh) for k, r in repositories.items()}
                images = pool.submit(self.images, fresh)
                builds = pool.submit(self.builds, fresh)
                branches = pool.submit(self.branches, fresh)
            else:
                lists = tags = {}
                images = builds = branches = None
            answer["copy"] = copy.result()
            taken = []
            for kind, repository in repositories.items():
                entry = {"label": LABELS[kind], "repository": repository, "offered": None, "drafts": [], "history": []}
                try:
                    items = lists[kind].result() if kind in lists else []
                    tag = tags[kind].result() if kind in tags else None
                except (release.ReleaseError, DeskError) as error:
                    answer["problems"].append("%s: %s" % (LABELS[kind], error))
                    items, tag = [], None
                for item in items:
                    taken.append(item["version"])
                    item["local"] = self.signed_file(repository, item["tag"])
                    if item["draft"]:
                        entry["drafts"].append(item)
                    else:
                        entry["history"].append(item)
                    if not item["draft"] and item["tag"] == tag:
                        entry["offered"] = item
                answer["kinds"][kind] = entry
            for name, future in (("images", images), ("builds", builds), ("branches", branches)):
                if future is None:
                    continue
                try:
                    answer[name] = future.result()
                except (release.ReleaseError, DeskError) as error:
                    answer["problems"].append("%s: %s" % (name.capitalize(), error))
        taken += [image["version"] for kind in answer["images"].values() for image in kind]
        taken += [build["version"] for build in answer["builds"] if build["version"]]
        answer["suggested"] = suggest_version(taken)
        published = {(item["version"], kind, item["system"]): ("draft" if item["draft"] else "released")
                     for kind, entry in answer["kinds"].items() for item in entry["drafts"] + entry["history"]}
        offered = {kind: (entry["offered"] or {}).get("version") for kind, entry in answer["kinds"].items()}
        for kind, entry in answer["kinds"].items():
            for draft in entry["drafts"]:
                draft["older"] = bool(offered.get(kind)) and not newer(draft["version"], offered[kind])
        for build in answer["builds"]:
            for update in build["updates"]:
                update["published"] = published.get((update["version"], update["kind"], update["system"]))
                current = offered.get(update["kind"])
                update["older"] = bool(current) and not newer(update["version"], current)
        return answer

    def signed_file(self, repository, tag):
        """The signed update of a release, if it was signed on this computer (to choose on a device's settings
        page), or None."""
        folder = os.path.join(self.out, "%s-%s" % (repository.replace("/", "-"), tag))
        try:
            return next((os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name.endswith(".update")),
                        None)
        except OSError:
            return None

    # ----- making
    def check_new_version(self, version, kinds):
        if not VERSION.match(version or ""):
            raise DeskError("a version is numbers with dots, such as 2026.12.5")
        repositories = self.repositories()
        images = self.images(fresh=True)
        for kind in kinds:
            items = self.releases(repositories[kind], fresh=True)
            current = self.offered_version(kind)
            if current and not newer(version, current):
                raise DeskError("%s already have %s: the version must be newer than that" % (LABELS[kind], current))
            made = max((image["version"] for image in images.get(kind, []) if version_key(image["version"])),
                       key=version_key, default=None)
            if made and not newer(version, made):
                raise DeskError("%s are made from card image %s: the version must be newer than that, or devices made "
                                "from it would never take it" % (LABELS[kind], made))
            if any(i["version"] == version for i in items):
                raise DeskError("%s already have a release (or a draft) of %s: choose another version" % (
                    LABELS[kind], version))

    def dispatch(self, workflow, inputs, ref=MAIN):
        if not self.project:
            raise DeskError("this copy of the project does not say which GitHub repository it is (no git remote)")
        args = ["api", "-X", "POST", "repos/%s/actions/workflows/%s/dispatches" % (self.project, workflow),
                "-f", "ref=%s" % ref]
        for name, value in inputs.items():
            args += ["-f", "inputs[%s]=%s" % (name, value)]
        self.gh(*args)

    def start_update(self, body):
        """Start GitHub's build of an ordinary update for one or both kinds of device."""
        kinds = [k for k in LABELS if k in (body.get("kinds") or [])]
        if not kinds:
            raise DeskError("choose which devices the update is for")
        version = str(body.get("version") or "").strip()
        notes = " ".join(str(body.get("notes") or "").split())
        if len(notes) > 1500:
            raise DeskError("the notes are too long (1500 letters at most)")
        packages = " ".join(str(body.get("os_packages") or "").split())
        images = body.get("os_image") or {}
        when = self.when_built(body)
        branch = str(body.get("branch") or MAIN)
        if branch != MAIN:
            if not BRANCH.match(branch) or ".." in branch or branch not in self.branches(fresh=True):
                raise DeskError("there is no branch %s on GitHub" % branch)
            if when == "release":
                raise DeskError("a test build from a branch can only become a draft, for your own device: merge the "
                                "branch into main, then build from main to release it")
        if packages and packages != "upgrade" and not all(PACKAGE.match(p) for p in packages.split()):
            raise DeskError("operating-system packages are 'upgrade', or package names such as: libfoo1 bar")
        all_inputs = {}
        for kind in kinds:
            inputs = {"version": version, "notes": notes}
            if packages:
                image = str(images.get(kind) or "")
                if not image.startswith(IMAGE_TAGS[kind]):
                    raise DeskError("choose the card image the %s were made from" % LABELS[kind])
                inputs.update(os_packages=packages, os_image=image)
            all_inputs[kind] = inputs
        self.check_new_version(version, kinds)
        for kind in kinds:
            self.dispatch(WORKFLOWS[("update", kind)], all_inputs[kind], ref=branch)
        if when:
            self.add_plans(kinds, version, False, when)
        self.forget()
        return {"started": kinds, "version": version, "when_built": when, "branch": branch}

    def start_system(self, body):
        """Start a card-image build that also makes a whole-system update (the image goes on a draft release)."""
        kind = body.get("kind")
        if kind not in LABELS:
            raise DeskError("choose which devices the whole-system update is for")
        version = str(body.get("version") or "").strip()
        when = self.when_built(body)
        self.check_new_version(version, [kind])
        inputs = {"version": version, "system_update": "true", "release": "draft"}
        if kind == "tvbox":
            inputs.update(board="x96-max-plus", screen="tv")
        self.dispatch(WORKFLOWS[("system", kind)], inputs)
        if when:
            self.add_plans([kind], version, True, when)
        self.forget()
        return {"started": [kind], "version": version, "when_built": when}

    # ----- publishing by itself, once a build is done
    @staticmethod
    def when_built(body):
        when = str(body.get("when_built") or "")
        if when and when not in WHEN_BUILT:
            raise DeskError("once it is built: make a draft, publish it, or wait")
        return when

    def load_plans(self):
        with self.plans_lock:
            try:
                with open(self.plans_path, encoding="utf-8") as f:
                    plans = json.load(f)
            except (OSError, ValueError):
                return []
        return [p for p in plans if isinstance(p, dict) and p.get("kind") in LABELS and p.get("action") in WHEN_BUILT
                and VERSION.match(str(p.get("version") or ""))] if isinstance(plans, list) else []

    def save_plans(self, plans):
        with self.plans_lock:
            os.makedirs(self.out, exist_ok=True)
            with open(self.plans_path + ".part", "w", encoding="utf-8") as f:
                json.dump(plans, f, indent=1)
            os.replace(self.plans_path + ".part", self.plans_path)

    def add_plans(self, kinds, version, system, action):
        made = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.plans_lock:
            plans = [p for p in self.load_plans() if not (p["kind"] in kinds and p["version"] == version and
                                                          bool(p.get("system")) == system)]
            plans += [{"kind": kind, "version": version, "system": system, "action": action, "made": made}
                      for kind in kinds]
            self.save_plans(plans)

    def cancel_plan(self, body):
        with self.plans_lock:
            plans = self.load_plans()
            kept = [p for p in plans if not (p["kind"] == body.get("kind") and p["version"] == str(body.get("version"))
                                             and bool(p.get("system")) == bool(body.get("system")))]
            if len(kept) == len(plans):
                raise DeskError("that is not planned any more", 404)
            self.save_plans(kept)
        return {"cancelled": True}

    def carry_out_plans(self):
        """Publish what a planned build made, once it is built: one at a time, and only while the desk is open
        (signing needs this computer). A plan goes once it is carried out, if its build failed or never shows up,
        or if what it would publish is there already. Returns the publishings it started."""
        with self.plans_lock:
            plans = self.load_plans()
            if not plans:
                return []
            with self.lock:
                busy = bool(self.job and self.job.state == "running")
            builds = self.builds(fresh=True)
            repositories = self.repositories()
            started, kept = [], []
            now = datetime.datetime.now(datetime.timezone.utc)
            for plan in plans:
                if plan.get("job"):
                    with self.lock:
                        job = self.jobs.get(plan["job"])
                    if job and job.state == "running":
                        kept.append(plan)
                    continue                    # carried out (or the desk closed part-way: Builds still offers it)
                what = "system" if plan.get("system") else "update"
                build = next((b for b in builds if (b["what"], b["kind"], b["version"]) ==
                              (what, plan["kind"], plan["version"])), None)
                if not build or build["status"] != "completed":
                    try:
                        made = datetime.datetime.strptime(plan.get("made", ""), "%Y-%m-%dT%H:%M:%SZ").replace(
                            tzinfo=datetime.timezone.utc)
                    except ValueError:
                        made = now
                    if not build and now - made > datetime.timedelta(days=PLAN_DAYS):
                        continue                # its build never showed up
                    kept.append(plan)           # not started on GitHub yet, or still building
                    continue
                update = next((u for u in build["updates"] if (u["kind"], u["version"], u["system"]) ==
                               (plan["kind"], plan["version"], bool(plan.get("system")))), None)
                if build["conclusion"] != "success" or not update:
                    continue                    # the build failed: nothing to publish
                if any(r["version"] == plan["version"] and r["system"] == bool(plan.get("system"))
                       for r in self.releases(repositories[plan["kind"]], fresh=True)):
                    continue                    # published already
                if busy:
                    kept.append(plan)
                    continue
                try:
                    job = self.start_publish({"run": build["id"], "artifact": update["artifact"],
                                              "draft": plan["action"] == "draft", "auto": True})
                except DeskError:
                    continue
                busy = True
                plan["job"] = job["id"]
                kept.append(plan)
                started.append(job)
            self.save_plans(kept)
        return started

    def watch(self, interval=45):
        """Carry out plans every `interval` seconds, until the desk closes."""
        while not self.stop.wait(interval):
            try:
                self.carry_out_plans()
            except Exception:           # GitHub out of reach for a while: the next look tries again
                pass

    # ----- publishing
    def start_publish(self, body):
        """Publish what a build made (or a file chosen on the page): download, check, sign, release. Runs in the
        background; the page follows it with job()."""
        with self.lock:
            if self.job and self.job.state == "running":
                raise DeskError("another update is being published: wait for it to finish", 409)
        draft = bool(body.get("draft"))
        notes = " ".join(str(body.get("notes") or "").split()) or None
        if notes and len(notes) > 1500:
            raise DeskError("the notes are too long (1500 letters at most)")
        run_id, artifact, upload = str(body.get("run") or ""), str(body.get("artifact") or ""), str(body.get("upload") or "")
        if run_id:
            found = UNSIGNED.match(artifact)
            if not run_id.isdigit() or not found:
                raise DeskError("choose an update from a finished build")
            kind, version, system = ("tvbox" if found.group(1) else "pi"), found.group(2), bool(found.group(3))
            branch = self.run_branch(run_id)
            if branch != MAIN and not draft:
                raise DeskError("this is a test build from the branch %s: it can only become a draft, for your own "
                                "device. Merge the branch into main, then build from main to release it" % branch)
            current = None if draft else self.offered_version(kind, fresh=True)
            if current and not newer(version, current):
                raise DeskError("%s already have %s, so they would not take %s; releasing it would only hide the "
                                "newer one from them" % (LABELS[kind], current, version))
            title = "%s %s for %s%s" % ("Whole-system update" if system else "Update", version, LABELS[kind],
                                        " (test build from %s)" % branch if branch != MAIN else "")
            source = ("run", run_id, artifact, branch if branch != MAIN else None)
            steps = ["Download it from GitHub"]
        elif upload:
            path = os.path.join(self.uploads, os.path.basename(upload))
            if not UPLOAD_NAME.match(os.path.basename(upload)) or not os.path.isfile(path):
                raise DeskError("that file is no longer here: choose it again")
            title = os.path.basename(upload)
            source = ("file", path, None, None)
            steps = []
        else:
            raise DeskError("choose an update to publish")
        steps += ["Check it, and sign it with your key", "Make a draft release (devices do not see it)" if draft
                  else "Release it to the devices"]
        job = Job(title, steps, auto=bool(body.get("auto")))
        with self.lock:
            self.job = self.jobs[job.id] = job
        threading.Thread(target=self._publish, args=(job, source, notes, draft), daemon=True).start()
        return job.view()

    def _publish(self, job, source, notes, draft):
        work = tempfile.mkdtemp(prefix="companion-desk-")
        try:
            index = 0
            path = source[1]
            if source[0] == "run":
                job.begin(0)
                path = release._download_unsigned(self.project, source[1], work, source[2], say=job.say)
                index = 1
            job.begin(index)
            info = release.prepare_release(path, self.key, notes, self.out, public_key=self.public_key, say=job.say)
            current = None if draft else self.offered_version(info["kind"], fresh=True)
            if current and not newer(info["version"], current):
                raise DeskError("%s already have %s, so they would not take %s; releasing it would only hide the "
                                "newer one from them. Nothing was released." % (LABELS[info["kind"]], current,
                                                                                info["version"]))
            job.begin(index + 1)
            job.say("Putting it on %s%s..." % (info["repository"], " as a draft" if draft else ""))
            url = release.create_release(info, draft, test_from=source[3])
            job.say("Done: %s" % url)
            job.finish(result={"tag": info["tag"], "version": info["version"], "repository": info["repository"],
                               "url": url, "draft": draft, "system": info["system"], "kind": info["kind"],
                               "label": LABELS.get(info["kind"], info["label"]), "file": info["path"],
                               "notes": info["notes"], "test_from": source[3] or ""})
        except (release.ReleaseError, DeskError) as error:
            job.finish(error=str(error))
        except Exception as error:  # what went wrong goes to the page rather than nowhere
            job.finish(error="%s: %s" % (type(error).__name__, error))
        finally:
            shutil.rmtree(work, ignore_errors=True)
            if source[0] == "file" and job.state == "done":
                try:
                    os.remove(source[1])
                except OSError:
                    pass
            self.forget()

    def job_view(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
        if not job:
            raise DeskError("no such publishing", 404)
        return job.view()

    def release_action(self, body):
        """Publish a draft to the devices, or delete it. Releases the devices already see are left alone."""
        kind, action = body.get("kind"), body.get("action")
        repository = self.repositories().get(kind) if kind in LABELS else ""
        if not repository:
            raise DeskError("which devices' release is that?")
        item = next((r for r in self.releases(repository, fresh=True) if str(r["id"]) == str(body.get("id"))), None)
        if not item:
            raise DeskError("that release is not there any more", 404)
        if not item["draft"]:
            raise DeskError("only a draft can be published or deleted here; devices already see this release")
        if action == "publish" and item["test_from"]:
            raise DeskError("%s is a test build from the branch %s, for your own device only. Merge the branch into "
                            "main, then build from main to release it" % (item["version"], item["test_from"]))
        if action == "publish":
            current = self.offered_version(kind, fresh=True)
            if current and not newer(item["version"], current):
                raise DeskError("%s already have %s, so they would not take %s" % (LABELS[kind], current,
                                                                                  item["version"]))
            self.gh("api", "-X", "PATCH", "repos/%s/releases/%s" % (repository, item["id"]),
                    "-F", "draft=false", "-f", "make_latest=true")
        elif action == "delete":
            self.gh("api", "-X", "DELETE", "repos/%s/releases/%s" % (repository, item["id"]))
        else:
            raise DeskError("unknown action")
        self.forget()
        return {"done": action, "version": item["version"], "kind": kind}

    # ----- this computer
    def set_key(self, body):
        path = str(body.get("path") or "").strip()
        if not path:
            raise DeskError("give the place of your private key")
        self.key = path
        return self.key_check()

    def reveal(self, body):
        """Show a signed update in Finder (Explorer, the file manager), to choose it on a device's settings page."""
        path = os.path.realpath(str(body.get("path") or ""))
        if not path.startswith(os.path.realpath(self.out) + os.sep) or not os.path.exists(path):
            raise DeskError("that file is not among the signed updates")
        if sys.platform == "darwin":
            args = ["open", "-R", path]
        elif os.name == "nt":
            args = ["explorer", "/select,", path]
        else:
            args = ["xdg-open", os.path.dirname(path)]
        try:
            subprocess.Popen(args)
        except OSError as error:
            raise DeskError("the file is at %s (it could not be shown: %s)" % (path, error))
        return {"path": path}

    def get_latest(self):
        """Bring this copy of the project up to GitHub's main, if it has no changes of its own."""
        copy = self.project_copy(fresh=True)
        if not copy.get("git"):
            raise DeskError("this copy of the project is not a git copy, so it cannot update itself")
        if copy.get("branch") != "main" or copy.get("ahead") or copy.get("changed"):
            raise DeskError("this copy has changes of its own (or is not on main), so it is left as it is; in Terminal: "
                            "git status")
        before = run(["git", "-C", REPO, "rev-parse", "HEAD"]).stdout.strip()
        done = run(["git", "-C", REPO, "pull", "--ff-only", "--quiet", "origin", "main"], timeout=180)
        if done.returncode != 0:
            raise DeskError("getting the latest failed: %s" % (done.stderr or done.stdout).strip()[-300:])
        changed = run(["git", "-C", REPO, "diff", "--name-only", before, "HEAD"]).stdout.split()
        with self.lock:
            self.copy = None
        return {"files": len(changed), "restart": any(p.startswith(DESK_FILES) for p in changed)}

    def receive(self, name, length, stream):
        """An update file sent from the page, kept until it is published or the desk closes."""
        name = os.path.basename(name or "")
        if not UPLOAD_NAME.match(name):
            raise DeskError("choose an update file (its name ends in .update)")
        if length <= 0 or length > MAX_UPLOAD:
            raise DeskError("that file is not the size of an update", 413)
        path = os.path.join(self.uploads, name)
        left = length
        with open(path, "wb") as f:
            while left:
                chunk = stream.read(min(left, 1024 * 1024))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            os.remove(path)
            raise DeskError("the file did not arrive whole: choose it again")
        return {"upload": name, "size": length}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "ReleaseDesk"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    @property
    def desk(self):
        return self.server.desk

    def addressed_here(self):
        port = self.server.server_port
        return self.headers.get("Host", "") in ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def with_key(self):
        return hmac.compare_digest(self.headers.get("X-Desk-Key", ""), self.server.key)

    def answer(self, status, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        if status >= 400:
            self.close_connection = True      # what was sent may not all have been read
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                                                    "form-action 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise DeskError("too much was sent", 413)
        if not length:
            return {}
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise DeskError("send JSON", 415)
        try:
            value = json.loads(self.rfile.read(length))
        except ValueError:
            raise DeskError("that could not be read")
        return value if isinstance(value, dict) else {}

    def handle_request(self, method):
        if not self.addressed_here():
            return self.answer(403, {"error": "the release desk answers only at its own address"})
        parts = urllib.parse.urlsplit(self.path)
        if method == "GET" and parts.path in PAGES:
            name, content_type = PAGES[parts.path]
            with open(os.path.join(STATIC, name), "rb") as f:
                return self.answer(200, f.read(), content_type)
        if not parts.path.startswith("/api/"):
            return self.answer(404, {"error": "not here"})
        if not self.with_key():
            return self.answer(403, {"error": "open the release desk from its launcher (the address it opens holds "
                                              "a key)"})
        query = urllib.parse.parse_qs(parts.query)
        route = (method, parts.path)
        desk = self.desk
        try:
            if route == ("GET", "/api/state"):
                return self.answer(200, desk.state(fresh=query.get("fresh") == ["1"]))
            if method == "GET" and parts.path.startswith("/api/job/"):
                return self.answer(200, desk.job_view(parts.path.rsplit("/", 1)[1]))
            if route == ("PUT", "/api/upload"):
                length = int(self.headers.get("Content-Length") or 0)
                return self.answer(200, desk.receive((query.get("name") or [""])[0], length, self.rfile))
            if method != "POST":
                return self.answer(404, {"error": "not here"})
            body = self.body()
            actions = {"/api/update": desk.start_update, "/api/system": desk.start_system,
                       "/api/publish": desk.start_publish, "/api/release": desk.release_action,
                       "/api/key": desk.set_key, "/api/reveal": desk.reveal, "/api/plan": desk.cancel_plan,
                       "/api/pull": lambda _: desk.get_latest()}
            if parts.path == "/api/quit":
                self.answer(200, {"closing": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return None
            if parts.path not in actions:
                return self.answer(404, {"error": "not here"})
            return self.answer(200, actions[parts.path](body))
        except DeskError as error:
            return self.answer(error.status, {"error": str(error)})
        except release.ReleaseError as error:
            return self.answer(502, {"error": str(error)})
        except ValueError as error:
            return self.answer(400, {"error": str(error)})

    def do_GET(self):
        self.handle_request("GET")

    def do_POST(self):
        self.handle_request("POST")

    def do_PUT(self):
        self.handle_request("PUT")


def make_server(desk, port=0, key=None):
    """The desk's web server on 127.0.0.1 (port 8790 to 8799 if free, else any), not yet serving."""
    ports = [port] if port else list(range(8790, 8800)) + [0]
    for candidate in ports:
        try:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            break
        except OSError:
            if candidate == ports[-1]:
                raise
    server.daemon_threads = True
    server.desk = desk
    server.key = key or secrets.token_urlsafe(24)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--key", default=release.DEFAULT_KEY, help="your private signing key (default: %(default)s)")
    parser.add_argument("--port", type=int, default=0, help="the port to use (default: 8790, or the next free one)")
    parser.add_argument("--out", help="where to keep the signed files (default: dist/published)")
    parser.add_argument("--no-browser", action="store_true", help="do not open the page in a browser")
    args = parser.parse_args(argv)
    desk = Desk(args.key, args.out)
    server = make_server(desk, args.port)
    address = "http://127.0.0.1:%d/#key=%s" % (server.server_port, server.key)
    print("The release desk is open at:\n  %s\n" % address)
    print("It opens in your browser by itself. Leave this window open while you use it; closing it (or the desk's "
          "own Close button) stops the desk.", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, (address,)).start()
    threading.Thread(target=desk.watch, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        desk.stop.set()
        server.server_close()
        desk.close()
    print("The release desk is closed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
