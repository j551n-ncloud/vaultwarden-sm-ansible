"""Read Vaultwarden secrets on the Ansible controller with vwsm."""

import json
import os
import re
import subprocess

from ansible.errors import AnsibleError
from ansible.plugins.lookup import LookupBase
from ansible.utils.display import Display
from ansible.utils.unsafe_proxy import wrap_var


DOCUMENTATION = """
name: vwsm
short_description: Read secret values with vwsm
description:
  - Run C(vwsm secret get --json) on the controller once for each lookup, with all UUIDs.
  - Each lookup is one login, which counts against the login rate limit of the server.
  - Ansible evaluates a lookup in a variable each time the variable is used, so read the secrets once with C(set_fact).
  - Use C(query) or C(wantlist=True) to keep multiple values separate.
  - Set C(no_log) on every task that uses the values.
  - Shows a warning if the value of a secret may be outdated, because its connected vault entry was changed.
options:
  _terms:
    description: One or more secret UUIDs in standard hyphenated form.
    required: true
  server:
    description: Required Vaultwarden server URL.
    type: str
    env:
      - name: VWSM_SERVER
    vars:
      - name: vwsm_server
  access_token:
    description: Required machine account access token.
    type: str
    no_log: true
    env:
      - name: VWSM_ACCESS_TOKEN
    vars:
      - name: vwsm_access_token
  executable:
    description: Program name or path on the controller.
    type: str
    default: vwsm
    env:
      - name: VWSM_EXECUTABLE
    vars:
      - name: vwsm_executable
  timeout:
    description: Maximum time in whole seconds for each lookup.
    type: int
    default: 30
    env:
      - name: VWSM_TIMEOUT
    vars:
      - name: vwsm_timeout
"""

EXAMPLES = """
- name: Read one database password
  ansible.builtin.set_fact:
    db_password: "{{ lookup('vwsm', 'c1ab60b2-6408-4a80-8c11-8c39b220a624') }}"
  run_once: true
  no_log: true

- name: Read two secrets in order
  ansible.builtin.set_fact:
    credentials: "{{ query('vwsm', username_id, password_id, timeout=10) }}"
  run_once: true
  no_log: true
"""

RETURN = """
_list:
  description: Secret values in the order of the requested UUIDs.
  type: list
  elements: str
"""


UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
# The whole line, as vwsm writes it.
OUTDATED = re.compile(
    rb"^Warning: the secret ([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}) may be outdated\. "
    rb"Its vault entry was changed, open the web vault to update it\.\r?$",
    re.MULTILINE,
)


class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        if not terms or any(not isinstance(t, str) or not UUID.fullmatch(t) for t in terms):
            raise AnsibleError("vwsm requires one or more secret IDs in UUID format.")

        try:
            self.set_options(var_options=variables, direct=kwargs)
        except AnsibleError:
            # Ansible can include malformed option values in the exception chain.
            raise AnsibleError("Invalid vwsm options. Check the settings and their types.") from None

        server = self.get_option("server")
        token = self.get_option("access_token")
        executable = self.get_option("executable")
        timeout = self.get_option("timeout")
        if not server or not server.strip():
            raise AnsibleError("Missing vwsm server. Set VWSM_SERVER or server.")
        if not token or not token.strip():
            raise AnsibleError("Missing vwsm access token. Set VWSM_ACCESS_TOKEN or access_token.")
        if timeout <= 0:
            raise AnsibleError("vwsm timeout must be a positive number of seconds.")

        env = dict(os.environ, VWSM_SERVER=server, VWSM_ACCESS_TOKEN=token)
        # vwsm answers with lower case IDs.
        ids = [term.lower() for term in terms]
        values = _get_secrets(executable, list(dict.fromkeys(ids)), env, timeout)
        return [values[i] for i in ids]


def _get_secrets(executable, ids, env, timeout):
    try:
        result = subprocess.run(
            [executable, "secret", "get", "--json", *ids],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            shell=False,
        )
    except FileNotFoundError:
        raise AnsibleError("vwsm program not found. Check PATH or executable.") from None
    except subprocess.TimeoutExpired:
        raise AnsibleError("vwsm timed out while reading the secrets.") from None
    except (OSError, ValueError):
        raise AnsibleError("Cannot run vwsm. Check the executable and environment.") from None

    # Both streams can contain credentials. Never include either in an error.
    if result.returncode:
        # vwsm reports HTTP errors as "<path>: <status> <message>".
        status = re.search(rb"/[^:\s]+: (4[0-9]{2})\b", result.stderr)
        if status and status[1] == b"429":
            raise AnsibleError("Too many logins with vwsm. Wait a minute, and read the secrets only once in each play.")
        if status:
            raise AnsibleError("The server refused the vwsm request. Check the token and project access.")
        raise AnsibleError("vwsm failed to read the secrets. Check the server and access token.")

    # The exception of the parser has the values in it, so it must not be the context of the error below.
    try:
        values = json.loads(result.stdout)
    except ValueError:
        values = None
    if not isinstance(values, dict) or any(not isinstance(values.get(i), str) for i in ids):
        raise AnsibleError("vwsm returned an unexpected answer. Check that its version supports --json.")
    # Only the ID comes from stderr, and only one which was asked for.
    for match in OUTDATED.finditer(result.stderr):
        secret_id = match[1].decode("ascii")
        if secret_id in ids:
            Display().warning(
                f"vwsm: the secret {secret_id} may be outdated. "
                "Its vault entry was changed, open the web vault to update it."
            )
    return {i: wrap_var(values[i]) for i in ids}
