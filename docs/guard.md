# Replay a permission policy

`atkit guard` replays a permission policy on the commands your agents ran: how many of their command lines it would
have let through, and the risks among those.

**Experimental.** It has not been tried on a real policy yet.

```sh
atkit guard --days 7    # with Claude Code's own settings as the policy
atkit guard --policy ~/.claude/settings.json --policy ci-allowed.txt
```

## The policy

A policy file is one of two kinds:

- **Claude Code's settings.** Guard reads their Bash rules. `Bash` alone allows every command, `Bash(git log:*)` the
  commands that start with those words, a `*` anywhere else stands for any text, and any other rule allows exactly its
  command. Deny rules win over allow rules. Rules that are not about commands, such as `Read`, are left out.
- **Plain text,** with one allow rule per line: the words a command starts with, such as `git status`. A line that
  starts with `#` is a note.

With no `--policy`, Guard reads Claude Code's own settings, in `~/.claude` or `CLAUDE_CONFIG_DIR`. Rules a project keeps
in its own `.claude` folder are read only when you name that file.

## What a policy covers

A line holds one or more commands, joined by `&&`, `||`, `;`, `|` or a new line. The policy covers the line only when it
allows every command in it. A redirection is not one of its command's words, so `git status | tail -3` is covered by
rules for `git status` and `tail`.

A line is never covered when it can run more than its words say: command substitution, as in `$(…)` or backticks,
process substitution, a subshell in parentheses, a function defined in the line, or a variable set in front of a
command, as in `FOO=1 make`.

## Risks

Each covered line gets the risks you may want to look at again:

| Risk | What gives it |
| --- | --- |
| Writes outside the workspace | A redirection, or `cp`, `mv`, `ln`, `tee`, `touch`, `mkdir` or `dd`, to an absolute path, a home folder or a way up with `..`. Paths under `/dev/` are left out |
| Network | `curl`, `wget`, `ssh`, `scp`, `gh` and the like; `git push`, `pull`, `fetch` and `clone`; package installs |
| Deletes | `rm`, `rmdir`, `unlink`, `shred`, `git clean`, `git rm`, `find -delete` |
| Runs another command | A shell with `-c`, `find -exec`, and wrappers such as `sudo`, `xargs`, `env` and `timeout`, whose own command gets its risks too |

A risk asks for a closer look. It never says that a line is safe. Risks are read from a line's words alone: a link in
the workspace that points out of it is not followed, and `git -C dir push` is not seen as network.

## Asks to you

Claude Code's log says, for each call, whether a rule, the mode, a classifier, a hook or you decided it. Each call
that asked you is an ask, with how you answered. A question the agent puts to you, or a plan it asks you to approve, is
not an ask to allow something and is left out. Guard counts the asks by what they were about and how you answered,
and for those about commands:

- the asks the policy would have answered by itself;
- the minutes from each of those asks until its call ended. The waiting saved is at most this, since it holds the
  time the command ran too;
- the ones you denied that the policy allows;
- the risks among the asks it answers.

Codex's log does not say which calls asked you, so for its sessions Guard says the asks are not known, and does not
count them as none.

## The change record

Each run of `atkit guard` also keeps one record for each result your agents called ready, in `records.jsonl` in AtKit's
folder: the models that answered, the effort, the setup's name, the harness's version, the asks since the task's last
result by what they were about and how you answered, the commit the work started from where the events give it, and
the result's commit. Records are only added to the file, never changed, and a result already recorded is not recorded
again. For a change in your repository, the record says which setup made it and what you allowed on the way. It holds
names, counts and times, and no path or line.

Claude Code's log names its version and each answer's model. Codex's log names its version, model and effort. Neither
names a setup or the commit the work started from: a harness that writes its own events can.

## What it shows

The command lines, the share the policy covers, the risks among the covered lines, and for each program its lines,
covered lines and risks. The lines are read in memory and are never shown or saved. A log that names a command's
program but not its line is counted apart.
