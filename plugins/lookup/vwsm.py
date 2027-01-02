# GNU General Public License, version 3 (see LICENSE)
"""Read Vaultwarden secrets on the Ansible controller with vwsm."""

DOCUMENTATION = r"""
name: vwsm
author: j551n-ncloud (@j551n-ncloud)
version_added: "0.1.0"
short_description: Read secrets of a Vaultwarden fork with Secrets Manager
description:
  - Reads secrets with the C(vwsm) program on the Ansible controller.
  - This is for an unofficial fork of Vaultwarden. The official Vaultwarden has no Secrets Manager.
  - Runs C(vwsm secret get --json) once for each lookup, with all IDs.
  - Ansible evaluates a lookup in a variable each time the variable is used. Read the secrets once with C(set_fact).
  - Set C(no_log=true) on each task that uses the values.
  - Shows a warning if the value of a secret is possibly outdated, because its connected vault entry was changed.
  - Errors and warnings never contain a value or the access token.
  - The plugin ignores Ansible variables such as C(vwsm_server), because a managed host can set them as facts.
options:
  _terms:
    description:
      - One or more secret IDs (UUID with hyphens), as C(vwsm secret get) takes them.
    required: true
  server:
    description:
      - Address of the server, for example C(https://vault.example.com). Required.
    type: str
    env:
      - name: VWSM_SERVER
  access_token:
    description:
      - Access token of a machine account. Required.
      - Keep it in the environment, or pass a variable that comes from Ansible Vault.
      - Do not write it as text in a playbook.
    type: str
    env:
      - name: VWSM_ACCESS_TOKEN
  ca_file:
    description:
      - PEM file on the controller with the certificate of a private certificate authority.
      - C(vwsm) trusts it in addition to the public authorities.
    type: path
    env:
      - name: VWSM_CA_FILE
  executable:
    description:
      - Name or path of the C(vwsm) program on the controller.
    type: str
    default: vwsm
    env:
      - name: VWSM_EXECUTABLE
  timeout:
    description:
      - Maximum time in whole seconds for the whole lookup.
    type: int
    default: 30
    env:
      - name: VWSM_TIMEOUT
notes:
  - An outage is an error with the text C(the server is not reachable). The connection fails or takes too long,
    or the answer is HTTP 502, 503 or 504. A wrong port or a wrong proxy can look the same.
  - A refusal is an error with the text C(The server refused the vwsm request). The server answered with HTTP 4xx.
  - A login limit is an error with the text C(Too many logins).
  - All other failures have the text C(vwsm failed to read the secrets) without C(not reachable).
    Examples are a name that does not resolve and a certificate error.
  - The texts come from the output of C(vwsm) 0.2.0. A failure that the plugin does not know is not an outage.
"""

EXAMPLES = r"""
- name: Read one database password
  ansible.builtin.set_fact:
    db_password: "{{ lookup('j551n.vaultwarden_sm.vwsm', 'c1ab60b2-6408-4a80-8c11-8c39b220a624') }}"
  run_once: true
  no_log: true

- name: Read two secrets with one call, in the same sequence
  ansible.builtin.set_fact:
    credentials: "{{ query('j551n.vaultwarden_sm.vwsm', username_id, password_id) }}"
  run_once: true
  no_log: true

- name: Use a private certificate authority and a token from Ansible Vault
  ansible.builtin.set_fact:
    api_key: >-
      {{ lookup('j551n.vaultwarden_sm.vwsm', api_key_id, server='https://vault.example.com',
         access_token=vaulted_token, ca_file='/etc/ssl/example-ca.pem', timeout=20) }}
  run_once: true
  no_log: true

- name: Refuse empty values and line breaks before you write a .env file
  ansible.builtin.assert:
    that:
      - item | length > 0
      - "'\\n' not in item"
      - "'\\r' not in item"
    quiet: true
  loop: "{{ credentials }}"
  run_once: true
  no_log: true
"""

RETURN = r"""
_raw:
  description:
    - The values of the secrets, in the sequence of the IDs.
    - Values are not changed. They can be empty or contain line breaks.
  type: list
  elements: str
"""

import json
import os
import re
import subprocess

from ansible.errors import AnsibleError
from ansible.plugins.lookup import LookupBase
from ansible.utils.display import Display
from ansible.utils.unsafe_proxy import wrap_var


UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
# The whole line, as vwsm writes it.
OUTDATED = re.compile(
    rb"^Warning: the secret ([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}) may be outdated\. "
    rb"Its vault entry was changed, open the web vault to update it\.\r?$",
    re.MULTILINE,
)
# How vwsm 0.2.0 writes its errors: "Error: <path>: <status> <message>" for an answer, and the text of the HTTP library
# if there is none. Anything not listed here is not an outage.
STATUS = re.compile(rb"^Error: [^\n]*?/[^:\s]+: ([0-9]{3})\b", re.MULTILINE)
NO_CONNECTION = re.compile(
    rb"^Error: (?:timeout: |io: (?:Connection refused|Connection reset by peer|Connection timed out|Peer disconnected|"
    rb"No route to host|Network is unreachable|Network is down|Host is down)\b)",
    re.MULTILINE,
)
# What a reverse proxy answers for a server which isn't there
PROXY_DOWN = (502, 503, 504)
HINTS = (
    (rb"^Error: io: failed to lookup address information", "The name of the server does not resolve."),
    (rb"^Error: io: invalid peer certificate", "The certificate of the server is not trusted. Check server and ca_file."),
    (rb"^Error: VWSM_CA_FILE: ", "vwsm cannot use the CA file. Check ca_file."),
    (rb"^Error: The server has to use https", "The address of the server has to use https."),
)
FAILED = "vwsm failed to read the secrets"


def _failure(stderr):
    """The message for a failed vwsm. It is made of fixed texts and a status number only."""
    status = STATUS.search(stderr)
    status = int(status[1]) if status else None
    if status == 429:
        return "Too many logins with vwsm. Wait a minute, and read the secrets only once in each play."
    if status and 400 <= status < 500:
        return f"The server refused the vwsm request (HTTP {status}). Check the token, project access and secret IDs."
    if status in PROXY_DOWN:
        return f"{FAILED}: the server is not reachable (HTTP {status})."
    if status:
        return f"{FAILED}. The server answered with HTTP {status}."
    if NO_CONNECTION.search(stderr):
        return f"{FAILED}: the server is not reachable (no connection)."
    for pattern, hint in HINTS:
        if re.search(pattern, stderr, re.MULTILINE):
            return f"{FAILED}. {hint}"
    return f"{FAILED}. Check the server and access token."


class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        if not terms or any(not isinstance(t, str) or not UUID.fullmatch(t) for t in terms):
            raise AnsibleError("vwsm requires one or more secret IDs in UUID format.")

        try:
            # No Ansible variables: a host which was taken over could set them as facts, and so choose the program which
            # gets the token
            self.set_options(direct=kwargs)
        except AnsibleError:
            # Ansible can include malformed option values in the exception chain.
            raise AnsibleError("Invalid vwsm options. Check the settings and their types.") from None

        server = self.get_option("server")
        token = self.get_option("access_token")
        ca_file = self.get_option("ca_file")
        executable = self.get_option("executable")
        timeout = self.get_option("timeout")
        if not server or not server.strip():
            raise AnsibleError("Missing vwsm server. Set VWSM_SERVER or server.")
        if not token or not token.strip():
            raise AnsibleError("Missing vwsm access token. Set VWSM_ACCESS_TOKEN or access_token.")
        if timeout <= 0:
            raise AnsibleError("vwsm timeout must be a positive number of seconds.")

        env = dict(os.environ, VWSM_SERVER=server, VWSM_ACCESS_TOKEN=token)
        if ca_file:
            env["VWSM_CA_FILE"] = ca_file
        # vwsm answers with lower case IDs.
        ids = [term.lower() for term in terms]
        values = _get_secrets(executable, list(dict.fromkeys(ids)), env, timeout)
        return [values[i] for i in ids]


def _get_secrets(executable, ids, env, timeout):
    # Raised outside of the except blocks: their exceptions can have output of vwsm and the token in them
    error = None
    try:
        result = subprocess.run(
            [executable, "secret", "get", "--json", *ids],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            shell=False,
            check=False,
        )
    except FileNotFoundError:
        error = "vwsm program not found. Check PATH or executable."
    except subprocess.TimeoutExpired:
        error = "vwsm timed out while reading the secrets: the server is not reachable, or timeout is too short."
    except (OSError, ValueError):
        error = "Cannot run vwsm. Check the executable and environment."
    if error:
        raise AnsibleError(error)

    # Both streams can contain credentials. Never include either in an error.
    if result.returncode:
        raise AnsibleError(_failure(result.stderr))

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
