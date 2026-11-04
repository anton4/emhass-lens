"""EMHASS refusing its ML load forecast, read from the action's ERROR lines.

From 0.18.8 EMHASS fails closed when the house load history it would feed the ML model can't be trusted: a gap of a
whole step or more (unavailable/unknown) inside the model's last window, a short, stale or irregular history, or a
live state whose `last_reported` says the sensor stopped reporting. The whole naive-mpc-optim then fails, so the run
is sent again with the naive (yesterday's load) forecast.
"""

from collections.abc import Iterable

MARKERS = (
    "ML load history is missing, stale or irregular",
    "Not enough load history to fill the ML forecaster's last window",
    "ML prediction timestamps/count do not match the optimization grid",
    "The load history is rejected",
)
MAX_LEN = 300


def ml_refused(error_lines: Iterable[str]) -> str | None:
    """The first refusal among an action's log lines, without the log prefix ("… - ERROR - ") and cut to MAX_LEN;
    None when EMHASS didn't refuse its ML load forecast."""
    for line in error_lines:
        if not any(marker in line for marker in MARKERS):
            continue
        _, sep, rest = line.partition("ERROR - ")
        text = (rest if sep else line).strip()
        if text.startswith("emhass.") and " - " in text:  # "emhass.web_server - message"
            text = text.split(" - ", 1)[1]
        return text if len(text) <= MAX_LEN else text[: MAX_LEN - 1] + "…"
    return None
