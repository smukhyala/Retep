# Retep from your phone

There are two ways in. You can set up either one alone.

| | iCloud | SSH over Tailscale |
|---|---|---|
| Good for | Sending a job, reading its result | Everything `retep` can do |
| Mac asleep | The job waits until the Mac wakes | Does not work |
| Can approve or resume | No | Yes |
| What it opens | Jobs in the projects you allowed | A full shell as you |
| Steps | 1 and 2 | 1, 3, 4 and 5 |

## What nobody has tried yet

**This guide was written from documentation. Nobody has followed it from start to end.** Expect to adjust some steps.

- **The whole Shortcut, both of them.** Nobody has built or run either one. Apple's guide does not describe every action in detail, so the names of some actions and switches may differ on your iPhone.
- The real iCloud Drive folder, and the macOS permission question it may raise.
- Staying awake on a real Mac.
- Tailscale on this Mac and phone, and any SSH app.
- Turning on Remote Login, and signing in with a key from the phone.
- Revoking a phone.

Two parts were checked. Retep's own commands and the format of its files are tested with an ordinary folder in place of iCloud Drive. That includes a few jobs with the real Codex. The settings file in step 4 is valid for the OpenSSH of macOS 26.7, and its values win over the ones macOS ships. That was tried on a copy, without turning anything on.

## Before you start

- Set Retep up as the [README](../README.md#setup) says.
- Run the commands below in Terminal on the Mac, in any folder. `retep` must be [installed](../README.md#setup).
- Allow at least one project: `retep projects allow <name>`. The phone can use only allowed projects.
- Commands that start with `sudo` change the Mac for everyone who uses it. They ask for your Mac password.

## 1. Prepare the Mac

### Start Retep at login

Commands start the daemon by themselves, but a phone job cannot. This starts it at login, and replaces one that is running now:

```sh
retep daemon install
```

It shows what it will install and asks first. Do this before the next part, because macOS may give the login service and Terminal different permissions.

- **Check:** `retep doctor` says that the daemon is running.
- **Undo:** `retep daemon uninstall`

### Turn the inbox on (for iCloud)

iCloud Drive must be on, on the Mac and [on the iPhone](https://support.apple.com/guide/iphone/set-up-icloud-drive-iphbbcf8827d/ios), with the same Apple Account.

```sh
retep inbox on
```

It names the folder and asks. Anyone who can get into that Apple Account can then send jobs to your allowed projects. Do not share the `Retep` folder with anyone.

**Turn it on on one Mac only.** Each Mac remembers for itself which jobs it has run. Two Macs that use the same `Retep` folder could both run the same job.

Stay at the Mac. macOS asks before a program may [read files in iCloud Drive](https://support.apple.com/guide/security/controlling-app-access-to-files-secddd1d86a6/web). If a question appears, allow it. It may name Python instead of Retep. If you refused by accident, look in System Settings > Privacy & Security > [Files & Folders](https://support.apple.com/guide/mac-help/control-access-to-files-and-folders-on-mac-mchld5a35146/mac), then run the command again.

If it says that the folder `com~apple~CloudDocs` is not there, iCloud Drive is off on this Mac. Turn it on, then run the command again.

- **Check:** `retep inbox` says it is on, without a problem. On the iPhone, open Files > iCloud Drive > Retep. You see `inbox`, `results` and `projects.txt`. Syncing can take a while.
- **Undo:** `retep inbox off`. The files stay. Jobs already taken go on, but their result files no longer change; `retep jobs` shows them. You can delete the `Retep` folder yourself afterwards.

### Keep the Mac awake

SSH needs this. For iCloud it is optional: without it, jobs wait until the Mac wakes.

```sh
retep awake on
```

The Mac then does not fall asleep by itself while it is plugged in. On battery it stays awake only while a job runs. The screen may still turn off.

**Closing the lid still [puts a Mac laptop to sleep](https://support.apple.com/guide/mac-help/put-your-mac-to-sleep-or-wake-it-mh10330/mac).** Leave it open and plugged in.

- **Check:** `retep awake` says that it is on, and "Now: holding off sleep." `pmset -g assertions` lists `caffeinate`.
- **Undo:** `retep awake off`

## 2. Send jobs with a Shortcut

**Nobody has tried any of this step.** You build two shortcuts in the Shortcuts app on the iPhone. If an action has another name, search for a similar one.

First make a folder called `Retep test` in iCloud Drive, with the Files app. The shortcut saves there until you have seen that its file is right.

### "Retep job"

Add these actions in this order. Each uses the result of an earlier one, which Shortcuts calls a [variable](https://support.apple.com/guide/shortcuts/use-variables-apdd02c2780c/ios).

1. **Get File.** Choose `projects.txt` in iCloud Drive > Retep. Turn off any switch that would ask for the file each time.
2. **Split Text.** Split the file by new lines.
3. **[Choose from List](https://support.apple.com/guide/shortcuts/use-list-actions-apd4dcacc115/ios).** Prompt: "Which project?" If the list is empty, no project is allowed yet.
4. **Set Variable.** Name it `Project`.
5. **[Ask for Input](https://support.apple.com/guide/shortcuts/use-the-ask-for-input-action-apd68b5c9161/ios).** Type: Text. Prompt: "What should be done?"
6. **Set Variable.** Name it `Task`.
7. **Current Date**, then **Format Date.** Choose [Custom](https://support.apple.com/guide/shortcuts/custom-date-formats-apd8d9b19184/ios) and enter `yyyyMMdd-HHmmss`.
8. **Random Number.** From 100000 to 999999.
9. **Text.** Insert the formatted date, a hyphen, and the random number. No spaces.
10. **Set Variable.** Name it `ID`. Use this variable everywhere below. Do not add a second random number: the ID must be made once.
11. **[Dictionary](https://support.apple.com/guide/shortcuts/dictionaries-apd43b69f337/ios).** Add the entries below, all as Text.

    | Key | Value |
    |---|---|
    | `version` | `1` |
    | `id` | the variable `ID` |
    | `action` | `submit` |
    | `project` | the variable `Project` |
    | `prompt` | the variable `Task` |
    | `profile` | `read` |

12. **Get Text from Input.** Give it the dictionary. This should turn it into [JSON](https://support.apple.com/guide/shortcuts/intro-to-using-json-apd0f2e057df/ios), the format Retep reads. Do not type the JSON yourself in a Text action: a quotation mark in your task would break it.
13. **Set Name.** Name the text `job-`, then the variable `ID`, then `.json`.
14. **Save File.** Turn off "Ask Where to Save". Choose the folder `Retep test`. Leave overwriting off.
15. **Show Alert.** Show `Sent` and the variable `ID`. You need the ID to cancel a job that has not started.

`read` lets the agent look but change nothing. Use it for the first tries. Later, change it to `edit` to let jobs change files in their own copy of the project. The phone cannot use `edit+network`.

**Check the file first.** Run the shortcut. Open the new file in `Retep test`. It should look like this, in any order:

```json
{"version":"1","id":"20270105-091502-482913","action":"submit","project":"engine","prompt":"List the \"slow\" tests","profile":"read"}
```

Put a quotation mark in your task, as here, and check that a backslash stands before it. The file's own name does not matter to Retep.

Retep needs `version`, `id`, `action`, `project` and `prompt`. Without `profile`, a job may edit. You can also add `agent`, and `from` for the branch or commit to start from. An `id` has 8 to 64 letters, digits, dashes or underscores.

If the project has a setup command, a phone job can start only from a commit in a local branch of your own or in the default branch of `origin`. It cannot start from the work of an earlier job that is only on a `retep/` branch, or from a branch that somebody else pushed. The setup command runs outside the agent's limits, so such code could do anything on your Mac. Review it and merge it into a branch of your own first, or start the job on the Mac or over SSH, where Retep asks you.

**Then send a real one.** Change the folder in step 14 to `Retep/inbox` and run the shortcut again, with a small question about a project.

- **Check:** The file leaves `inbox` once the awake Mac has seen it. A file named after the job's ID appears in `results`, and changes as the job goes on. On the Mac, `retep jobs` lists the job.
- **If it was refused:** `results` has a file starting with `refused-` that says why.
- **If it cannot be read:** Retep tries for ten minutes. Then it moves the file to `inbox/unreadable` and says so in `results`.
- **If nothing happens:** Do not send it again at once. The Mac may be asleep, or iCloud slow. If 20 phone jobs are already queued or running, further ones wait in `inbox` until one ends. Every run of the shortcut makes a new ID, so a second run is a second job. Copying or renaming the same file is harmless.
- **Undo:** Delete the shortcut, and the `Retep test` folder in the Files app, which holds the tasks you typed. `retep inbox off` stops the Mac from taking jobs, but not those it has taken.

### "Retep cancel"

1. **Ask for Input.** Type: Text. Prompt: "Which job?"
2. **Set Variable.** Name it `Target`.
3. Repeat actions 7 to 10 above, to make a new `ID` for this file.
4. **Dictionary**, all as Text: `version` is `1`, `id` is the variable `ID`, `action` is `cancel`, `job` is the variable `Target`.
5. Repeat actions 12 to 14, with the folder `Retep/inbox`. Start the file's name with `cancel-`.

The file should look like this:

```json
{"version":"1","id":"20270105-092210-730458","action":"cancel","job":"20270105-091502-482913"}
```

Answer the question with the ID that "Retep job" showed, or with the job's ID, which is the name of its result file without `.md`. This reaches only jobs that came through iCloud.

- **Check:** Send a job, cancel it, and see its result file say `cancelled`. If the cancel arrives first, the job never runs, and a `refused-` file in `results` says so.
- **Undo:** Delete the shortcut. A cancelled job stays cancelled.

## 3. Connect the phone and the Mac with Tailscale

Tailscale is a private network between your own devices.

1. On the Mac, [install Tailscale](https://tailscale.com/docs/install/mac). Tailscale [recommends the Standalone version](https://tailscale.com/docs/concepts/macos-variants). Accept its network setup and sign in.
2. On the iPhone, [install Tailscale](https://tailscale.com/docs/install/ios) from the App Store. Accept the VPN configuration. Sign in with the same account.
3. Find the Mac's address in the Tailscale app. It [looks like `100.x.y.z`](https://tailscale.com/docs/concepts/ip-and-dns-addresses) and stays the same while the Mac is registered. Write it down.

Good to know:

- By default, [all devices in your Tailscale network can reach each other](https://tailscale.com/docs/features/access-control/acls). Add only devices you trust, and protect the account you sign in with.
- The Standalone app [does not run before you log in](https://tailscale.com/docs/concepts/macos-variants). After a restart, log in at the Mac first.
- Sign-ins expire, [after 180 days by default](https://tailscale.com/docs/features/access-control/key-expiry). The connection then stops until you sign in again. Do that at the Mac, not over SSH.

- **Check:** Turn Wi-Fi off on the phone. The Tailscale app shows the Mac as connected.
- **Undo:** [Remove both devices](https://tailscale.com/docs/features/access-control/device-management/how-to/remove) on Tailscale's Machines page, then [uninstall the apps](https://tailscale.com/docs/features/client/uninstall). Uninstalling alone does not remove a device.

## 4. Let the phone sign in with a key

This uses macOS's own Remote Login. The Standalone Tailscale app [cannot be a Tailscale SSH server](https://tailscale.com/docs/concepts/macos-variants).

**Whoever has the phone's key and is in your Tailscale network gets a full shell as you.** Retep's limits do not apply there. Do the parts in this order, so that Remote Login is never on without its limits.

### Make the key on the phone

1. Install an SSH app that makes keys on the phone. [Blink](https://docs.blink.sh/basics/ssh-keys) and [Termius](https://docs.termius.com/keychain/ssh-keys-and-certificates) both describe how. Nobody has tried either with Retep.
2. Make a new key, only for this phone. Choose Ed25519, or a key kept in the Secure Enclave if the app offers one. Name it `phone`.
3. If the app can sync keys to other devices, turn that off. The private key should never leave the phone.
4. Copy the **public** key. It is one line that starts with `ssh-ed25519` or `ecdsa-sha2-`. Send it to the Mac, for example in a note. It is not a secret.

### Add the public key to the Mac

```sh
mkdir -p ~/.ssh
touch ~/.ssh/authorized_keys
chmod 700 ~/.ssh
chmod 600 ~/.ssh/authorized_keys
nano ~/.ssh/authorized_keys
```

Paste the public key on a line of its own at the end. If the line does not end with a name, add a space and `phone`. Save with Ctrl-O and Return, and leave with Ctrl-X. [Each line of this file is one key](https://man.openbsd.org/sshd#AUTHORIZED_KEYS_FILE_FORMAT).

- **Check:** `ssh-keygen -lf ~/.ssh/authorized_keys` lists the key with its name. If other keys are listed, they can sign in too. Remove any you do not know.
- **Undo:** Delete that line.

### Limit Remote Login before turning it on

These limits apply to every SSH sign-in to this Mac. If you or someone else already uses SSH to reach it, those connections may stop working.

```sh
printf '%s\n' \
  'PasswordAuthentication no' \
  'KbdInteractiveAuthentication no' \
  "AllowUsers $(id -un)@100.64.0.0/10 $(id -un)@fd7a:115c:a1e0::/48" \
  | sudo tee /etc/ssh/sshd_config.d/050-retep.conf
```

- The first two lines turn off [both ways to sign in with a password](https://man.openbsd.org/sshd_config#KbdInteractiveAuthentication).
- The third lets in [only your account, and only from these addresses](https://man.openbsd.org/sshd_config#AllowUsers). They are Tailscale's ranges for [IPv4](https://tailscale.com/docs/reference/reserved-ip-addresses) and [IPv6](https://tailscale.com/docs/concepts/ip-and-dns-addresses).
- Some internet providers use the same IPv4 range. So the address is an extra barrier, and the key is the real one.
- The name starts with `050` because these files are [read in order](https://man.openbsd.org/sshd_config#Include), and for most settings [the first value counts](https://man.openbsd.org/sshd_config#DESCRIPTION).

Now test the file. The first command [makes the Mac's own SSH keys if they are missing](https://man.openbsd.org/ssh-keygen#A). Without them the test fails with "no hostkeys available".

```sh
sudo ssh-keygen -A
sudo /usr/sbin/sshd -t
sudo /usr/sbin/sshd -G | grep -iE '^(passwordauthentication|kbdinteractiveauthentication|allowusers) '
```

- **Check:** [`sshd -t`](https://man.openbsd.org/sshd#t) prints nothing. The last command prints `no` twice, and two `AllowUsers` lines with your account name. **If anything differs, stop here.** Do not turn Remote Login on.
- **Undo:** Turn Remote Login off first. Then `sudo rm /etc/ssh/sshd_config.d/050-retep.conf`. Without this file, Remote Login accepts passwords again.

### Turn Remote Login on

Follow [Apple's steps](https://support.apple.com/guide/mac-help/allow-a-remote-computer-to-access-your-mac-mchlp1066/mac):

1. Open System Settings > General > Sharing.
2. Click the Info button next to Remote Login.
3. Leave "Allow full disk access for remote users" off.
4. Next to "Allow access for", choose "Only these users". Add your account and remove any other entry.
5. Turn Remote Login on. If step 4 is not possible before that, do it right after.

**If FileVault is on:** After a restart, before anyone has logged in, the Mac cannot read the file you made. macOS 26 and later then accept your account password over SSH to unlock the disk, whatever your file says. Apple explains this in the Mac's own manual: `man apple_ssh_and_filevault`. So use a strong account password, and log in soon after a restart, above all on a network you do not trust.

**Check on the Mac:**

```sh
ssh -o PubkeyAuthentication=no localhost
```

Answer `yes` if it asks about the host. It must end with "Permission denied" **without asking for a password**. If it asks for one, turn Remote Login off and go back to the settings file.

**Check from the phone:**

1. On the Mac, run `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. Keep the line in view.
2. On the phone, turn Wi-Fi off and keep Tailscale on.
3. In the SSH app, connect to the Mac's `100.x.y.z` address. The user name is what `id -un` prints on the Mac. Choose the key `phone`.
4. The first time, the app should show the Mac's fingerprint. Accept it only if it matches the line on the Mac. If the app shows another key type, compare with the matching `ssh_host_*_key.pub` file.
5. You see a prompt from the Mac.
6. Now turn Wi-Fi on, in the same network as the Mac, and connect to the Mac's Wi-Fi address. This must be refused.

**Undo:** Turn Remote Login off in the same place. Then remove the settings file and the phone's key as described above.

After a macOS update, run the three test commands again.

## 5. Use Retep over SSH

Connect from the phone, then open the interface:

```sh
retep
```

This opens Retep's prompt. Try `/status`. You can also run single commands:

```sh
retep run engine "Fix the failing parser test"
retep jobs
retep logs <id> --follow
retep approve <id>
```

If the shell cannot find `retep`, use `~/.local/bin/retep`.

- A job belongs to the daemon, not to your connection. It goes on when the phone disconnects.
- Read what `approve` shows before you say yes. This is how a phone job that needs approval goes on.
- **Check:** Start a small job, close the SSH app, connect again, and find the job with `retep jobs`.
- **Undo:** Type `exit`. To stop a job, `retep stop <id>`.

## If you lose the phone

Do this from the Mac or another device you trust, in this order.

1. **Cut it off from the Mac.** On Tailscale's Machines page, [remove the phone](https://tailscale.com/docs/features/access-control/device-management/how-to/remove). It loses its connection at once. Unless device approval is on, someone who can sign in to your Tailscale account can add it again, so go on with the next step.
2. **Remove its key.** On the Mac, run `nano ~/.ssh/authorized_keys` and delete the line that ends with `phone`. Check with `ssh-keygen -lf ~/.ssh/authorized_keys`. This stops new sign-ins, but does not end an open one.
3. **Stop phone jobs.** The phone may still reach iCloud Drive. Run `retep inbox off`. Look through `retep jobs`, and stop what you did not send.
4. **Protect the Apple Account.** [Mark the phone as lost](https://support.apple.com/en-us/101593). If it was stolen, follow [Apple's steps](https://support.apple.com/en-us/120837), and change your Apple Account password.
5. **End open connections.** Turn Remote Login off in System Settings > General > Sharing. Then restart the Mac in any case. Do not rely on `who`: it does not list connections that only run a command, copy files or forward a port.

If someone may have used the phone's SSH app, they had a full shell as you. Treat everything your Mac account can reach as seen, and possibly changed. Before you turn Remote Login on again, look at every line of `~/.ssh/authorized_keys`, not only the phone's, and remove any key you do not know. Look through System Settings > General > Login Items & Extensions for anything you did not add.

- **Check:** If you still have the phone, try to connect. It must fail.
- **Undo:** To let a phone back in, add it to Tailscale, make a new key and repeat step 4, which also turns Remote Login on again. Then run `retep inbox on`.

## Turn everything off

```sh
retep inbox off
retep awake off
```

Then turn Remote Login off, delete `/etc/ssh/sshd_config.d/050-retep.conf`, remove the phone's key, and remove the devices from Tailscale. Retep goes on working on the Mac.
