import json

from tools.references import allowed_misses, hard_checks, judge


def test_missing_and_out_of_range_measurements_are_misses():
    references = [{"relief_m": 50, "sinuosity": None}, {"relief_m": 90, "sinuosity": 1.2}]
    assert judge({"relief_m": 90, "sinuosity": 1.2}, references) == []
    assert judge({"relief_m": 91, "sinuosity": None}, references) == ["relief_m", "sinuosity"]


def test_allowed_misses_judges_each_site_against_the_others():
    references = [{"relief_m": value} for value in range(10)]
    allowed, misses = allowed_misses(references)
    assert misses == [0] * 8 + [1, 1]  # only the two extremes fall outside
    assert allowed == 1


def test_hard_checks_need_downhill_water_and_a_river_through_the_lake(tmp_path):
    def reach(identity, downstream, levels, start=-1, end=-1):
        return {
            "id": identity, "downstream_reach": downstream, "water_elevation_m": levels,
            "start_lake_id": start, "end_lake_id": end,
        }

    path = tmp_path / "rivers.json"
    path.write_text(json.dumps([reach(0, -1, [9, 8], end=0), reach(1, -1, [8, 7], start=0)]))
    assert all(hard_checks(tmp_path).values())
    path.write_text(json.dumps([reach(0, 1, [9, 8], end=0), reach(1, -1, [8.5, 7])]))
    assert hard_checks(tmp_path) == {
        "water_flows_downhill": False, "river_enters_and_leaves_lake": False,
    }
    path.unlink()
    assert hard_checks(tmp_path) == {"river_paths_exported": False}
