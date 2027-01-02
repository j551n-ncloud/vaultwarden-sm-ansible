import io
import json
import os
from pathlib import Path
import re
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
UNICODE = "Gr\u00fc\u00dfe \u4e16\u754c \U0001F511\nsecond line\r\n\u2028end"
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
if os.environ.get("VWSM_CA_FILE") != os.environ.get("FAKE_CA_FILE"):
    sys.exit(4)
if mode == "unicode":
    sys.stdout.buffer.write(json.dumps({ids[0]: UNICODE}, ensure_ascii=False).encode("utf-8"))
    sys.exit(0)
if mode and mode.startswith("fail:"):
    # The streams of a failed vwsm can have anything in them
    print(TOKEN, "dummy-secret", flush=True)
    sys.stderr.write(f"Warning: dummy-secret {TOKEN}\n{mode.removeprefix('fail:')}\n")
    sys.exit(1)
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
        lookup_loader.add_directory(str(ROOT / "plugins" / "lookup"))

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.program = directory / "vwsm"
        self.program.write_text(
            f"#!{sys.executable}\n"
            f"SERVER = {SERVER!r}\nTOKEN = {TOKEN!r}\n"
            f"VALUES = {VALUES!r}\nUNICODE = {UNICODE!a}\n" + FAKE,
            encoding="utf-8",
        )
        self.program.chmod(0o700)
        self.enterContext(patch.dict(os.environ, PATH=str(directory)))
        for key in ("VWSM_EXECUTABLE", "VWSM_TIMEOUT", "VWSM_CA_FILE", "FAKE_MODE", "FAKE_CA_FILE"):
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
                self.assertNotIn(TOKEN, "".join(traceback.format_exception(caught.exception)))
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

    def fail_with(self, mode, **options):
        """The message of the error, after it was checked that nothing secret is in it or printed."""
        os.environ["FAKE_MODE"] = mode
        output = io.StringIO()
        with patch.object(Display, "warning") as warning, redirect_stdout(output), redirect_stderr(output), \
                self.assertNoLogs():
            with self.assertRaises(AnsibleError) as caught:
                self.plugin.run([FIRST], **options)
        warning.assert_not_called()
        self.assertIsNone(caught.exception.__context__)
        diagnostic = output.getvalue() + "".join(traceback.format_exception(caught.exception))
        self.assertNotIn(TOKEN, diagnostic)
        self.assertNotIn("dummy-secret", diagnostic)
        return str(caught.exception)

    # The lines of vwsm 0.2.0, seen against a local server which failed in each way
    def test_outages(self):
        texts = ["io: Connection refused (os error 61)", "io: Connection refused (os error 111)",
                 "io: Connection reset by peer (os error 104)", "io: Connection timed out (os error 110)",
                 "io: No route to host (os error 113)", "io: Network is unreachable (os error 101)",
                 "io: Network is down (os error 100)", "io: Host is down (os error 112)", "io: Peer disconnected",
                 "timeout: global", "timeout: connect"]
        texts += [f"/identity/connect/token: {status} no message" for status in (502, 503, 504)]
        texts.append(f"/api/secrets/{FIRST}: 503 no message")
        for text in texts:
            with self.subTest(text=text):
                message = self.fail_with("fail:Error: " + text)
                self.assertIn("vwsm failed to read the secrets: the server is not reachable", message)

    def test_refusals(self):
        for status, text in ((400, "/identity/connect/token: 400 invalid_client"),
                             (401, "/identity/connect/token: 401 no message"),
                             (403, f"/api/secrets/{FIRST}: 403 io: Connection refused"),
                             (404, f"/api/secrets/{FIRST}: 404 see /alive: 503 dummy-secret")):
            with self.subTest(text=text):
                message = self.fail_with("fail:Error: " + text)
                self.assertIn(f"The server refused the vwsm request (HTTP {status})", message)
                self.assertNotIn("not reachable", message)

    def test_login_limit(self):
        message = self.fail_with("fail:Error: /identity/connect/token: 429 Too many logins, wait a minute and try again")
        self.assertIn("Too many logins", message)
        self.assertNotIn("not reachable", message)

    def test_other_failures_are_not_outages(self):
        for text, hint in (
            ("Error: io: failed to lookup address information: Name or service not known", "does not resolve"),
            ("Error: io: invalid peer certificate: UnknownIssuer", "certificate"),
            ("Error: VWSM_CA_FILE: can't use /x: No such file or directory (os error 2)", "CA file"),
            ("Error: The server has to use https", "https"),
            ("Error: /identity/connect/token: 500 no message", "HTTP 500"),
            ("Error: /identity/connect/token: 302 no message", "HTTP 302"),
            ("Error: /identity/connect/token: 530 no message", "HTTP 530"),
            ("Error: The answer has no access_token", "Check the server"),
            ("Error: io: something new", "Check the server"),
            ("Warning: io: Connection refused", "Check the server"),
            ("Error: dummy-secret timeout: global", "Check the server"),
        ):
            with self.subTest(text=text):
                message = self.fail_with("fail:" + text)
                self.assertIn("vwsm failed to read the secrets. ", message)
                self.assertIn(hint, message)
                self.assertNotIn("not reachable", message)

    def test_own_timeout_is_an_outage(self):
        self.assertIn("vwsm timed out while reading the secrets: the server is not reachable",
                      self.fail_with("slow", timeout=1))

    def test_program_which_cannot_start(self):
        self.program.chmod(0o600)
        self.assertIn("Cannot run vwsm", self.fail_with(""))
        self.program.chmod(0o700)
        self.assertIn("Cannot run vwsm", self.fail_with("", access_token=TOKEN + "\0"))

    def test_ca_file(self):
        for value in ("/etc/ssl/option.pem", "/etc/ssl/environment.pem"):
            os.environ["FAKE_CA_FILE"] = value
            with self.subTest(value=value):
                if value.endswith("option.pem"):
                    self.assertEqual(self.plugin.run([FIRST], ca_file=value), [VALUE])
                    self.assertNotIn("VWSM_CA_FILE", os.environ)
                else:
                    os.environ["VWSM_CA_FILE"] = value
                    self.assertEqual(self.plugin.run([FIRST]), [VALUE])
        os.environ["FAKE_CA_FILE"] = "/etc/ssl/option.pem"
        self.assertEqual(self.plugin.run([FIRST], ca_file="/etc/ssl/option.pem"), [VALUE])

    def test_unicode_and_line_breaks(self):
        os.environ["FAKE_MODE"] = "unicode"
        # No locale which knows UTF-8, as in many jobs
        with patch.dict(os.environ, LANG="C", LC_ALL="C"):
            self.assertEqual(self.plugin.run([FIRST]), [UNICODE])

    def test_ansible_doc(self):
        doc = subprocess.check_output(
            [sys.executable, "-m", "ansible.cli.doc", "-t", "lookup", "-j", "vwsm"],
            env=dict(os.environ, ANSIBLE_LOOKUP_PLUGINS=str(ROOT / "plugins" / "lookup")),
        )
        entry = json.loads(doc)["vwsm"]
        self.assertIn("_raw", entry["return"])
        self.assertEqual(set(entry["doc"]["options"]),
                         {"_terms", "server", "access_token", "ca_file", "executable", "timeout"})
        examples = entry["examples"]
        self.assertGreater(examples.count("- name:"), 0)
        self.assertEqual(examples.count("- name:"), examples.count("no_log: true"))
        self.assertEqual(examples.count("- name:"), examples.count("run_once: true"))


PLAYBOOK = r"""
- hosts: localhost
  gather_facts: false
  vars:
    ids: ["FIRST", "SECOND"]
  tasks:
    - name: Read with query and lookup
      ansible.builtin.set_fact:
        both: "{{ query('j551n.vaultwarden_sm.vwsm', *ids) }}"
        one: "{{ lookup('j551n.vaultwarden_sm.vwsm', ids[1]) }}"
      run_once: true
      no_log: true

    - name: The values are exact
      ansible.builtin.assert:
        that:
          - both == [lookup('ansible.builtin.env', 'WANTED') | from_json, 'end\r']
          - one == 'end\r'
        quiet: true
      no_log: true

    - name: Tell an outage from a refusal
      block:
        - name: Read with a token from a variable
          ansible.builtin.set_fact:
            unused: "{{ lookup('j551n.vaultwarden_sm.vwsm', 'FAILS', access_token=token) }}"
          vars:
            token: "{{ lookup('ansible.builtin.env', 'VWSM_ACCESS_TOKEN') }}"
          no_log: true
      rescue:
        - name: Show the class of the failure
          ansible.builtin.debug:
            msg: "outage={{ ansible_failed_result.msg is search('the server is not reachable') }}"
"""


class TestCollection(unittest.TestCase):
    """Installed with ansible-galaxy into an empty folder, then used by its full name."""

    @classmethod
    def setUpClass(cls):
        cls.directory = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.env = {k: v for k, v in os.environ.items() if not k.startswith(("ANSIBLE_", "VWSM_"))}
        cls.env.update(ANSIBLE_HOME=str(cls.directory / "home"), ANSIBLE_LOCAL_TEMP=str(cls.directory / "tmp"),
                       ANSIBLE_COLLECTIONS_PATH=str(cls.directory / "collections"), ANSIBLE_NOCOLOR="1")
        cls.cli("galaxy", "collection", "build", str(ROOT), "--output-path", str(cls.directory))
        archive, = cls.directory.glob("j551n-vaultwarden_sm-*.tar.gz")
        cls.cli("galaxy", "collection", "install", str(archive), "-p", str(cls.directory / "collections"))

    @classmethod
    def cli(cls, name, *args, **env):
        result = subprocess.run([sys.executable, "-m", "ansible.cli." + name, *args], cwd=cls.directory,
                                env=dict(cls.env, **env), capture_output=True, text=True, timeout=120, check=False)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        return result.stdout + result.stderr

    def test_installed_files(self):
        installed = self.directory / "collections/ansible_collections/j551n/vaultwarden_sm"
        for name in ("plugins/lookup/vwsm.py", "meta/runtime.yml", "README.md", "LICENSE", "SECURITY.md"):
            self.assertTrue((installed / name).is_file(), name)
        for name in ("lookup_plugins", ".github", ".git"):
            self.assertFalse((installed / name).exists(), name)

    def test_ansible_doc_by_full_name(self):
        self.assertIn("ca_file", self.cli("doc", "-t", "lookup", "j551n.vaultwarden_sm.vwsm"))

    def test_documented_check_refuses_empty_values_and_line_breaks(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        examples = (ROOT / "plugins/lookup/vwsm.py").read_text(encoding="utf-8")
        tasks = [next(b for b in re.findall(r"```yaml\n(.*?)```", readme, re.S) if "ansible.builtin.assert" in b),
                 "- name:" + re.search(r'EXAMPLES = r\"""(.*?)\"""', examples, re.S)[1].split("- name:")[-1]]
        playbook = self.directory / "check.yml"
        for task in tasks:
            playbook.write_text("- hosts: localhost\n  gather_facts: false\n  tasks:\n"
                                + "".join("    " + line for line in task.splitlines(True)), encoding="utf-8")
            for value, good in (("ok value", True), ("", False), ("a\nb", False), ("a\rb", False),
                                ("a\r\nb", False)):
                with self.subTest(value=value, task=task[:40]):
                    result = subprocess.run(
                        [sys.executable, "-m", "ansible.cli.playbook", "-i", "localhost,", "-c", "local",
                         str(playbook), "-e", json.dumps({"credentials": [value]})],
                        env=self.env, capture_output=True, text=True, timeout=120, check=False)
                    self.assertEqual(result.returncode == 0, good, result.stdout + result.stderr)

    def test_playbook(self):
        program = self.directory / "vwsm"
        program.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                           f"VALUES = {VALUES!a}\n"
                           f"if {EMPTY!r} in sys.argv:\n"
                           "    sys.exit(os.environ['FAKE_MODE'] + '\\ndummy-secret ' + os.environ['VWSM_ACCESS_TOKEN'])\n"
                           "print(json.dumps({i: VALUES[i] for i in sys.argv[4:]}))\n", encoding="utf-8")
        program.chmod(0o700)
        playbook = self.directory / "play.yml"
        playbook.write_text(PLAYBOOK.replace("FIRST", FIRST).replace("SECOND", SECOND).replace("FAILS", EMPTY), encoding="utf-8")
        for mode, outage in (("Error: io: Connection refused", "True"), ("Error: /x: 403 no", "False")):
            with self.subTest(mode=mode):
                output = self.cli("playbook", "-i", "localhost,", "-c", "local", "-vvv", str(playbook),
                                  VWSM_EXECUTABLE=str(program), VWSM_SERVER=SERVER, VWSM_ACCESS_TOKEN=TOKEN,
                                  FAKE_MODE=mode, WANTED=json.dumps(VALUE))
                self.assertIn("outage=" + outage, output)
                self.assertNotIn(TOKEN, output)
                self.assertNotIn("dummy-secret", output)
                self.assertNotIn("p\u00e4ss", output)


if __name__ == "__main__":
    unittest.main()
