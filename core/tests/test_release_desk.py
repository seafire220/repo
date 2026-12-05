"""The release desk (device/release-desk/desk.py, docs/32-updates.md "The release desk"): its answers about what
the devices are offered, starting builds, publishing what they made (to the devices or as a draft), drafts, files
chosen on the page, and that it answers nobody but the browser it opened. GitHub's command-line tool is stood in
for by FAKE_GH, which keeps GitHub's side (releases, workflow runs, artifacts) in a JSON file."""
import fcntl
import http.client
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_updates import REPO, Workshop  # noqa: E402

DESK = os.path.join(REPO, "device", "release-desk", "desk.py")
PI_REPO, TV_REPO, PROJECT = "seafire220/update-repo", "seafire220/update-repo-tv", "seafire220/repo"

FAKE_GH = r'''import datetime, fcntl, json, os, re, shutil, sys
args = sys.argv[1:]
path = os.environ["GH_FAKE_STATE"]
lock = open(path + ".lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)            # the desk asks several things at once
with open(path) as f:
    s = json.load(f)
s["calls"].append(args)
now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def done(text="", code=0, err=""):
    with open(path + ".new", "w") as f:
        json.dump(s, f)
    os.replace(path + ".new", path)
    fcntl.flock(lock, fcntl.LOCK_UN)
    if text:
        print(text)
    if err:
        sys.stderr.write(err + "\n")
    sys.exit(code)


NAMES = {"make-update.yml": "Make an update", "make-tvbox-update.yml": "Make a TV box update",
         "make-image.yml": "Make a device image", "make-tvbox-image.yml": "Make a TV box image"}
if args == ["--version"]:
    done("gh version 2.99.0 (fake)")
if args[:2] == ["auth", "status"]:
    done(code=0 if s["login"] else 1)
if args[:2] == ["run", "download"]:
    name = args[args.index("--name") + 1]
    folder = args[args.index("--dir") + 1]
    os.makedirs(folder, exist_ok=True)
    shutil.copy(s["files"][name], folder)
    done()
if args[:2] == ["release", "create"]:
    tag, repo = args[2], args[args.index("--repo") + 1]
    draft = "--draft" in args
    files = [a for a in args[args.index("--notes") + 2:] if a not in ("--draft", "--latest")]
    s["next"] += 1
    item = {"id": s["next"], "tag_name": tag, "draft": draft, "body": args[args.index("--notes") + 1],
            "name": args[args.index("--title") + 1],
            "created_at": now, "published_at": None if draft else now, "latest": not draft,
            "html_url": "https://github.com/%s/releases/%s" % (repo, "untagged-%d" % s["next"] if draft else "tag/" + tag),
            "assets": [{"name": os.path.basename(f)} for f in files]}
    for other in s["releases"].setdefault(repo, []):
        if not draft:
            other["latest"] = False
    s["releases"][repo].insert(0, item)
    done(item["html_url"])
if args[0] != "api" or not s["login"]:
    done(code=1, err="gh: unexpected call or not signed in")
rest, method = args[1:], "GET"
if rest[0] == "-X":
    method, rest = rest[1], rest[2:]
target, fields = rest[0].split("?")[0], {}
for i, a in enumerate(rest):
    if a in ("-f", "-F"):
        k, _, v = rest[i + 1].partition("=")
        fields[k] = v
if target == "user":
    done(json.dumps({"login": s["login"]}))
m = re.fullmatch(r"repos/([^/]+/[^/]+)/releases(?:/(latest|\d+))?", target)
if m:
    repo, which = m.groups()
    items = s["releases"].setdefault(repo, [])
    if method == "GET" and which is None:
        done(json.dumps(items))
    if method == "GET" and which == "latest":
        found = [r for r in items if r.get("latest") and not r["draft"]]
        if not found:
            done(code=1, err="gh: Not Found (HTTP 404)")
        done(json.dumps(found[0]))
    item = next((r for r in items if str(r["id"]) == which), None)
    if not item:
        done(code=1, err="gh: Not Found (HTTP 404)")
    if method == "PATCH":
        item["draft"] = fields.get("draft") != "false" and item["draft"]
        item["published_at"] = now
        if fields.get("make_latest") == "true":
            for r in items:
                r["latest"] = False
            item["latest"] = True
        done(json.dumps(item))
    if method == "DELETE":
        items.remove(item)
        done()
if re.fullmatch(r"repos/([^/]+/[^/]+)/branches", target) and method == "GET":
    done(json.dumps([{"name": b} for b in s.get("branches", ["main"])]))
m = re.fullmatch(r"repos/([^/]+/[^/]+)/actions/runs(?:/(\d+)(?:/(artifacts|jobs))?)?", target)
if m and method == "GET" and m.group(2) and not m.group(3):
    run = next((r for r in s["runs"] if str(r["id"]) == m.group(2)), None)
    done(json.dumps(run) if run else "", code=0 if run else 1, err="" if run else "gh: Not Found (HTTP 404)")
if m and method == "GET":
    if m.group(2) is None:
        for run in s["runs"]:          # each look moves a build on: queued, then building, then built
            if run["status"] == "queued":
                run["status"] = "in_progress"
            elif run["status"] == "in_progress":
                fails = run.pop("fails", False)
                run.update(status="completed", conclusion="failure" if fails else "success", updated_at=now)
                makes = run.pop("makes")
                s["artifacts"][str(run["id"])] = [] if fails else [
                    {"name": n, "size_in_bytes": 1234567, "expired": False, "expires_at": "2030-01-01T00:00:00Z"}
                    for n in makes]
        done(json.dumps({"workflow_runs": s["runs"]}))
    if m.group(3) == "artifacts":
        done(json.dumps({"artifacts": s["artifacts"].get(m.group(2), [])}))
    done(json.dumps({"jobs": [{"steps": [{"name": "Run the tests", "status": "in_progress"},
                                         {"name": "Build the screen program", "status": "queued"}]}]}))
m = re.fullmatch(r"repos/([^/]+/[^/]+)/actions/workflows/([^/]+)/dispatches", target)
if m and method == "POST":
    workflow = m.group(2)
    inputs = {k[7:-1]: v for k, v in fields.items() if k.startswith("inputs[")}
    v = inputs["version"]
    makes = {"make-update.yml": ["companion-%s-unsigned" % v], "make-tvbox-update.yml": ["companion-tvbox-%s-unsigned" % v],
             "make-image.yml": ["companion-%s-system-unsigned" % v, "companion-%s-image" % v],
             "make-tvbox-image.yml": ["companion-tvbox-%s-system-unsigned" % v]}[workflow]
    s["next"] += 1
    s["runs"].insert(0, {"id": s["next"], "path": ".github/workflows/" + workflow, "name": NAMES[workflow],
                         "display_title": "%s %s" % (NAMES[workflow], v), "status": "queued", "conclusion": None,
                         "created_at": now, "run_started_at": now, "updated_at": now, "inputs": inputs,
                         "head_branch": fields.get("ref", "main"),
                         "html_url": "https://github.com/%s/actions/runs/%d" % (m.group(1), s["next"]), "makes": makes,
                         "fails": workflow in s.get("fail", [])})
    done()
done(code=1, err="gh: unexpected call %s" % args)
'''


def load_desk():
    spec = importlib.util.spec_from_file_location("release_desk", DESK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeGitHub:
    """GitHub's side, as the fake gh keeps it."""

    def __init__(self, folder):
        self.path = os.path.join(folder, "github.json")
        self.save({"login": "the-maker", "calls": [], "releases": {}, "runs": [], "artifacts": {}, "files": {},
                   "next": 100})
        self.script = os.path.join(folder, "gh.py")
        with open(self.script, "w") as f:
            f.write(FAKE_GH)
        self.env = {"COMPANION_GH": "%s %s" % (sys.executable, self.script), "GH_FAKE_STATE": self.path}

    def load(self):
        with open(self.path + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(self.path) as f:
                return json.load(f)

    def save(self, state):
        with open(self.path + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(self.path + ".new", "w") as f:
                json.dump(state, f)
            os.replace(self.path + ".new", self.path)

    def change(self, **values):
        state = self.load()
        state.update(values)
        self.save(state)

    def calls(self, *start):
        return [c for c in self.load()["calls"] if c[:len(start)] == list(start)]


class DeskTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.shop = Workshop(self.dir.name)
        self.github = FakeGitHub(self.dir.name)
        self.env = unittest.mock.patch.dict(os.environ, self.github.env)
        self.env.start()
        self.module = load_desk()
        self.desk = self.module.Desk(self.shop.private, os.path.join(self.dir.name, "published"), PROJECT,
                                     public_key=self.shop.public)
        self.desk.project_copy = lambda fresh=False: {"git": True, "behind": 0, "ahead": 0, "changed": [],
                                                      "branch": "main", "commit": "abc1234, 2026-12-05"}

    def tearDown(self):
        self.desk.close()
        self.env.stop()
        self.dir.cleanup()

    def unsigned(self, version, kind="pi", notes="Kinder greetings"):
        """An unsigned update as a build makes it, registered as the artifact the fake gh hands out."""
        path = self.shop.tool.build(version, self.shop.stage, None, os.path.join(self.dir.name, "built-%s-%s" % (kind, version)),
                                    any_arch=True, public_key=self.shop.public, unsigned=True, kind=kind, notes=notes)
        state = self.github.load()
        state["files"]["companion%s-%s-unsigned" % ("-tvbox" if kind == "tvbox" else "", version)] = path
        self.github.save(state)
        return path

    def wait(self, job):
        for _ in range(300):
            view = self.desk.job_view(job["id"])
            if view["state"] != "running":
                return view
            time.sleep(0.05)
        self.fail("the publishing did not finish")

    def test_a_first_look_shows_nothing_released_and_suggests_todays_date(self):
        state = self.desk.state(fresh=True)
        self.assertEqual(state["checks"]["login"], "the-maker")
        self.assertTrue(state["checks"]["key"]["matches"], state["checks"]["key"])
        self.assertEqual(state["kinds"]["pi"]["repository"], PI_REPO)
        self.assertEqual(state["kinds"]["tvbox"]["repository"], TV_REPO)
        self.assertIsNone(state["kinds"]["pi"]["offered"])
        self.assertEqual(state["problems"], [])
        import datetime
        today = datetime.date.today()
        self.assertEqual(state["suggested"], "%d.%d.%d" % (today.year, today.month, today.day))

    def test_the_suggested_version_is_newer_than_anything_taken(self):
        suggest = self.module.suggest_version
        day = __import__("datetime").date(2026, 12, 5)
        self.assertEqual(suggest([], day), "2026.12.5")
        self.assertEqual(suggest(["2026.11.29.3"], day), "2026.12.5")
        self.assertEqual(suggest(["2026.12.5"], day), "2026.12.5.2")
        self.assertEqual(suggest(["2026.12.5.2", "2026.12.1"], day), "2026.12.5.3")
        self.assertEqual(suggest(["2027.1.2"], day), "2027.1.2.2", "never older than what devices have")

    def test_an_update_is_built_for_both_kinds_then_published_where_each_looks(self):
        started = self.desk.start_update({"kinds": ["pi", "tvbox"], "version": "2026.12.5", "notes": "Kinder greetings"})
        self.assertEqual(started["started"], ["pi", "tvbox"])
        dispatches = self.github.calls("api", "-X", "POST")
        self.assertEqual([c[3] for c in dispatches], ["repos/%s/actions/workflows/make-update.yml/dispatches" % PROJECT,
                                                       "repos/%s/actions/workflows/make-tvbox-update.yml/dispatches" % PROJECT])
        self.assertIn("inputs[version]=2026.12.5", dispatches[0])
        self.assertIn("inputs[notes]=Kinder greetings", dispatches[0])
        self.assertNotIn("inputs[os_packages]=", " ".join(dispatches[0]))
        # The builds move on (queued, building, built), then each has its update to publish.
        building = [b for b in self.desk.builds(fresh=True) if b["version"] == "2026.12.5"]
        self.assertEqual({b["status"] for b in building}, {"in_progress"})
        self.assertTrue(all(b["step"]["name"] == "Run the tests" for b in building))
        built = {b["kind"]: b for b in self.desk.builds(fresh=True)}
        self.assertEqual(built["pi"]["updates"][0]["artifact"], "companion-2026.12.5-unsigned")
        self.assertEqual(built["tvbox"]["updates"][0]["artifact"], "companion-tvbox-2026.12.5-unsigned")
        for kind in ("pi", "tvbox"):
            self.unsigned("2026.12.5", kind)
            job = self.desk.start_publish({"run": built[kind]["id"], "artifact": built[kind]["updates"][0]["artifact"]})
            view = self.wait(job)
            self.assertEqual(view["state"], "done", view)
            self.assertEqual([s["state"] for s in view["steps"]], ["done", "done", "done"])
            self.assertFalse(view["result"]["draft"])
            self.assertTrue(os.path.isfile(view["result"]["file"]))
            self.assertTrue(any(line.startswith("Version:  2026.12.5") for line in view["lines"]), view["lines"])
        creates = self.github.calls("release", "create")
        self.assertEqual([(c[2], c[4]) for c in creates], [("v2026.12.5", PI_REPO), ("v2026.12.5", TV_REPO)])
        self.assertTrue(all("--latest" in c for c in creates))
        state = self.desk.state(fresh=True)
        for kind in ("pi", "tvbox"):
            self.assertEqual(state["kinds"][kind]["offered"]["version"], "2026.12.5")
            self.assertFalse(state["kinds"][kind]["offered"]["system"])
        self.assertEqual({u["published"] for b in state["builds"] for u in b["updates"]}, {"released"})
        self.assertEqual(state["suggested"].split(".")[:3], state["suggested"].split(".")[:3])
        self.assertTrue(self.module.newer(state["suggested"], "2026.12.5"))

    def test_a_version_devices_would_refuse_is_not_built(self):
        self.unsigned("2026.12.5")
        self.desk.start_update({"kinds": ["pi"], "version": "2026.12.5"})
        build = self.desk.builds(fresh=True) and self.desk.builds(fresh=True)[0]
        self.wait(self.desk.start_publish({"run": build["id"], "artifact": "companion-2026.12.5-unsigned"}))
        before = len(self.github.calls("api", "-X", "POST"))
        for version, why in (("2026.12.5", "newer"), ("2026.12.4", "newer"), ("12/5", "numbers with dots")):
            with self.assertRaisesRegex(self.module.DeskError, why):
                self.desk.start_update({"kinds": ["pi"], "version": version})
        with self.assertRaisesRegex(self.module.DeskError, "which devices"):
            self.desk.start_update({"kinds": [], "version": "2026.12.6"})
        with self.assertRaisesRegex(self.module.DeskError, "card image"):
            self.desk.start_update({"kinds": ["pi"], "version": "2026.12.6", "os_packages": "upgrade"})
        with self.assertRaisesRegex(self.module.DeskError, "package names"):
            self.desk.start_update({"kinds": ["pi"], "version": "2026.12.6", "os_packages": "rm -rf",
                                    "os_image": {"pi": "device-image-2026.11.29"}})
        self.assertEqual(len(self.github.calls("api", "-X", "POST")), before, "nothing started")
        self.desk.start_update({"kinds": ["pi"], "version": "2026.12.6", "os_packages": "upgrade",
                                "os_image": {"pi": "device-image-2026.11.29"}})
        self.assertIn("inputs[os_image]=device-image-2026.11.29", self.github.calls("api", "-X", "POST")[-1])

    def test_an_update_must_be_newer_than_the_card_image_devices_are_made_from(self):
        state = self.github.load()
        state["releases"].setdefault(PROJECT, []).insert(0, {
            "id": 9, "tag_name": "device-image-2026.12.7", "draft": False, "name": "Device image 2026.12.7", "body": "",
            "assets": [], "published_at": "2026-12-05T10:00:00Z"})
        self.github.save(state)
        for version in ("2026.12.7", "2026.12.6"):
            with self.assertRaisesRegex(self.module.DeskError, "made from card image 2026.12.7"):
                self.desk.start_update({"kinds": ["pi"], "version": version})
        self.desk.start_update({"kinds": ["pi"], "version": "2026.12.7.1"})
        self.desk.start_update({"kinds": ["tvbox"], "version": "2026.12.7"})      # TV boxes have no such image
        self.assertEqual(len(self.github.calls("api", "-X", "POST")), 2)

    def test_a_draft_first_then_published_or_deleted(self):
        self.unsigned("2026.12.5")
        self.desk.start_update({"kinds": ["pi"], "version": "2026.12.5"})
        self.desk.builds(fresh=True)
        build = self.desk.builds(fresh=True)[0]
        view = self.wait(self.desk.start_publish({"run": build["id"], "artifact": "companion-2026.12.5-unsigned",
                                                  "draft": True, "notes": "Try me"}))
        self.assertEqual(view["state"], "done", view)
        self.assertTrue(view["result"]["draft"])
        self.assertIn("--draft", self.github.calls("release", "create")[0])
        state = self.desk.state(fresh=True)
        self.assertIsNone(state["kinds"]["pi"]["offered"], "devices do not see a draft")
        draft = state["kinds"]["pi"]["drafts"][0]
        self.assertEqual((draft["version"], draft["notes"]), ("2026.12.5", "Try me"))
        self.assertTrue(draft["local"] and draft["local"].endswith("companion-2026.12.5.update"), "its signed file is here")
        self.desk.release_action({"kind": "pi", "id": draft["id"], "action": "publish"})
        state = self.desk.state(fresh=True)
        self.assertEqual(state["kinds"]["pi"]["offered"]["version"], "2026.12.5")
        self.assertEqual(state["kinds"]["pi"]["drafts"], [])
        with self.assertRaisesRegex(self.module.DeskError, "only a draft"):
            self.desk.release_action({"kind": "pi", "id": draft["id"], "action": "delete"})
        # A second draft, deleted.
        self.unsigned("2026.12.6")
        self.desk.start_update({"kinds": ["pi"], "version": "2026.12.6"})
        self.desk.builds(fresh=True)
        build = self.desk.builds(fresh=True)[0]
        self.wait(self.desk.start_publish({"run": build["id"], "artifact": "companion-2026.12.6-unsigned", "draft": True}))
        draft = self.desk.state(fresh=True)["kinds"]["pi"]["drafts"][0]
        self.desk.release_action({"kind": "pi", "id": draft["id"], "action": "delete"})
        state = self.desk.state(fresh=True)
        self.assertEqual(state["kinds"]["pi"]["drafts"], [])
        self.assertEqual(state["kinds"]["pi"]["offered"]["version"], "2026.12.5")

    def test_an_update_older_than_what_devices_have_is_never_released(self):
        self.unsigned("2026.12.5")
        self.desk.start_update({"kinds": ["pi"], "version": "2026.12.5"})
        self.desk.builds(fresh=True)
        build = self.desk.builds(fresh=True)[0]
        self.wait(self.desk.start_publish({"run": build["id"], "artifact": "companion-2026.12.5-unsigned"}))
        # A build from before (a whole-system update made with an older card image): marked, and refused.
        state = self.github.load()
        state["runs"].append({"id": 77, "path": ".github/workflows/make-image.yml", "name": "Make a device image",
                              "display_title": "Card image 2026.11.29.3 for Raspberry Pi devices", "status": "completed",
                              "conclusion": "success", "created_at": "2026-11-29T23:00:00Z",
                              "updated_at": "2026-11-29T23:40:00Z", "html_url": "https://github.com/x/actions/runs/77"})
        state["artifacts"]["77"] = [{"name": "companion-2026.11.29.3-system-unsigned", "size_in_bytes": 1, "expired": False}]
        self.github.save(state)
        old = next(b for b in self.desk.state(fresh=True)["builds"] if b["id"] == 77)
        self.assertTrue(old["updates"][0]["older"])
        state = self.github.load()                 # an old draft, left from before
        state["releases"][PI_REPO].append({"id": 5, "tag_name": "v2026.12.1", "draft": True, "name": "2026.12.1",
                                           "body": "Old.", "assets": [{"name": "companion-2026.12.1.update"}]})
        self.github.save(state)
        drafts = self.desk.state(fresh=True)["kinds"]["pi"]["drafts"]
        self.assertTrue(next(d for d in drafts if d["version"] == "2026.12.1")["older"], "older than what devices have")
        with self.assertRaisesRegex(self.module.DeskError, "already have 2026.12.5"):
            self.desk.release_action({"kind": "pi", "id": 5, "action": "publish"})
        with self.assertRaisesRegex(self.module.DeskError, "already have 2026.12.5"):
            self.desk.start_publish({"run": 77, "artifact": "companion-2026.11.29.3-system-unsigned"})
        # A file chosen by hand says its version only once it is signed: refused then, with nothing released.
        import io
        path = self.unsigned("2026.12.4")
        with open(path, "rb") as f:
            data = f.read()
        upload = self.desk.receive(os.path.basename(path), len(data), io.BytesIO(data))["upload"]
        view = self.wait(self.desk.start_publish({"upload": upload}))
        self.assertEqual(view["state"], "failed")
        self.assertIn("already have 2026.12.5", view["error"])
        self.assertEqual(len(self.github.calls("release", "create")), 1, "only the first, newer, update was released")
        self.assertEqual(self.desk.state(fresh=True)["kinds"]["pi"]["offered"]["version"], "2026.12.5")

    def test_a_planned_draft_is_made_by_itself_once_built(self):
        self.unsigned("2026.12.5")
        started = self.desk.start_update({"kinds": ["pi"], "version": "2026.12.5", "when_built": "draft"})
        self.assertEqual(started["when_built"], "draft")
        self.assertEqual([(p["kind"], p["version"], p["action"]) for p in self.desk.load_plans()],
                         [("pi", "2026.12.5", "draft")])
        self.assertEqual(self.desk.carry_out_plans(), [], "still building: nothing yet")
        self.assertEqual(self.desk.state(fresh=True)["plans"][0]["version"], "2026.12.5", "the page shows the plan")
        jobs = self.desk.carry_out_plans()
        self.assertEqual(len(jobs), 1, "built: the draft is made")
        view = self.wait(jobs[0])
        self.assertEqual(view["state"], "done", view)
        self.assertTrue(view["result"]["draft"])
        self.desk.carry_out_plans()
        self.assertEqual(self.desk.load_plans(), [], "carried out, and forgotten")
        state = self.desk.state(fresh=True)
        self.assertEqual(state["kinds"]["pi"]["drafts"][0]["version"], "2026.12.5")
        self.assertIsNone(state["kinds"]["pi"]["offered"], "a draft only: devices see nothing yet")

    def test_both_kinds_are_published_by_themselves_one_after_the_other(self):
        self.unsigned("2026.12.5")
        self.unsigned("2026.12.5", "tvbox")
        self.desk.start_update({"kinds": ["pi", "tvbox"], "version": "2026.12.5", "when_built": "release"})
        self.desk.carry_out_plans()
        first = self.desk.carry_out_plans()
        self.assertEqual(len(first), 1, "one publishing at a time")
        self.assertEqual(self.wait(first[0])["state"], "done")
        second = self.desk.carry_out_plans()
        self.assertEqual(len(second), 1)
        self.assertEqual(self.wait(second[0])["state"], "done")
        self.desk.carry_out_plans()
        self.assertEqual(self.desk.load_plans(), [])
        creates = self.github.calls("release", "create")
        self.assertEqual(sorted(c[4] for c in creates), [PI_REPO, TV_REPO])
        self.assertTrue(all("--latest" in c for c in creates))
        state = self.desk.state(fresh=True)
        self.assertEqual([state["kinds"][k]["offered"]["version"] for k in ("pi", "tvbox")], ["2026.12.5", "2026.12.5"])

    def test_a_plan_goes_when_its_build_fails_or_it_is_cancelled(self):
        self.github.change(fail=["make-tvbox-update.yml"])
        self.desk.start_update({"kinds": ["tvbox"], "version": "2026.12.5", "when_built": "release"})
        self.desk.carry_out_plans()
        self.assertEqual(self.desk.carry_out_plans(), [])
        self.assertEqual(self.desk.load_plans(), [], "its build failed: nothing to publish")
        self.assertEqual(self.github.calls("release", "create"), [])
        self.desk.start_update({"kinds": ["pi"], "version": "2026.12.6", "when_built": "draft"})
        self.desk.cancel_plan({"kind": "pi", "version": "2026.12.6", "system": False})
        self.assertEqual(self.desk.load_plans(), [])
        with self.assertRaises(self.module.DeskError):
            self.desk.cancel_plan({"kind": "pi", "version": "2026.12.6"})
        with self.assertRaisesRegex(self.module.DeskError, "once it is built"):
            self.desk.start_update({"kinds": ["pi"], "version": "2026.12.7", "when_built": "maybe"})

    def test_a_branch_makes_a_test_build_that_never_reaches_the_devices(self):
        self.github.change(branches=["main", "fix-wifi"])
        self.unsigned("2026.12.5")
        with self.assertRaisesRegex(self.module.DeskError, "only become a draft"):
            self.desk.start_update({"kinds": ["pi"], "version": "2026.12.5", "branch": "fix-wifi",
                                    "when_built": "release"})
        with self.assertRaisesRegex(self.module.DeskError, "no branch"):
            self.desk.start_update({"kinds": ["pi"], "version": "2026.12.5", "branch": "no-such-branch"})
        started = self.desk.start_update({"kinds": ["pi"], "version": "2026.12.5", "branch": "fix-wifi",
                                          "when_built": "draft"})
        self.assertEqual(started["branch"], "fix-wifi")
        self.assertIn("ref=fix-wifi", self.github.calls("api", "-X", "POST")[-1], "built from the branch")
        self.desk.carry_out_plans()
        jobs = self.desk.carry_out_plans()
        view = self.wait(jobs[0])
        self.assertEqual(view["state"], "done", view)
        self.assertEqual(view["result"]["test_from"], "fix-wifi")
        create = self.github.calls("release", "create")[-1]
        self.assertIn("--draft", create)
        self.assertEqual(create[create.index("--title") + 1], "2026.12.5 (test build from fix-wifi)")
        state = self.desk.state(fresh=True)
        self.assertEqual(state["branches"], ["main", "fix-wifi"])
        draft = state["kinds"]["pi"]["drafts"][0]
        self.assertEqual(draft["test_from"], "fix-wifi")
        self.assertEqual(draft["notes"], "Kinder greetings", "only what changed, not the line saying it is a test")
        build = next(b for b in state["builds"] if b["version"] == "2026.12.5")
        self.assertEqual(build["branch"], "fix-wifi")
        with self.assertRaisesRegex(self.module.DeskError, "test build from the branch fix-wifi"):
            self.desk.release_action({"kind": "pi", "id": draft["id"], "action": "publish"})
        with self.assertRaisesRegex(self.module.DeskError, "only become a draft"):
            self.desk.start_publish({"run": build["id"], "artifact": "companion-2026.12.5-unsigned"})
        self.assertIsNone(self.desk.state(fresh=True)["kinds"]["pi"]["offered"], "devices never saw it")
        self.desk.release_action({"kind": "pi", "id": draft["id"], "action": "delete"})
        self.assertEqual(self.desk.state(fresh=True)["kinds"]["pi"]["drafts"], [])

    def test_a_whole_system_update_is_built_with_a_card_image(self):
        self.desk.start_system({"kind": "tvbox", "version": "2026.12.5"})
        call = self.github.calls("api", "-X", "POST")[-1]
        self.assertTrue(call[3].endswith("make-tvbox-image.yml/dispatches"))
        for field in ("inputs[system_update]=true", "inputs[release]=draft", "inputs[board]=x96-max-plus"):
            self.assertIn(field, call)
        self.desk.builds(fresh=True)
        build = self.desk.builds(fresh=True)[0]
        self.assertEqual(build["updates"][0]["artifact"], "companion-tvbox-2026.12.5-system-unsigned")
        self.assertTrue(build["updates"][0]["system"])

    def test_a_file_chosen_on_the_page_is_signed_and_released(self):
        path = self.unsigned("2026.12.5", "tvbox")
        with open(path, "rb") as f:
            data = f.read()
        import io
        received = self.desk.receive(os.path.basename(path), len(data), io.BytesIO(data))
        view = self.wait(self.desk.start_publish({"upload": received["upload"]}))
        self.assertEqual(view["state"], "done", view)
        self.assertEqual([s["name"] for s in view["steps"]][0], "Check it, and sign it with your key")
        self.assertEqual(self.github.calls("release", "create")[0][4], TV_REPO)
        with self.assertRaisesRegex(self.module.DeskError, "update file"):
            self.desk.receive("notes.txt", 10, io.BytesIO(b"0123456789"))
        with self.assertRaisesRegex(self.module.DeskError, "whole"):
            self.desk.receive("x.update", 10, io.BytesIO(b"short"))

    def test_where_an_update_goes_is_read_from_the_update_itself(self):
        """Not from its file's name or folder, nor from which build made it, but from the kind and the update address
        it carries, signed: the address its own devices look in. So each lands where its devices will find it."""
        import io
        box, pi = self.unsigned("2026.12.5", "tvbox"), self.unsigned("2026.12.5", "pi")
        # The box's update named as a Pi's, and the Pi's as a box's.
        for path, name in ((box, "companion-2026.12.5.unsigned.update"), (pi, "companion-tvbox-2026.12.5.unsigned.update")):
            with open(path, "rb") as f:
                data = f.read()
            received = self.desk.receive(name, len(data), io.BytesIO(data))
            view = self.wait(self.desk.start_publish({"upload": received["upload"]}))
            self.assertEqual(view["state"], "done", view)
        creates = self.github.calls("release", "create")
        self.assertEqual([c[4] for c in creates], [TV_REPO, PI_REPO])
        self.assertEqual([os.path.basename(c[-2]) for c in creates],
                         ["companion-tvbox-2026.12.5.update", "companion-2026.12.5.update"],
                         "each signed file is named for what it is")

    def test_a_publishing_that_fails_says_why_and_releases_nothing(self):
        self.desk.start_update({"kinds": ["pi"], "version": "2026.12.5"})
        self.desk.builds(fresh=True)
        build = self.desk.builds(fresh=True)[0]
        wrong = self.unsigned("2026.12.5")
        os.makedirs(os.path.join(self.dir.name, "other"))
        other = Workshop(os.path.join(self.dir.name, "other"))  # an update carrying someone else's key
        stranger = other.tool.build("2026.12.5", other.stage, None, os.path.join(self.dir.name, "stranger"), any_arch=True,
                                    public_key=other.public, unsigned=True)
        state = self.github.load()
        state["files"]["companion-2026.12.5-unsigned"] = stranger
        self.github.save(state)
        view = self.wait(self.desk.start_publish({"run": build["id"], "artifact": "companion-2026.12.5-unsigned"}))
        self.assertEqual(view["state"], "failed")
        self.assertIn("different public key", view["error"])
        self.assertEqual([s["state"] for s in view["steps"]], ["done", "failed", "waiting"])
        self.assertEqual(self.github.calls("release", "create"), [])
        self.assertTrue(os.path.isfile(wrong))

    def test_without_github_the_page_says_what_to_do(self):
        self.github.change(login="")
        state = self.desk.state(fresh=True)
        self.assertEqual(state["checks"]["login"], "")
        self.assertEqual(state["builds"], [])
        with unittest.mock.patch.dict(os.environ, {"COMPANION_GH": "/nonexistent/gh"}):
            self.assertIn("brew install gh", self.desk.state(fresh=True)["checks"]["gh_problem"])
        self.desk.key = os.path.join(self.dir.name, "missing.pem")
        self.assertIn("no private key", self.desk.key_check()["problem"])


class ServerTest(unittest.TestCase):
    """The desk's web server answers only its own page, with the key, at its own address."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.shop = Workshop(self.dir.name)
        self.github = FakeGitHub(self.dir.name)
        self.env = unittest.mock.patch.dict(os.environ, self.github.env)
        self.env.start()
        module = load_desk()
        self.desk = module.Desk(self.shop.private, os.path.join(self.dir.name, "published"), PROJECT,
                                public_key=self.shop.public)
        self.desk.project_copy = lambda fresh=False: {"git": False}
        self.server = module.make_server(self.desk, port=0, key="the-key")
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.desk.close()
        self.env.stop()
        self.dir.cleanup()

    def ask(self, method, path, body=None, key="the-key", host=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"Host": host or "127.0.0.1:%d" % self.port}
        if key:
            headers["X-Desk-Key"] = key
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        payload = response.read()
        connection.close()
        return response.status, payload

    def test_the_page_and_its_parts_are_served(self):
        for path, needle in (("/", b"Release desk"), ("/app.js", b"X-Desk-Key"), ("/style.css", b"--accent")):
            status, payload = self.ask("GET", path, key=None)
            self.assertEqual(status, 200, path)
            self.assertIn(needle, payload)

    def test_nothing_is_done_without_the_key_or_at_another_address(self):
        self.assertEqual(self.ask("GET", "/api/state", key=None)[0], 403)
        self.assertEqual(self.ask("GET", "/api/state", key="guess")[0], 403)
        self.assertEqual(self.ask("POST", "/api/update", {"kinds": ["pi"], "version": "2026.12.5"}, key="guess")[0], 403)
        self.assertEqual(self.ask("GET", "/api/state", host="evil.example:%d" % self.port)[0], 403,
                         "a web page pointing a name of its own at the desk gets nothing")
        self.assertEqual(self.ask("GET", "/", key=None, host="evil.example")[0], 403)
        self.assertEqual(self.github.calls("api", "-X", "POST"), [])

    def test_with_the_key_it_answers(self):
        status, payload = self.ask("GET", "/api/state?fresh=1")
        self.assertEqual(status, 200)
        state = json.loads(payload)
        self.assertEqual(state["checks"]["login"], "the-maker")
        status, payload = self.ask("POST", "/api/update", {"kinds": ["pi"], "version": "nope"})
        self.assertEqual(status, 400)
        self.assertIn("numbers with dots", json.loads(payload)["error"])
        status, payload = self.ask("POST", "/api/update", {"kinds": ["pi"], "version": "2026.12.5"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)["started"], ["pi"])
        status, _ = self.ask("POST", "/api/reveal", {"path": "/etc/passwd"})
        self.assertEqual(status, 400, "only signed updates are shown")


FAKE_GH_RELEASES = r"""import json, os, sys
args = sys.argv[1:]
path = os.environ["GH_FAKE_STATE"]
with open(path) as f:
    s = json.load(f)
s.setdefault("calls", []).append(args)


def done(text=None, code=0):
    with open(path, "w") as f:
        json.dump(s, f)
    if text is not None:
        print(text)
    sys.exit(code)


rest, method = args[1:], "GET"
if rest[0] == "-X":
    method, rest = rest[1], rest[2:]
target = rest[0].split("?")[0]
if method == "GET" and target.endswith("/releases"):
    done(json.dumps(s["releases"]))
if method == "POST" and target.endswith("/releases"):
    fields = {}
    for flag, pair in zip(rest[1::2], rest[2::2]):
        key, _, value = pair.partition("=")
        if flag == "-F" and value in ("true", "false"):
            value = value == "true"
        if flag in ("-f", "-F"):
            fields[key] = value
    if "race" in s:   # another build's draft of the same version, made between this one's look and its own
        s["releases"].insert(0, s.pop("race"))
    made = {"id": 100 + len(s["calls"]), "tag_name": fields["tag_name"], "draft": fields["draft"],
            "body": fields["body"], "name": fields["name"], "target": fields["target_commitish"],
            "make_latest": fields["make_latest"], "assets": []}
    s["releases"].insert(0, made)
    done(str(made["id"]) if rest[-2:] == ["--jq", ".id"] else json.dumps(made))
item = next(r for r in s["releases"] if str(r["id"]) == target.rsplit("/", 1)[1])
if method == "GET":
    done(json.dumps(item))
if method == "PATCH":
    for flag, pair in zip(rest[1::2], rest[2::2]):
        key, _, value = pair.partition("=")
        if flag == "-F" and value.startswith("@"):
            value = open(value[1:]).read()
        if flag in ("-f", "-F"):
            item[key] = value
    if item["draft"] and not any(pair.startswith("tag_name=") for pair in rest):
        item["tag_name"] = "untagged-35151711e21a"   # as GitHub does: an edit without the tag takes a draft's away
    done()
if method == "DELETE":
    s["releases"].remove(item)
    done()
done(code=1)
"""


class ReleaseDraftTest(unittest.TestCase):
    """device/release-draft.sh: a card-image build makes its draft release when it starts, so a change to the build
    workflows merged while it builds cannot stop it later; it adds its notes, and an empty draft goes if it fails."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.dir.name, "github.json")
        self.save([])
        bin_dir = os.path.join(self.dir.name, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(self.dir.name, "gh.py"), "w") as f:
            f.write(FAKE_GH_RELEASES)
        with open(os.path.join(bin_dir, "gh"), "w") as f:
            f.write("#!/bin/sh\nexec %s %s \"$@\"\n" % (sys.executable, os.path.join(self.dir.name, "gh.py")))
        os.chmod(os.path.join(bin_dir, "gh"), 0o755)
        self.output = os.path.join(self.dir.name, "output")
        self.env = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ["PATH"], GH_FAKE_STATE=self.state,
                        GITHUB_REPOSITORY="seafire220/repo", GITHUB_SHA="abc123", GITHUB_OUTPUT=self.output)

    def tearDown(self):
        self.dir.cleanup()

    def save(self, releases):
        with open(self.state, "w") as f:
            json.dump({"releases": releases}, f)

    def releases(self):
        with open(self.state) as f:
            return json.load(f)["releases"]

    def run_script(self, *args):
        import subprocess
        open(self.output, "w").close()
        done = subprocess.run(["bash", os.path.join(REPO, "device", "release-draft.sh")] + list(args), env=self.env,
                              capture_output=True, text=True, timeout=60)
        with open(self.output) as f:   # the step's outputs, as {"made": ..., "id": ...}
            return done.returncode, done.stdout + done.stderr, dict(line.split("=", 1) for line in f.read().split())

    def test_the_draft_is_made_at_the_start_and_found_again(self):
        code, said, output = self.run_script("start", "device-image-2026.12.5", "Device image 2026.12.5")
        made = self.releases()[0]
        self.assertEqual((code, output), (0, {"made": "true", "id": str(made["id"])}), said)
        self.assertEqual((made["tag_name"], made["draft"], made["target"], made["make_latest"]),
                         ("device-image-2026.12.5", True, "abc123", "false"))
        code, said, output = self.run_script("start", "device-image-2026.12.5", "Device image 2026.12.5")
        self.assertEqual((code, output), (0, {"made": "false", "id": str(made["id"])}),
                         "the other edition's build adds to it")
        self.assertEqual(len(self.releases()), 1)

    def test_two_editions_started_together_share_one_draft(self):
        with open(self.state) as f:
            s = json.load(f)
        s["race"] = {"id": 5, "tag_name": "device-image-2026.12.5", "draft": True, "body": "x", "assets": []}
        with open(self.state, "w") as f:
            json.dump(s, f)
        code, said, output = self.run_script("start", "device-image-2026.12.5", "Device image 2026.12.5")
        self.assertEqual((code, output), (0, {"made": "false", "id": "5"}), said)
        self.assertEqual([r["id"] for r in self.releases()], [5], "the later one took its own away")

    def test_a_published_version_stops_the_build_at_once(self):
        self.save([{"id": 7, "tag_name": "device-image-2026.12.5", "draft": False, "body": "x", "assets": [{}]}])
        code, said, _ = self.run_script("start", "device-image-2026.12.5", "Device image 2026.12.5")
        self.assertEqual(code, 1)
        self.assertIn("already published", said)

    def test_notes_replace_the_placeholder_only(self):
        self.run_script("start", "tvbox-image-2026.12.5", "TV box image 2026.12.5")
        notes = os.path.join(self.dir.name, "notes.md")
        with open(notes, "w") as f:
            f.write("For the X96 Max Plus.")
        self.run_script("notes", "tvbox-image-2026.12.5", notes)
        self.assertEqual(self.releases()[0]["body"], "For the X96 Max Plus.")
        self.assertEqual(self.releases()[0]["tag_name"], "tvbox-image-2026.12.5", "the draft keeps its tag")
        with open(notes, "w") as f:
            f.write("For another board.")
        self.run_script("notes", "tvbox-image-2026.12.5", notes)
        self.assertEqual(self.releases()[0]["body"], "For the X96 Max Plus.", "the first build's notes stay")
        self.run_script("notes", "tvbox-image-2026.12.5", notes, "always")
        self.assertEqual(self.releases()[0]["body"], "For another board.")

    def test_an_image_joining_a_release_adds_its_own_paragraph_once(self):
        self.run_script("start", "tvbox-image-2026.12.5", "TV box image 2026.12.5")
        first, second = os.path.join(self.dir.name, "first.md"), os.path.join(self.dir.name, "second.md")
        with open(first, "w") as f:
            f.write("Card image of the device for TV boxes.\n\n**box-desk-90.img.xz**: for the desk device.\n")
        with open(second, "w") as f:
            f.write("**box-desk-90-touch.img.xz**: the touch edition.\n")
        self.run_script("notes", "tvbox-image-2026.12.5", first)
        self.run_script("add-notes", "tvbox-image-2026.12.5", "**box-desk-90.img.xz**", first)
        self.assertEqual(self.releases()[0]["body"].count("box-desk-90.img.xz"), 1, "the first build's own: there")
        for _ in range(2):
            self.run_script("add-notes", "tvbox-image-2026.12.5", "**box-desk-90-touch.img.xz**", second)
        body = self.releases()[0]["body"]
        self.assertIn("**box-desk-90.img.xz**: for the desk device.", body)
        self.assertEqual(body.count("**box-desk-90-touch.img.xz**: the touch edition."), 1, "added once")
        self.assertEqual(self.releases()[0]["tag_name"], "tvbox-image-2026.12.5")

    def test_a_failed_build_leaves_no_empty_draft(self):
        self.run_script("start", "device-image-2026.12.5", "Device image 2026.12.5")
        self.run_script("drop-if-empty", "device-image-2026.12.5")
        self.assertEqual(self.releases(), [])
        self.save([{"id": 8, "tag_name": "device-image-2026.12.6", "draft": True, "body": "x", "assets": [{"name": "a"}]},
                   {"id": 9, "tag_name": "device-image-2026.12.7", "draft": False, "body": "x", "assets": []}])
        self.run_script("drop-if-empty", "device-image-2026.12.6")
        self.run_script("drop-if-empty", "device-image-2026.12.7")
        self.assertEqual(len(self.releases()), 2, "a draft holding another build's image, and published releases, stay")


if __name__ == "__main__":
    unittest.main()
