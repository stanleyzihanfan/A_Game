"""Terminal logging helpers for the server.

The server deliberately has no ``logging`` module. Everything goes through
``builtins.print`` so that mod code can log with a bare ``print()`` and the
per-instance tag installed by :func:`server.core._install_prefixed_print` covers
mod output too — a mod cannot be asked to call a helper, but it can be reached
by a wrapper.

The split of responsibility between the two:

* **the print wrapper** (in ``core.py``) owns instance tagging and flushing,
  because only a process-global wrapper can reach third-party mod prints;
* **these helpers** own the timestamp and the severity colour, because those are
  expressible at the call site.

Keeping colour and timestamps out of the wrapper is what keeps a relayed browser
log line unambiguous: the ``/clientlog`` relay already sends a formatted
timestamp (``formatCustom`` in ``client/scripts/initialization.js``), so a
wrapper that stamped too would double-stamp it.

These helpers live in their own module rather than in ``core.py`` so that
siblings such as ``ws_registry`` and ``instances`` can use them without importing
``core`` (which imports them, and would cycle).

Usage::

    from server.logging_utils import log, warn, error

    log("Server listening on {}:{}", host, port)
    warn("Dropping {} connection for {}", reason, playerName)
    error("Send to {} failed: {}", playerName, e)

    log("coloured, no args", level="warn")

Message plus positional args are interpolated with ``str.format``. ``level`` is
**keyword-only** so a message argument is never mistaken for a level; colour a
message that needs no interpolation with the keyword form (or just use
``warn``/``error``)::

    log("server starting")                 # plain
    log("server starting", level="warn")   # yellow, no args needed
    log("port {} busy", port, level="error")   # red, interpolated

Extra keyword arguments (``file``, ``end``, ``sep``, ...) are forwarded to
``print`` untouched, so ``error(..., file=sys.stderr)`` behaves as expected.
"""
from datetime import datetime

#: Yellow — degraded but still running.
COLOR_WARN = "\x1b[33m"
#: True-colour red. Matches the error colour the client log relay uses, so a
#: browser error and a server error look identical in the same terminal.
COLOR_ERROR = "\x1b[38;2;255;0;0m"
RESET = "\x1b[0m"

_LEVEL_COLORS = {"log": "", "warn": COLOR_WARN, "error": COLOR_ERROR}


def format_timestamp(when=None):
    """Return the client's timestamp format, so both streams align.

    Mirrors ``formatCustom`` in ``client/scripts/initialization.js``:
    ``[YYYY-MM-DD HH:MM:SS]``.

    :param when: ``datetime`` to format; defaults to now
    """
    return (when or datetime.now()).strftime("[%Y-%m-%d %H:%M:%S]")


def log(message, *args, level="log", **kwargs):
    """Print a timestamped line, optionally coloured by severity.

    ``level`` is keyword-only on purpose. Making it positional would make
    ``log("count: {}", n)`` ambiguous — the first format argument would be
    interpreted as a level — so colouring a message with no ``args`` uses the
    keyword form, which needs no placeholder values::

        log("server starting")                 # plain
        log("texture missing", level="warn")   # yellow, no args
        log("send failed: {}", err, level="error")   # red, interpolated

    For the common cases prefer :func:`warn` and :func:`error`, which set the
    level for you.

    :param message: Format string, or plain text when no ``args`` are given
    :param args: Values for ``str.format``-style interpolation of ``message``
    :param level: ``"log"`` (plain), ``"warn"`` (yellow) or ``"error"`` (red)
    """
    try:
        color = _LEVEL_COLORS[level]
    except KeyError:
        raise ValueError(
            f"unknown log level {level!r}; expected 'log', 'warn' or 'error'"
        ) from None
    text = message.format(*args) if args else str(message)
    line = f"{format_timestamp()} {text}"
    if color:
        line = f"{color}{line}{RESET}"
    print(line, **kwargs)


def warn(message, *args, **kwargs):
    """Log a warning: something is off, but the server keeps running."""
    log(message, *args, level="warn", **kwargs)


def error(message, *args, **kwargs):
    """Log an error: something failed."""
    log(message, *args, level="error", **kwargs)
