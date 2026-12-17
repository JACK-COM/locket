"""Whether a shell command names the verb that grants or withdraws a store's trust.

A command whose shell code holds the verb is refused, text or not: a search pattern or a
commit message holding it is refused with the rest. A heredoc body that is only data passes.

An inline Python program is never read as data, though doc edits made that way are the
commonest false refusal. `pywrites` cannot judge one: it reports a program that calls
`map(partial(os.system, ...), ...)`, `yaml.unsafe_load` or `operator.attrgetter` as fully
read. The Edit tool makes the same edit, and the refusal says so.

Only the command's text is read, so a verb the shell builds by expansion (`$L`, braces, a
substitution, `xargs`) is out of its reach.
"""
import re

_VERB = re.compile(r"\b(?:locket|memscan(?:\.py)?|locket\.py)\s+(?:trust|untrust|forget)\b")

REFUSAL = ("Granting or withdrawing a store's trust is a person's act at their own terminal, "
           "never through an agent's shell. Tell the user the command to run. If this command only "
           "mentions the verb in text it writes, make that edit with Write or Edit instead.")


def plain(text):
    """`text` with its quotes, backslashes and line continuations removed, as the shell joins a
    split word."""
    return re.sub(r"""\\\n|['"\\]""", "", text)


def mentions(text):
    """Whether `text` holds the verb once its quoting is gone: removed, as the shell joins
    `lo'ck'et`, or read as a gap, as a program given `-O'<verb>'` reads its value. A line
    continuation is joined in both readings, inside single quotes too, where the shell keeps
    it: that over-match refuses rather than passes."""
    joined = re.sub(r"\\\n", "", text)
    return bool(_VERB.search(plain(text)) or _VERB.search(re.sub(r"""['"\\]""", " ", joined)))
