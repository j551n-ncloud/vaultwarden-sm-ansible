# Ansible lookup plugin for vwsm

This is an unofficial plugin for an unofficial [fork of Vaultwarden with a Secrets Manager](https://github.com/j551n-ncloud/vaultwarden-sm/tree/secrets-manager).
One person maintains it. It is not from the Vaultwarden team or the Bitwarden team.
The official Vaultwarden has no Secrets Manager. This plugin does not work with it.
Do not send questions about this plugin to Vaultwarden or Bitwarden.
Use the [issues of this repository](https://github.com/j551n-ncloud/vaultwarden-sm-ansible/issues). For a security problem, see [SECURITY.md](SECURITY.md).

The `vwsm` lookup plugin reads secrets with the [vwsm tool](https://github.com/j551n-ncloud/vaultwarden-sm-tools/blob/main/vwsm/README.md) on the Ansible controller.
It calls `vwsm` once for each lookup, also if the lookup has more than one secret.

`vwsm` is in [vaultwarden-sm-tools](https://github.com/j551n-ncloud/vaultwarden-sm-tools).

Status: proof of concept. Do not store real secrets with it.

CAUTION: Ansible can print the values of the secrets. Set `no_log: true` on each task that uses a secret.

## Setup

1. Install `vwsm` on the controller in a folder in your `PATH`.
2. Create a machine account with read access to the project.
3. Create an access token for the machine account.
4. Set the address of the server: `export VWSM_SERVER=https://vault.example.com`.
5. Set the access token in the environment as `VWSM_ACCESS_TOKEN`. Do not write it in a playbook.
6. Clone this repository: `git clone https://github.com/j551n-ncloud/vaultwarden-sm-ansible.git`.
7. Set the folder of the plugin: `export ANSIBLE_LOOKUP_PLUGINS=$PWD/vaultwarden-sm-ansible/lookup_plugins`.

## Read secrets

CAUTION: Do not put the lookup directly in a variable, for example in `group_vars`.
Ansible evaluates the lookup each time it uses the variable. Each time, `vwsm` asks the server again.

1. Read the secrets once, at the start of the play, with `set_fact`.
2. Set `run_once: true`. If it is not set, Ansible does the lookup again for each host.
3. Set `no_log: true`.

This task reads one secret:

```yaml
- name: Read the database password
  ansible.builtin.set_fact:
    db_password: "{{ lookup('vwsm', 'c1ab60b2-6408-4a80-8c11-8c39b220a624') }}"
  run_once: true
  no_log: true
```

This task reads two secrets with one call of `vwsm`. `query` returns a list in the same sequence as the IDs:

```yaml
- name: Read the database credentials
  ansible.builtin.set_fact:
    credentials: "{{ query('vwsm', username_id, password_id) }}"
  run_once: true
  no_log: true
```

Use `query` for more than one secret. `lookup` joins the values with commas.

With `run_once: true`, all hosts of the play get the values.
If you use `serial`, Ansible does the lookup once for each batch.
Do not use `cacheable: true`, because it can write the values to the fact cache.

If the plugin cannot read one of the secrets, the task fails.
The error does not contain the output of `vwsm`, because that output can contain secrets.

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

| Argument | Environment variable | Default |
|---|---|---|
| `server` | `VWSM_SERVER` | None, required |
| `access_token` | `VWSM_ACCESS_TOKEN` | None, required |
| `executable` | `VWSM_EXECUTABLE` | `vwsm` |
| `timeout` | `VWSM_TIMEOUT` | 30 seconds for each lookup |

WARNING: Do not pass values from facts or from registered results as options.
A host that an attacker controls can set these values.
It can then choose the program that runs on the controller with the access token.
It can also choose the server that gets the token.

## Tests

The tests use a program that replaces `vwsm`. They do not need a server. They need Python 3.11 or later.

1. Open the folder of this repository.
2. Find the Python program of Ansible in the first line of `ansible-playbook`: `head -1 "$(command -v ansible-playbook)"`.
3. Set `ANSIBLE_HOME` and `ANSIBLE_LOCAL_TEMP` to a temporary folder.
4. Run `<python> -B -m unittest discover -s tests -v`.

## License

GPL-3.0. See [LICENSE](LICENSE).
