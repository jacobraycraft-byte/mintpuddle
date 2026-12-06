#!/usr/bin/env python3
"""Plain assert tests for checks.py against welcome/test-data. Changes nothing."""
import datetime
import sys
from pathlib import Path

sys.dont_write_bytecode = True
import checks  # noqa: E402

DATA = Path(__file__).resolve().parent / "test-data"


def load(name):
    root = DATA / name
    data = checks.load_fake(root)
    usage = (data["disk_usage"]["total"], data["disk_usage"]["free"])
    now = datetime.datetime.fromisoformat(data["now"])
    return root, data, checks.fake_runner(data), usage, now


def states(rows):
    return {row["key"]: row["state"] for row in rows}


def test_parsers():
    assert checks.sched_of("none mq-deadline [bfq]\n") == "bfq"
    assert checks.sched_of("[mq-deadline] none") == "mq-deadline"
    assert checks.sched_of("none") == ""
    assert checks.parse_disk_usage(500e9, 300e9)[0] == "ok"
    assert checks.parse_disk_usage(500e9, 9e9)[0] == "warn"   # under 10 GB
    assert checks.parse_disk_usage(500e9, 40e9)[0] == "warn"  # under 10%
    assert checks.parse_disk_usage(0, 0)[0] == "bad"


def test_log():
    def run(i, options, snapshot=""):
        made = "Snapshot made: %s\n" % snapshot if snapshot else ""
        return ("tune-up run %s\noptions: %s\nsnapshot: none yet\n%s"
                % (i, options, made))

    real = run("20261205-010207", "--apply", "2026-12-05_01-05-28")
    later = (run("20261205-020000", "(none)")
             + run("20261205-030000", "--undo")
             + run("20261205-040000", "--undo --apply", "x")
             + run("20261205-050000", "--apply"))  # stopped before snapshot
    found = checks.parse_log(real + later)
    assert found == {"id": "20261205-010207", "date": "2026-12-05 01:02",
                     "snapshot": "2026-12-05_01-05-28"}, found
    assert checks.parse_log(later) is None
    assert checks.parse_log("") is None
    assert checks.parse_log("Snapshot made: stray\noptions: --apply\n") is None
    assert checks.last_tuneup(DATA / "done")[0] == found
    assert checks.last_tuneup(DATA / "fresh") == (None, "")


def test_lock():
    assert checks.tuneup_unlocked(DATA / "done" / "tune-up")
    assert not checks.tuneup_unlocked(DATA / "fresh" / "tune-up")
    assert not checks.tuneup_unlocked(DATA / "missing")
    good = (DATA / "done" / "tune-up" / "CHECKED").read_text().splitlines()
    names = ("tune-up.sh", "undo-tune-up.sh", "CHECKED")
    originals = {n: (DATA / "done" / "tune-up" / n).read_bytes()
                 for n in names}
    # work on copies in a scratch folder inside the project
    scratch = DATA / ".scratch-lock"
    scratch.mkdir(exist_ok=True)
    try:
        def put(**changed):
            for name in names:
                (scratch / name).write_bytes(originals[name])
            for name, text in changed.items():
                (scratch / name).write_text(text)
            return checks.tuneup_unlocked(scratch)

        assert put()
        assert not put(CHECKED=good[0] + "\n")        # one line missing
        assert not put(CHECKED=good[1] + "\n")
        assert not put(CHECKED="nonsense\n")
        assert not put(CHECKED="")
        assert not put(CHECKED="\n".join(good) + "\n" + "0" * 64
                       + "  tune-up.sh\n")            # a line that differs
        for name in names[:2]:
            put()
            (scratch / name).write_text("changed\n")
            assert not checks.tuneup_unlocked(scratch), name
            (scratch / name).unlink()
            assert not checks.tuneup_unlocked(scratch), name
    finally:
        for path in scratch.iterdir():
            path.unlink()
        scratch.rmdir()


def test_tuneup():
    root, _, runner, _, _ = load("done")
    rows = checks.tuneup_checks(root, runner)
    assert len(rows) == 10
    assert all(r["state"] == "ok" for r in rows), states(rows)
    assert "152.0 MB" in rows[1]["detail"], rows[1]
    root, _, runner, _, _ = load("fresh")
    rows = checks.tuneup_checks(root, runner)
    assert all(r["state"] == "warn" for r in rows), states(rows)


def test_command_failures():
    """A command that can't run or times out is never Done."""
    root = DATA / "done"
    found = states(checks.tuneup_checks(root, lambda cmd: None))
    from_files = ("updatedb", "journald", "bfq")
    assert all(found[k] == "bad" for k in found if k not in from_files), found
    broken = states(checks.tuneup_checks(root, lambda cmd: (1, "", "boom")))
    assert all(broken[k] == "bad" for k in broken if k not in from_files), broken
    health = states(checks.health_checks(root, lambda cmd: None, (500e9, 300e9)))
    assert health["services"] == health["updates"] == "bad", health
    empty = states(checks.tuneup_checks(DATA / "missing", lambda cmd: None))
    assert "ok" not in empty.values(), empty


def test_not_needed():
    root, data, _, _, _ = load("done")
    gone = {"code": 4, "out": "not-found\n"}
    changed = dict(data)
    for unit in ("ModemManager", "iio-sensor-proxy", "e2scrub_reap", "ollama"):
        changed["systemctl is-enabled %s.service" % unit] = gone
    changed["systemctl is-enabled ollama.service"] = {
        "code": 1, "err": "Failed to get unit file state: "
                          "No such file or directory\n"}
    found = states(checks.tuneup_checks(root, checks.fake_runner(changed)))
    for key in ("modemmanager", "iio", "e2scrub", "ollama"):
        assert found[key] == "off", found
    # a disk that is not spinning needs no BFQ
    assert checks.row("bfq", "", "", lambda: ("off", ""))["state"] == "off"


def test_health():
    root, _, runner, usage, now = load("done")
    rows = checks.health_checks(root, runner, usage, now)
    assert all(r["state"] == "ok" for r in rows), rows
    assert "2026-12-05_01-05-28" in rows[2]["detail"], rows[2]
    assert "as of last refresh" in rows[4]["detail"]
    root, _, runner, usage, now = load("fresh")
    rows = checks.health_checks(root, runner, usage, now)
    assert all(r["state"] == "warn" for r in rows), rows
    assert "14 days old" in rows[2]["detail"], rows[2]
    assert rows[4]["detail"].startswith("3 waiting"), rows[4]


def main():
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for test in tests:
        test()
        print("pass:", test.__name__)
    print("all %d tests passed" % len(tests))


if __name__ == "__main__":
    main()
