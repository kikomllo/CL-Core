"""Lyrics settings and layout maths (web/js/lyrics-model.js under node): how many lines before / after, the font factor, and the shift that keeps
the padding below the column the default layout had."""
import json
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL = os.path.join(ROOT, "web", "js", "lyrics-model.js").replace("\\", "/")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def call(fn, *args):
    script = f'import * as M from "file:///{MODEL}";\nconsole.log(JSON.stringify(M.{fn}(...{json.dumps(list(args))})))'
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


class TestClamp:
    @pytest.mark.parametrize("n, expected", [(1, 1), (0, 0), (5, 5), (9, 5), (-3, 0), (2.6, 3), ("3", 3), (None, 1), ("x", 1), ("", 1)])
    def test_count(self, n, expected):
        assert call("clampCount", n) == expected

    @pytest.mark.parametrize("z, expected", [(1, 1), (0.1, 0.8), (5, 3.2), (3.2, 3.2), (1.234, 1.23), ("1.2", 1.2), (None, 1), ("x", 1), (0, 1), (-1, 1)])
    def test_size(self, z, expected):
        assert call("clampSize", z) == expected


class TestParse:
    def test_the_same_size_setting_is_a_real_boolean_only(self):
        assert call("parseSettings", {"uniform": True})["uniform"] is True
        assert [call("parseSettings", {"uniform": v})["uniform"] for v in ("true", 1, None, "x")] == [False] * 4

    def test_defaults_are_the_old_layout(self):
        assert call("parseSettings", None) == {"before": 1, "after": 1, "size": 1, "uniform": False}
        assert call("parseSettings", "junk") == {"before": 1, "after": 1, "size": 1, "uniform": False}

    def test_each_field_falls_back_alone(self):
        assert call("parseSettings", {"before": 3, "after": "x", "size": 9}) == {"before": 3, "after": 1, "size": 3.2, "uniform": False}

    def test_zero_lines_is_allowed(self):
        assert call("parseSettings", {"before": 0, "after": 0}) == {"before": 0, "after": 0, "size": 1, "uniform": False}


def row_px(d):
    return 26 if d <= 0 else max(8, 14 * 0.88 ** (d - 1))


def gap_at(d, size=1):
    return 0.6 * row_px(d) * size


def reach(before, size):
    return 26 * size * 1.15 / 2 + sum(gap_at(d, size) + row_px(d) * size * 1.15 for d in range(1, before + 1))


REF = 26 * 1.15 / 2 + 4 + 14 * 1.15


class TestGapAndFade:
    def test_the_gap_follows_the_font_size_of_its_row(self):
        assert call("gapAt", 1) == pytest.approx(8.4) and call("gapAt", 1, 1.5) == pytest.approx(12.6)
        assert call("gapAt", 4) < call("gapAt", 2) < call("gapAt", 1)

    def test_rows_fade_with_distance_but_stay_readable(self):
        o = [call("opacityAt", d) for d in range(0, 7)]
        assert o[0] == o[1] == 1 and o[2] == pytest.approx(0.8) and o == sorted(o, reverse=True)
        assert min(o) == 0.35


class TestRowSize:
    def test_current_and_first_neighbour_keep_the_old_sizes(self):
        assert call("rowPx", 0) == 26 and call("rowPx", 1) == 14

    def test_it_shrinks_gradually_with_distance(self):
        sizes = [call("rowPx", d) for d in range(1, 6)]
        assert sizes == sorted(sizes, reverse=True) and len(set(sizes)) == 5
        assert sizes == pytest.approx([row_px(d) for d in range(1, 6)])

    def test_it_never_gets_unreadable(self):
        assert call("rowPx", 40) == 8


class TestBottomShift:
    def test_default_layout_keeps_its_padding_below_despite_the_wider_gap(self):
        """The gap grew from 4 to 8.4, which would push the default column 4.4 px down: the shift undoes it."""
        assert call("bottomShift", {"before": 1, "size": 1}) == pytest.approx(-4.4, abs=0.01)

    @pytest.mark.parametrize("before, size", [(0, 1), (2, 1), (4, 1), (5, 1), (1, 1.5), (3, 0.8), (5, 1.6), (2, 3.2)])
    def test_the_column_bottom_never_moves(self, before, size):
        """Whatever the settings, the bottom edge (half the current line + the previous rows) lands where the default layout had it."""
        shift = call("bottomShift", {"before": before, "size": size})
        assert reach(before, size) + shift == pytest.approx(REF, abs=0.01)

    def test_extra_previous_lines_raise_the_column(self):
        assert call("bottomShift", {"before": 3, "size": 1}) < call("bottomShift", {"before": 2, "size": 1}) < call("bottomShift", {"before": 1, "size": 1})

    def test_no_previous_lines_lowers_it(self):
        assert call("bottomShift", {"before": 0, "size": 1}) > 0

    def test_a_bigger_font_raises_it(self):
        assert call("bottomShift", {"before": 1, "size": 1.5}) < call("bottomShift", {"before": 1, "size": 0.8})

    def test_next_lines_do_not_matter(self):
        """The upcoming lines stretch the top only: the shift is a function of the previous lines and the font."""
        assert call("bottomShift", {"before": 1, "size": 1, "after": 5}) == call("bottomShift", {"before": 1, "size": 1})


class TestPlan:
    """The column goes in the gap between the visualizer (visTop) and the highest pill (maxBottom), both in design px from the centre line."""
    S = {"before": 1, "after": 1, "size": 1}

    def test_roomy_gap_keeps_the_default_place(self):
        p = call("plan", self.S, {"visTop": -200, "maxBottom": 100})
        assert p["fit"] == 1 and p["bottom"] == pytest.approx(REF, abs=0.01) and (p["before"], p["after"]) == (1, 1)

    def test_pills_closer_than_the_default_pull_it_up(self):
        assert call("plan", self.S, {"visTop": -200, "maxBottom": 20})["bottom"] == 20

    def test_a_tall_column_is_lowered_towards_the_pills_before_anything_shrinks(self):
        big = {"before": 4, "after": 4, "size": 1}
        need = call("nominalHeight", big)
        p = call("plan", big, {"visTop": -(need - REF - 10), "maxBottom": 80})
        assert p["fit"] == 1 and REF < p["bottom"] <= 80 and p["bottom"] == pytest.approx(REF + 10, abs=0.01)

    def test_the_bottom_never_goes_past_the_pill_padding(self):
        for h in (60, 120, 200, 400):
            p = call("plan", {"before": 5, "after": 5, "size": 1.6}, {"visTop": -h, "maxBottom": 50})
            assert p["bottom"] <= 50 + 1e-9

    def test_too_small_a_gap_hides_the_outer_rows_and_keeps_the_font(self):
        s = {"before": 5, "after": 5, "size": 1}
        p = call("plan", s, {"visTop": -100, "maxBottom": 60})
        assert p["fit"] == 1 and p["before"] < 5 and p["after"] < 5
        assert call("nominalHeight", {**p, "size": 1}) <= 160 + 1e-6

    def test_the_previous_rows_at_the_bottom_go_first_and_one_stays(self):
        s = {"before": 4, "after": 4, "size": 1}
        need = call("nominalHeight", s)
        p = call("plan", s, {"visTop": -(need * 0.75), "maxBottom": 40})
        assert p["fit"] == 1 and p["after"] == 4 and 1 <= p["before"] < 4          # the upcoming rows are all still there

    def test_the_upcoming_rows_go_only_after_the_previous_ones_are_down_to_one(self):
        s = {"before": 4, "after": 4, "size": 1}
        for h in range(40, 400, 10):
            p = call("plan", s, {"visTop": -h, "maxBottom": 40})
            if p["after"] < 4 and p["fit"] == 1 and p["before"] + p["after"] > 0:
                assert p["before"] >= 1, h

    def test_the_last_previous_row_is_the_last_to_go(self):
        p = call("plan", {"before": 3, "after": 3, "size": 1}, {"visTop": -45, "maxBottom": 20})
        assert p["after"] == 0 and p["before"] <= 1
        p = call("plan", {"before": 3, "after": 3, "size": 1}, {"visTop": 0, "maxBottom": 10})
        assert (p["before"], p["after"]) == (0, 0)

    def test_a_setting_of_zero_previous_rows_is_kept_as_zero(self):
        p = call("plan", {"before": 0, "after": 3, "size": 1}, {"visTop": -80, "maxBottom": 20})
        assert p["before"] == 0

    def test_a_bigger_gap_brings_the_rows_back(self):
        s = {"before": 4, "after": 4, "size": 1}
        need = call("nominalHeight", s)
        small = call("plan", s, {"visTop": -(need * 0.6), "maxBottom": 40})
        large = call("plan", s, {"visTop": -(need * 1.2), "maxBottom": 40})
        assert (large["before"], large["after"]) == (4, 4) and small["before"] + small["after"] < 8

    def test_the_font_is_never_shrunk_while_a_row_can_still_be_hidden(self):
        for h in range(40, 400, 20):
            p = call("plan", {"before": 5, "after": 5, "size": 1.6}, {"visTop": -h, "maxBottom": 62})
            if p["before"] + p["after"] > 0:
                assert p["fit"] == 1, h

    def test_it_degrades_to_the_current_line_alone(self):
        p = call("plan", {"before": 5, "after": 5, "size": 1}, {"visTop": 0, "maxBottom": 10})
        assert (p["before"], p["after"]) == (0, 0) and p["fit"] == 0.45


def test_a_row_that_reaches_the_visualizer_is_hidden_not_drawn_over_it():
    js = open(os.path.join(ROOT, "web", "js", "lyrics.js"), encoding="utf-8").read()
    assert "limitTop = visTop * u" in js
    assert 'm.next[k].top < limitTop ? "hidden"' in js
    assert "opacity: top < limitTop ? 0" in js          # the rows of the revolver too


class TestSameSizeRows:
    """The "same size for every line" setting: every row has the big font, the colour, weight and fade still dim it."""

    def test_every_row_has_the_big_size(self):
        assert [call("rowPx", d, True) for d in range(0, 6)] == [26] * 6
        assert call("rowPx", 3, False) < 14

    def test_the_gap_follows_the_bigger_rows(self):
        assert call("gapAt", 1, 1, True) == pytest.approx(0.6 * 26) and call("gapAt", 1, 1) == pytest.approx(8.4)

    def test_the_fade_is_kept(self):
        assert call("opacityAt", 2) < 1 and call("opacityAt", 5) >= 0.35

    def test_the_column_is_taller_and_the_bottom_still_does_not_move(self):
        s = {"before": 2, "after": 2, "size": 1}
        assert call("nominalHeight", {**s, "uniform": True}) > call("nominalHeight", s)
        shift = call("bottomShift", {"before": 2, "size": 1, "uniform": True})
        assert call("reach", 2, 1, True) + shift == pytest.approx(REF, abs=0.01)

    def test_taller_rows_hide_the_bottom_rows_sooner(self):
        s = {"before": 3, "after": 3, "size": 1}
        space = {"visTop": -180, "maxBottom": 50}
        plain, same = call("plan", s, space), call("plan", {**s, "uniform": True}, space)
        assert same["before"] + same["after"] < plain["before"] + plain["after"] and same["fit"] == 1


class TestTheFontCap:
    def test_the_biggest_font_is_twice_the_old_one(self):
        assert call("clampSize", 3.2) == 3.2 and call("clampSize", 3.3) == 3.2

    def test_a_very_big_font_still_fits_by_hiding_rows_then_shrinking_as_the_last_resort(self):
        p = call("plan", {"before": 1, "after": 1, "size": 3.2}, {"visTop": -190, "maxBottom": 60})
        assert p["before"] + p["after"] < 2 and p["fit"] == 1 or p["fit"] < 1
        assert p["bottom"] <= 60 + 1e-9


class TestWiring:
    def read(self, name):
        with open(os.path.join(ROOT, "web", "js", name), encoding="utf-8") as f:
            return f.read()

    def test_the_page_uses_the_setting_everywhere_a_row_size_is_taken(self):
        js = self.read("lyrics.js")
        assert "rowPxOf(d, S.uniform)" in js and "gapAtOf(d, size, S.uniform)" in js and "reachOf(before, size, S.uniform)" in js

    def test_the_bottom_rows_are_dropped_before_a_top_row_is_hidden(self):
        js = self.read("lyrics.js")
        body = js.split("function metricsAt")[1].split("const setRow")[0]
        assert "KEEP_BEFORE" in body and "keep--" in body and "limitTop" in body

    def test_settings_has_the_toggle_and_keeps_it_in_local_storage(self):
        assert '"lyricsflag"' in self.read("settings.js") and "uniform" in self.read("settings.js")
        assert "next.uniform === state.uniform" in self.read("lyrics-settings.js")
