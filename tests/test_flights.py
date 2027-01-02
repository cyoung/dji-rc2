import itertools

import pytest

from rc2_explorer.elevation import GEOD
from rc2_explorer.flights import split_flights, travel_seconds
from rc2_explorer.survey import Survey
from rc2_explorer.waylines import Waypoint


def line(lengths, passes, speed=1.5):
    points = [
        Waypoint(GEOD.fwd(0, 0, 90, d)[:2], 50, speed, 90)
        for d in itertools.accumulate(lengths, initial=0)
    ]
    return Survey(1, len(passes), points, passes)


def distance(flight):
    return sum(GEOD.inv(*a.xy, *b.xy)[2] for a, b in itertools.pairwise(flight.points))


def test_inclusive_time_limit():
    survey = line([3150], [0])
    exact = distance(survey) / 1.5
    assert exact == pytest.approx(35 * 60)
    assert split_flights(survey, (0, 0), 1.5, exact) == [survey]
    assert len(split_flights(survey, (0, 0), 1.5, exact - 0.01)) == 2


@pytest.mark.parametrize("passes", [[0], []])
def test_long_pass_or_connector(passes):
    survey = line([3500], passes)
    flights = split_flights(survey, (0, 0), 1.5, 35 * 60)
    assert len(flights) == 2
    first, last = flights
    assert first.points[0] == survey.points[0]
    assert first.points[-1] == last.points[0]
    assert last.points[-1] == survey.points[-1]
    assert distance(first) == pytest.approx(3150)
    assert distance(first) + distance(last) == pytest.approx(3500)
    for flight in flights:
        approach = GEOD.inv(0, 0, *flight.points[0].xy)[2]
        assert travel_seconds(approach, distance(flight), 1.5) <= 35 * 60
        assert flight.legs == passes


def test_whole_pass_and_bent_connector():
    survey = line([100, 20, 20, 25], [0, 3])
    first, last = split_flights(survey, (0, 0), 1.5, 85)
    assert first.points == survey.points[:2]
    assert last.points == survey.points[1:]
    assert last.legs == [2]


def test_unreachable_resume():
    survey = line([200, 10, 120], [0, 2], speed=5)
    with pytest.raises(ValueError, match="Flight 2: approach"):
        split_flights(survey, (0, 0), 5, 50)
