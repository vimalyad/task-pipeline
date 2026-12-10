"""Tests for deploy/bluegreen/pipeline-live without root and without mounting anything.

The helper's logic runs against a temporary layout with a fake mountinfo file and a fake runner that records the mount
commands (and edits the fake mountinfo as mount and umount would). The installed script itself is only run with
arguments it must reject, or as a normal user, where it stops before doing anything.
Run: python3 deploy/tests/test_pipeline_live.py
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "..", "bluegreen", "pipeline-live")


def load_helper():
    loader = importlib.machinery.SourceFileLoader("pipeline_live", HELPER)
    spec = importlib.util.spec_from_loader("pipeline_live", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


pl = load_helper()


class FakeMounts:
    """Records commands; bind mounts add a mountinfo line, umount -l removes the last one for that path (and below).
    Binding a slot on the live path also makes the slot's empty data folder appear there, as the real bind would."""

    def __init__(self, path, live):
        self.path = path
        self.live = live
        self.log = []
        self.points = []
        self.fail_on = None
        self._write()

    def _write(self):
        with open(self.path, "w") as f:
            for i, p in enumerate(self.points):
                f.write("%d 1 0:1 / %s rw shared:1 - ext4 /dev/root rw\n" % (100 + i, p.replace(" ", "\\040")))

    def run(self, cmd):
        self.log.append(cmd)
        if self.fail_on and self.fail_on in cmd:
            raise pl.Refused("fake failure of %s" % " ".join(cmd))
        if cmd[0] == pl.UMOUNT:
            target = cmd[-1]
            for i in range(len(self.points) - 1, -1, -1):
                if self.points[i] == target:
                    del self.points[i]
                    break
            self.points = [p for p in self.points if not p.startswith(target + "/")]
            if target == self.live and target not in self.points and os.path.isdir(os.path.join(target, "data")):
                os.rmdir(os.path.join(target, "data"))
        elif cmd[1] == "--bind":
            self.points.append(cmd[3])
            if cmd[3] == self.live:
                os.makedirs(os.path.join(self.live, "data"), exist_ok=True)
        self._write()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = os.path.realpath(self.tmp.name)
        self.layout = pl.Layout(live=os.path.join(root, "pipeline"), deploy=os.path.join(root, "pipeline-deploy"),
                                data=os.path.join(root, "pipeline-data"), mountinfo=os.path.join(root, "mountinfo"))
        os.makedirs(self.layout.live)
        os.makedirs(self.layout.data)
        for c in pl.COLOURS:
            os.makedirs(os.path.join(self.layout.deploy, c, ".git"))
            os.makedirs(os.path.join(self.layout.deploy, c, "data"))
        self.fake = FakeMounts(self.layout.mountinfo, self.layout.live)
        self.checked = []

    def tearDown(self):
        self.tmp.cleanup()

    def check_ok(self, layout, colour):
        self.checked.append(colour)
        return True

    def main(self, *argv, euid=0, check=None):
        self.out, self.err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.err):
            return pl.main(list(argv), layout=self.layout, run=self.fake.run, check=check or self.check_ok, euid=euid)

    def live_file(self):
        with open(os.path.join(self.layout.deploy, "LIVE")) as f:
            return f.read()


class Arguments(Base):
    def test_accepts_only_the_four_commands_and_two_colours(self):
        self.assertEqual(pl.parse(["mount"]), ("mount", None))
        self.assertEqual(pl.parse(["status"]), ("status", None))
        self.assertEqual(pl.parse(["umount"]), ("umount", None))
        self.assertEqual(pl.parse(["switch", "blue"]), ("switch", "blue"))
        self.assertEqual(pl.parse(["switch", "green"]), ("switch", "green"))

    def test_rejects_everything_else(self):
        bad = [[], [""], ["switch"], ["switch", "red"], ["switch", "Blue"], ["switch", "blue "], ["switch", "../blue"],
               ["switch", "/home/coder/pipeline-deploy/blue"], ["switch", "blue", "green"], ["switch", "blue", "--force"],
               ["mount", "blue"], ["mount", "/tmp/x"], ["umount", "/home/coder/pipeline"], ["status", "-v"],
               ["--prefix", "/tmp", "switch", "blue"], ["exec", "sh"], ["SWITCH", "blue"]]
        for argv in bad:
            with self.subTest(argv=argv):
                with self.assertRaises(pl.Refused):
                    pl.parse(argv)
                self.assertEqual(self.main(*argv), 2)
        self.assertEqual(self.fake.log, [])

    def test_bad_arguments_are_rejected_before_the_root_check(self):
        self.assertEqual(self.main("switch", "red", euid=1000), 2)
        self.assertEqual(self.main("switch", "blue", euid=1000), 1)
        self.assertEqual(self.fake.log, [])

    def test_slot_dir_refuses_other_colours(self):
        with self.assertRaises(pl.Refused):
            pl.slot_dir(self.layout, "purple")


class Switching(Base):
    def test_switch_mounts_the_slot_read_only_then_the_data(self):
        self.assertEqual(self.main("switch", "blue"), 0)
        L = self.layout
        self.assertEqual(self.fake.log, [
            [pl.MOUNT, "--bind", os.path.join(L.deploy, "blue"), L.live],
            [pl.MOUNT, "--make-private", L.live],
            [pl.MOUNT, "-o", "remount,bind,ro,nosuid,nodev", L.live],
            [pl.MOUNT, "--bind", L.data, os.path.join(L.live, "data")],
            [pl.MOUNT, "--make-private", os.path.join(L.live, "data")],
        ])
        self.assertEqual(self.live_file(), "blue\n")
        self.assertEqual(self.checked, ["blue"])

    def test_switch_lazily_unmounts_the_old_view_first(self):
        self.main("switch", "blue")
        self.fake.log.clear()
        self.assertEqual(self.main("switch", "green"), 0)
        L = self.layout
        self.assertEqual(self.fake.log[:2], [[pl.UMOUNT, "-l", os.path.join(L.live, "data")], [pl.UMOUNT, "-l", L.live]])
        self.assertEqual(self.fake.log[2], [pl.MOUNT, "--bind", os.path.join(L.deploy, "green"), L.live])
        self.assertEqual(self.live_file(), "green\n")

    def test_stacked_mounts_are_all_removed(self):
        self.fake.points = [self.layout.live, self.layout.live, self.layout.live]
        self.fake._write()
        self.assertEqual(self.main("umount"), 0)
        self.assertEqual(self.fake.log, [[pl.UMOUNT, "-l", self.layout.live]] * 3)

    def test_failed_check_leaves_live_file_alone(self):
        self.main("switch", "blue")
        self.assertEqual(self.main("switch", "green", check=lambda layout, colour: False), 1)
        self.assertEqual(self.live_file(), "blue\n")

    def test_failed_mount_leaves_live_file_alone(self):
        self.main("switch", "blue")
        self.fake.fail_on = "--make-private"
        self.assertEqual(self.main("switch", "green"), 1)
        self.assertEqual(self.live_file(), "blue\n")

    def test_refuses_a_symlinked_slot(self):
        green = os.path.join(self.layout.deploy, "green")
        os.rename(green, green + "-real")
        os.symlink(green + "-real", green)
        self.assertEqual(self.main("switch", "green"), 1)
        self.assertEqual(self.fake.log, [])

    def test_refuses_a_symlinked_data_mount_point(self):
        data = os.path.join(self.layout.deploy, "blue", "data")
        os.rmdir(data)
        os.symlink("/etc", data)
        self.assertEqual(self.main("switch", "blue"), 1)
        self.assertIn("symlink", self.err.getvalue())
        self.assertEqual(self.fake.log, [])

    def test_refuses_a_slot_whose_data_folder_is_not_empty(self):
        with open(os.path.join(self.layout.deploy, "green", "data", "stray"), "w") as f:
            f.write("x")
        self.assertEqual(self.main("switch", "green"), 1)
        self.assertEqual(self.fake.log, [])

    def test_refuses_a_slot_that_is_not_a_checkout(self):
        os.rmdir(os.path.join(self.layout.deploy, "green", ".git"))
        self.assertEqual(self.main("switch", "green"), 1)

    def test_refuses_a_non_empty_live_mount_point(self):
        with open(os.path.join(self.layout.live, "stray"), "w") as f:
            f.write("x")
        self.assertEqual(self.main("switch", "blue"), 1)
        self.assertEqual(self.fake.log, [])

    def test_refuses_a_symlinked_live_path_or_data_folder(self):
        real = self.layout.data + "-real"
        os.rename(self.layout.data, real)
        os.symlink(real, self.layout.data)
        self.assertEqual(self.main("switch", "blue"), 1)
        self.assertEqual(self.fake.log, [])

    def test_missing_slot(self):
        os.rename(os.path.join(self.layout.deploy, "green"), os.path.join(self.layout.deploy, "elsewhere"))
        self.assertEqual(self.main("switch", "green"), 1)


class BootAndStatus(Base):
    def write_live(self, text):
        with open(os.path.join(self.layout.deploy, "LIVE"), "w") as f:
            f.write(text)

    def test_mount_uses_the_live_file(self):
        self.write_live("green\n")
        self.assertEqual(self.main("mount", check=lambda layout, colour: self.fake.log != []), 0)
        self.assertEqual(self.fake.log[0], [pl.MOUNT, "--bind", os.path.join(self.layout.deploy, "green"), self.layout.live])
        self.assertEqual(self.live_file(), "green\n")

    def test_mount_does_nothing_when_already_mounted(self):
        self.write_live("blue")
        self.assertEqual(self.main("mount"), 0)
        self.assertEqual(self.fake.log, [])

    def test_mount_refuses_a_bad_live_file(self):
        for text in ("red\n", "", "blue green", "../../etc\n", "/home/coder/pipeline-deploy/blue"):
            with self.subTest(text=text):
                self.write_live(text)
                self.assertEqual(self.main("mount", check=lambda layout, colour: False), 1)
        self.assertEqual(self.fake.log, [])

    def test_mount_refuses_a_symlinked_live_file(self):
        target = os.path.join(self.layout.deploy, "elsewhere")
        with open(target, "w") as f:
            f.write("blue\n")
        os.symlink(target, os.path.join(self.layout.deploy, "LIVE"))
        self.assertEqual(self.main("mount", check=lambda layout, colour: False), 1)
        self.assertEqual(self.fake.log, [])

    def test_status_needs_no_root_and_reports_nothing_mounted(self):
        self.write_live("blue\n")
        self.assertEqual(self.main("status", euid=1000), 3)

    def test_mountinfo_escapes(self):
        with open(self.layout.mountinfo, "w") as f:
            f.write("36 1 0:1 / /a\\040b rw - ext4 /dev/root rw\n")
        self.assertEqual(pl.mount_points(self.layout), ["/a b"])


class InstalledScript(unittest.TestCase):
    """The real script, run as a normal user: it must reject bad arguments and stop at the root check."""

    def run_helper(self, *argv):
        return subprocess.run([sys.executable, "-I", HELPER] + list(argv), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True)

    @unittest.skipIf(os.geteuid() == 0, "never run the real helper as root in tests")
    def test_rejects_bad_arguments(self):
        for argv in (["switch", "red"], ["switch", "/tmp"], ["mount", "green"], ["umount", "/"], ["bogus"], []):
            with self.subTest(argv=argv):
                r = self.run_helper(*argv)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("usage", r.stderr)

    @unittest.skipIf(os.geteuid() == 0, "never run the real helper as root in tests")
    def test_valid_arguments_stop_at_the_root_check(self):
        for argv in (["switch", "blue"], ["switch", "green"], ["mount"], ["umount"]):
            with self.subTest(argv=argv):
                r = self.run_helper(*argv)
                self.assertEqual(r.returncode, 1)
                self.assertIn("must run as root", r.stderr)

    def test_paths_are_fixed(self):
        self.assertEqual(pl.LAYOUT.live, "/home/coder/pipeline")
        self.assertEqual(pl.LAYOUT.deploy, "/home/coder/pipeline-deploy")
        self.assertEqual(pl.LAYOUT.data, "/home/coder/pipeline-data")
        self.assertEqual(pl.LAYOUT.mountinfo, "/proc/self/mountinfo")
        with open(HELPER) as f:
            src = f.read()
        self.assertTrue(src.startswith("#!/usr/bin/python3 -I\n"))
        self.assertNotIn("os.environ", src)


if __name__ == "__main__":
    unittest.main(verbosity=1)
