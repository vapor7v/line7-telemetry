"""Conversion of the conductivity transmitter's 4-20 mA outputs into readings.

The Mettler Toledo M300 gives each measurement (conductivity, temperature) on its own isolated 4-20 mA output, scaled between a
minimum and a maximum set on the transmitter. config.json "conductivity.loop" must hold the SAME numbers as the transmitter's
analog output setup, or the readings are wrong. A current below about 3.8 mA or above about 20.5 mA is not a measurement:
the transmitter can be set to drive 3.6 or 22 mA on an alarm, and a broken loop reads 0 mA.
"""

LOW_MA, HIGH_MA = 3.8, 20.5


def ma_to_value(ma, span):
    (ma0, ma1), (v0, v1) = span["ma"], span["range"]
    return v0 + (ma - ma0) / (ma1 - ma0) * (v1 - v0)


def value_to_ma(value, span):
    (ma0, ma1), (v0, v1) = span["ma"], span["range"]
    return ma0 + (value - v0) / (v1 - v0) * (ma1 - ma0)


def quality_of(ma):
    """'ok' for a live 4-20 mA measurement, otherwise the reason it is not one."""
    if ma < LOW_MA:
        return "sensor_error"          # loop broken, or the transmitter's low alarm current
    if ma > HIGH_MA:
        return "out_of_range"          # above the scaled range, or the transmitter's high alarm current
    return "ok"


def sample_from_ma(ma, channel, cfg):
    """One reading for the server from a loop current. cfg is the whole config.json."""
    c = cfg["conductivity"]
    q = quality_of(ma)
    value = ma_to_value(ma, c["loop"][channel]) if q == "ok" else 0.0
    return {"sensor": c["sensor"], "channel": channel, "value": round(value, 3), "quality": q}
