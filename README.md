# Ansible collection for vwsm

This is an unofficial plugin for an unofficial [fork of Vaultwarden with a Secrets Manager](https://github.com/j551n-ncloud/vaultwarden-sm/tree/secrets-manager).
One person maintains it. It is not from the Vaultwarden team or the Bitwarden team.
The official Vaultwarden has no Secrets Manager. This plugin does not work with it.
Do not send questions about this plugin to Vaultwarden or Bitwarden.
Use the [issues of this repository](https://github.com/j551n-ncloud/vaultwarden-sm-ansible/issues). For a security problem, see [SECURITY.md](SECURITY.md).

The collection `j551n.vaultwarden_sm` has one lookup plugin, `vwsm`.
The plugin reads secrets with the [vwsm tool](https://github.com/j551n-ncloud/vaultwarden-sm-tools/blob/main/vwsm/README.md) on the Ansible controller.
The controller is the computer that runs Ansible.
The plugin calls `vwsm` once for each lookup, also if the lookup has more than one secret.

`vwsm` is in [vaultwarden-sm-tools](https://github.com/j551n-ncloud/vaultwarden-sm-tools).

Status: proof of concept. Do not store real secrets with it.
See [Tests](#tests) for what is tested and what is not.

CAUTION: Ansible can print the values of the secrets. Set `no_log: true` on each task that uses a secret.

## Requirements

- `ansible-core` 2.17 or later on the controller
- `vwsm` on the controller, the plugin is made for version 0.2.0
- A Linux or macOS controller

## Setup

1. Install `vwsm` on the controller in a folder in your `PATH`.
2. Install the collection: `ansible-galaxy collection install git+https://github.com/j551n-ncloud/vaultwarden-sm-ansible.git`.
3. Create a machine account with read access to the project.
4. Create an access token for the machine account.
5. Set the address of the server: `export VWSM_SERVER=https://vault.example.com`.
6. Set the access token in the environment as `VWSM_ACCESS_TOKEN`. Do not write it in a playbook.

To install the collection from a `requirements.yml` file, add this entry:

```yaml
collections:
  - name: https://github.com/j551n-ncloud/vaultwarden-sm-ansible.git
    type: git
    version: main
```

For a fixed version, set `version` to a commit ID.

Run `ansible-doc -t lookup j551n.vaultwarden_sm.vwsm` to read the description of all options.

### Change from a copy of the plugin folder

Earlier, you set `ANSIBLE_LOOKUP_PLUGINS` to the folder `lookup_plugins` of a clone.
This still works, and the short name `vwsm` stays valid there. The folder contains a link to the plugin.

1. Install the collection.
2. Replace `lookup('vwsm', ...)` with `lookup('j551n.vaultwarden_sm.vwsm', ...)`.
3. Replace `query('vwsm', ...)` with `query('j551n.vaultwarden_sm.vwsm', ...)`.
4. Remove the `ANSIBLE_LOOKUP_PLUGINS` setting.

If you copied `vwsm.py` into your own project, copy `plugins/lookup/vwsm.py` instead.

## Read secrets

The plugin takes the ID of each secret, as `vwsm secret get` does. It does not take names.
Run `vwsm secret list` to show the IDs.

CAUTION: Do not put the lookup directly in a variable, for example in `group_vars`.
Ansible evaluates the lookup each time it uses the variable. Each time, `vwsm` asks the server again.

1. Read the secrets once, at the start of the play, with `set_fact`.
2. Set `run_once: true`. If it is not set, Ansible does the lookup again for each host.
3. Set `no_log: true`.

This task reads one secret:

```yaml
- name: Read the database password
  ansible.builtin.set_fact:
    db_password: "{{ lookup('j551n.vaultwarden_sm.vwsm', 'c1ab60b2-6408-4a80-8c11-8c39b220a624') }}"
  run_once: true
  no_log: true
```

This task reads two secrets with one call of `vwsm`. `query` returns a list in the same sequence as the IDs:

```yaml
- name: Read the database credentials
  ansible.builtin.set_fact:
    credentials: "{{ query('j551n.vaultwarden_sm.vwsm', username_id, password_id) }}"
  run_once: true
  no_log: true
```

Use `query` for more than one secret. `lookup` joins the values with commas.

With `run_once: true`, all hosts of the play get the values.
If you use `serial`, Ansible does the lookup once for each batch.
Do not use `cacheable: true`, because it can write the values to the fact cache.

### Check values before you write a file

The plugin returns each value without changes. A value can be empty or have more than one line.
An empty value or a line break can damage a file such as `.env`.

Add this task before the task that writes the file.
Keep the two backslashes. With one backslash, the task does not find a carriage return.

```yaml
- name: Refuse empty values and line breaks
  ansible.builtin.assert:
    that:
      - item | length > 0
      - "'\\n' not in item"
      - "'\\r' not in item"
    quiet: true
  loop: "{{ credentials }}"
  run_once: true
  no_log: true
```

## Failures

If the plugin cannot read one of the secrets, the task fails.
The error does not contain a value, the access token or the output of `vwsm`.

An outage means that the server is not reachable. A refusal means that the server answered and said no.

| Condition | Text in the error | Outage |
|---|---|---|
| The connection is refused, breaks or takes too long. | `the server is not reachable` | Yes |
| The answer is HTTP 502, 503 or 504. | `the server is not reachable` | Yes |
| The lookup takes longer than `timeout`. | `the server is not reachable` | Yes |
| The answer is HTTP 4xx, but not 429. | `The server refused the vwsm request` | No |
| The answer is HTTP 429. | `Too many logins` | No |
| The answer is a different HTTP error. | `The server answered with HTTP` | No |
| The name of the server does not resolve. | `does not resolve` | No |
| The certificate or the CA file is not usable. | `certificate` or `CA file` | No |
| The server address does not use `https`. | `has to use https` | No |
| Any other failure | `vwsm failed to read the secrets` | No |

CAUTION: A wrong port, a wrong proxy or a short `timeout` can look like an outage.

The plugin finds an outage in the error text of `vwsm`. It uses the texts of `vwsm` 0.2.0.
A new version of `vwsm` can change these texts. The plugin then reports the failure as not an outage.

The plugin has no option that returns a replacement value after a failure.
To continue during an outage only, use `block` and `rescue`:

1. Put the lookup in a `block`.
2. In the `rescue` part, fail unless the error is an outage.

CAUTION: During an outage, your play uses old or missing secrets. Only continue if this is acceptable.

```yaml
- name: Read the secrets, or keep the files of the last run
  block:
    - name: Read the database password
      ansible.builtin.set_fact:
        db_password: "{{ lookup('j551n.vaultwarden_sm.vwsm', password_id) }}"
      run_once: true
      no_log: true
  rescue:
    - name: Fail unless the server is not reachable
      ansible.builtin.fail:
        msg: "{{ ansible_failed_result.msg }}"
      when: ansible_failed_result.msg is not search('the server is not reachable')
```

Skip the tasks that need the secret after an outage.

## Logins

The default limit of the server is 10 logins in sequence, and then one login each minute.
`vwsm` [saves the login](https://github.com/j551n-ncloud/vaultwarden-sm-tools/blob/main/vwsm/README.md#saved-session) and uses it for the next lookups.
`vwsm` gets the environment of the controller. Thus `HOME`, `XDG_STATE_HOME` and `VWSM_STATE_DIR` apply.
Lookups that start at the same time, before a login is saved, each do a login.

| Condition | Result |
|---|---|
| `HOME`, `XDG_STATE_HOME` and `VWSM_STATE_DIR` are not set. | Each lookup does a login. |
| `VWSM_STATE_DIR=none` is set. | Each lookup does a login. |

## Connected secrets

A connected secret is connected to one value of a vault entry. The two stay in sync, with exceptions.
The value is the password, the username, the notes, a custom field or the private key of an SSH key entry.
If the password, the username, the notes or the private key changes in the vault, the lookup gives the new value immediately.
This applies if the vault entry is in the same organization and is not in the trash.
A new value of a custom field reaches the lookup only after an Owner or Admin opened the web vault.
The [vwsm tool](https://github.com/j551n-ncloud/vaultwarden-sm-tools/blob/main/vwsm/README.md#read-a-connected-secret) lists the cases in which this does not occur.

The plugin shows this warning if `vwsm` cannot get the change of the vault entry:

```text
vwsm: the secret <id> may be outdated. Its vault entry was changed, open the web vault to update it.
```

The task does not fail. The lookup returns the stored value of the secret.

1. Open the web vault.
2. Update the secret or the vault entry.
3. Run the playbook again.

The plugin only reads secrets.
The switch "May also change the connected vault entry" of the machine account has no effect on the lookup.
The switch is off by default. Keep it off for Ansible.
The [vwsm tool](https://github.com/j551n-ncloud/vaultwarden-sm-tools/blob/main/vwsm/README.md) describes what the switch does.

## Options

Set each option as an argument of the lookup or in the environment of the controller.
An argument has priority over the environment.
The plugin ignores Ansible variables such as `vwsm_server`.
You can give a variable as the value of an argument, for example a token from Ansible Vault.

| Argument | Environment variable | Default |
|---|---|---|
| `server` | `VWSM_SERVER` | None, required |
| `access_token` | `VWSM_ACCESS_TOKEN` | None, required |
| `ca_file` | `VWSM_CA_FILE` | None, public certificate authorities only |
| `executable` | `VWSM_EXECUTABLE` | `vwsm` |
| `timeout` | `VWSM_TIMEOUT` | 30 seconds for each lookup |

A certificate authority (CA) signs the certificate of a server.
Use `ca_file` for a server with a private CA. See the [vwsm tool](https://github.com/j551n-ncloud/vaultwarden-sm-tools/blob/main/vwsm/README.md#a-server-with-a-private-certificate-authority).

WARNING: Do not pass values from facts or from registered results as options.
A host that an attacker controls can set these values.
It can then choose the program that runs on the controller with the access token.
It can also choose the server that gets the token, or the CA that the controller trusts.

## Not in this version

- **A lookup for all secrets of a project.** `vwsm secret list` cannot select a project and does not show the project.
  `vwsm secret get` takes IDs only. `vwsm run` gives values to a command, not to Ansible.
- **Names instead of IDs.** `vwsm secret get` takes IDs only.
- **A module that creates or changes secrets.** Machines change secrets rarely.
  A change of a connected vault entry needs a switch on the machine account and has strict conditions.
  Use [`vwsm secret create` and `vwsm secret edit`](https://github.com/j551n-ncloud/vaultwarden-sm-tools/blob/main/vwsm/README.md#change-a-secret).
- **A release on Ansible Galaxy.** Install from Git.

## Tests

The tests use a program that replaces `vwsm`. They do not need a server. They need Python 3.11 or later.
They also build and install the collection in a temporary folder and run a playbook with it.

1. Open the folder of this repository.
2. Find the Python program of Ansible: `python=$(head -1 "$(command -v ansible-playbook)" | cut -c3-)`.
3. Set `ANSIBLE_HOME` and `ANSIBLE_LOCAL_TEMP` to a temporary folder.
4. Run `"$python" -B -m unittest discover -s tests -v`.

| Tested | Not tested |
|---|---|
| `ansible-core` 2.17, 2.18, 2.19, 2.20, 2.21 and 2.22 on macOS | A run with secrets from a real server |
| The error texts of `vwsm` 0.2.0, with a local test server that fails | A production server |
| | A controller with Linux, until the GitHub workflow ran once |

## License

GPL-3.0. See [LICENSE](LICENSE).
