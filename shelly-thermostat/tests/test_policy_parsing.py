from datetime import datetime
from zoneinfo import ZoneInfo

from shelly_thermostat.parsing import parse_plug, parse_sensor
from shelly_thermostat.policy import Policy, decide, is_night

TZ = ZoneInfo("Europe/Brussels")
P = Policy()
WED_NOON = datetime(2026, 11, 25, 12, 0, tzinfo=TZ)
WED_23 = datetime(2026, 11, 25, 23, 0, tzinfo=TZ)
WED_05 = datetime(2026, 11, 25, 5, 0, tzinfo=TZ)
SAT_NOON = datetime(2026, 11, 28, 12, 0, tzinfo=TZ)


def test_is_night():
    assert not is_night(WED_NOON, P)
    assert is_night(WED_23, P) and is_night(WED_05, P) and is_night(SAT_NOON, P)
    assert not is_night(SAT_NOON, Policy(night_on_weekends=False))


def test_night_thresholds_and_hysteresis():
    assert decide(18.0, 10, False, WED_23, P)[0] is True
    assert decide(20.5, 10, True, WED_23, P)[0] is False
    assert decide(19.5, 10, True, WED_23, P)[0] is None


def test_day_never_heats():
    assert decide(10.0, 10, True, WED_NOON, P)[0] is False
    assert decide(10.0, 10, True, WED_NOON, Policy(day_action="ignore"))[0] is None


def test_stale_at_night_fails_safe_off():
    assert decide(10.0, 7200, True, WED_23, P)[0] is False
    assert decide(None, None, True, WED_23, P)[0] is False


def test_manual_modes_override_tariff():
    assert decide(25.0, 10, False, WED_NOON, P, "on")[0] is True
    assert decide(5.0, 10, True, WED_23, P, "off")[0] is False


def test_parsers():
    assert parse_sensor("status/temperature:0", '{"id":0,"tC":19.4}') == {"temp": 19.4}
    assert parse_sensor("status/humidity:0", '{"rh":55}') == {"hum": 55.0}
    assert parse_sensor("status/devicepower:0", '{"battery":{"percent":80}}') == {"bat": 80.0}
    assert parse_sensor("events/rpc", '{"params":{"temperature:0":{"tC":18.0}}}') == {"temp": 18.0}
    assert parse_sensor("online", "true") == {}
    j = '{"id":0,"output":true,"apower":1000.0,"voltage":230.1,"current":4.35,"aenergy":{"total":12.5}}'
    assert parse_plug("status/switch:0", j) == {
        "plug": 1.0, "power": 1000.0, "voltage": 230.1, "current": 4.35, "energy": 12.5}
    assert parse_plug("events/rpc", '{"params":{"switch:0":{"output":false}}}') == {"plug": 0.0}
