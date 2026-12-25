# GitHub pushes from remote hosts, approved on the desktop

Remote hosts (such as VMs that run Claude Code) hold no GitHub key. While the
desktop is connected over SSH, it lends them one, and asks before each use. The
prompt shows the Claude session, the repo, the git command, and the titles of
the new commits or tag.

| File | Goes on | What it does |
|---|---|---|
| `git-ssh-forwarded` | remote host | git's ssh command: uses the lent key, and notes what the request is |
| `git-push-notes` | remote host | prints the notes of the requests that are waiting |
| `run-agent` | desktop | runs the ssh-agent that holds the GitHub key |
| `askpass` | desktop | the prompt (macOS, or Linux with `zenity`) |
| `notes` | desktop | collects the notes from the hosts, for the prompt |
| `github-agent.service` | Linux desktop | starts `run-agent` as a systemd user service |

The details in the prompt are what the remote host reports, so they help to
recognize a request but don't prove what it is. Without an answer in 45 seconds,
the request is denied.

## Remote host

Needs `git`, `jq` and `openssh`.

```sh
install -Dm755 -t ~/.local/bin git-ssh-forwarded git-push-notes
git config --global core.sshCommand ~/.local/bin/git-ssh-forwarded
git config --global url.git@github.com:.pushInsteadOf https://github.com/
```

Copy each desktop's public key to `~/.ssh/github-arch.pub`, or
`~/.ssh/github-arch-<desktop>.pub` when there are several.

## Desktop

```sh
mkdir -p -m 700 ~/.ssh/github-arch
cp askpass notes run-agent ~/.ssh/github-arch/
cp config.example ~/.ssh/github-arch/config   # then set the hosts
ssh-keygen -t ed25519 -f ~/.ssh/github-arch/key
```

Add `key.pub` to the GitHub account. Put the host keys of the remote hosts and of
github.com in `~/.ssh/github-arch/known_hosts`, under the names used in `config`.
Each desktop needs its own key, so that one can be revoked without the others.

In `~/.ssh/config`, lend the agent to those hosts only:

```
Host host1 host2
	ForwardAgent ~/.ssh/github-arch/agent.sock
```

On Linux, set the hosts in `github-agent.service`, then:

```sh
sudo pacman -S --needed zenity
install -Dm644 -t ~/.config/systemd/user github-agent.service
systemctl --user enable --now github-agent
```

On macOS, run `run-agent agent.sock host1 host2` from a launch agent with
`LimitLoadToSessionType` set to `Aqua`.
