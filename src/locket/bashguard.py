"""The shell guard: what a Bash call would do to a memory store that the write gate never
sees, decided by an ordered chain of rules.

The write gate matches the Write and Edit tools, so a memory file rewritten by a shell
redirect or a Python heredoc never reaches it and nothing says it did not: a full
memory-maintenance session wrote every correction through heredocs and tripped the gate
zero times. This guard is a deliberate carve-out from any session directive preferring
Bash for file edits, for memory stores only.
"""
import os
import re
from pathlib import Path
from typing import NamedTuple, Optional, Union

import corpora
import fsio
import gate
import ledger
import shellscan
import shellwrites
import trustverb


_QUOTED = re.compile(r"""(?:echo|printf)\s+(?:-[a-zA-Z]+\s+)*(?:"((?:[^"\\]|\\.)*)"|'([^']*)')""")


_CSV_REDIRECT = re.compile(r"(?:>>?|\btee\s+(?:-a\s+)?)\s*(?P<p>[^\s;&|<>]+\.csv)")


def ledger_bash_decision(command, cwd):
    """(message, blocking) for a shell command appending to a schema-governed CSV.

    A heredoc body or an echo/printf string is read as rows and checked, and a
    violation blocks. Each body counts only against the ledger its own pipeline
    redirects into, so a second redirect elsewhere in a compound command is never
    read as the ledger's rows. A redirect into the ledger whose rows cannot be read
    off the command (a script, a variable) warns instead, because the check cannot
    decide it, and names the sweep that can."""
    if ".csv" not in command:
        return None, False
    targets, owner = {}, {}
    for m in _CSV_REDIRECT.finditer(command):
        tok = m.group("p").strip("'\"")
        cands = [tok] if tok.startswith("/") else [str(Path(r) / tok) for r in shellwrites.cd_targets(command, cwd, m.start("p"))]
        for c in cands:
            schema, glob = ledger.ledger_schema_for(c)
            if schema is not None:
                owner[tok] = c
                targets[c] = (schema, glob)
                break
    if not targets:
        return None, False
    # keyed by resolved path, so two spellings of one ledger share one verdict
    bodies: dict[str, list[str]] = {c: [] for c in targets}

    owners = {}                             # pipeline span: the ledgers it redirects into

    def attribute(pos, body):
        span = shellscan.pipeline_span(command, pos)
        if span not in owners:
            owners[span] = {owner.get(m.group("p").strip("'\""))
                            for m in _CSV_REDIRECT.finditer(shellscan.pipeline_of(command, pos))}
        for c in owners[span]:
            if c in bodies:
                bodies[c].append(body)

    for d in shellscan.heredocs(command):
        # the opener's pipeline in the full command, so a redirect on a continued line counts
        attribute(d.start, d.body(command))
    for m in _QUOTED.finditer(command):
        attribute(m.start(),
                  (m.group(1) if m.group(1) is not None else m.group(2))
                  .replace("\\n", "\n").replace('\\"', '"'))
    # every target is checked before any warns: an opaque write earlier in the command
    # must never stand in for a readable, violating one later
    for path, (schema, glob) in targets.items():
        header = ledger.ledger_header(path)
        findings = []
        for body in bodies[path]:
            if header is None:
                findings += ledger.check_ledger_text(schema, body)
            else:
                findings += ledger.check_ledger_text(schema, body, header)
        if findings:
            return ledger.ledger_message(path, glob, schema, findings, "bashguard"), True
    for path in targets:
        if not bodies[path]:
            return (f"This appends to a schema-governed ledger ({Path(path).name}) with rows the "
                    f"guard cannot read off the command, so the caps go unchecked here. Run "
                    f"`locket ledgers` after it, or write the row through Write/Edit, "
                    f"where the check is mechanical."), False
    return None, False


SCRATCH_MARKERS = ("/scratchpad/", "/private/tmp/", "/tmp/")


MEMWRITE_ESCAPE = "MEMWRITE-OK:"


def bash_write_decision(command, cwd, autonomous=False):
    """(message, blocking) for a Bash command touching a corpus, or (None, False).

    Exempts what 2d exempts, plus the scratchpad and autonomous runs, and honours a
    declared MEMWRITE-OK escape the way the dossier hook honours NOT-CURATION: a
    reword records nothing, a declaration records the decision.
    """
    if ".md" not in command or autonomous or MEMWRITE_ESCAPE in command:
        return None, False
    if any(mark in command for mark in SCRATCH_MARKERS):
        return None, False
    blocking, opaque, unlisted = shellwrites.bash_write_targets(command, cwd)

    def live(q):                             # exempt by ITS corpus's names, not ours
        sets = corpora.settings(corpora.corpus_for(q))
        return q.name not in sets["append_surfaces"] and "archive" not in Path(os.path.realpath(q)).parts
    blocking = [q for q in blocking if live(q)]
    opaque = [q for q in opaque if live(q)]
    unlisted = [(w, q) for w, q in unlisted if live(q)]
    if blocking:
        names = ", ".join(sorted({q.name for q in blocking}))
        return (f"This writes to a memory corpus through Bash ({names}), where the write-time "
                f"gate cannot see it. That gate matches the Write and Edit tools, so a shell "
                f"redirect skips the 2c one-authority check and the 2e already-has-a-home "
                f"question, silently.\n"
                f"  - Use Write or Edit for memory files, even where a session directive "
                f"prefers Bash. Memory corpora are the carve-out.\n"
                f"  - A ledger, a holding space, anything under archive/ and the scratchpad "
                f"are exempt and never reach this message.\n"
                f"  - If Bash is genuinely right here (an atomic multi-file patch, a scripted "
                f"migration), put `{MEMWRITE_ESCAPE} <reason>` in the command and it passes."), True
    if opaque:
        names = ", ".join(sorted({q.name for q in opaque}))
        return (f"This looks like a scripted write into a memory corpus ({names}). The "
                f"write-time gate matches Write and Edit, so if it does write there the 2c and "
                f"2e checks will not fire and nothing will report that they did not. Route "
                f"the edit through Write/Edit, or put `{MEMWRITE_ESCAPE} <reason>` in the "
                f"command if Bash is genuinely right. Running `memfind` first does not "
                f"substitute: it answers 2e and leaves the 2c check unrun."), False
    if unlisted:
        what = ", ".join(sorted({f"`{w}` on {q.name}" for w, q in unlisted}))
        return (f"This hands a memory file to a command Locket does not know to be read-only "
                f"({what}). If it writes the file, the write-time gate never sees it, because "
                f"that gate matches Write and Edit. Route the edit through Write/Edit, or put "
                f"`{MEMWRITE_ESCAPE} <reason>` in the command if Bash is genuinely right; a "
                f"read-only command can be ignored."), False
    return None, False


_CONFIG_NAME = re.compile("(?:" + "|".join(re.escape(n) for n in gate.CONFIG_NAMES) + r")\b", re.IGNORECASE)
# ⚠ Match a word from its start only, here and in `_PATHLIKE`: tried from every letter, one long word
# took a minute, and a host whose hook times out runs the command unchecked
_CONFIG_WORD = re.compile(r"(?<![^\s;&|<>()])[^\s;&|<>()]*" + _CONFIG_NAME.pattern, re.IGNORECASE)

# what can join a path to what comes before it: `--output=f`, `of=f`, `{a,f}`, `${X:-f}`. A backtick
# joins nothing, and refusing one stops edits to Markdown that names the file
_PATH_JOINT = re.compile(r"\$\{\w+:?[-+=?]|[^\w./~`-]")


def _paths_in(word):
    """Every path ending in a configuration file's name that `word` may hand a command: the word
    itself, what follows each joining character, and what follows a one-letter flag (`-of`,
    `-uof`), whose value may start at any letter of its first directory."""
    starts = [0] + [m.end() for m in _PATH_JOINT.finditer(word)]
    ends = [(m.start(), m.end()) for m in _CONFIG_NAME.finditer(word)]
    if re.match(r"-[^-]", word):
        slash = word.find("/")
        starts += range(2, (slash if 0 <= slash < ends[0][0] else ends[0][0]) + 1)
    return (word[a:b] for at, b in ends for a in starts if a <= at)


def shell_store_config(command, cwd):
    """(store, name) for the first store configuration file a shell command names,
    read as the shell would resolve it, else None. Whether a command writes a file
    cannot be read off its text in general, so a command naming one is refused unless
    `reads_only` can show it reads."""
    seen: set[str] = set()
    for m in _CONFIG_WORD.finditer(command[:fsio.MAX_SCAN]):
        for tok in _paths_in(m.group(0)):
            absolute = tok.startswith(("/", "~", "$HOME", "${HOME}"))
            for b in [""] if absolute else shellwrites.cd_targets(command, cwd, m.start()):
                path = shellwrites.expand_home(tok) if absolute else str(Path(b) / tok)
                if path in seen:
                    continue
                if len(seen) >= 200:
                    return "a store", tok       # decoys never buy the next name a pass
                seen.add(path)
                hit = gate.store_config(path)
                if hit is not None:
                    return hit
    return None


# Commands that only read the files they name and take no flag that writes a file, runs a
# program or opens a pager that can: far narrower than shellwrites.BASH_READERS, which holds
# cp, rm, sed and tee because it judges a write by its destination. `less -o`, `bat --pager`,
# `uniq IN OUT`, `xxd -r`, `yq -i` and `sort -o` all write or run something, so none is here.
# A write that slips past changes a pinned store's configuration and stops the line
# (trust.changed), so this list only has to be safe, never complete.
CONFIG_READERS = frozenset("cat head tail nl grep egrep fgrep wc diff cmp comm ls stat du realpath "
                           "readlink basename dirname md5 md5sum shasum sha256sum cut column fold jq "
                           "strings od hexdump test [".split())


_GIT_READS = frozenset("diff log show status blame".split())

# `2>&1`, `>&2` and `2>/dev/null`: a stream joined to stdout or stderr, or discarded. An agent
# adds these by habit, and none writes a file. The match must end at a space, a tab, a newline,
# a separator or the end: bash joins a quote, `$`, `~`, `*`, `{` or any other whitespace to the
# word, so `>&2'g'` writes file `2g`. `&>`, `>|` and fds above 2 are not matched, so stay refused.
_HARMLESS_REDIRECT = re.compile(r"(?<![\w&>|])[0-9]?>(?:&[12]|[ \t]*/dev/null)(?=[ \t\n;&|)]|\Z)")

# `|| true` and `; echo done` read nothing and write nothing
_NO_OP_WORDS = frozenset("true false echo".split())


# git takes any unique prefix of a long option, so `--ou` is `--output` and `--ext` is `--ext-diff`
_GIT_WRITING_FLAG = re.compile(r"--(?:ou|ext)")


class _Word(NamedTuple):
    text: str                   # with its quotes and backslashes resolved
    quoted: bool                # some part was quoted
    spreads: bool               # a variable, or an unquoted brace or glob: the shell decides what it becomes


_SEPARATOR, _INPUT = ";", "<"

# Every `$` but a plain one: `$NAME`, `${NAME}`, a special such as `$?`, or a `$` that ends a word or
# a pattern. The rest can run a command: `$(cmd)`, `$[expr]`, `${ cmd; }`, `${x@P}`, `${x:=y}`, and
# zsh's `$name[subscript]` and `$~name`, which run one held in a value
_RUNNING_DOLLAR = re.compile(r"""\$(?!(?:\w+|\{\w+\}|[?!@*$#-])(?![\w\[])|[\s"'\\/.,|)%]|\Z)""", re.ASCII)

# `<<-`, `<<<`, `<<` or `<`, each read whole
_INPUT_MARK = re.compile(r"<<<|<<-|<<?")


def _words(text: str) -> Optional[list[Union[_Word, str]]]:
    """`text` as a list of `_Word`, `_SEPARATOR` and `_INPUT`, or None when any of it is outside
    the plain shell read here. ⚠ Never use shlex for this: it takes a quoted `';'` for a
    separator, `$'\\''` for two quotes, and a quote inside a comment for one that opens a string,
    and each of those passed a hidden write."""
    out: list[Union[_Word, str]] = []
    cur: Optional[list[str]] = None         # the word being read, None between words
    quoted, spreads, i, n = False, False, 0, len(text)
    while i <= n:
        c = text[i] if i < n else "\n"
        if c in " \t\n;&|()<":          # bash ends a word at these alone, never at other whitespace
            if cur is not None:
                out.append(_Word("".join(cur), quoted, spreads))
                cur, quoted, spreads = None, False, False
            if c == "<":
                start = i
                i += len(_INPUT_MARK.findall(text[i:i + 3])[0])
                if text[i:i + 1] in tuple("<;&|()") or text[start - 1:start] in tuple(";&|()"):
                    return None             # run together with a separator, it is refused unread
                out.append(_INPUT)
                continue
            if c not in " \t" and i < n:
                out.append(_SEPARATOR)
            i += 1
            continue
        if cur is None:
            if c == "#":
                return None                 # a comment, whose quotes and separators mean nothing
            cur = []
        if c == "$" and (_RUNNING_DOLLAR.match(text, i) or text[i + 1:i + 2] in ("'", '"')):
            return None
        if c == "\\":
            if i + 1 >= n:
                return None
            cur.append(text[i + 1])
            quoted, i = True, i + 2
        elif c == "'":
            end = text.find("'", i + 1)
            if end < 0:
                return None
            cur.append(text[i + 1:end])
            quoted, i = True, end + 1
        elif c == '"':
            quoted, i = True, i + 1
            while text[i:i + 1] != '"':
                if i >= n or _RUNNING_DOLLAR.match(text, i):
                    return None
                # `"$HOME/..."` opens with a slash, so it can never turn into a flag
                spreads |= text[i] == "$" and bool(cur or not text.startswith(("$HOME/", "${HOME}/"), i))
                i += text[i] == "\\"        # what a backslash escapes is kept, whether or not it is
                cur.append(text[i:i + 1])
                i += 1
            i += 1
        else:
            spreads |= c in "${*?["
            cur.append(c)
            i += 1
    return out


def reads_only(command):
    """True when every simple command in `command` is a CONFIG_READERS word, called by its
    bare name, or `git` with a reading subcommand, and nothing redirects output, substitutes
    a command or sets a variable before a command. Aliases, functions and a planted PATH or
    git setting can still turn a reader into a writer; that write changes the store's pin.
    A command this cannot split reads as False."""
    # Checked on the raw command: bash runs `$(...)` in the body of a heredoc whose
    # delimiter is unquoted, so stripping bodies first would pass a write hidden there.
    # A quoted body holding one is refused too, deliberately: one check, failing closed.
    # bash deletes a backslash-newline, joining what reads here as two words into a flag or `$(`.
    if any(t in command for t in ("<(", "\r", "\\\n")) or _SUBSTITUTION.search(command):
        return False
    if any(not d.quoted and _RUNNING_DOLLAR.search(d.body(command)) for d in shellscan.heredocs(command)):
        return False
    text = shellscan.strip_heredocs(command)
    # a redirect of a stream to another or to /dev/null writes no file
    text = _HARMLESS_REDIRECT.sub(" ", text)
    if ">" in text:
        return False
    words = _words(text)
    if words is None:
        return False
    name, skip = None, False
    for w in words:
        if isinstance(w, str):
            if w == _SEPARATOR:
                name, skip = None, False        # it ends the command, whatever came before
            else:
                skip = True                     # an input file, a heredoc's delimiter or a here-string
        elif w.quoted and w.text and set(w.text) <= set(";&|()"):
            return False                        # `\;` ends no command, though it reads like one that does
        elif skip and not (name == "git" and w.spreads):
            skip = False
        elif name is None:
            if "=" in w.text or "/" in w.text or w.text not in CONFIG_READERS | _NO_OP_WORDS | {"git"}:
                return False
            name = w.text
        # each can turn into a flag that writes or runs something: `{--output=x,y}`, `--o*`, `-C {.,-c,...}`
        elif w.spreads and name.startswith(("git", "test", "[")):
            return False
        elif name == "git":
            if w.text == "-C":
                skip = True                     # the work tree to read in
            elif w.text in _GIT_READS:
                name = "git " + w.text
            else:
                return False
        elif name.startswith("git ") and _GIT_WRITING_FLAG.match(w.text):
            return False
        elif name in ("test", "[") and w.text in ("-v", "-R", "-t"):
            return False                        # it evaluates the subscript in `a[$(cmd)]`, quoted or not
    return name != "git"


_PATHLIKE = re.compile(r"""(?<![^\s'"<>;&|()])[^\s'"<>;&|()]+\.(?:md|csv)\b""")


def registry_named(text):
    """The registry or Panoply settings file `text` names, by full path or by its directory
    and name wherever they appear (`~/.augur/augur.json`), else None. Its bare name is never
    enough: `config.json` is in every `tsconfig.json`."""
    low = text.lower()
    for p in gate.registry_paths():
        if str(p).lower() in low or (p.parent.name.lower() in low and p.name.lower() in low):
            return p
    return None


OVERSIZED_CONFIG_REFUSAL = (
    "This command is {n} characters, past the {cap} the guard scans, and names {name}, a file that "
    "configures Locket or a Panoply piece, so it is refused unread. Split it, and write long text with "
    "Write or Edit.")


def oversized_decision(command, cwd):
    """(message, blocking) for a shell command too long to scan. Its parsers are
    linear, but not run past MAX_SCAN, so padding cannot buy a slow hook; and since
    a skipped scan must not read as a clean one, a command naming a store file
    anywhere is treated as a write to it, never as undecided. The refusals no task needs
    come first and take no escape, or padding would carry the trust verb straight through."""
    if trustverb.mentions(command):
        return trustverb.REFUSAL, True
    low = trustverb.plain(command).lower()
    name = next((n for n in gate.CONFIG_NAMES if n.lower() in low), None) or registry_named(low)
    if name:
        return OVERSIZED_CONFIG_REFUSAL.format(n=len(command), cap=fsio.MAX_SCAN, name=name), True
    if MEMWRITE_ESCAPE in command:
        return None, False
    autonomous = os.environ.get("CLAUDE_AUTONOMOUS") == "1"
    for i, m in enumerate(_PATHLIKE.finditer(command)):
        if i >= 500:
            break
        tok = m.group(0)
        cands = [tok] if tok.startswith(("/", "~")) else [
            str(Path(r) / tok) for r in shellwrites.cd_targets(command, cwd, m.start())]
        for c in cands:
            c = str(Path(c).expanduser())
            if corpora.corpus_for(c) is not None or ledger.ledger_schema_for(c)[0] is not None:
                return (f"This command is {len(command)} characters, past the {fsio.MAX_SCAN} the guard "
                        f"scans, and names {fsio.relay(c, 160)} in a memory store, so it is read as a write "
                        f"to it. Split it, or add {MEMWRITE_ESCAPE} <reason> if the write is intended."), autonomous
    return None, False


# ------------------------------------------------------------- the rule chain

class Shell(NamedTuple):
    """One Bash call as every rule reads it."""
    command: str                # as sent
    bare: list[str]             # each way bash may read the shell code (`trustverb.readings`), quotes removed
    cwd: Optional[str]
    autonomous: bool


def code_text(command):
    """`shellscan.command_text`, plus the body of each heredoc whose delimiter is unquoted,
    from its first substitution to its end: bash runs a substitution before feeding the
    body to anything, so a name inside one is code to every rule that refuses by name, while
    the prose before the first one stays data."""
    tails = []
    for d in shellscan.heredocs(command):
        body = d.body(command).replace("\\\n", "")      # joined first, as bash does
        if not d.quoted and (m := _SUBSTITUTION.search(body)):
            tails.append(body[m.start():])
    return "\n".join([shellscan.command_text(command)] + tails)


# ⚠ Never close a span at a matching `)` or backtick: a `)` inside quotes, a comment or a
# case pattern, and an escaped or nested backtick, each fooled a paren-counting matcher into
# ending early and leaving a command bash runs outside the span. Running to the body's end
# over-includes, which only refuses more. `${ cmd; }` and `${| cmd; }` are bash 5.3's.
_SUBSTITUTION = re.compile(r"\$\(|\$\{[\s|]|`")


def _trust_verb(sh):
    return (trustverb.REFUSAL, True) if trustverb.mentions(code_text(sh.command)) else None


# A store's configuration may be named by a plain read (`reads_only`); any other command
# naming it is refused, since what a command writes cannot always be read off its text.
# The registry may not be named at all: it has no pin behind it to catch a missed write.
SHELL_CONFIG_REFUSAL = (
    "This shell command names {name}, the configuration that decides what Locket does in {store}, "
    "and Locket cannot tell that it only reads it. A plain read passes: cat, grep, jq, diff or "
    "git diff, with no redirect. Your file-reading tool also reads it; `locket schema {store}` checks it. "
    "A person edits it by hand: tell the user what you would change and why.")
SHELL_REGISTRY_REFUSAL = (
    "This shell command names {reg}, which decides what Locket trusts or what a Panoply piece "
    "runs and where it sends text, and a shell command naming it is refused whether or not it "
    "writes. To read it, `locket corpora` lists the trusted stores, and `locket configure`, "
    "`augur configure backend --list` and `grille check` show each setting and where it comes "
    "from. Changing it is a person's act at a terminal: ask the user to run  locket trust <dir>, "
    "locket untrust <dir>  or the piece's own  configure ...  themselves.")


def _store_config(sh):
    cfg = next(filter(None, (shell_store_config(b, sh.cwd) for b in sh.bare)), None)
    if cfg is None or reads_only(sh.command):
        return None
    return SHELL_CONFIG_REFUSAL.format(name=cfg[1], store=cfg[0]), True


def _registry(sh):
    # A shell command naming the registry is refused whether or not it writes: no
    # agent task needs the file, and a write to it would grant trust.
    p = next(filter(None, map(registry_named, sh.bare)), None)
    return None if p is None else (SHELL_REGISTRY_REFUSAL.format(reg=p), True)


def _ledger_rows(sh):
    msg, blocking = ledger_bash_decision(sh.command, sh.cwd)
    return None if msg is None else (msg, blocking)


def _corpus_writes(sh):
    msg, blocking = bash_write_decision(sh.command, sh.cwd, autonomous=sh.autonomous)
    return None if msg is None else (msg, blocking)


# Each rule takes a Shell and returns (message, blocking), or None to pass the call on.
# The first rule that decides speaks, so the refusals no task needs come before the
# checks that read the command's writes. A new guard is one function placed here.
RULES = (_trust_verb, _store_config, _registry, _ledger_rows, _corpus_writes)


def decide(command, cwd, autonomous=False):
    """(message, blocking) for one Bash call; (None, False) passes it. A command past
    MAX_SCAN goes to `oversized_decision` instead of the rules."""
    if len(command) > fsio.MAX_SCAN:
        return oversized_decision(command, cwd)
    sh = Shell(command, [trustverb.plain(t) for t in trustverb.readings(code_text(command))], cwd, autonomous)
    for rule in RULES:
        d = rule(sh)
        if d is not None:
            return d
    return None, False
