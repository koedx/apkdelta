"""bin/apd: the POSIX sh launcher found through a link on PATH."""
import os, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import apd  # noqa: E402

LAUNCHER = os.path.join(ROOT, "bin", "apd")


class Launcher(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        os.symlink(LAUNCHER, os.path.join(self.bin, "apd"))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("APKDELTA_")}
        self.env["PATH"] = self.bin + os.pathsep + self.env["PATH"]

    def run_apd(self, *args, env=None):
        return subprocess.run(["apd", *args], capture_output=True, text=True, cwd=self.tmp,
                              env={**self.env, **(env or {})})

    def test_found_through_a_link_on_path(self):
        out = self.run_apd("--version")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), f"apd {apd.APP_VERSION} ({apd.REVISION_DATE})")

    def test_passes_arguments_and_exit_code(self):
        out = self.run_apd("c", "--apps", self.tmp, "--dir", self.tmp)
        self.assertEqual(out.returncode, 2)          # no configured apps
        self.assertIn("no configured apps", out.stderr)

    def test_python_runs_isolated(self):
        out = self.run_apd("--version", env={"PYTHONPATH": "/nonexistent", "PYTHONSTARTUP": "/nonexistent"})
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_apkdelta_home_override(self):
        self.assertEqual(self.run_apd("--version", env={"APKDELTA_HOME": ROOT}).returncode, 0)
        out = self.run_apd("--version", env={"APKDELTA_HOME": self.tmp})
        self.assertEqual(out.returncode, 2)
        self.assertIn("set APKDELTA_HOME", out.stderr)

    def test_executable_bit_is_tracked(self):
        mode = subprocess.run(["git", "-C", ROOT, "ls-files", "-s", "bin/apd"], capture_output=True, text=True)
        if mode.stdout:
            self.assertTrue(mode.stdout.startswith("100755"), mode.stdout)


if __name__ == "__main__":
    unittest.main()
