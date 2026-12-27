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


def readings(text):
    """`text` as sent, and with each line continuation read as a plain newline where that differs:
    bash ends a comment at the newline, so a backslash closing one joins nothing."""
    return [text, text.replace("\\\n", "\n")] if "\\\n" in text else [text]


def mentions(text):
    """Whether any of `text`'s `readings` holds the verb once its quoting is gone. Each is tried
    twice: with the quotes removed, as the shell joins `lo'ck'et`, and with each quote read as a
    gap, as a program given `-O'<verb>'` reads its value. A reading that joins line continuations
    joins them inside single quotes too, where the shell keeps them: that over-match refuses
    rather than passes."""
    return any(_VERB.search(plain(t)) or _VERB.search(re.sub(r"""['"\\]""", " ", re.sub(r"\\\n", "", t)))
               for t in readings(text))
