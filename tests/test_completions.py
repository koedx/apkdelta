"""completions/fish/apd.fish against apd's argument parser, and (with fish 4.x) its behaviour.
Set APD_TEST_FISH to a fish binary if `fish` is not on PATH."""
import argparse, os, re, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import apd  # noqa: E402

COMPLETION = os.path.join(ROOT, "completions", "fish", "apd.fish")
FISH = os.environ.get("APD_TEST_FISH") or shutil.which("fish")


def parser_facts():
    """{verb: set of long options}, {alias: verb} from apd's parser; hidden options left out."""
    top = apd.top_parser()
    sub = next(a for a in top._actions if isinstance(a, argparse._SubParsersAction))
    opts, aliases = {}, {}
    for name, p in sub.choices.items():
        verb = p.get_default("cmd")
        if name != verb:
            aliases[name] = verb
            continue
        opts[verb] = {s[2:] for a in p._actions for s in a.option_strings
                      if s.startswith("--") and a.help is not argparse.SUPPRESS and s != "--help"}
    return opts, aliases


class Drift(unittest.TestCase):
    def setUp(self):
        with open(COMPLETION) as f:
            self.text = f.read()

    def test_verbs_offered(self):
        opts, _ = parser_facts()
        offered = set(re.findall(r"-n __fish_use_subcommand -a (\w+)", self.text))
        self.assertEqual(offered, set(opts))

    def test_aliases_mapped(self):
        _, aliases = parser_facts()
        mapped = {}
        for names, verb in re.findall(r"case ([\w ]+)\n\s+set t (\w+)", self.text):
            for n in names.split():
                if n != verb:
                    mapped[n] = verb
        self.assertEqual(mapped, aliases)

    def test_options_per_verb(self):
        opts, _ = parser_facts()
        found = {v: set() for v in opts}
        for verbs, opt in re.findall(r"-n '__apd_verb_is ([a-z ]+)' -l ([a-z-]+)", self.text):
            for v in verbs.split():
                found[v].add(opt)
        self.assertEqual(found, opts)

    def test_value_options_are_skipped_when_counting_words(self):
        line = re.search(r"contains -- \$t (.+)\n", self.text).group(1).split()
        valued = set()
        top = apd.top_parser()
        sub = next(a for a in top._actions if isinstance(a, argparse._SubParsersAction))
        for p in sub.choices.values():
            for a in p._actions:
                if a.option_strings and a.nargs != 0 and not isinstance(a, argparse._HelpAction):
                    valued.update(s for s in a.option_strings if s.startswith("--"))
        self.assertEqual(set(line), valued)


@unittest.skipUnless(FISH, "fish not found (set APD_TEST_FISH)")
class Behaviour(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for app in ("filen", "amvc"):
            open(os.path.join(self.tmp, f"{app}.toml"), "w").close()
        for tag, ok in (("apk-run9", True), ("v%2B1", True), ("partial", False)):
            d = os.path.join(self.tmp, "apks", "filen", tag)
            os.makedirs(d)
            open(os.path.join(d, "A.apk"), "w").close()
            if ok:
                open(os.path.join(d, "A.apk.sha256"), "w").close()

    def complete(self, line, completion=COMPLETION, env=None):
        script = f"source {completion}; complete -C {line!r}"
        env = {**os.environ, "APKDELTA_APPS": self.tmp, "APKDELTA_APKS": os.path.join(self.tmp, "apks"),
               **(env or {})}
        out = subprocess.run([FISH, "-N", "-c", script], capture_output=True, text=True, env=env, cwd=self.tmp)
        self.assertEqual(out.stderr, "")
        return [l.split("\t")[0] for l in out.stdout.splitlines()]

    def test_verbs(self):
        self.assertEqual(sorted(self.complete("apd ")), ["anchor", "check", "install", "list", "upgrade"])

    def test_apps_after_verbs_and_aliases(self):
        for line in ("apd check ", "apd c ", "apd up ", "apd u filen ", "apd a ", "apd list ", "apd ls ", "apd l "):
            self.assertEqual(sorted(self.complete(line)), ["amvc", "filen"], line)

    def test_install_offers_apps_and_patch_files_then_cached_tags(self):
        open(os.path.join(self.tmp, "x.apkpatch.age"), "w").close()
        first = self.complete("apd i ")
        self.assertIn("filen", first)
        self.assertIn("x.apkpatch.age", first)
        self.assertEqual(sorted(self.complete("apd install --serial X filen ")), ["apk-run9", "v+1"])

    def test_options_follow_the_verb(self):
        self.assertIn("--dry-run", self.complete("apd up --"))
        self.assertNotIn("--dry-run", self.complete("apd check --"))
        self.assertIn("--seed-apk", self.complete("apd i --"))

    def test_apps_dir_found_through_a_link(self):
        link = os.path.join(self.tmp, "apd.fish")
        os.symlink(COMPLETION, link)
        apps = sorted(f[:-5] for f in os.listdir(os.path.join(ROOT, "apps")) if f.endswith(".toml"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("APKDELTA_")}
        script = f"source {link}; complete -C 'apd check '"
        out = subprocess.run([FISH, "-N", "-c", script], capture_output=True, text=True, env=env, cwd=self.tmp)
        self.assertEqual(sorted(l.split("\t")[0] for l in out.stdout.splitlines()), apps)


if __name__ == "__main__":
    unittest.main()
