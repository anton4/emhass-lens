"""EMHASS refusing its ML load forecast, read from the action's ERROR lines.

From 0.18.8 EMHASS fails closed when the house load history it would feed the ML model can't be trusted: a gap of a
whole step or more (unavailable/unknown) inside the model's last window, a short, stale or irregular history, or a
live state whose `last_reported` says the sensor stopped reporting. The whole naive-mpc-optim then fails, so the run
is sent again with the naive (yesterday's load) forecast.

From 0.20 EMHASS keeps its models in its private /data folder and signs them. After the update a model saved in a
shared data_path (/share/emhass) is no longer found, and an unsigned or foreign one is no longer trusted: the run fails
the same way, and is also sent again with the naive forecast while the model is fitted again.
"""

from collections.abc import Iterable

MARKERS = (
    "ML load history is missing, stale or irregular",
    "Not enough load history to fill the ML forecaster's last window",
    "ML prediction timestamps/count do not match the optimization grid",
    "The load history is rejected",
)
MODEL_MARKERS = (
    "The ML forecaster file was not found",  # no model in EMHASS's /data
    "Run forecast-model-fit to fit it again",  # a model EMHASS doesn't trust (unsigned, or signed by another install)
)
MAX_LEN = 300


def _first(error_lines: Iterable[str], markers: tuple[str, ...]) -> str | None:
    """The first line with one of `markers`, without the log prefix ("… - ERROR - ") and cut to MAX_LEN."""
    for line in error_lines:
        if not any(marker in line for marker in markers):
            continue
        _, sep, rest = line.partition("ERROR - ")
        text = (rest if sep else line).strip()
        if text.startswith("emhass.") and " - " in text:  # "emhass.web_server - message"
            text = text.split(" - ", 1)[1]
        return text if len(text) <= MAX_LEN else text[: MAX_LEN - 1] + "…"
    return None


def ml_refused(error_lines: Iterable[str]) -> str | None:
    """The first refusal among an action's log lines; None when EMHASS didn't refuse its ML load forecast."""
    return _first(error_lines, MARKERS)


def ml_model_missing(error_lines: Iterable[str]) -> str | None:
    """Why EMHASS has no load model it can use (none in /data, or one it doesn't trust); None otherwise."""
    return _first(error_lines, MODEL_MARKERS)
