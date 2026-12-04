"""Compare ESPN's displayed minute and elapsed seconds without rounding an award down twice."""


def deadline_for(fixture, when, second, created, now):
    import lances

    basis = fixture.get("_penalty_clock_basis")
    stamp = lances.reported_time(created)
    if fixture.get("_award_source") == "bundesliga":
        if stamp is None:
            return 0
        return min(lances.penalty_deadline(fixture, when, created, now), stamp + 12)
    if basis not in ("display", "elapsed") or stamp is None or second is None or not 0 <= second < 60:
        return lances.penalty_deadline(fixture, when, created, now)

    clock = lances.minute(fixture.get("matchMinute") or fixture.get("matchElapsed"))
    if not lances.playing(fixture) or clock is None or when > clock + 1 or stamp > now + 15:
        return 0

    # A displayed 51' begins at 50:00. The play-by-play's integer 51 begins at 51:00.
    # As we have no seconds for the current clock, use its earliest possible instant.
    clock_start = max(0, clock - int(basis == "display")) * 60
    age_on_clock = max(0, clock_start - (60 * when + second))
    return min(stamp + lances.PENALTY_WINDOW, now + lances.PENALTY_WINDOW - age_on_clock)
