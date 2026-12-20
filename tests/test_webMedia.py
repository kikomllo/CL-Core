"""The media widget's App Volume drawer (web/js/media.js)."""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MEDIA = open(os.path.join(ROOT, "web", "js", "media.js"), encoding="utf-8").read()


class TestOutputDeviceMenu:
    def test_a_press_on_the_menu_itself_does_not_close_it_before_the_click(self):
        # closing on ANY pointerdown removed the menu's buttons before their click fired, so no device could ever be picked
        assert 'addEventListener("pointerdown", () => menu.remove()' not in MEDIA
        assert "menu.contains(ev.target)" in MEDIA

    def test_picking_sends_the_device_to_the_app_volume_action(self):
        assert 'action: "set_app_output_device", target: cur.id, device_id: id' in MEDIA


class TestTabCircles:
    def test_the_four_tabs_are_one_size_and_larger_than_before(self):
        css = open(os.path.join(ROOT, "web", "css", "10-media.css"), encoding="utf-8").read()
        assert "width: calc(30 * var(--u)); height: calc(30 * var(--u));" in css.split(".tab {")[1].split("}")[0]
        assert "max-width: calc(280 * var(--u))" in css

    def test_the_circles_never_shrink_into_eggs(self):
        css = open(os.path.join(ROOT, "web", "css", "10-media.css"), encoding="utf-8").read()
        assert ".media .round { flex: none; aspect-ratio: 1; }" in css


class TestVolumeOnDevicesThatCannotSetIt:
    def test_the_fader_is_disabled_with_a_reason_when_the_status_says_so(self):
        assert 'if ("can_volume" in d)' in MEDIA and "vol.disabled = muteBtn.disabled = !can" in MEDIA
        assert "Spotify cannot change the volume of this device from here" in MEDIA


class TestReorderArrows:
    def test_the_arrows_only_exist_when_the_backend_says_reordering_is_allowed(self):
        assert "d.reorderable && it.uri" in MEDIA

    def test_a_move_sends_both_indices_and_says_it_changes_the_playlist(self):
        assert 'ctl({ action: "move_queue_item", uri: it.uri, from_index: from, to_index: to })' in MEDIA
        assert "changes the playlist" in MEDIA

    def test_a_refusal_from_spotify_is_shown_in_the_caption(self):
        assert 'bridge.on("jarvis/feedback"' in MEDIA and "qCaption.textContent = d.message" in MEDIA

    def test_the_arrows_are_not_a_button_inside_the_row_button(self):
        row = MEDIA.split('const row = h("button", { class: "q-row"')[1].split("row.onclick")[0]
        assert 'role: "button"' in row and 'h("button"' not in row
