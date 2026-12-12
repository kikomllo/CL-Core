"""The to-do window's New task button (web/js/todo.js)."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODO = open(os.path.join(ROOT, "web", "js", "todo.js"), encoding="utf-8").read()


class TestNewTaskButton:
    def test_the_header_has_its_own_button_so_a_long_list_never_hides_it(self):
        assert 'class: "btn mod-newtask"' in TODO and "mod-actions" in TODO

    def test_it_opens_the_input_as_the_first_row_and_the_bottom_button_still_works(self):
        assert 'adding = "top"' in TODO
        assert "top ? [add, ...rows] : [...rows, add]" in TODO
        assert 'onclick: () => { adding = true; render(); }' in TODO
