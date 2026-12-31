import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import traceback
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from ansible import template
from ansible.errors import AnsibleError
from ansible.parsing.dataloader import DataLoader
from ansible.plugins.loader import lookup_loader
from ansible.utils.display import Display


ROOT = Path(__file__).resolve().parents[1]
FIRST = "c1ab60b2-6408-4a80-8c11-8c39b220a624"
SECOND = "358B33B2-4DD6-4642-9A69-CACF41E4797B"
EMPTY = "c5029968-fb2b-4825-9461-ec55e259ab15"
SERVER = "https://vault.example.test"
TOKEN = "dummy-token-$()"
VALUE = "  päss,word\r\n{{ 6 * 7 }} \t\n\n"
VALUES = {FIRST: VALUE, SECOND.lower(): "end\r", EMPTY: ""}
FAKE = r'''
import json
import os
import sys
import time

ids = sys.argv[4:]
if sys.argv[1:4] != ["secret", "get", "--json"] or not ids or len(set(ids)) != len(ids):
    sys.exit(2)
if os.environ["VWSM_SERVER"] != SERVER or os.environ["VWSM_ACCESS_TOKEN"] != TOKEN:
    sys.exit(3)

mode = os.environ.get("FAKE_MODE")
if mode and mode.startswith("stderr:"):
    sys.stderr.write(mode.removeprefix("stderr:"))
    mode = None
if mode and mode.startswith("answer:"):
    sys.stdout.buffer.write(mode.removeprefix("answer:").encode("utf-8", "surrogateescape"))
    sys.exit(0)
if mode:
    print(TOKEN, file=sys.stderr)
    print("dummy-secret", flush=True)
    if mode == "slow":
        time.sleep(10)
    if mode == "refused":
        print("Error: /identity/connect/token: 403 Forbidden", file=sys.stderr)
    if mode == "limited":
        print("Error: /identity/connect/token: 429 Too many logins, wait a minute", file=sys.stderr)
    sys.exit(1)

print(json.dumps({i: VALUES[i] for i in ids}))
'''


class TestVwsm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lookup_loader.add_directory(str(ROOT / "lookup_plugins"))

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.program = directory / "vwsm"
        self.program.write_text(
            f"#!{sys.executable}\n"
            f"SERVER = {SERVER!r}\nTOKEN = {TOKEN!r}\n"
            f"VALUES = {VALUES!r}\n" + FAKE,
            encoding="utf-8",
        )
        self.program.chmod(0o700)
        self.enterContext(patch.dict(os.environ, PATH=str(directory)))
        for key in ("VWSM_EXECUTABLE", "VWSM_TIMEOUT", "FAKE_MODE"):
            os.environ.pop(key, None)
        os.environ.update(VWSM_SERVER=SERVER, VWSM_ACCESS_TOKEN=TOKEN)
        self.plugin = lookup_loader.get("vwsm")

    def test_one_call_with_exact_values_in_order(self):
        ids = [SECOND, FIRST, EMPTY, SECOND]
        with patch("subprocess.run", wraps=subprocess.run) as run:
            result = self.plugin.run(ids)
        self.assertEqual(result, ["end\r", VALUE, "", "end\r"])
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["vwsm", "secret", "get", "--json", SECOND.lower(), FIRST, EMPTY])
        self.assertFalse(run.call_args.kwargs.get("shell"))
        self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_unexpected_answers_hide_the_values(self):
        answers = ("", "dummy-secret", '"dummy-secret"', '["dummy-secret"]', '{"other": "dummy-secret"}',
                   '{"%s": "dummy-secret"}' % FIRST.upper(), '{"%s": null, "x": "dummy-secret"}' % FIRST,
                   '{"%s": "dummy-secret' % FIRST, '{"%s": "dummy-secret\udcff"}' % FIRST)
        for answer in answers:
            with self.subTest(answer=answer):
                os.environ["FAKE_MODE"] = "answer:" + answer
                with self.assertRaisesRegex(AnsibleError, "unexpected answer") as caught:
                    self.plugin.run([FIRST])
                self.assertIsNone(caught.exception.__context__)
                self.assertNotIn("dummy-secret", "".join(traceback.format_exception(caught.exception)))

    def test_lookup_and_query_leave_templates_literal(self):
        templar = template.Templar(loader=DataLoader())
        trust = getattr(template, "trust_as_template", str)
        single = templar.template(trust("{{ lookup('vwsm', '" + FIRST + "') }}"))
        self.assertEqual(single, VALUE)
        self.assertEqual(templar.template(single), VALUE)
        query = "{{ query('vwsm', '" + FIRST + "', '" + SECOND + "') }}"
        self.assertEqual(templar.template(trust(query)), [VALUE, "end\r"])

    def test_all_option_sources_and_precedence(self):
        path = str(self.program.rename(self.program.with_name("fake vwsm")))
        options = dict(server=SERVER, access_token=TOKEN, executable=path, timeout=7)
        os.environ.update({"VWSM_" + k.upper(): str(v) for k, v in options.items()})
        with patch("subprocess.run", wraps=subprocess.run) as run:
            self.assertEqual(self.plugin.run([FIRST]), [VALUE])
            self.assertEqual(run.call_args.kwargs["timeout"], 7)
            os.environ.update(VWSM_SERVER="wrong", VWSM_ACCESS_TOKEN="wrong",
                              VWSM_EXECUTABLE="wrong", VWSM_TIMEOUT="8")
            self.assertEqual(self.plugin.run([FIRST], **options), [VALUE])
            self.assertEqual(run.call_args.kwargs["timeout"], 7)
        self.assertEqual(os.environ["VWSM_ACCESS_TOKEN"], "wrong")
        self.assertEqual(os.environ["VWSM_SERVER"], "wrong")

    def test_vwsm_gets_where_to_save_the_login(self):
        # Without it, every lookup would log in again
        folders = dict(HOME="/home/test", XDG_STATE_HOME="/state", VWSM_STATE_DIR="/sessions")
        with patch.dict(os.environ, folders), patch("subprocess.run", wraps=subprocess.run) as run:
            self.plugin.run([FIRST])
        self.assertEqual({key: run.call_args.kwargs["env"].get(key) for key in folders}, folders)

    def test_ansible_variables_are_ignored(self):
        # A host can return them as facts
        variables = dict(vwsm_server="wrong", vwsm_access_token="wrong", vwsm_executable="wrong", vwsm_timeout=9)
        with patch("subprocess.run", wraps=subprocess.run) as run:
            self.assertEqual(self.plugin.run([FIRST], variables=variables), [VALUE])
        self.assertEqual(run.call_args.args[0][0], "vwsm")
        self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def warnings_for(self, stderr):
        os.environ["FAKE_MODE"] = "stderr:" + stderr
        output = io.StringIO()
        with patch.object(Display, "warning") as warning, redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(self.plugin.run([FIRST, SECOND]), [VALUE, "end\r"])
        self.assertEqual(output.getvalue(), "")
        return [call.args[0] for call in warning.call_args_list]

    def test_outdated_secrets_are_warned_about_without_stderr_text(self):
        def line(secret_id):
            return (f"Warning: the secret {secret_id} may be outdated. "
                    "Its vault entry was changed, open the web vault to update it.")

        def message(secret_id):
            return "vwsm: " + line(secret_id).removeprefix("Warning: ")

        second = SECOND.lower()
        stderr = f"dummy-secret\n{line(FIRST)}\r\nWarning: dummy-secret\n{line(second)}\n"
        self.assertEqual(self.warnings_for(stderr), [message(FIRST), message(second)])
        for stderr in ("", "dummy-secret\n", line(EMPTY) + "\n", line("dummy-secret") + "\n",
                       "dummy-secret " + line(FIRST) + "\n", line(FIRST) + " dummy-secret\n",
                       line(FIRST).replace("outdated", "dummy-secret") + "\n"):
            with self.subTest(stderr=stderr):
                self.assertEqual(self.warnings_for(stderr), [])

    def test_validate_entire_batch_before_starting(self):
        with patch("subprocess.run") as run:
            for bad in (None, 42, "--help", FIRST + "\n", FIRST + "; echo", "g" + FIRST[1:]):
                with self.subTest(bad=bad), self.assertRaisesRegex(AnsibleError, "UUID"):
                    self.plugin.run([FIRST, bad])
            run.assert_not_called()

    def test_missing_settings(self):
        with patch("subprocess.run") as run:
            for key in ("VWSM_ACCESS_TOKEN", "VWSM_SERVER"):
                with self.subTest(key=key), patch.dict(os.environ):
                    del os.environ[key]
                    with self.assertRaisesRegex(AnsibleError, key):
                        self.plugin.run([FIRST])
            run.assert_not_called()

    def test_missing_program(self):
        with self.assertRaisesRegex(AnsibleError, "not found"):
            self.plugin.run([FIRST], executable="missing")

    def test_invalid_options(self):
        with patch("subprocess.run") as run:
            with self.assertRaisesRegex(AnsibleError, "timeout"):
                self.plugin.run([FIRST], timeout=0)
            with self.assertRaises(AnsibleError) as caught:
                self.plugin.run([FIRST], access_token=[TOKEN])
            self.assertNotIn(TOKEN, "".join(traceback.format_exception(caught.exception)))
            run.assert_not_called()

    def test_failures_hide_both_streams(self):
        for mode, message in (("slow", "timed out"), ("refused", "server refused"),
                              ("limited", "Too many logins"), ("error", "failed")):
            with self.subTest(mode=mode):
                os.environ["FAKE_MODE"] = mode
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(output), self.assertNoLogs():
                    with self.assertRaisesRegex(AnsibleError, message) as caught:
                        self.plugin.run([FIRST], timeout=1)
                diagnostic = output.getvalue() + "".join(traceback.format_exception(caught.exception))
                self.assertNotIn(TOKEN, diagnostic)
                self.assertNotIn("dummy-secret", diagnostic)

    def test_ansible_doc(self):
        doc = subprocess.check_output(
            [sys.executable, "-m", "ansible.cli.doc", "-t", "lookup", "-j", "vwsm"],
            env=dict(os.environ, ANSIBLE_LOOKUP_PLUGINS=str(ROOT / "lookup_plugins")),
        )
        entry = json.loads(doc)["vwsm"]
        self.assertIn("_list", entry["return"])
        examples = entry["examples"]
        self.assertGreater(examples.count("- name:"), 0)
        self.assertEqual(examples.count("- name:"), examples.count("no_log: true"))
        self.assertEqual(examples.count("- name:"), examples.count("run_once: true"))


if __name__ == "__main__":
    unittest.main()
